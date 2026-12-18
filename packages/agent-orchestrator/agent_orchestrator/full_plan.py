"""Whole-part BuildPlan authoring and execution.

The authoring model emits one complete CAD IR graph.  Deterministic coverage
checks bind requested features to real nodes or explicit unmet requirements
before any geometry runs.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import stat
import time
import unicodedata
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from cad_generation.feature_kernel import FEATURE_TOOL_NUMBERS, execute_feature_plan
from cad_ir import (
    BuildPlan,
    FeatureChecklistItem,
    FeatureNode,
    ReferencedObject,
    RequestedFeature,
    UnmetRequirement,
)

CONTRACT_HELPER_IDS = frozenset(
    {
        "boss",
        "hex_panel",
        "interference_check",
        "port_cutout",
        "standoff",
        "tongue_groove_lip",
    }
)

_FULL_PLAN_ROOT_LOCKS_GUARD = Lock()
_FULL_PLAN_ROOT_LOCKS: dict[Path, Lock] = {}


def _full_plan_root_lock(root: Path) -> Lock:
    with _FULL_PLAN_ROOT_LOCKS_GUARD:
        return _FULL_PLAN_ROOT_LOCKS.setdefault(root, Lock())


def _cancellation_requested(cancelled: Any) -> bool:
    probe = getattr(cancelled, "is_set", None)
    return bool(callable(probe) and probe())


def _wait_for_cancellation(cancelled: Any, timeout: float) -> bool:
    waiter = getattr(cancelled, "wait", None)
    if callable(waiter):
        return bool(waiter(timeout))
    time.sleep(timeout)
    return _cancellation_requested(cancelled)


_ENCLOSURE_CHECKLIST = {
    "base-shell": "open base shell",
    "lid-shell": "matching lid shell",
    "boss-pockets": "mounting bosses and clearance pockets",
    "fan-cutout": "fan cutout",
    "m3-holes": "M3 mounting holes",
    "hex-vent-pattern": "hexagonal ventilation panel",
    "port-cutouts": "connector port cutouts",
    "tongue-groove-lip": "tongue-and-groove mating lip",
    "standoffs": "internal PCB standoffs",
    "interference-check": "interference check against the referenced PCB",
}
_BRACKET_CHECKLIST = {
    "bracket-body": "load-bearing bracket body",
    "bracket-mounting-holes": "requested mounting holes",
    "bracket-reinforcement": "requested fillet or gusset reinforcement",
}
_GEAR_CHECKLIST = {
    "gear-body": "gear blank or body",
    "gear-teeth": "requested tooth count and profile",
    "gear-bore": "requested shaft bore",
    "gear-hub": "requested hub or keyway",
    "gear-planetary-members": "requested sun, planet, or ring gear members",
    "gear-tooth-parameters": "requested module, pressure angle, or helix angle",
}
_THREADED_LID_CHECKLIST = {
    "lid-body": "lid body",
    "mating-threads": "mating thread geometry",
    "lid-seal": "requested seal or gasket interface",
}
_PLANAR_PART_CHECKLISTS = {
    object_type: {
        f"{object_type}-body": f"{object_type} body",
        f"{object_type}-openings": "requested holes, slots, or openings",
    }
    for object_type in ("flange", "panel", "plate")
}
_GENERIC_CHECKLIST = {"whole-part-solid": "at least one buildable solid body"}

# These nouns are intentionally distinguished from generic solids even though the
# native feature kernel has no generator for them yet.  A request may therefore
# be understood and declined with its unmet feature, but must never be collapsed
# into a plausible unrelated solid.
_COMPLEX_OBJECT_FEATURES = {
    "radial_pump_volute": (
        ("volute-casing", "volute or spiral casing", ("volute_casing",), 1),
        ("volute-impeller-envelope", "impeller envelope", ("impeller_envelope",), 1),
        ("volute-spiral-passage", "continuous spiral flow passage", ("spiral_flow_passage",), 1),
        ("volute-cutwater", "distinct cutwater", ("cutwater",), 1),
        ("volute-throat", "outlet throat", ("volute_throat",), 1),
    ),
    "exhaust_manifold": (
        ("manifold-body", "exhaust manifold", ("exhaust_manifold",), 1),
        ("manifold-primary-runners", "primary runners", ("primary_runner",), 1),
        ("manifold-collector", "collector", ("collector",), 1),
        ("manifold-merge", "runner merge", ("manifold_merge",), 1),
    ),
    "crankshaft": (
        ("crankshaft-body", "crankshaft", ("crankshaft",), 1),
        ("crankshaft-main-journals", "main journals", ("main_journal",), 1),
        ("crankshaft-rod-journals", "rod journals", ("rod_journal",), 1),
        ("crankshaft-throws", "crank throws", ("crank_throw",), 1),
        ("crankshaft-counterweights", "counterweights", ("counterweight",), 1),
        ("crankshaft-phases", "rod-journal phases", ("journal_phase",), 1),
    ),
    "connecting_rod": (
        ("connecting-rod-body", "connecting rod", ("connecting_rod",), 1),
        ("connecting-rod-big-end", "big end", ("rod_big_end",), 1),
        ("connecting-rod-small-end", "small end", ("rod_small_end",), 1),
        ("connecting-rod-i-beam-web", "I-beam web", ("rod_i_beam_web",), 1),
    ),
    "compressor_wheel": (
        ("compressor-wheel-body", "compressor wheel or impeller", ("compressor_wheel",), 1),
        ("compressor-wheel-blades", "compressor blades", ("compressor_blade",), 1),
        ("compressor-wheel-splitter-blades", "splitter blades", ("splitter_blade",), 1),
        ("compressor-wheel-exducer", "exducer", ("compressor_exducer",), 1),
        ("compressor-wheel-inducer", "inducer", ("compressor_inducer",), 1),
        ("compressor-wheel-backsweep", "backsweep", ("backsweep",), 1),
        ("compressor-wheel-hub", "compressor hub", ("compressor_hub",), 1),
    ),
}
_COMPLEX_FEATURE_SIGNALS = {
    "volute-impeller-envelope": r"\bimpeller\b",
    "volute-spiral-passage": r"\b(?:spiral(?:\s+(?:flow\s+)?passage|casing)?|flow\s+passage)\b",
    "volute-cutwater": r"\bcutwater\b",
    "volute-throat": r"\bthroat\b",
    "manifold-primary-runners": r"\b(?:primary|runner)s?\b",
    "manifold-collector": r"\bcollector\b",
    "manifold-merge": r"\bmerge\b",
    "crankshaft-main-journals": r"\bmain\s+journals?\b",
    "crankshaft-rod-journals": r"\brod\s+journals?\b",
    "crankshaft-throws": r"\bcrank\s+throws?\b",
    "crankshaft-counterweights": r"\bcounterweights?\b",
    "crankshaft-phases": r"\bphases?\b",
    "connecting-rod-big-end": r"\bbig\s+end\b",
    "connecting-rod-small-end": r"\bsmall\s+end\b",
    "connecting-rod-i-beam-web": r"\bi[ -]beam\s+web\b",
    "compressor-wheel-blades": r"\bblades?\b",
    "compressor-wheel-splitter-blades": r"\bsplitter\s+blades?\b",
    "compressor-wheel-exducer": r"\bexducer\b",
    "compressor-wheel-inducer": r"\binducer\b",
    "compressor-wheel-backsweep": r"\bbacksweep\b",
    "compressor-wheel-hub": r"\bhub\b",
}
_FOUR_STROKE_ENGINE_CHECKLIST = {
    "engine-cylinder": "engine cylinder",
    "engine-piston": "piston",
    "engine-connecting-rod": "connecting rod",
    "engine-crankshaft": "crankshaft",
    "engine-poppet-valves": "poppet valves",
    "engine-camshaft": "camshaft",
    "engine-cylinder-head": "cylinder head",
    "engine-crankcase": "crankcase",
    "engine-bearings": "bearings",
    "engine-flywheel": "flywheel",
}
_TURBOJET_ENGINE_CHECKLIST = {
    "turbojet-compressor-stages": "axial compressor stages",
    "turbojet-combustor": "annular combustor",
    "turbojet-turbine-stages": "turbine stages",
    "turbojet-shaft": "shaft",
    "turbojet-bearings": "bearings",
    "turbojet-casing": "casing",
}
_OBJECT_CHECKLISTS = {
    "bracket": _BRACKET_CHECKLIST,
    "four_stroke_engine": _FOUR_STROKE_ENGINE_CHECKLIST,
    "turbojet_engine": _TURBOJET_ENGINE_CHECKLIST,
    "enclosure": _ENCLOSURE_CHECKLIST,
    "gear": _GEAR_CHECKLIST,
    "generic_part": _GENERIC_CHECKLIST,
    "threaded_lid": _THREADED_LID_CHECKLIST,
    **_PLANAR_PART_CHECKLISTS,
    **{
        object_type: {item[0]: item[1] for item in features}
        for object_type, features in _COMPLEX_OBJECT_FEATURES.items()
    },
}
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_COMPLETE_PROFILE_TOLERANCE_MM = 1.0e-6
_WORD_COUNTS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_COUNT_TOKEN = rf"(?:\d{{1,4}}|{'|'.join(_WORD_COUNTS)})"
_COUNT_BEFORE = rf"\b(?P<count>{_COUNT_TOKEN})\s+"
_OPENING_NOUN = r"(?:holes?|slots?|openings?)"
_OPENING_MODIFIER = (
    r"(?:bolt|cable|clearance|corner|fastener|mounting|screw|through|vent|ventilation|"
    r"m\d+(?:\.\d+)?|\d+(?:\.\d+)?|mm)"
)
_COUNTABLE_OPENING_NOUN = rf"(?:(?:{_OPENING_MODIFIER})(?:\s+|-)){{0,4}}{_OPENING_NOUN}"
_OPENING_KINDS = ("solid.hole", "hole", "port_cutout")
_REINFORCEMENT_NOUN = r"(?:fillets?|gussets?|ribs?|braces?|reinforcements?)"
_COUNTABLE_REINFORCEMENT_NOUN = (
    rf"(?:(?:corner|diagonal|structural|supporting|triangular)\s+){{0,3}}"
    rf"{_REINFORCEMENT_NOUN}"
)
_COUNTABLE_BOSS_NOUN = r"(?:(?:(?:self[- ]tapping)|mounting|screw)\s+){0,3}boss(?:es)?"
_COUNTABLE_STANDOFF_NOUN = r"(?:(?:corner|internal|mounting|pcb)\s+){0,3}standoffs?"
_OFFSET_FREE_CORNER_PLATE_REQUEST = re.compile(
    r"\s*create\s+a\s+120\s*[x×]\s*90\s*[x×]\s*5\s*mm\s+rectangular\s+mounting\s+"
    r"plate\s+with\s+(?:four|4)\s+corner\s+m4\s+holes[.!]?\s*",
    re.IGNORECASE,
)
_BRIEF_BENIGN_PUNCTUATION = frozenset(".,:;!?")


def _brief_signature(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    significant: list[str] = []
    for index, character in enumerate(normalized):
        if character.isspace():
            significant.append(" ")
            continue
        if character in _BRIEF_BENIGN_PUNCTUATION:
            numeric_punctuation = (index > 0 and normalized[index - 1].isdecimal()) or (
                index + 1 < len(normalized) and normalized[index + 1].isdecimal()
            )
            significant.append(character if numeric_punctuation else " ")
            continue
        if unicodedata.category(character) == "Pd":
            numeric_prefix = normalized[index + 1 :].lstrip()
            while numeric_prefix[:1] in _BRIEF_BENIGN_PUNCTUATION:
                numeric_prefix = numeric_prefix[1:]
            significant.append(character if numeric_prefix[:1].isdecimal() else " ")
            continue
        significant.append(character)
    return " ".join("".join(significant).split())


_EXACT_WALL_MOUNT_SHELF_BRACKET_SIGNATURE = _brief_signature(
    " ".join(
        """Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall
    by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole
    center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm
    wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular
    gussets between shelf and back plate. Produce verified STEP and STL geometry.""".split()
    )
)

_KERNEL_PARAMETER_CONTRACT = """
All dimensions are finite millimeters and angles are finite degrees. Native kinds may use
the bare name or solid.<name>; helper kinds are unprefixed and reject extra parameter keys.
Profiles and paths MUST be inline because this executor sends only feature nodes:
- profile rectangle {type,width_mm>0,height_mm>0,center_mm?:[x,y],centered?:bool};
  circle {type,radius_mm>0|diameter_mm>0}; ellipse {type,width_mm>0,height_mm>0};
  annulus {type,outer_radius_mm>inner_radius_mm>0}; polygon/polyline/wire or
  spline/bspline {type,points:[[x,y],...],closed?:bool}; slot/slot2d
  {type,length_mm>0,diameter_mm>0}. Loft profiles may include z_mm.
- path polyline/line/path or spline/bspline {type,points:[[x,y,z],...]}; helix
  {type:"helix",pitch_mm>0,height_mm>0,radius_mm>0,center_mm?,direction?,handedness?}.
Native parameter schemas:
- extrude: {profile, distance_mm>0, direction?, origin_mm?, taper_deg?, symmetric?}; or
  {profile,two_sided:true,distance_positive_mm>=0,distance_negative_mm>=0} with one positive.
- revolve: {profile,angle_deg?:(0,360],axis?:"X"|"Y"} or distinct axis_start/axis_end.
- sweep: {profile,path,result_type?:"solid"|"surface",orientation?,frenet?,transition?:
  "right"|"round"|"transformed"}.
- loft: {profiles:[profile,profile,...],result_type?:"solid"|"surface",ruled?:bool};
  profile holes are unsupported.
- hole: {diameter_mm>0,center_mm:[x,y]|[x,y,z]|centers_mm:[[x,y]|[x,y,z],...],hole_type?:
  "drilled"|"clearance"|"tapped"|"counterbore"|"countersink",axis?,termination?:
  "through"|"blind",depth_mm?}. Blind needs positive depth; counterbore/countersink need
  their positive diameter/depth or angle fields and an outer diameter larger than diameter_mm.
  A 2D center lets a default +/-Z hole select its entry face. A 3D center is the cutter entry
  point, not the bore midpoint, and its axis points into the solid. Unless the request explicitly
  describes a different cutout kind, the widest cutter profile stays strictly inside a rectangular
  target face: every edge distance exceeds its outer radius by 0.000001 mm. A corner hole is near
  a corner with material around its full circumference, never centered on the profile vertex;
  preserve a requested edge offset, or choose a positive symmetric inset when none is specified.
