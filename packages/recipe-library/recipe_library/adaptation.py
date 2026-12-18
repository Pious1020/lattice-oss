"""Safe, syntax-aware adaptation of retrieved CadQuery recipes."""

from __future__ import annotations

import ast
import inspect
import keyword
import math
import os
import re
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from cad_runner.source_policy import SourcePolicyError, validate_source


class RecipeAdaptationError(ValueError):
    """Base error raised when a recipe cannot be adapted safely."""


class RecipeParseError(RecipeAdaptationError):
    """Raised when recipe input or generated output is not valid Python."""


class InvalidParameterError(RecipeAdaptationError):
    """Raised when an override name or value cannot be represented safely."""


class UnknownParameterError(RecipeAdaptationError):
    """Raised when strict adaptation cannot find a requested parameter."""


class AmbiguousParameterError(RecipeAdaptationError):
    """Raised when one override could mutate multiple independent bindings."""


class HardwareResolutionError(RecipeAdaptationError):
    """Raised when hardware settings cannot be resolved unambiguously."""


class RecipeSourcePolicyError(RecipeAdaptationError):
    """Raised when original or adapted source violates ``untrusted_recipe``."""

    def __init__(self, phase: str, error: SourcePolicyError) -> None:
        self.phase = phase
        self.code = error.code
        super().__init__(
            f"{phase} source violates untrusted_recipe policy ({error.code}): {error}"
        )


HardwareResolver = Callable[[str, str | None, str | None], Mapping[str, Any]]
_OutputBindings = tuple[
    set[str],
    set[str],
    set[str],
    set[str],
    set[int],
    set[int],
]
_AliasClassification = tuple[
    bool,
    bool,
    bool,
    bool,
    frozenset[int] | None,
    frozenset[int] | None,
    frozenset[int] | None,
    frozenset[int],
]
_HARDWARE_SELECTORS = frozenset({"screw_size", "fastener_style", "hole_style"})
_MAX_LITERAL_DEPTH = 64
_MAX_LITERAL_ITEMS = 10_000
_MAX_LITERAL_CHARACTERS = 1_000_000
_MAX_INTEGER_BITS = 4_096
_MAX_NAME_CHARACTERS = 256
_MAX_PARAMETER_COUNT = 1_000
_MAX_SOURCE_CHARACTERS = 256 * 1024
_MAX_SOURCE_NODES = 50_000
_MAX_TRANSFORM_OPTIONS = 6
_MAX_TRANSFORM_OPERATIONS = 256
_MAX_OUTPUT_BINDINGS = 64
_MAX_CALLABLE_CONTEXTS = 64
_SCREW_SIZE_PATTERN = re.compile(r"^[mM]?\s*(\d+(?:\.\d+)?)$")
_POSITIVE_GEOMETRY_NAMES = frozenset(
    {
        "width",
        "height",
        "depth",
        "length",
        "diameter",
        "radius",
        "thickness",
        "hole_diameter",
        "through_diameter",
        "clearance_diameter",
        "counterbore_diameter",
        "counterbore_depth",
        "countersink_diameter",
        "countersink_angle",
        "tap_drill_diameter",
        "screw_diameter",
        "head_diameter",
        "head_height",
    }
)


def _path_text(value: object, name: str) -> str:
    try:
        path = os.fspath(value)
    except TypeError as exc:
        raise RecipeAdaptationError(
            f"{name} must be a string or path-like value"
        ) from exc
    if not isinstance(path, str) or not path:
        raise RecipeAdaptationError(f"{name} must resolve to a non-empty text path")
    normalised_path = str(path)
    if type(normalised_path) is not str:
        raise RecipeAdaptationError(f"{name} did not normalize to a plain string")
    if len(normalised_path) > _MAX_LITERAL_CHARACTERS:
        raise RecipeAdaptationError(f"{name} exceeds the safe text-size limit")
    return normalised_path


def _parse(source: str, filename: str) -> ast.Module:
    if not isinstance(source, str):
        raise RecipeParseError("recipe source must be a string")
    source = str(source)
    if len(source) > _MAX_SOURCE_CHARACTERS:
        raise RecipeParseError("recipe source exceeds the safe size limit")
    try:
        tree = ast.parse(source, filename=filename, mode="exec", type_comments=True)
        if sum(1 for _ in ast.walk(tree)) > _MAX_SOURCE_NODES:
            raise RecipeParseError("recipe source exceeds the safe AST-node limit")
        compile(tree, filename, "exec")
    except RecipeParseError:
        raise
    except (SyntaxError, ValueError, TypeError, RecursionError) as exc:
        location = ""
        if isinstance(exc, SyntaxError) and exc.lineno is not None:
            location = f" at line {exc.lineno}"
            if exc.offset is not None:
                location += f", column {exc.offset}"
        message = getattr(exc, "msg", str(exc))
        raise RecipeParseError(f"invalid recipe Python{location}: {message}") from exc
    return tree


def _validate_name(name: object) -> str:
    if (
        not isinstance(name, str)
        or len(name) > _MAX_NAME_CHARACTERS
        or not name.isidentifier()
        or keyword.iskeyword(name)
    ):
        raise InvalidParameterError(f"invalid Python parameter name: {name!r}")
    return str(name)


def _literal(
    value: Any,
    *,
    path: str = "value",
    _depth: int = 0,
    _seen: frozenset[int] = frozenset(),
    _budget: list[int] | None = None,
) -> ast.expr:
    """Convert restricted data to an AST literal without interpreting strings."""
    if _budget is None:
        _budget = [0, 0]
    elif len(_budget) == 1:
        _budget.append(0)
    _budget[0] += 1
    if _budget[0] > _MAX_LITERAL_ITEMS:
        raise InvalidParameterError(f"{path} exceeds the safe literal item limit")
    if _depth > _MAX_LITERAL_DEPTH:
        raise InvalidParameterError(f"{path} exceeds the safe literal nesting depth")
    if value is None or type(value) is bool:
        return ast.Constant(value=value)
    if type(value) is str:
        _budget[1] += len(value)
        if _budget[1] > _MAX_LITERAL_CHARACTERS:
            raise InvalidParameterError(
                f"{path} exceeds the safe literal text-size limit"
            )
        return ast.Constant(value=value)
    if type(value) is int:
        if value.bit_length() > _MAX_INTEGER_BITS:
            raise InvalidParameterError(f"{path} integer is too large")
        return ast.Constant(value=value)
    if type(value) is float:
        if not math.isfinite(value):
            raise InvalidParameterError(f"{path} must be finite")
        return ast.Constant(value=value)
    if type(value) is tuple:
        if id(value) in _seen:
            raise InvalidParameterError(f"{path} contains a cyclic literal")
        if len(value) > _MAX_LITERAL_ITEMS:
            raise InvalidParameterError(f"{path} exceeds the safe literal item limit")
        seen = _seen.union({id(value)})
        return ast.Tuple(
            elts=[
                _literal(
                    item,
                    path=f"{path}[{index}]",
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=_budget,
                )
                for index, item in enumerate(value)
            ],
            ctx=ast.Load(),
        )
    if type(value) is list:
        if id(value) in _seen:
            raise InvalidParameterError(f"{path} contains a cyclic literal")
        if len(value) > _MAX_LITERAL_ITEMS:
            raise InvalidParameterError(f"{path} exceeds the safe literal item limit")
        seen = _seen.union({id(value)})
        return ast.List(
            elts=[
                _literal(
                    item,
                    path=f"{path}[{index}]",
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=_budget,
                )
                for index, item in enumerate(value)
            ],
            ctx=ast.Load(),
        )
    if type(value) is dict:
        if id(value) in _seen:
            raise InvalidParameterError(f"{path} contains a cyclic literal")
        if len(value) > _MAX_LITERAL_ITEMS:
            raise InvalidParameterError(f"{path} exceeds the safe literal item limit")
        seen = _seen.union({id(value)})
        keys: list[ast.expr] = []
        values: list[ast.expr] = []
        for index, key in enumerate(value):
            _literal(
                key,
                path=f"{path}.key[{index}]",
                _depth=_depth + 1,
                _seen=seen,
                _budget=_budget,
            )
        ordered_items = sorted(
            value.items(), key=lambda item: (type(item[0]).__name__, repr(item[0]))
        )
        for index, (key, item) in enumerate(ordered_items):
            if isinstance(key, (list, dict, set)):
                raise InvalidParameterError(f"{path} contains an invalid mapping key")
            keys.append(
                _literal(
                    key,
                    path=f"{path}.key[{index}]",
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=_budget,
                )
            )
            values.append(
                _literal(
                    item,
                    path=f"{path}[{key!r}]",
                    _depth=_depth + 1,
                    _seen=seen,
                    _budget=_budget,
                )
            )
        return ast.Dict(keys=keys, values=values)
    raise InvalidParameterError(
        f"{path} has unsupported type {type(value).__name__}; "
        "only restricted literals are allowed"
    )


def _snapshot_parameters(parameters: Mapping[str, Any]) -> dict[str, Any]:
    """Freeze validated literals so callbacks cannot mutate adapter inputs."""
    budget = [0]
    snapshot: dict[str, Any] = {}
    for name in sorted(parameters):
        literal = _literal(
            parameters[name], path=f"parameter {name!r}", _budget=budget
        )
        try:
            snapshot[name] = ast.literal_eval(literal)
        except (ValueError, TypeError, RecursionError) as exc:
            raise InvalidParameterError(
                f"parameter {name!r} cannot be snapshotted safely"
            ) from exc
    return snapshot


def _normalise_selector(name: str, value: Any) -> str:
    if name == "screw_size":
        if type(value) not in {str, int, float}:
            raise HardwareResolutionError(
                "screw_size must be a metric size such as 'M3'"
            )
        try:
            text = str(value).strip()
        except (ValueError, OverflowError) as exc:
            raise HardwareResolutionError(
                "screw_size is too large to normalize"
            ) from exc
        if len(text) > 32:
            raise HardwareResolutionError("screw_size is too large to normalize")
        match = _SCREW_SIZE_PATTERN.fullmatch(text)
        if match is None:
            raise HardwareResolutionError(
                "screw_size must be a metric size such as 'M3'"
            )
        try:
            size = Decimal(match.group(1))
        except InvalidOperation as exc:
            raise HardwareResolutionError("screw_size must be numeric") from exc
        if not size.is_finite() or size <= 0:
            raise HardwareResolutionError(
                "screw_size must be finite and greater than zero"
            )
        digits = format(size, "f")
        if "." in digits:
            digits = digits.rstrip("0").rstrip(".")
        return f"M{digits}"

    if (
        type(value) is not str
        or not value.strip()
        or len(value) > _MAX_NAME_CHARACTERS
    ):
        raise HardwareResolutionError(f"{name} must be a non-empty string")
    normalised = re.sub(r"_+", "_", re.sub(r"[-\s]+", "_", value.strip().lower()))
    normalised = normalised.strip("_")
    if not normalised or not re.fullmatch(r"[a-z0-9_]+", normalised):
        raise HardwareResolutionError(f"{name} contains unsupported characters")
    hole_aliases = {
        "clear": "clearance",
        "through": "clearance",
        "counter_bore": "counterbore",
        "counter_sink": "countersink",
        "tap": "tapped",
    }
    if name == "hole_style":
        return hole_aliases.get(normalised, normalised)
    return normalised


def _validate_geometry_parameters(
    parameters: Mapping[str, Any], *, require_style_complete: bool = True
) -> None:
    """Reject obvious invalid dimensions without claiming full solid validation."""
    for name, value in parameters.items():
        lower_name = name.lower()
        is_clearance = lower_name == "clearance" or lower_name.endswith("_clearance")
        is_positive_dimension = (
            lower_name in _POSITIVE_GEOMETRY_NAMES
            or lower_name.endswith(
                (
                    "_width",
                    "_height",
                    "_depth",
                    "_length",
                    "_diameter",
                    "_radius",
                    "_thickness",
                )
            )
        )
        if not (is_clearance or is_positive_dimension):
            continue
        if type(value) not in {int, float}:
            raise InvalidParameterError(f"geometric parameter {name!r} must be numeric")
        try:
            finite_value = float(value)
        except OverflowError as exc:
            raise InvalidParameterError(
                f"geometric parameter {name!r} is too large for CadQuery"
            ) from exc
        if not math.isfinite(finite_value):
            raise InvalidParameterError(f"geometric parameter {name!r} must be finite")
        if type(value) is int and int(finite_value) != value:
            raise InvalidParameterError(
                f"geometric parameter {name!r} cannot be represented exactly "
                "by CadQuery"
            )
        if is_clearance and value < 0:
            raise InvalidParameterError(
                f"geometric parameter {name!r} cannot be negative"
            )
        if is_positive_dimension and value <= 0:
            raise InvalidParameterError(
                f"geometric parameter {name!r} must be greater than zero"
            )

    countersink_angle = parameters.get("countersink_angle")
    if countersink_angle is not None and not 0 < countersink_angle < 180:
        raise InvalidParameterError(
            "geometric parameter 'countersink_angle' must be between 0 and 180 degrees"
        )

    hole_style = parameters.get("hole_style")
    through_values = {
        name: parameters[name]
        for name in ("hole_diameter", "through_diameter", "clearance_diameter")
        if name in parameters
    }
    if len(set(through_values.values())) > 1:
        raise InvalidParameterError(
            "hole_diameter, through_diameter, and clearance_diameter must agree"
        )
    through_diameter = next(iter(through_values.values()), None)
    required_style_parameters = {
        "clearance": (),
        "counterbore": ("counterbore_diameter", "counterbore_depth"),
        "countersink": ("countersink_diameter", "countersink_angle"),
        "tapped": ("tap_drill_diameter",),
    }
    if require_style_complete and hole_style in required_style_parameters:
        missing = [
            name
            for name in required_style_parameters[hole_style]
            if name not in parameters
        ]
        if hole_style != "tapped" and through_diameter is None:
            missing.insert(0, "through-hole diameter")
        if missing:
            raise InvalidParameterError(
                f"hole style {hole_style!r} requires: " + ", ".join(missing)
            )
    if through_diameter is not None:
        for outer_style, outer_name in (
            ("counterbore", "counterbore_diameter"),
            ("countersink", "countersink_diameter"),
        ):
            if hole_style not in {None, outer_style}:
                continue
            outer_diameter = parameters.get(outer_name)
            if outer_diameter is not None and outer_diameter <= through_diameter:
                raise InvalidParameterError(
                    f"{outer_name!r} must be greater than the through-hole diameter"
                )

    screw_diameter = parameters.get("screw_diameter")
    if (
        hole_style in {"clearance", "counterbore", "countersink"}
        and screw_diameter is not None
        and through_diameter is not None
        and through_diameter <= screw_diameter
    ):
        raise InvalidParameterError(
            "clearance through-hole diameter must exceed the screw diameter"
        )

    head_diameter = parameters.get("head_diameter")
    if head_diameter is not None:
        style_outer_name = {
            "counterbore": "counterbore_diameter",
            "countersink": "countersink_diameter",
        }.get(hole_style)
        if style_outer_name is not None:
            style_outer = parameters.get(style_outer_name)
            insufficient_clearance = style_outer is not None and (
                style_outer < head_diameter
                or (
                    hole_style == "counterbore"
                    and style_outer == head_diameter
                )
            )
            if insufficient_clearance:
                raise InvalidParameterError(
                    f"{style_outer_name!r} does not clear 'head_diameter'"
                )

    counterbore_depth = parameters.get("counterbore_depth")
    material_thickness = parameters.get("thickness")
    if (
        hole_style in {None, "counterbore"}
        and counterbore_depth is not None
        and material_thickness is not None
        and counterbore_depth >= material_thickness
    ):
        raise InvalidParameterError(
            "'counterbore_depth' must be less than adapted material 'thickness'"
        )

    countersink_diameter = parameters.get("countersink_diameter")
    countersink_angle = parameters.get("countersink_angle")
    if (
        hole_style in {None, "countersink"}
        and through_diameter is not None
        and countersink_diameter is not None
        and countersink_angle is not None
        and material_thickness is not None
    ):
        half_angle = math.radians(countersink_angle / 2.0)
        tangent = math.tan(half_angle)
        if tangent <= 0 or not math.isfinite(tangent):
            raise InvalidParameterError(
                "'countersink_angle' is unstable for depth calculation"
            )
        countersink_depth = (countersink_diameter - through_diameter) / (
            2.0 * tangent
        )
        tolerance = max(1e-12, float(material_thickness) * 1e-9)
        if countersink_depth >= material_thickness - tolerance:
            raise InvalidParameterError(
                "derived countersink depth must be less than material 'thickness'"
            )

    tap_drill_diameter = parameters.get("tap_drill_diameter")
    if (
        screw_diameter is not None
        and tap_drill_diameter is not None
        and tap_drill_diameter >= screw_diameter
    ):
        raise InvalidParameterError(
            "'tap_drill_diameter' must be smaller than 'screw_diameter'"
        )


def _validate_coordinate_value(value: Any, path: str) -> None:
    if type(value) in {int, float}:
        try:
            finite_value = float(value)
        except OverflowError as exc:
            raise InvalidParameterError(
                f"{path} is too large for CadQuery"
            ) from exc
        if not math.isfinite(finite_value):
            raise InvalidParameterError(f"{path} must be finite")
        if type(value) is int and int(finite_value) != value:
            raise InvalidParameterError(
                f"{path} cannot be represented exactly by CadQuery"
            )
        return
    if type(value) in {list, tuple} and len(value) in {2, 3}:
        for index, component in enumerate(value):
            _validate_coordinate_value(component, f"{path}[{index}]")
        return
    raise InvalidParameterError(
        f"{path} must be a finite number or a two/three-number coordinate"
    )


def _call_hardware_resolver(
    resolver: HardwareResolver,
    screw_size: str,
    fastener_style: str | None,
    hole_style: str | None,
) -> Mapping[str, Any]:
    """Support both keyword-only and legacy positional resolver callables."""
    keyword_arguments = {
        "screw_size": screw_size,
        "fastener_style": fastener_style,
        "hole_style": hole_style,
    }
    try:
        signature = inspect.signature(resolver)
    except (TypeError, ValueError):
        return resolver(**keyword_arguments)

    try:
        signature.bind(**keyword_arguments)
    except TypeError:
        try:
            signature.bind(screw_size, fastener_style, hole_style)
        except TypeError as positional_error:
            raise HardwareResolutionError(
                "hardware_resolver must accept screw_size, fastener_style, "
                "and hole_style"
            ) from positional_error
        return resolver(screw_size, fastener_style, hole_style)
    return resolver(**keyword_arguments)


def _merge_hardware(
    parameters: Mapping[str, Any],
    resolver: HardwareResolver | None,
    literal_budget: list[int],
) -> tuple[dict[str, Any], frozenset[str]]:
    merged = dict(parameters)
    requested = _HARDWARE_SELECTORS.intersection(merged)
    if not requested:
        return merged, frozenset()
    if "screw_size" not in merged:
        raise HardwareResolutionError(
            "screw_size is required when fastener_style or hole_style is supplied"
        )
    if resolver is None:
        raise HardwareResolutionError(
            "hardware selectors require a hardware_resolver; "
            "no hardware standards are embedded"
        )

    screw_size = _normalise_selector("screw_size", merged["screw_size"])
    fastener_style = (
        _normalise_selector("fastener_style", merged["fastener_style"])
        if "fastener_style" in merged
        else None
    )
    hole_style = (
        _normalise_selector("hole_style", merged["hole_style"])
        if "hole_style" in merged
        else None
    )
    canonical = {
        "screw_size": screw_size,
        **({"fastener_style": fastener_style} if fastener_style is not None else {}),
        **({"hole_style": hole_style} if hole_style is not None else {}),
    }
    try:
        resolved = _call_hardware_resolver(
            resolver, screw_size, fastener_style, hole_style
        )
    except Exception as exc:
        raise HardwareResolutionError(f"hardware resolver failed: {exc}") from exc
    if not isinstance(resolved, Mapping):
        raise HardwareResolutionError("hardware_resolver must return a mapping")

    merged.update(canonical)
    resolved_names: set[str] = set()
    raw_resolved_items: list[tuple[object, Any]] = []
    for raw_name, value in resolved.items():
        raw_resolved_items.append((raw_name, value))
        if len(raw_resolved_items) > _MAX_PARAMETER_COUNT:
            raise HardwareResolutionError(
                "hardware_resolver returned too many parameters"
            )
    if any(not isinstance(raw_name, str) for raw_name, _ in raw_resolved_items):
        raise HardwareResolutionError(
            "hardware_resolver parameter names must be strings"
        )
    resolved_items: list[tuple[str, Any]] = []
    for raw_name, value in sorted(
        raw_resolved_items, key=lambda item: str(item[0])
    ):
        name = _validate_name(raw_name)
        _literal(
            value,
            path=f"hardware-resolved parameter {name!r}",
            _budget=literal_budget,
        )
        resolved_items.append((name, value))
    if len({name for name, _ in resolved_items}) != len(resolved_items):
        raise HardwareResolutionError(
            "hardware_resolver returned duplicate parameter names"
        )
    for name, value in resolved_items:
        if name in merged and merged[name] != value:
            raise HardwareResolutionError(
                f"hardware resolver contradicts explicit parameter {name!r}"
            )
        merged[name] = value
        if name not in _HARDWARE_SELECTORS:
            resolved_names.add(name)
    if not resolved_names:
        raise HardwareResolutionError(
            "hardware_resolver must return at least one dimensional parameter"
        )
    return merged, frozenset(resolved_names)


