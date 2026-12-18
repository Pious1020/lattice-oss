"""Static admission policy for code presented to the CAD subprocess.

This is deliberately a narrow source filter, not the security boundary.  The
OS containment launcher remains mandatory because Python and native extension
objects cannot be made safe by AST inspection alone.

Untrusted ``params`` must remain recursively data-only at runtime (JSON scalar,
list, and mapping values).  The visitor enforces that source cannot treat data
derived from ``params`` as an object capability.
"""

from __future__ import annotations

import ast
import base64
import binascii
import re
import tokenize
from collections.abc import Iterator
from io import StringIO
from typing import Literal, NoReturn


SourcePolicy = Literal["trusted_codegen", "untrusted_recipe"]
MAX_SOURCE_BYTES = 256 * 1024
MAX_AST_NODES = 50_000
MAX_AST_DEPTH = 200


class SourcePolicyError(ValueError):
    """Stable, actionable source-admission failure."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


def _reject(code: str, message: str) -> NoReturn:
    raise SourcePolicyError(code, message)


def _reject_at(node: ast.AST, code: str, message: str) -> NoReturn:
    """Reject an AST node while preserving a stable error-code prefix."""

    line = getattr(node, "lineno", None)
    column = getattr(node, "col_offset", None)
    if line is None:
        _reject(code, message)
    if column is None:
        _reject(code, f"{message} at line {line}")
    _reject(code, f"{message} at line {line}, column {column + 1}")


_FORBIDDEN_NODES = tuple(
    node_type
    for node_type in (
        ast.AsyncFunctionDef,
        ast.AsyncFor,
        ast.Assert,
        ast.Await,
        ast.Break,
        ast.ClassDef,
        ast.Continue,
        ast.Delete,
        ast.GeneratorExp,
        ast.Global,
        getattr(ast, "Match", None),
        ast.NamedExpr,
        ast.Nonlocal,
        ast.Raise,
        ast.Try,
        getattr(ast, "TryStar", None),
        getattr(ast, "TypeAlias", None),
        getattr(ast, "TemplateStr", None),
        getattr(ast, "Interpolation", None),
        ast.While,
        ast.With,
        ast.AsyncWith,
        ast.Yield,
        ast.YieldFrom,
    )
    if node_type is not None
)
_ALLOWED_UNTRUSTED_NODE_TYPES = frozenset(
    {
        ast.Add,
        # A LAMBDA IS AN EXPRESSION, AND ITS BODY IS WALKED LIKE ANY OTHER.
        #
        # Forbidding it made every callable-taking operation unreachable:
        # parametricCurve, parametricSurface, each, eachpoint, map, apply, filter,
        # sort, invoke and cutEach all take a function, and nested definitions are
        # forbidden too, so there was no way to supply one. An involute flank and a
        # cam lobe are parametric curves; without this they cannot be drawn at all.
        #
        # Permitting the FORM does not permit anything inside it. The body reaches
        # the same call allowlist every other expression does, which is the entire
        # argument for allowing it -- so it is asserted in
        # test_the_author_may_cut_and_curve.py rather than assumed here.
        ast.Lambda,
        ast.And,
        ast.AnnAssign,
        ast.Assign,
        ast.arg,
        ast.arguments,
        ast.Attribute,
        ast.AugAssign,
        ast.BitAnd,
        ast.BitOr,
        ast.BitXor,
        ast.BinOp,
        ast.BoolOp,
        ast.Call,
        ast.Compare,
        ast.comprehension,
        ast.Constant,
        ast.Dict,
        ast.DictComp,
        ast.Div,
        ast.Eq,
        ast.Expr,
        ast.FloorDiv,
        ast.For,
        ast.FormattedValue,
        ast.FunctionDef,
        ast.Gt,
        ast.GtE,
        ast.If,
        ast.IfExp,
        ast.Import,
        ast.ImportFrom,
        ast.In,
        ast.Invert,
        ast.Is,
        ast.IsNot,
        ast.JoinedStr,
        ast.keyword,
        ast.LShift,
        ast.List,
        ast.ListComp,
        ast.Load,
        ast.Lt,
        ast.LtE,
        ast.MatMult,
        ast.Mod,
        ast.Module,
        ast.Mult,
        ast.Name,
        ast.Not,
        ast.NotEq,
        ast.NotIn,
        ast.Or,
        ast.Pass,
        ast.Pow,
        ast.RShift,
        ast.Return,
        ast.Set,
        ast.SetComp,
        ast.Slice,
        ast.Starred,
        ast.Store,
        ast.Sub,
        ast.Subscript,
        ast.Tuple,
        ast.TypeIgnore,
        ast.UAdd,
        ast.UnaryOp,
        ast.USub,
        ast.alias,
    }
)
_FORBIDDEN_BUILTINS = {
    "breakpoint",
    "bytearray",
    "bytes",
    "chr",
    "classmethod",
    "open",
    "exec",
    "eval",
    "compile",
    "copyright",
    "credits",
    "delattr",
    "getattr",
    "hasattr",
    "setattr",
    "globals",
    "help",
    "input",
    "locals",
    "license",
    "memoryview",
    "property",
    "vars",
    "dir",
    "print",
    "object",
    "quit",
    "exit",
    "super",
    "staticmethod",
    "type",
}
_FORBIDDEN_NAMES = {
    "base64",
    "builtins",
    "codecs",
    "collections",
    "contextlib",
    "ctypes",
    "functools",
    "gc",
    "importlib",
    "inspect",
    "io",
    "marshal",
    "operator",
    "os",
    "pathlib",
    "pickle",
    "requests",
    "runpy",
    "shelve",
    "shutil",
    "socket",
    "subprocess",
    "sys",
    "tempfile",
    "types",
    "urllib",
    "warnings",
}
_FORBIDDEN_APIS = {
    "Popen",
    "a85decode",
    "accept",
    "ag_await",
    "ag_code",
    "ag_frame",
    "b64decode",
    "b85decode",
    "bind",
    "chmod",
    "chown",
    "cell_contents",
    "connect",
    "co_code",
    "co_consts",
    "co_names",
    "cr_await",
    "cr_code",
    "cr_frame",
    "decode",
    "decodebytes",
    "encode",
    "evaluate_forward_ref",
    "dumps",
    "export",
    "exportBin",
    "exportBrep",
    "exportGLTF",
    "exportStl",
    "exportSvg",
    "exportXBF",
    "exporters",
    "exportStep",
    "fork",
    "forkpty",
    "f_back",
    "f_builtins",
    "f_code",
    "f_globals",
    "f_locals",
    "format_map",
    "from_bytes",
    "fromhex",
    "ForwardRef",
    "func_code",
    "func_globals",
    "gi_code",
    "gi_frame",
    "gi_yieldfrom",
    "get_type_hints",
    "importBrep",
    "importers",
    "importStep",
    "kill",
    "listen",
    "load",
    "loads",
    "makedirs",
    "mkdir",
    "mro",
    "open",
    "popen",
    "read",
    "read_bytes",
    "read_text",
    "readline",
    "readlines",
    "recv",
    "remove",
    "rename",
    "request",
    "rmdir",
    "run",
    "save",
    "scandir",
    "send",
    "spawn",
    "standard_b64decode",
    "system",
    "tb_frame",
    "tb_next",
    "to_bytes",
    "unlink",
    "unhexlify",
    "urlsafe_b64decode",
    "write",
    "write_bytes",
    "write_text",
    "writelines",
}

_FORBIDDEN_API_PREFIXES = ("export", "import")
_ALLOWED_IMPORTS = {
    ("cadquery", "cq"),
    ("math", None),
    ("typing", None),
}
_PROTECTED_BINDINGS = {"build", "cq", "math", "params", "typing"}
_ALLOWED_PARAMS_ATTRIBUTES = {"copy", "get", "items", "keys", "values"}
_ALLOWED_TYPING_ATTRIBUTES = {
    "Annotated",
    "Any",
    "Callable",
    "ClassVar",
    "Collection",
    "Container",
    "Dict",
    "Final",
    "FrozenSet",
    "Generic",
    "Hashable",
    "Iterable",
    "Iterator",
    "List",
    "Literal",
    "Mapping",
    "MutableMapping",
    "MutableSequence",
    "MutableSet",
    "Optional",
    "Reversible",
    "Sequence",
    "Set",
    "Sized",
    "SupportsFloat",
    "SupportsIndex",
    "SupportsInt",
    "Tuple",
    "Type",
    "Union",
}
_CALLBACK_KEYWORD_APIS = {"max", "min", "sort", "sorted"}
_UNTRUSTED_FORBIDDEN_APIS = {"format"}
_SCALAR_TAINT_SANITIZERS = {
    "all",
    "any",
    "bool",
    "float",
    "int",
    "isinstance",
    "len",
    "range",
}
_BUILTIN_METHOD_RECEIVERS = {"dict", "str"}
_ARGUMENT_TAINT_APIS = {
    "center",
    "count",
    "difference",
    "fromkeys",
    "get",
    "index",
    "intersection",
    "join",
    "ljust",
    "lstrip",
    "partition",
    "pop",
    "removeprefix",
    "removesuffix",
    "replace",
    "rjust",
    "rpartition",
    "setdefault",
    "split",
    "splitlines",
    "strip",
    "symmetric_difference",
    "union",
    "zfill",
}
_LOCAL_CONTAINER_CONSTRUCTORS = {"dict", "list", "set", "sorted"}
_LOCAL_CONTAINER_MUTATORS = {
    "add",
    "append",
    "extend",
    "insert",
    "setdefault",
    "symmetric_difference_update",
    "update",
}
_LOCAL_CONTAINER_MUTATING_APIS = _LOCAL_CONTAINER_MUTATORS | {
    "clear",
    "difference_update",
    "discard",
    "intersection_update",
    "pop",
    "popitem",
    "remove",
    "reverse",
    "sort",
}
_FRESH_CONTAINER_APIS = {
    "copy",
    "difference",
    "intersection",
    "symmetric_difference",
    "union",
}
_SAFE_LOCAL_CONTAINER_APIS = {
    "add",
    "append",
    "clear",
    "copy",
    "count",
    "difference",
    "difference_update",
    "discard",
    "extend",
    "get",
    "index",
    "insert",
    "intersection",
    "intersection_update",
    "isdisjoint",
    "issubset",
    "issuperset",
    "items",
    "keys",
    "pop",
    "popitem",
    "remove",
    "reverse",
    "setdefault",
    "sort",
    "symmetric_difference",
    "symmetric_difference_update",
    "union",
    "update",
    "values",
}
_TAINT_PRESERVING_CONTAINER_APIS = {
    "copy",
    "difference",
    "get",
    "intersection",
    "items",
    "keys",
    "pop",
    "setdefault",
    "symmetric_difference",
    "union",
    "values",
}
_UNTRUSTED_CALLABLE_BUILTINS = {
    "abs",
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "float",
    "int",
    "isinstance",
    "len",
    "list",
    "max",
    "min",
    "range",
    "reversed",
    "round",
    "set",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
}
_PRIMITIVE_TYPE_NAMES = {
    "bool",
    "dict",
    "float",
    "int",
    "list",
    "set",
    "str",
    "tuple",
}
_ALLOWED_CQ_ROOT_CALLS = {
    "Assembly",
    "Color",
    "Location",
    "Matrix",
    "Plane",
    "Sketch",
    "Vector",
    "Workplane",
}
_CAD_ROOT_CAPABILITY_CALLS = {"Assembly", "Sketch", "Workplane"}
_AUXILIARY_CQ_ROOT_CALLS = (
    _ALLOWED_CQ_ROOT_CALLS - _CAD_ROOT_CAPABILITY_CALLS
)
_AUXILIARY_CQ_DATA_RESULT_METHODS = {"Length"}
_AUXILIARY_CQ_PRESERVING_METHODS = {"rotate"}
_ALLOWED_MATH_CALLS = {
    "acos",
    "acosh",
    "asin",
    "asinh",
    "atan",
    "atan2",
    "atanh",
    "ceil",
    "comb",
    "copysign",
    "cos",
    "cosh",
    "degrees",
    "dist",
    "erf",
    "erfc",
    "exp",
    "expm1",
    "fabs",
    "factorial",
    "floor",
    "fmod",
    "frexp",
    "fsum",
    "gamma",
    "gcd",
    "hypot",
    "isclose",
    "isfinite",
    "isinf",
    "isnan",
    "isqrt",
    "lcm",
    "ldexp",
    "lgamma",
    "log",
    "log10",
    "log1p",
    "log2",
    "modf",
    "perm",
    "pow",
    "prod",
    "radians",
    "remainder",
    "sin",
    "sinh",
    "sqrt",
    "tan",
    "tanh",
    "trunc",
}
_ALLOWED_MATH_VALUES = {"e", "inf", "nan", "pi", "tau"}
_ALLOWED_STRING_METHODS = {
    "capitalize",
    "casefold",
    "center",
    "count",
    "endswith",
    "expandtabs",
    "find",
    "index",
    "isalnum",
    "isalpha",
    "isascii",
    "isdecimal",
    "isdigit",
    "isidentifier",
    "islower",
    "isnumeric",
    "isprintable",
    "isspace",
    "istitle",
    "isupper",
    "join",
    "ljust",
    "lower",
    "lstrip",
    "partition",
    "removeprefix",
    "removesuffix",
    "replace",
    "rfind",
    "rindex",
    "rjust",
    "rpartition",
    "rsplit",
    "rstrip",
    "split",
    "splitlines",
    "startswith",
    "strip",
    "swapcase",
    "title",
    "upper",
    "zfill",
}
_ALLOWED_SCALAR_METHODS = {
    "as_integer_ratio",
    "bit_count",
    "bit_length",
    "conjugate",
    "is_integer",
}
# WHAT A CALL DOES, NOT WHETHER SOMEONE LISTED IT.
#
# This was a hand-kept allowlist of 108 names against a library exposing 300 public
# callables across its geometry classes. Measured 2026-08-06: the fluent Workplane
# API sat at 71 of 107 while the classes beneath it -- Solid, Face, Wire, Edge --
# sat near a quarter each, and the authoring prompt tells the model verbatim that
# "a keyword that does not appear here does not exist".
#
# So every prismatic cut, every free-form curve and surface, reflection, rotation,
# patterning and the whole Sketch API were unreachable. makeHelix lives on Wire and
# was withheld, which is why a bolt could only ever be a smooth cylinder -- measured
# at bounding_box_fill_ratio 0.785, exactly pi/4. An engine block came out at 0.748,
# a brick with the bores drilled through it, because a brick with bores is what
# boxes, cylinders, extrusions and holes can express.
#
# A hand-kept list of a 300-method API drifts, and it drifts SILENTLY toward less
# capability: nobody notices a method that was never added. Deriving it inverts the
# failure -- a method exists unless a reason was written down for refusing it, and a
# library upgrade adds capability rather than quietly withholding it.
#
# The deny-list is about what a call DOES. Writing or reading a file leaves the
# sandbox's purpose; returning the raw OCCT handle leaves the surface this policy
# checks. Neither is a statement about geometry, and no shape is refused here.
# Nothing CadQuery exposes is refused here.
#
# The real boundary is the OS sandbox, not this list. `_run_contained` grants
# write access to exactly one export directory and, under trust_mode
# "generated_cad", makes the repository unreadable -- so a model calling
# exportStep can only write where the host already decided it may, and reading a
# file it was never given is refused by the kernel rather than by an AST walk.
#
# Keeping a geometry deny-list on top of that bought no safety and cost the whole
# free-surface and cutting API. Measured 2026-08-06: 108 of 300 public callables
# permitted, every prismatic cut withheld, makeHelix withheld so a bolt could only
# be a smooth cylinder, and an engine block that came out a brick with bores
# because a brick with bores is what the permitted subset can express.
_DENIED_CAD_METHODS: frozenset[str] = frozenset()


# WRITTEN OUT, NOT IMPORTED.
#
# Deriving this from the installed library at import time pulled cadquery into the
# COMPILER PARENT, and `test_compiler_parent_imports_no_cadquery_or_measurement_runner`
# exists to forbid exactly that: the parent asserts "cadquery" not in sys.modules.
# The parent stages work for a contained child; importing the CAD kernel there
# defeats the separation.
#
# So the surface is recorded literally and a test holds it against the library, which
# is this repository's standing answer when a shared constant cannot cross a boundary:
# where a shared constant is impossible, a test that fails on drift is the next best
# thing. If cadquery gains or loses a public callable, that test fails and this list
# is regenerated deliberately rather than shifting under a run.
_CQ_GEOMETRY_CLASSES = frozenset(
    {
        "Workplane", "Sketch", "Assembly", "Shape", "Solid", "Face", "Wire",
        "Edge", "Vertex", "Compound", "Shell", "Vector", "Plane", "Location",
        "Matrix", "Color",
    }
)

_CADQUERY_GEOMETRY_METHODS = frozenset(
{
    "Area",
    "BoundingBox",
    "Center",
    "CenterOfBoundBox",
    "Closed",
    "CombinedCenter",
    "CombinedCenterOfBoundBox",
    "CompSolids",
    "Compounds",
    "Edges",
    "Faces",
    "IsClosed",
    "Length",
    "ShapeType",
    "Shells",
    "Solids",
    "Vertices",
    "Volume",
    "Wires",
    "XY",
    "XZ",
    "YX",
    "YZ",
    "ZX",
    "ZY",
    "add",
    "addCavity",
    "addHole",
    "addSubshape",
    "all",
    "ancestors",
    "apply",
    "arc",
    "arcCenter",
    "assemble",
    "assembleEdges",
    "back",
    "bezier",
    "bottom",
    "bounds",
    "box",
    "cast",
    "cboreHole",
    "center",
    "centerOfMass",
    "chamfer",
    "chamfer2D",
    "circle",
    "clean",
    "close",
    "combine",
    "compounds",
    "computeMass",
    "consolidateWires",
    "constrain",
    "constructOn",
    "copy",
    "copyWorkplane",
    "cross",
    "cskHole",
    "curvatureAt",
    "curvatures",
    "cut",
    "cutBlind",
    "cutEach",
    "cutThruAll",
    "cylinder",
    "delete",
    "distance",
    "distanceToLine",
    "distanceToPlane",
    "distances",
    "distribute",
    "dot",
    "dprism",
    "each",
    "eachpoint",
    "edge",
    "edges",
    "ellipse",
    "ellipseArc",
    "end",
    "endPoint",
    "export",
    "exportBin",
    "exportBrep",
    "exportStep",
    "exportStl",
    "exportSvg",
    "extend",
    "extrude",
    "extrudeLinear",
    "extrudeLinearWithRotation",
    "face",
    "faces",
    "facesIntersectedByLine",
    "fillet",
    "fillet2D",
    "filter",
    "finalize",
    "findSolid",
    "first",
    "fix",
    "front",
    "fuse",
    "geomType",
    "getAngle",
    "getSignedAngle",
    "hLine",
    "hLineTo",
    "hasPCurve",
    "hashCode",
    "hole",
    "hollow",
    "hull",
    "importBin",
    "importBrep",
    "importDXF",
    "importStep",
    "innerShells",
    "innerWires",
    "interpPlate",
    "intersect",
    "inverse",
    "invoke",
    "isEqual",
    "isInside",
    "isNull",
    "isSame",
    "isSolid",
    "isValid",
    "isoline",
    "isolines",
    "item",
    "largestDimension",
    "last",
    "left",
    "line",
    "lineTo",
    "load",
    "locate",
    "located",
    "location",
    "locationAt",
    "locations",
    "loft",
    "makeBezier",
    "makeBox",
    "makeCircle",
    "makeCompound",
    "makeCone",
    "makeCylinder",
    "makeEllipse",
    "makeFromWires",
    "makeHelix",
    "makeLine",
    "makeLoft",
    "makeNSidedSurface",
    "makePlane",
    "makePolygon",
    "makeRuledSurface",
    "makeShell",
    "makeSolid",
    "makeSphere",
    "makeSpline",
    "makeSplineApprox",
    "makeTangentArc",
    "makeText",
    "makeThreePointArc",
    "makeTorus",
    "makeVertex",
    "makeWedge",
    "map",
    "matrixOfInertia",
    "mesh",
    "mirror",
    "mirrorInPlane",
    "mirrorX",
    "mirrorY",
    "move",
    "moveTo",
    "moved",
    "multiply",
    "named",
    "newObject",
    "normal",
    "normalAt",
    "normalized",
    "normals",
    "offset",
    "offset2D",
    "outerShell",
    "outerWire",
    "paramAt",
    "parametricCurve",
    "parametricSurface",
    "params",
    "paramsLength",
    "parray",
    "placeSketch",
    "polarArray",
    "polarLine",
    "polarLineTo",
    "polygon",
    "polyline",
    "positionAt",
    "positions",
    "project",
    "projectToLine",
    "projectToPlane",
    "push",
    "pushPoints",
    "radius",
    "radiusArc",
    "rarray",
    "rect",
    "regularPolygon",
    "remove",
    "replace",
    "reset",
    "reverse",
    "revolve",
    "right",
    "rotate",
    "rotateAboutCenter",
    "rotateX",
    "rotateY",
    "rotateZ",
    "rotated",
    "sagittaArc",
    "sample",
    "save",
    "scale",
    "section",
    "segment",
    "select",
    "setOrigin2d",
    "shell",
    "shells",
    "siblings",
    "size",
    "sketch",
    "slot",
    "slot2D",
    "solid",
    "solids",
    "solve",
    "sort",
    "sphere",
    "spline",
    "splineApprox",
    "split",
    "startPoint",
    "stitch",
    "sub",
    "subtract",
    "sweep",
    "sweep_multi",
    "tag",
    "tangentArcPoint",
    "tangentAt",
    "tangents",
    "tessellate",
    "text",
    "thicken",
    "threePointArc",
    "toArcs",
    "toCompound",
    "toDir",
    "toLocalCoords",
    "toLocs",
    "toNURBS",
    "toOCC",
    "toPending",
    "toPln",
    "toPnt",
    "toSplines",
    "toSvg",
    "toTuple",
    "toVtkPolyData",
    "toWorldCoords",
    "top",
    "transform",
    "transformGeometry",
    "transformShape",
    "transformed",
    "translate",
    "transposed_list",
    "trapezoid",
    "traverse",
    "trim",
    "twistExtrude",
    "union",
    "uvBounds",
    "vLine",
    "vLineTo",
    "val",
    "vals",
    "vertex",
    "vertices",
    "wedge",
    "wire",
    "wires",
    "workplane",
    "workplaneFromTagged",
}
)


_ALLOWED_CAD_METHODS = (_CADQUERY_GEOMETRY_METHODS - _DENIED_CAD_METHODS) | {
    # PURE GEOMETRY THE POLICY USED TO WITHHOLD.
    #
    # This allowlist bounds what untrusted model-authored code may call, and that
    # fence is real. It was also, until 2026-08-06, withholding 36 of CadQuery's
    # 107 public Workplane methods -- and the authoring prompt tells the model,
    # verbatim, that "a keyword that does not appear here does not exist".
    #
    # Among the withheld: every prismatic cutting operation, every free-form curve
    # and surface, reflection, rotation, patterning, and the entire Sketch API. A
    # model that cannot call cutBlind cannot hollow a casting; one without
    # parametricCurve cannot draw an involute flank or a cam lobe; one without
    # rotateAboutCenter cannot build a 90 degree V bank. What remains is boxes,
    # cylinders, extrusions and drilled holes, which is exactly what the fleet
    # produced -- an engine block measured at bounding_box_fill_ratio 0.748, a
    # brick with the bores drilled through it.
    #
    # These are as dangerous as extrude and loft, which were always allowed: pure
    # geometry, no filesystem, no network, no process.
    #
    # STILL WITHHELD, and not for reasons of shape: export, exportSvg and toSvg
    # write files; toOCC and findSolid return the raw OCCT object, which leaves the
    # surface this policy checks rather than modelling within it.
    "cutBlind",
    "cutThruAll",
    "cutEach",
    "bezier",
    "splineApprox",
    "parametricCurve",
    "parametricSurface",
    "interpPlate",
    "mirror",
    "rotateAboutCenter",
    "slot2D",
    "polarLine",
    "polarLineTo",
    "sketch",
    "section",
    "wire",
    "consolidateWires",
    "copyWorkplane",
    "newObject",
    "largestDimension",
    "each",
    "eachpoint",
    "map",
    "apply",
    "filter",
    "sort",
    "invoke",
    "ancestors",
    "siblings",
    "compounds",
    "text",
    "Area",
    "Length",
    "Volume",
    "add",
    "all",
    "box",
    "cboreHole",
    "center",
    "chamfer",
    "circle",
    "clean",
    "close",
    "combine",
    "cone",
    "cskHole",
    "cut",
    "cylinder",
    "edges",
    "ellipse",
    "ellipseArc",
    "end",
    "extrude",
    "faces",
    "fillet",
    "first",
    "geomType",
    "hLine",
    "hLineTo",
    "hole",
    "intersect",
    "isValid",
    "item",
    "last",
    "line",
    "lineTo",
    "loft",
    "mirrorX",
    "mirrorY",
    "move",
    "moveTo",
    "offset2D",
    "placeSketch",
    "polarArray",
    "polygon",
    "polyline",
    "pushPoints",
    "radiusArc",
    "rarray",
    "rect",
    "revolve",
    "rotate",
    "sagittaArc",
    "shell",
    "shells",
    "size",
    "solids",
    "sphere",
    "spline",
    "split",
    "sweep",
    "tag",
    "tangentArcPoint",
    "threePointArc",
    "toPending",
    "transformed",
    "translate",
    "twistExtrude",
    "union",
    "vLine",
    "vLineTo",
    "val",
    "vals",
    "vertices",
    "wedge",
    "wires",
    "workplane",
    "workplaneFromTagged",
}
_CAD_DATA_RESULT_METHODS = {
    "Area",
    "Length",
    "Volume",
    "geomType",
    "isValid",
    "largestDimension",
    "size",
}
_CAD_COLLECTION_RESULT_METHODS = {"all", "vals"}
_CAD_AMBIGUOUS_RESULT_METHODS = {"val"}
_NATIVE_BRIDGE_ATTRIBUTES = {
    # `newObject` is NOT a backend escape. It is CadQuery's documented way to wrap
    # shapes back into a Workplane, and the untrusted return contract requires a
    # Workplane -- so without it every low-level constructor is unreachable in
    # practice: build a Solid with makeLoft and there is no legal way to return it.
    # The rest of this set is genuine backend: `wrapped`, `occ_impl` and `toOCC`
    # hand over the raw OCCT object, and `ctx`, `objects`, `parent` and `plane`
    # reach into builder state rather than modelling with it.
    "cast",
    "ctx",
    "objects",
    "occ_impl",
    "parent",
    "plane",
    "toOCC",
    "toSvg",
    "toVtk",
    "wrapped",
}
_CQ_PASSTHROUGH_CONSTRUCTOR_ARGUMENTS = {
    "Assembly": ({0}, {"obj"}),
    "Sketch": ({0, 2}, {"obj", "parent"}),
    "Workplane": ({2}, {"obj"}),
}
_CAD_CAPABILITY_ARGUMENTS = {
    "cut": ({0}, {"toCut"}),
    "intersect": ({0}, {"toIntersect"}),
    "placeSketch": (None, set()),
    "sweep": ({0, 8}, {"auxSpine", "path"}),
    "union": ({0}, {"toUnion"}),
}
_CAD_MAX_POSITIONAL_ARGUMENTS = {
    "cut": 1,
    "intersect": 1,
    "sweep": 9,
    "union": 1,
}
_CAD_LOGICAL_CAPABILITY_PARAMETERS = {
    "cut": ((0, "toCut", True),),
    "intersect": ((0, "toIntersect", True),),
    "sweep": ((0, "path", True), (8, "auxSpine", False)),
    "union": ((0, "toUnion", False),),
}
_CAD_OPTIONAL_CAPABILITY_ARGUMENTS = {
    ("sweep", 8),
    ("sweep", "auxSpine"),
    ("union", 0),
    ("union", "toUnion"),
}
_SUSPICIOUS_LITERAL_NAMES = {
    "__import__",
    "base64",
    "builtins",
    "compile",
    "ctypes",
    "delattr",
    "eval",
    "exec",
    "getattr",
    "globals",
    "importlib",
    "locals",
    "marshal",
    "open",
    "os",
    "pickle",
    "requests",
    "setattr",
    "socket",
    "subprocess",
    "sys",
    "urllib",
    "vars",
}
_MAX_INSPECTED_LITERAL_BYTES = MAX_SOURCE_BYTES
_MAX_CONSTANT_CACHE_CHARS = MAX_SOURCE_BYTES * 4
_ENCODED_CHARACTER_ESCAPE = re.compile(r"\\x[0-9a-fA-F]{2}")
_FORMAT_SPEC_INTEGER = re.compile(r"\d+")


def _constant_int(node: ast.AST, *, budget: int) -> int | None:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
        and abs(node.value) <= budget
    ):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(
        node.op, (ast.Add, ast.Sub, ast.Mult)
    ):
        left = _constant_int(node.left, budget=budget)
        right = _constant_int(node.right, budget=budget)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.Add):
            value = left + right
        elif isinstance(node.op, ast.Sub):
            value = left - right
        else:
            value = left * right
        return value if abs(value) <= budget else None
    return None


def _constant_text(
    node: ast.AST,
    *,
    budget: int = 4096,
    memo: dict[tuple[int, int], str | None] | None = None,
    memo_size: list[int] | None = None,
) -> str | None:
    """Fold small, side-effect-free string expressions used for obfuscation."""

    if memo is None:
        memo = {}
    if memo_size is None:
        memo_size = [0]
    key = (id(node), budget)
    if key in memo:
        return memo[key]
    memo[key] = None

    def remember(value: str | None) -> str | None:
        previous = memo.get(key)
        memo_size[0] += len(value) if value is not None else 0
        memo_size[0] -= len(previous) if previous is not None else 0
        if memo_size[0] > _MAX_CONSTANT_CACHE_CHARS:
            _reject(
                "source_too_complex",
                "constant folding exceeded its bounded cache budget",
            )
        memo[key] = value
        return value

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return remember(node.value if len(node.value) <= budget else None)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _constant_text(
            node.left, budget=budget, memo=memo, memo_size=memo_size
        )
        right = _constant_text(
            node.right, budget=budget, memo=memo, memo_size=memo_size
        )
        if left is not None and right is not None and len(left) + len(right) <= budget:
            return remember(left + right)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        left = _constant_text(
            node.left, budget=budget, memo=memo, memo_size=memo_size
        )
        if left is not None:
            string, count_node = left, node.right
        else:
            string = _constant_text(
                node.right, budget=budget, memo=memo, memo_size=memo_size
            )
            count_node = node.left
        count = _constant_int(count_node, budget=budget)
        if string is not None and count is not None and 0 <= count <= budget:
            return remember(
                string * count if len(string) * count <= budget else None
            )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        template = _constant_text(
            node.left, budget=budget, memo=memo, memo_size=memo_size
        )
        argument_nodes = (
            list(node.right.elts)
            if isinstance(node.right, (ast.List, ast.Tuple))
            else [node.right]
        )
        arguments = [
            _constant_text(
                argument, budget=budget, memo=memo, memo_size=memo_size
            )
            for argument in argument_nodes
        ]
        if template is not None and all(argument is not None for argument in arguments):
            remaining = template.replace("%s", "")
            if "%" not in remaining and template.count("%s") == len(arguments):
                pieces = template.split("%s")
                result_parts = [pieces[0]]
                for argument, piece in zip(arguments, pieces[1:]):
                    result_parts.extend((argument or "", piece))
                result = "".join(result_parts)
                return remember(result if len(result) <= budget else None)
    if isinstance(node, ast.JoinedStr):
        values: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                values.append(value.value)
                continue
            if (
                isinstance(value, ast.FormattedValue)
                and value.conversion in {-1, ord("s")}
                and value.format_spec is None
            ):
                formatted = _constant_text(
                    value.value,
                    budget=budget,
                    memo=memo,
                    memo_size=memo_size,
                )
                if formatted is not None:
                    values.append(formatted)
                    continue
            return remember(None)
        result = "".join(values)
        return remember(result if len(result) <= budget else None)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "center" and not node.keywords and 1 <= len(node.args) <= 2:
            text = _constant_text(
                node.func.value,
                budget=budget,
                memo=memo,
                memo_size=memo_size,
            )
            width = _constant_int(node.args[0], budget=budget)
            fill = (
                _constant_text(
                    node.args[1],
                    budget=budget,
                    memo=memo,
                    memo_size=memo_size,
                )
                if len(node.args) == 2
                else " "
            )
            if (
                text is not None
                and width is not None
                and 0 <= width <= budget
                and fill is not None
                and len(fill) == 1
            ):
                result = text.center(width, fill)
                return remember(result if len(result) <= budget else None)
        if node.func.attr == "join" and not node.keywords and len(node.args) == 1:
            separator = _constant_text(
                node.func.value,
                budget=budget,
                memo=memo,
                memo_size=memo_size,
            )
            collection = node.args[0]
            if separator is not None and isinstance(collection, (ast.List, ast.Tuple)):
                values = [
                    _constant_text(
                        item,
                        budget=budget,
                        memo=memo,
                        memo_size=memo_size,
                    )
                    for item in collection.elts
                ]
                if all(value is not None for value in values):
                    result = separator.join(value or "" for value in values)
                    return remember(result if len(result) <= budget else None)
        if node.func.attr != "format" or node.keywords:
            return remember(None)
        template = _constant_text(
            node.func.value,
            budget=budget,
            memo=memo,
            memo_size=memo_size,
        )
        if template is None:
            return remember(None)
        arguments: list[str] = []
        for argument_node in node.args:
            argument = _constant_text(
                argument_node,
                budget=budget,
                memo=memo,
                memo_size=memo_size,
            )
            if argument is None:
                return remember(None)
            arguments.append(argument)
        remaining = template.replace("{}", "")
        if (
            "{" in remaining
            or "}" in remaining
            or template.count("{}") != len(arguments)
        ):
            return remember(None)
        pieces = template.split("{}")
        result_parts = [pieces[0]]
        for argument, piece in zip(arguments, pieces[1:]):
            result_parts.extend((argument, piece))
        result = "".join(result_parts)
        return remember(result if len(result) <= budget else None)
    return remember(None)


def _is_suspicious_text(value: str) -> bool:
    normalized = value.casefold().strip()
    return "__" in normalized or normalized in _SUSPICIOUS_LITERAL_NAMES


def _decoded_base64_payload(value: str) -> str | None:
    """Return a dangerous payload hidden by one or more Base64 layers."""

    if not 4 <= len(value) <= _MAX_INSPECTED_LITERAL_BYTES:
        return None
    try:
        encoded = value.strip().encode("ascii")
    except UnicodeEncodeError:
        return None

    for _ in range(3):
        if len(encoded) < 4:
            return None
        padded = encoded + (b"=" * (-len(encoded) % 4))
        try:
            decoded = base64.b64decode(padded, altchars=b"-_", validate=True)
        except (binascii.Error, ValueError):
            return None
        try:
            text = decoded.decode("utf-8")
        except UnicodeDecodeError:
            return None
        normalized = text.casefold()
        if _is_suspicious_text(text) or any(
            token in normalized
            for token in (
                "__import__",
                "subprocess",
                "importlib",
                "builtins",
                "compile(",
                "ctypes",
                "from ",
                "getattr",
                "globals(",
                "import ",
                "locals(",
                "open(",
                "os.",
                "requests",
                "setattr",
                "socket",
                "sys.",
                "urllib",
                "eval(",
                "exec(",
            )
        ):
            return text
        try:
            encoded = text.strip().encode("ascii")
        except UnicodeEncodeError:
            return None
    return None


def _validate_literal_tokens(source: str) -> None:
    """Reject hex-escape spellings before AST decoding erases their spelling."""

    try:
        tokens = tokenize.generate_tokens(StringIO(source).readline)
        for token in tokens:
            if token.type != tokenize.STRING:
                continue
            if _ENCODED_CHARACTER_ESCAPE.search(token.string) is not None:
                line, column = token.start
                _reject(
                    "encoded_payload_not_allowed",
                    "hex-escaped string content is not permitted "
                    f"at line {line}, column {column + 1}",
                )
    except tokenize.TokenError as exc:
        _reject("syntax_error", f"source tokenization failed: {exc.args[0]}")


def _is_forbidden_api_name(name: str) -> bool:
    if name in _FORBIDDEN_APIS | _FORBIDDEN_BUILTINS:
        return True
    for prefix in _FORBIDDEN_API_PREFIXES:
        if not name.startswith(prefix) or len(name) == len(prefix):
            continue
        boundary = name[len(prefix)]
        if boundary == "_" or boundary.isupper():
            return True
    return False


def _attribute_root_node(node: ast.AST) -> ast.AST:
    value: ast.AST = node
    while isinstance(value, (ast.Attribute, ast.Subscript)):
        value = value.value
    return value


def _attribute_root_name(node: ast.AST) -> str | None:
    root = _attribute_root_node(node)
    return root.id if isinstance(root, ast.Name) else None


def _dynamic_import_target(node: ast.AST) -> ast.Name | None:
    """Find a dynamic import in a chained call target before API classification."""

    value = node
    while isinstance(value, (ast.Attribute, ast.Call, ast.Subscript)):
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "__import__"
        ):
            return value.func
        value = value.func if isinstance(value, ast.Call) else value.value
    return None


def _validate_ast_complexity(tree: ast.Module) -> None:
    """Bound recursive visitor work before walking attacker-controlled syntax."""

    count = 0
    stack: list[tuple[ast.AST, int]] = [(tree, 0)]
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > MAX_AST_NODES:
            _reject_at(
                node,
                "source_too_complex",
                f"source contains more than {MAX_AST_NODES} syntax nodes",
            )
        if depth > MAX_AST_DEPTH:
            _reject_at(
                node,
                "source_too_complex",
                f"syntax nesting exceeds {MAX_AST_DEPTH} levels",
            )
        stack.extend((child, depth + 1) for child in ast.iter_child_nodes(node))


def _validate_binding_name(node: ast.AST, name: str | None) -> None:
    if name is None:
        return
    if "__" in name:
        _reject_at(node, "dunder_access", f"dunder binding {name!r} is not permitted")
    if name in _FORBIDDEN_BUILTINS | _FORBIDDEN_NAMES:
        _reject_at(node, "name_not_allowed", f"binding {name!r} is not permitted")
    if name in _PROTECTED_BINDINGS:
        _reject_at(
            node,
            "protected_binding",
            f"binding {name!r} may not be reassigned or deleted",
        )


def _iter_assignment_targets(target: ast.AST) -> Iterator[ast.AST]:
    if isinstance(target, (ast.List, ast.Tuple)):
        for element in target.elts:
            yield from _iter_assignment_targets(element)
        return
    if isinstance(target, ast.Starred):
        yield from _iter_assignment_targets(target.value)
        return
    yield target


def _block_always_terminates(statements: list[ast.stmt]) -> bool:
    for statement in statements:
        if isinstance(statement, ast.Return):
            return True
        if (
            isinstance(statement, ast.If)
            and statement.orelse
            and _block_always_terminates(statement.body)
            and _block_always_terminates(statement.orelse)
        ):
            return True
    return False


def _function_local_names(function: ast.FunctionDef) -> set[str]:
    names = {
        argument.arg
        for argument in (
            *function.args.posonlyargs,
            *function.args.args,
            *function.args.kwonlyargs,
        )
    }
    if function.args.vararg is not None:
        names.add(function.args.vararg.arg)
    if function.args.kwarg is not None:
        names.add(function.args.kwarg.arg)

    stack: list[ast.AST] = list(function.body)
    while stack:
        node = stack.pop()
        if isinstance(
            node,
            (
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.DictComp,
                ast.FunctionDef,
                ast.GeneratorExp,
                ast.ListComp,
                ast.SetComp,
            ),
        ):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        stack.extend(ast.iter_child_nodes(node))
    return names


def _generated_dataset_entry(function: ast.FunctionDef) -> ast.FunctionDef | None:
    """Recognize the exact wrapper emitted by recipe-library normalization."""

    arguments = function.args
    if (
        function.name != "build"
        or [argument.arg for argument in arguments.args] != ["params"]
        or arguments.args[0].annotation is not None
        or arguments.posonlyargs
        or arguments.kwonlyargs
        or arguments.vararg is not None
        or arguments.kwarg is not None
        or arguments.defaults
        or arguments.kw_defaults
        or function.decorator_list
        or function.returns is not None
        or function.type_comment is not None
        or getattr(function, "type_params", ())
        or len(function.body) != 2
        or not isinstance(function.body[0], ast.FunctionDef)
        or not isinstance(function.body[1], ast.Return)
        or not isinstance(function.body[1].value, ast.Call)
    ):
        return None

    entry = function.body[0]
    entry_arguments = entry.args
    returned_call = function.body[1].value
    if (
        not entry.name.startswith("_dataset_entry")
        or len(entry_arguments.args) != 1
    ):
        return None
    entry_parameter = entry_arguments.args[0]
    if (
        not entry_parameter.arg.startswith("_dataset_params")
        or entry_parameter.annotation is not None
        or entry_arguments.posonlyargs
        or entry_arguments.kwonlyargs
        or entry_arguments.vararg is not None
        or entry_arguments.kwarg is not None
        or entry_arguments.defaults
        or entry_arguments.kw_defaults
        or entry.decorator_list
        or entry.returns is not None
        or entry.type_comment is not None
        or getattr(entry, "type_params", ())
        or not isinstance(returned_call.func, ast.Name)
        or returned_call.func.id != entry.name
        or len(returned_call.args) != 1
        or not isinstance(returned_call.args[0], ast.Name)
        or returned_call.args[0].id != "params"
        or returned_call.keywords
    ):
        return None
    return entry


def _is_passive_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(
        node.op, (ast.Invert, ast.UAdd, ast.USub)
    ):
        return _is_passive_literal(node.operand)
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return all(
            not isinstance(element, ast.Starred)
            and _is_passive_literal(element)
            for element in node.elts
        )
    if isinstance(node, ast.Dict):
        return all(
            key is not None
            and _is_passive_literal(key)
            and _is_passive_literal(value)
            for key, value in zip(node.keys, node.values)
        )
    return False


def _is_passive_annotation(node: ast.AST) -> bool:
    if _is_passive_literal(node):
        return True
    if isinstance(node, ast.Name):
        return node.id in _PRIMITIVE_TYPE_NAMES
    if isinstance(node, ast.Attribute):
        return (
            isinstance(node.value, ast.Name)
            and (
                (
                    node.value.id == "typing"
                    and node.attr in _ALLOWED_TYPING_ATTRIBUTES
                )
                or (
                    node.value.id == "cq"
                    and node.attr in _ALLOWED_CQ_ROOT_CALLS
                )
            )
        )
    if isinstance(node, ast.Subscript):
        return _is_passive_annotation(node.value) and _is_passive_annotation(
            node.slice
        )
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return all(_is_passive_annotation(element) for element in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            key is not None
            and _is_passive_annotation(key)
            and _is_passive_annotation(value)
            for key, value in zip(node.keys, node.values)
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _is_passive_annotation(node.left) and _is_passive_annotation(
            node.right
        )
    return False


class _PolicyVisitor(ast.NodeVisitor):
    def __init__(self, *, policy: SourcePolicy):
        self.policy = policy
        self._function_depth = 0
        self._generated_dataset_entry_ids: set[int] = set()
        self._generated_dataset_entry_depth = 0
        self._annotation_depth = 0
        self._imported_names: set[str] = set()
        self._typing_imported = False
        self._function_local_names: set[str] = set()
        # Lambdas appearing directly in a call's arguments, by node identity. A
        # lambda anywhere else is indirection rather than an operand.
        self._call_argument_lambdas: set[int] = set()
        self._bound_local_names = {"params"}
        self._comprehension_scopes: list[set[str]] = []
        self._permitted_name_load_nodes: set[int] = set()
        self._direct_call_target_nodes: set[int] = set()
        self._analysis_fuel = MAX_AST_NODES * 16
        self._tainted_names = {"params"}
        self._data_only_names = {"params"}
        self._cad_capability_names: set[str] = set()
        self._cad_maybe_capability_names: set[str] = set()
        self._auxiliary_cq_maybe_names: set[str] = set()
        self._local_container_names: set[str] = set()
        self._container_aliases: dict[str, set[int]] = {}
        self._next_container_id = 1
        self._container_site_ids: dict[int, int] = {}
        self._expression_taint_cache: dict[int, bool] = {}
        self._expression_data_only_cache: dict[int, bool] = {}
        self._expression_cad_maybe_cache: dict[int, bool] = {}
        self._expression_auxiliary_cq_maybe_cache: dict[int, bool] = {}
        self._active_iterator_object_ids: list[set[int]] = []
        self._constant_text_cache: dict[tuple[int, int], str | None] = {}
        self._constant_text_cache_size = [0]

    def _snapshot_provenance(
        self,
    ) -> tuple[
        set[str],
        set[str],
        dict[str, set[int]],
        set[str],
        set[str],
        set[str],
        set[str],
        set[str],
    ]:
        self._charge_analysis_work(
            len(self._tainted_names)
            + len(self._data_only_names)
            + len(self._cad_capability_names)
            + len(self._cad_maybe_capability_names)
            + len(self._bound_local_names)
            + len(self._auxiliary_cq_maybe_names)
            + len(self._local_container_names)
            + sum(
                1 + len(object_ids)
                for object_ids in self._container_aliases.values()
            )
        )
        return (
            set(self._tainted_names),
            set(self._local_container_names),
            {
                name: set(aliases)
                for name, aliases in self._container_aliases.items()
            },
            set(self._data_only_names),
            set(self._cad_capability_names),
            set(self._cad_maybe_capability_names),
            set(self._bound_local_names),
            set(self._auxiliary_cq_maybe_names),
        )

    def _restore_provenance(
        self,
        state: tuple[
            set[str],
            set[str],
            dict[str, set[int]],
            set[str],
            set[str],
            set[str],
            set[str],
            set[str],
        ],
    ) -> None:
        self._charge_analysis_work(
            len(state[0])
            + len(state[1])
            + len(state[3])
            + len(state[4])
            + len(state[5])
            + len(state[6])
            + len(state[7])
            + sum(1 + len(object_ids) for object_ids in state[2].values())
        )
        (
            tainted,
            local,
            aliases,
            data_only,
            cad_capabilities,
            cad_maybe_capabilities,
            bound_local_names,
            auxiliary_cq_maybe_names,
        ) = state
        self._tainted_names = set(tainted)
        self._data_only_names = set(data_only)
        self._cad_capability_names = set(cad_capabilities)
        self._cad_maybe_capability_names = (
            set(cad_maybe_capabilities) | self._cad_capability_names
        )
        self._bound_local_names = set(bound_local_names)
        self._auxiliary_cq_maybe_names = set(auxiliary_cq_maybe_names)
        self._local_container_names = set(local)
        self._container_aliases = {
            name: set(neighbors) for name, neighbors in aliases.items()
        }

    def _join_provenance(
        self,
        *states: tuple[
            set[str],
            set[str],
            dict[str, set[int]],
            set[str],
            set[str],
            set[str],
            set[str],
            set[str],
        ],
    ) -> tuple[
        set[str],
        set[str],
        dict[str, set[int]],
        set[str],
        set[str],
        set[str],
        set[str],
        set[str],
    ]:
        self._charge_analysis_work(
            sum(
                len(state[0])
                + len(state[1])
                + len(state[3])
                + len(state[4])
                + len(state[5])
                + len(state[6])
                + len(state[7])
                + sum(1 + len(object_ids) for object_ids in state[2].values())
                for state in states
            )
        )
        tainted = set().union(*(state[0] for state in states))
        data_only = set.intersection(*(set(state[3]) for state in states))
        cad_capabilities = set.intersection(
            *(set(state[4]) for state in states)
        )
        cad_maybe_capabilities = set.union(
            *(set(state[5]) for state in states)
        )
        cad_maybe_capabilities.update(cad_capabilities)
        bound_local_names = set.intersection(
            *(set(state[6]) for state in states)
        )
        auxiliary_cq_maybe_names = set.union(
            *(set(state[7]) for state in states)
        )
        possible_local = set().union(*(state[1] for state in states))
        local = set.intersection(*(set(state[1]) for state in states))
        tainted.update(possible_local - local)
        aliases: dict[str, set[int]] = {}
        for name in local:
            possible_ids = set().union(
                *(state[2].get(name, set()) for state in states)
            )
            if possible_ids:
                aliases[name] = possible_ids
        impure_object_ids = set().union(
            *(
                object_ids
                for name, object_ids in aliases.items()
                if name not in data_only
            )
        )
        for name, object_ids in aliases.items():
            if object_ids & impure_object_ids:
                data_only.discard(name)
        return (
            tainted,
            local,
            aliases,
            data_only,
            cad_capabilities,
            cad_maybe_capabilities,
            bound_local_names,
            auxiliary_cq_maybe_names,
        )

    def _charge_analysis_work(self, amount: int = 1) -> None:
        self._analysis_fuel -= amount
        if self._analysis_fuel < 0:
            _reject(
                "source_too_complex",
                "policy analysis exceeded its bounded work budget",
            )

    def visit(self, node: ast.AST) -> object | None:
        self._charge_analysis_work()
        if self.policy == "untrusted_recipe":
            if isinstance(node, _FORBIDDEN_NODES):
                _reject_at(
                    node,
                    "node_not_allowed",
                    f"{type(node).__name__} is not permitted",
                )
            if type(node) not in _ALLOWED_UNTRUSTED_NODE_TYPES:
                _reject_at(
                    node,
                    "unknown_syntax_not_allowed",
                    f"unrecognized syntax node {type(node).__name__} is not permitted",
                )
        return super().visit(node)

    @staticmethod
    def _typing_cast_value(node: ast.AST) -> ast.AST | None:
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "typing"
            and node.func.attr == "cast"
            and len(node.args) == 2
            and not node.keywords
        ):
            return node.args[1]
        return None

    def _unwrap_typing_cast(self, node: ast.AST) -> ast.AST:
        current = node
        while True:
            cast_value = self._typing_cast_value(current)
            if cast_value is None:
                return current
            self._charge_analysis_work()
            current = cast_value

    def _expression_is_cad_capability(self, node: ast.AST) -> bool:
        self._charge_analysis_work()
        cast_value = self._typing_cast_value(node)
        if cast_value is not None:
            return self._expression_is_cad_capability(cast_value)
        if isinstance(node, ast.Name):
            return node.id in self._cad_capability_names
        if isinstance(node, ast.IfExp):
            return self._expression_is_cad_capability(
                node.body
            ) and self._expression_is_cad_capability(node.orelse)
        if isinstance(node, ast.BoolOp):
            return bool(node.values) and all(
                self._expression_is_cad_capability(value)
                for value in node.values
            )
        if not isinstance(node, ast.Call) or not isinstance(
            node.func, ast.Attribute
        ):
            return False
        if (
            isinstance(node.func.value, ast.Name)
            and node.func.value.id == "cq"
        ):
            return node.func.attr in _CAD_ROOT_CAPABILITY_CALLS
        if node.func.attr in (
            _CAD_DATA_RESULT_METHODS
            | _CAD_COLLECTION_RESULT_METHODS
            | _CAD_AMBIGUOUS_RESULT_METHODS
        ):
            return False
        return (
            node.func.attr in _ALLOWED_CAD_METHODS
            and self._expression_is_cad_capability(node.func.value)
        )

    def _expression_may_be_cad_capability(self, node: ast.AST) -> bool:
        """Conservatively track values that may carry CAD authority."""

        self._charge_analysis_work()
        cast_value = self._typing_cast_value(node)
        if cast_value is not None:
            return self._expression_may_be_cad_capability(cast_value)
        if isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ) and id(node) in self._expression_cad_maybe_cache:
            return self._expression_cad_maybe_cache[id(node)]
        if isinstance(node, ast.Name):
            return node.id in self._cad_maybe_capability_names
        if isinstance(node, ast.Starred):
            return self._expression_may_be_cad_capability(node.value)
        if isinstance(node, ast.Subscript):
            return self._expression_may_be_cad_capability(node.value)
        if isinstance(node, ast.Slice):
            return any(
                part is not None
                and self._expression_may_be_cad_capability(part)
                for part in (node.lower, node.upper, node.step)
            )
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            return any(
                self._expression_may_be_cad_capability(element)
                for element in node.elts
            )
        if isinstance(node, ast.Dict):
            return any(
                (key is not None and self._expression_may_be_cad_capability(key))
                or self._expression_may_be_cad_capability(value)
                for key, value in zip(node.keys, node.values)
            )
        if isinstance(node, ast.IfExp):
            return self._expression_may_be_cad_capability(
                node.body
            ) or self._expression_may_be_cad_capability(node.orelse)
        if isinstance(node, ast.BoolOp):
            return any(
                self._expression_may_be_cad_capability(value)
                for value in node.values
            )
        if isinstance(node, ast.BinOp):
            return self._expression_may_be_cad_capability(
                node.left
            ) or self._expression_may_be_cad_capability(node.right)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._expression_may_be_cad_capability(node.elt)
        if isinstance(node, ast.DictComp):
            return self._expression_may_be_cad_capability(
                node.key
            ) or self._expression_may_be_cad_capability(node.value)
        if not isinstance(node, ast.Call):
            return False
        if isinstance(node.func, ast.Name):
            return any(
                self._expression_may_be_cad_capability(argument)
                for argument in node.args
            ) or any(
                self._expression_may_be_cad_capability(keyword.value)
                for keyword in node.keywords
            )
        if not isinstance(node.func, ast.Attribute):
            return False
        receiver = node.func.value
        if isinstance(receiver, ast.Name) and receiver.id == "cq":
            return node.func.attr in _CAD_ROOT_CAPABILITY_CALLS
        if node.func.attr in _CAD_DATA_RESULT_METHODS:
            return False
        return (
            node.func.attr in (
                _ALLOWED_CAD_METHODS | _CAD_COLLECTION_RESULT_METHODS
            )
            and self._expression_may_be_cad_capability(receiver)
        )

    def _expression_may_be_auxiliary_cq_value(self, node: ast.AST) -> bool:
        """Track auxiliary CadQuery wrappers without granting geometry authority."""

        self._charge_analysis_work()
        cast_value = self._typing_cast_value(node)
        if cast_value is not None:
            return self._expression_may_be_auxiliary_cq_value(cast_value)
        if isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ) and id(node) in self._expression_auxiliary_cq_maybe_cache:
            return self._expression_auxiliary_cq_maybe_cache[id(node)]
        if isinstance(node, ast.Name):
            return node.id in self._auxiliary_cq_maybe_names
        if isinstance(node, ast.Starred):
            return self._expression_may_be_auxiliary_cq_value(node.value)
        if isinstance(node, ast.Subscript):
            return self._expression_may_be_auxiliary_cq_value(node.value)
        if isinstance(node, ast.Slice):
            return any(
                part is not None
                and self._expression_may_be_auxiliary_cq_value(part)
                for part in (node.lower, node.upper, node.step)
            )
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            return any(
                self._expression_may_be_auxiliary_cq_value(element)
                for element in node.elts
            )
        if isinstance(node, ast.Dict):
            return any(
                (
                    key is not None
                    and self._expression_may_be_auxiliary_cq_value(key)
                )
                or self._expression_may_be_auxiliary_cq_value(value)
                for key, value in zip(node.keys, node.values)
            )
        if isinstance(node, ast.IfExp):
            return self._expression_may_be_auxiliary_cq_value(
                node.body
            ) or self._expression_may_be_auxiliary_cq_value(node.orelse)
        if isinstance(node, ast.BoolOp):
            return any(
                self._expression_may_be_auxiliary_cq_value(value)
                for value in node.values
            )
        if isinstance(node, ast.UnaryOp):
            return self._expression_may_be_auxiliary_cq_value(node.operand)
        if isinstance(node, ast.BinOp):
            return self._expression_may_be_auxiliary_cq_value(
                node.left
            ) or self._expression_may_be_auxiliary_cq_value(node.right)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self._expression_may_be_auxiliary_cq_value(node.elt)
        if isinstance(node, ast.DictComp):
            return self._expression_may_be_auxiliary_cq_value(
                node.key
            ) or self._expression_may_be_auxiliary_cq_value(node.value)
        if not isinstance(node, ast.Call):
            return False
        if isinstance(node.func, ast.Name):
            return any(
                self._expression_may_be_auxiliary_cq_value(argument)
                for argument in node.args
            ) or any(
                self._expression_may_be_auxiliary_cq_value(keyword.value)
                for keyword in node.keywords
            )
        if not isinstance(node.func, ast.Attribute):
            return False
        receiver = node.func.value
        if isinstance(receiver, ast.Name) and receiver.id == "cq":
            return node.func.attr in _AUXILIARY_CQ_ROOT_CALLS
        if node.func.attr in _CAD_DATA_RESULT_METHODS:
            return False
        return (
            node.func.attr in _AUXILIARY_CQ_PRESERVING_METHODS
            and self._expression_may_be_auxiliary_cq_value(receiver)
        )

    def _expression_may_invoke_cq_protocol(self, node: ast.AST) -> bool:
        return self._expression_may_be_cad_capability(
            node
        ) or self._expression_may_be_auxiliary_cq_value(node)

    def _expression_is_tainted(self, node: ast.AST) -> bool:
        self._charge_analysis_work()
        cast_value = self._typing_cast_value(node)
        if cast_value is not None:
            return self._expression_is_tainted(cast_value)
        cached = self._expression_taint_cache.get(id(node))
        if cached is not None:
            return cached
        if isinstance(node, ast.Name) and node.id in self._tainted_names:
            return True
        if isinstance(node, ast.Subscript):
            return self._expression_is_tainted(
                node.value
            ) or self._expression_is_tainted(node.slice)
        if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.Tuple)) and (
            self._references_local_container(node)
        ):
            return True
        if isinstance(node, ast.BoolOp):
            value_data = [
                self._expression_is_data_only(value) for value in node.values
            ]
            if (any(value_data) and not all(value_data)) or (
                self._references_local_container(node)
            ):
                return True
        if isinstance(node, ast.IfExp):
            if (
                self._expression_is_data_only(node.test)
                and not (
                    self._expression_is_data_only(node.body)
                    and self._expression_is_data_only(node.orelse)
                )
            ) or self._references_local_container(node):
                return True
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in _SCALAR_TAINT_SANITIZERS:
                    return False
                if node.func.id in {
                    "dict",
                    "enumerate",
                    "list",
                    "max",
                    "min",
                    "reversed",
                    "set",
                    "sorted",
                    "tuple",
                    "zip",
                } and self._references_local_container(node):
                    return True
                return any(
                    self._expression_is_tainted(argument) for argument in node.args
                ) or any(
                    self._expression_is_tainted(keyword.value)
                    for keyword in node.keywords
                )
            if isinstance(node.func, ast.Attribute):
                receiver_tainted = self._expression_is_tainted(node.func.value)
                if receiver_tainted:
                    return True
                if node.func.attr in _ARGUMENT_TAINT_APIS:
                    return any(
                        self._expression_is_tainted(argument)
                        for argument in node.args
                    ) or any(
                        self._expression_is_tainted(keyword.value)
                        for keyword in node.keywords
                    )
                if (
                    node.func.attr in {"items", "keys", "values"}
                    and self._expression_is_local_container(node.func.value)
                ):
                    return True
                if (
                    node.func.attr == "fromkeys"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "dict"
                ):
                    return self._references_local_container(node) or any(
                        self._expression_is_tainted(argument)
                        for argument in node.args
                    ) or any(
                        self._expression_is_tainted(keyword.value)
                        for keyword in node.keywords
                    )
                if (
                    node.func.attr in _TAINT_PRESERVING_CONTAINER_APIS
                    and self._expression_is_local_container(node.func.value)
                ):
                    return any(
                        self._expression_is_tainted(argument)
                        for argument in node.args
                    ) or any(
                        self._expression_is_tainted(keyword.value)
                        for keyword in node.keywords
                    )
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id in _BUILTIN_METHOD_RECEIVERS
                ) or isinstance(
                    node.func.value,
                    (ast.Constant, ast.Dict, ast.List, ast.Set, ast.Tuple),
                ):
                    return any(
                        self._expression_is_tainted(argument)
                        for argument in node.args
                    ) or any(
                        self._expression_is_tainted(keyword.value)
                        for keyword in node.keywords
                    )
                # CadQuery/math method results are library-owned capabilities;
                # data-receiver method results preserve the receiver's taint.
                return False
        return any(
            self._expression_is_tainted(child) for child in ast.iter_child_nodes(node)
        )

    def _references_local_container(self, node: ast.AST) -> bool:
        for item in ast.walk(node):
            self._charge_analysis_work()
            if (
                isinstance(item, ast.Name)
                and isinstance(item.ctx, ast.Load)
                and item.id in self._local_container_names
            ):
                return True
        return False

    def _expression_is_data_only(self, node: ast.AST) -> bool:
        self._charge_analysis_work()
        cast_value = self._typing_cast_value(node)
        if cast_value is not None:
            return self._expression_is_data_only(cast_value)
        if isinstance(node, (ast.DictComp, ast.ListComp, ast.SetComp)):
            return self._expression_data_only_cache.get(id(node), False)
        if isinstance(node, ast.Name):
            return node.id in self._data_only_names
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Subscript):
            return self._expression_is_data_only(
                node.value
            ) and self._expression_is_data_only(node.slice)
        if isinstance(node, ast.Slice):
            return all(
                part is None or self._expression_is_data_only(part)
                for part in (node.lower, node.upper, node.step)
            )
        if isinstance(node, ast.Starred):
            return self._expression_is_data_only(node.value)
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
            return all(self._expression_is_data_only(item) for item in node.elts)
        if isinstance(node, ast.Dict):
            return all(
                (key is None or self._expression_is_data_only(key))
                and self._expression_is_data_only(value)
                for key, value in zip(node.keys, node.values)
            )
        if isinstance(node, ast.UnaryOp):
            return self._expression_is_data_only(node.operand)
        if isinstance(node, ast.BinOp):
            return self._expression_is_data_only(
                node.left
            ) and self._expression_is_data_only(node.right)
        if isinstance(node, ast.BoolOp):
            return all(self._expression_is_data_only(value) for value in node.values)
        if isinstance(node, ast.Compare):
            return self._expression_is_data_only(node.left) and all(
                self._expression_is_data_only(comparator)
                for comparator in node.comparators
            )
        if isinstance(node, ast.IfExp):
            return (
                self._expression_is_data_only(node.body)
                and self._expression_is_data_only(node.orelse)
            )
        if isinstance(node, ast.JoinedStr):
            return all(
                isinstance(value, ast.Constant)
                or (
                    isinstance(value, ast.FormattedValue)
                    and self._expression_is_data_only(value.value)
                )
                for value in node.values
            )
        if isinstance(node, ast.Attribute):
            return (
                isinstance(node.value, ast.Name)
                and node.value.id == "math"
                and node.attr in _ALLOWED_MATH_VALUES
            )
        if not isinstance(node, ast.Call):
            return False

        arguments_are_data = all(
            self._expression_is_data_only(argument) for argument in node.args
        ) and all(
            self._expression_is_data_only(keyword.value)
            for keyword in node.keywords
        )
        if isinstance(node.func, ast.Name):
            if node.func.id in _SCALAR_TAINT_SANITIZERS | {"str"}:
                return True
            return (
                node.func.id
                in {
                    "abs",
                    "all",
                    "any",
                    "bool",
                    "dict",
                    "enumerate",
                    "float",
                    "int",
                    "len",
                    "list",
                    "max",
                    "min",
                    "range",
                    "reversed",
                    "round",
                    "set",
                    "sorted",
                    "str",
                    "sum",
                    "tuple",
                    "zip",
                }
                and arguments_are_data
            )
        if not isinstance(node.func, ast.Attribute):
            return False
        if (
            isinstance(node.func.value, ast.Name)
            and node.func.value.id == "math"
            and node.func.attr in _ALLOWED_MATH_CALLS
        ):
            return arguments_are_data
        if (
            isinstance(node.func.value, ast.Name)
            and node.func.value.id == "dict"
            and node.func.attr == "fromkeys"
        ):
            return arguments_are_data
        if node.func.attr in _CAD_DATA_RESULT_METHODS:
            return True
        return (
            self._expression_is_data_only(node.func.value)
            and node.func.attr
            in (
                _ALLOWED_PARAMS_ATTRIBUTES
                | _ALLOWED_SCALAR_METHODS
                | _ALLOWED_STRING_METHODS
                | _SAFE_LOCAL_CONTAINER_APIS
            )
            and arguments_are_data
        )

    def _container_root_name(self, node: ast.AST) -> str | None:
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        return node.id if isinstance(node, ast.Name) else None

    def _expression_is_local_container(self, node: ast.AST) -> bool:
        self._charge_analysis_work()
        cast_value = self._typing_cast_value(node)
        if cast_value is not None:
            return self._expression_is_local_container(cast_value)
        if isinstance(
            node,
            (ast.Dict, ast.DictComp, ast.List, ast.ListComp, ast.Set, ast.SetComp),
        ):
            return True
        if isinstance(node, ast.Name):
            return node.id in self._local_container_names
        if isinstance(node, ast.BinOp) and isinstance(
            node.op, (ast.Add, ast.BitAnd, ast.BitOr, ast.BitXor, ast.Sub)
        ):
            left_local = self._expression_is_local_container(node.left)
            right_local = self._expression_is_local_container(node.right)
            return (
                left_local
                and (
                    right_local or self._expression_is_data_only(node.right)
                )
            ) or (
                right_local
                and self._expression_is_data_only(node.left)
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            left_local = self._expression_is_local_container(node.left)
            right_local = self._expression_is_local_container(node.right)
            left_count = isinstance(node.left, ast.Constant) and isinstance(
                node.left.value, int
            )
            right_count = isinstance(node.right, ast.Constant) and isinstance(
                node.right.value, int
            )
            if isinstance(node.left, ast.Call) and isinstance(node.left.func, ast.Name):
                left_count = node.left.func.id in {"int", "len"}
            if isinstance(node.right, ast.Call) and isinstance(node.right.func, ast.Name):
                right_count = node.right.func.id in {"int", "len"}
            return (
                left_local
                and (right_count or self._expression_is_tainted(node.right))
            ) or (
                right_local
                and (left_count or self._expression_is_tainted(node.left))
            )
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            return self._expression_is_local_container(
                node.value
            ) or self._expression_is_data_only(node.value)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            return node.func.id in _LOCAL_CONTAINER_CONSTRUCTORS
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                node.func.attr == "fromkeys"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "dict"
            ):
                return True
            return node.func.attr in _FRESH_CONTAINER_APIS and (
                self._expression_is_local_container(node.func.value)
                or self._expression_is_data_only(node.func.value)
            )
        return False

    def _container_alias_component(self, names: set[str]) -> set[str]:
        component = set(names)
        object_ids = set().union(
            *(self._container_aliases.get(name, set()) for name in names)
        )
        if not object_ids:
            return component
        changed = True
        while changed:
            self._charge_analysis_work(len(self._container_aliases))
            changed = False
            for candidate, candidate_ids in self._container_aliases.items():
                if candidate in component or not candidate_ids & object_ids:
                    continue
                component.add(candidate)
                new_ids = candidate_ids - object_ids
                if new_ids:
                    object_ids.update(new_ids)
                    changed = True
        return component

    def _container_id_for_site(self, node: ast.AST) -> int:
        key = id(node)
        container_id = self._container_site_ids.get(key)
        if container_id is None:
            container_id = self._next_container_id
            self._next_container_id += 1
            self._container_site_ids[key] = container_id
        return container_id

    def _link_container_aliases(
        self,
        names: set[str],
        *,
        fresh_site: ast.AST | None = None,
        object_ids: set[int] | None = None,
    ) -> None:
        component = self._container_alias_component(names)
        component.intersection_update(self._local_container_names)
        linked_object_ids = set().union(
            *(self._container_aliases.get(name, set()) for name in component)
        )
        if object_ids:
            linked_object_ids.update(object_ids)
        if not linked_object_ids:
            if fresh_site is not None:
                linked_object_ids = {self._container_id_for_site(fresh_site)}
            else:
                linked_object_ids = {self._next_container_id}
                self._next_container_id += 1
        self._charge_analysis_work(
            len(component) * max(1, len(linked_object_ids))
        )
        for name in component:
            self._container_aliases[name] = set(linked_object_ids)

    def _clear_local_container_binding(self, name: str) -> None:
        self._local_container_names.discard(name)
        self._container_aliases.pop(name, None)

    def _discard_data_only_aliases(self, name: str) -> None:
        self._data_only_names.difference_update(
            self._container_alias_component({name})
        )

    def _taint_container_name(self, name: str) -> None:
        self._tainted_names.update(self._container_alias_component({name}))

    def _bind_assignment_targets(
        self, targets: list[ast.AST], value: ast.AST
    ) -> None:
        specs: list[
            tuple[str, bool, bool, bool, set[str], set[int]]
        ] = []
        fresh_sites: dict[str, ast.AST] = {}
        chained_assignment = False

        def collect(target: ast.AST, source: ast.AST) -> None:
            if isinstance(target, ast.Name):
                local = self._expression_is_local_container(source)
                tainted = self._expression_is_tainted(source)
                data_only = self._expression_is_data_only(source)
                aliases: set[str] = set()
                object_ids: set[int] = set()
                alias_source = self._unwrap_typing_cast(source)
                if (
                    local
                    and isinstance(alias_source, ast.Name)
                    and alias_source.id in self._local_container_names
                ):
                    aliases = self._container_alias_component({alias_source.id})
                    object_ids = set().union(
                        *(
                            self._container_aliases.get(alias, set())
                            for alias in aliases
                        )
                    )
                elif local:
                    fresh_sites[target.id] = source
                specs.append(
                    (
                        target.id,
                        local,
                        tainted,
                        data_only,
                        aliases,
                        object_ids,
                    )
                )
                return
            if isinstance(target, ast.Starred):
                for item in _iter_assignment_targets(target.value):
                    if isinstance(item, ast.Name):
                        specs.append(
                            (
                                item.id,
                                True,
                                self._expression_is_tainted(source),
                                self._expression_is_data_only(source),
                                set(),
                                set(),
                            )
                        )
                        fresh_sites[item.id] = target
                return
            if isinstance(target, (ast.List, ast.Tuple)):
                if (
                    isinstance(source, (ast.List, ast.Tuple))
                    and len(target.elts) == len(source.elts)
                    and not any(isinstance(item, ast.Starred) for item in target.elts)
                ):
                    for item, item_source in zip(target.elts, source.elts):
                        collect(item, item_source)
                    return
                tainted = self._expression_is_tainted(source)
                data_only = self._expression_is_data_only(source)
                for item in target.elts:
                    if isinstance(item, ast.Starred):
                        collect(item, source)
                        continue
                    for nested in _iter_assignment_targets(item):
                        if isinstance(nested, ast.Name):
                            specs.append(
                                (
                                    nested.id,
                                    False,
                                    tainted,
                                    data_only,
                                    set(),
                                    set(),
                                )
                            )

        if len(targets) > 1 and all(isinstance(target, ast.Name) for target in targets):
            chained_assignment = True
            local = self._expression_is_local_container(value)
            tainted = self._expression_is_tainted(value)
            data_only = self._expression_is_data_only(value)
            aliases: set[str] = set()
            object_ids: set[int] = set()
            alias_source = self._unwrap_typing_cast(value)
            if (
                local
                and isinstance(alias_source, ast.Name)
                and alias_source.id in self._local_container_names
            ):
                aliases = self._container_alias_component({alias_source.id})
                object_ids = set().union(
                    *(
                        self._container_aliases.get(alias, set())
                        for alias in aliases
                    )
                )
            names = {target.id for target in targets if isinstance(target, ast.Name)}
            for name in names:
                specs.append(
                    (
                        name,
                        local,
                        tainted,
                        data_only,
                        aliases | names,
                        object_ids,
                    )
                )
                if local and not aliases:
                    fresh_sites[name] = value
        else:
            for target in targets:
                collect(target, value)

        if not chained_assignment:
            last_specs: dict[
                str, tuple[str, bool, bool, bool, set[str], set[int]]
            ] = {}
            for spec in specs:
                last_specs[spec[0]] = spec
            specs = list(last_specs.values())

        names = {name for name, _, _, _, _, _ in specs}
        for name in names:
            self._tainted_names.discard(name)
            self._data_only_names.discard(name)
            self._clear_local_container_binding(name)

        local_by_name = {
            name: local for name, local, _, _, _, _ in specs
        }
        for name, local in local_by_name.items():
            if local:
                self._local_container_names.add(name)
        if chained_assignment:
            aliases = set().union(
                *(
                    spec_aliases
                    for _, local, _, _, spec_aliases, _ in specs
                    if local
                )
            )
            linked_object_ids = set().union(
                *(
                    object_ids
                    for _, local, _, _, _, object_ids in specs
                    if local
                )
            )
            if any(local for _, local, _, _, _, _ in specs):
                self._link_container_aliases(
                    names | aliases,
                    fresh_site=value if not linked_object_ids else None,
                    object_ids=linked_object_ids,
                )
        else:
            for name, local, _, _, aliases, object_ids in specs:
                if local:
                    self._link_container_aliases(
                        {name, *(aliases - names)},
                        fresh_site=fresh_sites.get(name),
                        object_ids=object_ids,
                    )
        for name, local, tainted, data_only, _, _ in specs:
            if data_only and not local:
                self._data_only_names.add(name)
            if not tainted:
                continue
            if name in self._local_container_names:
                self._taint_container_name(name)
            else:
                self._tainted_names.add(name)

    def _bind_cad_capability_targets(
        self, targets: list[ast.AST], value: ast.AST
    ) -> None:
        bindings: list[tuple[str, bool, bool, bool]] = []

        def collect(target: ast.AST, source: ast.AST) -> None:
            if isinstance(target, ast.Name):
                bindings.append(
                    (
                        target.id,
                        self._expression_is_cad_capability(source),
                        self._expression_may_be_cad_capability(source),
                        self._expression_may_be_auxiliary_cq_value(source),
                    )
                )
                return
            if isinstance(target, ast.Starred):
                for item in _iter_assignment_targets(target.value):
                    if isinstance(item, ast.Name):
                        bindings.append(
                            (
                                item.id,
                                False,
                                self._expression_may_be_cad_capability(source),
                                self._expression_may_be_auxiliary_cq_value(
                                    source
                                ),
                            )
                        )
                return
            if isinstance(target, (ast.List, ast.Tuple)):
                if (
                    isinstance(source, (ast.List, ast.Tuple))
                    and len(target.elts) == len(source.elts)
                    and not any(
                        isinstance(item, ast.Starred) for item in target.elts
                    )
                ):
                    for item, item_source in zip(target.elts, source.elts):
                        collect(item, item_source)
                    return
                may_be_capability = self._expression_may_be_cad_capability(
                    source
                )
                may_be_auxiliary = self._expression_may_be_auxiliary_cq_value(
                    source
                )
                for item in _iter_assignment_targets(target):
                    if isinstance(item, ast.Name):
                        bindings.append(
                            (item.id, False, may_be_capability, may_be_auxiliary)
                        )

        if len(targets) > 1 and all(
            isinstance(target, ast.Name) for target in targets
        ):
            capability = self._expression_is_cad_capability(value)
            may_be_capability = self._expression_may_be_cad_capability(value)
            may_be_auxiliary = self._expression_may_be_auxiliary_cq_value(value)
            bindings.extend(
                (target.id, capability, may_be_capability, may_be_auxiliary)
                for target in targets
                if isinstance(target, ast.Name)
            )
        else:
            for target in targets:
                collect(target, value)

        final_bindings = {
            name: (capability, may_be_capability, may_be_auxiliary)
            for name, capability, may_be_capability, may_be_auxiliary in bindings
        }
        self._cad_capability_names.difference_update(final_bindings)
        self._cad_maybe_capability_names.difference_update(final_bindings)
        self._auxiliary_cq_maybe_names.difference_update(final_bindings)
        self._cad_capability_names.update(
            name
            for name, (capability, _, _) in final_bindings.items()
            if capability
        )
        self._cad_maybe_capability_names.update(
            name
            for name, (_, may_be_capability, _) in final_bindings.items()
            if may_be_capability
        )
        self._auxiliary_cq_maybe_names.update(
            name
            for name, (_, _, may_be_auxiliary) in final_bindings.items()
            if may_be_auxiliary
        )

    def _mark_local_targets_bound(self, targets: list[ast.AST]) -> None:
        if self.policy != "untrusted_recipe":
            return
        self._bound_local_names.update(
            item.id
            for target in targets
            for item in _iter_assignment_targets(target)
            if isinstance(item, ast.Name)
        )

    def _bind_iteration_target(
        self, target: ast.AST, *, tainted: bool, data_only: bool
    ) -> None:
        names = {
            item.id
            for item in _iter_assignment_targets(target)
            if isinstance(item, ast.Name)
        }
        for name in names:
            self._tainted_names.discard(name)
            self._data_only_names.discard(name)
            self._cad_capability_names.discard(name)
            self._cad_maybe_capability_names.discard(name)
            self._auxiliary_cq_maybe_names.discard(name)
            self._clear_local_container_binding(name)
        starred_names = {
            item.value.id
            for item in ast.walk(target)
            if isinstance(item, ast.Starred) and isinstance(item.value, ast.Name)
        }
        for name in starred_names:
            self._local_container_names.add(name)
            self._link_container_aliases({name}, fresh_site=target)
        if data_only:
            self._data_only_names.update(names - starred_names)
        if tainted:
            for name in names:
                if name in self._local_container_names:
                    self._taint_container_name(name)
                else:
                    self._tainted_names.add(name)

    def _record_container_write(
        self, target: ast.AST, *, tainted: bool, data_only: bool
    ) -> None:
        for item in _iter_assignment_targets(target):
            if not isinstance(item, ast.Subscript):
                continue
            self._reject_active_iterator_mutation(item.value, item)
            if (
                isinstance(item.value, ast.Name)
                and item.value.id in self._local_container_names
            ):
                if tainted:
                    self._taint_container_name(item.value.id)
                if not data_only:
                    self._discard_data_only_aliases(item.value.id)
                continue
            _reject_at(
                item,
                "dynamic_access_not_allowed",
                "writes require an immediately owned local container",
            )

    def _reject_tainted_subscript_target(self, target: ast.AST) -> None:
        if self.policy != "untrusted_recipe":
            return
        for item in _iter_assignment_targets(target):
            if not isinstance(item, ast.Subscript):
                continue
            if (
                isinstance(item.value, ast.Name)
                and item.value.id in self._local_container_names
            ):
                continue
            _reject_at(
                item,
                "dynamic_access_not_allowed",
                "subscript targets require an immediately owned local container",
            )

    def _restore_scoped_names(
        self,
        saved: dict[
            str, tuple[bool, bool, bool, bool, bool, set[int], bool]
        ],
    ) -> None:
        names = set(saved)
        for name in names:
            self._tainted_names.discard(name)
            self._data_only_names.discard(name)
            self._cad_capability_names.discard(name)
            self._cad_maybe_capability_names.discard(name)
            self._auxiliary_cq_maybe_names.discard(name)
            self._clear_local_container_binding(name)
        for name, (
            tainted,
            data_only,
            capability,
            maybe_capability,
            local,
            _,
            maybe_auxiliary,
        ) in saved.items():
            if tainted:
                self._tainted_names.add(name)
            if data_only:
                self._data_only_names.add(name)
            if capability:
                self._cad_capability_names.add(name)
            if maybe_capability:
                self._cad_maybe_capability_names.add(name)
            if maybe_auxiliary:
                self._auxiliary_cq_maybe_names.add(name)
            if local:
                self._local_container_names.add(name)
        for name, (_, _, _, _, local, saved_aliases, _) in saved.items():
            if local:
                if saved_aliases:
                    self._container_aliases[name] = set(saved_aliases)
                else:
                    self._link_container_aliases({name})
        for name, (_, _, _, _, local, _, _) in saved.items():
            if not local:
                continue
            component = self._container_alias_component({name})
            if component & self._tainted_names:
                self._taint_container_name(name)
            if component - self._data_only_names:
                self._discard_data_only_aliases(name)

    def generic_visit(self, node: ast.AST) -> None:
        if isinstance(node, _FORBIDDEN_NODES):
            _reject_at(
                node,
                "node_not_allowed",
                f"{type(node).__name__} is not permitted",
            )
        super().generic_visit(node)

    def visit_Module(self, node: ast.Module) -> None:
        if self.policy == "untrusted_recipe":
            self._imported_names = {
                alias.asname or alias.name
                for statement in node.body
                if isinstance(statement, ast.Import)
                for alias in statement.names
                if (alias.name, alias.asname) in _ALLOWED_IMPORTS
            }
            imports = [
                statement
                for statement in node.body
                if isinstance(statement, (ast.Import, ast.ImportFrom))
            ]
            import_ids = {id(statement) for statement in imports}
            for statement in imports:
                self.visit(statement)
            for statement in node.body:
                if id(statement) not in import_ids:
                    self.visit(statement)
            return
        self._generated_dataset_entry_ids = {
            id(entry)
            for statement in node.body
            if isinstance(statement, ast.FunctionDef)
            for entry in (_generated_dataset_entry(statement),)
            if entry is not None
        }
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        if self._function_depth:
            _reject_at(
                node,
                "import_not_allowed",
                "imports are permitted only at module scope",
            )
        if len(node.names) != 1:
            _reject_at(
                node,
                "import_not_allowed",
                "imports must use one canonical allowlisted module per statement",
            )
        alias = node.names[0]
        if (alias.name, alias.asname) not in _ALLOWED_IMPORTS:
            _reject_at(
                node,
                "import_not_allowed",
                f"import of module {alias.name!r} is not permitted in that form",
            )
        if alias.name == "typing":
            self._typing_imported = True

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            _reject_at(
                node,
                "relative_import_not_allowed",
                "relative imports are not permitted",
            )
        _reject_at(node, "import_not_allowed", "from-import statements are not permitted")

    def _permit_primitive_type_spec(self, node: ast.AST) -> None:
        if isinstance(node, ast.Name) and node.id in _PRIMITIVE_TYPE_NAMES:
            self._permitted_name_load_nodes.add(id(node))
            return
        if isinstance(node, ast.Tuple) and node.elts:
            for element in node.elts:
                self._permit_primitive_type_spec(element)
            return
        _reject_at(
            node,
            "dynamic_call_not_allowed",
            "isinstance type arguments must be primitive types or tuples of them",
        )

    def _iterated_object_ids(self, node: ast.AST) -> set[int]:
        self._charge_analysis_work()
        unwrapped = self._unwrap_typing_cast(node)
        if unwrapped is not node:
            return self._iterated_object_ids(unwrapped)
        if isinstance(node, ast.Name) and node.id in self._local_container_names:
            return set(self._container_aliases.get(node.id, ()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in {"enumerate", "reversed"} and node.args:
                return self._iterated_object_ids(node.args[0])
            if node.func.id == "zip":
                return set().union(
                    *(self._iterated_object_ids(argument) for argument in node.args)
                )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"items", "keys", "values"}
        ):
            return self._iterated_object_ids(node.func.value)
        if isinstance(node, ast.BoolOp):
            return set().union(
                *(self._iterated_object_ids(value) for value in node.values)
            )
        if isinstance(node, ast.IfExp):
            return self._iterated_object_ids(
                node.body
            ) | self._iterated_object_ids(node.orelse)
        return set()

    def _reject_active_iterator_mutation(
        self, receiver: ast.AST, node: ast.AST
    ) -> None:
        active_ids = set().union(*self._active_iterator_object_ids)
        if active_ids and self._iterated_object_ids(receiver) & active_ids:
            _reject_at(
                node,
                "iterator_mutation_not_allowed",
                "an actively iterated container may not be mutated",
            )

    def _reject_ambiguous_stored_iterator(self, node: ast.AST) -> None:
        self._charge_analysis_work()
        unwrapped = self._unwrap_typing_cast(node)
        if unwrapped is not node:
            self._reject_ambiguous_stored_iterator(unwrapped)
            return
        if (
            self._expression_is_tainted(node)
            and not self._expression_is_data_only(node)
            and not self._expression_is_local_container(node)
            and not self._iterated_object_ids(node)
        ):
            _reject_at(
                node,
                "iterator_origin_not_allowed",
                "iterators with ambiguous mutable origins are not permitted",
            )
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if (
                node.func.id in {"enumerate", "reversed", "zip"}
                and any(isinstance(argument, ast.Starred) for argument in node.args)
            ):
                _reject_at(
                    node,
                    "iterator_origin_not_allowed",
                    "starred lazy-iterator sources are not permitted",
                )
            if node.func.id in {"enumerate", "reversed"} and node.args:
                self._reject_ambiguous_stored_iterator(node.args[0])
            elif node.func.id == "zip":
                for argument in node.args:
                    self._reject_ambiguous_stored_iterator(argument)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"items", "keys", "values"}
        ):
            self._reject_ambiguous_stored_iterator(node.func.value)
        elif isinstance(node, ast.BoolOp):
            for value in node.values:
                self._reject_ambiguous_stored_iterator(value)
        elif isinstance(node, ast.IfExp):
            self._reject_ambiguous_stored_iterator(node.body)
            self._reject_ambiguous_stored_iterator(node.orelse)

    def visit_Call(self, node: ast.Call) -> None:
        # Record this call's direct lambda operands before descending, so
        # visit_Lambda can tell an operand from an assignment.
        for argument in (*node.args, *(keyword.value for keyword in node.keywords)):
            if isinstance(argument, ast.Lambda):
                self._call_argument_lambdas.add(id(argument))
        dynamic_import = _dynamic_import_target(node.func)
        if dynamic_import is not None:
            _reject_at(
                dynamic_import,
                "dynamic_import_not_allowed",
                "dynamic imports are not permitted",
            )
        direct_typing_cast = (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "typing"
            and node.func.attr == "cast"
        )
        if direct_typing_cast:
            if not self._typing_imported:
                _reject_at(
                    node.func,
                    "name_not_allowed",
                    "typing.cast requires the canonical typing import",
                )
            if len(node.args) != 2 or node.keywords:
                _reject_at(
                    node,
                    "dynamic_call_not_allowed",
                    "typing.cast requires exactly a type and one value",
                )
            self._visit_annotation(node.args[0])
            self.visit(node.args[1])
            return
        if (
            self.policy == "untrusted_recipe"
            and isinstance(node.func, ast.Attribute)
        ):
            self._direct_call_target_nodes.add(id(node.func))
        value = _constant_text(
            node,
            memo=self._constant_text_cache,
            memo_size=self._constant_text_cache_size,
        )
        if value is not None and "__" in value:
            _reject_at(
                node,
                "dunder_access",
                "computed dunder string traversal is not permitted",
            )
        if value is not None and _decoded_base64_payload(value) is not None:
            _reject_at(
                node,
                "encoded_payload_not_allowed",
                "computed Base64 payload is not permitted",
            )
        if self.policy == "untrusted_recipe":
            for argument in (
                *node.args,
                *(keyword.value for keyword in node.keywords),
            ):
                if (
                    isinstance(argument, ast.Name)
                    and isinstance(argument.ctx, ast.Load)
                    and argument.id == "build"
                ):
                    _reject_at(
                        argument,
                        "recursive_call_not_allowed",
                        "the build entry point may not be used as a callback or value",
                    )
            if isinstance(node.func, ast.Name):
                api_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                api_name = node.func.attr
            else:
                api_name = None
            if api_name in _CALLBACK_KEYWORD_APIS and any(
                keyword.arg == "key" for keyword in node.keywords
            ):
                _reject_at(
                    node,
                    "dynamic_call_not_allowed",
                    f"callback keyword for {api_name!r} is not permitted",
                )
        if isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_BUILTINS:
                _reject_at(
                    node.func,
                    "builtin_not_allowed",
                    f"builtin {node.func.id!r} is not permitted",
                )
            if self.policy == "untrusted_recipe":
                if node.func.id == "build":
                    _reject_at(
                        node.func,
                        "recursive_call_not_allowed",
                        "the build entry point may not call itself",
                    )
                if node.func.id not in _UNTRUSTED_CALLABLE_BUILTINS:
                    _reject_at(
                        node.func,
                        "dynamic_call_not_allowed",
                        f"call target {node.func.id!r} is not an approved builtin",
                    )
                if any(
                    self._expression_may_invoke_cq_protocol(argument)
                    for argument in node.args
                ) or any(
                    self._expression_may_invoke_cq_protocol(keyword.value)
                    for keyword in node.keywords
                ):
                    _reject_at(
                        node,
                        "implicit_protocol_not_allowed",
                        "approved builtins may not consume CAD capabilities",
                    )
                self._permitted_name_load_nodes.add(id(node.func))
                if node.func.id == "isinstance":
                    if len(node.args) != 2 or node.keywords:
                        _reject_at(
                            node,
                            "dynamic_call_not_allowed",
                            "isinstance requires exactly a value and a primitive type spec",
                        )
                    self._permit_primitive_type_spec(node.args[1])
        elif self.policy == "untrusted_recipe" and not isinstance(node.func, ast.Attribute):
            _reject_at(
                node.func,
                "dynamic_call_not_allowed",
                "computed call targets are not permitted",
            )
        if (
            self.policy == "untrusted_recipe"
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in _BUILTIN_METHOD_RECEIVERS
        ):
            self._permitted_name_load_nodes.add(id(node.func.value))
        self.generic_visit(node)
        if self.policy != "untrusted_recipe" or not isinstance(
            node.func, ast.Attribute
        ):
            return

        receiver = node.func.value
        if (
            isinstance(receiver, ast.Name)
            and receiver.id == "cq"
            and node.func.attr in _CQ_PASSTHROUGH_CONSTRUCTOR_ARGUMENTS
        ):
            positional_slots, keyword_names = (
                _CQ_PASSTHROUGH_CONSTRUCTOR_ARGUMENTS[node.func.attr]
            )
            if any(isinstance(argument, ast.Starred) for argument in node.args) or any(
                keyword.arg is None for keyword in node.keywords
            ):
                _reject_at(
                    node,
                    "dynamic_call_not_allowed",
                    f"argument unpacking is not permitted for cq.{node.func.attr}",
                )
            passthrough_arguments = [
                argument
                for index, argument in enumerate(node.args)
                if index in positional_slots
            ] + [
                keyword.value
                for keyword in node.keywords
                if keyword.arg in keyword_names
            ]
            for argument in passthrough_arguments:
                if isinstance(argument, ast.Constant) and argument.value is None:
                    continue
                _reject_at(
                    argument,
                    "dynamic_access_not_allowed",
                    f"cq.{node.func.attr} pass-through slots are not permitted",
                )

        method_name = node.func.attr
        receiver_is_local = self._expression_is_local_container(receiver)
        receiver_is_cad = self._expression_is_cad_capability(receiver)
        receiver_may_be_auxiliary = (
            self._expression_may_be_auxiliary_cq_value(receiver)
        )
        auxiliary_arguments_allowed = (
            isinstance(receiver, ast.Name)
            and receiver.id == "cq"
        ) or (
            # `cq.Wire.makeCircle(r, cq.Vector(...), cq.Vector(...))` -- the receiver
            # is `cq.Wire`, an Attribute rather than the bare `cq` Name, so the
            # auxiliary values it needs were refused. Every low-level constructor
            # takes vectors and planes, so refusing them here refused the
            # constructors themselves.
            isinstance(receiver, ast.Attribute)
            and isinstance(receiver.value, ast.Name)
            and receiver.value.id == "cq"
            and receiver.attr in _CQ_GEOMETRY_CLASSES
        ) or receiver_is_cad or (
            receiver_may_be_auxiliary
            and method_name
            in (
                _AUXILIARY_CQ_PRESERVING_METHODS
                | _AUXILIARY_CQ_DATA_RESULT_METHODS
            )
        )
        for argument in (
            *node.args,
            *(keyword.value for keyword in node.keywords),
        ):
            if (
                self._expression_may_be_auxiliary_cq_value(argument)
                and not auxiliary_arguments_allowed
            ):
                _reject_at(
                    argument,
                    "dynamic_access_not_allowed",
                    "auxiliary CadQuery values are permitted only in approved "
                    "CadQuery calls",
                )
        capability_slots = _CAD_CAPABILITY_ARGUMENTS.get(method_name)
        capability_positional_slots = (
            capability_slots[0] if capability_slots is not None else set()
        )
        capability_keyword_names = (
            capability_slots[1] if capability_slots is not None else set()
        )
        for index, argument in enumerate(node.args):
            if (
                self._expression_may_be_cad_capability(argument)
                and (
                    capability_slots is None
                    or (
                        capability_positional_slots is not None
                        and index not in capability_positional_slots
                    )
                )
            ):
                _reject_at(
                    argument,
                    "dynamic_access_not_allowed",
                    f"CAD capability argument is not permitted in slot {index} "
                    f"for {method_name!r}",
                )
        for keyword in node.keywords:
            if (
                self._expression_may_be_cad_capability(keyword.value)
                and (
                    capability_slots is None
                    or keyword.arg not in capability_keyword_names
                )
            ):
                _reject_at(
                    keyword.value,
                    "dynamic_access_not_allowed",
                    "CAD capability argument is not permitted in keyword "
                    f"{keyword.arg!r} for {method_name!r}",
                )
        if receiver_is_local and (
            any(
                self._expression_may_invoke_cq_protocol(argument)
                for argument in node.args
            )
            or any(
                self._expression_may_invoke_cq_protocol(keyword.value)
                for keyword in node.keywords
            )
        ):
            _reject_at(
                node,
                "dynamic_access_not_allowed",
                "CadQuery values may not be inserted into or compared by containers",
            )
        if not receiver_is_local and method_name in _CAD_CAPABILITY_ARGUMENTS:
            if not receiver_is_cad:
                _reject_at(
                    receiver,
                    "dynamic_access_not_allowed",
                    f"{method_name!r} requires a proven CAD receiver",
                )
            if method_name == "placeSketch" and node.keywords:
                _reject_at(
                    node,
                    "dynamic_call_not_allowed",
                    "placeSketch accepts only positional sketch capabilities",
                )
            max_positional = _CAD_MAX_POSITIONAL_ARGUMENTS.get(method_name)
            if max_positional is not None and len(node.args) > max_positional:
                _reject_at(
                    node.args[max_positional],
                    "dynamic_call_not_allowed",
                    "additional positional arguments are not permitted "
                    f"for {method_name!r}",
                )
            positional_slots, keyword_names = _CAD_CAPABILITY_ARGUMENTS[
                method_name
            ]
            if any(isinstance(argument, ast.Starred) for argument in node.args) or any(
                keyword.arg is None for keyword in node.keywords
            ):
                _reject_at(
                    node,
                    "dynamic_call_not_allowed",
                    f"argument unpacking is not permitted for {method_name!r}",
                )
            for (
                positional_index,
                keyword_name,
                required,
            ) in _CAD_LOGICAL_CAPABILITY_PARAMETERS.get(method_name, ()):
                occurrences = int(len(node.args) > positional_index) + sum(
                    keyword.arg == keyword_name for keyword in node.keywords
                )
                if occurrences > 1:
                    _reject_at(
                        node,
                        "dynamic_call_not_allowed",
                        f"{method_name!r} capability parameter "
                        f"{keyword_name!r} may be supplied only once",
                    )
                if required and occurrences == 0:
                    _reject_at(
                        node,
                        "dynamic_access_not_allowed",
                        f"{method_name!r} requires capability parameter "
                        f"{keyword_name!r}",
                    )
            capability_arguments = [
                (index, argument)
                for index, argument in enumerate(node.args)
                if positional_slots is None or index in positional_slots
            ] + [
                (keyword.arg, keyword.value)
                for keyword in node.keywords
                if keyword.arg in keyword_names
            ]
            required_capability_arguments = [
                (slot, argument)
                for slot, argument in capability_arguments
                if (method_name, slot)
                not in _CAD_OPTIONAL_CAPABILITY_ARGUMENTS
            ]
            if not required_capability_arguments and method_name != "union":
                _reject_at(
                    node,
                    "dynamic_access_not_allowed",
                    f"{method_name!r} requires a CAD capability argument",
                )
            for slot, argument in capability_arguments:
                if (
                    (method_name, slot) in _CAD_OPTIONAL_CAPABILITY_ARGUMENTS
                    and isinstance(argument, ast.Constant)
                    and argument.value is None
                ):
                    continue
                if not self._expression_is_cad_capability(argument):
                    _reject_at(
                        argument,
                        "dynamic_access_not_allowed",
                        f"{method_name!r} requires a CAD capability argument",
                    )
        if method_name in _LOCAL_CONTAINER_MUTATING_APIS:
            self._reject_active_iterator_mutation(receiver, node)
            if method_name != "add" and not receiver_is_local:
                _reject_at(
                    node,
                    "dynamic_access_not_allowed",
                    f"mutating method {method_name!r} requires an owned container",
                )

        if method_name not in _LOCAL_CONTAINER_MUTATORS:
            return
        carries_taint = any(
            self._expression_is_tainted(argument)
            or self._expression_is_local_container(argument)
            for argument in node.args
        ) or any(
            self._expression_is_tainted(keyword.value)
            or self._expression_is_local_container(keyword.value)
            for keyword in node.keywords
        )
        arguments_are_data = all(
            self._expression_is_data_only(argument) for argument in node.args
        ) and all(
            self._expression_is_data_only(keyword.value)
            for keyword in node.keywords
        )
        if method_name == "add" and not receiver_is_local:
            _reject_at(
                node,
                "dynamic_access_not_allowed",
                "CadQuery add is not permitted in untrusted recipes",
            )
        if not receiver_is_local:
            if carries_taint:
                _reject_at(
                    node,
                    "dynamic_access_not_allowed",
                    "params-derived data may be inserted only into an owned container",
                )
            return
        effect_receiver = self._unwrap_typing_cast(receiver)
        if isinstance(effect_receiver, ast.Name):
            if carries_taint:
                self._taint_container_name(effect_receiver.id)
            if not arguments_are_data:
                self._discard_data_only_aliases(effect_receiver.id)

    def visit_Name(self, node: ast.Name) -> None:
        if "__" in node.id:
            _reject_at(
                node,
                "dunder_access",
                f"dunder name {node.id!r} is not permitted",
            )
        if node.id in _FORBIDDEN_BUILTINS:
            _reject_at(
                node,
                "builtin_not_allowed",
                f"builtin {node.id!r} is not permitted",
            )
        if node.id in _FORBIDDEN_NAMES:
            _reject_at(
                node,
                "name_not_allowed",
                f"name {node.id!r} is not permitted",
            )
        if (
            isinstance(node.ctx, ast.Load)
            and node.id == "typing"
        ):
            _reject_at(
                node,
                "name_not_allowed",
                "typing may be used only through approved annotations or typing.cast",
            )
        if (
            self.policy == "untrusted_recipe"
            and isinstance(node.ctx, ast.Load)
            and node.id == "build"
        ):
            _reject_at(
                node,
                "recursive_call_not_allowed",
                "the build entry point may not be used as a callback or value",
            )
        if self.policy == "untrusted_recipe" and isinstance(node.ctx, ast.Load):
            scoped = any(
                node.id in scope for scope in reversed(self._comprehension_scopes)
            )
            primitive_annotation = (
                self._annotation_depth > 0
                and node.id in _PRIMITIVE_TYPE_NAMES
            )
            if (
                self._annotation_depth > 0
                and not primitive_annotation
                and id(node) not in self._permitted_name_load_nodes
            ):
                _reject_at(
                    node,
                    "name_not_allowed",
                    f"annotation name {node.id!r} is not approved",
                )
            if (
                node.id not in self._function_local_names
                and not scoped
                and not primitive_annotation
                and id(node) not in self._permitted_name_load_nodes
            ):
                _reject_at(
                    node,
                    "name_not_allowed",
                    f"name {node.id!r} is not a local or approved use-site binding",
                )
            if (
                node.id in self._function_local_names
                and not scoped
                and self._annotation_depth <= 0
                and node.id not in self._bound_local_names
            ):
                _reject_at(
                    node,
                    "name_not_allowed",
                    f"local name {node.id!r} is not definitely bound here",
                )
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            protected = node.id in _PROTECTED_BINDINGS
            builtin_shadow = (
                self.policy == "untrusted_recipe"
                and node.id in _UNTRUSTED_CALLABLE_BUILTINS
            )
            if protected or builtin_shadow:
                _reject_at(
                    node,
                    "protected_binding",
                    f"binding {node.id!r} may not be reassigned or deleted",
                )

    def _visit_annotation(self, node: ast.AST) -> None:
        if not _is_passive_annotation(node):
            _reject_at(
                node,
                "dynamic_call_not_allowed",
                "annotation expressions must use the passive type grammar",
            )
        self._annotation_depth += 1
        try:
            self.visit(node)
        finally:
            self._annotation_depth -= 1

    def visit_arg(self, node: ast.arg) -> None:
        if "__" in node.arg:
            _reject_at(
                node,
                "dunder_access",
                f"dunder argument {node.arg!r} is not permitted",
            )
        if node.arg in _FORBIDDEN_BUILTINS | _FORBIDDEN_NAMES:
            _reject_at(
                node,
                "name_not_allowed",
                f"argument name {node.arg!r} is not permitted",
            )
        if node.annotation is not None:
            self._visit_annotation(node.annotation)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if (
            self.policy != "trusted_codegen"
            or self._generated_dataset_entry_depth <= 0
        ):
            _reject_at(
                node,
                "node_not_allowed",
                "class definitions are permitted only inside a generated dataset entry",
            )
        if "__" in node.name:
            _reject_at(
                node,
                "dunder_access",
                f"dunder class name {node.name!r} is not permitted",
            )
        if node.name in _PROTECTED_BINDINGS:
            _reject_at(
                node,
                "protected_binding",
                f"binding {node.name!r} may not be replaced by a class",
            )
        if node.name in _FORBIDDEN_BUILTINS | _FORBIDDEN_NAMES:
            _reject_at(
                node,
                "name_not_allowed",
                f"class name {node.name!r} is not permitted",
            )
        if (
            node.decorator_list
            or node.bases
            or node.keywords
            or getattr(node, "type_params", ())
        ):
            _reject_at(
                node,
                "invalid_recipe_structure",
                "generated dataset classes may not execute definition-time hooks",
            )
        for index, statement in enumerate(node.body):
            docstring = (
                index == 0
                and isinstance(statement, ast.Expr)
                and isinstance(statement.value, ast.Constant)
                and isinstance(statement.value.value, str)
            )
            passive_assignment = (
                isinstance(statement, ast.Assign)
                and all(isinstance(target, ast.Name) for target in statement.targets)
                and _is_passive_literal(statement.value)
            )
            passive_annotated_assignment = (
                isinstance(statement, ast.AnnAssign)
                and isinstance(statement.target, ast.Name)
                and (
                    statement.value is None
                    or _is_passive_literal(statement.value)
                )
            )
            if (
                isinstance(statement, (ast.FunctionDef, ast.Pass))
                or docstring
                or passive_assignment
                or passive_annotated_assignment
            ):
                continue
            _reject_at(
                statement,
                "invalid_recipe_structure",
                "generated dataset class bodies may contain only methods, "
                "passive literals, and docstrings",
            )
        for base in node.bases:
            self.visit(base)
        for statement in node.body:
            self.visit(statement)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        """Bind a lambda's parameters while its body is walked.

        Permitted ONLY as a direct argument to a call. `parametricCurve(lambda t:
        ...)` names what it is doing at the point of use; `factory = lambda: ...`
        followed by `factory()` is indirection that hides which callable runs, and
        rejecting that is what
        test_unbounded_or_opaque_python_constructs_are_rejected exists for. The
        capability needed here is passing a function to an operation that takes
        one, not building anonymous functions generally.

        A lambda is the only way to supply a callable here -- nested function
        definitions are refused -- and every callable-taking operation needs one:
        parametricCurve, parametricSurface, each, eachpoint, map, apply, filter,
        sort, invoke, cutEach. Without this the parameter reads as an unknown name
        and the whole candidate is discarded, so the methods were permitted and
        unreachable at the same time.

        The binding is scoped to the body and restored afterwards, so a name
        introduced by a lambda cannot leak into the enclosing function. Everything
        inside the body still meets the same call and attribute checks; permitting
        the FORM permits nothing about the contents.
        """

        if id(node) not in self._call_argument_lambdas:
            _reject_at(
                node,
                "node_not_allowed",
                "a lambda is permitted only as a direct argument to a call",
            )
        parameters = {
            argument.arg
            for argument in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
                *([node.args.vararg] if node.args.vararg else []),
                *([node.args.kwarg] if node.args.kwarg else []),
            )
        }
        previous_locals = self._function_local_names
        previous_bound = self._bound_local_names
        self._function_local_names = previous_locals | parameters
        self._bound_local_names = previous_bound | parameters
        try:
            for default in (*node.args.defaults, *node.args.kw_defaults):
                if default is not None:
                    self.visit(default)
            self.visit(node.body)
        finally:
            self._function_local_names = previous_locals
            self._bound_local_names = previous_bound

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if "__" in node.name:
            _reject_at(
                node,
                "dunder_access",
                f"dunder function name {node.name!r} is not permitted",
            )
        if node.name != "build" and node.name in _PROTECTED_BINDINGS:
            _reject_at(
                node,
                "protected_binding",
                f"binding {node.name!r} may not be replaced by a function",
            )
        if node.name != "build" and node.name in _FORBIDDEN_BUILTINS | _FORBIDDEN_NAMES:
            _reject_at(
                node,
                "name_not_allowed",
                f"function name {node.name!r} is not permitted",
            )
        generated_entry = id(node) in self._generated_dataset_entry_ids
        generated_nested = (
            self.policy == "trusted_codegen"
            and (generated_entry or self._generated_dataset_entry_depth > 0)
        )
        if self._function_depth and not generated_nested:
            _reject_at(
                node,
                "node_not_allowed",
                "nested function definitions are not permitted",
            )
        if generated_nested and _has_definition_time_execution(node):
            _reject_at(
                node,
                "invalid_recipe_structure",
                "generated dataset functions may not execute definition-time hooks",
            )
        previous_locals = self._function_local_names
        previous_bound_locals = self._bound_local_names
        if self.policy == "untrusted_recipe":
            self._function_local_names = _function_local_names(node)
            self._bound_local_names = {
                argument.arg
                for argument in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                )
            }
            if node.args.vararg is not None:
                self._bound_local_names.add(node.args.vararg.arg)
            if node.args.kwarg is not None:
                self._bound_local_names.add(node.args.kwarg.arg)
        self._function_depth += 1
        if generated_entry:
            self._generated_dataset_entry_depth += 1
        try:
            for decorator in node.decorator_list:
                self.visit(decorator)
            self.visit(node.args)
            if node.returns is not None:
                self._visit_annotation(node.returns)
            for type_param in getattr(node, "type_params", ()):
                self._visit_annotation(type_param)
            for statement in node.body:
                self.visit(statement)
        finally:
            if generated_entry:
                self._generated_dataset_entry_depth -= 1
            self._function_depth -= 1
            self._function_local_names = previous_locals
            self._bound_local_names = previous_bound_locals

    def visit_keyword(self, node: ast.keyword) -> None:
        if node.arg is None and self.policy == "untrusted_recipe":
            _reject_at(
                node,
                "dynamic_call_not_allowed",
                "computed keyword arguments are not permitted",
            )
        if node.arg is not None and "__" in node.arg:
            _reject_at(
                node,
                "dunder_access",
                f"dunder keyword {node.arg!r} is not permitted",
            )
        self.generic_visit(node)

    def visit_MatchClass(self, node: ast.MatchClass) -> None:
        for attribute in node.kwd_attrs:
            if "__" in attribute:
                _reject_at(
                    node,
                    "dunder_access",
                    f"dunder pattern attribute {attribute!r} is not permitted",
                )
            if attribute in _FORBIDDEN_APIS | _FORBIDDEN_BUILTINS | _FORBIDDEN_NAMES:
                _reject_at(
                    node,
                    "api_not_allowed",
                    f"pattern attribute {attribute!r} is not permitted",
                )
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        _validate_binding_name(node, node.name)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        _validate_binding_name(node, node.name)
        self.generic_visit(node)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        _validate_binding_name(node, node.rest)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, bytes):
            _reject_at(
                node,
                "encoded_payload_not_allowed",
                "byte-string payloads are not permitted",
            )
        if isinstance(node.value, str):
            if "__" in node.value:
                _reject_at(
                    node,
                    "dunder_access",
                    "dunder string traversal is not permitted",
                )
            if _decoded_base64_payload(node.value) is not None:
                _reject_at(
                    node,
                    "encoded_payload_not_allowed",
                    "Base64-encoded reflective or dynamic payload is not permitted",
                )

    def visit_Starred(self, node: ast.Starred) -> None:
        if (
            self.policy == "untrusted_recipe"
            and isinstance(node.ctx, ast.Load)
            and self._expression_may_invoke_cq_protocol(node.value)
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "CadQuery values may not be expanded by starred iteration",
            )
        self.generic_visit(node)

    def visit_Set(self, node: ast.Set) -> None:
        if self.policy == "untrusted_recipe" and any(
            self._expression_may_invoke_cq_protocol(element)
            for element in node.elts
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "CadQuery values may not be hashed into sets",
            )
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        if self.policy == "untrusted_recipe":
            for key, value in zip(node.keys, node.values):
                if key is None:
                    if self._expression_may_invoke_cq_protocol(value):
                        _reject_at(
                            value,
                            "implicit_protocol_not_allowed",
                            "CadQuery values may not be expanded as mappings",
                        )
                    continue
                if self._expression_may_invoke_cq_protocol(key):
                    _reject_at(
                        key,
                        "implicit_protocol_not_allowed",
                        "CadQuery values may not be hashed as dictionary keys",
                    )
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        value = _constant_text(
            node,
            memo=self._constant_text_cache,
            memo_size=self._constant_text_cache_size,
        )
        if value is not None and "__" in value:
            _reject_at(
                node,
                "dunder_access",
                "computed dunder string traversal is not permitted",
            )
        if value is not None and _decoded_base64_payload(value) is not None:
            _reject_at(
                node,
                "encoded_payload_not_allowed",
                "computed Base64 payload is not permitted",
            )
        if self.policy == "untrusted_recipe" and isinstance(node.op, ast.Mod):
            if isinstance(node.left, (ast.JoinedStr, ast.Constant)) and (
                not isinstance(node.left, ast.Constant)
                or isinstance(node.left.value, str)
            ):
                _reject_at(
                    node,
                    "format_operation_not_allowed",
                    "percent string formatting is not permitted",
                )
            if not self._expression_is_data_only(
                node.left
            ) or not self._expression_is_data_only(node.right):
                _reject_at(
                    node,
                    "implicit_protocol_not_allowed",
                    "modulo operands must be proven data-only values",
                )
        if self.policy == "untrusted_recipe":
            left_may_be_capability = self._expression_may_invoke_cq_protocol(
                node.left
            )
            right_may_be_capability = self._expression_may_invoke_cq_protocol(
                node.right
            )
            if left_may_be_capability or right_may_be_capability:
                _reject_at(
                    node,
                    "implicit_protocol_not_allowed",
                    "binary protocols on CadQuery values are not permitted",
                )
        self.generic_visit(node)

    def visit_UnaryOp(self, node: ast.UnaryOp) -> None:
        if (
            self.policy == "untrusted_recipe"
            and self._expression_may_invoke_cq_protocol(node.operand)
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "unary protocols on CadQuery values are not permitted",
            )
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if self.policy == "untrusted_recipe" and any(
            self._expression_may_invoke_cq_protocol(value)
            for value in (node.left, *node.comparators)
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "comparison protocols on CadQuery values are not permitted",
            )
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        value = _constant_text(
            node,
            memo=self._constant_text_cache,
            memo_size=self._constant_text_cache_size,
        )
        if value is not None and "__" in value:
            _reject_at(
                node,
                "dunder_access",
                "computed dunder string traversal is not permitted",
            )
        if value is not None and _decoded_base64_payload(value) is not None:
            _reject_at(
                node,
                "encoded_payload_not_allowed",
                "computed Base64 payload is not permitted",
            )
        self.generic_visit(node)

    def visit_FormattedValue(self, node: ast.FormattedValue) -> None:
        if self.policy == "untrusted_recipe":
            self.visit(node.value)
            if (
                not self._expression_is_data_only(node.value)
                or node.conversion
                not in {-1, ord("a"), ord("r"), ord("s")}
            ):
                _reject_at(
                    node,
                    "implicit_protocol_not_allowed",
                    "f-strings may format only proven data-only values",
                )
            if node.format_spec is not None:
                spec = _constant_text(
                    node.format_spec,
                    memo=self._constant_text_cache,
                    memo_size=self._constant_text_cache_size,
                )
                if (
                    spec is None
                    or len(spec) > 32
                    or "{" in spec
                    or "}" in spec
                ):
                    _reject_at(
                        node,
                        "format_spec_not_allowed",
                        "f-string format specs must be small static values",
                    )
                widths = [int(value) for value in _FORMAT_SPEC_INTEGER.findall(spec)]
                if any(width > 1024 for width in widths):
                    _reject_at(
                        node,
                        "format_spec_not_allowed",
                        "f-string format specs must be small static values",
                    )
                self.visit(node.format_spec)
            return
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if "__" in node.attr:
            _reject_at(
                node,
                "dunder_access",
                f"dunder attribute {node.attr!r} is not permitted",
            )
        if node.attr.startswith("_"):
            _reject_at(
                node,
                "private_access",
                f"private attribute {node.attr!r} is not permitted",
            )
        if node.attr in _FORBIDDEN_NAMES:
            _reject_at(
                node,
                "name_not_allowed",
                f"attribute {node.attr!r} is not permitted",
            )
        typing_root = _attribute_root_name(node) == "typing"
        if typing_root:
            if _is_forbidden_api_name(node.attr):
                _reject_at(
                    node,
                    "api_not_allowed",
                    f"API {node.attr!r} is not permitted",
                )
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                _reject_at(
                    node,
                    "attribute_assignment",
                    "attribute assignment or deletion is not permitted",
                )
            if not self._typing_imported:
                _reject_at(
                    node,
                    "name_not_allowed",
                    "typing usage requires the canonical typing import",
                )
            if (
                self._annotation_depth <= 0
                or not isinstance(node.value, ast.Name)
                or node.value.id != "typing"
                or node.attr not in _ALLOWED_TYPING_ATTRIBUTES
            ):
                _reject_at(
                    node,
                    "name_not_allowed",
                    f"typing attribute {node.attr!r} is not permitted here",
                )
            return
        if node.attr in _NATIVE_BRIDGE_ATTRIBUTES:
            _reject_at(
                node,
                "api_not_allowed",
                f"native or backend attribute {node.attr!r} is not permitted",
            )
        local_remove = (
            node.attr == "remove"
            and id(node) in self._direct_call_target_nodes
            and self._expression_is_local_container(node.value)
        )
        if _is_forbidden_api_name(node.attr) and not local_remove:
            _reject_at(node, "api_not_allowed", f"API {node.attr!r} is not permitted")
        if (
            self.policy == "untrusted_recipe"
            and node.attr in _UNTRUSTED_FORBIDDEN_APIS
        ):
            _reject_at(node, "api_not_allowed", f"API {node.attr!r} is not permitted")
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            _reject_at(
                node,
                "attribute_assignment",
                "attribute assignment or deletion is not permitted",
            )

        if self.policy != "untrusted_recipe":
            self.visit(node.value)
            return

        direct_call = id(node) in self._direct_call_target_nodes
        root = _attribute_root_node(node)
        root_name = root.id if isinstance(root, ast.Name) else None
        if isinstance(root, ast.Name):
            if "__" in root.id:
                _reject_at(
                    root,
                    "dunder_access",
                    f"dunder name {root.id!r} is not permitted",
                )
            if root.id in _FORBIDDEN_NAMES:
                _reject_at(
                    root,
                    "name_not_allowed",
                    f"name {root.id!r} is not permitted",
                )
            if root.id in _FORBIDDEN_BUILTINS:
                _reject_at(
                    root,
                    "builtin_not_allowed",
                    f"builtin {root.id!r} is not permitted",
                )
        if root_name in {"cq", "math"}:
            if root_name not in self._imported_names:
                _reject_at(
                    node,
                    "name_not_allowed",
                    f"module {root_name!r} must be imported canonically",
                )
            if not isinstance(node.value, ast.Name):
                # `cq.Wire.makeHelix` is one attribute deeper than `cq.Workplane`,
                # and every low-level constructor lives at that depth: makeHelix,
                # makeLoft, makeRuledSurface, makeNSidedSurface, makeSplineApprox,
                # makeSpline, makeBezier, makeTangentArc, sweep_multi, thicken.
                # Refusing the traversal refused all of them, which is why a bolt
                # could only ever be a smooth cylinder -- there is no way to build a
                # thread without a helix.
                #
                # The class name is checked against what the library actually
                # exposes, and the method against the same call allowlist every
                # other attribute meets, so this widens the PATH to the API without
                # widening the API. Depth beyond that stays refused.
                inner = node.value
                permitted_nesting = (
                    root_name == "cq"
                    and isinstance(inner, ast.Attribute)
                    and isinstance(inner.value, ast.Name)
                    and inner.value.id == "cq"
                    and inner.attr in _CQ_GEOMETRY_CLASSES
                )
                if not permitted_nesting:
                    _reject_at(
                        node,
                        "api_not_allowed",
                        f"nested {root_name!r} module traversal is not permitted",
                    )
            self._permitted_name_load_nodes.add(id(root))
            # A leaf reached through `cq.<Class>.` is a METHOD of that class, so it
            # is held to the method allowlist. Checking it against the root-call set
            # asks whether `makeHelix` is a top-level cq name, which it is not, and
            # refuses every constructor that lives on a class.
            if (
                root_name == "cq"
                and isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "cq"
                and node.value.attr in _CQ_GEOMETRY_CLASSES
            ):
                if node.attr not in _ALLOWED_CAD_METHODS:
                    _reject_at(
                        node,
                        "api_not_allowed",
                        f"module member cq.{node.value.attr}.{node.attr} is not permitted",
                    )
                return
            allowed = (
                _ALLOWED_CQ_ROOT_CALLS
                if root_name == "cq"
                and (direct_call or self._annotation_depth > 0)
                else _ALLOWED_MATH_CALLS
                if root_name == "math" and direct_call
                else _ALLOWED_MATH_VALUES
                if root_name == "math"
                else set()
            )
            if node.attr not in allowed:
                _reject_at(
                    node,
                    "api_not_allowed",
                    f"module member {root_name}.{node.attr} is not permitted",
                )
            self.visit(node.value)
            return

        if (
            isinstance(node.value, ast.Name)
            and node.value.id == "params"
            and not direct_call
        ):
            self.visit(node.value)
            return

        if (
            isinstance(node.value, ast.Name)
            and node.value.id in _BUILTIN_METHOD_RECEIVERS
        ):
            self._permitted_name_load_nodes.add(id(node.value))
            if node.value.id == "str":
                allowed_builtin_methods = _ALLOWED_STRING_METHODS
            elif node.value.id == "dict":
                allowed_builtin_methods = _ALLOWED_PARAMS_ATTRIBUTES | {"fromkeys"}
            else:
                allowed_builtin_methods = _SAFE_LOCAL_CONTAINER_APIS
            if not direct_call or node.attr not in allowed_builtin_methods:
                _reject_at(
                    node,
                    "api_not_allowed",
                    f"builtin method {node.value.id}.{node.attr} is not permitted",
                )
            self.visit(node.value)
            return

        if not direct_call:
            _reject_at(
                node,
                "attribute_value_not_allowed",
                "attributes may not be extracted or passed as first-class values",
            )
        allowed_calls = (
            _ALLOWED_CAD_METHODS
            | _ALLOWED_PARAMS_ATTRIBUTES
            | _ALLOWED_SCALAR_METHODS
            | _ALLOWED_STRING_METHODS
            | _SAFE_LOCAL_CONTAINER_APIS
        )
        if node.attr not in allowed_calls:
            _reject_at(
                node,
                "api_not_allowed",
                f"attribute call {node.attr!r} is not in the approved recipe API",
            )
        self.visit(node.value)
        receiver_tainted = self._expression_is_tainted(node.value)
        receiver_data_only = self._expression_is_data_only(node.value)
        receiver_is_cad_capability = self._expression_is_cad_capability(
            node.value
        )
        receiver_may_be_cad_capability = (
            self._expression_may_be_cad_capability(node.value)
        )
        if receiver_may_be_cad_capability and not (
            receiver_is_cad_capability
            and node.attr in _ALLOWED_CAD_METHODS
        ):
            _reject_at(
                node.value,
                "dynamic_access_not_allowed",
                "CAD receivers may use only approved CAD methods",
            )
        receiver_may_be_auxiliary = (
            self._expression_may_be_auxiliary_cq_value(node.value)
        )
        if receiver_may_be_auxiliary and node.attr not in (
            _AUXILIARY_CQ_PRESERVING_METHODS
            | _AUXILIARY_CQ_DATA_RESULT_METHODS
        ):
            _reject_at(
                node.value,
                "dynamic_access_not_allowed",
                "auxiliary CadQuery receivers may use only approved methods",
            )
        if receiver_tainted or receiver_data_only:
            cad_capability_access = (
                receiver_is_cad_capability
                and node.attr in _ALLOWED_CAD_METHODS
            )
            data_value_access = (
                node.attr in _ALLOWED_PARAMS_ATTRIBUTES
                if receiver_tainted
                else node.attr
                in (
                    _ALLOWED_PARAMS_ATTRIBUTES
                    | _ALLOWED_SCALAR_METHODS
                    | _ALLOWED_STRING_METHODS
                )
            )
            local_container_access = (
                self._expression_is_local_container(node.value)
                and node.attr in _SAFE_LOCAL_CONTAINER_APIS
            )
            if not (
                cad_capability_access
                or data_value_access
                or local_container_access
            ):
                _reject_at(
                    node,
                    "dynamic_access_not_allowed",
                    "attributes of data derived from params are not permitted",
                )

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if _attribute_root_name(node.value) == "typing":
            if not self._typing_imported or self._annotation_depth <= 0:
                _reject_at(
                    node,
                    "name_not_allowed",
                    "typing subscriptions are permitted only in approved annotations",
                )
        if (
            self.policy == "untrusted_recipe"
            and self._expression_may_invoke_cq_protocol(node.value)
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "subscription of CAD capabilities is not permitted",
            )
        if (
            self.policy == "untrusted_recipe"
            and self._expression_may_invoke_cq_protocol(node.slice)
        ):
            _reject_at(
                node.slice,
                "implicit_protocol_not_allowed",
                "CAD capabilities may not be used as subscription indices",
            )
        self.generic_visit(node)

    def visit_Return(self, node: ast.Return) -> None:
        if self.policy != "untrusted_recipe":
            self.generic_visit(node)
            return
        if node.value is None:
            _reject_at(
                node,
                "invalid_recipe_structure",
                "untrusted build paths must return candidate geometry",
            )
        self.visit(node.value)
        if not self._expression_is_cad_capability(node.value):
            _reject_at(
                node.value,
                "invalid_recipe_result",
                "untrusted build paths must return a CAD capability",
            )

    def visit_Assign(self, node: ast.Assign) -> None:
        if len(node.targets) > 1 and any(
            not isinstance(target, ast.Name) for target in node.targets
        ):
            _reject_at(
                node,
                "node_not_allowed",
                "mixed chained assignment targets are not permitted",
            )
        if (
            self.policy == "untrusted_recipe"
            and any(
                isinstance(target, (ast.List, ast.Tuple))
                for target in node.targets
            )
            and self._expression_may_invoke_cq_protocol(node.value)
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "CAD capabilities may not be unpacked by assignment",
            )
        if (
            self.policy == "untrusted_recipe"
            and any(
                isinstance(item, ast.Subscript)
                for target in node.targets
                for item in _iter_assignment_targets(target)
            )
            and self._expression_may_invoke_cq_protocol(node.value)
        ):
            _reject_at(
                node,
                "dynamic_access_not_allowed",
                "CAD capabilities may not be stored in containers",
            )
        if any(
            isinstance(item, ast.Attribute)
            for target in node.targets
            for item in _iter_assignment_targets(target)
        ):
            _reject_at(
                node,
                "attribute_assignment",
                "attribute assignment is not permitted",
            )
        for target in node.targets:
            self._reject_tainted_subscript_target(target)
            self.visit(target)
        self.visit(node.value)
        tainted = self.policy == "untrusted_recipe" and (
            self._expression_is_tainted(node.value)
            or self._expression_is_local_container(node.value)
        )
        data_only = self.policy != "untrusted_recipe" or self._expression_is_data_only(
            node.value
        )
        for target in node.targets:
            self._record_container_write(
                target, tainted=tainted, data_only=data_only
            )
        if self.policy == "untrusted_recipe":
            self._bind_assignment_targets(node.targets, node.value)
            self._bind_cad_capability_targets(node.targets, node.value)
            self._mark_local_targets_bound(node.targets)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Attribute):
            _reject_at(
                node,
                "attribute_assignment",
                "attribute assignment is not permitted",
            )
        if (
            self.policy == "untrusted_recipe"
            and isinstance(node.target, ast.Subscript)
            and node.value is not None
            and self._expression_may_invoke_cq_protocol(node.value)
        ):
            _reject_at(
                node,
                "dynamic_access_not_allowed",
                "CAD capabilities may not be stored in containers",
            )
        self._reject_tainted_subscript_target(node.target)
        self.visit(node.target)
        self._visit_annotation(node.annotation)
        if node.value is not None:
            self.visit(node.value)
        tainted = (
            self.policy == "untrusted_recipe"
            and node.value is not None
            and (
                self._expression_is_tainted(node.value)
                or self._expression_is_local_container(node.value)
            )
        )
        data_only = (
            node.value is not None
            and (
                self.policy != "untrusted_recipe"
                or self._expression_is_data_only(node.value)
            )
        )
        if node.value is not None:
            self._record_container_write(
                node.target, tainted=tainted, data_only=data_only
            )
        if self.policy == "untrusted_recipe" and node.value is not None:
            self._bind_assignment_targets([node.target], node.value)
            self._bind_cad_capability_targets([node.target], node.value)
            self._mark_local_targets_bound([node.target])

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Attribute):
            _reject_at(
                node,
                "attribute_assignment",
                "attribute assignment is not permitted",
            )
        if self.policy == "untrusted_recipe" and isinstance(
            node.target, ast.Subscript
        ):
            _reject_at(
                node.target,
                "dynamic_access_not_allowed",
                "augmented assignment to container elements is not permitted",
            )
        if (
            self.policy == "untrusted_recipe"
            and isinstance(node.target, ast.Name)
            and node.target.id not in self._bound_local_names
        ):
            _reject_at(
                node.target,
                "name_not_allowed",
                f"local name {node.target.id!r} is not definitely bound here",
            )
        self._reject_tainted_subscript_target(node.target)
        self.visit(node.target)
        self.visit(node.value)
        if self.policy == "untrusted_recipe" and (
            self._expression_may_invoke_cq_protocol(node.target)
            or self._expression_may_invoke_cq_protocol(node.value)
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "augmented assignment may not consume CAD capabilities",
            )
        if self.policy == "untrusted_recipe" and isinstance(node.target, ast.Name):
            if (
                node.target.id in self._tainted_names
                and node.target.id not in self._local_container_names
            ):
                _reject_at(
                    node.target,
                    "dynamic_access_not_allowed",
                    "augmented assignment may not mutate borrowed params data",
                )
            self._reject_active_iterator_mutation(node.target, node)
        tainted = self.policy == "untrusted_recipe" and (
            self._expression_is_tainted(node.target)
            or self._expression_is_tainted(node.value)
        )
        data_only = self.policy != "untrusted_recipe" or (
            self._expression_is_data_only(node.target)
            and self._expression_is_data_only(node.value)
        )
        if self.policy == "untrusted_recipe" and isinstance(node.target, ast.Name):
            self._cad_capability_names.discard(node.target.id)
            self._cad_maybe_capability_names.discard(node.target.id)
            self._auxiliary_cq_maybe_names.discard(node.target.id)
            self._data_only_names.discard(node.target.id)
            if data_only:
                self._data_only_names.add(node.target.id)
            if node.target.id in self._local_container_names:
                if tainted:
                    self._taint_container_name(node.target.id)
                if not data_only:
                    self._discard_data_only_aliases(node.target.id)
            else:
                self._tainted_names.discard(node.target.id)
                if tainted:
                    self._tainted_names.add(node.target.id)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        _reject_at(
            node,
            "node_not_allowed",
            "assignment expressions are not permitted",
        )

    def visit_If(self, node: ast.If) -> None:
        if (
            self.policy == "untrusted_recipe"
            and self._expression_may_invoke_cq_protocol(node.test)
        ):
            _reject_at(
                node.test,
                "implicit_protocol_not_allowed",
                "CAD capabilities may not be used as conditions",
            )
        self.visit(node.test)
        entry = self._snapshot_provenance()
        for statement in node.body:
            self.visit(statement)
        body_state = self._snapshot_provenance()
        self._restore_provenance(entry)
        for statement in node.orelse:
            self.visit(statement)
        else_state = self._snapshot_provenance()
        body_continues = not _block_always_terminates(node.body)
        else_continues = not _block_always_terminates(node.orelse)
        if body_continues and else_continues:
            continuation = self._join_provenance(body_state, else_state)
        elif body_continues:
            continuation = body_state
        elif else_continues:
            continuation = else_state
        else:
            continuation = entry
        self._restore_provenance(continuation)

    def visit_IfExp(self, node: ast.IfExp) -> None:
        if (
            self.policy == "untrusted_recipe"
            and self._expression_may_invoke_cq_protocol(node.test)
        ):
            _reject_at(
                node.test,
                "implicit_protocol_not_allowed",
                "CAD capabilities may not be used as conditions",
            )
        self.visit(node.test)
        entry = self._snapshot_provenance()
        self.visit(node.body)
        body_state = self._snapshot_provenance()
        self._restore_provenance(entry)
        self.visit(node.orelse)
        else_state = self._snapshot_provenance()
        self._restore_provenance(
            self._join_provenance(body_state, else_state)
        )

    def visit_BoolOp(self, node: ast.BoolOp) -> None:
        if self.policy == "untrusted_recipe" and any(
            self._expression_may_invoke_cq_protocol(value)
            for value in node.values[:-1]
        ):
            _reject_at(
                node,
                "implicit_protocol_not_allowed",
                "CAD capabilities may not be used by boolean protocols",
            )
        self.visit(node.op)
        self.visit(node.values[0])
        possible_states = [self._snapshot_provenance()]
        current = possible_states[0]
        for value in node.values[1:]:
            self._restore_provenance(current)
            self.visit(value)
            current = self._snapshot_provenance()
            possible_states.append(current)
        self._restore_provenance(self._join_provenance(*possible_states))

    def visit_For(self, node: ast.For) -> None:
        if self.policy != "untrusted_recipe":
            self.generic_visit(node)
            return
        if self._expression_may_invoke_cq_protocol(node.iter):
            _reject_at(
                node.iter,
                "implicit_protocol_not_allowed",
                "CAD capabilities may not be used as iterators",
            )
        self.visit(node.iter)
        self._reject_ambiguous_stored_iterator(node.iter)
        active_ids = self._iterated_object_ids(node.iter)
        iter_tainted = self._expression_is_tainted(node.iter)
        iter_data_only = self._expression_is_data_only(node.iter)
        zero_iteration = self._snapshot_provenance()
        loop_entry = zero_iteration
        self._active_iterator_object_ids.append(active_ids)
        try:
            while True:
                self._restore_provenance(loop_entry)
                self._reject_tainted_subscript_target(node.target)
                self.visit(node.target)
                self._record_container_write(
                    node.target,
                    tainted=iter_tainted,
                    data_only=iter_data_only,
                )
                self._bind_iteration_target(
                    node.target,
                    tainted=iter_tainted,
                    data_only=iter_data_only,
                )
                self._mark_local_targets_bound([node.target])
                for statement in node.body:
                    self.visit(statement)
                body_exit = self._snapshot_provenance()
                if _block_always_terminates(node.body):
                    loop_entry = zero_iteration
                    break
                joined = self._join_provenance(loop_entry, body_exit)
                if joined == loop_entry:
                    break
                loop_entry = joined
        finally:
            self._active_iterator_object_ids.pop()
        self._restore_provenance(loop_entry)
        for statement in node.orelse:
            self.visit(statement)

    def _visit_scoped_comprehension(
        self,
        node: ast.AST,
        generators: list[ast.comprehension],
        result_nodes: tuple[ast.AST, ...],
    ) -> None:
        if any(generator.is_async for generator in generators):
            _reject_at(
                generators[0],
                "node_not_allowed",
                "asynchronous comprehensions are not permitted",
            )
        self._expression_taint_cache.pop(id(node), None)
        self._expression_data_only_cache.pop(id(node), None)
        self._expression_cad_maybe_cache.pop(id(node), None)
        self._expression_auxiliary_cq_maybe_cache.pop(id(node), None)
        saved: dict[
            str, tuple[bool, bool, bool, bool, bool, set[int], bool]
        ] = {}
        scope: set[str] = set()
        active_iterators = 0
        comprehension_is_data_only = True
        self._comprehension_scopes.append(scope)
        try:
            for generator in generators:
                if self._expression_may_invoke_cq_protocol(generator.iter):
                    _reject_at(
                        generator.iter,
                        "implicit_protocol_not_allowed",
                        "CAD capabilities may not be used as iterators",
                    )
                self.visit(generator.iter)
                self._reject_ambiguous_stored_iterator(generator.iter)
                self._active_iterator_object_ids.append(
                    self._iterated_object_ids(generator.iter)
                )
                active_iterators += 1
                tainted = self._expression_is_tainted(generator.iter)
                data_only = self._expression_is_data_only(generator.iter)
                comprehension_is_data_only = (
                    comprehension_is_data_only and data_only
                )
                target_names = {
                    item.id
                    for item in _iter_assignment_targets(generator.target)
                    if isinstance(item, ast.Name)
                }
                for name in target_names - saved.keys():
                    saved[name] = (
                        name in self._tainted_names,
                        name in self._data_only_names,
                        name in self._cad_capability_names,
                        name in self._cad_maybe_capability_names,
                        name in self._local_container_names,
                        set(self._container_aliases.get(name, ())),
                        name in self._auxiliary_cq_maybe_names,
                    )
                self._reject_tainted_subscript_target(generator.target)
                self.visit(generator.target)
                scope.update(target_names)
                self._record_container_write(
                    generator.target,
                    tainted=tainted,
                    data_only=data_only,
                )
                self._bind_iteration_target(
                    generator.target,
                    tainted=tainted,
                    data_only=data_only,
                )
                for condition in generator.ifs:
                    if self._expression_may_invoke_cq_protocol(condition):
                        _reject_at(
                            condition,
                            "implicit_protocol_not_allowed",
                            "CAD capabilities may not be used as conditions",
                        )
                    self.visit(condition)
                    comprehension_is_data_only = (
                        comprehension_is_data_only
                        and self._expression_is_data_only(condition)
                    )
            if (
                isinstance(node, ast.SetComp)
                and self._expression_may_invoke_cq_protocol(result_nodes[0])
            ):
                _reject_at(
                    result_nodes[0],
                    "implicit_protocol_not_allowed",
                    "CAD capabilities may not be hashed into sets",
                )
            if (
                isinstance(node, ast.DictComp)
                and self._expression_may_invoke_cq_protocol(result_nodes[0])
            ):
                _reject_at(
                    result_nodes[0],
                    "implicit_protocol_not_allowed",
                    "CAD capabilities may not be hashed as dictionary keys",
                )
            for result_node in result_nodes:
                self.visit(result_node)
            self._expression_taint_cache[id(node)] = any(
                self._expression_is_tainted(result_node)
                or self._references_local_container(result_node)
                for result_node in result_nodes
            )
            self._expression_data_only_cache[id(node)] = (
                comprehension_is_data_only
                and all(
                    self._expression_is_data_only(result_node)
                    for result_node in result_nodes
                )
            )
            self._expression_cad_maybe_cache[id(node)] = any(
                self._expression_may_be_cad_capability(result_node)
                for result_node in result_nodes
            )
            self._expression_auxiliary_cq_maybe_cache[id(node)] = any(
                self._expression_may_be_auxiliary_cq_value(result_node)
                for result_node in result_nodes
            )
        finally:
            for _ in range(active_iterators):
                self._active_iterator_object_ids.pop()
            self._restore_scoped_names(saved)
            self._comprehension_scopes.pop()

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_scoped_comprehension(node, node.generators, (node.elt,))

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_scoped_comprehension(node, node.generators, (node.elt,))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_scoped_comprehension(
            node, node.generators, (node.key, node.value)
        )


def _has_definition_time_execution(function: ast.FunctionDef) -> bool:
    """Detect expressions that execute while a function object is created."""

    if (
        function.decorator_list
        or function.args.defaults
        or any(default is not None for default in function.args.kw_defaults)
    ):
        return True
    expressions: list[ast.AST] = [
        *function.args.defaults,
        *(default for default in function.args.kw_defaults if default is not None),
    ]
    expressions.extend(
        argument.annotation
        for argument in (
            *function.args.posonlyargs,
            *function.args.args,
            *function.args.kwonlyargs,
        )
        if argument.annotation is not None
    )
    if (
        function.args.vararg is not None
        and function.args.vararg.annotation is not None
    ):
        expressions.append(function.args.vararg.annotation)
    if function.args.kwarg is not None and function.args.kwarg.annotation is not None:
        expressions.append(function.args.kwarg.annotation)
    if function.returns is not None:
        expressions.append(function.returns)
    return any(
        not _is_passive_annotation(expression)
        or any(
            isinstance(node, ast.Name) and node.id in {"build", "params"}
            for node in ast.walk(expression)
        )
        for expression in expressions
    )


def _validate_module_shape(tree: ast.Module, *, policy: SourcePolicy) -> None:
    functions: list[ast.FunctionDef] = []
    for index, statement in enumerate(tree.body):
        if (
            index == 0
            and isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            continue
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            if functions:
                _reject_at(
                    statement,
                    "import_not_allowed",
                    "imports must precede function definitions",
                )
            continue
        if isinstance(statement, ast.FunctionDef):
            functions.append(statement)
            continue
        _reject_at(
            statement,
            "top_level_statement",
            f"top-level {type(statement).__name__} is not permitted",
        )

    builds = [function for function in functions if function.name == "build"]
    if policy == "trusted_codegen":
        if len(builds) != 1:
            _reject(
                "invalid_recipe_structure",
                "source must define exactly one build function",
            )
        for function in functions:
            if _has_definition_time_execution(function):
                _reject_at(
                    function,
                    "invalid_recipe_structure",
                    "function definitions may not execute decorators, defaults, "
                    "or annotation factories",
                )
        return

    if len(functions) != 1 or len(builds) != 1:
        if functions:
            _reject_at(
                functions[0],
                "invalid_recipe_structure",
                "untrusted recipe must define only one build(params) function",
            )
        _reject(
            "invalid_recipe_structure",
            "untrusted recipe must define only one build(params) function",
        )
    build = builds[0]
    args = build.args
    if (
        [argument.arg for argument in args.args] != ["params"]
        or args.posonlyargs
        or args.kwonlyargs
        or args.vararg is not None
        or args.kwarg is not None
        or args.defaults
        or args.kw_defaults
        or build.decorator_list
        or _has_definition_time_execution(build)
        or build.type_comment is not None
        or bool(getattr(build, "type_params", ()))
    ):
        _reject_at(
            build,
            "invalid_recipe_structure",
            "untrusted recipe entry point must be exactly build(params)",
        )
    has_owned_yield = any(
        isinstance(node, (ast.Yield, ast.YieldFrom))
        for statement in build.body
        for node in ast.walk(statement)
    )
    if not _block_always_terminates(build.body) and not has_owned_yield:
        _reject_at(
            build,
            "invalid_recipe_structure",
            "every build(params) path must return candidate geometry",
        )


def validate_source(
    source: str, *, policy: SourcePolicy = "untrusted_recipe"
) -> None:
    """Reject source outside the deterministic CAD build subset."""

    if not isinstance(policy, str) or policy not in (
        "trusted_codegen",
        "untrusted_recipe",
    ):
        _reject("unknown_policy", f"unknown source policy {policy!r}")
    if not isinstance(source, str):
        _reject(
            "invalid_source_type",
            f"source must be str, not {type(source).__name__}",
        )
    if len(source) > MAX_SOURCE_BYTES:
        _reject(
            "source_too_large",
            f"source exceeds the {MAX_SOURCE_BYTES}-byte limit",
        )
    try:
        encoded = source.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SourcePolicyError("syntax_error", "source is not valid UTF-8") from exc
    except MemoryError as exc:
        raise SourcePolicyError(
            "source_too_large",
            "source could not be encoded within memory limits",
        ) from exc
    if len(encoded) > MAX_SOURCE_BYTES:
        _reject(
            "source_too_large",
            f"source is {len(encoded)} bytes; limit is {MAX_SOURCE_BYTES} bytes",
        )
    try:
        tree = ast.parse(source, mode="exec")
    except SyntaxError as exc:
        location = f"line {exc.lineno or '?'}, column {exc.offset or '?'}"
        raise SourcePolicyError(
            "syntax_error",
            f"source does not parse at {location}: {exc.msg}",
        ) from exc
    except (OverflowError, ValueError) as exc:
        raise SourcePolicyError(
            "syntax_error",
            f"source does not parse: {exc}",
        ) from exc
    except (MemoryError, RecursionError) as exc:
        raise SourcePolicyError(
            "source_too_complex",
            "source could not be parsed within complexity limits",
        ) from exc
    try:
        _validate_literal_tokens(source)
        _validate_ast_complexity(tree)
        _validate_module_shape(tree, policy=policy)
        _PolicyVisitor(policy=policy).visit(tree)
    except SourcePolicyError:
        raise
    except (MemoryError, RecursionError) as exc:
        raise SourcePolicyError(
            "source_too_complex",
            "source could not be inspected within complexity limits",
        ) from exc