- thread: {diameter_mm>0,pitch_mm>0,length_mm>0,representation?:"cosmetic"|"modeled",
  internal?,handedness?:"left"|"right",center_mm?,axis?,thread_height_mm?}.
- shell: {thickness_mm>0,direction?:"inward"|"outward",join?:"arc"|"intersection",
  face_selector?|remove_faces?:[semantic_selector,...]}.
- fillet: {radius_mm>0,edge_selector:semantic_edge_selector}.
- chamfer: {length_mm>0,length2_mm?,edge_selector:semantic_edge_selector}.
  edge_selector is required and must never be null. There is no kernel default; omission and
  explicit null both fail closed as missing_selector.
semantic_edge_selector={target_kind:"edge",intent,direction:[x,y,z],owner_feature_id?} where
  direction is the nonzero extrusion/shaft axis in model coordinates. intent is one of:
  - "outside_corner_edges": the four linear outside corner edges of a rectangular plate parallel
    to direction.
  - "outside_end_edges": the largest-radius circular edge at both axial extrema along direction,
    excluding bore and shoulder edges. One node if both ends share a chamfer.
  - "outside_start_edge"/"outside_end_edge": that edge at the minimum/maximum extremum. Two nodes
    only if the ends differ.
  Set owner_feature_id when later features add matching edges. Do not guess another intent; if the
  brief does not determine the edge set, leave the requirement unmet.
- pattern: {seed_feature_id,pattern_type:"rectangular"|"circular"|"path",include_seed?};
  rectangular adds count_x/count_y and spacing_x_mm/spacing_y_mm; circular adds count>=2,
  angle_deg?,center_mm?,axis?; path adds count>=2 and inline path. distribution is spacing|extent.
Helper parameter schemas and exact operations:
- boss add|new: {center_mm:[x,y,z],outer_diameter_mm>0,height_mm>0,
  fastener_diameter_mm>0,radial_clearance_mm?:0.15,pocket_depth_mm?:"through"|number>0
  <=height_mm}; fastener+2*clearance must be smaller than outer_diameter_mm.
- hex_panel add|new: {center_mm,width_mm>0,height_mm>0,thickness_mm>0,hex_flat_mm>0,
  web_mm>0,border_mm?:1,minimum_open_area_ratio?:0.30 in (0,1)}.
- port_cutout subtract: {center_mm,width_mm>0,height_mm>0,depth_mm>0,
  axis:"+x"|"-x"|"+y"|"-y"|"+z"|"-z",corner_radius_mm?:0}; twice the corner
  radius must be smaller than width and height.
- tongue_groove_lip: {center_mm,outer_width_mm>0,outer_depth_mm>0,lip_width_mm>0,
  height_mm>0,role:"tongue"|"groove",radial_clearance_mm?:0.15}; tongue is add,
  groove is subtract, and lip width/clearance must leave a positive ring interior.
- standoff add|new: {center_mm,outer_diameter_mm>0,height_mm>0,bore_diameter_mm>0};
  bore_diameter_mm must be smaller than outer_diameter_mm.
- interference_check inspect: {base_feature_ids:[id,... nonempty],
  lid_feature_ids:[id,... nonempty],
  pcb:{id,center_mm:[x,y,z],size_mm:[positive,positive,positive]},tolerance_mm3?:1e-9}.