class _ParameterRewriter:
    """Rewrite unambiguous, public recipe bindings at module scope.

    Function bodies and classes deliberately remain opaque: a local variable or
    method default with the same spelling is not necessarily a recipe parameter.
    """

    def __init__(self, parameters: Mapping[str, Any]) -> None:
        self.parameters = parameters
        self.matched: set[str] = set()

    def _replacement(self, name: str) -> ast.expr:
        self.matched.add(name)
        return _literal(self.parameters[name], path=f"parameter {name!r}")

    @staticmethod
    def _default_sites(
        node: ast.arguments,
    ) -> dict[str, list[tuple[str, int, ast.AST]]]:
        sites: dict[str, list[tuple[str, int, ast.AST]]] = {}
        positional = [*node.posonlyargs, *node.args]
        default_offset = len(positional) - len(node.defaults)
        for index, default in enumerate(node.defaults):
            name = positional[default_offset + index].arg
            sites.setdefault(name, []).append(("positional", index, default))
        for index, argument in enumerate(node.kwonlyargs):
            default = node.kw_defaults[index]
            if default is not None:
                sites.setdefault(argument.arg, []).append(
                    ("keyword_only", index, default)
                )
        return sites

    def rewrite(self, tree: ast.Module) -> ast.Module:
        assignments: dict[str, list[ast.Assign | ast.AnnAssign]] = {}
        defaults: dict[
            str, list[tuple[ast.arguments, str, int, ast.AST]]
        ] = {}
        hidden_rebindings: set[str] = set()

        hidden_rebindings.update(_global_mutations(tree).intersection(self.parameters))

        for statement in tree.body:
            if (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
            ):
                assignments.setdefault(statement.targets[0].id, []).append(statement)
                collector = _ModuleStoreCollector()
                collector.visit(statement.value)
                hidden_rebindings.update(collector.names.intersection(self.parameters))
            elif isinstance(statement, ast.AnnAssign) and isinstance(
                statement.target, ast.Name
            ):
                assignments.setdefault(statement.target.id, []).append(statement)
                collector = _ModuleStoreCollector()
                collector.visit(statement.annotation)
                if statement.value is not None:
                    collector.visit(statement.value)
                hidden_rebindings.update(collector.names.intersection(self.parameters))
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if statement.name in self.parameters:
                    hidden_rebindings.add(statement.name)
                collector = _ModuleStoreCollector()
                collector.visit(statement)
                hidden_rebindings.update(collector.names.intersection(self.parameters))
                for name, sites in self._default_sites(statement.args).items():
                    defaults.setdefault(name, []).extend(
                        (statement.args, kind, index, old)
                        for kind, index, old in sites
                    )
            elif isinstance(statement, ast.ClassDef):
                if statement.name in self.parameters:
                    hidden_rebindings.add(statement.name)
                collector = _ModuleStoreCollector()
                collector.visit(statement)
                hidden_rebindings.update(collector.names.intersection(self.parameters))
            else:
                collector = _ModuleStoreCollector()
                collector.visit(statement)
                hidden_rebindings.update(collector.names.intersection(self.parameters))

        if hidden_rebindings:
            names = ", ".join(sorted(hidden_rebindings))
            raise AmbiguousParameterError(
                "parameter(s) are rebound outside one direct recipe definition: "
                + names
            )

        call_collector = _ModuleCallCollector(self.parameters)
        call_collector.visit(tree)
        for invoked_lambda in call_collector.invoked_lambdas:
            for name, sites in self._default_sites(invoked_lambda.args).items():
                defaults.setdefault(name, []).extend(
                    (invoked_lambda.args, kind, index, old)
                    for kind, index, old in sites
                )
        store_collector = _ModuleStoreCollector()
        store_collector.visit(tree)
        dictionary_sites: dict[str, list[tuple[ast.Dict, int, ast.expr]]] = {}
        for statement in tree.body:
            if not (
                isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and isinstance(statement.value, ast.Dict)
            ):
                continue
            container_name = statement.targets[0].id
            requested_keys = {
                key.value
                for key in statement.value.keys
                if isinstance(key, ast.Constant)
                and type(key.value) is str
                and key.value in self.parameters
            }
            if not requested_keys:
                continue
            expansion_count = call_collector.expanded_names.get(container_name, 0)
            load_count = call_collector.name_loads.get(container_name, 0)
            store_count = store_collector.counts.get(container_name, 0)
            if expansion_count != 1 or load_count != 1 or store_count != 1:
                raise AmbiguousParameterError(
                    f"parameter mapping {container_name!r} is expanded "
                    f"{expansion_count} times across {load_count} reads and "
                    f"{store_count} bindings"
                )
            try:
                ast.literal_eval(statement.value)
            except (ValueError, TypeError) as exc:
                raise AmbiguousParameterError(
                    f"parameter mapping {container_name!r} must contain only literals"
                ) from exc
            string_keys = [
                key.value
                for key in statement.value.keys
                if isinstance(key, ast.Constant) and type(key.value) is str
            ]
            if len(string_keys) != len(statement.value.keys) or len(
                string_keys
            ) != len(set(string_keys)):
                raise AmbiguousParameterError(
                    f"parameter mapping {container_name!r} needs unique string keys"
                )
            for index, key in enumerate(string_keys):
                if key in self.parameters:
                    dictionary_sites.setdefault(key, []).append(
                        (statement.value, index, statement.value.values[index])
                    )

        rewrite_nodes: dict[str, list[ast.AST]] = {}
        for parameter_name in self.parameters:
            rewrite_nodes[parameter_name] = [
                *(
                    site.value or site.target
                    for site in assignments.get(parameter_name, [])
                ),
                *(old for _, _, _, old in defaults.get(parameter_name, [])),
                *(
                    site.value
                    for site in call_collector.keyword_sites.get(parameter_name, [])
                ),
                *(old for _, _, old in dictionary_sites.get(parameter_name, [])),
            ]
        site_owners: dict[int, str] = {}
        for parameter_name, nodes in rewrite_nodes.items():
            for node in nodes:
                previous_owner = site_owners.setdefault(id(node), parameter_name)
                if previous_owner != parameter_name:
                    raise AmbiguousParameterError(
                        f"parameter rewrites {previous_owner!r} and "
                        f"{parameter_name!r} overlap"
                    )
        pending_nodes: list[tuple[ast.AST, str | None]] = [(tree, None)]
        while pending_nodes:
            node, ancestor_owner = pending_nodes.pop()
            node_owner = site_owners.get(id(node))
            if (
                node_owner is not None
                and ancestor_owner is not None
                and node_owner != ancestor_owner
            ):
                raise AmbiguousParameterError(
                    f"parameter rewrites {ancestor_owner!r} and "
                    f"{node_owner!r} overlap"
                )
            active_owner = node_owner or ancestor_owner
            pending_nodes.extend(
                (child, active_owner) for child in ast.iter_child_nodes(node)
            )

        for name in self.parameters:
            assignment_sites = assignments.get(name, [])
            default_sites = defaults.get(name, [])
            call_sites = list(call_collector.keyword_sites.get(name, []))
            dictionary_entry_sites = dictionary_sites.get(name, [])
            if len(assignment_sites) == 1:
                call_sites = [
                    site
                    for site in call_sites
                    if not (isinstance(site.value, ast.Name) and site.value.id == name)
                ]
            for call_site in call_sites:
                try:
                    ast.literal_eval(call_site.value)
                except (ValueError, TypeError) as exc:
                    raise AmbiguousParameterError(
                        f"call keyword {name!r} must have a literal recipe value"
                    ) from exc
            site_count = (
                len(assignment_sites)
                + len(default_sites)
                + len(call_sites)
                + len(dictionary_entry_sites)
            )
            if site_count == 0:
                continue

            if len(assignment_sites) == 1 and default_sites and all(
                isinstance(old, ast.Name) and old.id == name
                for _, _, _, old in default_sites
            ):
                # ``def build(width=width)`` follows the one module binding.
                default_sites = []
                site_count = (
                    len(assignment_sites)
                    + len(call_sites)
                    + len(dictionary_entry_sites)
                )
            if site_count != 1:
                raise AmbiguousParameterError(
                    f"parameter {name!r} has {site_count} independent module bindings"
                )

            if assignment_sites:
                assignment = assignment_sites[0]
                old_value = assignment.value
                replacement = self._replacement(name)
                assignment.value = ast.copy_location(
                    replacement, old_value or assignment.target
                )
                continue

            if call_sites:
                call_site = call_sites[0]
                call_site.value = ast.copy_location(
                    self._replacement(name), call_site.value
                )
                continue

            if dictionary_entry_sites:
                mapping, index, old = dictionary_entry_sites[0]
                mapping.values[index] = ast.copy_location(self._replacement(name), old)
                continue

            arguments, kind, index, old = default_sites[0]
            replacement = ast.copy_location(self._replacement(name), old)
            if kind == "positional":
                arguments.defaults[index] = replacement
            else:
                arguments.kw_defaults[index] = replacement
        return tree


class _ModuleStoreCollector(ast.NodeVisitor):
    """Collect module-scope stores while excluding nested lexical scopes."""

    def __init__(self) -> None:
        self.names: set[str] = set()
        self.counts: dict[str, int] = {}
        self.value_stores: set[str] = set()

    def _record(self, name: str) -> None:
        self.names.add(name)
        self.counts[name] = self.counts.get(name, 0) + 1

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store):
            self.value_stores.add(node.id)
            self._record(node.id)
        elif isinstance(node.ctx, ast.Del):
            self._record(node.id)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        # A bare annotation does not create a runtime value binding.
        if node.value is not None:
            self.visit(node.target)
            self.visit(node.value)

    def visit_alias(self, node: ast.alias) -> None:
        self._record(node.asname or node.name.partition(".")[0])

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self._record(node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.value_stores.add(node.name)
            self._record(node.name)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name:
            self.value_stores.add(node.name)
            self._record(node.name)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.value_stores.add(node.rest)
            self._record(node.rest)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._record(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        self._visit_argument_defaults(node.args)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._record(node.name)
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for class_keyword in node.keywords:
            self.visit(class_keyword.value)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_argument_defaults(node.args)

    def _visit_argument_defaults(self, arguments: ast.arguments) -> None:
        for default in arguments.defaults:
            self.visit(default)
        for default in arguments.kw_defaults:
            if default is not None:
                self.visit(default)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self.visit(node.elt)
        self._visit_comprehension_clauses(node.generators)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self.visit(node.elt)
        self._visit_comprehension_clauses(node.generators)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self.visit(node.key)
        self.visit(node.value)
        self._visit_comprehension_clauses(node.generators)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self.visit(node.elt)
        self._visit_comprehension_clauses(node.generators)

    def _visit_comprehension_clauses(
        self, generators: list[ast.comprehension]
    ) -> None:
        for generator in generators:
            self.visit(generator.iter)
            for condition in generator.ifs:
                self.visit(condition)


class _ScopeStoreCollector(_ModuleStoreCollector):
    """Collect stores and declarations belonging to one lexical scope."""

    def __init__(self) -> None:
        super().__init__()
        self.global_names: set[str] = set()

    def visit_Global(self, node: ast.Global) -> None:
        self.global_names.update(node.names)


def _global_mutations(tree: ast.Module) -> set[str]:
    mutations: set[str] = set()

    class _NestedScopeVisitor(ast.NodeVisitor):
        def _visit_scope(
            self,
            node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
        ) -> None:
            collector = _ScopeStoreCollector()
            for statement in node.body:
                collector.visit(statement)
            mutations.update(collector.global_names.intersection(collector.names))
            for statement in node.body:
                self.visit(statement)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._visit_scope(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._visit_scope(node)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self._visit_scope(node)

    _NestedScopeVisitor().visit(tree)
    return mutations


def _argument_annotations(arguments: ast.arguments) -> list[ast.expr]:
    annotations = [
        argument.annotation
        for argument in [
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        ]
        if argument.annotation is not None
    ]
    if arguments.vararg is not None and arguments.vararg.annotation is not None:
        annotations.append(arguments.vararg.annotation)
    if arguments.kwarg is not None and arguments.kwarg.annotation is not None:
        annotations.append(arguments.kwarg.annotation)
    return annotations


class _ModuleCallCollector(ast.NodeVisitor):
    """Collect module-evaluated keyword arguments and ``**mapping`` uses."""

    def __init__(self, parameters: Mapping[str, Any]) -> None:
        self.parameters = parameters
        self.calls: list[ast.Call] = []
        self.name_loads: dict[str, int] = {}
        self.keyword_sites: dict[str, list[ast.keyword]] = {}
        self.expanded_names: dict[str, int] = {}
        self.invoked_lambdas: list[ast.Lambda] = []
        self.annotations_deferred = False

    def visit_Module(self, node: ast.Module) -> None:
        self.annotations_deferred = any(
            isinstance(statement, ast.ImportFrom)
            and statement.module == "__future__"
            and any(
                imported.name == "annotations"
                for imported in statement.names
            )
            for statement in node.body
        )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        self.calls.append(node)
        if isinstance(node.func, ast.Lambda) and not node.args and not node.keywords:
            arguments = node.func.args
            required_positional = (
                len(arguments.posonlyargs) + len(arguments.args)
                > len(arguments.defaults)
            )
            required_keyword_only = any(
                default is None for default in arguments.kw_defaults
            )
            if not required_positional and not required_keyword_only:
                self.invoked_lambdas.append(node.func)
        for call_keyword in node.keywords:
            if call_keyword.arg in self.parameters:
                self.keyword_sites.setdefault(call_keyword.arg, []).append(call_keyword)
            elif call_keyword.arg is None and isinstance(call_keyword.value, ast.Name):
                name = call_keyword.value.id
                self.expanded_names[name] = self.expanded_names.get(name, 0) + 1
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.name_loads[node.id] = self.name_loads.get(node.id, 0) + 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        self._visit_argument_defaults(node.args)
        if not self.annotations_deferred:
            for annotation in _argument_annotations(node.args):
                self.visit(annotation)
            if node.returns is not None:
                self.visit(node.returns)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for class_keyword in node.keywords:
            self.visit(class_keyword.value)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_argument_defaults(node.args)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
        if not self.annotations_deferred and isinstance(node.target, ast.Name):
            self.visit(node.annotation)

    def visit_TypeAlias(self, node: ast.AST) -> None:
        # PEP 695 type-alias values are lazily evaluated metadata, not recipes.
        return

    def _visit_argument_defaults(self, arguments: ast.arguments) -> None:
        for default in arguments.defaults:
            self.visit(default)
        for default in arguments.kw_defaults:
            if default is not None:
                self.visit(default)


def _vector(value: Any, name: str) -> tuple[float, float, float]:
    if (
        type(value) not in {list, tuple}
        or len(value) != 3
    ):
        raise RecipeAdaptationError(f"{name} must be a three-number sequence")
    result: list[float] = []
    for component in value:
        if type(component) not in {int, float}:
            raise RecipeAdaptationError(f"{name} must contain only numbers")
        try:
            finite_component = float(component)
        except OverflowError as exc:
            raise RecipeAdaptationError(
                f"{name} contains a value too large for CadQuery"
            ) from exc
        if not math.isfinite(finite_component):
            raise RecipeAdaptationError(f"{name} must contain only finite numbers")
        if type(component) is int and int(finite_component) != component:
            raise RecipeAdaptationError(
                f"{name} contains an integer that CadQuery cannot represent exactly"
            )
        normalised = 0.0 if finite_component == 0 else finite_component
        result.append(normalised)
    return result[0], result[1], result[2]


def _normalise_transforms(transforms: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"mirror", "mirrors", "rotate", "rotations", "translate", "translation"}
    if any(type(key) is not str for key in transforms):
        raise RecipeAdaptationError("transform option names must be plain strings")
    unknown_keys = sorted(set(transforms).difference(allowed))
    if unknown_keys:
        raise RecipeAdaptationError(
            "unknown transform option(s): "
            + ", ".join(str(key) for key in unknown_keys)
        )

    for singular, plural in (("mirror", "mirrors"), ("rotate", "rotations")):
        if singular in transforms and plural in transforms:
            raise RecipeAdaptationError(
                f"use either {singular!r} or {plural!r}, not both"
            )
    if "translate" in transforms and "translation" in transforms:
        raise RecipeAdaptationError("use either 'translate' or 'translation', not both")

    if "mirror" in transforms:
        mirrors: Any = (transforms["mirror"],)
    else:
        mirrors = transforms.get("mirrors", ())
    if isinstance(mirrors, (str, bytes)):
        mirrors = (mirrors,)

    if "rotate" in transforms:
        rotations: Any = (transforms["rotate"],)
    else:
        rotations = transforms.get("rotations", ())

    normalised: dict[str, Any] = {"mirrors": mirrors, "rotations": rotations}
    if "translate" in transforms:
        normalised["translation"] = transforms["translate"]
    elif "translation" in transforms:
        normalised["translation"] = transforms["translation"]
    return normalised


def _transform_expression(result_name: str, transforms: Mapping[str, Any]) -> ast.expr:
    transforms = _normalise_transforms(transforms)
    expression: ast.expr = ast.Name(id=result_name, ctx=ast.Load())

    mirrors = transforms.get("mirrors", ())
    if type(mirrors) not in {list, tuple}:
        raise RecipeAdaptationError("mirrors must be a sequence")
    if len(mirrors) > _MAX_TRANSFORM_OPERATIONS:
        raise RecipeAdaptationError("too many mirror operations")
    for mirror in mirrors:
        if not isinstance(mirror, str):
            raise RecipeAdaptationError("mirror plane must be one of XY, XZ, or YZ")
        plane = mirror.strip().upper()
        if plane not in {"XY", "XZ", "YZ"}:
            raise RecipeAdaptationError("mirror plane must be one of XY, XZ, or YZ")
        argument = _literal(plane, path="mirror")
        expression = ast.Call(
            func=ast.Attribute(value=expression, attr="mirror", ctx=ast.Load()),
            args=[argument],
            keywords=[],
        )

    rotations = transforms.get("rotations", ())
    if type(rotations) not in {list, tuple}:
        raise RecipeAdaptationError("rotations must be a sequence")
    translation = (
        _vector(transforms["translation"], "translation")
        if "translation" in transforms
        else None
    )
    translation_count = int(translation is not None and translation != (0, 0, 0))
    if (
        len(mirrors) + len(rotations) + translation_count
        > _MAX_TRANSFORM_OPERATIONS
    ):
        raise RecipeAdaptationError("too many transform operations")
    for index, rotation in enumerate(rotations):
        if (
            type(rotation) not in {list, tuple}
            or len(rotation) != 3
        ):
            raise RecipeAdaptationError(
                f"rotation {index} must be (axis_start, axis_end, angle_degrees)"
            )
        raw_start = _vector(rotation[0], f"rotation {index} axis_start")
        raw_end = _vector(rotation[1], f"rotation {index} axis_end")
        start = tuple(float(component) for component in raw_start)
        end = tuple(float(component) for component in raw_end)
        if start == end:
            raise RecipeAdaptationError(
                f"rotation {index} axis must have non-zero length"
            )
        if not all(
            math.isfinite(end_component - start_component)
            for start_component, end_component in zip(start, end, strict=True)
        ):
            raise RecipeAdaptationError(
                f"rotation {index} axis delta is outside CadQuery range"
            )
        angle = rotation[2]
        if type(angle) not in {int, float}:
            raise RecipeAdaptationError(f"rotation {index} angle must be numeric")
        if type(angle) is int:
            normalised_angle = float(angle % 360)
        else:
            if not math.isfinite(angle):
                raise RecipeAdaptationError(f"rotation {index} angle must be finite")
            normalised_angle = angle % 360.0
        if normalised_angle == 0:
            continue
        expression = ast.Call(
            func=ast.Attribute(value=expression, attr="rotate", ctx=ast.Load()),
            args=[_literal(start), _literal(end), _literal(normalised_angle)],
            keywords=[],
        )

    if translation is not None and translation != (0, 0, 0):
        expression = ast.Call(
            func=ast.Attribute(value=expression, attr="translate", ctx=ast.Load()),
            args=[_literal(translation)],
            keywords=[],
        )
    return expression


def _target_binds(target: ast.expr, name: str) -> bool:
    if isinstance(target, ast.Name):
        return target.id == name
    if isinstance(target, (ast.Tuple, ast.List)):
        return any(_target_binds(item, name) for item in target.elts)
    return False


def _contains_binding(tree: ast.AST, name: str) -> bool:
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and node.id == name
        ):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (
            node.name == name
        ):
            return True
        if isinstance(node, ast.alias) and (
            node.asname or node.name.partition(".")[0]
        ) == name:
            return True
        if isinstance(node, ast.ExceptHandler) and node.name == name:
            return True
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name == name:
            return True
        if isinstance(node, ast.MatchMapping) and node.rest == name:
            return True
        if isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names:
            return True
    return False


def _statements_may_delete(statements: Sequence[ast.stmt], name: str) -> bool:
    return any(
        (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Del)
            and node.id == name
        )
        or (isinstance(node, ast.ExceptHandler) and node.name == name)
        for statement in statements
        for node in ast.walk(statement)
    )


def _binding_after_statements(
    statements: Sequence[ast.stmt], name: str, initially_bound: bool
) -> bool:
    bound = initially_bound
    for statement in statements:
        if isinstance(statement, ast.Assign):
            if any(_target_binds(target, name) for target in statement.targets):
                bound = True
        elif isinstance(statement, ast.AnnAssign):
            if statement.value is not None and _target_binds(statement.target, name):
                bound = True
        elif isinstance(statement, ast.Expr) and isinstance(
            statement.value, ast.NamedExpr
        ):
            if _target_binds(statement.value.target, name):
                bound = True
        elif isinstance(statement, ast.Delete):
            if any(_target_binds(target, name) for target in statement.targets):
                bound = False
        elif isinstance(statement, ast.If):
            if (
                isinstance(statement.test, ast.Constant)
                and type(statement.test.value) is bool
            ):
                branch = statement.body if statement.test.value else statement.orelse
                bound = _binding_after_statements(branch, name, bound)
            else:
                body_bound = _binding_after_statements(statement.body, name, bound)
                else_bound = _binding_after_statements(statement.orelse, name, bound)
                bound = body_bound and else_bound
        elif isinstance(statement, (ast.Try, ast.TryStar)):
            normal_bound = _binding_after_statements(statement.body, name, bound)
            normal_bound = _binding_after_statements(
                statement.orelse, name, normal_bound
            )
            handler_start = bound and not _statements_may_delete(
                statement.body, name
            )
            possible_bounds = [normal_bound]
            for handler in statement.handlers:
                handler_bound = _binding_after_statements(
                    handler.body, name, handler_start
                )
                if handler.name == name:
                    handler_bound = False
                possible_bounds.append(handler_bound)
            bound = all(
                _binding_after_statements(statement.finalbody, name, path_bound)
                for path_bound in possible_bounds
            )
        elif isinstance(statement, ast.Match):
            case_bounds = [
                _binding_after_statements(case.body, name, bound)
                for case in statement.cases
            ]
            exhaustive = bool(statement.cases) and (
                isinstance(statement.cases[-1].pattern, ast.MatchAs)
                and statement.cases[-1].pattern.pattern is None
                and statement.cases[-1].pattern.name is None
                and statement.cases[-1].guard is None
            )
            if not exhaustive:
                case_bounds.append(bound)
            bound = bool(case_bounds) and all(case_bounds)
        elif isinstance(statement, (ast.With, ast.AsyncWith)):
            body_bound = _binding_after_statements(statement.body, name, bound)
            # A context manager may suppress an exception before the binding.
            bound = (
                bound
                and body_bound
                and not _statements_may_delete(statement.body, name)
            )
        elif isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
            body_bound = _binding_after_statements(statement.body, name, bound)
            else_bound = _binding_after_statements(statement.orelse, name, bound)
            bound = (
                bound
                and body_bound
                and else_bound
                and not _statements_may_delete(
                    [*statement.body, *statement.orelse], name
                )
            )
    return bound


def _has_module_value_binding(tree: ast.Module, name: str) -> bool:
    return _binding_after_statements(tree.body, name, False)


def _attribute_path(node: ast.expr) -> tuple[str, ...] | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.NamedExpr):
        current = current.value
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
        while isinstance(current, ast.NamedExpr):
            current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    parts.reverse()
    return tuple(parts)


def _assignment_alias_pairs(
    target: ast.expr, value: ast.expr
) -> list[tuple[ast.Name, ast.expr]] | None:
    """Pair statically corresponding assignment targets and evaluated values."""
    if isinstance(target, ast.Name):
        return [(target, value)]
    if not isinstance(target, (ast.Tuple, ast.List)) or not isinstance(
        value, (ast.Tuple, ast.List)
    ):
        return None
    starred_indexes = [
        index
        for index, element in enumerate(target.elts)
        if isinstance(element, ast.Starred)
    ]
    if len(starred_indexes) > 1:
        return None
    aligned: list[tuple[ast.expr, ast.expr]]
    if starred_indexes:
        starred_index = starred_indexes[0]
        trailing_count = len(target.elts) - starred_index - 1
        if len(value.elts) < len(target.elts) - 1:
            return None
        starred_target = target.elts[starred_index]
        if not isinstance(starred_target, ast.Starred):
            return None
        trailing_values = (
            value.elts[len(value.elts) - trailing_count :]
            if trailing_count
            else []
        )
        aligned = [
            *zip(
                target.elts[:starred_index],
                value.elts[:starred_index],
                strict=True,
            ),
            # A starred binding creates a new list rather than preserving any
            # single callable identity. Pair it with the original container as
            # an O(1), deliberately opaque classification source.
            (starred_target.value, value),
            *zip(
                target.elts[starred_index + 1 :],
                trailing_values,
                strict=True,
            ),
        ]
    elif len(target.elts) == len(value.elts):
        aligned = list(zip(target.elts, value.elts, strict=True))
    else:
        return None
    pairs: list[tuple[ast.Name, ast.expr]] = []
    for child_target, child_value in aligned:
        child_pairs = _assignment_alias_pairs(child_target, child_value)
        if child_pairs is None:
            return None
        pairs.extend(child_pairs)
    return pairs


def _is_cadquery_export_reference(
    value: ast.expr,
    bindings: _OutputBindings,
) -> bool:
    module_aliases, exporter_aliases, function_aliases = bindings[:3]
    if isinstance(value, ast.NamedExpr):
        return _is_cadquery_export_reference(value.value, bindings)
    if isinstance(value, ast.Name):
        return value.id in function_aliases
    path = _attribute_path(value)
    if path is None or path[-1] not in {"export", "exportShape"}:
        return False
    if len(path) == 2:
        return path[0] in exporter_aliases
    return (
        len(path) >= 3
        and path[-2] == "exporters"
        and path[0] in module_aliases
    )


def _has_conditional_output_binding(
    statement: ast.stmt, bindings: _OutputBindings
) -> bool:
    protected_names = set().union(*bindings[:4])
    stores = _ModuleStoreCollector()
    stores.visit(statement)
    if stores.names.intersection(protected_names):
        return True

    found = False

    class _ConditionalBindingVisitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            return

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            return

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            return

        def visit_Lambda(self, node: ast.Lambda) -> None:
            return

        def visit_Import(self, node: ast.Import) -> None:
            nonlocal found
            if any(
                imported.name in {"cadquery", "cadquery.exporters"}
                for imported in node.names
            ):
                found = True

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            nonlocal found
            if node.level == 0 and node.module in {
                "cadquery",
                "cadquery.exporters",
            }:
                found = True

        def _check_value(self, value: ast.expr) -> None:
            nonlocal found
            if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
                for element in value.elts:
                    self._check_value(element)
                return
            if isinstance(value, ast.Dict):
                for key in value.keys:
                    if key is not None:
                        self._check_value(key)
                for item in value.values:
                    self._check_value(item)
                return
            if isinstance(value, ast.NamedExpr):
                self._check_value(value.value)
                return
            path = _attribute_path(value)
            related_name = (
                isinstance(value, ast.Name)
                and value.id in set().union(*bindings[:4])
            )
            exporter_reference = (
                path is not None
                and len(path) >= 2
                and path[-1] == "exporters"
                and path[0] in bindings[0]
            )
            if (
                _is_cadquery_export_reference(value, bindings)
                or related_name
                or exporter_reference
            ):
                found = True

        def visit_Assign(self, node: ast.Assign) -> None:
            self._check_value(node.value)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None:
                self._check_value(node.value)
            self.generic_visit(node)

        def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
            self._check_value(node.value)
            self.generic_visit(node)

    _ConditionalBindingVisitor().visit(statement)
    return found


def _cadquery_export_bindings(
    tree: ast.Module,
) -> _OutputBindings:
    module_aliases: set[str] = set()
    exporter_aliases: set[str] = set()
    function_aliases: set[str] = set()
    show_aliases: set[str] = {"show_object"}
    historical_export_calls: set[int] = set()
    historical_show_calls: set[int] = set()
    global_mutations = _global_mutations(tree)

    def discard(names: set[str]) -> None:
        module_aliases.difference_update(names)
        exporter_aliases.difference_update(names)
        function_aliases.difference_update(names)
        show_aliases.difference_update(names)

    def reference_names(value: ast.expr) -> set[str]:
        if isinstance(value, ast.Name):
            return {value.id}
        path = _attribute_path(value)
        return {path[0]} if path is not None else set()

    def check_binding_limit() -> None:
        if (
            len(
                set().union(
                    module_aliases,
                    exporter_aliases,
                    function_aliases,
                    show_aliases,
                )
            )
            > _MAX_OUTPUT_BINDINGS
        ):
            raise RecipeAdaptationError(
                "recipe defines too many output-related aliases"
            )

    def classify_alias(value: ast.expr) -> str | None:
        effective_value = value
        while isinstance(effective_value, ast.NamedExpr):
            effective_value = effective_value.value
        source_module = (
            isinstance(effective_value, ast.Name)
            and effective_value.id in module_aliases
        )
        value_path = _attribute_path(effective_value)
        source_exporter = (
            isinstance(effective_value, ast.Name)
            and effective_value.id in exporter_aliases
        ) or (
            value_path is not None
            and len(value_path) >= 2
            and value_path[-1] == "exporters"
            and value_path[0] in module_aliases
        )
        current_bindings: _OutputBindings = (
            module_aliases,
            exporter_aliases,
            function_aliases,
            show_aliases,
            historical_export_calls,
            historical_show_calls,
        )
        is_export_alias = _is_cadquery_export_reference(
            effective_value, current_bindings
        )
        is_show_alias = (
            isinstance(effective_value, ast.Name)
            and effective_value.id in show_aliases
        )
        if (is_export_alias or is_show_alias) and reference_names(
            effective_value
        ).intersection(global_mutations):
            raise RecipeAdaptationError(
                "cannot safely snapshot a globally mutable output binding"
            )
        if source_module:
            return "module"
        if source_exporter:
            return "exporter"
        if is_export_alias:
            return "function"
        if is_show_alias:
            return "show"
        return None

    def apply_alias(target: ast.Name, classification: str | None) -> None:
        discard({target.id})
        if classification == "module":
            module_aliases.add(target.id)
        elif classification == "exporter":
            exporter_aliases.add(target.id)
        elif classification == "function":
            function_aliases.add(target.id)
        elif classification == "show":
            show_aliases.add(target.id)
        check_binding_limit()

    def bind_named_expressions(value: ast.expr) -> None:
        class _NamedExpressionBinder(ast.NodeVisitor):
            def __init__(self) -> None:
                self.conditional_depth = 0

            def _visit_conditionally(self, values: Sequence[ast.AST]) -> None:
                self.conditional_depth += 1
                for conditional_value in values:
                    self.visit(conditional_value)
                self.conditional_depth -= 1

            def _visit_compound_expression(self, node: ast.AST) -> None:
                self.conditional_depth += 1
                self.generic_visit(node)
                self.conditional_depth -= 1

            def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
                self.visit(node.value)
                if isinstance(node.target, ast.Name):
                    protected_names = set().union(
                        module_aliases,
                        exporter_aliases,
                        function_aliases,
                        show_aliases,
                    )
                    classification = classify_alias(node.value)
                    related = (
                        node.target.id in protected_names
                        or classification is not None
                    )
                    if self.conditional_depth and related:
                        raise RecipeAdaptationError(
                            "cannot safely resolve a conditional output binding"
                        )
                    apply_alias(node.target, classification)

            def visit_BoolOp(self, node: ast.BoolOp) -> None:
                if not node.values:
                    return
                self.visit(node.values[0])
                self._visit_conditionally(node.values[1:])

            def visit_IfExp(self, node: ast.IfExp) -> None:
                self.visit(node.test)
                self._visit_conditionally([node.body, node.orelse])

            def visit_Compare(self, node: ast.Compare) -> None:
                self.visit(node.left)
                if node.comparators:
                    self.visit(node.comparators[0])
                    self._visit_conditionally(node.comparators[1:])

            def visit_ListComp(self, node: ast.ListComp) -> None:
                self._visit_compound_expression(node)

            def visit_SetComp(self, node: ast.SetComp) -> None:
                self._visit_compound_expression(node)

            def visit_DictComp(self, node: ast.DictComp) -> None:
                self._visit_compound_expression(node)

            def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
                self._visit_compound_expression(node)

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                return

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                return

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                return

            def visit_Lambda(self, node: ast.Lambda) -> None:
                for default in node.args.defaults:
                    self.visit(default)
                for default in node.args.kw_defaults:
                    if default is not None:
                        self.visit(default)

        _NamedExpressionBinder().visit(value)

    check_binding_limit()
    for statement in tree.body:
        current_bindings: _OutputBindings = (
            module_aliases,
            exporter_aliases,
            function_aliases,
            show_aliases,
            historical_export_calls,
            historical_show_calls,
        )
        if isinstance(
            statement,
            (
                ast.If,
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.With,
                ast.AsyncWith,
                ast.Try,
                ast.TryStar,
                ast.Match,
            ),
        ) and _has_conditional_output_binding(statement, current_bindings):
            raise RecipeAdaptationError(
                "cannot safely resolve a conditional output binding"
            )
        call_collector = _ModuleCallCollector({})
        call_collector.visit(statement)
        for call in call_collector.calls:
            is_export_call = _is_cadquery_export_reference(
                call.func, current_bindings
            )
            is_show_call = (
                isinstance(call.func, ast.Name)
                and call.func.id in show_aliases
            )
            if (is_export_call or is_show_call) and reference_names(
                call.func
            ).intersection(global_mutations):
                raise RecipeAdaptationError(
                    "cannot safely resolve a globally mutable output call"
                )
            if is_export_call:
                historical_export_calls.add(id(call))
            if is_show_call:
                historical_show_calls.add(id(call))
        if isinstance(statement, ast.Import):
            for imported in statement.names:
                binding = imported.asname or imported.name.partition(".")[0]
                discard({binding})
                if imported.name == "cadquery":
                    module_aliases.add(binding)
                elif imported.name == "cadquery.exporters" and imported.asname:
                    exporter_aliases.add(binding)
                elif imported.name == "cadquery.exporters":
                    module_aliases.add("cadquery")
        elif isinstance(statement, ast.ImportFrom):
            if any(imported.name == "*" for imported in statement.names):
                module_aliases.clear()
                exporter_aliases.clear()
                function_aliases.clear()
                show_aliases.clear()
                if statement.level == 0 and statement.module == "cadquery":
                    exporter_aliases.add("exporters")
                    show_aliases.add("show_object")
                elif (
                    statement.level == 0
                    and statement.module == "cadquery.exporters"
                ):
                    function_aliases.update({"export", "exportShape"})
                    show_aliases.add("show_object")
                check_binding_limit()
                continue
            if statement.level == 0 and statement.module == "cadquery":
                for imported in statement.names:
                    binding = imported.asname or imported.name
                    discard({binding})
                    if imported.name == "exporters":
                        exporter_aliases.add(binding)
            elif (
                statement.level == 0
                and statement.module == "cadquery.exporters"
            ):
                for imported in statement.names:
                    binding = imported.asname or imported.name
                    discard({binding})
                    if imported.name in {"export", "exportShape"}:
                        function_aliases.add(binding)
            else:
                collector = _ModuleStoreCollector()
                collector.visit(statement)
                discard(collector.names)
        elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in statement.decorator_list:
                bind_named_expressions(decorator)
            for default in statement.args.defaults:
                bind_named_expressions(default)
            for default in statement.args.kw_defaults:
                if default is not None:
                    bind_named_expressions(default)
            discard({statement.name})
        elif isinstance(statement, ast.ClassDef):
            for decorator in statement.decorator_list:
                bind_named_expressions(decorator)
            for base in statement.bases:
                bind_named_expressions(base)
            for class_keyword in statement.keywords:
                bind_named_expressions(class_keyword.value)
            discard({statement.name})
        elif isinstance(statement, ast.Assign):
            bind_named_expressions(statement.value)
            classifications: dict[int, str | None] = {}
            assignment_pairs: list[
                list[tuple[ast.Name, ast.expr]] | None
            ] = [
                _assignment_alias_pairs(target, statement.value)
                for target in statement.targets
            ]
            for pairs in assignment_pairs:
                if pairs is None:
                    continue
                for _, paired_value in pairs:
                    value_id = id(paired_value)
                    if value_id not in classifications:
                        classifications[value_id] = classify_alias(paired_value)
            for target, pairs in zip(
                statement.targets, assignment_pairs, strict=True
            ):
                if pairs is None:
                    collector = _ModuleStoreCollector()
                    collector.visit(target)
                    discard(collector.names)
                    continue
                for paired_target, paired_value in pairs:
                    apply_alias(
                        paired_target, classifications[id(paired_value)]
                    )
        elif (
            isinstance(statement, ast.AnnAssign)
            and statement.value is not None
            and isinstance(statement.target, ast.Name)
        ):
            bind_named_expressions(statement.value)
            apply_alias(statement.target, classify_alias(statement.value))
        elif isinstance(statement, ast.Expr):
            bind_named_expressions(statement.value)
        else:
            collector = _ModuleStoreCollector()
            collector.visit(statement)
            discard(collector.names)
        check_binding_limit()

    mutable_outputs = global_mutations.intersection(
        module_aliases
        | exporter_aliases
        | function_aliases
        | show_aliases
    )
    if mutable_outputs:
        raise RecipeAdaptationError(
            "cannot safely resolve mutable output binding(s): "
            + ", ".join(sorted(mutable_outputs))
        )
    return (
        module_aliases,
        exporter_aliases,
        function_aliases,
        show_aliases,
        historical_export_calls,
        historical_show_calls,
    )


def _is_cadquery_export(
    call: ast.Call,
    bindings: _OutputBindings,
) -> bool:
    return id(call) in bindings[4] or _is_cadquery_export_reference(
        call.func, bindings
    )


def _protected_output_names(
    tree: ast.Module, bindings: _OutputBindings
) -> set[str]:
    names = set().union(*bindings[:4])
    historical_call_ids = bindings[4].union(bindings[5])
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) not in historical_call_ids:
            continue
        path = _attribute_path(node.func)
        if path is not None:
            names.add(path[0])
    return names


def _is_result_show(
    call: ast.Call,
    result_name: str,
    show_aliases: set[str],
    historical_show_calls: set[int],
) -> bool:
    if id(call) not in historical_show_calls and (
        not isinstance(call.func, ast.Name) or call.func.id not in show_aliases
    ):
        return False
    if call.args:
        return isinstance(call.args[0], ast.Name) and call.args[0].id == result_name
    for call_keyword in call.keywords:
        if call_keyword.arg in {"obj", "shape"}:
            return (
                isinstance(call_keyword.value, ast.Name)
                and call_keyword.value.id == result_name
            )
    return False