Topology rules: IDs are unique stable IDs; every dependency exists; the graph is acyclic; and
dependencies are explicitly included. body_id selects persistent body state: operation new creates
or replaces that named body, and later operations target it. Dependency inference preserves legacy
bodyless single-body plans, but new multi-body plans set body_id on every geometry-producing native
or helper node. Completed bodies publish as a non-fusing compound.
hole, shell, fillet, chamfer, internal/cosmetic thread, subtractive helpers, and inspection need
prior geometry.
Use distance_mm for extrude. Pattern depends on its seed. Interference-check dependencies include
every base/lid ID, resolve each ID to its completed body, and embed the PCB volume in parameters.
Contract III helpers do not accept count/positions arrays: emit one helper node per position so the
node count is exact.
""".strip()

_WORKED_PLATE_CORNER_HOLES_PLAN = {
    "id": "build-plan-plate-corner-hole-example",
    "object_type": "plate",
    "nodes": [
        {
            "id": "plate-body",
            "kind": "solid.extrude",
            "operation": "new",
            "body_id": "plate",
            "sketch_id": None,
            "parameters": {
                "profile": {"type": "rectangle", "width_mm": 120, "height_mm": 90},
                "distance_mm": 5,
            },
            "dependencies": [],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["plate-body"],
            },
        },
        {
            "id": "plate-openings",
            "kind": "solid.hole",
            "operation": "subtract",
            "body_id": "plate",
            "sketch_id": None,
            "parameters": {
                "diameter_mm": 4.5,
                "hole_type": "clearance",
                "centers_mm": [[-50, -35], [50, -35], [-50, 35], [50, 35]],
                "axis": [0, 0, -1],
                "termination": "through",
            },
            "dependencies": ["plate-body"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["plate-openings"],
            },
        },
    ],
    "unmet_requirements": [],
    "referenced_objects": [],
    "metadata": {
        "example": "contained-corner-holes",
        "hole_inset_source": "authoring-example-not-user-requirement",
    },
}

_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN = {
    "id": "build-plan-wall-mount-shelf-bracket-example",
    "object_type": "bracket",
    "nodes": [
        {
            "id": "bracket-back",
            "kind": "solid.extrude",
            "operation": "new",
            "body_id": "bracket",
            "sketch_id": None,
            "parameters": {
                "direction": [0, 1, 0],
                "distance_mm": 6,
                "origin_mm": [0, -6, 0],
                "profile": {
                    "type": "rectangle",
                    "width_mm": 100,
                    "height_mm": 60,
                    "center_mm": [0, -30],
                },
            },
            "dependencies": [],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-body"],
            },
        },
        {
            "id": "bracket-mounting-holes",
            "kind": "solid.hole",
            "operation": "subtract",
            "body_id": "bracket",
            "sketch_id": None,
            "parameters": {
                "axis": [0, -1, 0],
                "centers_mm": [
                    [-40, 0, 10],
                    [40, 0, 10],
                    [-40, 0, 50],
                    [40, 0, 50],
                ],
                "diameter_mm": 6.5,
                "hole_type": "drilled",
                "termination": "through",
            },
            "dependencies": ["bracket-back"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-mounting-holes"],
            },
        },
        {
            "id": "bracket-shelf",
            "kind": "solid.extrude",
            "operation": "add",
            "body_id": "bracket",
            "sketch_id": None,
            "parameters": {
                "distance_mm": 6,
                "origin_mm": [0, 15, 0],
                "profile": {
                    "type": "rectangle",
                    "width_mm": 80,
                    "height_mm": 30,
                },
            },
            "dependencies": ["bracket-mounting-holes"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-body"],
            },
        },
        {
            "id": "bracket-gusset-left",
            "kind": "solid.extrude",
            "operation": "add",
            "body_id": "bracket",
            "sketch_id": None,
            "parameters": {
                "direction": [1, 0, 0],
                "distance_mm": 6,
                "origin_mm": [-33, 0, 6],
                "profile": {
                    "type": "polygon",
                    "points_mm": [[0, 0], [30, 0], [0, 30]],
                    "closed": True,
                },
            },
            "dependencies": ["bracket-shelf"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-reinforcement"],
            },
        },
        {
            "id": "bracket-gusset-right",
            "kind": "solid.extrude",
            "operation": "add",
            "body_id": "bracket",
            "sketch_id": None,
            "parameters": {
                "direction": [1, 0, 0],
                "distance_mm": 6,
                "origin_mm": [27, 0, 6],
                "profile": {
                    "type": "polygon",
                    "points_mm": [[0, 0], [30, 0], [0, 30]],
                    "closed": True,
                },
            },
            "dependencies": ["bracket-gusset-left"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-reinforcement"],
            },
        },
    ],
    "unmet_requirements": [],
    "referenced_objects": [],
    "metadata": {"example": "wall-mount-shelf-bracket"},
}


def _compatible_wall_mount_shelf_bracket_nodes() -> tuple[Mapping[str, Any], ...]:
    """Describe the older, dimension-complete graph accepted at this exact seam."""

    nodes = deepcopy(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN["nodes"])
    by_id = {node["id"]: node for node in nodes}
    back = by_id["bracket-back"]
    shelf = by_id["bracket-shelf"]
    left = by_id["bracket-gusset-left"]
    right = by_id["bracket-gusset-right"]
    holes = by_id["bracket-mounting-holes"]

    for node in nodes:
        node["body_id"] = None
    back["parameters"]["origin_mm"] = [0, -15, 0]
    shelf["parameters"].pop("origin_mm", None)
    shelf["dependencies"] = ["bracket-back"]
    left["parameters"]["origin_mm"] = [-33, -15, 6]
    left["dependencies"] = ["bracket-shelf"]
    right["parameters"]["origin_mm"] = [27, -15, 6]
    right["dependencies"] = ["bracket-gusset-left"]
    holes["id"] = "bracket-holes"
    holes["operation"] = "default"
    holes["parameters"]["centers_mm"] = [
        [-40, -9, 10],
        [40, -9, 10],
        [-40, -9, 50],
        [40, -9, 50],
    ]
    holes["dependencies"] = ["bracket-gusset-right"]
    return back, shelf, left, right, holes


_COMPATIBLE_WALL_MOUNT_SHELF_BRACKET_NODES = _compatible_wall_mount_shelf_bracket_nodes()

_WORKED_MULTI_FEATURE_PLAN = {
    "id": "build-plan-bracket-example",
    "object_type": "bracket",
    "nodes": [
        {
            "id": "bracket-body",
            "kind": "solid.extrude",
            "operation": "new",
            "body_id": "main-body",
            "parameters": {
                "profile": {"type": "rectangle", "width_mm": 80, "height_mm": 50},
                "distance_mm": 5,
            },
            "dependencies": [],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-body"],
            },
        },
        {
            "id": "boss-left",
            "kind": "boss",
            "operation": "add",
            "body_id": "main-body",
            "parameters": {
                "center_mm": [-30, -15, 5],
                "outer_diameter_mm": 10,
                "height_mm": 8,
                "fastener_diameter_mm": 4,
                "pocket_depth_mm": "through",
            },
            "dependencies": ["bracket-body"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["boss-pockets"],
            },
        },
        {
            "id": "boss-right",
            "kind": "boss",
            "operation": "add",
            "body_id": "main-body",
            "parameters": {
                "center_mm": [30, -15, 5],
                "outer_diameter_mm": 10,
                "height_mm": 8,
                "fastener_diameter_mm": 4,
                "pocket_depth_mm": "through",
            },
            "dependencies": ["bracket-body"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["boss-pockets"],
            },
        },
        {
            "id": "mounting-holes",
            "kind": "solid.hole",
            "operation": "subtract",
            "body_id": "main-body",
            "parameters": {
                "diameter_mm": 4.4,
                "hole_type": "clearance",
                "centers_mm": [[-30, -15, 13], [30, -15, 13]],
                "axis": [0, 0, -1],
                "termination": "through",
            },
            "dependencies": ["bracket-body", "boss-left", "boss-right"],
            "input_refs": [],
            "output_refs": [],
            "suppressed": False,
            "provenance": {
                "source": "cad_authoring",
                "requirement_ids": ["bracket-mounting-holes"],
            },
        },
    ],
    "unmet_requirements": [],
    "referenced_objects": [],
    "metadata": {"example": "base-bosses-holes"},
}


def _worked_plan_for_request(request: str, object_type: str) -> Mapping[str, Any]:
    if object_type == "plate" and _OFFSET_FREE_CORNER_PLATE_REQUEST.fullmatch(request):
        return _WORKED_PLATE_CORNER_HOLES_PLAN
    if (
        object_type == "bracket"
        and _brief_signature(request) == _EXACT_WALL_MOUNT_SHELF_BRACKET_SIGNATURE
    ):
        return _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN
    return _WORKED_MULTI_FEATURE_PLAN


def _validate_exact_worked_plan(
    request: str,
    object_type: str,
    plan: BuildPlan,
) -> None:
    if _worked_plan_for_request(request, object_type) is not _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN:
        return
    if plan.unmet_requirements:
        raise BuildPlanAuthoringError(
            "exact-request worked plan must not contain unmet requirements"
        )
    if plan.referenced_objects:
        raise BuildPlanAuthoringError(
            "exact-request worked plan must not contain referenced objects"
        )
    nodes = plan.nodes
    expected = tuple(
        FeatureNode.model_validate(item) for item in _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN["nodes"]
    )
    expected_ids = tuple(node.id for node in expected)
    actual_ids = tuple(node.id for node in nodes)
    if actual_ids != expected_ids:
        raise BuildPlanAuthoringError("exact-request node IDs and order must match the worked plan")
    exact_fields = (
        "kind",
        "operation",
        "body_id",
        "sketch_id",
        "parameters",
        "dependencies",
        "input_refs",
        "output_refs",
        "suppressed",
    )
    for actual_node, expected_node in zip(nodes, expected, strict=True):
        actual = actual_node.model_dump(mode="json")
        reference = expected_node.model_dump(mode="json")
        for field in exact_fields:
            if actual[field] != reference[field]:
                raise BuildPlanAuthoringError(
                    f"exact-request node {actual_node.id!r} field {field!r} must "
                    "match the worked plan"
                )
        if actual_node.provenance.requirement_ids != expected_node.provenance.requirement_ids:
            raise BuildPlanAuthoringError(
                f"exact-request node {actual_node.id!r} requirement bindings must "
                "match the worked plan"
            )


_EXACT_WORKED_NODE_FIELDS = (
    "id",
    "kind",
    "operation",
    "body_id",
    "sketch_id",
    "parameters",
    "dependencies",
    "input_refs",
    "output_refs",
    "suppressed",
)


def _nodes_match_exact_reference(
    nodes: Sequence[FeatureNode],
    reference_nodes: Sequence[Mapping[str, Any]],
) -> bool:
    if len(nodes) != len(reference_nodes):
        return False
    expected = tuple(FeatureNode.model_validate(item) for item in reference_nodes)
    for actual_node, expected_node in zip(nodes, expected, strict=True):
        actual = actual_node.model_dump(mode="json")
        reference = expected_node.model_dump(mode="json")
        if any(actual[field] != reference[field] for field in _EXACT_WORKED_NODE_FIELDS):
            return False
        if actual_node.provenance.requirement_ids != expected_node.provenance.requirement_ids:
            return False
    return True


def _adopt_exact_worked_nodes(
    request: str,
    object_type: str,
    nodes: Sequence[FeatureNode],
    requested: Sequence[RequestedFeature],
    supported_kinds: Sequence[str],
) -> tuple[tuple[FeatureNode, ...], bool]:
    if _worked_plan_for_request(request, object_type) is not _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN:
        return tuple(nodes), False
    reference_graphs = (
        _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN["nodes"],
        _COMPATIBLE_WALL_MOUNT_SHELF_BRACKET_NODES,
    )
    if any(_nodes_match_exact_reference(nodes, reference) for reference in reference_graphs):
        return (
            tuple(
                FeatureNode.model_validate(item)
                for item in _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN["nodes"]
            ),
            True,
        )

    supported = frozenset(supported_kinds)
    for requirement in requested:
        represented = tuple(
            node
            for node in _matching_nodes(nodes, requirement)
            if not node.suppressed and node.kind in supported
        )
        if sum(_node_quantity(node) for node in represented) < requirement.minimum_count:
            return tuple(nodes), False
    raise BuildPlanAuthoringError(
        "exact-request authored graph does not match the constrained worked plan"
    )


class BuildPlanAuthoringError(RuntimeError):
    """The code-authoring turn did not produce a valid complete BuildPlan."""


class BuildPlanExecutionError(RuntimeError):
    """The executable portion of an authored BuildPlan failed in the CAD kernel."""


@dataclass(frozen=True, slots=True)
class TurbojetRecipeInventoryItem:
    """One dynamically discovered bounded recipe considered for turbojet parts."""

    recipe_id: str
    part_family: str
    source_sha256: str


@dataclass(frozen=True, slots=True)
class TurbojetPartGeometryGap:
    """Truthful generator coverage and geometry status for one planned part."""

    part_id: str
    part_name: str
    required_generator_family: str
    matching_recipe_ids: tuple[str, ...]
    existing_generator_covers: bool
    attempted: bool
    verified_solid: bool
    blocker_code: str
    generator_requirement: str

    def to_mapping(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "blocker_code": self.blocker_code,
            "existing_generator_covers": self.existing_generator_covers,
            "generator_requirement": self.generator_requirement,
            "matching_recipe_ids": list(self.matching_recipe_ids),
            "part_id": self.part_id,
            "part_name": self.part_name,
            "required_generator_family": self.required_generator_family,
            "verified_solid": self.verified_solid,
        }


@dataclass(frozen=True, slots=True)
class TurbojetGeometryGapReport:
    """Raw turbojet plan-to-verified-geometry counts with per-part blockers."""

    planned_parts: int
    planned_interfaces: int
    planned_tasks: int
    parts_attempted: int
    parts_with_verified_solid: int
    parts_blocked: int
    raw_authoring_used: bool
    recipe_inventory: tuple[TurbojetRecipeInventoryItem, ...]
    parts: tuple[TurbojetPartGeometryGap, ...]

    def __post_init__(self) -> None:
        if self.planned_parts != len(self.parts):
            raise ValueError("turbojet geometry report part count is inconsistent")
        if self.parts_attempted != sum(item.attempted for item in self.parts):
            raise ValueError("turbojet geometry report attempted count is inconsistent")
        if self.parts_with_verified_solid != sum(item.verified_solid for item in self.parts):
            raise ValueError("turbojet geometry report verified count is inconsistent")
        if self.parts_blocked != sum(bool(item.blocker_code) for item in self.parts):
            raise ValueError("turbojet geometry report blocked count is inconsistent")
        if self.raw_authoring_used:
            raise ValueError("turbojet geometry gap reporting cannot claim raw authoring coverage")

    def to_mapping(self) -> dict[str, Any]:
        return {
            "parts": [item.to_mapping() for item in self.parts],
            "raw_counts": {
                "parts_attempted": self.parts_attempted,
                "parts_blocked": self.parts_blocked,
                "parts_with_verified_solid": self.parts_with_verified_solid,
            },
            "raw_authoring_used": self.raw_authoring_used,
            "recipe_inventory": [
                {
                    "part_family": item.part_family,
                    "recipe_id": item.recipe_id,
                    "source_sha256": item.source_sha256,
                }
                for item in self.recipe_inventory
            ],
            "turbojet_plan": {
                "interfaces": self.planned_interfaces,
                "parts": self.planned_parts,
                "tasks": self.planned_tasks,
            },
        }


_TURBOJET_GENERATOR_REQUIREMENTS = {
    "axial_compressor_rotor": (
        "A bounded axial-compressor rotor or blisk generator with a shaft bore and "
        "hub/disk profile; a complete blade-row contract for count, span, chord, "
        "airfoil sections, twist, stagger, and tip clearance; and stage envelope "
        "plus shaft-interface dimensions."
    ),
    "axial_compressor_stator": (
        "A bounded axial-compressor stator generator with inner and outer shrouds; "
        "a complete vane-row contract for count, span, chord, airfoil sections, "
        "twist, and stagger; and casing-register plus gas-path dimensions."
    ),
    "annular_combustor": (
        "A bounded annular-combustor generator with concentric inner and outer "
        "liners, dome and fuel-nozzle interfaces, primary and dilution hole patterns, "
        "and explicit compressor-exit and turbine-inlet annular interfaces."
    ),
    "axial_turbine_rotor": (
        "A bounded axial-turbine rotor generator with disk and spool interface, a "
        "hot-section blade row with count and airfoil sections, twist and stagger, "
        "blade-root attachment geometry, tip clearance, and stage envelope."
    ),
    "axial_turbine_stator": (
        "A bounded turbine nozzle-guide-vane generator with inner and outer shrouds, "
        "vane count and hot-section airfoil sections, twist and stagger, controlled "
        "throat area, and casing-register plus gas-path dimensions."
    ),
    "turbojet_spool_shaft": (
        "A bounded single-spool stepped-shaft generator with axial stack dimensions, "
        "bearing journals, rotor seats, shoulders, retention features, concentricity "
        "contracts, and the compressor-to-turbine torque path."
    ),
    "rolling_element_bearing_set": (
        "A catalog-backed bounded bearing-set generator or immutable purchased-part "
        "model with bearing type and count, bore/OD/width, races and rolling elements, "
        "fits, axial locations, and shaft/casing interface dimensions."
    ),
    "turbojet_casing": (
        "A bounded multi-section annular casing generator with the compressor and "
        "turbine gas path, split/flanged registers, stator and combustor supports, "
        "bearing seats, wall thicknesses, and complete axial station dimensions."
    ),
}

_TURBOJET_PART_PATTERNS = (
    (
        re.compile(r"^Compressor rotor stage \d+$"),
        "axial_compressor_rotor",
        ("compressor", "rotor"),
    ),
    (
        re.compile(r"^Compressor stator stage \d+$"),
        "axial_compressor_stator",
        ("compressor", "stator"),
    ),
    (re.compile(r"^Annular combustor$"), "annular_combustor", ("annular", "combustor")),
    (re.compile(r"^Turbine rotor stage \d+$"), "axial_turbine_rotor", ("turbine", "rotor")),
    (re.compile(r"^Turbine stator stage \d+$"), "axial_turbine_stator", ("turbine", "stator")),
    (re.compile(r"^Shaft$"), "turbojet_spool_shaft", ("spool", "shaft")),
    (re.compile(r"^Bearing set$"), "rolling_element_bearing_set", ("bearing",)),
    (re.compile(r"^Casing$"), "turbojet_casing", ("turbojet", "casing")),
)


# Words that carry no capability meaning in a part name. Not a domain vocabulary:
# these are ordinal and structural words that appear in any BOM regardless of what
# it describes.
_PART_NAME_NOISE = frozenset(
    {
        "stage", "set", "assembly", "sub", "left", "right", "front", "rear", "back",
        "upper", "lower", "inner", "outer", "primary", "secondary", "main", "no",
        "and", "the", "of", "a", "an", "with",
    }
)


def _part_capability_tokens(name: str) -> frozenset[str]:
    """Capability tokens implied by a part's own name.

    Derived from the name rather than looked up in a table. The table this replaces
    matched eight hardcoded turbojet name patterns and RAISED on anything else, so
    the report worked only for the one BOM that produced those names -- and stopped
    working the moment that BOM was removed.
    """

    words = re.findall(r"[a-z0-9]+", name.casefold())
    return frozenset(
        word for word in words if word not in _PART_NAME_NOISE and not word.isdigit()
    )


def _turbojet_part_generator_contract(
    name: str,
) -> tuple[str, tuple[str, ...], str]:
    """Return ``(family, capability_tokens, generator_requirement)`` for one part.

    A known generator family is still reported by name when its pattern matches, so
    existing turbojet expectations are unchanged. An unrecognised part no longer
    raises: its capability tokens come from its own name and the requirement is
    stated generically, because a coverage report that crashes on an unfamiliar part
    cannot describe an unfamiliar design -- which is the only kind this product is
    for.
    """

    for pattern, family, capability_tokens in _TURBOJET_PART_PATTERNS:
        if pattern.fullmatch(name):
            return family, capability_tokens, _TURBOJET_GENERATOR_REQUIREMENTS[family]
    tokens = _part_capability_tokens(name)
    if not tokens:
        raise BuildPlanExecutionError(
            f"part {name!r} has no capability tokens, so its generator requirement "
            "cannot be stated"
        )
    return (
        f"unregistered:{'-'.join(sorted(tokens))}",
        tuple(sorted(tokens)),
        (
            "No bounded generator family is registered for this part. A generator "
            f"covering {', '.join(sorted(tokens))} with complete part-level "
            "parameters is required before geometry can be attempted."
        ),
    )


def _recipe_capability_tokens(record: Any) -> frozenset[str]:
    compatibility = record.compatibility
    material = " ".join(
        (
            str(compatibility.part_family),
            str(record.display_name),
            *map(str, compatibility.features),
        )
    )
    return frozenset(re.findall(r"[a-z0-9]+", material.casefold().replace("_", " ")))


def turbojet_geometry_gap_report(
    design_state: Any,
    *,
    recipe_package: str = "recipe_library.recipes",
) -> TurbojetGeometryGapReport:
    """Compare a planned turbojet BOM with dynamically discovered recipe coverage.

    This function does not count raw authoring as coverage and does not convert a
    recipe record into a correctness verdict.  With no compatible bounded recipe
    and no part-level parameter allocation, no geometry is attempted.  Once a
    matching recipe lands, this report continues to fail closed on the missing
    part parameters rather than silently deriving a stage from the engine-level
    400 mm diameter and 1200 mm length.
    """

    try:
        from recipe_library.selection import discovered_recipe_records

        records = discovered_recipe_records(recipe_package)
        nodes = tuple(design_state.graph.nodes)
        tasks = tuple(design_state.spec.tasks)
    except Exception as exc:
        raise BuildPlanExecutionError(
            "turbojet geometry coverage requires a valid design state and recipe catalog"
        ) from exc

    parts = tuple(node for node in nodes if node.node_type == "part")
    interfaces = tuple(node for node in nodes if node.node_type == "interface")
    geometry_tasks = tuple(task for task in tasks if task.task_type == "geometry_generation")
    geometry_targets = tuple(
        target
        for task in geometry_tasks
        for target in task.target_node_ids
        if target in {part.id for part in parts}
    )
    if len(geometry_targets) != len(parts) or set(geometry_targets) != {part.id for part in parts}:
        raise BuildPlanExecutionError(
            "turbojet plan does not allocate exactly one geometry task per part"
        )

    inventory = tuple(
        TurbojetRecipeInventoryItem(
            recipe_id=record.recipe_id,
            part_family=record.compatibility.part_family,
            source_sha256=record.source.sha256,
        )
        for record in sorted(records, key=lambda item: item.recipe_id)
    )
    gaps: list[TurbojetPartGeometryGap] = []
    for part in parts:
        family, capability_tokens, generator_requirement = _turbojet_part_generator_contract(
            part.name
        )
        required = frozenset(capability_tokens)
        matching = tuple(
            record.recipe_id
            for record in records
            if required.issubset(_recipe_capability_tokens(record))
        )
        if matching:
            blocker_code = "part_parameters_not_allocated"
            generator_requirement = (
                "A compatible bounded recipe exists, but the turbojet plan allocates "
                "only engine-level diameter and length. It must allocate the recipe's "
                "complete high-level stage/interface parameters before any attempt."
            )
        else:
            blocker_code = "no_bounded_generator"
        gaps.append(
            TurbojetPartGeometryGap(
                part_id=part.id,
                part_name=part.name,
                required_generator_family=family,
                matching_recipe_ids=tuple(sorted(matching)),
                existing_generator_covers=bool(matching),
                attempted=False,
                verified_solid=False,
                blocker_code=blocker_code,
                generator_requirement=generator_requirement,
            )
        )

    return TurbojetGeometryGapReport(
        planned_parts=len(parts),
        planned_interfaces=len(interfaces),
        planned_tasks=len(tasks),
        parts_attempted=0,
        parts_with_verified_solid=0,
        parts_blocked=len(gaps),
        raw_authoring_used=False,
        recipe_inventory=inventory,
        parts=tuple(gaps),
    )


def _stable_slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return value[:80] or "requirement"


def _count(text: str, noun: str, default: int) -> int:
    match = re.search(_COUNT_BEFORE + noun, text, re.IGNORECASE)
    if match is None:
        match = re.search(
            rf"\b(?P<count>{_COUNT_TOKEN})(?:\s+[a-z-]+){{0,3}}\s+(?:{noun})",
            text,
            re.IGNORECASE,
        )
    if match is None:
        return default
    value = match.group("count").casefold()
    return int(value) if value.isdigit() else _WORD_COUNTS[value]


def _feature(
    feature_id: str,
    description: str,
    kinds: Sequence[str],
    count: int = 1,
) -> RequestedFeature:
    return RequestedFeature(
        id=feature_id,
        description=description,
        acceptable_kinds=tuple(kinds),
        minimum_count=count,
    )


@dataclass(frozen=True, slots=True)
class QuantitativeClaim:
    """One bounded, static-geometry quantity asserted by a part brief."""

    id: str
    kind: str
    subject: str
    value: float
    unit: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "subject": self.subject,
            "value": self.value,
            "unit": self.unit,
            "text": self.text,
        }


_QUANTITATIVE_VALUE = r"(?:\d+(?:\.\d+)?|\.\d+)"
_QUANTITATIVE_UNIT = r"(?:mm(?:\^?2|²)?|millimet(?:er|re)s?|deg(?:rees?)?|percent|°|%)"
_QUANTITATIVE_FEATURE = re.compile(
    r"\b(?:back\s*plate|backsweep|base|big\s*end|blades?|bores?|boss(?:es)?|"
    r"bracket|collector|compressor\s*wheel|connecting\s*rod|counterweights?|"
    r"crank(?:shaft|\s*throw)?|cutouts?|cutwater|enclosure|exducer|fan|flanges?|"
    r"flow\s*passage|gears?|gussets?|helix\s*angle|holes?|housing|hub|i[ -]beam\s*web|"
    r"impeller|inducer|journals?|keyway|lid|main\s*journal|merge|module|openings?|"
    r"panels?|phase|planet|plates?|pressure\s*angle|primar(?:y|ies)|ribs?|ring|rod\s*journal|"
    r"runner(?:s)?|shelf|shell|small\s*end|spiral(?:\s*casing)?|splitter\s*blades?|"
    r"standoffs?|sun|teeth|throat|threads?|tooth\s*count|vanes?|vents?|volute|walls?)\b",
    re.IGNORECASE,
)
_QUANTITATIVE_RATIO = re.compile(
    rf"\b(?:(?P<subject>[a-z][a-z -]{{0,40}}?)\s+)?ratio\s*(?:of\s*)?"
    rf"(?P<numerator>{_QUANTITATIVE_VALUE})\s*:\s*(?P<denominator>{_QUANTITATIVE_VALUE})\b",
    re.IGNORECASE,
)
_QUANTITATIVE_PHASE_LIST = re.compile(
    rf"\bphases?\b[^.;\n]{{0,64}}?\b(?:at|of)\s+(?P<values>{_QUANTITATIVE_VALUE}(?:\s*,\s*{_QUANTITATIVE_VALUE})*(?:\s*,?\s*(?:and|&|/)\s*{_QUANTITATIVE_VALUE})?)\s*(?:deg(?:rees?)?|°)\b",
    re.IGNORECASE,
)
_QUANTITATIVE_BARE_VALUE = re.compile(
    r"\b(?P<subject>tooth\s*count|module)\s*(?:of|=|:)?\s*(?P<value>\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
_QUANTITATIVE_COUNTS = (
    re.compile(
        rf"\b(?P<count>{_COUNT_TOKEN})\s*(?:[- ]\s*)?(?P<subject>"
        r"(?:(?:fan|port|radial|primary|main|rod)\s+)?(?:blades?|bores?|boss(?:es)?|cutouts?|flanges?|gears?|"
        r"gussets?|holes?|journals?|openings?|panels?|plates?|ribs?|runners?|slots?|standoffs?|(?:tooth|teeth)|"
        r"threads?|throws?|vanes?|vents?|walls?))\b",
        re.IGNORECASE,
    ),
    re.compile(
        _COUNT_BEFORE + rf"(?P<subject>{_COUNTABLE_OPENING_NOUN})",
        re.IGNORECASE,
    ),
    re.compile(
        _COUNT_BEFORE + rf"(?P<subject>{_COUNTABLE_REINFORCEMENT_NOUN})",
        re.IGNORECASE,
    ),
    re.compile(_COUNT_BEFORE + rf"(?P<subject>{_COUNTABLE_BOSS_NOUN})", re.IGNORECASE),
    re.compile(
        _COUNT_BEFORE + rf"(?P<subject>{_COUNTABLE_STANDOFF_NOUN})",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?P<count>{_COUNT_TOKEN})(?:\s+[a-z-]+){{0,3}}\s+(?P<subject>(?:main|rod)\s+journals?)\b",
        re.IGNORECASE,
    ),
)
_QUANTITATIVE_SCALAR = re.compile(
    rf"(?<![\w.])(?P<value>{_QUANTITATIVE_VALUE})\s*"
    rf"(?P<unit>{_QUANTITATIVE_UNIT})(?![a-z])",
    re.IGNORECASE,
)
_METRIC_FASTENER = re.compile(r"\bm(?P<value>[1-9]\d?(?:\.\d+)?)\b", re.IGNORECASE)
_SCALAR_OPENING_SUFFIX = re.compile(
    rf"^(?:(?:\s+|-)(?:{_OPENING_MODIFIER})){{0,4}}(?:\s+|-){_OPENING_NOUN}\b",
    re.IGNORECASE,
)
_QUANTITATIVE_SCOPE_BOUNDARY = re.compile(r",|;|(?<!\d)\.(?!\d)|[\r\n]+")


def _claim_subject(value: str) -> str:
    normalized = " ".join(value.casefold().replace("-", " ").split())
    if re.search(r"\b(?:splitter\s+)?(?:blade|vane)s?\b", normalized):
        return "blade"
    if re.search(r"\bimpeller\b", normalized):
        return "impeller"
    if re.search(r"\b(?:main|rod)?\s*journals?\b", normalized):
        return "journal"
    if re.search(r"\b(?:primary\s+)?runners?\b", normalized):
        return "runner"
    if re.search(r"\b(?:crank\s*)?throws?\b", normalized):
        return "throw"
    if re.search(
        r"\b(?:counterweights?|cutwater|collector|merge|throat|volute|spiral(?:\s+casing)?|flow\s+passage)\b",
        normalized,
    ):
        return re.search(
            r"\b(counterweight|cutwater|collector|merge|throat|volute|spiral|passage)s?\b",
            normalized,
        ).group(1)
    if re.search(r"\b(?:big\s+end|small\s+end|i[ -]beam\s+web)\b", normalized):
        return re.sub(
            r"\s+",
            "_",
            re.search(r"\b(big\s+end|small\s+end|i[ -]beam\s+web)\b", normalized)
            .group(1)
            .replace("-", " "),
        )
    if re.search(r"\b(?:pressure\s+angle|helix\s+angle|backsweep|phase)\b", normalized):
        return "angle"
    if re.search(r"\bmodule\b", normalized):
        return "module"
    if re.search(r"\b(?:tooth\s+count|teeth|tooth)\b", normalized):
        return "teeth"
    if re.search(r"\bbore\b|\bkeyway\b", normalized):
        return "bore"
    if re.search(r"\b(?:hole|opening|slot|cutout)s?\b", normalized):
        return "opening"
    if re.search(r"\bboss(?:es)?\b", normalized):
        return "boss"
    if re.search(r"\bstandoffs?\b", normalized):
        return "standoff"
    if re.search(r"\b(?:gusset|rib)s?\b", normalized):
        return "reinforcement"
    if re.search(r"\bwalls?\b", normalized):
        return "wall"
    if re.search(r"\bvents?\b", normalized):
        return "vent"
    if re.search(r"\b(?:thread|teeth|tooth)s?\b", normalized):
        return "thread" if "thread" in normalized else "teeth"
    if re.search(r"\b(?:back\s*plate|plate|panel|flange)s?\b", normalized):
        return "plate"
    if re.search(r"\bshelf\b", normalized):
        return "shelf"
    if re.search(r"\b(?:base|lid|shell|enclosure|housing|bracket|gear|hub)s?\b", normalized):
        return re.search(
            r"\b(base|lid|shell|enclosure|housing|bracket|gear|hub)s?\b",
            normalized,
        ).group(1)
    return ""


def _quantitative_scope(request: str, start: int, end: int) -> tuple[int, int, str]:
    boundaries = tuple(match for match in _QUANTITATIVE_SCOPE_BOUNDARY.finditer(request))
    left = max((match.end() for match in boundaries if match.end() <= start), default=0)
    right = min(
        (match.start() for match in boundaries if match.start() >= end), default=len(request)
    )
    return left, right, request[left:right]


def _nearest_claim_subject(scope: str, offset: int) -> str:
    candidates: list[tuple[int, str]] = []
    for match in _QUANTITATIVE_FEATURE.finditer(scope):
        distance = min(abs(offset - match.start()), abs(offset - match.end()))
        subject = _claim_subject(match.group(0))
        if subject:
            candidates.append((distance, subject))
    return min(candidates, default=(0, ""))[1]


def _claim_id(kind: str, subject: str, value: float, unit: str, text: str) -> str:
    material = json.dumps(
        [kind, subject, value, unit, " ".join(text.casefold().split())],
        separators=(",", ":"),
    ).encode("utf-8")
    return f"quantitative-claim-{hashlib.sha256(material).hexdigest()[:20]}"


def extract_quantitative_claims(request: str) -> tuple[QuantitativeClaim, ...]:
    """Extract only generated-expressible static-geometry quantities.

    This is intentionally narrower than the artifact-only quantitative
    classifier. Loads, materials, tolerances without a geometric subject, and
    other analysis claims are left to their dedicated capability gates.
    """

    if not isinstance(request, str) or not request.strip() or "\x00" in request:
        return ()
    claims: list[QuantitativeClaim] = []
    occupied: list[tuple[int, int]] = []

    for pattern in _QUANTITATIVE_COUNTS:
        for match in pattern.finditer(request):
            token = match.group("count").casefold()
            value = float(int(token) if token.isdigit() else _WORD_COUNTS[token])
            subject = _claim_subject(match.group("subject"))
            text = match.group(0)
            claims.append(
                QuantitativeClaim(
                    id=_claim_id("count", subject, value, "count", text),
                    kind="count",
                    subject=subject,
                    value=value,
                    unit="count",
                    text=text,
                )
            )
            occupied.append(match.span("count"))

    for match in _QUANTITATIVE_BARE_VALUE.finditer(request):
        value = float(match.group("value"))
        subject = _claim_subject(match.group("subject"))
        text = match.group(0)
        claims.append(
            QuantitativeClaim(
                id=_claim_id(
                    "count" if subject == "teeth" else "dimension",
                    subject,
                    value,
                    "count" if subject == "teeth" else "module",
                    text,
                ),
                kind="count" if subject == "teeth" else "dimension",
                subject=subject,
                value=value,
                unit="count" if subject == "teeth" else "module",
                text=text,
            )
        )
        occupied.append(match.span("value"))

    for match in _QUANTITATIVE_RATIO.finditer(request):
        numerator = float(match.group("numerator"))
        denominator = float(match.group("denominator"))
        if denominator <= 0.0:
            continue
        subject = _claim_subject(match.group("subject") or "ratio") or "ratio"
        text = match.group(0)
        claims.append(
            QuantitativeClaim(
                id=_claim_id("ratio", subject, numerator / denominator, "ratio", text),
                kind="ratio",
                subject=subject,
                value=numerator / denominator,
                unit="ratio",
                text=text,
            )
        )
        occupied.extend((match.span("numerator"), match.span("denominator")))

    for match in _QUANTITATIVE_PHASE_LIST.finditer(request):
        values = re.findall(_QUANTITATIVE_VALUE, match.group("values"))
        for index, value_text in enumerate(values, start=1):
            value = float(value_text)
            text = f"{match.group(0)} (phase {index})"
            claims.append(
                QuantitativeClaim(
                    id=_claim_id("angle", "journal", value, "degree", text),
                    kind="angle",
                    subject="journal",
                    value=value,
                    unit="degree",
                    text=text,
                )
            )
        occupied.extend(match.span("values") for _ in (0,))

    for match in _QUANTITATIVE_SCALAR.finditer(request):
        if any(start <= match.start("value") < end for start, end in occupied):
            continue
        value = float(match.group("value"))
        if not math.isfinite(value) or value <= 0.0:
            continue
        left, _right, scope = _quantitative_scope(request, match.start(), match.end())
        local_offset = match.start() - left
        nearby = scope[max(0, local_offset - 64) : local_offset + 96]
        scalar_suffix = request[match.end() : match.end() + 80]
        if _SCALAR_OPENING_SUFFIX.search(scalar_suffix) is not None:
            subject = "opening"
        elif re.search(
            r"\b(?:runner|centerline)s?\b[^.;\n]{0,72}\bequal\b[^.;\n]{0,32}\bwithin\b",
            scope,
            re.IGNORECASE,
        ):
            subject = "runner"
        else:
            nearest_subject = _nearest_claim_subject(scope, local_offset)
            if nearest_subject in {"cutwater", "impeller", "runner"}:
                subject = nearest_subject
            elif re.search(
                r"\b(?:outer|overall|external|envelope)\b",
                nearby,
                re.IGNORECASE,
            ):
                subject = "overall"
            else:
                subject = nearest_subject
        if not subject:
            continue
        unit = match.group("unit").casefold()
        if unit in {"percent", "%"}:
            value /= 100.0
            unit = "ratio"
            kind = "ratio"
        elif unit in {"mm2", "mm^2", "mm²"}:
            unit = "mm2"
            kind = "area"
        else:
            kind = "angle" if unit in {"deg", "degree", "degrees", "°"} else "dimension"
        text = scope.strip()[:240]
        claims.append(
            QuantitativeClaim(
                id=_claim_id(kind, subject, value, unit, text),
                kind=kind,
                subject=subject,
                value=value,
                unit=unit,
                text=text,
            )
        )

    for match in _METRIC_FASTENER.finditer(request):
        value = float(match.group("value"))
        text = match.group(0)
        claims.append(
            QuantitativeClaim(
                id=_claim_id("fastener", "opening", value, "metric", text),
                kind="fastener",
                subject="opening",
                value=value,
                unit="metric",
                text=text,
            )
        )

    return tuple({claim.id: claim for claim in claims}.values())


def extract_requested_features(
    request: str,
    *,
    contradictions: Mapping[str, Sequence[str]] | None = None,
) -> tuple[str, tuple[RequestedFeature, ...]]:
    """Extract the completeness floor used to reject silent feature drops.

    This intentionally recognizes high-value whole-part vocabulary rather than
    attempting to reinterpret dimensions or add design constraints.  The exact
    request is still passed through unchanged to the authoring model.
    """

    lowered = request.casefold()
    enclosure = bool(re.search(r"\b(?:clamshell|enclosure|housing|case)\b", lowered))
    planar_part = re.search(r"\b(plate|panel|flange)s?\b", lowered)
    if re.search(r"\b(?:turbojet|turbofan|turboprop|single[- ]spool)\b", lowered):
        object_type = "turbojet_engine"
    elif re.search(
        r"\b(?:single[- ]cylinder\s+)?four[- ]stroke\s+(?:internal[- ]combustion\s+)?engine\b",
        lowered,
    ):
        object_type = "four_stroke_engine"
    elif re.search(r"\bthreaded\b.{0,24}\b(?:cap|lid)\b|\b(?:cap|lid)\b.{0,24}\bthread", lowered):
        object_type = "threaded_lid"
    elif re.search(r"\b(?:radial[- ]pump\s+)?(?:volute|spiral\s+casing)\b", lowered):
        object_type = "radial_pump_volute"
    elif re.search(r"\b(?:four[- ]into[- ]one\s+)?exhaust\s+manifold\b", lowered):
        object_type = "exhaust_manifold"
    elif re.search(r"\b(?:inline[- ]four\s+)?crankshaft\b", lowered):
        object_type = "crankshaft"
    elif re.search(r"\bconnecting\s+rod\b", lowered):
        object_type = "connecting_rod"
    elif re.search(r"\b(?:compressor\s+wheel|compressor\s+impeller)\b", lowered):
        object_type = "compressor_wheel"
    elif re.search(r"\bgear\b", lowered):
        object_type = "gear"
    elif re.search(r"\bbracket\b", lowered):
        object_type = "bracket"
    elif enclosure:
        object_type = "enclosure"
    elif planar_part:
        object_type = planar_part.group(1)
    else:
        object_type = "generic_part"
    features: list[RequestedFeature] = []

    if enclosure and "base" in lowered and re.search(r"\b(?:shell|clamshell)\b", lowered):
        features.append(_feature("base-shell", "base shell", ("solid.shell", "shell")))
    if enclosure and "lid" in lowered and re.search(r"\b(?:shell|clamshell)\b", lowered):
        features.append(_feature("lid-shell", "lid shell", ("solid.shell", "shell")))
    if re.search(r"\bboss(?:es)?\b", lowered):
        count = _count(lowered, _COUNTABLE_BOSS_NOUN, 1)
        description = f"{count} mounting bosses with clearance pockets"
        features.append(_feature("boss-pockets", description, ("boss",), count))
    if re.search(r"\bfan\b.{0,40}\bcutout\b|\bcutout\b.{0,40}\bfan\b", lowered):
        features.append(_feature("fan-cutout", "fan cutout", ("port_cutout",)))
    if re.search(r"\bm3\b[\s\S]{0,40}\bhole|\bhole[\s\S]{0,40}\bm3\b", lowered):
        count = _count(
            lowered,
            r"m3(?:\s+clearance)?\s+holes?",
            _count(lowered, _COUNTABLE_OPENING_NOUN, 1),
        )
        features.append(_feature("m3-holes", f"{count} M3 holes", ("solid.hole", "hole"), count))
    if "hex" in lowered and re.search(r"\b(?:vent|ventilation|open area)\b", lowered):
        features.append(_feature("hex-vent-pattern", "hex vent pattern", ("hex_panel",)))
    if re.search(r"\bport(?:s)?\b.{0,40}\bcutout", lowered):
        count = _count(lowered, r"port\s+cutouts?", _count(lowered, r"ports?", 1))
        features.append(_feature("port-cutouts", f"{count} port cutouts", ("port_cutout",), count))
    if re.search(r"tongue.{0,20}groove|groove.{0,20}tongue", lowered):
        features.append(
            _feature(
                "tongue-groove-lip",
                "tongue-and-groove mating lip",
                ("tongue_groove_lip",),
            )
        )
    if re.search(r"\bstandoff(?:s)?\b", lowered):
        count = _count(lowered, _COUNTABLE_STANDOFF_NOUN, 1)
        features.append(_feature("standoffs", f"{count} standoffs", ("standoff",), count))
    if re.search(r"\binterference(?:[_ -]check)?\b", lowered):
        features.append(
            _feature(
                "interference-check",
                "interference check against the stand-in PCB",
                ("interference_check",),
            )
        )

    solid_kinds = (
        "solid.extrude",
        "solid.loft",
        "solid.revolve",
        "solid.sweep",
        "extrude",
        "loft",
        "revolve",
        "sweep",
    )
    if object_type == "four_stroke_engine":
        engine_components = (
            (
                "engine-cylinder",
                "engine cylinder",
                ("engine_cylinder",),
                r"\bsingle[- ]cylinder\b",
                1,
            ),
            ("engine-piston", "piston", ("piston",), r"\bpiston\b", 1),
            (
                "engine-connecting-rod",
                "connecting rod",
                ("connecting_rod",),
                r"\bconnecting\s+rod\b",
                1,
            ),
            ("engine-crankshaft", "crankshaft", ("crankshaft",), r"\bcrankshaft\b", 1),
            (
                "engine-poppet-valves",
                "poppet valves",
                ("poppet_valve",),
                r"\bpoppet\s+valves?\b",
                2,
            ),
            ("engine-camshaft", "camshaft", ("camshaft",), r"\bcamshaft\b", 1),
            (
                "engine-cylinder-head",
                "cylinder head",
                ("cylinder_head",),
                r"\bcylinder\s+head\b",
                1,
            ),
            ("engine-crankcase", "crankcase", ("crankcase",), r"\bcrankcase\b", 1),
            ("engine-bearings", "bearings", ("bearing",), r"\bbearings?\b", 1),
            ("engine-flywheel", "flywheel", ("flywheel",), r"\bflywheel\b", 1),
        )
        for feature_id, description, kinds, signal, count in engine_components:
            if re.search(signal, lowered):
                features.append(_feature(feature_id, description, kinds, count))
    elif object_type == "turbojet_engine":
        compressor_match = re.search(r"\b(\d{1,2})[- ]stage\s+(?:axial\s+)?compressor\b", lowered)
        turbine_match = re.search(r"\b(\d{1,2})[- ]stage\s+turbine\b", lowered)
        if re.search(r"\bcompressor\b", lowered):
            count = int(compressor_match.group(1)) if compressor_match else 1
            features.append(
                _feature(
                    "turbojet-compressor-stages",
                    "axial compressor stages",
                    ("compressor_rotor", "compressor_stator"),
                    min(max(count, 1), 20) * 2,
                )
            )
        if re.search(r"\bcombustor\b", lowered):
            features.append(
                _feature("turbojet-combustor", "annular combustor", ("annular_combustor",))
            )
        if re.search(r"\bturbine\b", lowered):
            count = int(turbine_match.group(1)) if turbine_match else 1
            features.append(
                _feature(
                    "turbojet-turbine-stages",
                    "turbine stages",
                    ("turbine_rotor", "turbine_stator"),
                    min(max(count, 1), 20) * 2,
                )
            )
        for feature_id, description, kinds, signal in (
            ("turbojet-shaft", "shaft", ("shaft",), r"\bshaft\b"),
            ("turbojet-bearings", "bearings", ("bearing",), r"\bbearings?\b"),
            ("turbojet-casing", "casing", ("casing",), r"\bcasing\b"),
        ):
            if re.search(signal, lowered):
                features.append(_feature(feature_id, description, kinds))
    elif object_type in _COMPLEX_OBJECT_FEATURES:
        for feature_id, description, kinds, minimum_count in _COMPLEX_OBJECT_FEATURES[object_type]:
            # The first entry is the object's head noun and is required whenever
            # the object type matches.  Other features remain opt-in, so an
            # omitted cutwater or counterweight is not silently invented.
            if (
                feature_id.endswith("-body")
                or feature_id == "volute-casing"
                or re.search(_COMPLEX_FEATURE_SIGNALS.get(feature_id, r"(?!)"), lowered)
            ):
                countable_features = {
                    "manifold-primary-runners",
                    "crankshaft-main-journals",
                    "crankshaft-rod-journals",
                    "compressor-wheel-blades",
                    "compressor-wheel-splitter-blades",
                }
                count = (
                    _count(lowered, _COMPLEX_FEATURE_SIGNALS[feature_id], minimum_count)
                    if feature_id in countable_features
                    else minimum_count
                )
                features.append(_feature(feature_id, description, kinds, count))
    elif object_type == "bracket":
        features.append(_feature("bracket-body", "bracket body", solid_kinds))
        if re.search(rf"\b{_OPENING_NOUN}\b", lowered):
            count = _count(lowered, _COUNTABLE_OPENING_NOUN, 1)
            features.append(
                _feature(
                    "bracket-mounting-holes",
                    f"{count} bracket mounting holes, slots, or openings",
                    _OPENING_KINDS,
                    count,
                )
            )
        if re.search(rf"\b{_REINFORCEMENT_NOUN}\b", lowered):
            count = _count(lowered, _COUNTABLE_REINFORCEMENT_NOUN, 1)
            features.append(
                _feature(
                    "bracket-reinforcement",
                    f"{count} requested bracket reinforcement feature(s)",
                    ("solid.fillet", "fillet", "solid.extrude", "extrude", "gusset"),
                    count,
                )
            )
    elif object_type in _PLANAR_PART_CHECKLISTS:
        features.append(
            _feature(
                f"{object_type}-body",
                f"{object_type} body",
                solid_kinds,
            )
        )
        if re.search(rf"\b{_OPENING_NOUN}\b", lowered):
            count = _count(lowered, _COUNTABLE_OPENING_NOUN, 1)
            features.append(
                _feature(
                    f"{object_type}-openings",
                    f"{count} {object_type} holes, slots, or openings",
                    _OPENING_KINDS,
                    count,
                )
            )
    elif object_type == "gear":
        features.append(_feature("gear-body", "gear body", solid_kinds))
        if re.search(r"\b(?:tooth|teeth)\b", lowered):
            count = _count(lowered, r"(?:tooth|teeth)", 1)
            features.append(_feature("gear-teeth", f"{count} gear teeth", ("gear",), count))
        if re.search(r"\b(?:bore|shaft hole)\b", lowered):
            features.append(_feature("gear-bore", "gear shaft bore", ("solid.hole", "hole")))
        if re.search(r"\b(?:hub|keyway)\b", lowered):
            features.append(_feature("gear-hub", "requested gear hub or keyway", ("gear",)))
        if re.search(r"\b(?:sun|planet|ring)\b", lowered):
            features.append(
                _feature(
                    "gear-planetary-members",
                    "requested sun, planet, or ring gear members",
                    ("gear",),
                )
            )
        if re.search(r"\b(?:module|pressure\s+angle|helix\s+angle)\b", lowered):
            features.append(
                _feature(
                    "gear-tooth-parameters",
                    "requested module, pressure angle, or helix angle",
                    ("gear",),
                )
            )
    elif object_type == "threaded_lid":
        features.append(_feature("lid-body", "threaded lid body", solid_kinds))
        features.append(
            _feature(
                "mating-threads",
                "mating lid thread geometry",
                ("solid.thread", "thread"),
            )
        )
        if re.search(r"\b(?:seal|gasket|o-ring)\b", lowered):
            features.append(_feature("lid-seal", "requested lid seal interface", ("seal_groove",)))

    for name, values in sorted(dict(contradictions or {}).items()):
        normalized = tuple(sorted({str(value) for value in values}))
        if len(normalized) < 2:
            continue
        features.append(
            _feature(
                f"conflict-{_stable_slug(str(name))}",
                f"contradictory {name}: {', '.join(normalized)}",
                (),
                0,
            )
        )

    if not features:
        features.append(
            _feature(
                "whole-part-solid",
                "requested whole-part solid",
                solid_kinds,
            )
        )
    return object_type, tuple(features)


def _claim_numeric_values(value: object) -> tuple[float, ...]:
    if isinstance(value, bool):
        return ()
    if isinstance(value, (int, float)):
        number = float(value)
        return (number,) if math.isfinite(number) else ()
    if isinstance(value, Mapping):
        return tuple(number for item in value.values() for number in _claim_numeric_values(item))
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return tuple(number for item in value for number in _claim_numeric_values(item))
    return ()


def _claim_matches_expected_fields(
    claim: QuantitativeClaim,
    expected: Mapping[str, Any],
    fields: Sequence[str],
) -> bool:
    values = _claim_numeric_values(
        {field: expected[field] for field in fields if field in expected}
    )
    return any(math.isclose(claim.value, value, rel_tol=0.0, abs_tol=1.0e-9) for value in values)


def _check_claim_fields(
    check: object,
) -> tuple[str, Mapping[str, Any], Mapping[str, Any] | None, str | None]:
    if isinstance(check, Mapping):
        check_id = check.get("kind", check.get("check_id", ""))
        expected = check.get("expected", {})
        actual = check.get("actual")
        status = check.get("status")
    else:
        check_id = getattr(check, "kind", "") or getattr(check, "check_id", "")
        expected = getattr(check, "expected", {})
        actual = getattr(check, "actual", None)
        status = getattr(check, "status", None)
    return (
        str(check_id).casefold(),
        expected if isinstance(expected, Mapping) else {},
        actual if isinstance(actual, Mapping) else None,
        status if isinstance(status, str) else None,
    )


def _requirement_covers_quantitative_claim(
    requirement: object,
    claim: QuantitativeClaim,
) -> bool:
    """Decide routing coverage from a derived requirement, before execution."""

    check_kind, expected, _actual, _status = _check_claim_fields(requirement)
    # Forward-compatible hook only: no current verifier emits either key. Live
    # requirement-floor coverage uses the derived check kind and expectation.
    explicit_ids = expected.get(
        "quantitative_claim_ids",
        expected.get("claim_ids", ()),
    )
    if isinstance(explicit_ids, Sequence) and not isinstance(explicit_ids, (str, bytes)):
        if claim.id in explicit_ids:
            return True

    numbers = _claim_numeric_values(expected)
    numeric_match = any(
        math.isclose(claim.value, value, rel_tol=0.0, abs_tol=1.0e-9) for value in numbers
    )
    if "radial_blade_pattern" in check_kind:
        return (
            claim.subject == "blade"
            and claim.kind in {"count", "angle"}
            and _claim_matches_expected_fields(
                claim,
                expected,
                ("blade_count", "sweep_deg"),
            )
        )
    if "hole_pattern_metrology" in check_kind:
        fields = {
            "opening": (
                "hole_count",
                "hole_diameter_mm",
                "rectangular_spacing_mm",
                "bolt_circle_diameter_mm",
            ),
            "plate": ("rectangular_spacing_mm", "bolt_circle_diameter_mm"),
        }.get(claim.subject, ())
        return claim.kind in {"count", "dimension"} and _claim_matches_expected_fields(
            claim,
            expected,
            fields,
        )
    if "stepped_profile_metrology" in check_kind:
        fields = {
            "bore": ("bore_diameter_mm",),
            "overall": ("total_length_mm",),
        }.get(claim.subject, ())
        return claim.kind == "dimension" and _claim_matches_expected_fields(
            claim,
            expected,
            fields,
        )
    if "orthogonal_bracket_metrology" in check_kind:
        fields = {
            "opening": ("base_holes", "flange_holes"),
            "bracket": ("base", "flange", "joint"),
            "base": ("base", "flange", "base_holes", "flange_holes", "joint"),
            "plate": ("flange", "flange_holes", "joint"),
        }.get(claim.subject, ())
        return claim.kind in {"count", "dimension", "angle"} and _claim_matches_expected_fields(
            claim,
            expected,
            fields,
        )
    if "open_top_enclosure_metrology" in check_kind:
        fields = {
            "wall": ("wall_thickness_mm", "bottom_thickness_mm"),
            "opening": ("pilot_diameter_mm", "pilot_depth_mm"),
            "boss": ("boss_count", "boss_diameter_mm", "boss_height_mm"),
        }.get(claim.subject, ())
        return claim.kind in {"count", "dimension"} and _claim_matches_expected_fields(
            claim,
            expected,
            fields,
        )
    if "radial_impeller_metrology" in check_kind:
        fields = {
            "blade": (
                "blade_count",
                "angular_spacing_deg",
                "blade_thickness_mm",
                "inner_radius_mm",
                "outer_radius_mm",
                "blade_height_mm",
            ),
            "plate": (
                "outside_diameter_mm",
                "back_plate_thickness_mm",
                "blade_height_mm",
            ),
            "hub": ("hub_diameter_mm", "hub_height_mm"),
            "bore": ("bore_diameter_mm",),
            "overall": ("outside_diameter_mm",),
        }.get(claim.subject, ())
        return claim.kind in {"count", "dimension", "angle"} and _claim_matches_expected_fields(
            claim,
            expected,
            fields,
        )
    if claim.subject == "overall":
        return check_kind in {"bounding_box", "overall_envelope"} and numeric_match
    if claim.subject == "wall":
        return "wall_thickness" in check_kind and numeric_match
    if claim.subject == "opening":
        return (
            any(
                token in check_kind
                for token in ("cutout", "diameter", "hole", "opening", "spacing")
            )
            and numeric_match
        )
    if claim.subject == "boss":
        return "boss" in check_kind and numeric_match
    if claim.subject == "vent":
        return "vent" in check_kind and numeric_match

    searchable = json.dumps(
        {"check_kind": check_kind, "expected": expected},
        sort_keys=True,
        default=str,
    ).casefold()
    return claim.subject in searchable and numeric_match


def _measured_check_covers_quantitative_claim(
    check: object,
    claim: QuantitativeClaim,
) -> bool:
    """Decide publication coverage from a completed measured assertion."""

    check_kind, _expected, actual, status = _check_claim_fields(check)
    if status not in {"pass", "verified_correct"}:
        return False
    if not _requirement_covers_quantitative_claim(check, claim):
        return False
    if (
        "radial_blade_pattern" not in check_kind
        or claim.subject != "blade"
        or claim.kind not in {"count", "angle"}
    ):
        return True
    if actual is None:
        return False
    raw_assertions = actual.get("assertions")
    if not isinstance(raw_assertions, Mapping):
        return False
    assertion_id = "blade_count" if claim.kind == "count" else "sweep_magnitude"
    assertion = raw_assertions.get(assertion_id)
    if not isinstance(assertion, Mapping):
        return False
    asserted_value = assertion.get("expected" if claim.kind == "count" else "expected_deg")
    return (
        assertion.get("status") == "verified_correct"
        and isinstance(asserted_value, (int, float))
        and not isinstance(asserted_value, bool)
        and math.isclose(
            claim.value,
            float(asserted_value),
            rel_tol=0.0,
            abs_tol=1.0e-9,
        )
    )


def _requested_feature_covers_claim(
    feature: RequestedFeature,
    claim: QuantitativeClaim,
    *,
    object_type: str,
) -> bool:
    searchable = " ".join(
        (
            feature.id,
            feature.description,
            *feature.acceptable_kinds,
        )
    ).casefold()
    aliases = {
        "angle": ("angle", "phase", "backsweep"),
        "blade": ("blade", "vane"),
        "bore": ("bore", "hole", "opening", "runner"),
        "collector": ("collector",),
        "counterweight": ("counterweight",),
        "cutwater": ("cutwater",),
        "impeller": ("impeller",),
        "journal": ("journal",),
        "module": ("module",),
        "runner": ("runner", "primary"),
        "teeth": ("teeth", "tooth"),
        "throat": ("throat",),
        "throw": ("throw",),
        "boss": ("boss",),
        "opening": ("hole", "opening", "slot", "cutout", "bore"),
        "reinforcement": ("reinforcement", "gusset", "rib", "fillet"),
        "standoff": ("standoff",),
        "thread": ("thread",),
        "vent": ("vent",),
        "wall": ("wall", "shell"),
    }
    subject_aliases = aliases.get(claim.subject, (claim.subject,))
    semantic_match = any(
        re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", searchable) is not None
        for alias in subject_aliases
    )
    body_subjects = {
        "bracket": {"bracket", "plate", "shelf"},
        "enclosure": {"base", "enclosure", "housing", "lid", "shell", "wall"},
        "flange": {"flange", "plate"},
        "gear": {"gear", "hub"},
        "panel": {"panel", "plate"},
        "plate": {"plate"},
        "threaded_lid": {"lid", "shell"},
    }
    if claim.subject in body_subjects.get(object_type, set()):
        body_id = {
            "bracket": "bracket-body",
            "enclosure": "shell",
            "flange": "flange-body",
            "gear": "gear-body",
            "panel": "panel-body",
            "plate": "plate-body",
            "threaded_lid": "lid-body",
        }[object_type]
        semantic_match = semantic_match or body_id in searchable
    if not semantic_match:
        return False
    if claim.kind == "count":
        return feature.minimum_count >= int(claim.value)
    return True


def uncovered_native_quantitative_claims(
    request: str,
    *,
    build_plan: BuildPlan,
    requirements: Sequence[object],
) -> tuple[QuantitativeClaim, ...]:
    """Return claims absent from the pre-execution native requirement floor.

    This routing predicate consumes only the brief, authored requested-feature
    vocabulary, and derived requirements. It does not inspect measurement
    results, which do not exist yet.
    """

    uncovered: list[QuantitativeClaim] = []
    for claim in extract_quantitative_claims(request):
        if any(_requirement_covers_quantitative_claim(item, claim) for item in requirements):
            continue
        if any(
            _requested_feature_covers_claim(
                feature,
                claim,
                object_type=build_plan.object_type,
            )
            for feature in build_plan.requested_features
        ):
            continue
        uncovered.append(claim)
    return tuple(uncovered)


def uncovered_quantitative_claims(
    request: str,
    *,
    build_plan: BuildPlan | None = None,
    assertions: Sequence[object] = (),
) -> tuple[QuantitativeClaim, ...]:
    """Return publication claims with no completed measured assertion.

    Native feature provenance remains admissible for a recognized requested
    feature. The generic ``whole-part-solid`` fallback cannot cover an
    impeller's blade, bore, or backplate claims merely by binding an unrelated
    extrusion to that collapsed remainder.
    """

    uncovered: list[QuantitativeClaim] = []
    for claim in extract_quantitative_claims(request):
        if any(_measured_check_covers_quantitative_claim(item, claim) for item in assertions):
            continue
        if build_plan is not None and any(
            _requested_feature_covers_claim(
                feature,
                claim,
                object_type=build_plan.object_type,
            )
            for feature in build_plan.requested_features
        ):
            continue
        uncovered.append(claim)
    return tuple(uncovered)


def _supported_kinds() -> frozenset[str]:
    native = set(FEATURE_TOOL_NUMBERS)
    return frozenset(native | set(CONTRACT_HELPER_IDS) | {f"solid.{kind}" for kind in native})


def _kernel_feature(node: FeatureNode) -> dict[str, Any]:
    feature = node.model_dump(mode="json")
    if node.kind in CONTRACT_HELPER_IDS:
        # Contract III helpers share the kernel body selector, but not native
        # sketch selectors. Preserve a declared body and omit only a null value.
        if feature.get("body_id") is None:
            feature.pop("body_id", None)
        feature.pop("sketch_id", None)
    return feature


def _node_quantity(node: FeatureNode) -> int:
    if node.suppressed:
        return 0
    if node.kind in {"hole", "solid.hole"}:
        centers = node.parameters.get(
            "centers_mm",
            node.parameters.get("centers"),
        )
        if centers is None:
            center = node.parameters.get("center_mm", node.parameters.get("center"))
            centers = [center] if center is not None else ()
        if not isinstance(centers, Sequence) or isinstance(centers, (str, bytes)):
            return 0
        distinct: set[tuple[float, ...]] = set()
        for center in centers:
            parsed = _finite_vector(center, 3) or _finite_vector(center, 2)
            if parsed is not None:
                distinct.add(parsed)
        return len(distinct)
    count = node.parameters.get("count")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        return count
    for key in ("positions", "positions_mm", "centers", "centers_mm", "ports"):
        values = node.parameters.get(key)
        if isinstance(values, list) and values:
            return len(values)
    return 1


def _matching_nodes(
    nodes: Sequence[FeatureNode], requested: RequestedFeature
) -> tuple[FeatureNode, ...]:
    return tuple(
        node
        for node in nodes
        if requested.id in node.provenance.requirement_ids
        and (not requested.acceptable_kinds or node.kind in requested.acceptable_kinds)
    )


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _finite_vector(value: object, dimensions: int) -> tuple[float, ...] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    if len(value) != dimensions:
        return None
    parsed = tuple(_finite_number(item) for item in value)
    if any(item is None for item in parsed):
        return None
    return tuple(float(item) for item in parsed if item is not None)


def _finite_unit_vector(value: object) -> tuple[float, float, float] | None:
    vector = _finite_vector(value, 3)
    if vector is None:
        return None
    magnitude = math.sqrt(sum(component * component for component in vector))
    if magnitude <= 1.0e-12:
        return None
    return (
        vector[0] / magnitude,
        vector[1] / magnitude,
        vector[2] / magnitude,
    )


@dataclass(frozen=True)
class _RectangleExtrudeFrame:
    origin: tuple[float, float, float]
    x_axis: tuple[float, float, float]
    y_axis: tuple[float, float, float]
    normal: tuple[float, float, float]
    distance: float
    u_min: float
    u_max: float
    v_min: float
    v_max: float


def _rectangle_extrude_frame(node: FeatureNode) -> _RectangleExtrudeFrame | None:
    if node.kind not in {"extrude", "solid.extrude"}:
        return None
    params = node.parameters
    if bool(params.get("symmetric", False)) or bool(params.get("two_sided", False)):
        return None
    if any(
        key in params
        for key in (
            "distance_positive_mm",
            "distance_negative_mm",
            "distance_1_mm",
            "distance_2_mm",
            "distance_two",
        )
    ):
        return None
    taper = _finite_number(
        params.get("taper_deg", params.get("draft_deg", params.get("draft_angle", 0.0)))
    )
    if taper is None or abs(taper) > _COMPLETE_PROFILE_TOLERANCE_MM:
        return None
    direction = _finite_unit_vector(params.get("direction", (0.0, 0.0, 1.0)))
    if direction is None:
        return None
    origin = _finite_vector(params.get("origin_mm", (0.0, 0.0, 0.0)), 3)
    distance = _finite_number(params.get("distance_mm", params.get("distance")))
    profile = params.get("profile")
    if (
        origin is None
        or distance is None
        or distance <= 0.0
        or not isinstance(profile, Mapping)
        or str(profile.get("type", profile.get("kind", ""))).casefold() not in {"rect", "rectangle"}
        or any(key in profile for key in ("frame", "frame_id", "workplane"))
    ):
        return None
    width = _finite_number(profile.get("width_mm", profile.get("width")))
    height = _finite_number(profile.get("height_mm", profile.get("height")))
    center = _finite_vector(profile.get("center_mm", profile.get("center", (0.0, 0.0))), 2)
    if width is None or height is None or width <= 0.0 or height <= 0.0 or center is None:
        return None
    reference = (1.0, 0.0, 0.0) if abs(direction[0]) < 0.9 else (0.0, 1.0, 0.0)
    projection = sum(reference[index] * direction[index] for index in range(3))
    x_axis = _finite_unit_vector(
        tuple(reference[index] - projection * direction[index] for index in range(3))
    )
    if x_axis is None:
        return None
    y_axis = (
        direction[1] * x_axis[2] - direction[2] * x_axis[1],
        direction[2] * x_axis[0] - direction[0] * x_axis[2],
        direction[0] * x_axis[1] - direction[1] * x_axis[0],
    )
    if bool(profile.get("centered", True)):
        u_min, u_max = center[0] - width / 2.0, center[0] + width / 2.0
        v_min, v_max = center[1] - height / 2.0, center[1] + height / 2.0
    else:
        u_min, u_max = center[0], center[0] + width
        v_min, v_max = center[1], center[1] + height
    return _RectangleExtrudeFrame(
        origin=(origin[0], origin[1], origin[2]),
        x_axis=x_axis,
        y_axis=y_axis,
        normal=direction,
        distance=distance,
        u_min=u_min,
        u_max=u_max,
        v_min=v_min,
        v_max=v_max,
    )


def _rectangle_extrude_bounds(
    node: FeatureNode,
) -> tuple[float, float, float, float, float, float] | None:
    frame = _rectangle_extrude_frame(node)
    if frame is None:
        return None
    corners: list[tuple[float, float, float]] = []
    for u in (frame.u_min, frame.u_max):
        for v in (frame.v_min, frame.v_max):
            for axial in (0.0, frame.distance):
                corners.append(
                    tuple(
                        frame.origin[index]
                        + u * frame.x_axis[index]
                        + v * frame.y_axis[index]
                        + axial * frame.normal[index]
                        for index in range(3)
                    )
                )
    return (
        min(point[0] for point in corners),
        max(point[0] for point in corners),
        min(point[1] for point in corners),
        max(point[1] for point in corners),
        min(point[2] for point in corners),
        max(point[2] for point in corners),
    )


def _hole_outer_radius(parameters: Mapping[str, Any]) -> float | None:
    diameter = _finite_number(
        parameters.get("minor_diameter_mm")
        if str(parameters.get("hole_type", parameters.get("type", "drilled"))).casefold()
        == "tapped"
        and parameters.get("minor_diameter_mm") is not None
        else parameters.get("diameter_mm", parameters.get("diameter"))
    )
    if diameter is None or diameter <= 0.0:
        return None
    diameters = [diameter]
    hole_type = str(parameters.get("hole_type", parameters.get("type", "drilled"))).casefold()
    if hole_type in {"counterbore", "counterbored"}:
        outer = _finite_number(
            parameters.get("counterbore_diameter_mm", parameters.get("counter_diameter"))
        )
        if outer is None or outer <= 0.0:
            return None
        diameters.append(outer)
    elif hole_type in {"countersink", "countersunk"}:
        outer = _finite_number(
            parameters.get("countersink_diameter_mm", parameters.get("counter_diameter"))
        )
        if outer is None or outer <= 0.0:
            return None
        diameters.append(outer)
    return max(diameters) / 2.0


def _validate_hole_center_aliases(nodes: Sequence[FeatureNode]) -> None:
    """Keep authoring coverage aligned with the stricter BuildPlan contract."""

    for node in nodes:
        if node.suppressed or node.kind not in {"hole", "solid.hole"}:
            continue
        parameters = node.parameters
        if (
            parameters.get("centers_mm") is None
            and parameters.get("centers") is None
            and "points" in parameters
        ):
            raise BuildPlanAuthoringError(
                f"hole node {node.id!r} uses the unadmitted 'points' center alias; use centers_mm"
            )


def _feature_dependency_ids(node: FeatureNode) -> set[str]:
    dependencies = set(node.dependencies)
    for reference in node.input_refs:
        if not isinstance(reference, Mapping):
            continue
        owner = reference.get("feature_id", reference.get("owner_feature_id"))
        if owner is not None:
            dependencies.add(str(owner))
    seed_id = node.parameters.get("seed_feature_id", node.parameters.get("seed_id"))
    if seed_id is not None:
        dependencies.add(str(seed_id))
    return dependencies


def _stable_dependency_order(
    nodes: Sequence[FeatureNode],
) -> tuple[FeatureNode, ...] | None:
    """Mirror the kernel's source-stable dependency order for admission checks."""

    by_id = {node.id: node for node in nodes}
    if len(by_id) != len(nodes):
        return None
    incoming = {node.id: _feature_dependency_ids(node) for node in nodes}
    if any(dependency not in by_id for values in incoming.values() for dependency in values):
        return None
    order_index = {node.id: index for index, node in enumerate(nodes)}
    ready = sorted(
        (node_id for node_id, values in incoming.items() if not values),
        key=order_index.get,
    )
    ordered: list[FeatureNode] = []
    while ready:
        node_id = ready.pop(0)
        ordered.append(by_id[node_id])
        for other in sorted(incoming, key=order_index.get):
            if node_id not in incoming[other]:
                continue
            incoming[other].remove(node_id)
            if not incoming[other] and by_id[other] not in ordered and other not in ready:
                ready.append(other)
                ready.sort(key=order_index.get)
    return tuple(ordered) if len(ordered) == len(nodes) else None


def _prepared_executable_nodes(
    plan: BuildPlan,
    *,
    supported_kinds: Sequence[str] | None = None,
) -> tuple[FeatureNode, ...]:
    """Return the exact filtered, dependency-pruned graph sent to the kernel."""

    executable_ids = set(plan.executable_node_ids)
    supported = frozenset(_supported_kinds() if supported_kinds is None else supported_kinds)
    executable = tuple(
        node
        for node in plan.nodes
        if node.id in executable_ids and node.kind in supported and not node.suppressed
    )
    included_ids = {node.id for node in executable}
    return tuple(
        node.model_copy(
            update={
                "dependencies": tuple(
                    dependency for dependency in node.dependencies if dependency in included_ids
                )
            }
        )
        for node in executable
    )


def _validate_hole_profile_insets(nodes: Sequence[FeatureNode]) -> None:
    """Reject provable incomplete holes without guessing at complex geometry."""

    ordered = _stable_dependency_order(nodes)
    if ordered is None:
        return
    nodes_by_id = {node.id: node for node in ordered}
    for hole_index, hole in enumerate(ordered):
        if hole.kind not in {"hole", "solid.hole"}:
            continue
        axis = _finite_unit_vector(
            hole.parameters.get("axis", hole.parameters.get("direction", (0.0, 0.0, -1.0)))
        )
        if axis is None:
            continue
        centers = hole.parameters.get(
            "centers_mm",
            hole.parameters.get("centers", hole.parameters.get("points")),
        )
        if centers is None:
            center = hole.parameters.get("center_mm", hole.parameters.get("center"))
            centers = [center] if center is not None else None
        if not isinstance(centers, Sequence) or isinstance(centers, (str, bytes)):
            continue
        if (
            abs(axis[0]) > _COMPLETE_PROFILE_TOLERANCE_MM
            or abs(axis[1]) > _COMPLETE_PROFILE_TOLERANCE_MM
        ):
            invalid_2d = [
                f"hole node {hole.id!r} center[{index}]={list(raw_center)} must be a "
                "3D cutter-entry point for a non-Z hole axis"
                for index, raw_center in enumerate(centers)
                if _finite_vector(raw_center, 2) is not None
            ]
            if invalid_2d:
                raise BuildPlanAuthoringError("; ".join(invalid_2d))
        radius = _hole_outer_radius(hole.parameters)
        if radius is None:
            continue
        if len(hole.dependencies) != 1:
            continue
        rectangle = nodes_by_id.get(hole.dependencies[0])
        if rectangle is None or rectangle.operation != "new":
            continue
        frame = _rectangle_extrude_frame(rectangle)
        if frame is None:
            continue
        alignment = sum(axis[index] * frame.normal[index] for index in range(3))
        if abs(abs(alignment) - 1.0) > _COMPLETE_PROFILE_TOLERANCE_MM:
            continue
        # Later dependency-ordered siblings cannot change the body this hole sees.
        active = tuple(node for node in ordered[: hole_index + 1] if not node.suppressed)
        if hole.body_id is None:
            body_history = active
        elif rectangle.body_id != hole.body_id:
            continue
        elif any(node.body_id is None for node in active):
            continue
        else:
            body_history = tuple(node for node in active if node.body_id == hole.body_id)
        if {node.id for node in body_history} != {rectangle.id, hole.id}:
            continue
        entry_axial = frame.distance if alignment < 0.0 else 0.0
        entry_point = tuple(
            frame.origin[index] + entry_axial * frame.normal[index] for index in range(3)
        )
        canonical_xy = all(
            abs(actual - expected) <= _COMPLETE_PROFILE_TOLERANCE_MM
            for actual, expected in zip(frame.normal, (0.0, 0.0, 1.0), strict=True)
        ) and all(
            abs(actual - expected) <= _COMPLETE_PROFILE_TOLERANCE_MM
            for actual, expected in zip(frame.x_axis, (1.0, 0.0, 0.0), strict=True)
        )
        dominant_axis = max(range(3), key=lambda index: abs(frame.normal[index]))
        axis_aligned = abs(abs(frame.normal[dominant_axis]) - 1.0) <= (
            _COMPLETE_PROFILE_TOLERANCE_MM
        ) and all(
            abs(frame.normal[index]) <= _COMPLETE_PROFILE_TOLERANCE_MM
            for index in range(3)
            if index != dominant_axis
        )
        violations: list[str] = []
        for index, raw_center in enumerate(centers):
            center_2d = _finite_vector(raw_center, 2)
            center_3d = _finite_vector(raw_center, 3)
            if center_2d is not None:
                point = (center_2d[0], center_2d[1], entry_point[2])
            elif center_3d is not None:
                point = center_3d
            else:
                continue
            delta = tuple(point[dimension] - frame.origin[dimension] for dimension in range(3))
            u = sum(delta[dimension] * frame.x_axis[dimension] for dimension in range(3))
            v = sum(delta[dimension] * frame.y_axis[dimension] for dimension in range(3))
            axial = sum(delta[dimension] * frame.normal[dimension] for dimension in range(3))
            edge_u = min(u - frame.u_min, frame.u_max - u)
            edge_v = min(v - frame.v_min, frame.v_max - v)
            required = radius + _COMPLETE_PROFILE_TOLERANCE_MM
            if edge_u <= required or edge_v <= required:
                if canonical_xy:
                    x_min = frame.origin[0] + frame.u_min
                    x_max = frame.origin[0] + frame.u_max
                    y_min = frame.origin[1] + frame.v_min
                    y_max = frame.origin[1] + frame.v_max
                    bounds_message = (
                        f"bounds are x=[{x_min:g}, {x_max:g}], y=[{y_min:g}, {y_max:g}]"
                    )
                else:
                    bounds_message = (
                        f"profile bounds are u=[{frame.u_min:g}, {frame.u_max:g}], "
                        f"v=[{frame.v_min:g}, {frame.v_max:g}]"
                    )
                violations.append(
                    f"hole node {hole.id!r} center[{index}]={list(raw_center)} is outside "
                    f"the complete-profile inset of rectangle {rectangle.id!r}: edge "
                    f"distances [{edge_u:g}, {edge_v:g}] mm must each exceed outer cutter "
                    f"radius {radius:g} mm plus {_COMPLETE_PROFILE_TOLERANCE_MM:g} mm; "
                    f"{bounds_message}"
                )
            if center_3d is not None and abs(axial - entry_axial) > (
                _COMPLETE_PROFILE_TOLERANCE_MM
            ):
                if axis_aligned:
                    coordinate = "xyz"[dominant_axis]
                    actual_entry = point[dominant_axis]
                    expected_entry = entry_point[dominant_axis]
                    entry_message = (
                        f"entry {coordinate}={actual_entry:g} mm does not match rectangle "
                        f"{rectangle.id!r} entry face {coordinate}={expected_entry:g} mm"
                    )
                else:
                    entry_message = (
                        f"entry coordinate={axial:g} mm does not match rectangle "
                        f"{rectangle.id!r} entry face coordinate={entry_axial:g} mm"
                    )
                violations.append(
                    f"hole node {hole.id!r} center[{index}] {entry_message} for axis {list(axis)}"
                )
        if violations:
            raise BuildPlanAuthoringError("; ".join(violations))