def _has_nested_output_alias_call(
    tree: ast.Module,
    bindings: _OutputBindings,
) -> bool:
    annotations_deferred = any(
        isinstance(statement, ast.ImportFrom)
        and statement.module == "__future__"
        and any(
            imported.name == "annotations" for imported in statement.names
        )
        for statement in tree.body
    )
    callable_nodes = {
        id(node): node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
    }
    ambiguous_decorated_callables = {
        id(node)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.decorator_list
    }
    class_method_ids: dict[int, dict[str, frozenset[int]]] = {}
    class_ambiguous_attributes: dict[int, set[str]] = {}
    method_binding_offsets: dict[int, frozenset[int]] = {}
    ambiguous_decorated_methods: set[int] = set()
    dynamically_decorated_classes: set[int] = set()
    safe_builtin_calls = frozenset(
        {
            "abs",
            "all",
            "any",
            "bool",
            "dict",
            "enumerate",
            "float",
            "int",
            "iter",
            "len",
            "list",
            "max",
            "min",
            "print",
            "range",
            "round",
            "set",
            "sorted",
            "str",
            "sum",
            "next",
            "tuple",
            "zip",
        }
    )
    shadowed_safe_builtin_calls = {
        name
        for name in safe_builtin_calls
        if _contains_binding(tree, name)
        or any(
            isinstance(node, ast.arg) and node.arg == name
            for node in ast.walk(tree)
        )
    }
    shadowed_descriptors = {
        name
        for name in ("staticmethod", "classmethod")
        if _contains_binding(tree, name)
        or any(
            isinstance(node, ast.arg) and node.arg == name
            for node in ast.walk(tree)
        )
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        if node.decorator_list or any(
            class_keyword.arg == "metaclass" for class_keyword in node.keywords
        ):
            dynamically_decorated_classes.add(id(node))
        methods: dict[str, frozenset[int]] = {}
        ambiguous: set[str] = set()
        for statement in node.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods[statement.name] = frozenset({id(statement)})
                ambiguous.discard(statement.name)
                if not statement.decorator_list:
                    method_binding_offsets[id(statement)] = frozenset()
                elif (
                    len(statement.decorator_list) == 1
                    and isinstance(statement.decorator_list[0], ast.Name)
                    and statement.decorator_list[0].id
                    in {"staticmethod", "classmethod"}
                    and statement.decorator_list[0].id
                    not in shadowed_descriptors
                ):
                    method_binding_offsets[id(statement)] = frozenset(
                        {
                            0
                            if statement.decorator_list[0].id
                            == "staticmethod"
                            else 1
                        }
                    )
                    ambiguous_decorated_callables.discard(id(statement))
                else:
                    ambiguous_decorated_methods.add(id(statement))
                continue
            pairs: list[tuple[ast.Name, ast.expr]] | None = None
            if isinstance(statement, ast.Assign):
                pairs = []
                for target in statement.targets:
                    target_pairs = _assignment_alias_pairs(
                        target, statement.value
                    )
                    if target_pairs is None:
                        pairs = None
                        break
                    pairs.extend(target_pairs)
            elif (
                isinstance(statement, ast.AnnAssign)
                and statement.value is not None
            ):
                pairs = _assignment_alias_pairs(
                    statement.target, statement.value
                )
            if pairs is not None:
                classifications = {
                    id(value): methods.get(value.id, frozenset())
                    if isinstance(value, ast.Name)
                    else frozenset()
                    for _, value in pairs
                }
                for target, value in pairs:
                    targets = classifications[id(value)]
                    if targets:
                        methods[target.id] = targets
                        ambiguous.discard(target.id)
                    else:
                        methods.pop(target.id, None)
                        ambiguous.add(target.id)
                continue
            stores = _ModuleStoreCollector()
            stores.visit(statement)
            for name in stores.names:
                methods.pop(name, None)
                ambiguous.add(name)
        class_method_ids[id(node)] = methods
        class_ambiguous_attributes[id(node)] = ambiguous
    invocation_cache: dict[int, frozenset[str]] = {}
    direct_call_name_cache: dict[int, frozenset[str]] = {}
    parameter_name_cache: dict[int, frozenset[str]] = {}
    positional_parameter_cache: dict[int, tuple[tuple[str, ...], str | None]] = {}
    receiver_dispatch_cache: dict[int, bool] = {}
    external_runtime_bindings: dict[
        int, tuple[set[str], set[str], set[str], set[str], set[str]]
    ] = {}
    external_calls: dict[
        int,
        list[tuple[ast.Call, frozenset[int], frozenset[str], int]],
    ] = {}
    external_callable_bindings: dict[
        int, dict[str, frozenset[int]]
    ] = {}
    external_bound_callable_bindings: dict[
        int, dict[str, frozenset[int]]
    ] = {}
    callable_default_bindings: dict[
        int,
        dict[
            str,
            tuple[
                bool,
                bool,
                bool,
                bool,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int],
            ],
        ],
    ] = {}
    unmodeled_sensitive_defaults: set[tuple[int, str]] = set()
    class_base_ids: dict[int, frozenset[int]] = {}
    class_has_unresolved_base: set[int] = set()
    method_resolution_cache: dict[
        tuple[int, str], tuple[int, frozenset[int]]
    ] = {}
    class_ancestry_cache: dict[int, int] = {}
    class_resolution_revision = [0]
    escape_safety_cache: dict[tuple[object, ...], bool] = {}
    escape_safety_context_counts: dict[int, int] = {}
    escape_dependency_revision = [0]
    on_demand_in_progress: set[int] = set()
    on_demand_cache: dict[tuple[object, ...], bool] = {}
    on_demand_context_counts: dict[int, int] = {}

    def callable_parameter_names(node: ast.AST) -> frozenset[str]:
        cached = parameter_name_cache.get(id(node))
        if cached is not None:
            return cached
        if not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            return frozenset()
        names = {
            argument.arg
            for argument in [
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            ]
        }
        if node.args.vararg is not None:
            names.add(node.args.vararg.arg)
        if node.args.kwarg is not None:
            names.add(node.args.kwarg.arg)
        result = frozenset(names)
        parameter_name_cache[id(node)] = result
        return result

    def invoked_parameters(node: ast.AST) -> frozenset[str]:
        cached = invocation_cache.get(id(node))
        if cached is not None:
            return cached
        original_parameters = callable_parameter_names(node)
        aliases: dict[str, frozenset[str]] = {
            name: frozenset({name}) for name in original_parameters
        }
        invoked: set[str] = set()

        class _ParameterInvocationCollector(ast.NodeVisitor):
            def __init__(self) -> None:
                self.compound_depth = 0

            def _visit_compound(self, compound_node: ast.AST) -> None:
                self.compound_depth += 1
                self.generic_visit(compound_node)
                self.compound_depth -= 1

            def _apply(self, target: ast.expr, value: ast.expr) -> None:
                pairs = _assignment_alias_pairs(target, value)
                if pairs is None:
                    return
                classifications = {
                    id(paired_value): aliases.get(
                        paired_value.id, frozenset()
                    )
                    if isinstance(paired_value, ast.Name)
                    else frozenset()
                    for _, paired_value in pairs
                }
                for paired_target, paired_value in pairs:
                    source = classifications[id(paired_value)]
                    if self.compound_depth:
                        source = source.union(
                            aliases.get(paired_target.id, frozenset())
                        )
                    if len(source) > 16:
                        raise RecipeAdaptationError(
                            "too many ambiguous callable parameter flows"
                        )
                    if source:
                        aliases[paired_target.id] = source
                    else:
                        aliases.pop(paired_target.id, None)

            def _shadow(self, name: str) -> None:
                if not self.compound_depth:
                    aliases.pop(name, None)

            def visit_Call(self, node: ast.Call) -> None:
                if isinstance(node.func, ast.Name):
                    invoked.update(aliases.get(node.func.id, frozenset()))
                self.generic_visit(node)

            def visit_Assign(self, node: ast.Assign) -> None:
                self.visit(node.value)
                for target in node.targets:
                    self._apply(target, node.value)

            def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
                if node.value is not None:
                    self.visit(node.value)
                    self._apply(node.target, node.value)

            def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
                self.visit(node.value)
                self._apply(node.target, node.value)

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                for decorator in node.decorator_list:
                    self.visit(decorator)
                for default in node.args.defaults:
                    self.visit(default)
                for default in node.args.kw_defaults:
                    if default is not None:
                        self.visit(default)
                self._shadow(node.name)

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                self.visit_FunctionDef(node)

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                for decorator in node.decorator_list:
                    self.visit(decorator)
                for base in node.bases:
                    self.visit(base)
                for class_keyword in node.keywords:
                    self.visit(class_keyword.value)
                self._shadow(node.name)

            def visit_Lambda(self, node: ast.Lambda) -> None:
                for default in node.args.defaults:
                    self.visit(default)
                for default in node.args.kw_defaults:
                    if default is not None:
                        self.visit(default)

            def visit_Import(self, node: ast.Import) -> None:
                for imported in node.names:
                    self._shadow(
                        imported.asname or imported.name.partition(".")[0]
                    )

            def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
                for imported in node.names:
                    if imported.name != "*":
                        self._shadow(imported.asname or imported.name)

            def visit_If(self, node: ast.If) -> None:
                self._visit_compound(node)

            def visit_For(self, node: ast.For) -> None:
                self._visit_compound(node)

            def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
                self._visit_compound(node)

            def visit_While(self, node: ast.While) -> None:
                self._visit_compound(node)

            def visit_With(self, node: ast.With) -> None:
                self._visit_compound(node)

            def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
                self._visit_compound(node)

            def visit_Try(self, node: ast.Try) -> None:
                self._visit_compound(node)

            def visit_TryStar(self, node: ast.TryStar) -> None:
                self._visit_compound(node)

            def visit_Match(self, node: ast.Match) -> None:
                self._visit_compound(node)

        collector = _ParameterInvocationCollector()
        if isinstance(node, ast.Lambda):
            collector.visit(node.body)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for statement in node.body:
                collector.visit(statement)
        result = frozenset(invoked)
        invocation_cache[id(node)] = result
        return result

    def directly_called_names(node: ast.AST) -> frozenset[str]:
        cached = direct_call_name_cache.get(id(node))
        if cached is not None:
            return cached
        names: set[str] = set()

        class _DirectCallCollector(ast.NodeVisitor):
            def visit_Call(self, call: ast.Call) -> None:
                if isinstance(call.func, ast.Name):
                    names.add(call.func.id)
                elif isinstance(call.func, ast.Attribute) and isinstance(
                    call.func.value, ast.Name
                ):
                    names.add(call.func.value.id)
                self.generic_visit(call)

            def visit_FunctionDef(self, child: ast.FunctionDef) -> None:
                for decorator in child.decorator_list:
                    self.visit(decorator)
                for default in child.args.defaults:
                    self.visit(default)
                for default in child.args.kw_defaults:
                    if default is not None:
                        self.visit(default)

            def visit_AsyncFunctionDef(
                self, child: ast.AsyncFunctionDef
            ) -> None:
                self.visit_FunctionDef(child)

            def visit_ClassDef(self, child: ast.ClassDef) -> None:
                for decorator in child.decorator_list:
                    self.visit(decorator)
                for base in child.bases:
                    self.visit(base)
                for class_keyword in child.keywords:
                    self.visit(class_keyword.value)

            def visit_Lambda(self, child: ast.Lambda) -> None:
                for default in child.args.defaults:
                    self.visit(default)
                for default in child.args.kw_defaults:
                    if default is not None:
                        self.visit(default)

        collector = _DirectCallCollector()
        if isinstance(node, ast.Lambda):
            collector.visit(node.body)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for statement in node.body:
                collector.visit(statement)
        result = frozenset(names)
        direct_call_name_cache[id(node)] = result
        return result

    def parameter_name_for_position(
        node: ast.AST, position: int, *, implicit: int = 0
    ) -> str | None:
        if not isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        ):
            return None
        cached = positional_parameter_cache.get(id(node))
        if cached is None:
            cached = (
                tuple(
                    argument.arg
                    for argument in [*node.args.posonlyargs, *node.args.args]
                ),
                node.args.vararg.arg if node.args.vararg is not None else None,
            )
            positional_parameter_cache[id(node)] = cached
        positional, vararg = cached
        adjusted = position + implicit
        if adjusted < len(positional):
            return positional[adjusted]
        if vararg is not None:
            return vararg
        return None

    def call_supplies_parameter(
        node: ast.AST,
        call: ast.Call,
        parameter_name: str,
        *,
        implicit: int,
    ) -> bool:
        if any(
            keyword.arg == parameter_name for keyword in call.keywords
        ):
            return True
        for position, argument in enumerate(call.args):
            if isinstance(argument, ast.Starred):
                continue
            if (
                parameter_name_for_position(
                    node, position, implicit=implicit
                )
                == parameter_name
            ):
                return True
        return False

    def uses_implicit_receiver_dispatch(node: ast.AST) -> bool:
        cached = receiver_dispatch_cache.get(id(node))
        if cached is not None:
            return cached
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return False
        positional = [*node.args.posonlyargs, *node.args.args]
        if not positional:
            receiver_dispatch_cache[id(node)] = False
            return False
        receiver_name = positional[0].arg
        found = False
        for body_node in node.body:
            for descendant in ast.walk(body_node):
                if (
                    isinstance(descendant, ast.Name)
                    and isinstance(descendant.ctx, ast.Load)
                    and descendant.id == receiver_name
                ) or (
                    isinstance(descendant, ast.Call)
                    and isinstance(descendant.func, ast.Name)
                    and descendant.func.id == "super"
                ):
                    found = True
                    break
            if found:
                break
        receiver_dispatch_cache[id(node)] = found
        return found

    def analyse_scope(
        nodes: Sequence[ast.AST],
        inherited_bindings: _OutputBindings,
        inherited_output_aliases: set[str],
        inherited_callable_aliases: Mapping[str, frozenset[int]],
        inherited_bound_callable_aliases: Mapping[str, frozenset[int]],
        inherited_class_aliases: Mapping[str, frozenset[int]],
        inherited_instance_aliases: Mapping[str, frozenset[int]],
        *,
        check_direct_calls: bool,
        implicit_return: bool = False,
        annotations_are_evaluated: bool = False,
    ) -> bool:
        module_aliases = set(inherited_bindings[0])
        exporter_aliases = set(inherited_bindings[1])
        function_aliases = set(inherited_bindings[2])
        show_aliases = set(inherited_bindings[3])
        class_aliases = {
            name: frozenset(targets)
            for name, targets in inherited_class_aliases.items()
        }
        instance_aliases = {
            name: frozenset(targets)
            for name, targets in inherited_instance_aliases.items()
        }
        direct_call_ids = {
            id(node.value)
            for node in nodes
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        }
        events: list[tuple[str, ast.AST, bool]] = []
        default_owners: dict[int, tuple[int, str]] = {}
        call_part_owners: dict[int, tuple[int, str, int]] = {}
        namedexpr_composite_owners: dict[
            int, list[tuple[str, int, str | None]]
        ] = {}
        composite_owner_load_positions: dict[
            tuple[str, int, str | None],
            dict[str, tuple[int, int]],
        ] = {}
        unsafe_composite_owners: set[tuple[str, int, str | None]] = set()
        composite_walk_nodes = [0]
        child_scopes: list[
            tuple[
                ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda,
                list[tuple[str, ast.expr]],
                set[str],
            ]
        ] = []

        class _ScopeCollector(ast.NodeVisitor):
            def __init__(self) -> None:
                self.compound_depth = 0
                self.global_names: set[str] = set()
                self.nonlocal_names: set[str] = set()

            def _visit_compound(self, node: ast.AST) -> None:
                self.compound_depth += 1
                self.generic_visit(node)
                self.compound_depth -= 1

            def _outer_expressions(self, expressions: Sequence[ast.AST]) -> None:
                for expression in expressions:
                    self.visit(expression)

            def _visit_conditionally(
                self, expressions: Sequence[ast.AST]
            ) -> None:
                self.compound_depth += 1
                for expression in expressions:
                    self.visit(expression)
                self.compound_depth -= 1

            def _visit_compound_expression(self, node: ast.AST) -> None:
                self.compound_depth += 1
                self.generic_visit(node)
                self.compound_depth -= 1

            @staticmethod
            def _record_composite_rebindings(
                expression: ast.expr,
                owner: tuple[str, int, str | None],
            ) -> None:
                if isinstance(expression, ast.NamedExpr):
                    return
                load_positions: dict[str, list[tuple[int, int]]] = {}

                class _ImmediateExpressionVisitor(ast.NodeVisitor):
                    def visit(self, node: ast.AST) -> None:
                        composite_walk_nodes[0] += 1
                        if composite_walk_nodes[0] > _MAX_SOURCE_NODES:
                            raise RecipeAdaptationError(
                                "composite expression analysis is too complex"
                            )
                        super().visit(node)

                    def visit_Lambda(self, node: ast.Lambda) -> None:
                        for default in node.args.defaults:
                            self.visit(default)
                        for default in node.args.kw_defaults:
                            if default is not None:
                                self.visit(default)

                    def visit_GeneratorExp(
                        self, node: ast.GeneratorExp
                    ) -> None:
                        if node.generators:
                            self.visit(node.generators[0].iter)

                    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
                        namedexpr_composite_owners.setdefault(
                            id(node), []
                        ).append(owner)
                        self.generic_visit(node)

                    def visit_Name(self, node: ast.Name) -> None:
                        if isinstance(node.ctx, ast.Load):
                            load_positions.setdefault(node.id, []).append(
                                (
                                    getattr(node, "lineno", -1),
                                    getattr(node, "col_offset", -1),
                                )
                            )

                _ImmediateExpressionVisitor().visit(expression)
                composite_owner_load_positions[owner] = {
                    name: min(positions)
                    for name, positions in load_positions.items()
                }

            @staticmethod
            def _argument_data(
                arguments: ast.arguments,
            ) -> tuple[list[tuple[str, ast.expr]], set[str]]:
                positional = [*arguments.posonlyargs, *arguments.args]
                offset = len(positional) - len(arguments.defaults)
                defaults = [
                    (positional[offset + index].arg, default)
                    for index, default in enumerate(arguments.defaults)
                ]
                defaults.extend(
                    (argument.arg, default)
                    for argument, default in zip(
                        arguments.kwonlyargs,
                        arguments.kw_defaults,
                        strict=True,
                    )
                    if default is not None
                )
                names = {
                    argument.arg
                    for argument in [
                        *arguments.posonlyargs,
                        *arguments.args,
                        *arguments.kwonlyargs,
                    ]
                }
                if arguments.vararg is not None:
                    names.add(arguments.vararg.arg)
                if arguments.kwarg is not None:
                    names.add(arguments.kwarg.arg)
                return defaults, names

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                defaults, names = self._argument_data(node.args)
                self._outer_expressions(node.decorator_list)
                for parameter_name, default in defaults:
                    self._record_composite_rebindings(
                        default,
                        ("default", id(node), parameter_name),
                    )
                    self._outer_expressions([default])
                    default_owners[id(default)] = (
                        id(node),
                        parameter_name,
                    )
                    events.append(
                        ("default", default, self.compound_depth > 0)
                    )
                if not annotations_deferred:
                    annotations = _argument_annotations(node.args)
                    if node.returns is not None:
                        annotations.append(node.returns)
                    self._outer_expressions(annotations)
                child_scopes.append((node, defaults, names))
                events.append(("definition", node, self.compound_depth > 0))

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
                defaults, names = self._argument_data(node.args)
                self._outer_expressions(node.decorator_list)
                for parameter_name, default in defaults:
                    self._record_composite_rebindings(
                        default,
                        ("default", id(node), parameter_name),
                    )
                    self._outer_expressions([default])
                    default_owners[id(default)] = (
                        id(node),
                        parameter_name,
                    )
                    events.append(
                        ("default", default, self.compound_depth > 0)
                    )
                if not annotations_deferred:
                    annotations = _argument_annotations(node.args)
                    if node.returns is not None:
                        annotations.append(node.returns)
                    self._outer_expressions(annotations)
                child_scopes.append((node, defaults, names))
                events.append(("definition", node, self.compound_depth > 0))

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                self._outer_expressions(
                    [
                        *node.decorator_list,
                        *node.bases,
                        *(class_keyword.value for class_keyword in node.keywords),
                    ]
                )
                child_scopes.append((node, [], set()))
                events.append(("definition", node, self.compound_depth > 0))

            def visit_Lambda(self, node: ast.Lambda) -> None:
                defaults, names = self._argument_data(node.args)
                for parameter_name, default in defaults:
                    self._record_composite_rebindings(
                        default,
                        ("default", id(node), parameter_name),
                    )
                    self._outer_expressions([default])
                    default_owners[id(default)] = (
                        id(node),
                        parameter_name,
                    )
                    events.append(
                        ("default", default, self.compound_depth > 0)
                    )
                child_scopes.append((node, defaults, names))
                events.append(("lambda", node, self.compound_depth > 0))

            def visit_If(self, node: ast.If) -> None:
                self._visit_compound(node)

            def visit_For(self, node: ast.For) -> None:
                events.append(("iterable_capture", node.iter, True))
                self.visit(node.iter)
                events.append(("iterable", node.iter, True))
                self.compound_depth += 1
                self.visit(node.target)
                for statement in [*node.body, *node.orelse]:
                    self.visit(statement)
                self.compound_depth -= 1

            def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
                events.append(("iterable_capture", node.iter, True))
                self.visit(node.iter)
                events.append(("async_iterable", node.iter, True))
                self.compound_depth += 1
                self.visit(node.target)
                for statement in [*node.body, *node.orelse]:
                    self.visit(statement)
                self.compound_depth -= 1

            def visit_While(self, node: ast.While) -> None:
                self._visit_compound(node)

            def visit_With(self, node: ast.With) -> None:
                for item in node.items:
                    events.append(("with_capture", item.context_expr, True))
                    self.visit(item.context_expr)
                    events.append(("with", item.context_expr, True))
                    if item.optional_vars is not None:
                        self.visit(item.optional_vars)
                self.compound_depth += 1
                for statement in node.body:
                    self.visit(statement)
                self.compound_depth -= 1

            def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
                for item in node.items:
                    events.append(("with_capture", item.context_expr, True))
                    self.visit(item.context_expr)
                    events.append(("async_with", item.context_expr, True))
                    if item.optional_vars is not None:
                        self.visit(item.optional_vars)
                self.compound_depth += 1
                for statement in node.body:
                    self.visit(statement)
                self.compound_depth -= 1

            def visit_Try(self, node: ast.Try) -> None:
                self._visit_compound(node)

            def visit_TryStar(self, node: ast.TryStar) -> None:
                self._visit_compound(node)

            def visit_Match(self, node: ast.Match) -> None:
                events.append(("match_subject", node.subject, True))
                self.visit(node.subject)
                self.compound_depth += 1
                for case in node.cases:
                    self.visit(case)
                self.compound_depth -= 1

            def visit_BoolOp(self, node: ast.BoolOp) -> None:
                if not node.values:
                    return
                self.visit(node.values[0])
                self._visit_conditionally(node.values[1:])

            def visit_IfExp(self, node: ast.IfExp) -> None:
                self.visit(node.test)
                self._visit_conditionally([node.body, node.orelse])

            def visit_Compare(self, node: ast.Compare) -> None:
                self.visit(node.left)
                if node.comparators:
                    self.visit(node.comparators[0])
                    self._visit_conditionally(node.comparators[1:])

            def visit_ListComp(self, node: ast.ListComp) -> None:
                self._visit_comprehension(node, [node.elt])

            def visit_SetComp(self, node: ast.SetComp) -> None:
                self._visit_comprehension(node, [node.elt])

            def visit_DictComp(self, node: ast.DictComp) -> None:
                self._visit_comprehension(node, [node.key, node.value])

            def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
                self._visit_comprehension(node, [node.elt])

            def _visit_comprehension(
                self,
                node: ast.ListComp
                | ast.SetComp
                | ast.DictComp
                | ast.GeneratorExp,
                results: Sequence[ast.expr],
            ) -> None:
                self.compound_depth += 1
                for generator in node.generators:
                    events.append(("iterable_capture", generator.iter, True))
                    self.visit(generator.iter)
                    events.append(("iterable", generator.iter, True))
                    self.visit(generator.target)
                    for condition in generator.ifs:
                        self.visit(condition)
                for result in results:
                    self.visit(result)
                self.compound_depth -= 1

            def visit_Import(self, node: ast.Import) -> None:
                events.append(("import", node, self.compound_depth > 0))

            def visit_Global(self, node: ast.Global) -> None:
                self.global_names.update(node.names)

            def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
                self.nonlocal_names.update(node.names)

            def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
                events.append(("importfrom", node, self.compound_depth > 0))

            def visit_Assign(self, node: ast.Assign) -> None:
                self._record_composite_rebindings(
                    node.value, ("assign", id(node), None)
                )
                self.visit(node.value)
                events.append(("assign", node, self.compound_depth > 0))

            def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
                if node.value is not None:
                    self._record_composite_rebindings(
                        node.value, ("assign", id(node), None)
                    )
                    self.visit(node.value)
                if node.value is not None:
                    events.append(("annassign", node, self.compound_depth > 0))
                if (
                    annotations_are_evaluated
                    and not annotations_deferred
                    and isinstance(node.target, ast.Name)
                ):
                    self.visit(node.annotation)

            def visit_AugAssign(self, node: ast.AugAssign) -> None:
                self.visit(node.target)
                events.append(
                    ("augassign_target", node.target, self.compound_depth > 0)
                )
                self.visit(node.value)
                events.append(("augassign", node, self.compound_depth > 0))

            def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
                if node.type is not None:
                    self.visit(node.type)
                if node.name is not None:
                    events.append(("except_bind", node, True))
                self.compound_depth += 1
                for statement in node.body:
                    self.visit(statement)
                self.compound_depth -= 1
                if node.name is not None:
                    events.append(("except_unbind", node, True))

            def visit_Return(self, node: ast.Return) -> None:
                if node.value is not None:
                    self._record_composite_rebindings(
                        node.value, ("return", id(node), None)
                    )
                    self.visit(node.value)
                    events.append(("return", node, self.compound_depth > 0))

            def visit_Yield(self, node: ast.Yield) -> None:
                if node.value is not None:
                    self.visit(node.value)
                    events.append(("yield", node.value, True))

            def visit_YieldFrom(self, node: ast.YieldFrom) -> None:
                self.visit(node.value)
                events.append(("yield", node.value, True))

            def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
                self.visit(node.value)
                events.append(("namedexpr", node, self.compound_depth > 0))

            def visit_Attribute(self, node: ast.Attribute) -> None:
                self.visit(node.value)
                events.append(("attribute", node, self.compound_depth > 0))

            def visit_Call(self, node: ast.Call) -> None:
                self._record_composite_rebindings(
                    node.func, ("callfunc", id(node), None)
                )
                self.visit(node.func)
                call_part_owners[id(node.func)] = (id(node), "func", -1)
                events.append(
                    ("callfunc", node.func, self.compound_depth > 0)
                )
                argument_parts: list[tuple[ast.expr, str, int]] = [
                    (argument, "pos", index)
                    for index, argument in enumerate(node.args)
                ]
                argument_parts.extend(
                    (call_keyword.value, "kw", index)
                    for index, call_keyword in enumerate(node.keywords)
                )
                argument_parts.sort(
                    key=lambda part: (
                        getattr(part[0], "lineno", -1),
                        getattr(part[0], "col_offset", -1),
                    )
                )
                for argument, kind, index in argument_parts:
                    self._record_composite_rebindings(
                        argument,
                        ("callarg", id(node), f"{kind}:{index}"),
                    )
                    self.visit(argument)
                    call_part_owners[id(argument)] = (
                        id(node),
                        kind,
                        index,
                    )
                    events.append(
                        ("callarg", argument, self.compound_depth > 0)
                    )
                events.append(("call", node, self.compound_depth > 0))

        collector = _ScopeCollector()
        for node in nodes:
            collector.visit(node)
            if implicit_return and isinstance(node, ast.expr):
                events.append(("lambda_return", node, True))
        escaping_scope_names = collector.global_names.union(
            collector.nonlocal_names
        )
        if escaping_scope_names:
            scope_stores = _ModuleStoreCollector()
            for node in nodes:
                scope_stores.visit(node)
            if escaping_scope_names.intersection(scope_stores.names):
                return True
        local_child_ids = {id(child) for child, _, _ in child_scopes}
        combined_bindings: _OutputBindings = (
            module_aliases,
            exporter_aliases,
            function_aliases,
            show_aliases,
            set(),
            set(),
        )
        output_aliases = (
            set(function_aliases)
            | set(show_aliases)
            | inherited_output_aliases
        )
        child_definition_bindings: dict[
            int, tuple[set[str], set[str], set[str], set[str], set[str]]
        ] = {}
        child_runtime_bindings: dict[
            int, tuple[set[str], set[str], set[str], set[str], set[str]]
        ] = {}

        def check_output_binding_limit() -> None:
            all_names = set().union(
                module_aliases,
                exporter_aliases,
                function_aliases,
                show_aliases,
                output_aliases,
            )
            if len(all_names) > _MAX_OUTPUT_BINDINGS:
                raise RecipeAdaptationError(
                    "recipe defines too many output-related aliases"
                )

        def current_child_bindings() -> tuple[
            set[str], set[str], set[str], set[str], set[str]
        ]:
            return (
                set(module_aliases),
                set(exporter_aliases),
                set(function_aliases),
                set(show_aliases),
                set(output_aliases),
            )

        def remember_runtime(
            runtime_bindings: dict[
                int,
                tuple[set[str], set[str], set[str], set[str], set[str]],
            ],
            child_id: int,
            shadowed_names: frozenset[str],
        ) -> None:
            current = current_child_bindings()
            for names in current:
                names.difference_update(shadowed_names)
            runtime = runtime_bindings.get(child_id)
            if runtime is None:
                runtime = current
                runtime_bindings[child_id] = runtime
            else:
                for index, names in enumerate(current):
                    runtime[index].update(names)
            if len(set().union(*runtime)) > _MAX_OUTPUT_BINDINGS:
                raise RecipeAdaptationError(
                    "child scope sees too many output-related aliases"
                )

        def remember_callable_binding(
            target_bindings: dict[int, dict[str, frozenset[int]]],
            child_id: int,
            name: str,
            targets: frozenset[int],
        ) -> None:
            child_bindings = target_bindings.setdefault(child_id, {})
            merged_targets = child_bindings.get(name, frozenset()).union(targets)
            if len(merged_targets) > 16:
                raise RecipeAdaptationError(
                    "too many ambiguous callable parameter aliases"
                )
            child_bindings[name] = merged_targets

        def remember_identity_binding(
            target_bindings: dict[int, dict[str, frozenset[int]]],
            child_id: int,
            name: str,
            targets: frozenset[int],
            kind: str,
        ) -> None:
            child_bindings = target_bindings.setdefault(child_id, {})
            merged_targets = child_bindings.get(name, frozenset()).union(targets)
            if len(merged_targets) > 16:
                raise RecipeAdaptationError(
                    f"too many ambiguous {kind} aliases"
                )
            child_bindings[name] = merged_targets

        def remember_parameter_binding(
            runtime_bindings: dict[
                int,
                tuple[set[str], set[str], set[str], set[str], set[str]],
            ],
            callable_bindings: dict[int, dict[str, frozenset[int]]],
            bound_callable_bindings: dict[
                int, dict[str, frozenset[int]]
            ],
            child_id: int,
            parameter_name: str,
            classification: tuple[
                bool,
                bool,
                bool,
                bool,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int],
            ],
        ) -> None:
            runtime = runtime_bindings[child_id]
            if classification[0]:
                runtime[0].add(parameter_name)
            if classification[1]:
                runtime[1].add(parameter_name)
            if classification[2]:
                runtime[2].add(parameter_name)
                runtime[4].add(parameter_name)
            if classification[3]:
                runtime[3].add(parameter_name)
                runtime[4].add(parameter_name)
            if classification[4]:
                existing_targets = callable_bindings.get(
                    child_id, {}
                ).get(parameter_name, frozenset())
                existing_bound_targets = bound_callable_bindings.get(
                    child_id, {}
                ).get(parameter_name, frozenset())
                for shared_target in existing_targets.intersection(
                    classification[4]
                ):
                    if (shared_target in existing_bound_targets) != (
                        shared_target in classification[7]
                    ):
                        raise RecipeAdaptationError(
                            "callable parameter mixes bound and unbound methods"
                        )
                remember_callable_binding(
                    callable_bindings,
                    child_id,
                    parameter_name,
                    classification[4],
                )
            if classification[7]:
                remember_callable_binding(
                    bound_callable_bindings,
                    child_id,
                    parameter_name,
                    classification[7],
                )
            if classification[5]:
                remember_identity_binding(
                    child_class_bindings,
                    child_id,
                    parameter_name,
                    classification[5],
                    "class",
                )
            if classification[6]:
                remember_identity_binding(
                    child_instance_bindings,
                    child_id,
                    parameter_name,
                    classification[6],
                    "instance",
                )
            if len(set().union(*runtime)) > _MAX_OUTPUT_BINDINGS:
                raise RecipeAdaptationError(
                    "child scope sees too many output-related aliases"
                )

        def ensure_class_ancestry_static(class_id: int) -> None:
            if (
                class_ancestry_cache.get(class_id)
                == class_resolution_revision[0]
            ):
                return
            pending = [class_id]
            visited: set[int] = set()
            while pending:
                current_id = pending.pop()
                if current_id in visited:
                    continue
                visited.add(current_id)
                if len(visited) > _MAX_CALLABLE_CONTEXTS:
                    raise RecipeAdaptationError(
                        "class inheritance graph is too complex"
                    )
                if current_id in dynamically_decorated_classes:
                    raise RecipeAdaptationError(
                        "cannot safely resolve methods on a decorated class"
                    )
                if current_id in class_has_unresolved_base:
                    raise RecipeAdaptationError(
                        "cannot safely resolve a method on a dynamic base class"
                    )
                pending.extend(class_base_ids.get(current_id, frozenset()))
            class_ancestry_cache[class_id] = class_resolution_revision[0]

        def resolved_class_methods(
            class_id: int,
            attribute: str,
        ) -> frozenset[int]:
            ensure_class_ancestry_static(class_id)
            cache_key = (class_id, attribute)
            cached = method_resolution_cache.get(cache_key)
            if (
                cached is not None
                and cached[0] == class_resolution_revision[0]
            ):
                return cached[1]
            pending = [class_id]
            visited: set[int] = set()
            targets: set[int] = set()
            while pending:
                current_id = pending.pop()
                if current_id in visited:
                    continue
                visited.add(current_id)
                if len(visited) > _MAX_CALLABLE_CONTEXTS:
                    raise RecipeAdaptationError(
                        "class inheritance graph is too complex"
                    )
                if current_id in dynamically_decorated_classes:
                    raise RecipeAdaptationError(
                        "cannot safely resolve methods on a decorated class"
                    )
                if attribute in class_ambiguous_attributes.get(
                    current_id, set()
                ):
                    raise RecipeAdaptationError(
                        "cannot safely resolve a dynamically rebound class method"
                    )
                direct = class_method_ids.get(current_id, {}).get(attribute)
                if direct:
                    targets.update(direct)
                else:
                    if current_id in class_has_unresolved_base:
                        raise RecipeAdaptationError(
                            "cannot safely resolve a method on a dynamic base class"
                        )
                    pending.extend(
                        class_base_ids.get(current_id, frozenset())
                    )
                if len(targets) > 16:
                    raise RecipeAdaptationError(
                        "too many ambiguous inherited methods"
                    )
            result = frozenset(targets)
            method_resolution_cache[cache_key] = (
                class_resolution_revision[0],
                result,
            )
            return result

        def method_targets(function: ast.expr) -> list[tuple[int, int]]:
            if not isinstance(function, ast.Attribute):
                return []
            receiver = function.value
            implicit = 0
            class_ids: frozenset[int] = frozenset()
            if isinstance(receiver, ast.Call):
                receiver_classification = classify_scope_alias(receiver)
                class_ids = receiver_classification[6] or frozenset()
                implicit = 1
            elif isinstance(receiver, ast.Name):
                receiver_instances = instance_aliases.get(
                    receiver.id, frozenset()
                )
                receiver_classes = class_aliases.get(
                    receiver.id, frozenset()
                )
                if receiver_instances and receiver_classes:
                    raise RecipeAdaptationError(
                        "method receiver mixes class and instance alternatives"
                    )
                if receiver_instances:
                    class_ids = receiver_instances
                    implicit = 1
                else:
                    class_ids = receiver_classes
            targets: list[tuple[int, int]] = []
            for class_id in class_ids:
                if implicit and any(
                    resolved_class_methods(class_id, hook_name)
                    for hook_name in ("__getattribute__", "__getattr__")
                ):
                    raise RecipeAdaptationError(
                        "cannot safely resolve dynamic instance attributes"
                    )
                for method_id in resolved_class_methods(
                    class_id, function.attr
                ):
                    if method_id in ambiguous_decorated_methods:
                        raise RecipeAdaptationError(
                            "cannot safely resolve a dynamically decorated method"
                        )
                    cached_offsets = method_binding_offsets.get(
                        method_id, frozenset()
                    )
                    offsets = cached_offsets or frozenset({implicit})
                    targets.extend(
                        (method_id, method_implicit)
                        for method_implicit in offsets
                    )
            return targets

        def method_receiver_identity(
            function: ast.expr,
        ) -> tuple[frozenset[int], bool] | None:
            if not isinstance(function, ast.Attribute):
                return None
            receiver = function.value
            if isinstance(receiver, ast.Call):
                receiver_classification = classify_scope_alias(receiver)
                class_ids = receiver_classification[6] or frozenset()
                return (class_ids, False) if class_ids else None
            if isinstance(receiver, ast.Name):
                instance_ids = instance_aliases.get(
                    receiver.id, frozenset()
                )
                class_ids = class_aliases.get(receiver.id, frozenset())
                if instance_ids and class_ids:
                    raise RecipeAdaptationError(
                        "method receiver mixes class and instance alternatives"
                    )
                if instance_ids:
                    return instance_ids, False
                return (class_ids, True) if class_ids else None
            return None

        check_output_binding_limit()
        callable_aliases: dict[str, frozenset[int]] = {
            name: frozenset(targets)
            for name, targets in inherited_callable_aliases.items()
        }
        bound_callable_aliases: dict[str, frozenset[int]] = {
            name: frozenset(targets)
            for name, targets in inherited_bound_callable_aliases.items()
        }
        child_callable_bindings: dict[
            int, dict[str, frozenset[int]]
        ] = {}
        child_bound_callable_bindings: dict[
            int, dict[str, frozenset[int]]
        ] = {}
        child_class_bindings: dict[int, dict[str, frozenset[int]]] = {}
        child_instance_bindings: dict[int, dict[str, frozenset[int]]] = {}
        calls_by_child: dict[
            int,
            list[tuple[ast.Call, frozenset[int], frozenset[str], int]],
        ] = {}
        call_function_snapshots: dict[int, _AliasClassification] = {}
        call_method_snapshots: dict[int, list[tuple[int, int]]] = {}
        call_receiver_snapshots: dict[
            int, tuple[frozenset[int], bool] | None
        ] = {}
        call_positional_snapshots: dict[
            int, dict[int, _AliasClassification]
        ] = {}
        call_keyword_snapshots: dict[
            int, dict[int, _AliasClassification]
        ] = {}
        call_argument_escaped_targets: dict[
            int, dict[tuple[str, int], frozenset[int]]
        ] = {}
        call_argument_unmodeled_sensitive: set[
            tuple[int, str, int]
        ] = set()
        except_prior_bindings: dict[int, _AliasClassification] = {}
        analysed_class_bodies: set[int] = set()
        escape_scope_token = object()
        escape_event_revision = [-1]

        def classify_scope_alias(
            value: ast.expr,
        ) -> tuple[
            bool,
            bool,
            bool,
            bool,
            frozenset[int] | None,
            frozenset[int] | None,
            frozenset[int] | None,
            frozenset[int],
        ]:
            pending = [value]
            alternatives: list[ast.expr] = []
            while pending:
                effective_value = pending.pop()
                while isinstance(effective_value, ast.NamedExpr):
                    effective_value = effective_value.value
                if isinstance(effective_value, ast.IfExp):
                    pending.extend(
                        [effective_value.body, effective_value.orelse]
                    )
                elif isinstance(effective_value, ast.BoolOp):
                    pending.extend(effective_value.values)
                else:
                    alternatives.append(effective_value)
                if len(pending) + len(alternatives) > 16:
                    raise RecipeAdaptationError(
                        "too many conditional alias alternatives"
                    )
            classifications: list[
                tuple[
                    bool,
                    bool,
                    bool,
                    bool,
                    frozenset[int] | None,
                    frozenset[int] | None,
                    frozenset[int] | None,
                    frozenset[int],
                ]
            ] = []
            for effective_value in alternatives:
                value_path = _attribute_path(effective_value)
                method_aliases = method_targets(effective_value)
                constructed_classes: frozenset[int] | None = None
                if isinstance(effective_value, ast.Call):
                    callee_classification = classify_scope_alias(
                        effective_value.func
                    )
                    constructed_classes = callee_classification[5]
                method_offsets: dict[int, set[int]] = {}
                for child_id, implicit in method_aliases:
                    method_offsets.setdefault(child_id, set()).add(implicit)
                if any(
                    len(offsets) > 1
                    for offsets in method_offsets.values()
                ):
                    raise RecipeAdaptationError(
                        "cannot safely pass a method with ambiguous binding mode"
                    )
                source_callable = (
                    frozenset({id(effective_value)})
                    if isinstance(effective_value, ast.Lambda)
                    else (
                        callable_aliases.get(effective_value.id)
                        if isinstance(effective_value, ast.Name)
                        else (
                            frozenset(
                                child_id for child_id, _ in method_aliases
                            )
                            if method_aliases
                            else None
                        )
                    )
                )
                classifications.append(
                    (
                        isinstance(effective_value, ast.Name)
                        and effective_value.id in module_aliases,
                        (
                            isinstance(effective_value, ast.Name)
                            and effective_value.id in exporter_aliases
                        )
                        or (
                            value_path is not None
                            and len(value_path) >= 2
                            and value_path[-1] == "exporters"
                            and value_path[0] in module_aliases
                        ),
                        _is_cadquery_export_reference(
                            effective_value, combined_bindings
                        )
                        or (
                            isinstance(effective_value, ast.Name)
                            and effective_value.id in output_aliases
                        ),
                        isinstance(effective_value, ast.Name)
                        and effective_value.id in show_aliases,
                        source_callable,
                        (
                            class_aliases.get(effective_value.id)
                            if isinstance(effective_value, ast.Name)
                            else None
                        ),
                        (
                            instance_aliases.get(effective_value.id)
                            if isinstance(effective_value, ast.Name)
                            else constructed_classes
                        ),
                        (
                            bound_callable_aliases.get(
                                effective_value.id, frozenset()
                            )
                            if isinstance(effective_value, ast.Name)
                            else frozenset(
                                child_id
                                for child_id, implicit in method_aliases
                                if implicit
                            )
                        ),
                    )
                )
            callable_targets = frozenset().union(
                *(item[4] or frozenset() for item in classifications)
            )
            class_targets = frozenset().union(
                *(item[5] or frozenset() for item in classifications)
            )
            instance_targets = frozenset().union(
                *(item[6] or frozenset() for item in classifications)
            )
            bound_targets = frozenset().union(
                *(item[7] for item in classifications)
            )
            if max(
                len(callable_targets),
                len(class_targets),
                len(instance_targets),
            ) > 16:
                raise RecipeAdaptationError(
                    "too many conditional alias identities"
                )
            for target in callable_targets:
                binding_modes = {
                    target in item[7]
                    for item in classifications
                    if target in (item[4] or frozenset())
                }
                if len(binding_modes) > 1:
                    raise RecipeAdaptationError(
                        "conditional alias mixes bound and unbound methods"
                    )
            return (
                any(item[0] for item in classifications),
                any(item[1] for item in classifications),
                any(item[2] for item in classifications),
                any(item[3] for item in classifications),
                callable_targets or None,
                class_targets or None,
                instance_targets or None,
                bound_targets,
            )

        def contained_values(value: ast.expr) -> Sequence[ast.expr]:
            if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
                return value.elts
            if isinstance(value, ast.Dict):
                return [
                    *(key for key in value.keys if key is not None),
                    *value.values,
                ]
            if isinstance(value, ast.BoolOp):
                return value.values
            if isinstance(value, ast.IfExp):
                return [value.body, value.orelse]
            if isinstance(value, ast.Starred):
                return [value.value]
            if isinstance(value, ast.Subscript):
                return [value.value, value.slice]
            if isinstance(value, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
                return [
                    value.elt,
                    *(generator.iter for generator in value.generators),
                    *(
                        condition
                        for generator in value.generators
                        for condition in generator.ifs
                    ),
                ]
            if isinstance(value, ast.DictComp):
                return [
                    value.key,
                    value.value,
                    *(generator.iter for generator in value.generators),
                    *(
                        condition
                        for generator in value.generators
                        for condition in generator.ifs
                    ),
                ]
            if isinstance(value, ast.BinOp):
                return [value.left, value.right]
            if isinstance(value, (ast.Await, ast.Yield, ast.YieldFrom)):
                return [value.value] if value.value is not None else []
            return []

        def callable_targets_in_value(value: ast.expr) -> frozenset[int]:
            pending = [value]
            targets: set[int] = set()
            visited = 0
            while pending:
                current = pending.pop()
                visited += 1
                if visited > _MAX_SOURCE_NODES:
                    raise RecipeAdaptationError(
                        "callable container is too complex"
                    )
                classification = classify_scope_alias(current)
                if classification[4]:
                    targets.update(classification[4])
                    if len(targets) > 16:
                        raise RecipeAdaptationError(
                            "too many escaped callable aliases"
                        )
                    continue
                pending.extend(contained_values(current))
            return frozenset(targets)

        def has_noncallable_sensitive_identity_in_value(
            value: ast.expr,
        ) -> bool:
            pending = [value]
            visited = 0
            while pending:
                current = pending.pop()
                visited += 1
                if visited > _MAX_SOURCE_NODES:
                    raise RecipeAdaptationError(
                        "output container is too complex"
                    )
                classification = classify_scope_alias(current)
                if classification_is_noncallable_sensitive(classification):
                    return True
                pending.extend(contained_values(current))
            return False

        def classification_is_sensitive(
            classification: tuple[
                bool,
                bool,
                bool,
                bool,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int],
            ],
        ) -> bool:
            return any(
                (
                    classification[0],
                    classification[1],
                    classification[2],
                    classification[3],
                    classification[4] is not None,
                    classification[5] is not None,
                    classification[6] is not None,
                )
            )

        def classification_is_noncallable_sensitive(
            classification: _AliasClassification,
        ) -> bool:
            return any(
                (
                    classification[0],
                    classification[1],
                    classification[2],
                    classification[3],
                    classification[5] is not None,
                    classification[6] is not None,
                )
            )

        escape_safety_in_progress: set[int] = set()

        def escape_safety_state(
            child_id: int,
            allow_parameter_methods: bool,
        ) -> tuple[object, ...]:
            return (
                child_id,
                allow_parameter_methods,
                escape_scope_token,
                escape_event_revision[0],
                escape_dependency_revision[0],
                class_resolution_revision[0],
            )

        def _escaped_callable_is_unsafe_uncached(
            child_id: int,
            *,
            allow_parameter_methods: bool,
        ) -> bool:
            callable_node = callable_nodes.get(child_id)
            if callable_node is None:
                return True
            if child_id in escape_safety_in_progress:
                return True
            if child_id in ambiguous_decorated_callables:
                return True
            if any(
                classification_is_sensitive(classification)
                for classification in callable_default_bindings.get(
                    child_id, {}
                ).values()
            ) or any(
                stored_child_id == child_id
                for stored_child_id, _ in unmodeled_sensitive_defaults
            ):
                return True
            if invoked_parameters(callable_node):
                return True
            parameter_names = callable_parameter_names(callable_node)
            body_nodes: Sequence[ast.AST]
            if isinstance(callable_node, ast.Lambda):
                body_nodes = [callable_node.body]
            else:
                body_nodes = callable_node.body
            escape_safety_in_progress.add(child_id)
            try:
                implicit_returns = (
                    [callable_node.body]
                    if isinstance(callable_node, ast.Lambda)
                    else []
                )
                for returned_value in implicit_returns:
                    if (
                        has_noncallable_sensitive_identity_in_value(
                            returned_value
                        )
                        or unsafe_escaped_callables(
                            tuple(callable_targets_in_value(returned_value))
                        )
                    ):
                        return True
                for body_node in body_nodes:
                    for descendant in ast.walk(body_node):
                        if isinstance(descendant, ast.Return) and (
                            descendant.value is not None
                        ):
                            if (
                                has_noncallable_sensitive_identity_in_value(
                                    descendant.value
                                )
                                or unsafe_escaped_callables(
                                    tuple(
                                        callable_targets_in_value(
                                            descendant.value
                                        )
                                    )
                                )
                            ):
                                return True
                        if isinstance(descendant, ast.expr) and (
                            _is_cadquery_export_reference(
                                descendant, combined_bindings
                            )
                            or (
                                isinstance(descendant, ast.Name)
                                and descendant.id in output_aliases
                            )
                        ):
                            return True
                        if not isinstance(descendant, ast.Call):
                            continue
                        function = descendant.func
                        if isinstance(function, ast.Name):
                            builtin_is_shadowed = any(
                                (
                                    function.id in module_aliases,
                                    function.id in exporter_aliases,
                                    function.id in function_aliases,
                                    function.id in show_aliases,
                                    function.id in output_aliases,
                                    function.id in callable_aliases,
                                    function.id in bound_callable_aliases,
                                    function.id in class_aliases,
                                    function.id in instance_aliases,
                                )
                            )
                            if (
                                function.id not in safe_builtin_calls
                                or function.id in shadowed_safe_builtin_calls
                                or builtin_is_shadowed
                            ):
                                return True
                        elif isinstance(function, ast.Attribute):
                            if (
                                isinstance(function.value, ast.Name)
                                and function.value.id in parameter_names
                                and not allow_parameter_methods
                            ):
                                return True
                            if isinstance(function.value, ast.Name) and (
                                function.value.id in class_aliases
                                or function.value.id in instance_aliases
                            ):
                                return True
                        else:
                            return True
                return False
            finally:
                escape_safety_in_progress.discard(child_id)

        def escaped_callable_is_unsafe(
            child_id: int,
            *,
            allow_parameter_methods: bool = False,
        ) -> bool:
            state = escape_safety_state(child_id, allow_parameter_methods)
            cached = escape_safety_cache.get(state)
            if cached is not None:
                return cached
            result = _escaped_callable_is_unsafe_uncached(
                child_id,
                allow_parameter_methods=allow_parameter_methods,
            )
            context_count = escape_safety_context_counts.get(child_id, 0)
            if context_count >= _MAX_CALLABLE_CONTEXTS:
                raise RecipeAdaptationError(
                    "callable escape analysis has too many contexts"
                )
            escape_safety_context_counts[child_id] = context_count + 1
            escape_safety_cache[state] = result
            return result

        def unsafe_escaped_callables(
            targets: Sequence[int],
            *,
            allow_parameter_methods: bool = False,
        ) -> bool:
            return any(
                escaped_callable_is_unsafe(
                    target,
                    allow_parameter_methods=allow_parameter_methods,
                )
                for target in targets
            )

        def protocol_operation_is_unsafe(
            value: ast.expr,
            method_names: Sequence[str],
        ) -> bool:
            classification = classify_scope_alias(value)
            for class_id in classification[6] or frozenset():
                method_ids = frozenset().union(
                    *(
                        resolved_class_methods(class_id, method_name)
                        for method_name in method_names
                    )
                )
                if any(
                    method_id in ambiguous_decorated_methods
                    for method_id in method_ids
                ):
                    raise RecipeAdaptationError(
                        "cannot safely resolve a decorated protocol method"
                    )
                if unsafe_escaped_callables(tuple(method_ids)):
                    return True
            return False

        def iteration_is_unsafe(value: ast.expr, *, asynchronous: bool) -> bool:
            classification = classify_scope_alias(value)
            for class_id in classification[6] or frozenset():
                if asynchronous:
                    method_ids = resolved_class_methods(class_id, "__aiter__")
                    method_ids = method_ids.union(
                        resolved_class_methods(class_id, "__anext__")
                    )
                else:
                    method_ids = resolved_class_methods(class_id, "__iter__")
                    if method_ids:
                        method_ids = method_ids.union(
                            resolved_class_methods(class_id, "__next__")
                        )
                    else:
                        method_ids = resolved_class_methods(
                            class_id, "__getitem__"
                        )
                if any(
                    method_id in ambiguous_decorated_methods
                    for method_id in method_ids
                ):
                    raise RecipeAdaptationError(
                        "cannot safely resolve a decorated iteration method"
                    )
                if unsafe_escaped_callables(tuple(method_ids)):
                    return True
            return False

        def apply_scope_alias(
            target: ast.Name,
            classification: tuple[
                bool,
                bool,
                bool,
                bool,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int] | None,
                frozenset[int],
            ],
            *,
            compound: bool,
        ) -> None:
            (
                source_module,
                source_exporter,
                is_output,
                source_show,
                source_callable,
                source_class,
                source_instance,
                source_bound_callables,
            ) = classification
            was_output = target.id in output_aliases
            was_callable = target.id in callable_aliases
            if not compound:
                module_aliases.discard(target.id)
                exporter_aliases.discard(target.id)
                function_aliases.discard(target.id)
                show_aliases.discard(target.id)
                class_aliases.pop(target.id, None)
                instance_aliases.pop(target.id, None)
                bound_callable_aliases.pop(target.id, None)
            if source_module:
                module_aliases.add(target.id)
            if source_exporter:
                exporter_aliases.add(target.id)
            if is_output:
                function_aliases.add(target.id)
            if source_show:
                show_aliases.add(target.id)
            if is_output or (compound and was_output):
                output_aliases.add(target.id)
            else:
                output_aliases.discard(target.id)
            if source_callable is not None:
                callable_targets = source_callable
                bound_targets = source_bound_callables
                if compound:
                    existing_targets = callable_aliases.get(
                        target.id, frozenset()
                    )
                    existing_bound = bound_callable_aliases.get(
                        target.id, frozenset()
                    )
                    for shared_target in callable_targets.intersection(
                        existing_targets
                    ):
                        if (shared_target in bound_targets) != (
                            shared_target in existing_bound
                        ):
                            raise RecipeAdaptationError(
                                "callable alias mixes bound and unbound methods"
                            )
                    callable_targets = callable_targets.union(
                        existing_targets
                    )
                    bound_targets = bound_targets.union(existing_bound)
                if len(callable_targets) > 16:
                    raise RecipeAdaptationError(
                        "too many ambiguous callable aliases"
                    )
                callable_aliases[target.id] = callable_targets
                if bound_targets:
                    bound_callable_aliases[target.id] = bound_targets
                else:
                    bound_callable_aliases.pop(target.id, None)
            elif not compound or not was_callable:
                callable_aliases.pop(target.id, None)
                bound_callable_aliases.pop(target.id, None)
            if source_class is not None:
                class_targets = source_class
                if compound:
                    class_targets = class_targets.union(
                        class_aliases.get(target.id, frozenset())
                    )
                if len(class_targets) > 16:
                    raise RecipeAdaptationError(
                        "too many ambiguous class aliases"
                    )
                class_aliases[target.id] = class_targets
            if source_instance is not None:
                instance_targets = source_instance
                if compound:
                    instance_targets = instance_targets.union(
                        instance_aliases.get(target.id, frozenset())
                    )
                if len(instance_targets) > 16:
                    raise RecipeAdaptationError(
                        "too many ambiguous instance aliases"
                    )
                instance_aliases[target.id] = instance_targets

        def remember_default_binding(
            child_id: int,
            parameter_name: str,
            default: ast.expr,
        ) -> None:
            classification = classify_scope_alias(default)
            stored = callable_default_bindings.setdefault(child_id, {})
            previous = stored.get(parameter_name)
            if previous is None:
                stored[parameter_name] = classification
                escape_dependency_revision[0] += 1
                return
            callable_targets = (previous[4] or frozenset()).union(
                classification[4] or frozenset()
            )
            class_targets = (previous[5] or frozenset()).union(
                classification[5] or frozenset()
            )
            instance_targets = (previous[6] or frozenset()).union(
                classification[6] or frozenset()
            )
            for shared_target in (previous[4] or frozenset()).intersection(
                classification[4] or frozenset()
            ):
                if (shared_target in previous[7]) != (
                    shared_target in classification[7]
                ):
                    raise RecipeAdaptationError(
                        "callable default mixes bound and unbound methods"
                    )
            if max(
                len(callable_targets),
                len(class_targets),
                len(instance_targets),
            ) > 16:
                raise RecipeAdaptationError(
                    "too many ambiguous callable default bindings"
                )
            updated = (
                previous[0] or classification[0],
                previous[1] or classification[1],
                previous[2] or classification[2],
                previous[3] or classification[3],
                callable_targets or None,
                class_targets or None,
                instance_targets or None,
                previous[7].union(classification[7]),
            )
            if updated != previous:
                stored[parameter_name] = updated
                escape_dependency_revision[0] += 1

        def mark_unmodeled_default(owner: tuple[int, str]) -> None:
            if owner not in unmodeled_sensitive_defaults:
                unmodeled_sensitive_defaults.add(owner)
                escape_dependency_revision[0] += 1

        def owner_reads_rebound_name_first(
            owner: tuple[str, int, str | None],
            rebinding: ast.NamedExpr,
        ) -> bool:
            if not isinstance(rebinding.target, ast.Name):
                return False
            cutoff = (
                getattr(rebinding, "lineno", -1),
                getattr(rebinding, "col_offset", -1),
            )
            first_position = composite_owner_load_positions.get(owner, {}).get(
                rebinding.target.id
            )
            return first_position is not None and first_position < cutoff

        for event_index, (event_kind, event_node, is_compound) in enumerate(
            events
        ):
            escape_event_revision[0] = event_index
            if event_kind == "import" and isinstance(event_node, ast.Import):
                for imported in event_node.names:
                    binding = imported.asname or imported.name.partition(".")[0]
                    if not is_compound:
                        module_aliases.discard(binding)
                        exporter_aliases.discard(binding)
                        function_aliases.discard(binding)
                        show_aliases.discard(binding)
                        output_aliases.discard(binding)
                        callable_aliases.pop(binding, None)
                        bound_callable_aliases.pop(binding, None)
                        class_aliases.pop(binding, None)
                        instance_aliases.pop(binding, None)
                    if imported.name == "cadquery":
                        module_aliases.add(binding)
                    elif imported.name == "cadquery.exporters" and imported.asname:
                        exporter_aliases.add(binding)
                    elif imported.name == "cadquery.exporters":
                        module_aliases.add("cadquery")
            elif event_kind == "importfrom" and isinstance(
                event_node, ast.ImportFrom
            ):
                for imported in event_node.names:
                    if imported.name == "*":
                        if event_node.level == 0 and event_node.module == "cadquery":
                            exporter_aliases.add("exporters")
                        elif (
                            event_node.level == 0
                            and event_node.module == "cadquery.exporters"
                        ):
                            function_aliases.update({"export", "exportShape"})
                            output_aliases.update({"export", "exportShape"})
                        continue
                    binding = imported.asname or imported.name
                    if not is_compound:
                        module_aliases.discard(binding)
                        exporter_aliases.discard(binding)
                        function_aliases.discard(binding)
                        show_aliases.discard(binding)
                        output_aliases.discard(binding)
                        callable_aliases.pop(binding, None)
                        bound_callable_aliases.pop(binding, None)
                        class_aliases.pop(binding, None)
                        instance_aliases.pop(binding, None)
                    if (
                        imported.name == "show_object"
                        or imported.asname == "show_object"
                    ):
                        show_aliases.add(binding)
                        output_aliases.add(binding)
                    if (
                        event_node.level == 0
                        and event_node.module == "cadquery"
                        and imported.name == "exporters"
                    ):
                        exporter_aliases.add(binding)
                    elif (
                        event_node.level == 0
                        and event_node.module == "cadquery.exporters"
                        and imported.name in {"export", "exportShape"}
                    ):
                        function_aliases.add(binding)
                        output_aliases.add(binding)
            elif event_kind == "except_bind" and isinstance(
                event_node, ast.ExceptHandler
            ):
                if event_node.name is None or event_node.type is None:
                    continue
                except_prior_bindings[id(event_node)] = classify_scope_alias(
                    ast.copy_location(
                        ast.Name(id=event_node.name, ctx=ast.Load()),
                        event_node,
                    )
                )
                exception_classification = classify_scope_alias(
                    event_node.type
                )
                exception_classes = exception_classification[5]
                if exception_classes is None:
                    if has_noncallable_sensitive_identity_in_value(
                        event_node.type
                    ):
                        return True
                    continue
                module_aliases.discard(event_node.name)
                exporter_aliases.discard(event_node.name)
                function_aliases.discard(event_node.name)
                show_aliases.discard(event_node.name)
                output_aliases.discard(event_node.name)
                callable_aliases.pop(event_node.name, None)
                bound_callable_aliases.pop(event_node.name, None)
                class_aliases.pop(event_node.name, None)
                instance_aliases[event_node.name] = exception_classes
            elif event_kind == "except_unbind" and isinstance(
                event_node, ast.ExceptHandler
            ):
                if event_node.name is None:
                    continue
                module_aliases.discard(event_node.name)
                exporter_aliases.discard(event_node.name)
                function_aliases.discard(event_node.name)
                show_aliases.discard(event_node.name)
                output_aliases.discard(event_node.name)
                callable_aliases.pop(event_node.name, None)
                bound_callable_aliases.pop(event_node.name, None)
                class_aliases.pop(event_node.name, None)
                instance_aliases.pop(event_node.name, None)
                prior_binding = except_prior_bindings.get(id(event_node))
                if prior_binding is not None and classification_is_sensitive(
                    prior_binding
                ):
                    apply_scope_alias(
                        ast.copy_location(
                            ast.Name(id=event_node.name, ctx=ast.Store()),
                            event_node,
                        ),
                        prior_binding,
                        compound=False,
                    )
            elif event_kind == "augassign_target" and isinstance(
                event_node, ast.expr
            ):
                if has_noncallable_sensitive_identity_in_value(event_node):
                    return True
                if unsafe_escaped_callables(
                    tuple(callable_targets_in_value(event_node))
                ):
                    return True
            elif event_kind == "augassign" and isinstance(
                event_node, ast.AugAssign
            ):
                for augmented_value in (event_node.target, event_node.value):
                    if has_noncallable_sensitive_identity_in_value(
                        augmented_value
                    ) or unsafe_escaped_callables(
                        tuple(callable_targets_in_value(augmented_value))
                    ):
                        return True
            elif event_kind in {"iterable_capture", "with_capture"} and isinstance(
                event_node, ast.expr
            ):
                captured_classification = classify_scope_alias(event_node)
                if (
                    has_noncallable_sensitive_identity_in_value(event_node)
                    and not captured_classification[6]
                ):
                    return True
                if unsafe_escaped_callables(
                    tuple(callable_targets_in_value(event_node))
                ):
                    return True
            elif event_kind == "match_subject" and isinstance(
                event_node, ast.expr
            ):
                if has_noncallable_sensitive_identity_in_value(event_node):
                    return True
                if unsafe_escaped_callables(
                    tuple(callable_targets_in_value(event_node))
                ):
                    return True
            elif event_kind in {"iterable", "async_iterable"} and isinstance(
                event_node, ast.expr
            ):
                if iteration_is_unsafe(
                    event_node,
                    asynchronous=event_kind == "async_iterable",
                ):
                    return True
            elif event_kind in {"with", "async_with"} and isinstance(
                event_node, ast.expr
            ):
                context_classification = classify_scope_alias(event_node)
                if (
                    has_noncallable_sensitive_identity_in_value(event_node)
                    and not context_classification[6]
                ):
                    return True
                method_names = (
                    ("__aenter__", "__aexit__")
                    if event_kind == "async_with"
                    else ("__enter__", "__exit__")
                )
                if protocol_operation_is_unsafe(event_node, method_names):
                    return True
            elif event_kind == "yield" and isinstance(
                event_node, ast.expr
            ):
                if has_noncallable_sensitive_identity_in_value(event_node):
                    return True
                if unsafe_escaped_callables(
                    tuple(callable_targets_in_value(event_node))
                ):
                    return True
            elif event_kind == "lambda_return" and isinstance(
                event_node, ast.expr
            ):
                if has_noncallable_sensitive_identity_in_value(event_node):
                    return True
                if unsafe_escaped_callables(
                    tuple(callable_targets_in_value(event_node))
                ):
                    return True
            elif event_kind == "attribute" and isinstance(
                event_node, ast.Attribute
            ):
                receiver_classification = classify_scope_alias(
                    event_node.value
                )
                for class_id in receiver_classification[6] or frozenset():
                    if any(
                        resolved_class_methods(class_id, hook_name)
                        for hook_name in (
                            "__getattribute__",
                            "__getattr__",
                        )
                    ):
                        return True
                    attribute_methods = resolved_class_methods(
                        class_id, event_node.attr
                    )
                    if attribute_methods.intersection(
                        ambiguous_decorated_methods
                    ):
                        return True
                for class_id in receiver_classification[5] or frozenset():
                    if class_id in dynamically_decorated_classes:
                        return True
            elif event_kind == "callfunc" and isinstance(
                event_node, ast.expr
            ):
                owner = call_part_owners.get(id(event_node))
                if owner is not None:
                    call_id = owner[0]
                    if (
                        "callfunc",
                        call_id,
                        None,
                    ) in unsafe_composite_owners:
                        return True
                    function_classification = classify_scope_alias(event_node)
                    function_method_targets = method_targets(event_node)
                    nested_noncallable_identity = (
                        has_noncallable_sensitive_identity_in_value(event_node)
                        or (
                            isinstance(event_node, ast.Attribute)
                            and not isinstance(event_node.value, ast.Name)
                            and has_noncallable_sensitive_identity_in_value(
                                event_node.value
                            )
                        )
                    )
                    if (
                        nested_noncallable_identity
                        and not function_method_targets
                        and not (
                        classification_is_noncallable_sensitive(
                            function_classification
                        )
                        )
                    ):
                        return True
                    nested_callable_targets = callable_targets_in_value(
                        event_node
                    )
                    if (
                        isinstance(event_node, ast.Attribute)
                        and not isinstance(event_node.value, ast.Name)
                    ):
                        nested_callable_targets = (
                            nested_callable_targets.union(
                                callable_targets_in_value(event_node.value)
                            )
                        )
                    if unsafe_escaped_callables(
                        tuple(
                            nested_callable_targets.difference(
                                function_classification[4] or frozenset()
                            )
                        )
                    ):
                        return True
                    call_function_snapshots[call_id] = function_classification
                    call_method_snapshots[call_id] = function_method_targets
                    call_receiver_snapshots[call_id] = (
                        method_receiver_identity(event_node)
                    )
            elif event_kind == "callarg" and isinstance(
                event_node, ast.expr
            ):
                owner = call_part_owners.get(id(event_node))
                if owner is not None:
                    call_id, part_kind, part_index = owner
                    if (
                        "callarg",
                        call_id,
                        f"{part_kind}:{part_index}",
                    ) in unsafe_composite_owners:
                        call_argument_unmodeled_sensitive.add(
                            (call_id, part_kind, part_index)
                        )
                    classification = classify_scope_alias(event_node)
                    target_store = (
                        call_positional_snapshots
                        if part_kind == "pos"
                        else call_keyword_snapshots
                    )
                    target_store.setdefault(call_id, {})[
                        part_index
                    ] = classification
                    escaped_targets = callable_targets_in_value(event_node)
                    call_argument_escaped_targets.setdefault(
                        call_id, {}
                    )[(part_kind, part_index)] = escaped_targets
                    if unsafe_escaped_callables(
                        tuple(
                            escaped_targets.difference(
                                classification[4] or frozenset()
                            )
                        )
                    ):
                        call_argument_unmodeled_sensitive.add(
                            (call_id, part_kind, part_index)
                        )
                    if (
                        has_noncallable_sensitive_identity_in_value(event_node)
                        and not classification_is_noncallable_sensitive(
                            classification
                        )
                    ):
                        call_argument_unmodeled_sensitive.add(
                            (call_id, part_kind, part_index)
                        )
            elif event_kind == "default":
                owner = default_owners.get(id(event_node))
                if owner is not None and isinstance(event_node, ast.expr):
                    composite_owner = ("default", owner[0], owner[1])
                    if composite_owner in unsafe_composite_owners:
                        mark_unmodeled_default(owner)
                    classification = classify_scope_alias(event_node)
                    if (
                        has_noncallable_sensitive_identity_in_value(event_node)
                        and not classification_is_noncallable_sensitive(
                            classification
                        )
                    ):
                        mark_unmodeled_default(owner)
                    default_targets = callable_targets_in_value(event_node)
                    if unsafe_escaped_callables(
                        tuple(
                            default_targets.difference(
                                classification[4] or frozenset()
                            )
                        )
                    ):
                        mark_unmodeled_default(owner)
                    remember_default_binding(owner[0], owner[1], event_node)
            elif event_kind == "definition":
                if isinstance(
                    event_node,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
                ):
                    for decorator in event_node.decorator_list:
                        decorator_classification = classify_scope_alias(
                            decorator
                        )
                        if decorator_classification[2] or (
                            decorator_classification[4]
                            and unsafe_escaped_callables(
                                tuple(decorator_classification[4])
                            )
                        ):
                            return True
                if isinstance(event_node, ast.ClassDef):
                    child_definition_bindings[id(event_node)] = (
                        current_child_bindings()
                    )
                    class_id = id(event_node)
                    was_unresolved = class_id in class_has_unresolved_base
                    base_ids: set[int] = set()
                    for base in event_node.bases:
                        effective_base = base
                        while isinstance(effective_base, ast.NamedExpr):
                            effective_base = effective_base.value
                        if (
                            isinstance(effective_base, ast.Name)
                            and effective_base.id == "object"
                        ):
                            continue
                        resolved_bases = (
                            class_aliases.get(
                                effective_base.id, frozenset()
                            )
                            if isinstance(effective_base, ast.Name)
                            else frozenset()
                        )
                        if resolved_bases:
                            base_ids.update(resolved_bases)
                        else:
                            class_has_unresolved_base.add(class_id)
                    if len(base_ids) > 16:
                        raise RecipeAdaptationError(
                            "too many ambiguous base classes"
                        )
                    prior_base_ids = class_base_ids.get(
                        class_id, frozenset()
                    )
                    merged_base_ids = prior_base_ids.union(base_ids)
                    if len(merged_base_ids) > 16:
                        raise RecipeAdaptationError(
                            "too many ambiguous base classes"
                        )
                    if merged_base_ids != prior_base_ids or (
                        not was_unresolved
                        and class_id in class_has_unresolved_base
                    ):
                        class_resolution_revision[0] += 1
                    class_base_ids[class_id] = merged_base_ids
                    for base_id in merged_base_ids:
                        init_subclass_methods = resolved_class_methods(
                            base_id, "__init_subclass__"
                        )
                        if unsafe_escaped_callables(
                            tuple(init_subclass_methods)
                        ):
                            return True
                    for base in event_node.bases:
                        base_classification = classify_scope_alias(base)
                        for base_instance_id in (
                            base_classification[6] or frozenset()
                        ):
                            if unsafe_escaped_callables(
                                tuple(
                                    resolved_class_methods(
                                        base_instance_id,
                                        "__mro_entries__",
                                    )
                                )
                            ):
                                return True
                    for class_keyword in event_node.keywords:
                        if class_keyword.arg != "metaclass":
                            continue
                        metaclass_classification = classify_scope_alias(
                            class_keyword.value
                        )
                        for metaclass_id in (
                            metaclass_classification[5] or frozenset()
                        ):
                            for hook_name in ("__new__", "__init__"):
                                if unsafe_escaped_callables(
                                    tuple(
                                        resolved_class_methods(
                                            metaclass_id, hook_name
                                        )
                                    )
                                ):
                                    return True
                    class_scope_bindings: _OutputBindings = (
                        set(module_aliases),
                        set(exporter_aliases),
                        set(function_aliases),
                        set(show_aliases),
                        set(),
                        set(),
                    )
                    if analyse_scope(
                        event_node.body,
                        class_scope_bindings,
                        set(output_aliases),
                        callable_aliases,
                        bound_callable_aliases,
                        class_aliases,
                        instance_aliases,
                        check_direct_calls=True,
                        annotations_are_evaluated=True,
                    ):
                        return True
                    analysed_class_bodies.add(id(event_node))
                if not is_compound and isinstance(
                    event_node,
                    (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
                ):
                    module_aliases.discard(event_node.name)
                    exporter_aliases.discard(event_node.name)
                    function_aliases.discard(event_node.name)
                    show_aliases.discard(event_node.name)
                    output_aliases.discard(event_node.name)
                    class_aliases.pop(event_node.name, None)
                    instance_aliases.pop(event_node.name, None)
                if isinstance(event_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    targets = frozenset({id(event_node)})
                    if is_compound:
                        targets = targets.union(
                            callable_aliases.get(event_node.name, frozenset())
                        )
                    if len(targets) > 16:
                        raise RecipeAdaptationError(
                            "too many ambiguous callable definitions"
                        )
                    callable_aliases[event_node.name] = targets
                    bound_callable_aliases.pop(event_node.name, None)
                    child_definition_bindings[id(event_node)] = (
                        current_child_bindings()
                    )
                elif isinstance(event_node, ast.ClassDef) and not is_compound:
                    callable_aliases.pop(event_node.name, None)
                    bound_callable_aliases.pop(event_node.name, None)
                if isinstance(event_node, ast.ClassDef):
                    class_targets = frozenset({id(event_node)})
                    if is_compound:
                        class_targets = class_targets.union(
                            class_aliases.get(event_node.name, frozenset())
                        )
                    if len(class_targets) > 16:
                        raise RecipeAdaptationError(
                            "too many ambiguous class definitions"
                        )
                    class_aliases[event_node.name] = class_targets
            elif event_kind == "lambda" and isinstance(event_node, ast.Lambda):
                child_definition_bindings[id(event_node)] = (
                    current_child_bindings()
                )
            elif event_kind == "return" and isinstance(
                event_node, ast.Return
            ):
                if ("return", id(event_node), None) in unsafe_composite_owners:
                    return True
                if (
                    event_node.value is not None
                    and (
                        unsafe_escaped_callables(
                            tuple(
                                callable_targets_in_value(event_node.value)
                            )
                        )
                        or has_noncallable_sensitive_identity_in_value(
                            event_node.value
                        )
                    )
                ):
                    return True
            elif event_kind in {"assign", "annassign", "namedexpr"}:
                if isinstance(event_node, ast.NamedExpr):
                    previous_classification = classify_scope_alias(
                        event_node.target
                    )
                    if classification_is_sensitive(previous_classification):
                        unsafe_composite_owners.update(
                            owner
                            for owner in namedexpr_composite_owners.get(
                                id(event_node), []
                            )
                            if owner_reads_rebound_name_first(
                                owner, event_node
                            )
                        )
                elif (
                    "assign",
                    id(event_node),
                    None,
                ) in unsafe_composite_owners:
                    return True
                unsupported_target = False
                if isinstance(event_node, ast.Assign):
                    pairs = []
                    for target in event_node.targets:
                        target_pairs = _assignment_alias_pairs(
                            target, event_node.value
                        )
                        if target_pairs is not None:
                            pairs.extend(target_pairs)
                        else:
                            unsupported_target = True
                elif isinstance(event_node, ast.NamedExpr):
                    pairs = [(event_node.target, event_node.value)]
                else:
                    if not isinstance(event_node, ast.AnnAssign):
                        continue
                    pairs = (
                        [(event_node.target, event_node.value)]
                        if event_node.value is not None
                        and isinstance(event_node.target, ast.Name)
                        else []
                    )
                    unsupported_target = not bool(pairs)
                escaped_targets = callable_targets_in_value(event_node.value)
                escaped_sensitive = has_noncallable_sensitive_identity_in_value(
                    event_node.value
                )
                directly_bound_targets: set[int] = set()
                has_unbound_sensitive = False
                value_sensitivity: dict[int, bool] = {}
                for _, value in pairs:
                    classification = classify_scope_alias(value)
                    if classification[4]:
                        directly_bound_targets.update(classification[4])
                    value_is_sensitive = value_sensitivity.get(id(value))
                    if value_is_sensitive is None:
                        value_is_sensitive = (
                            has_noncallable_sensitive_identity_in_value(value)
                        )
                        value_sensitivity[id(value)] = value_is_sensitive
                    has_unbound_sensitive = has_unbound_sensitive or (
                        value_is_sensitive
                        and not classification_is_noncallable_sensitive(
                            classification
                        )
                    )
                if unsafe_escaped_callables(
                    tuple(
                        escaped_targets.difference(directly_bound_targets)
                        if not unsupported_target
                        else escaped_targets
                    )
                ) and (
                    unsupported_target
                    or escaped_targets.difference(directly_bound_targets)
                ):
                    return True
                if escaped_sensitive and (
                    unsupported_target or has_unbound_sensitive
                ):
                    return True
                if not pairs:
                    continue
                classifications: dict[
                    int,
                    tuple[
                        bool,
                        bool,
                        bool,
                        bool,
                        frozenset[int] | None,
                        frozenset[int] | None,
                        frozenset[int] | None,
                        frozenset[int],
                    ],
                ] = {}
                for _, value in pairs:
                    if id(value) not in classifications:
                        classifications[id(value)] = classify_scope_alias(value)
                for target, value in pairs:
                    if target.id in escaping_scope_names and (
                        classification_is_sensitive(
                            classifications[id(value)]
                        )
                        or classification_is_sensitive(
                            classify_scope_alias(target)
                        )
                    ):
                        return True
                    apply_scope_alias(
                        target,
                        classifications[id(value)],
                        compound=is_compound,
                    )
            elif event_kind == "call":
                if not isinstance(event_node, ast.Call):
                    continue
                call_id = id(event_node)
                positional_classifications = {
                    index: call_positional_snapshots.get(call_id, {})[index]
                    for index, argument_value in enumerate(event_node.args)
                    if not isinstance(argument_value, ast.Starred)
                }
                keyword_classifications = {
                    call_keyword.arg: call_keyword_snapshots.get(
                        call_id, {}
                    )[index]
                    for index, call_keyword in enumerate(event_node.keywords)
                    if call_keyword.arg is not None
                }
                if any(
                    (call_id, "pos", index)
                    in call_argument_unmodeled_sensitive
                    for index in range(len(event_node.args))
                ) or any(
                    (call_id, "kw", index)
                    in call_argument_unmodeled_sensitive
                    for index in range(len(event_node.keywords))
                ):
                    return True
                output_positions = frozenset(
                    index
                    for index, classification in (
                        positional_classifications.items()
                    )
                    if classification[2]
                )
                output_keywords = frozenset(
                    name
                    for name, classification in (
                        keyword_classifications.items()
                    )
                    if classification[2]
                )
                has_noncallable_sensitive_arguments = any(
                    classification_is_noncallable_sensitive(classification)
                    for classification in (
                        *positional_classifications.values(),
                        *keyword_classifications.values(),
                    )
                )
                direct_targets: list[tuple[int, int]] = []
                function_classification = call_function_snapshots.get(
                    call_id,
                    (False, False, False, False, None, None, None, frozenset()),
                )
                if function_classification[4]:
                    direct_targets.extend(
                        (child_id, int(child_id in function_classification[7]))
                        for child_id in function_classification[4]
                    )
                indirect_targets = call_method_snapshots.get(call_id, [])
                magic_targets: list[tuple[int, int]] = []
                receiver_contexts: dict[
                    tuple[int, int], tuple[frozenset[int], bool]
                ] = {}

                def add_receiver_context(
                    target: tuple[int, int],
                    class_ids: frozenset[int],
                    receiver_is_class: bool,
                ) -> None:
                    previous = receiver_contexts.get(target)
                    if previous is not None and (
                        previous[1] != receiver_is_class
                    ):
                        raise RecipeAdaptationError(
                            "method receiver mixes class and instance identities"
                        )
                    merged_ids = class_ids.union(
                        previous[0] if previous is not None else frozenset()
                    )
                    if len(merged_ids) > 16:
                        raise RecipeAdaptationError(
                            "too many ambiguous method receiver identities"
                        )
                    receiver_contexts[target] = (
                        merged_ids,
                        receiver_is_class,
                    )

                indirect_receiver = call_receiver_snapshots.get(call_id)
                if indirect_receiver is not None:
                    for method_id, implicit in indirect_targets:
                        if not implicit:
                            continue
                        add_receiver_context(
                            (method_id, implicit),
                            indirect_receiver[0],
                            method_binding_offsets.get(method_id)
                            == frozenset({1})
                            or indirect_receiver[1],
                        )
                if function_classification[5]:
                    for class_id in function_classification[5]:
                        for magic_name in ("__new__", "__init__"):
                            for method_id in resolved_class_methods(
                                class_id, magic_name
                            ):
                                if method_id in ambiguous_decorated_methods:
                                    raise RecipeAdaptationError(
                                        "cannot safely resolve a decorated "
                                        f"{magic_name} method"
                                    )
                                descriptor_offsets = method_binding_offsets.get(
                                    method_id, frozenset()
                                )
                                if (
                                    magic_name == "__new__"
                                    and descriptor_offsets == frozenset({1})
                                ):
                                    raise RecipeAdaptationError(
                                        "cannot safely resolve a classmethod "
                                        "__new__ method"
                                    )
                                magic_implicit = (
                                    1
                                    if magic_name == "__new__"
                                    else next(iter(descriptor_offsets), 1)
                                )
                                magic_targets.append(
                                    (method_id, magic_implicit)
                                )
                                add_receiver_context(
                                    (method_id, magic_implicit),
                                    frozenset({class_id}),
                                    magic_name == "__new__"
                                    or descriptor_offsets == frozenset({1}),
                                )
                        destructor_ids = resolved_class_methods(
                            class_id, "__del__"
                        )
                        if any(
                            method_id in ambiguous_decorated_methods
                            for method_id in destructor_ids
                        ):
                            raise RecipeAdaptationError(
                                "cannot safely resolve a decorated __del__ method"
                            )
                        if unsafe_escaped_callables(tuple(destructor_ids)):
                            return True
                if function_classification[6]:
                    for class_id in function_classification[6]:
                        for method_id in resolved_class_methods(
                            class_id, "__call__"
                        ):
                            if method_id in ambiguous_decorated_methods:
                                raise RecipeAdaptationError(
                                    "cannot safely resolve a decorated "
                                    "__call__ method"
                                )
                            descriptor_offsets = method_binding_offsets.get(
                                method_id, frozenset()
                            )
                            magic_implicit = next(
                                iter(descriptor_offsets), 1
                            )
                            magic_targets.append(
                                (method_id, magic_implicit)
                            )
                            add_receiver_context(
                                (method_id, magic_implicit),
                                frozenset({class_id}),
                                descriptor_offsets == frozenset({1}),
                            )
                resolved_targets = list(
                    dict.fromkeys(
                        [*direct_targets, *indirect_targets, *magic_targets]
                    )
                )
                if (
                    not resolved_targets
                    and isinstance(event_node.func, ast.Attribute)
                    and isinstance(event_node.func.value, ast.Call)
                    and isinstance(event_node.func.value.func, ast.Name)
                    and event_node.func.value.func.id == "super"
                ):
                    return True
                escaped_callables = set().union(
                    *call_argument_escaped_targets.get(
                        call_id, {}
                    ).values()
                )
                safe_callback_builtin_callee = (
                    isinstance(event_node.func, ast.Name)
                    and event_node.func.id in {"max", "min", "sorted"}
                    and event_node.func.id not in shadowed_safe_builtin_calls
                )
                if (
                    not resolved_targets
                    and unsafe_escaped_callables(
                        tuple(escaped_callables),
                        allow_parameter_methods=safe_callback_builtin_callee,
                    )
                ):
                    return True
                if any(
                    isinstance(argument_value, ast.Starred)
                    and unsafe_escaped_callables(
                        tuple(
                            call_argument_escaped_targets.get(
                                call_id, {}
                            ).get(("pos", index), frozenset())
                        )
                    )
                    for index, argument_value in enumerate(event_node.args)
                ) or any(
                    call_keyword.arg is None
                    and unsafe_escaped_callables(
                        tuple(
                            call_argument_escaped_targets.get(
                                call_id, {}
                            ).get(("kw", index), frozenset())
                        )
                    )
                    for index, call_keyword in enumerate(event_node.keywords)
                ):
                    return True
                for child_id, implicit in resolved_targets:
                    if child_id in ambiguous_decorated_callables:
                        raise RecipeAdaptationError(
                            "cannot safely resolve a decorated callable"
                        )
                    is_external = (
                        (child_id, implicit) in indirect_targets
                        or (child_id, implicit) in magic_targets
                        or child_id not in local_child_ids
                    )
                    runtime_store = (
                        external_runtime_bindings
                        if is_external
                        else child_runtime_bindings
                    )
                    call_store = external_calls if is_external else calls_by_child
                    callable_store = (
                        external_callable_bindings
                        if is_external
                        else child_callable_bindings
                    )
                    bound_callable_store = (
                        external_bound_callable_bindings
                        if is_external
                        else child_bound_callable_bindings
                    )
                    callable_node = callable_nodes.get(child_id)
                    if callable_node is None:
                        continue
                    target_parameter_names = callable_parameter_names(
                        callable_node
                    )
                    receiver_context = receiver_contexts.get(
                        (child_id, implicit)
                    )
                    if (
                        implicit
                        and receiver_context is None
                        and uses_implicit_receiver_dispatch(callable_node)
                    ):
                        return True
                    remember_runtime(
                        runtime_store,
                        child_id,
                        target_parameter_names,
                    )
                    if implicit and receiver_context is not None:
                        receiver_parameter = parameter_name_for_position(
                            callable_node,
                            -1,
                            implicit=implicit,
                        )
                        if receiver_parameter is not None:
                            receiver_ids, receiver_is_class = receiver_context
                            remember_parameter_binding(
                                runtime_store,
                                callable_store,
                                bound_callable_store,
                                child_id,
                                receiver_parameter,
                                (
                                    False,
                                    False,
                                    False,
                                    False,
                                    None,
                                    receiver_ids
                                    if receiver_is_class
                                    else None,
                                    None
                                    if receiver_is_class
                                    else receiver_ids,
                                    frozenset(),
                                ),
                            )
                    call_store.setdefault(child_id, []).append(
                        (
                            event_node,
                            output_positions,
                            output_keywords,
                            implicit,
                        )
                    )
                    for called_name in directly_called_names(callable_node):
                        if called_name in target_parameter_names:
                            continue
                        visible_targets = callable_aliases.get(
                            called_name, frozenset()
                        )
                        if visible_targets:
                            remember_callable_binding(
                                callable_store,
                                child_id,
                                called_name,
                                visible_targets,
                            )
                            visible_bound_targets = (
                                bound_callable_aliases.get(
                                    called_name, frozenset()
                                ).intersection(visible_targets)
                            )
                            if visible_bound_targets:
                                remember_callable_binding(
                                    bound_callable_store,
                                    child_id,
                                    called_name,
                                    visible_bound_targets,
                                )
                        visible_classes = class_aliases.get(
                            called_name, frozenset()
                        )
                        if visible_classes:
                            remember_identity_binding(
                                child_class_bindings,
                                child_id,
                                called_name,
                                visible_classes,
                                "class",
                            )
                        visible_instances = instance_aliases.get(
                            called_name, frozenset()
                        )
                        if visible_instances:
                            remember_identity_binding(
                                child_instance_bindings,
                                child_id,
                                called_name,
                                visible_instances,
                                "instance",
                            )
                    injected_parameters = {
                        parameter_name
                        for position in output_positions
                        if (
                            parameter_name := parameter_name_for_position(
                                callable_node,
                                position,
                                implicit=implicit,
                            )
                        )
                        is not None
                    }
                    injected_parameters.update(
                        name
                        for name in output_keywords
                        if name in target_parameter_names
                    )
                    if injected_parameters.intersection(
                        invoked_parameters(callable_node)
                    ):
                        return True
                    if isinstance(
                        callable_node, (ast.FunctionDef, ast.AsyncFunctionDef)
                    ):
                        recursive_targets = callable_aliases.get(
                            callable_node.name, frozenset()
                        )
                        if child_id in recursive_targets:
                            remember_callable_binding(
                                callable_store,
                                child_id,
                                callable_node.name,
                                recursive_targets,
                            )
                    elif isinstance(event_node.func, ast.Name):
                        recursive_targets = callable_aliases.get(
                            event_node.func.id, frozenset()
                        )
                        remember_callable_binding(
                            callable_store,
                            child_id,
                            event_node.func.id,
                            recursive_targets,
                        )
                    for position, argument_value in enumerate(event_node.args):
                        if isinstance(argument_value, ast.Starred):
                            continue
                        parameter_name = parameter_name_for_position(
                            callable_node, position, implicit=implicit
                        )
                        if parameter_name is not None:
                            if (
                                isinstance(
                                    callable_node,
                                    (
                                        ast.FunctionDef,
                                        ast.AsyncFunctionDef,
                                        ast.Lambda,
                                    ),
                                )
                                and callable_node.args.vararg is not None
                                and parameter_name
                                == callable_node.args.vararg.arg
                                and classification_is_sensitive(
                                    positional_classifications[position]
                                )
                            ):
                                return True
                            remember_parameter_binding(
                                runtime_store,
                                callable_store,
                                bound_callable_store,
                                child_id,
                                parameter_name,
                                positional_classifications[position],
                            )
                    valid_parameter_names = target_parameter_names
                    for call_keyword in event_node.keywords:
                        if (
                            call_keyword.arg not in valid_parameter_names
                            or call_keyword.arg is None
                        ):
                            if (
                                call_keyword.arg is not None
                                and isinstance(
                                    callable_node,
                                    (
                                        ast.FunctionDef,
                                        ast.AsyncFunctionDef,
                                        ast.Lambda,
                                    ),
                                )
                                and callable_node.args.kwarg is not None
                                and classification_is_sensitive(
                                    keyword_classifications[
                                        call_keyword.arg
                                    ]
                                )
                            ):
                                return True
                            continue
                        remember_parameter_binding(
                            runtime_store,
                            callable_store,
                            bound_callable_store,
                            child_id,
                            call_keyword.arg,
                            keyword_classifications[call_keyword.arg],
                        )
                    for parameter_name, classification in (
                        callable_default_bindings.get(child_id, {}).items()
                    ):
                        if not call_supplies_parameter(
                            callable_node,
                            event_node,
                            parameter_name,
                            implicit=implicit,
                        ):
                            if (
                                child_id,
                                parameter_name,
                            ) in unmodeled_sensitive_defaults:
                                return True
                            remember_parameter_binding(
                                runtime_store,
                                callable_store,
                                bound_callable_store,
                                child_id,
                                parameter_name,
                                classification,
                            )
                    if is_external:
                        runtime = runtime_store[child_id]
                        demand_bindings: _OutputBindings = (
                            set(runtime[0]),
                            set(runtime[1]),
                            set(runtime[2]),
                            set(runtime[3]),
                            set(),
                            set(),
                        )
                        demand_aliases = set(runtime[4])
                        visible_names = directly_called_names(callable_node).difference(
                            target_parameter_names
                        )
                        demand_classes = dict(
                            child_class_bindings.get(child_id, {})
                        )
                        demand_classes.update(
                            {
                                name: class_aliases[name]
                                for name in visible_names
                                if name in class_aliases
                            }
                        )
                        demand_instances = dict(
                            child_instance_bindings.get(child_id, {})
                        )
                        demand_instances.update(
                            {
                                name: instance_aliases[name]
                                for name in visible_names
                                if name in instance_aliases
                            }
                        )
                        demand_callables = callable_store.get(child_id, {})
                        demand_bound_callables = bound_callable_store.get(
                            child_id, {}
                        )
                        context_key: tuple[object, ...] = (
                            child_id,
                            *(frozenset(names) for names in demand_bindings[:4]),
                            frozenset(demand_aliases),
                            tuple(
                                sorted(
                                    (name, tuple(sorted(targets)))
                                    for name, targets in demand_callables.items()
                                )
                            ),
                            tuple(
                                sorted(
                                    (name, tuple(sorted(targets)))
                                    for name, targets in (
                                        demand_bound_callables.items()
                                    )
                                )
                            ),
                            tuple(
                                sorted(
                                    (name, tuple(sorted(targets)))
                                    for name, targets in demand_classes.items()
                                )
                            ),
                            tuple(
                                sorted(
                                    (name, tuple(sorted(targets)))
                                    for name, targets in demand_instances.items()
                                )
                            ),
                        )
                        cached_result = on_demand_cache.get(context_key)
                        if cached_result:
                            return True
                        if cached_result is False:
                            continue
                        if child_id in on_demand_in_progress:
                            continue
                        context_count = on_demand_context_counts.get(child_id, 0)
                        if context_count >= _MAX_CALLABLE_CONTEXTS:
                            raise RecipeAdaptationError(
                                "callable has too many distinct output contexts"
                            )
                        on_demand_context_counts[child_id] = context_count + 1
                        demand_nodes: Sequence[ast.AST]
                        if isinstance(callable_node, ast.Lambda):
                            demand_nodes = [callable_node.body]
                        else:
                            demand_nodes = callable_node.body
                        on_demand_in_progress.add(child_id)
                        try:
                            found_output = analyse_scope(
                                demand_nodes,
                                demand_bindings,
                                demand_aliases,
                                demand_callables,
                                demand_bound_callables,
                                demand_classes,
                                demand_instances,
                                check_direct_calls=True,
                                implicit_return=isinstance(
                                    callable_node, ast.Lambda
                                ),
                            )
                            on_demand_cache[context_key] = found_output
                            if found_output:
                                return True
                        finally:
                            on_demand_in_progress.discard(child_id)
                if (
                    has_noncallable_sensitive_arguments
                    and not resolved_targets
                    and not function_classification[2]
                ):
                    return True
                is_output_call = function_classification[2]
                if is_output_call and (
                    check_direct_calls
                    or is_compound
                    or id(event_node) not in direct_call_ids
                ):
                    return True
            check_output_binding_limit()
        for child, defaults, parameter_names in child_scopes:
            child_id = id(child)
            if (
                isinstance(child, ast.ClassDef)
                and child_id in analysed_class_bodies
            ):
                continue
            definition_bindings = child_definition_bindings.get(
                child_id, (set(), set(), set(), set(), set())
            )
            runtime_states = [
                state
                for state in (
                    child_runtime_bindings.get(child_id),
                    external_runtime_bindings.get(child_id),
                )
                if state is not None
            ]
            if isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
            ) and not runtime_states:
                continue
            runtime_bindings = None
            if runtime_states:
                runtime_bindings = tuple(
                    set().union(*(state[index] for state in runtime_states))
                    for index in range(5)
                )
                if len(set().union(*runtime_bindings)) > _MAX_OUTPUT_BINDINGS:
                    raise RecipeAdaptationError(
                        "child scope sees too many output-related aliases"
                    )
            selected_bindings = (
                definition_bindings
                if isinstance(child, ast.ClassDef)
                or runtime_bindings is None
                else runtime_bindings
            )
            child_aliases = set(selected_bindings[4])
            child_bindings: _OutputBindings = (
                set(selected_bindings[0]),
                set(selected_bindings[1]),
                set(selected_bindings[2]),
                set(selected_bindings[3]),
                set(),
                set(),
            )
            inherited_child_callables = dict(
                child_callable_bindings.get(child_id, {})
            )
            for name, targets in external_callable_bindings.get(
                child_id, {}
            ).items():
                merged_targets = inherited_child_callables.get(
                    name, frozenset()
                ).union(targets)
                if len(merged_targets) > 16:
                    raise RecipeAdaptationError(
                        "too many ambiguous callable parameter aliases"
                    )
                inherited_child_callables[name] = merged_targets
            inherited_child_bound_callables = dict(
                child_bound_callable_bindings.get(child_id, {})
            )
            for name, targets in external_bound_callable_bindings.get(
                child_id, {}
            ).items():
                merged_targets = inherited_child_bound_callables.get(
                    name, frozenset()
                ).union(targets)
                if len(merged_targets) > 16:
                    raise RecipeAdaptationError(
                        "too many ambiguous bound callable aliases"
                    )
                inherited_child_bound_callables[name] = merged_targets
            child_nodes: Sequence[ast.AST]
            if isinstance(child, ast.Lambda):
                child_nodes = [child.body]
            else:
                child_nodes = child.body
            if analyse_scope(
                child_nodes,
                child_bindings,
                child_aliases,
                inherited_child_callables,
                inherited_child_bound_callables,
                child_class_bindings.get(child_id, {}),
                child_instance_bindings.get(child_id, {}),
                check_direct_calls=True,
                implicit_return=isinstance(child, ast.Lambda),
                annotations_are_evaluated=isinstance(child, ast.ClassDef),
            ):
                return True
        return False

    return analyse_scope(
        tree.body,
        bindings,
        set(),
        {},
        {},
        {},
        {},
        check_direct_calls=False,
        annotations_are_evaluated=True,
    )


def _defer_final_outputs(tree: ast.Module, result_name: str) -> list[ast.stmt]:
    bindings = _cadquery_export_bindings(tree)
    show_aliases = bindings[3]
    historical_show_calls = bindings[5]

    initial_bindings: _OutputBindings = (
        set(),
        set(),
        set(),
        {"show_object"},
        set(),
        set(),
    )
    if _has_nested_output_alias_call(tree, initial_bindings):
        raise RecipeAdaptationError(
            "cannot safely reorder an output call from a nested recipe scope"
        )

    def is_output_call(call: ast.Call) -> bool:
        return _is_cadquery_export(call, bindings) or _is_result_show(
            call, result_name, show_aliases, historical_show_calls
        )

    direct_indexes: list[int] = []
    direct_calls: list[ast.Call] = []
    for index, statement in enumerate(tree.body):
        if (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Call)
            and is_output_call(statement.value)
        ):
            direct_indexes.append(index)
            direct_calls.append(statement.value)

    collector = _ModuleCallCollector({})
    collector.visit(tree)
    output_calls = [call for call in collector.calls if is_output_call(call)]
    module_call_ids = {id(call) for call in collector.calls}
    nested_outputs = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and is_output_call(node)
        and id(node) not in module_call_ids
    ]
    if nested_outputs:
        raise RecipeAdaptationError(
            "cannot safely reorder an output call from a nested recipe scope"
        )
    if len(output_calls) != len(direct_calls):
        raise RecipeAdaptationError(
            "cannot safely reorder a nested or conditional recipe output"
        )
    if sum(
        _is_result_show(
            call, result_name, show_aliases, historical_show_calls
        )
        for call in direct_calls
    ) > 1:
        raise RecipeAdaptationError("cannot safely reorder multiple show_object calls")
    expected_indexes = list(range(len(tree.body) - len(direct_indexes), len(tree.body)))
    if direct_indexes != expected_indexes:
        raise RecipeAdaptationError(
            "recipe output calls must form one contiguous final block"
        )
    if not direct_indexes:
        return []
    deferred = tree.body[direct_indexes[0] :]
    del tree.body[direct_indexes[0] :]
    return deferred