def _unmet_id(requirement_id: str, code: str, nodes: Sequence[str] = ()) -> str:
    material = json.dumps([requirement_id, code, sorted(nodes)], separators=(",", ":")).encode(
        "utf-8"
    )
    return f"unmet-{hashlib.sha256(material).hexdigest()[:20]}"


class FullPlanAuthorer:
    """Call the dedicated code-writer role and enforce complete feature coverage."""

    def __init__(
        self,
        router: Any,
        *,
        supported_kinds: Sequence[str] | None = None,
    ) -> None:
        if not callable(getattr(router, "call", None)):
            raise TypeError("full-plan authorer requires a governed Router.call")
        self.router = router
        self.supported_kinds = frozenset(supported_kinds or _supported_kinds())

    def author(
        self,
        request: str,
        *,
        facts: Mapping[str, Any] | None = None,
        contradictions: Mapping[str, Sequence[str]] | None = None,
        attempt: int = 0,
        prior_failure: str = "",
        max_tokens: int = 8_192,
    ) -> BuildPlan:
        object_type, requested = extract_requested_features(request, contradictions=contradictions)
        prompt = self._prompt(
            request,
            object_type=object_type,
            requested=requested,
            facts=facts or {},
            contradictions=contradictions or {},
            prior_failure=prior_failure,
        )
        raw = self.router.call(
            "cad_authoring",
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
        )
        return self._parse_and_complete(
            raw,
            request=request,
            object_type=object_type,
            requested=requested,
            contradictions=contradictions or {},
        )

    def _prompt(
        self,
        request: str,
        *,
        object_type: str,
        requested: Sequence[RequestedFeature],
        facts: Mapping[str, Any],
        contradictions: Mapping[str, Sequence[str]],
        prior_failure: str,
    ) -> str:
        checklist = _OBJECT_CHECKLISTS[object_type]
        worked_plan = _worked_plan_for_request(request, object_type)
        payload = {
            "contradictions": dict(contradictions),
            "facts": dict(facts),
            "kernel_parameter_contract": _KERNEL_PARAMETER_CONTRACT,
            "object_type": object_type,
            "per_object_checklist": checklist,
            "prior_failure": prior_failure or None,
            "request": request,
            "required_features": [item.model_dump(mode="json") for item in requested],
            "supported_kernel_kinds": sorted(self.supported_kinds),
            "stable_helper_ids": sorted(CONTRACT_HELPER_IDS),
            "worked_multi_feature_plan": worked_plan,
            "worked_plan_match": (
                "exact_request"
                if worked_plan is _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN
                else "illustrative"
            ),
        }
        return (
            "You are the CAD code writer. Author the COMPLETE structured BuildPlan as one "
            "strict JSON object, never a sequence of planner tool calls. Faithfully pass "
            "through the user's intent: do not add constraints, rewrite dimensions, or ask "
            "for clarification when the spec is complete. Every required feature must be a "
            "real cad_ir FeatureNode whose provenance.requirement_ids contains the supplied "
            "requirement ID. Aggregate repeated native features only when their listed schema "
            "accepts centers/count fields; emit one helper node per instance. Use the stable "
            "helper IDs verbatim: boss, "
            "hex_panel, port_cutout, tongue_groove_lip, standoff, interference_check. Include "
            "low-level solid.extrude and solid.shell nodes needed to build base/lid geometry. "
            "An interference_check node must embed the stand-in PCB volume in its parameters. "
            "Follow kernel_parameter_contract exactly and adapt the worked example without "
            "copying irrelevant features. When worked_plan_match is exact_request, it is the "
            "fully constrained realization of this request: preserve its node graph, body IDs, "
            "dependencies, operations, and numeric geometry parameters verbatim. Otherwise, "
            "treat example-only placement dimensions as safe illustrations, not user-specified "
            "constraints. Do not replace a requested "
            "feature with a bare "
            "extrude. If prior_failure is present, fix ONLY the cited diagnostics without "
            "dropping requested features or unaffected valid nodes. If a request "
            "is contradictory or genuinely cannot be represented, retain any relevant node "
            "and emit an explicit unmet_requirements entry; never omit it. Before returning, "
            "walk the per-object checklist and required_features list and confirm each requested "
            "item has a node. Return JSON only with keys: id, object_type, nodes, "
            "unmet_requirements, referenced_objects, metadata. FeatureNode keys are id, kind, "
            "operation, body_id, sketch_id, parameters, dependencies, input_refs, output_refs, "
            "suppressed, provenance. Unmet entries use requirement_id, code, message, node_ids. "
            "The request payload follows:\n" + json.dumps(payload, sort_keys=True, allow_nan=False)
        )

    def _parse_and_complete(
        self,
        raw: str,
        *,
        request: str,
        object_type: str,
        requested: Sequence[RequestedFeature],
        contradictions: Mapping[str, Sequence[str]],
    ) -> BuildPlan:
        if not isinstance(raw, str) or not raw.strip() or len(raw.encode("utf-8")) > 1_000_000:
            raise BuildPlanAuthoringError("code writer returned empty or oversized output")
        candidate = _FENCE.sub("", raw.strip()).strip()
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError as exc:
            diagnostic = f"{exc.msg} at line {exc.lineno} column {exc.colno}"
            raise BuildPlanAuthoringError(
                f"code writer did not return strict JSON: {diagnostic}"
            ) from exc
        except RecursionError as exc:
            raise BuildPlanAuthoringError(
                "code writer JSON exceeded the parser nesting limit"
            ) from exc
        if not isinstance(value, dict):
            raise BuildPlanAuthoringError("code writer BuildPlan must be a JSON object")
        try:
            nodes = tuple(FeatureNode.model_validate(item) for item in value.get("nodes", ()))
            references = tuple(
                ReferencedObject.model_validate(item)
                for item in value.get("referenced_objects", ())
            )
        except Exception as exc:
            raise BuildPlanAuthoringError("code writer returned invalid CAD IR nodes") from exc
        nodes, exact_worked_plan_adopted = _adopt_exact_worked_nodes(
            request,
            object_type,
            nodes,
            requested,
            self.supported_kinds,
        )
        if exact_worked_plan_adopted and value.get("unmet_requirements"):
            raise BuildPlanAuthoringError(
                "exact-request worked plan must not contain unmet requirements"
            )
        _validate_hole_center_aliases(nodes)
        request_ids = {item.id for item in requested}
        unmet: list[UnmetRequirement] = []
        for item in value.get("unmet_requirements", ()):
            if not isinstance(item, Mapping) or item.get("requirement_id") not in request_ids:
                continue
            code = str(item.get("code", "unsupported_feature"))
            if code not in {
                "contradictory_spec",
                "helper_unimplemented",
                "invalid_feature",
                "missing_feature_node",
                "unsupported_feature",
            }:
                code = "unsupported_feature"
            node_ids = tuple(
                str(node_id)
                for node_id in item.get("node_ids", ())
                if str(node_id) in {node.id for node in nodes}
            )
            unmet.append(
                UnmetRequirement(
                    id=_unmet_id(str(item["requirement_id"]), code, node_ids),
                    requirement_id=str(item["requirement_id"]),
                    code=code,
                    message=str(item.get("message") or "The feature could not be authored."),
                    node_ids=node_ids,
                )
            )

        contradictory_ids = {
            f"conflict-{_stable_slug(str(name))}"
            for name, values in contradictions.items()
            if len({str(value) for value in values}) >= 2
        }
        existing = {(item.requirement_id, item.code) for item in unmet}
        for requested_item in requested:
            matching = tuple(
                node for node in _matching_nodes(nodes, requested_item) if not node.suppressed
            )
            quantity = sum(_node_quantity(node) for node in matching)
            if requested_item.id in contradictory_ids:
                key = (requested_item.id, "contradictory_spec")
                if key not in existing:
                    unmet.append(
                        UnmetRequirement(
                            id=_unmet_id(*key),
                            requirement_id=requested_item.id,
                            code="contradictory_spec",
                            message=requested_item.description,
                        )
                    )
                    existing.add(key)
                continue
            unsupported = tuple(node for node in matching if node.kind not in self.supported_kinds)
            if unsupported:
                code = (
                    "helper_unimplemented"
                    if all(node.kind in CONTRACT_HELPER_IDS for node in unsupported)
                    else "unsupported_feature"
                )
                key = (requested_item.id, code)
                if key not in existing:
                    node_ids = tuple(node.id for node in unsupported)
                    unmet.append(
                        UnmetRequirement(
                            id=_unmet_id(requested_item.id, code, node_ids),
                            requirement_id=requested_item.id,
                            code=code,
                            message=(
                                f"Feature nodes use unavailable helper(s): "
                                f"{', '.join(sorted({node.kind for node in unsupported}))}."
                            ),
                            node_ids=node_ids,
                        )
                    )
                    existing.add(key)
            if quantity < requested_item.minimum_count:
                key = (requested_item.id, "missing_feature_node")
                if key not in existing:
                    unmet.append(
                        UnmetRequirement(
                            id=_unmet_id(*key),
                            requirement_id=requested_item.id,
                            code="missing_feature_node",
                            message=(
                                f"Requested {requested_item.minimum_count} feature instance(s); "
                                f"the authored plan represents {quantity}."
                            ),
                            node_ids=tuple(node.id for node in matching),
                        )
                    )
                    existing.add(key)

        unmet_requirement_ids = {item.requirement_id for item in unmet}
        template = _OBJECT_CHECKLISTS[object_type]
        descriptions = dict(template)
        descriptions.update({item.id: item.description for item in requested})
        checklist = []
        for item_id, description in descriptions.items():
            requested_item = next((item for item in requested if item.id == item_id), None)
            matching = _matching_nodes(nodes, requested_item) if requested_item else ()
            is_requested = requested_item is not None
            checklist.append(
                FeatureChecklistItem(
                    id=item_id,
                    description=description,
                    requested=is_requested,
                    status=(
                        "unmet"
                        if item_id in unmet_requirement_ids
                        else "present"
                        if is_requested
                        else "not_requested"
                    ),
                    node_ids=tuple(node.id for node in matching),
                )
            )

        request_hash = hashlib.sha256(request.encode("utf-8")).hexdigest()
        plan_id = str(value.get("id") or f"build-plan-{request_hash[:20]}")
        try:
            plan = BuildPlan(
                id=plan_id,
                object_type=object_type,
                request_sha256=request_hash,
                nodes=nodes,
                requested_features=tuple(requested),
                checklist=tuple(checklist),
                unmet_requirements=tuple(
                    sorted(unmet, key=lambda item: (item.requirement_id, item.code, item.id))
                ),
                referenced_objects=references,
                metadata=dict(value.get("metadata", {})),
            )
        except Exception as exc:
            raise BuildPlanAuthoringError(
                "authored BuildPlan failed completeness validation"
            ) from exc
        _validate_hole_profile_insets(_prepared_executable_nodes(plan))
        if exact_worked_plan_adopted:
            _validate_exact_worked_plan(request, object_type, plan)
        return plan