def _used_identifiers(tree: ast.AST) -> set[str]:
    used: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.arg):
            used.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            used.add(node.name)
        elif isinstance(node, ast.alias):
            used.add(node.asname or node.name.partition(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            used.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            used.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            used.add(node.rest)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            used.update(node.names)
    return used


def _unique_identifier(tree: ast.AST, base: str) -> str:
    used = _used_identifiers(tree)
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _merge_parameter_source(
    target: dict[str, Any],
    source: object,
    source_name: str,
    literal_budget: list[int],
) -> None:
    if source is None:
        return
    if not isinstance(source, Mapping):
        raise InvalidParameterError(f"{source_name} must be a mapping")
    raw_items: list[tuple[object, Any]] = []
    for raw_name, value in source.items():
        raw_items.append((raw_name, value))
        if len(raw_items) > _MAX_PARAMETER_COUNT:
            raise InvalidParameterError(
                f"{source_name} exceeds the safe parameter-count limit"
            )
    if any(not isinstance(raw_name, str) for raw_name, _ in raw_items):
        raise InvalidParameterError(f"{source_name} parameter names must be strings")
    normalised_items: list[tuple[str, Any]] = []
    for raw_name, value in sorted(raw_items, key=lambda item: str(item[0])):
        name = _validate_name(raw_name)
        _literal(
            value,
            path=f"{source_name} parameter {name!r}",
            _budget=literal_budget,
        )
        normalised_items.append((name, value))
    if len({name for name, _ in normalised_items}) != len(normalised_items):
        raise InvalidParameterError(
            f"{source_name} contains duplicate parameter names"
        )
    for name, value in normalised_items:
        if name in target and target[name] != value:
            raise InvalidParameterError(
                f"conflicting values supplied for parameter {name!r}"
            )
        target[name] = value
    if len(target) > _MAX_PARAMETER_COUNT:
        raise InvalidParameterError("adaptation exceeds the safe parameter-count limit")


def _combine_transform_inputs(
    transforms: Mapping[str, Any] | None,
    transform: Mapping[str, Any] | None,
    *,
    coordinate_translation: object | None,
    translation: object | None,
    rotation: object | None,
    rotations: object | None,
    mirror: object | None,
    mirrors: object | None,
) -> Mapping[str, Any] | None:
    if transforms is not None and transform is not None:
        raise RecipeAdaptationError("use either 'transform' or 'transforms', not both")
    supplied = transforms if transforms is not None else transform
    if supplied is not None and not isinstance(supplied, Mapping):
        raise RecipeAdaptationError("transform options must be a mapping")
    combined: dict[str, Any] = {}
    if supplied is not None:
        for index, (key, value) in enumerate(supplied.items()):
            if index >= _MAX_TRANSFORM_OPTIONS:
                raise RecipeAdaptationError("too many transform options")
            if type(key) is not str:
                raise RecipeAdaptationError(
                    "transform option names must be plain strings"
                )
            if key in combined:
                raise RecipeAdaptationError(
                    f"transform option {key!r} was supplied more than once"
                )
            combined[key] = value

    if coordinate_translation is not None and translation is not None:
        raise RecipeAdaptationError(
            "coordinate vector and translation cannot both be supplied"
        )
    direct_translation = (
        translation if translation is not None else coordinate_translation
    )
    if direct_translation is not None:
        if {"translate", "translation"}.intersection(combined):
            raise RecipeAdaptationError("translation was supplied more than once")
        combined["translation"] = direct_translation

    if rotation is not None and rotations is not None:
        raise RecipeAdaptationError("use either 'rotation' or 'rotations', not both")
    if rotation is not None or rotations is not None:
        if {"rotate", "rotations"}.intersection(combined):
            raise RecipeAdaptationError("rotation was supplied more than once")
        if rotation is not None:
            combined["rotate"] = rotation
        else:
            combined["rotations"] = rotations

    if mirror is not None and mirrors is not None:
        raise RecipeAdaptationError("use either 'mirror' or 'mirrors', not both")
    if mirror is not None or mirrors is not None:
        if {"mirror", "mirrors"}.intersection(combined):
            raise RecipeAdaptationError("mirror was supplied more than once")
        if mirror is not None:
            combined["mirror"] = mirror
        else:
            combined["mirrors"] = mirrors

    if supplied is None and not combined:
        return None
    return combined


def _validate_translated_coordinates(
    coordinates: Mapping[str, Any] | Sequence[int | float] | None,
    transforms: Mapping[str, Any] | None,
) -> None:
    if not isinstance(coordinates, Mapping) or not transforms:
        return
    if {"mirror", "mirrors", "rotate", "rotations"}.intersection(transforms):
        return
    translation_value = transforms.get("translation", transforms.get("translate"))
    if translation_value is None:
        return
    translation = _vector(translation_value, "translation")
    for coordinate_name, coordinate in coordinates.items():
        if coordinate_name in {"x", "y", "z"} and type(coordinate) in {int, float}:
            component_indexes = (("x", "y", "z").index(coordinate_name),)
            coordinate_components = (coordinate,)
        elif type(coordinate) in {list, tuple} and len(coordinate) in {2, 3}:
            component_indexes = tuple(range(len(coordinate)))
            coordinate_components = coordinate
        else:
            continue
        for component_index, component in zip(
            component_indexes, coordinate_components, strict=True
        ):
            translated = float(component) + float(translation[component_index])
            if not math.isfinite(translated):
                raise InvalidParameterError(
                    f"translated coordinate {coordinate_name!r} is outside "
                    "CadQuery range"
                )


def _validate_untrusted_source(source: str, phase: str) -> None:
    try:
        validate_source(source, policy="untrusted_recipe")
    except SourcePolicyError as exc:
        raise RecipeSourcePolicyError(phase, exc) from exc


def _build_entry_point(tree: ast.Module) -> ast.FunctionDef:
    builds = [
        statement
        for statement in tree.body
        if isinstance(statement, ast.FunctionDef) and statement.name == "build"
    ]
    if len(builds) != 1:
        # The source-policy gate normally reports this first. Keep the adapter
        # fail-closed if its contract ever changes independently.
        raise RecipeAdaptationError(
            "recipe must contain exactly one module-scope build(params) function"
        )
    return builds[0]


def _bound_names(target: ast.AST) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Starred):
        return _bound_names(target.value)
    if isinstance(target, (ast.List, ast.Tuple)):
        names: set[str] = set()
        for element in target.elts:
            names.update(_bound_names(element))
        return names
    return set()


def _params_key(node: ast.AST) -> str | None:
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
        and node.value.id == "params"
        and isinstance(node.slice, ast.Constant)
        and type(node.slice.value) is str
    ):
        return None
    return node.slice.value


class _BuildSiteCollector(ast.NodeVisitor):
    """Inventory policy-safe parameter sites without entering nested scopes."""

    def __init__(self, parameter_names: frozenset[str]) -> None:
        self.parameter_names = parameter_names
        self.direct: set[str] = set()
        self.local_counts: dict[str, int] = {}
        self.keyword_counts: dict[str, int] = {}

    def _record_targets(self, targets: Sequence[ast.AST]) -> None:
        for target in targets:
            for name in _bound_names(target).intersection(self.parameter_names):
                self.local_counts[name] = self.local_counts.get(name, 0) + 1

    def visit_Subscript(self, node: ast.Subscript) -> None:
        key = _params_key(node)
        if key in self.parameter_names:
            self.direct.add(key)
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        self._record_targets(node.targets)
        self.visit(node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record_targets((node.target,))
        if node.value is not None:
            self.visit(node.value)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        # Augmented assignment consumes an established value; it is not a
        # second parameter definition and must not make that definition
        # ambiguous.
        self.visit(node.value)

    def visit_keyword(self, node: ast.keyword) -> None:
        if node.arg in self.parameter_names:
            assert node.arg is not None
            self.keyword_counts[node.arg] = self.keyword_counts.get(node.arg, 0) + 1
        self.visit(node.value)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return


def _is_literal_expression(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, RecursionError):
        return False
    return True


class _BuildParameterRewriter(ast.NodeTransformer):
    """Substitute inert parameter sites inside the admitted build body."""

    def __init__(
        self,
        parameters: Mapping[str, Any],
        sites: _BuildSiteCollector,
    ) -> None:
        self.parameters = parameters
        self.sites = sites
        self.matched: set[str] = set()

    def _replacement(self, name: str, old: ast.AST) -> ast.expr:
        self.matched.add(name)
        return ast.copy_location(
            _literal(self.parameters[name], path=f"parameter {name!r}"), old
        )

    def visit_Subscript(self, node: ast.Subscript) -> ast.AST:
        node = self.generic_visit(node)
        assert isinstance(node, ast.Subscript)
        key = _params_key(node)
        if key in self.parameters:
            return self._replacement(key, node)
        return node

    def _rewrite_unpack_value(
        self, target: ast.AST, value: ast.expr
    ) -> ast.expr:
        if isinstance(target, ast.Name):
            name = target.id
            if name in self.parameters and name not in self.sites.direct:
                if not _is_literal_expression(value):
                    return value
                return self._replacement(name, value)
            return value
        if isinstance(target, ast.Starred):
            if _bound_names(target).intersection(self.parameters):
                raise AmbiguousParameterError(
                    "starred parameter unpacking cannot be adapted unambiguously"
                )
            return value
        if not isinstance(target, (ast.List, ast.Tuple)):
            return value
        if not isinstance(value, (ast.List, ast.Tuple)) or len(target.elts) != len(
            value.elts
        ):
            return value
        rewritten = [
            self._rewrite_unpack_value(target_item, value_item)
            for target_item, value_item in zip(
                target.elts, value.elts, strict=True
            )
        ]
        value.elts = rewritten
        return value

    def visit_Assign(self, node: ast.Assign) -> ast.AST:
        node.value = self.visit(node.value)
        requested_targets = set().union(
            *(_bound_names(target) for target in node.targets)
        ).intersection(self.parameters)
        requested_targets.difference_update(self.sites.direct)
        if requested_targets and len(node.targets) != 1:
            raise AmbiguousParameterError(
                "chained parameter assignments cannot be adapted unambiguously"
            )
        if len(node.targets) == 1:
            node.value = self._rewrite_unpack_value(node.targets[0], node.value)
        return node

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
        if node.value is not None:
            node.value = self.visit(node.value)
            node.value = self._rewrite_unpack_value(node.target, node.value)
        return node

    def visit_keyword(self, node: ast.keyword) -> ast.AST:
        node.value = self.visit(node.value)
        name = node.arg
        if (
            name in self.parameters
            and name not in self.sites.direct
            and not self.sites.local_counts.get(name, 0)
            and _is_literal_expression(node.value)
        ):
            assert name is not None
            node.value = self._replacement(name, node.value)
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        return node


class _TransformRootRewriter(ast.NodeTransformer):
    def __init__(self, root_name: str, replacement: ast.expr) -> None:
        self.root_name = root_name
        self.replacement = replacement

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if isinstance(node.ctx, ast.Load) and node.id == self.root_name:
            return ast.copy_location(self.replacement, node)
        return node


class _BuildReturnTransformer(ast.NodeTransformer):
    def __init__(
        self,
        root_name: str,
        transforms: Mapping[str, Any],
    ) -> None:
        self.root_name = root_name
        self.transforms = transforms
        self.count = 0

    def visit_Return(self, node: ast.Return) -> ast.AST:
        if node.value is None:
            return node
        value = self.visit(node.value)
        template = _transform_expression(self.root_name, self.transforms)
        transformed = _TransformRootRewriter(self.root_name, value).visit(template)
        assert isinstance(transformed, ast.expr)
        node.value = ast.copy_location(transformed, node.value)
        self.count += 1
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return node

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        return node


def _rewrite_build_parameters(
    build: ast.FunctionDef,
    parameters: Mapping[str, Any],
) -> set[str]:
    names = frozenset(parameters)
    sites = _BuildSiteCollector(names)
    for statement in build.body:
        sites.visit(statement)
    for name in names.difference(sites.direct):
        local_count = sites.local_counts.get(name, 0)
        keyword_count = sites.keyword_counts.get(name, 0)
        if local_count > 1:
            raise AmbiguousParameterError(
                f"parameter {name!r} has {local_count} independent build bindings"
            )
        if local_count == 0 and keyword_count > 1:
            raise AmbiguousParameterError(
                f"parameter {name!r} has {keyword_count} independent call bindings"
            )
    rewriter = _BuildParameterRewriter(parameters, sites)
    build.body = [rewriter.visit(statement) for statement in build.body]
    return rewriter.matched


def _rewrite_build_returns(
    tree: ast.Module,
    build: ast.FunctionDef,
    transforms: Mapping[str, Any],
) -> None:
    normalised = _normalise_transforms(transforms)
    if normalised.get("mirrors"):
        raise RecipeAdaptationError(
            "3D mirror adaptation is not admitted by untrusted_recipe policy"
        )
    root_name = _unique_identifier(tree, "_lattice_transform_root")
    probe = _transform_expression(root_name, transforms)
    if isinstance(probe, ast.Name) and probe.id == root_name:
        return
    transformer = _BuildReturnTransformer(root_name, transforms)
    build.body = [transformer.visit(statement) for statement in build.body]
    if transformer.count == 0:
        raise RecipeAdaptationError("build(params) has no return value to transform")


def adapt_recipe(
    source: str,
    parameters: Mapping[str, Any] | None = None,
    *,
    dimensions: Mapping[str, Any] | None = None,
    coordinates: Mapping[str, Any] | Sequence[int | float] | None = None,
    clearances: Mapping[str, Any] | int | float | None = None,
    screw_size: str | int | float | None = None,
    fastener_style: str | None = None,
    hole_style: str | None = None,
    hardware_resolver: HardwareResolver | None = None,
    transform: Mapping[str, Any] | None = None,
    transforms: Mapping[str, Any] | None = None,
    translation: Sequence[int | float] | None = None,
    rotation: object | None = None,
    rotations: Sequence[object] | None = None,
    mirror: object | None = None,
    mirrors: Sequence[object] | None = None,
    result_variable: str = "result",
    export_path: str | os.PathLike[str] | None = None,
    export_format: str | None = None,
    strict: bool = True,
    wrap_errors: bool = False,
    filename: str | os.PathLike[str] = "<recipe>",
) -> str:
    """Adapt an admitted ``build(params)`` recipe without executing it.

    Literal substitutions and transforms are made only inside ``build``. Both
    the original and generated source must pass the ``untrusted_recipe`` policy.
    Filesystem export and injected exception wrappers are intentionally outside
    this API's trust contract.
    """
    if not isinstance(strict, bool):
        raise RecipeAdaptationError("strict must be a boolean")
    if not isinstance(wrap_errors, bool):
        raise RecipeAdaptationError("wrap_errors must be a boolean")
    if wrap_errors:
        raise RecipeAdaptationError(
            "wrap_errors is unavailable for untrusted_recipe adaptation"
        )
    filename = _path_text(filename, "filename")
    result_name = _validate_name(result_variable)
    if result_name != "result":
        raise RecipeAdaptationError(
            "result_variable is unavailable for build(params) recipe adaptation"
        )
    if export_path is not None or export_format is not None:
        raise RecipeAdaptationError(
            "recipe exports are unavailable for untrusted_recipe adaptation"
        )
    _validate_untrusted_source(source, "original")
    tree = _parse(source, filename)
    build = _build_entry_point(tree)
    validated: dict[str, Any] = {}
    literal_budget = [0]
    _merge_parameter_source(validated, parameters, "parameters", literal_budget)
    _merge_parameter_source(validated, dimensions, "dimensions", literal_budget)
    coordinate_translation: object | None = None
    if isinstance(coordinates, Mapping):
        coordinate_values: dict[str, Any] = {}
        for index, (coordinate_name, coordinate_value) in enumerate(
            coordinates.items()
        ):
            if index >= _MAX_PARAMETER_COUNT:
                raise InvalidParameterError(
                    "coordinates exceeds the safe parameter-count limit"
                )
            normalised_coordinate_name = _validate_name(coordinate_name)
            _validate_coordinate_value(
                coordinate_value, f"coordinate {normalised_coordinate_name!r}"
            )
            if normalised_coordinate_name in coordinate_values:
                raise InvalidParameterError(
                    f"coordinate {normalised_coordinate_name!r} was supplied twice"
                )
            coordinate_values[normalised_coordinate_name] = coordinate_value
        coordinates = coordinate_values
        _merge_parameter_source(
            validated, coordinates, "coordinates", literal_budget
        )
    elif coordinates is not None:
        coordinate_translation = coordinates
    if isinstance(clearances, Mapping) or clearances is None:
        _merge_parameter_source(
            validated, clearances, "clearances", literal_budget
        )
    else:
        _merge_parameter_source(
            validated, {"clearance": clearances}, "clearances", literal_budget
        )
    selector_arguments = {
        "screw_size": screw_size,
        "fastener_style": fastener_style,
        "hole_style": hole_style,
    }
    for selector_name, selector_value in selector_arguments.items():
        if selector_value is None:
            continue
        if selector_name in validated and _normalise_selector(
            selector_name, validated[selector_name]
        ) != _normalise_selector(selector_name, selector_value):
            raise HardwareResolutionError(
                f"conflicting values supplied for {selector_name!r}"
            )
        if selector_name not in validated:
            _literal(
                selector_value,
                path=f"hardware selector {selector_name!r}",
                _budget=literal_budget,
            )
        validated[selector_name] = selector_value
    transforms = _combine_transform_inputs(
        transforms,
        transform,
        coordinate_translation=coordinate_translation,
        translation=translation,
        rotation=rotation,
        rotations=rotations,
        mirror=mirror,
        mirrors=mirrors,
    )
    _validate_translated_coordinates(coordinates, transforms)
    if len(validated) > _MAX_PARAMETER_COUNT:
        raise InvalidParameterError("adaptation exceeds the safe parameter-count limit")
    validated = _snapshot_parameters(validated)
    for selector_name in sorted(_HARDWARE_SELECTORS.intersection(validated)):
        _normalise_selector(selector_name, validated[selector_name])
    _validate_geometry_parameters(validated, require_style_complete=False)

    merged, resolved_hardware_names = _merge_hardware(
        validated, hardware_resolver, literal_budget
    )
    if len(merged) > _MAX_PARAMETER_COUNT:
        raise InvalidParameterError("adaptation exceeds the safe parameter-count limit")
    merged = _snapshot_parameters(merged)
    _validate_geometry_parameters(merged)
    matched = _rewrite_build_parameters(build, merged)
    if strict:
        required_matches = set(merged).difference(_HARDWARE_SELECTORS)
        unknown = sorted(required_matches.difference(matched))
        if unknown:
            raise UnknownParameterError(
                "recipe does not define requested parameter(s): " + ", ".join(unknown)
            )
    if (
        strict
        and resolved_hardware_names
        and not resolved_hardware_names.intersection(matched)
    ):
        raise UnknownParameterError(
            "recipe does not expose a parameter returned by hardware_resolver"
        )
    if transforms:
        _rewrite_build_returns(tree, build, transforms)

    try:
        ast.fix_missing_locations(tree)
        output = ast.unparse(tree).rstrip() + "\n"
        generated = ast.parse(
            output, filename=filename, mode="exec", type_comments=True
        )
        compile(generated, filename, "exec")
    except (SyntaxError, ValueError, TypeError, RecursionError) as exc:
        raise RecipeParseError(f"adaptation produced invalid Python: {exc}") from exc
    _validate_untrusted_source(output, "adapted")
    return output


__all__ = [
    "AmbiguousParameterError",
    "HardwareResolver",
    "HardwareResolutionError",
    "InvalidParameterError",
    "RecipeAdaptationError",
    "RecipeParseError",
    "RecipeSourcePolicyError",
    "UnknownParameterError",
    "adapt_recipe",
]