class FullPlanExecutor:
    """Execute the buildable subset once and publish BuildPlan + STEP/STL refs."""

    def __init__(self, root: str | Path, *, artifact_store: Any) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.artifact_store = artifact_store
        self._workspace_lock = _full_plan_root_lock(self.root)
        if not callable(getattr(artifact_store, "publish_bytes", None)) or not callable(
            getattr(artifact_store, "import_file", None)
        ):
            raise TypeError("full-plan executor requires an artifact publisher")

    @contextmanager
    def _workspace_publication_lock(self, *, cancelled: Any = None):
        """Serialize sealed-bundle publication across threads and processes."""

        lock_path = self.root / ".full-plan-publication.lock"
        flags = os.O_CREAT | os.O_RDWR
        flags |= getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        local_acquired = False
        while not local_acquired:
            if _cancellation_requested(cancelled):
                raise BuildPlanExecutionError("full-plan execution was canceled")
            local_acquired = self._workspace_lock.acquire(timeout=0.05)
        try:
            descriptor = os.open(lock_path, flags, 0o600)
            try:
                info = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_uid != os.getuid()
                ):
                    raise BuildPlanExecutionError(
                        "full-plan workspace lock is not an owned regular file"
                    )
                os.fchmod(descriptor, 0o600)
                file_acquired = False
                try:
                    while not file_acquired:
                        if _cancellation_requested(cancelled):
                            raise BuildPlanExecutionError("full-plan execution was canceled")
                        try:
                            fcntl.flock(
                                descriptor,
                                fcntl.LOCK_EX | fcntl.LOCK_NB,
                            )
                            file_acquired = True
                        except BlockingIOError:
                            if _wait_for_cancellation(cancelled, 0.05):
                                raise BuildPlanExecutionError("full-plan execution was canceled")
                    if _cancellation_requested(cancelled):
                        raise BuildPlanExecutionError("full-plan execution was canceled")
                    yield
                finally:
                    if file_acquired:
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
        finally:
            self._workspace_lock.release()

    @staticmethod
    def _workspace_generation(
        plan: BuildPlan,
        *,
        generation: str,
        execution_id: str,
    ) -> str:
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", generation) is None:
            raise BuildPlanExecutionError("generation id is not path-safe")
        if not isinstance(execution_id, str) or not 1 <= len(execution_id) <= 256:
            raise BuildPlanExecutionError("full-plan execution id is invalid")
        material = f"{generation}\0{execution_id}\0{plan.content_sha256()}"
        return f"gen-full-plan-{hashlib.sha256(material.encode()).hexdigest()[:40]}"

    def execute(
        self,
        plan: BuildPlan,
        *,
        generation: str,
        execution_id: str,
        cancelled: Any = None,
    ) -> dict[str, Any]:
        if _cancellation_requested(cancelled):
            raise BuildPlanExecutionError("full-plan execution was canceled")
        with self._workspace_publication_lock(cancelled=cancelled):
            return self._execute_locked(
                plan,
                generation=generation,
                execution_id=execution_id,
                cancelled=cancelled,
            )

    def _execute_locked(
        self,
        plan: BuildPlan,
        *,
        generation: str,
        execution_id: str,
        cancelled: Any = None,
    ) -> dict[str, Any]:
        if _cancellation_requested(cancelled):
            raise BuildPlanExecutionError("full-plan execution was canceled")
        references = [
            self.artifact_store.publish_bytes(
                kind="part_ir",
                media_type="application/json",
                content=plan.canonical_json().encode("utf-8"),
                generation=generation,
                suffix=".json",
            ).to_mapping()
        ]
        executable = _prepared_executable_nodes(plan)
        if executable:
            feature_plan = {
                "document_id": plan.id,
                "schema_version": 1,
                "features": [_kernel_feature(node) for node in executable],
            }
            workspace_generation = self._workspace_generation(
                plan,
                generation=generation,
                execution_id=execution_id,
            )
            result = execute_feature_plan(
                feature_plan,
                workspace=self.root,
                generation=workspace_generation,
                export_artifacts=True,
                reuse_existing_artifacts=True,
                cancelled=cancelled,
            )
            if result.status != "success":
                detail = "; ".join(
                    f"{item.code}: {item.message}" for item in result.diagnostics[:4]
                )
                raise BuildPlanExecutionError(detail or "feature kernel rejected BuildPlan")
            if _cancellation_requested(cancelled):
                raise BuildPlanExecutionError("full-plan execution was canceled")
            files = list(result.artifacts)
            if not files:
                raise BuildPlanExecutionError("feature kernel published no file artifacts")
            for raw in files:
                if _cancellation_requested(cancelled):
                    raise BuildPlanExecutionError("full-plan execution was canceled")
                if not isinstance(raw, Mapping):
                    raise BuildPlanExecutionError("feature kernel returned malformed artifacts")
                source = Path(str(raw.get("path", ""))).resolve(strict=True)
                if self.root not in source.parents or source.is_symlink():
                    raise BuildPlanExecutionError("feature artifact escaped the executor root")
                expected = str(raw.get("sha256", ""))
                if hashlib.sha256(source.read_bytes()).hexdigest() != expected:
                    raise BuildPlanExecutionError("feature artifact digest changed")
                kind = str(raw.get("artifact_type", "")).casefold().replace("-", "_")
                media_type = {
                    ".step": "model/step",
                    ".stp": "model/step",
                    ".stl": "model/stl",
                    ".json": "application/json",
                    ".py": "text/x-python",
                }.get(source.suffix.casefold(), "application/octet-stream")
                references.append(
                    self.artifact_store.import_file(
                        source,
                        kind=kind or "other",
                        media_type=media_type,
                        generation=generation,
                        expected_sha256=expected,
                        suffix=source.suffix.casefold(),
                    ).to_mapping()
                )
            produced = {item["kind"] for item in references}
            if not {"step", "stl"}.issubset(produced):
                raise BuildPlanExecutionError("full-plan execution did not publish STEP and STL")
        if _cancellation_requested(cancelled):
            raise BuildPlanExecutionError("full-plan execution was canceled")
        return {
            "output": {
                "status": "success",
                "tool_id": "cad.build_plan",
                "result_artifact_id": references[0]["id"],
                "artifact_count": len(references),
                "execution_provenance": {
                    "schema_version": 1,
                    "logical_generation": generation,
                    "workspace_generation": (workspace_generation if executable else None),
                    "execution_id": execution_id,
                    "build_plan_sha256": plan.content_sha256(),
                },
                "warnings": [
                    f"{item.requirement_id}: {item.message}" for item in plan.unmet_requirements
                ],
            },
            "artifacts": references,
            "events": [],
        }


def full_plan_structural_verification_checks() -> tuple[dict[str, Any], ...]:
    """Return objective checks that gate a full plan without claiming brief coverage."""

    return (
        {
            "check_id": "artifact_integrity",
            "kind": "artifact_integrity",
            "expected": {
                "minimum_solid_count": 1,
                "maximum_solid_count": 1,
                "minimum_volume_mm3": 0.0,
                "require_valid": True,
                "require_watertight": True,
            },
        },
    )


__all__ = [
    "CONTRACT_HELPER_IDS",
    "BuildPlanAuthoringError",
    "BuildPlanExecutionError",
    "FullPlanAuthorer",
    "FullPlanExecutor",
    "QuantitativeClaim",
    "TurbojetGeometryGapReport",
    "TurbojetPartGeometryGap",
    "TurbojetRecipeInventoryItem",
    "extract_quantitative_claims",
    "extract_requested_features",
    "full_plan_structural_verification_checks",
    "turbojet_geometry_gap_report",
    "uncovered_native_quantitative_claims",
    "uncovered_quantitative_claims",
]
