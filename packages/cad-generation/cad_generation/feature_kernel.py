"""Deterministic CadQuery/OpenCascade execution for parametric solid features.

The feature kernel accepts either a plain mapping or the additive
``cad_ir.parametric.ParametricDocument`` contract.  It executes feature nodes
12--21 in dependency order, records semantic topology rather than persistent
kernel indexes, validates solid output through the public cad-runner API when
available, and can publish a hash-bound artifact bundle.

Legacy ``PartIR`` code generation remains in :mod:`cad_generation.codegen`.
"""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
import math
import os
import re
import shutil
import stat
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cad_ir.feature_helpers import (
    ContractIIIError,
    InterferenceCheckNode,
    validate_contract_iii_node,
)

from .topology import (
    SelectorResolutionError,
    resolve_semantic_selector,
    snapshot_topology,
)
from .profile_compiler import (
    PROFILE_COMPILER_ID,
    ProfileCompilationError,
    compile_sketch_profile,
)
from .feature_helpers import (
    FeatureHelperBackendError,
    build_helper_geometry,
    interference_check,
)


KERNEL_PROTOCOL_VERSION = 1
KERNEL_VERSION = "1.2.0"
MAX_DIAGNOSTIC_CHARS = 480

FEATURE_TOOL_NUMBERS = {
    "extrude": 12,
    "revolve": 13,
    "sweep": 14,
    "loft": 15,
    "hole": 16,
    "thread": 17,
    "shell": 18,
    "fillet": 19,
    "chamfer": 20,
    "pattern": 21,
}
CONTRACT_III_TOOL_NUMBERS = {
    "boss": 37,
    "hex_panel": 38,
    "port_cutout": 39,
    "tongue_groove_lip": 40,
    "standoff": 41,
    "interference_check": 42,
}


def _execution_cancelled(cancelled: Any) -> bool:
    probe = getattr(cancelled, "is_set", None)
    return bool(callable(probe) and probe())


def _raise_if_execution_cancelled(cancelled: Any) -> None:
    if _execution_cancelled(cancelled):
        raise FeatureExecutionError(
            "execution_canceled",
            "feature-plan execution was canceled",
        )
_EXECUTOR_TOOL_NUMBERS = {**FEATURE_TOOL_NUMBERS, **CONTRACT_III_TOOL_NUMBERS}
_TOOL_ALIASES = {
    "rectangular_pattern": "pattern",
    "circular_pattern": "pattern",
    "path_pattern": "pattern",
    "patterns": "pattern",
    "cad.extrude": "extrude",
    "cad.revolve": "revolve",
    "cad.sweep": "sweep",
    "cad.loft": "loft",
    "cad.hole": "hole",
    "cad.thread": "thread",
    "cad.shell": "shell",
    "cad.fillet": "fillet",
    "cad.chamfer": "chamfer",
    "cad.pattern": "pattern",
    "solid.extrude": "extrude",
    "solid.revolve": "revolve",
    "solid.sweep": "sweep",
    "solid.loft": "loft",
    "solid.hole": "hole",
    "solid.thread": "thread",
    "solid.shell": "shell",
    "solid.fillet": "fillet",
    "solid.chamfer": "chamfer",
    "solid.pattern": "pattern",
}
_TOOL_NUMBER_NAMES = {number: name for name, number in _EXECUTOR_TOOL_NUMBERS.items()}
_SAFE_GENERATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_STABLE_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
_STRUCTURAL_FEATURE_KEYS = {
    "arguments",
    "body_id",
    "dependencies",
    "frame_id",
    "id",
    "input_refs",
    "kind",
    "operation",
    "operation_explicit",
    "output_refs",
    "parameters",
    "provenance",
    "suppressed",
    "tool_id",
    "tool_version",
}


class FeatureExecutionError(RuntimeError):
    """Stable, bounded feature failure suitable for provider diagnostics."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        feature_id: str | None = None,
        details: Mapping[str, Any] | None = None,
        path: str | None = None,
    ) -> None:
        self.code = code
        self.feature_id = feature_id
        self.details = dict(details or {})
        self.path = path
        super().__init__(_bounded_text(message))


@dataclass(frozen=True, slots=True)
class FeatureDiagnostic:
    code: str
    message: str
    feature_id: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)
    path: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "details": _json_safe(self.details),
            "feature_id": self.feature_id,
            "message": _bounded_text(self.message),
            "path": self.path,
        }


@dataclass(slots=True)
class FeatureExecutionResult:
    """Provider-ready execution result; ``shape`` is intentionally runtime-only."""

    status: str
    canonical_ir: Mapping[str, Any]
    source: str
    artifacts: tuple[Mapping[str, Any], ...] = ()
    measurements: Mapping[str, Any] = field(default_factory=dict)
    topology_map: Mapping[str, Any] = field(default_factory=dict)
    preview_scene: Mapping[str, Any] = field(default_factory=dict)
    evidence: Mapping[str, Any] = field(default_factory=dict)
    provenance: Mapping[str, Any] = field(default_factory=dict)
    dfm_facts: Mapping[str, Any] = field(default_factory=dict)
    dfma_evaluation: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    diagnostics: tuple[FeatureDiagnostic, ...] = ()
    feature_modes: Mapping[str, Any] = field(default_factory=dict)
    feature_results: tuple[Mapping[str, Any], ...] = ()
    shape: Any | None = field(default=None, repr=False)

    def as_mapping(self) -> dict[str, Any]:
        """Return the JSON-safe protocol payload, excluding native geometry."""

        return {
            "artifacts": _json_safe(self.artifacts),
            "canonical_ir": _json_safe(self.canonical_ir),
            "dfm_facts": _json_safe(self.dfm_facts),
            "dfma_evaluation": _json_safe(self.dfma_evaluation),
            "diagnostics": [diagnostic.as_mapping() for diagnostic in self.diagnostics],
            "evidence": _json_safe(self.evidence),
            "feature_modes": _json_safe(self.feature_modes),
            "feature_results": _json_safe(self.feature_results),
            "measurements": _json_safe(self.measurements),
            "preview_scene": _json_safe(self.preview_scene),
            "provenance": _json_safe(self.provenance),
            "source": self.source,
            "status": self.status,
            "topology_map": _json_safe(self.topology_map),
            "warnings": list(self.warnings),
        }


@dataclass(slots=True)
class _ExecutionContext:
    cq: Any
    document: Mapping[str, Any]
    shape: Any | None = None
    body_shapes: dict[str, Any] = field(default_factory=dict)
    feature_body_ids: dict[str, str] = field(default_factory=dict)
    raw_outputs: dict[str, Any] = field(default_factory=dict)
    result_outputs: dict[str, Any] = field(default_factory=dict)
    output_modes: dict[str, str] = field(default_factory=dict)
    owner_snapshots: dict[str, Any] = field(default_factory=dict)
    selector_observations: list[Mapping[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    feature_modes: dict[str, Any] = field(default_factory=dict)
    feature_evidence: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    active_feature_id: str | None = None
    active_body_id: str | None = None
    profile_compilations: list[Mapping[str, Any]] = field(default_factory=list)


def _bounded_text(value: object) -> str:
    text = " ".join(str(value).split())
    if len(text) <= MAX_DIAGNOSTIC_CHARS:
        return text
    return text[: MAX_DIAGNOSTIC_CHARS - 3] + "..."


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite numbers are not valid feature data")
        rounded = round(value, 12)
        return 0.0 if rounded == 0.0 else rounded
    if isinstance(value, enum.Enum):
        return _json_safe(value.value)
    if dataclasses.is_dataclass(value):
        return _json_safe(dataclasses.asdict(value))
    if hasattr(value, "model_dump"):
        return _json_safe(value.model_dump(mode="json"))
    if hasattr(value, "to_dict"):
        return _json_safe(value.to_dict())
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key in sorted(value, key=str):
            if not isinstance(key, (str, int, float, bool)):
                raise TypeError("feature mappings require scalar keys")
            result[str(key)] = _json_safe(value[key])
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_safe(item) for item in value]
    raise TypeError(f"unsupported feature data type: {type(value).__name__}")


def canonicalize_feature_plan(plan: Any) -> dict[str, Any]:
    """Return a deterministic JSON-safe feature plan without mutating input."""

    canonical = _json_safe(plan)
    if not isinstance(canonical, dict):
        raise FeatureExecutionError("invalid_plan", "feature plan must be an object")
    if "document" in canonical and isinstance(canonical["document"], Mapping):
        canonical = dict(canonical["document"])
    if "features" not in canonical and "feature_nodes" in canonical:
        canonical["features"] = canonical.pop("feature_nodes")
    if "features" not in canonical and any(
        key in canonical for key in ("tool_id", "kind", "arguments", "parameters")
    ):
        if "document_id" not in canonical:
            raise FeatureExecutionError(
                "missing_document_id",
                "single-feature plans require an explicit stable document_id",
            )
        feature = dict(canonical)
        feature.pop("document_id", None)
        feature.pop("schema_version", None)
        canonical = {
            "document_id": canonical["document_id"],
            "features": [feature],
            "schema_version": canonical.get("schema_version", 1),
        }
    features = canonical.get("features")
    if not isinstance(features, list):
        raise FeatureExecutionError("invalid_plan", "feature plan requires a features array")
    document_id = canonical.get("document_id", canonical.get("id"))
    canonical["document_id"] = _require_stable_id(
        document_id,
        label="document_id",
        missing_code="missing_document_id",
    )
    canonical.setdefault("schema_version", 1)
    canonical.setdefault(
        "units",
        {
            "angle": canonical.get("canonical_angle_unit", "degree"),
            "length": canonical.get("canonical_length_unit", "mm"),
        },
    )
    canonical["features"] = [_canonical_feature(feature, index) for index, feature in enumerate(features)]
    return _json_safe(canonical)


def _canonical_feature(feature: Any, index: int) -> dict[str, Any]:
    if not isinstance(feature, Mapping):
        raise FeatureExecutionError(
            "invalid_feature", f"feature at index {index} must be an object"
        )
    result = dict(feature)
    result["id"] = _require_stable_id(
        result.get("id"),
        label=f"features[{index}].id",
        missing_code="missing_feature_id",
    )
    result["kind"] = _tool_name(result.get("kind", result.get("tool_id")), result["id"])
    if result.get("body_id") is not None:
        result["body_id"] = _require_stable_id(
            result["body_id"],
            label=f"features[{index}].body_id",
            missing_code="missing_body_id",
        )
    result.setdefault("parameters", result.get("arguments", {}))
    if not isinstance(result["parameters"], Mapping):
        raise FeatureExecutionError(
            "invalid_feature",
            "feature parameters must be an object",
            feature_id=result["id"],
        )
    parameter_operation = result["parameters"].get("operation")
    operation_explicit = (
        "operation" in result or "mode" in result or parameter_operation is not None
    )
    result.setdefault(
        "operation",
        result.get(
            "mode",
            parameter_operation if parameter_operation is not None else "new" if index == 0 else "add",
        ),
    )
    if result["operation"] == "default":
        result["operation"] = "new" if index == 0 else "add"
        operation_explicit = False
    result.setdefault("operation_explicit", operation_explicit)
    result.setdefault("dependencies", [])
    result.setdefault("input_refs", [])
    result.setdefault("output_refs", [])
    result.setdefault("provenance", {})
    result.setdefault("suppressed", False)
    return _json_safe(result)


def _require_stable_id(
    value: Any,
    *,
    label: str,
    missing_code: str,
) -> str:
    if value is None:
        raise FeatureExecutionError(missing_code, f"{label} is required")
    if not isinstance(value, str) or not _STABLE_ID.fullmatch(value):
        raise FeatureExecutionError(
            "invalid_stable_id",
            f"{label} must match {_STABLE_ID.pattern!r}",
        )
    return value


def _tool_name(value: Any, feature_id: str | None = None) -> str:
    if isinstance(value, bool) or value is None:
        raise FeatureExecutionError(
            "unsupported_feature", "feature tool_id/kind is required", feature_id=feature_id
        )
    if isinstance(value, int):
        name = _TOOL_NUMBER_NAMES.get(value)
    else:
        text = str(value).strip().lower().replace("-", "_")
        if text.isdigit():
            name = _TOOL_NUMBER_NAMES.get(int(text))
        else:
            text = text.removeprefix("lattice.cad_tools.v1.")
            name = _TOOL_ALIASES.get(text, text)
    if name not in _EXECUTOR_TOOL_NUMBERS:
        raise FeatureExecutionError(
            "unsupported_feature",
            f"feature tool {value!r} is not implemented by this kernel",
            feature_id=feature_id,
        )
    return name


def _canonical_json(value: Any) -> str:
    return json.dumps(_json_safe(value), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _plan_hash(canonical: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(canonical).encode()).hexdigest()


def generate_feature_source(plan: Any) -> str:
    """Generate deterministic controlled replay source for audit/provenance.

    Execution itself calls :func:`build_feature_shape`; this source is a frozen
    replay adapter, not arbitrary user-authored Python.
    """

    canonical = canonicalize_feature_plan(plan)
    digest = _plan_hash(canonical)
    literal = repr(canonical)
    return (
        '"""GENERATED by lattice cad_generation feature kernel; DO NOT EDIT.\n'
        f"feature_plan_sha256: {digest}\n"
        'Canonical units: mm/degrees.\n"""\n\n'
        "from cad_generation.feature_kernel import build_feature_shape\n\n"
        f"FEATURE_PLAN = {literal}\n\n"
        "def build(params):\n"
        "    return build_feature_shape(FEATURE_PLAN)\n"
    )


def _number(
    value: Any,
    name: str,
    *,
    minimum: float | None = None,
    positive: bool = False,
) -> float:
    if isinstance(value, Mapping) and "value" in value:
        value = value["value"]
    if isinstance(value, bool):
        raise FeatureExecutionError("invalid_parameter", f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise FeatureExecutionError(
            "invalid_parameter", f"{name} must be a finite number"
        ) from exc
    if not math.isfinite(number):
        raise FeatureExecutionError("invalid_parameter", f"{name} must be finite")
    if positive and number <= 0.0:
        raise FeatureExecutionError("invalid_parameter", f"{name} must be greater than zero")
    if minimum is not None and number < minimum:
        raise FeatureExecutionError(
            "invalid_parameter", f"{name} must be at least {minimum:g}"
        )
    return number


def _count(value: Any, name: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise FeatureExecutionError("invalid_parameter", f"{name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise FeatureExecutionError("invalid_parameter", f"{name} must be an integer") from exc
    if result != value or result < minimum:
        raise FeatureExecutionError(
            "invalid_parameter", f"{name} must be an integer of at least {minimum}"
        )
    return result


def _vector(value: Any, name: str, *, dimensions: int = 3) -> tuple[float, ...]:
    if isinstance(value, Mapping):
        coordinate_names = ("x", "y", "z")[:dimensions]
        if all(component in value for component in coordinate_names):
            value = tuple(value[component] for component in coordinate_names)
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise FeatureExecutionError(
            "invalid_parameter", f"{name} must have {dimensions} components"
        )
    if len(value) != dimensions:
        raise FeatureExecutionError(
            "invalid_parameter", f"{name} must have {dimensions} components"
        )
    result = tuple(_number(component, f"{name}[{index}]") for index, component in enumerate(value))
    return result


def _unit_vector(value: Any, name: str) -> tuple[float, float, float]:
    x, y, z = _vector(value, name)
    magnitude = math.sqrt(x * x + y * y + z * z)
    if magnitude <= 1.0e-12:
        raise FeatureExecutionError("invalid_parameter", f"{name} must be non-zero")
    return (x / magnitude, y / magnitude, z / magnitude)


def _feature_parameters(feature: Mapping[str, Any]) -> dict[str, Any]:
    parameters = dict(feature.get("parameters", {}))
    arguments = feature.get("arguments")
    if isinstance(arguments, Mapping):
        parameters.update(arguments)
    for key, value in feature.items():
        if key not in _STRUCTURAL_FEATURE_KEYS and key != "mode":
            parameters.setdefault(key, value)
    return parameters


def _operation(feature: Mapping[str, Any], *, default: str = "add") -> str:
    operation = str(feature.get("operation", feature.get("mode", default))).lower()
    aliases = {
        "additive": "add",
        "union": "add",
        "subtractive": "subtract",
        "cut": "subtract",
        "intersecting": "intersect",
        "intersection": "intersect",
        "replace": "new",
    }
    operation = aliases.get(operation, operation)
    if operation not in {"new", "add", "subtract", "intersect"}:
        raise FeatureExecutionError(
            "invalid_mode", f"unsupported feature operation {operation!r}"
        )
    return operation


def _cadquery(cq_module: Any | None) -> Any:
    if cq_module is not None:
        return cq_module
    try:
        import cadquery as cq  # type: ignore[import-not-found]
    except ImportError as exc:
        raise FeatureExecutionError(
            "capability_missing", "CadQuery/OpenCascade execution is unavailable"
        ) from exc
    return cq


def _plane(cq: Any, spec: Mapping[str, Any] | None = None, *, default_origin=(0.0, 0.0, 0.0), default_normal=(0.0, 0.0, 1.0)) -> Any:
    spec = spec or {}
    origin = _vector(spec.get("origin_mm", spec.get("origin", default_origin)), "frame.origin")
    normal = _unit_vector(
        spec.get("normal", spec.get("z_axis", spec.get("direction", default_normal))),
        "frame.normal",
    )
    raw_x = spec.get("x_axis", spec.get("x_direction"))
    if raw_x is None:
        reference = (1.0, 0.0, 0.0) if abs(normal[0]) < 0.9 else (0.0, 1.0, 0.0)
        dot = sum(a * b for a, b in zip(reference, normal, strict=True))
        raw_x = tuple(reference[index] - dot * normal[index] for index in range(3))
    x_axis = _unit_vector(raw_x, "frame.x_axis")
    if abs(sum(a * b for a, b in zip(x_axis, normal, strict=True))) > 1.0e-6:
        raise FeatureExecutionError(
            "invalid_frame", "frame x_axis must be perpendicular to frame normal"
        )
    return cq.Plane(origin=origin, xDir=x_axis, normal=normal)


def _lookup_named(document: Mapping[str, Any], collection: str, identifier: str) -> Mapping[str, Any]:
    values = document.get(collection, ())
    if isinstance(values, Mapping):
        result = values.get(identifier)
        if isinstance(result, Mapping):
            return result
    if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
        for value in values:
            if isinstance(value, Mapping) and str(value.get("id")) == identifier:
                return value
    raise FeatureExecutionError(
        "missing_reference", f"{collection} reference {identifier!r} does not exist"
    )


def _frame_components(
    spec: Mapping[str, Any],
) -> tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]:
    origin = _vector(spec.get("origin_mm", spec.get("origin", (0.0, 0.0, 0.0))), "frame.origin")
    z_axis = _unit_vector(
        spec.get("z_axis", spec.get("normal", (0.0, 0.0, 1.0))),
        "frame.z_axis",
    )
    x_axis = _unit_vector(
        spec.get("x_axis", spec.get("x_direction", (1.0, 0.0, 0.0))),
        "frame.x_axis",
    )
    raw_y = spec.get("y_axis")
    if raw_y is None:
        raw_y = (
            z_axis[1] * x_axis[2] - z_axis[2] * x_axis[1],
            z_axis[2] * x_axis[0] - z_axis[0] * x_axis[2],
            z_axis[0] * x_axis[1] - z_axis[1] * x_axis[0],
        )
    y_axis = _unit_vector(raw_y, "frame.y_axis")
    axes = (x_axis, y_axis, z_axis)
    if any(
        abs(sum(axes[first][index] * axes[second][index] for index in range(3)))
        > 1.0e-6
        for first, second in ((0, 1), (0, 2), (1, 2))
    ):
        raise FeatureExecutionError("invalid_frame", "frame axes must be orthogonal")
    cross_xy = (
        x_axis[1] * y_axis[2] - x_axis[2] * y_axis[1],
        x_axis[2] * y_axis[0] - x_axis[0] * y_axis[2],
        x_axis[0] * y_axis[1] - x_axis[1] * y_axis[0],
    )
    if any(abs(cross_xy[index] - z_axis[index]) > 1.0e-6 for index in range(3)):
        raise FeatureExecutionError("invalid_frame", "frame axes must be right-handed")
    return origin, x_axis, y_axis, z_axis


def _compose_frame(parent: Mapping[str, Any], child: Mapping[str, Any]) -> dict[str, Any]:
    parent_origin, *parent_axes = _frame_components(parent)
    child_origin, *child_axes = _frame_components(child)

    def transform(vector: Sequence[float]) -> tuple[float, float, float]:
        return tuple(
            sum(vector[axis] * parent_axes[axis][component] for axis in range(3))
            for component in range(3)
        )

    translated = transform(child_origin)
    world_origin = tuple(parent_origin[index] + translated[index] for index in range(3))
    world_axes = tuple(transform(axis) for axis in child_axes)
    return {
        "id": child.get("id"),
        "origin_mm": world_origin,
        "parent_id": None,
        "x_axis": world_axes[0],
        "y_axis": world_axes[1],
        "z_axis": world_axes[2],
    }


def _resolved_frame(
    document: Mapping[str, Any],
    identifier: str,
    *,
    ancestors: tuple[str, ...] = (),
) -> Mapping[str, Any]:
    if identifier in ancestors:
        raise FeatureExecutionError(
            "invalid_frame",
            "coordinate frame hierarchy contains a cycle",
            details={"frame_ids": [*ancestors, identifier]},
        )
    frame = _lookup_named(document, "frames", identifier)
    parent_id = frame.get("parent_id")
    if parent_id is None:
        _frame_components(frame)
        return frame
    if not isinstance(parent_id, str):
        raise FeatureExecutionError("invalid_frame", "frame parent_id must be a stable ID")
    parent = _resolved_frame(
        document,
        parent_id,
        ancestors=(*ancestors, identifier),
    )
    return _compose_frame(parent, frame)


def _profile_spec(document: Mapping[str, Any], value: Any) -> Mapping[str, Any]:
    if isinstance(value, str):
        for collection in ("profiles", "sketches"):
            try:
                return _lookup_named(document, collection, value)
            except FeatureExecutionError:
                pass
        raise FeatureExecutionError(
            "missing_reference", f"profile/sketch reference {value!r} does not exist"
        )
    if isinstance(value, Mapping):
        if "profile_id" in value and len(value) <= 3:
            return _profile_spec(document, str(value["profile_id"]))
        if "sketch_id" in value and len(value) <= 3:
            return _profile_spec(document, str(value["sketch_id"]))
        return value
    raise FeatureExecutionError("invalid_profile", "feature requires a profile object or id")


def _profile_workplane(
    context: _ExecutionContext,
    raw_spec: Any,
    *,
    default_plane: Any | None = None,
) -> Any:
    cq = context.cq
    spec = _profile_spec(context.document, raw_spec)
    frame_value = spec.get("frame")
    if frame_value is None and isinstance(spec.get("frame_id"), str):
        frame_value = _resolved_frame(context.document, str(spec["frame_id"]))
    if isinstance(frame_value, str):
        frame_value = _resolved_frame(context.document, frame_value)
    if isinstance(frame_value, Mapping) and isinstance(frame_value.get("parent_id"), str):
        frame_value = _compose_frame(
            _resolved_frame(context.document, str(frame_value["parent_id"])),
            frame_value,
        )
    if not isinstance(frame_value, Mapping):
        frame_value = spec.get("workplane") if isinstance(spec.get("workplane"), Mapping) else None
    plane = default_plane or _plane(cq, frame_value)
    workplane = cq.Workplane(plane)
    center = spec.get("center_mm", spec.get("center", (0.0, 0.0)))
    if isinstance(center, Sequence) and not isinstance(center, (str, bytes)):
        if len(center) == 2:
            center_x, center_y = _vector(center, "profile.center", dimensions=2)
            if center_x or center_y:
                workplane = workplane.center(center_x, center_y)

    profile_type = str(spec.get("type", spec.get("kind", ""))).lower().replace("-", "_")
    if not profile_type and "entities" in spec:
        return _sketch_profile(context, spec, plane)
    if profile_type in {"rectangle", "rect"}:
        width = _number(spec.get("width_mm", spec.get("width")), "profile.width_mm", positive=True)
        height = _number(spec.get("height_mm", spec.get("height")), "profile.height_mm", positive=True)
        return workplane.rect(width, height, centered=bool(spec.get("centered", True)))
    if profile_type in {"circle", "disc", "disk"}:
        radius_value = spec.get("radius_mm", spec.get("radius"))
        if radius_value is None:
            radius_value = _number(
                spec.get("diameter_mm", spec.get("diameter")), "profile.diameter_mm", positive=True
            ) / 2.0
        radius = _number(radius_value, "profile.radius_mm", positive=True)
        return workplane.circle(radius)
    if profile_type == "ellipse":
        width = _number(spec.get("width_mm", spec.get("width")), "profile.width_mm", positive=True)
        height = _number(spec.get("height_mm", spec.get("height")), "profile.height_mm", positive=True)
        return workplane.ellipse(width / 2.0, height / 2.0)
    if profile_type in {"annulus", "ring"}:
        outer = _number(
            spec.get("outer_radius_mm", spec.get("outer_radius")),
            "profile.outer_radius_mm",
            positive=True,
        )
        inner = _number(
            spec.get("inner_radius_mm", spec.get("inner_radius")),
            "profile.inner_radius_mm",
            positive=True,
        )
        if inner >= outer:
            raise FeatureExecutionError(
                "invalid_profile", "annulus inner radius must be smaller than outer radius"
            )
        return workplane.circle(outer).circle(inner)
    if profile_type in {"polygon", "polyline", "wire"}:
        points = spec.get("points", spec.get("points_mm"))
        if not isinstance(points, Sequence) or isinstance(points, (str, bytes)):
            raise FeatureExecutionError("invalid_profile", "polygon profile requires points")
        parsed = [_vector(point, f"profile.points[{index}]", dimensions=2) for index, point in enumerate(points)]
        if len(parsed) < 3:
            raise FeatureExecutionError("invalid_profile", "closed polygon requires at least three points")
        result = workplane.polyline(parsed)
        if spec.get("closed", True):
            result = result.close()
        return result
    if profile_type in {"spline", "bspline"}:
        points = spec.get("points", spec.get("interpolation_points"))
        if not isinstance(points, Sequence) or isinstance(points, (str, bytes)):
            raise FeatureExecutionError("invalid_profile", "spline profile requires points")
        parsed = [_vector(point, f"profile.points[{index}]", dimensions=2) for index, point in enumerate(points)]
        if len(parsed) < 3:
            raise FeatureExecutionError("invalid_profile", "spline profile requires at least three points")
        result = workplane.spline(parsed)
        if spec.get("closed", True):
            result = result.close()
        return result
    if profile_type in {"slot", "slot2d"}:
        length = _number(spec.get("length_mm", spec.get("length")), "profile.length_mm", positive=True)
        diameter = _number(
            spec.get("diameter_mm", spec.get("width_mm", spec.get("diameter"))),
            "profile.diameter_mm",
            positive=True,
        )
        return workplane.slot2D(length, diameter)
    raise FeatureExecutionError(
        "invalid_profile", f"unsupported profile type {profile_type!r}"
    )


def _sketch_profile(context: _ExecutionContext, spec: Mapping[str, Any], plane: Any) -> Any:
    """Compile the public cad-ir sketch mapping into one exact material face."""

    try:
        compiled = compile_sketch_profile(context.cq, spec, plane)
    except ProfileCompilationError as exc:
        raise FeatureExecutionError(exc.code, str(exc), details=exc.details) from exc
    observation = {
        **compiled.report,
        "feature_id": context.active_feature_id,
    }
    if observation not in context.profile_compilations:
        context.profile_compilations.append(observation)
    return compiled.workplane


def _shape_workplane(cq: Any, shape: Any) -> Any:
    if hasattr(shape, "val"):
        return shape
    return cq.Workplane("XY").newObject([shape])


_LEGACY_BODY_ID = "legacy-body"


def _feature_dependency_ids(feature: Mapping[str, Any]) -> set[str]:
    dependencies = {str(value) for value in feature.get("dependencies", ())}
    for reference in feature.get("input_refs", ()):
        if isinstance(reference, Mapping):
            owner = reference.get("feature_id", reference.get("owner_feature_id"))
            if owner is not None:
                dependencies.add(str(owner))
    params = _feature_parameters(feature)
    seed_id = params.get("seed_feature_id", params.get("seed_id"))
    if seed_id is not None:
        dependencies.add(str(seed_id))
    return dependencies


def _combined_body_shape(context: _ExecutionContext) -> Any | None:
    """Publish completed bodies as a deterministic, non-fusing compound."""

    ordered = [context.body_shapes[body_id] for body_id in sorted(context.body_shapes)]
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    native_shapes = [shape.val() if hasattr(shape, "val") else shape for shape in ordered]
    compound = context.cq.Compound.makeCompound(native_shapes)
    return context.cq.Workplane("XY").newObject([compound])


def _resolve_feature_body_id(
    context: _ExecutionContext,
    feature: Mapping[str, Any],
) -> str:
    """Resolve one geometry feature to an existing or newly named body."""

    explicit = feature.get("body_id")
    operation = _operation(feature, default="new" if not context.body_shapes else "add")
    if explicit is not None:
        body_id = str(explicit)
        if body_id not in context.body_shapes and operation != "new":
            raise FeatureExecutionError(
                "missing_body",
                f"feature targets unknown body {body_id!r}; create it with operation='new'",
                feature_id=str(feature["id"]),
                details={"body_id": body_id},
                path=f"features[{feature['id']}].body_id",
            )
        return body_id

    dependency_bodies = {
        context.feature_body_ids[dependency]
        for dependency in _feature_dependency_ids(feature)
        if dependency in context.feature_body_ids
    }
    if len(dependency_bodies) == 1:
        return next(iter(dependency_bodies))
    if len(dependency_bodies) > 1:
        raise FeatureExecutionError(
            "ambiguous_body",
            "bodyless feature dependencies span multiple bodies; set body_id explicitly",
            feature_id=str(feature["id"]),
            details={"candidate_body_ids": sorted(dependency_bodies)},
            path=f"features[{feature['id']}].body_id",
        )
    if len(context.body_shapes) == 1:
        return next(iter(context.body_shapes))
    if not context.body_shapes:
        return _LEGACY_BODY_ID
    raise FeatureExecutionError(
        "ambiguous_body",
        "bodyless feature has multiple possible target bodies; set body_id explicitly",
        feature_id=str(feature["id"]),
        details={"candidate_body_ids": sorted(context.body_shapes)},
        path=f"features[{feature['id']}].body_id",
    )


def _terminal_body_outputs(context: _ExecutionContext) -> dict[str, Any]:
    """Resolve every completed feature ID to its body's current terminal shape."""

    return {
        feature_id: context.body_shapes[body_id]
        for feature_id, body_id in context.feature_body_ids.items()
        if body_id in context.body_shapes
    }


def _apply_operation(context: _ExecutionContext, tool: Any, operation: str) -> Any:
    cq = context.cq
    tool_wp = _shape_workplane(cq, tool)
    if context.shape is None or operation == "new":
        if operation in {"subtract", "intersect"} and context.shape is None:
            raise FeatureExecutionError(
                "missing_input", f"{operation} feature requires an existing body"
            )
        return tool_wp
    if operation == "add":
        return context.shape.union(tool_wp)
    if operation == "subtract":
        return context.shape.cut(tool_wp)
    if operation == "intersect":
        return context.shape.intersect(tool_wp)
    raise FeatureExecutionError("invalid_mode", f"unsupported operation {operation!r}")


def _execute_extrude(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    params = _feature_parameters(feature)
    profile_value = params.get("profile", params.get("profile_id", params.get("sketch_id")))
    if profile_value is None:
        raise FeatureExecutionError("missing_input", "extrude requires profile/profile_id")
    direction = params.get("direction", (0.0, 0.0, 1.0))
    plane = None
    if "direction" in params or "origin_mm" in params:
        plane = _plane(
            context.cq,
            {
                "normal": direction,
                "origin": params.get("origin_mm", (0.0, 0.0, 0.0)),
            },
        )
    taper = _number(
        params.get("taper_deg", params.get("draft_deg", params.get("draft_angle", 0.0))),
        "extrude.taper_deg",
    )
    symmetric = bool(params.get("symmetric", False))
    two_sided = bool(params.get("two_sided", False)) or any(
        key in params
        for key in (
            "distance_positive_mm",
            "distance_negative_mm",
            "distance_1_mm",
            "distance_2_mm",
            "distance_two",
        )
    )
    if symmetric:
        total = _number(params.get("distance_mm", params.get("distance")), "extrude.distance_mm", positive=True)
        profile = _profile_workplane(context, profile_value, default_plane=plane)
        tool = profile.extrude(total / 2.0, both=True, taper=taper, combine=False)
        behavior = "symmetric"
    elif two_sided:
        positive = _number(
            params.get("distance_positive_mm", params.get("distance_1_mm", params.get("distance_mm"))),
            "extrude.distance_positive_mm",
            minimum=0.0,
        )
        negative = _number(
            params.get(
                "distance_negative_mm",
                params.get("distance_2_mm", params.get("distance_two", 0.0)),
            ),
            "extrude.distance_negative_mm",
            minimum=0.0,
        )
        if positive <= 0.0 and negative <= 0.0:
            raise FeatureExecutionError("invalid_parameter", "two-sided extrude requires positive distance")
        pieces = []
        if positive > 0.0:
            pieces.append(
                _profile_workplane(context, profile_value, default_plane=plane).extrude(
                    positive, taper=taper, combine=False
                )
            )
        if negative > 0.0:
            pieces.append(
                _profile_workplane(context, profile_value, default_plane=plane).extrude(
                    -negative, taper=-taper, combine=False
                )
            )
        tool = pieces[0]
        for piece in pieces[1:]:
            tool = tool.union(piece)
        behavior = "two_sided"
    else:
        distance = _number(params.get("distance_mm", params.get("distance")), "extrude.distance_mm", positive=True)
        tool = _profile_workplane(context, profile_value, default_plane=plane).extrude(
            distance, taper=taper, combine=False
        )
        behavior = "one_sided"
    operation = _operation(feature, default="new" if context.shape is None else "add")
    return _apply_operation(context, tool, operation), tool, f"{operation}:{behavior}"


def _revolve_axis(params: Mapping[str, Any]) -> tuple[Any, Any]:
    axis = params.get("axis")
    if isinstance(axis, Mapping):
        reference = axis.get("reference", axis.get("axis"))
        if isinstance(reference, str):
            return _revolve_axis({"axis": reference})
        params = {
            **params,
            "axis_start": axis.get(
                "start",
                axis.get("start_mm", axis.get("axis_start", (0.0, 0.0))),
            ),
            "axis_end": axis.get(
                "end",
                axis.get("end_mm", axis.get("axis_end", (0.0, 1.0))),
            ),
        }
    if isinstance(axis, str):
        axis_name = axis.upper()
        if axis_name == "X":
            return (0.0, 0.0), (1.0, 0.0)
        if axis_name == "Y":
            return (0.0, 0.0), (0.0, 1.0)
        raise FeatureExecutionError("invalid_parameter", "revolve axis reference must be X or Y")
    start = params.get("axis_start", params.get("axis_start_mm", (0.0, 0.0)))
    end = params.get("axis_end", params.get("axis_end_mm", (0.0, 1.0)))
    dimensions = 3 if isinstance(start, Sequence) and len(start) == 3 else 2
    axis_start = _vector(start, "revolve.axis_start", dimensions=dimensions)
    axis_end = _vector(end, "revolve.axis_end", dimensions=dimensions)
    if math.dist(axis_start, axis_end) <= 1.0e-12:
        raise FeatureExecutionError("invalid_parameter", "revolve axis must be non-zero")
    return axis_start, axis_end


def _execute_revolve(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    params = _feature_parameters(feature)
    profile_value = params.get("profile", params.get("profile_id", params.get("sketch_id")))
    if profile_value is None:
        raise FeatureExecutionError("missing_input", "revolve requires profile/profile_id")
    angle = _number(params.get("angle_deg", params.get("angle", 360.0)), "revolve.angle_deg", positive=True)
    if angle > 360.0 + 1.0e-9:
        raise FeatureExecutionError("invalid_parameter", "revolve angle cannot exceed 360 degrees")
    axis_start, axis_end = _revolve_axis(params)
    profile_spec = _profile_spec(context.document, profile_value)
    profile_center = profile_spec.get("center_mm", profile_spec.get("center"))
    if (
        isinstance(profile_center, Sequence)
        and not isinstance(profile_center, (str, bytes))
        and len(profile_center) == 2
        and len(axis_start) == 2
    ):
        center_x, center_y = _vector(profile_center, "profile.center", dimensions=2)
        axis_start = (axis_start[0] - center_x, axis_start[1] - center_y)
        axis_end = (axis_end[0] - center_x, axis_end[1] - center_y)
    profile = _profile_workplane(context, profile_value)
    tool = profile.revolve(angle, axisStart=axis_start, axisEnd=axis_end, combine=False)
    operation = _operation(feature, default="new" if context.shape is None else "add")
    behavior = "full" if abs(angle - 360.0) <= 1.0e-9 else "partial"
    return _apply_operation(context, tool, operation), tool, f"{operation}:{behavior}"


def _path_wire(context: _ExecutionContext, raw: Any) -> tuple[Any, tuple[float, float, float], tuple[float, float, float]]:
    cq = context.cq
    if isinstance(raw, str):
        raw = _lookup_named(context.document, "paths", raw)
    if not isinstance(raw, Mapping):
        raise FeatureExecutionError("invalid_path", "sweep/path pattern requires a path object or id")
    path_type = str(raw.get("type", raw.get("kind", "polyline"))).lower()
    if path_type == "helix":
        pitch = _number(raw.get("pitch_mm"), "path.pitch_mm", positive=True)
        height = _number(raw.get("height_mm", raw.get("length_mm")), "path.height_mm", positive=True)
        radius = _number(raw.get("radius_mm"), "path.radius_mm", positive=True)
        center = _vector(raw.get("center_mm", (0.0, 0.0, 0.0)), "path.center_mm")
        direction = _unit_vector(raw.get("direction", (0.0, 0.0, 1.0)), "path.direction")
        wire = cq.Wire.makeHelix(
            pitch,
            height,
            radius,
            center=center,
            dir=direction,
            lefthand=str(raw.get("handedness", "right")).lower() == "left",
        )
        start = tuple(center[index] + (radius if index == 0 else 0.0) for index in range(3))
        tangent = (0.0, 2.0 * math.pi * radius / pitch, 1.0)
        magnitude = math.sqrt(sum(value * value for value in tangent))
        return wire, start, tuple(value / magnitude for value in tangent)
    points_raw = raw.get("points", raw.get("points_mm"))
    if not isinstance(points_raw, Sequence) or isinstance(points_raw, (str, bytes)):
        raise FeatureExecutionError("invalid_path", "path requires a points array")
    points = [_vector(point, f"path.points[{index}]") for index, point in enumerate(points_raw)]
    if len(points) < 2 or any(math.dist(left, right) <= 1.0e-9 for left, right in zip(points, points[1:])):
        raise FeatureExecutionError("invalid_path", "path requires distinct consecutive points")
    vectors = [cq.Vector(*point) for point in points]
    if path_type in {"spline", "bspline"}:
        edge = cq.Edge.makeSpline(vectors, periodic=bool(raw.get("periodic", False)))
        wire = cq.Wire.assembleEdges([edge])
    elif path_type in {"polyline", "line", "path"}:
        edges = [cq.Edge.makeLine(start, end) for start, end in zip(vectors, vectors[1:])]
        wire = cq.Wire.assembleEdges(edges)
    else:
        raise FeatureExecutionError("invalid_path", f"unsupported path type {path_type!r}")
    tangent_raw = tuple(points[1][index] - points[0][index] for index in range(3))
    tangent = _unit_vector(tangent_raw, "path.start_tangent")
    return wire, points[0], tangent


def _perpendicular(direction: tuple[float, float, float]) -> tuple[float, float, float]:
    reference = (1.0, 0.0, 0.0) if abs(direction[0]) < 0.9 else (0.0, 1.0, 0.0)
    dot = sum(a * b for a, b in zip(reference, direction, strict=True))
    candidate = tuple(reference[index] - dot * direction[index] for index in range(3))
    magnitude = math.sqrt(sum(value * value for value in candidate))
    return tuple(value / magnitude for value in candidate)


def _execute_sweep(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    params = _feature_parameters(feature)
    profile_value = params.get("profile", params.get("profile_id", params.get("sketch_id")))
    path_value = params.get("path", params.get("path_id"))
    if profile_value is None or path_value is None:
        raise FeatureExecutionError("missing_input", "sweep requires profile and path")
    path, start, tangent = _path_wire(context, path_value)
    plane = _plane(
        context.cq,
        {"origin": start, "normal": tangent, "x_axis": _perpendicular(tangent)},
    )
    profile = _profile_workplane(context, profile_value, default_plane=plane)
    result_type = str(params.get("result_type", params.get("result", "solid"))).lower()
    make_solid = result_type != "surface"
    orientation = str(params.get("orientation", params.get("orientation_mode", "corrected"))).lower()
    is_frenet = bool(params.get("frenet", orientation == "frenet"))
    transition = str(params.get("transition", "round"))
    if transition not in {"right", "round", "transformed"}:
        raise FeatureExecutionError("invalid_parameter", "sweep transition is unsupported")
    tool = profile.sweep(
        path,
        makeSolid=make_solid,
        isFrenet=is_frenet,
        transition=transition,
        combine=False,
    )
    operation = _operation(feature, default="new" if context.shape is None else "add")
    if not make_solid and context.shape is not None and operation != "new":
        raise FeatureExecutionError(
            "unsupported_mode", "surface sweep cannot participate in a solid boolean"
        )
    return _apply_operation(context, tool, operation), tool, f"{operation}:{result_type}:{orientation}"


def _profile_wire(context: _ExecutionContext, spec: Mapping[str, Any]) -> Any:
    value = _profile_workplane(context, spec).val()
    if isinstance(value, context.cq.Face):
        if value.innerWires():
            raise FeatureExecutionError(
                "unsupported_profile_holes",
                "the current loft contract cannot preserve sketch profile holes",
            )
        return value.outerWire()
    return value


def _execute_loft(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    params = _feature_parameters(feature)
    profiles = params.get("profiles", params.get("profile_ids"))
    if not isinstance(profiles, Sequence) or isinstance(profiles, (str, bytes)) or len(profiles) < 2:
        raise FeatureExecutionError("missing_input", "loft requires at least two ordered profiles")
    wires = []
    for index, value in enumerate(profiles):
        spec = dict(_profile_spec(context.document, value))
        z_value = spec.get("z_mm", spec.get("z"))
        if "frame" not in spec and "workplane" not in spec and z_value is not None:
            spec["frame"] = {
                "origin_mm": (0.0, 0.0, z_value),
                "normal": (0.0, 0.0, 1.0),
            }
        try:
            wires.append(_profile_wire(context, spec))
        except FeatureExecutionError as exc:
            raise FeatureExecutionError(
                exc.code, str(exc), details={"profile_index": index}
            ) from exc
    result_type = str(params.get("result_type", params.get("result", "solid"))).lower()
    if result_type not in {"solid", "surface"}:
        raise FeatureExecutionError("invalid_parameter", "loft result_type must be solid or surface")
    ruled = bool(
        params.get(
            "ruled",
            str(params.get("style", params.get("transition", "smoothed"))) == "ruled",
        )
    )
    try:
        from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    except ImportError as exc:
        raise FeatureExecutionError(
            "capability_missing", "OpenCascade loft builder is unavailable"
        ) from exc
    builder = BRepOffsetAPI_ThruSections(result_type == "solid", ruled, 1.0e-7)
    for wire in wires:
        builder.AddWire(wire.wrapped)
    builder.Build()
    if not builder.IsDone():
        raise FeatureExecutionError("kernel_failure", "OpenCascade could not build loft")
    tool_shape = context.cq.Shape.cast(builder.Shape())
    tool = _shape_workplane(context.cq, tool_shape)
    operation = _operation(feature, default="new" if context.shape is None else "add")
    if result_type == "surface" and context.shape is not None and operation != "new":
        raise FeatureExecutionError(
            "unsupported_mode", "surface loft cannot participate in a solid boolean"
        )
    style = "ruled" if ruled else "smoothed"
    return _apply_operation(context, tool, operation), tool, f"{operation}:{result_type}:{style}"


def _bbox_diagonal(shape: Any) -> float:
    box = shape.val().BoundingBox() if hasattr(shape, "val") else shape.BoundingBox()
    return math.sqrt(float(box.xlen) ** 2 + float(box.ylen) ** 2 + float(box.zlen) ** 2)


def _default_face_selector(feature_id: str, direction: Sequence[float]) -> dict[str, Any]:
    return {
        "id": f"{feature_id}.default-face",
        "target_kind": "face",
        "predicates": [{"kind": "normal", "direction": list(direction), "tol_deg": 0.1}],
        "cardinality": "exactly_one",
        "disambiguator": {
            "kind": "extremum_along",
            "direction": list(direction),
            "rank": 0,
        },
    }


def _selected_center(
    context: _ExecutionContext,
    selector: Mapping[str, Any],
) -> tuple[float, float, float]:
    resolved = resolve_semantic_selector(
        context.shape, selector, owner_snapshots=context.owner_snapshots
    )
    context.selector_observations.append(resolved.observation)
    return _vector(resolved.shapes[0].Center().toTuple(), "selected_face.center")


def _union_shapes(cq: Any, shapes: Sequence[Any]) -> Any:
    if not shapes:
        raise FeatureExecutionError("missing_input", "feature created no tool geometry")
    result = _shape_workplane(cq, shapes[0])
    for shape in shapes[1:]:
        result = result.union(_shape_workplane(cq, shape))
    return result


def _execute_hole(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    if context.shape is None:
        raise FeatureExecutionError("missing_input", "hole requires an existing solid body")
    params = _feature_parameters(feature)
    feature_id = str(feature["id"])
    hole_type = str(params.get("hole_type", params.get("type", "drilled"))).lower()
    aliases = {"counterbored": "counterbore", "countersunk": "countersink"}
    hole_type = aliases.get(hole_type, hole_type)
    if hole_type not in {"drilled", "clearance", "tapped", "counterbore", "countersink"}:
        raise FeatureExecutionError("invalid_parameter", f"unsupported hole type {hole_type!r}")
    diameter_value = params.get("diameter_mm", params.get("diameter"))
    if hole_type == "tapped" and params.get("minor_diameter_mm") is not None:
        diameter_value = params["minor_diameter_mm"]
    diameter = _number(diameter_value, "hole.diameter_mm", positive=True)
    axis = _unit_vector(params.get("axis", params.get("direction", (0.0, 0.0, -1.0))), "hole.axis")
    centers_raw = params.get(
        "centers_mm",
        params.get("centers", params.get("points")),
    )
    if centers_raw is None:
        center_raw = params.get("center_mm", params.get("center"))
        if center_raw is not None:
            centers_raw = [center_raw]
        else:
            selector = params.get("face_selector")
            if not isinstance(selector, Mapping):
                selector = _default_face_selector(feature_id, tuple(-value for value in axis))
            centers_raw = [_selected_center(context, selector)]
    if not isinstance(centers_raw, Sequence) or isinstance(centers_raw, (str, bytes)):
        raise FeatureExecutionError("invalid_parameter", "hole centers must be an array")
    centers: list[tuple[float, float, float]] = []
    planar_reference: tuple[float, float, float] | None = None
    for index, center in enumerate(centers_raw):
        if (
            isinstance(center, Sequence)
            and not isinstance(center, (str, bytes))
            and len(center) == 2
        ):
            if planar_reference is None:
                planar_reference = _selected_center(
                    context,
                    _default_face_selector(feature_id, tuple(-value for value in axis)),
                )
            u, v = _vector(center, f"hole.centers[{index}]", dimensions=2)
            centers.append((u, v, planar_reference[2]))
        else:
            centers.append(_vector(center, f"hole.centers[{index}]"))
    raw_depth = params.get("depth_mm", params.get("depth"))
    default_termination = (
        "through"
        if params.get("through", False) or raw_depth is None or raw_depth == "through"
        else "blind"
    )
    termination = str(params.get("termination", default_termination)).lower()
    if termination in {"thru", "through_all"}:
        termination = "through"
    if termination not in {"through", "blind"}:
        raise FeatureExecutionError("invalid_parameter", "hole termination must be through or blind")
    depth = (
        _bbox_diagonal(context.shape) * 2.0 + diameter * 2.0
        if termination == "through"
        else _number(raw_depth, "hole.depth_mm", positive=True)
    )
    cq = context.cq
    cutters: list[Any] = []
    for center in centers:
        start = tuple(center[index] - axis[index] * min(diameter, 0.1) for index in range(3))
        cutter = cq.Solid.makeCylinder(diameter / 2.0, depth, start, axis)
        additions = [cutter]
        if hole_type == "counterbore":
            outer_diameter = _number(
                params.get("counterbore_diameter_mm", params.get("counter_diameter")),
                "hole.counterbore_diameter_mm",
                positive=True,
            )
            outer_depth = _number(
                params.get("counterbore_depth_mm", params.get("counter_depth")),
                "hole.counterbore_depth_mm",
                positive=True,
            )
            if outer_diameter <= diameter:
                raise FeatureExecutionError(
                    "invalid_parameter", "counterbore diameter must exceed drilled diameter"
                )
            additions.append(cq.Solid.makeCylinder(outer_diameter / 2.0, outer_depth, start, axis))
        elif hole_type == "countersink":
            outer_diameter = _number(
                params.get("countersink_diameter_mm", params.get("counter_diameter")),
                "hole.countersink_diameter_mm",
                positive=True,
            )
            angle = _number(
                params.get("countersink_angle_deg", params.get("countersink_angle", 90.0)),
                "hole.countersink_angle_deg",
                positive=True,
            )
            if outer_diameter <= diameter or angle >= 180.0:
                raise FeatureExecutionError("invalid_parameter", "countersink geometry is invalid")
            cone_depth = (outer_diameter - diameter) / (2.0 * math.tan(math.radians(angle / 2.0)))
            additions.append(
                cq.Solid.makeCone(outer_diameter / 2.0, diameter / 2.0, cone_depth, start, axis)
            )
        combined = _union_shapes(cq, additions)
        cutters.append(combined.val())
    tool = _union_shapes(cq, cutters)
    result = context.shape.cut(tool)
    if hole_type == "tapped":
        context.warnings.append(
            f"{feature_id}: tapped hole cuts the specified minor diameter; thread geometry requires tool 17"
        )
    return result, tool, f"subtract:{hole_type}:{termination}"


def _thread_tool(
    context: _ExecutionContext,
    *,
    diameter: float,
    pitch: float,
    length: float,
    center: tuple[float, float, float],
    axis: tuple[float, float, float],
    handedness: str,
    thread_height: float,
) -> tuple[Any, Any]:
    cq = context.cq
    root_radius = diameter / 2.0 - thread_height
    if root_radius <= 0.0:
        raise FeatureExecutionError("invalid_parameter", "thread height exceeds available radius")
    half_width = pitch * 0.22
    # A rotated linear extrusion is more stable across OpenCascade builds than
    # sweeping a profile along a multi-turn helix.  Let the tooth overlap the
    # root cylinder by a bounded amount so their union has real volume instead
    # of relying on coincident faces.  Positive rotation advances counterclockwise
    # with +Z, which is the right-hand convention used by the measured fixture.
    profile_root_radius = root_radius - min(thread_height * 0.05, root_radius * 0.1)
    twist_angle = 360.0 * length / pitch
    if handedness == "left":
        twist_angle = -twist_angle
    thread_local = (
        cq.Workplane("XY")
        .polyline(
            [
                (profile_root_radius, -half_width),
                (root_radius + thread_height, 0.0),
                (profile_root_radius, half_width),
            ]
        )
        .close()
        .twistExtrude(length, twist_angle, combine=False)
    )
    transform = _plane(cq, {"origin": center, "normal": axis}).location
    thread_shape = thread_local.val().moved(transform)
    root_local = cq.Solid.makeCylinder(root_radius, length)
    root_shape = root_local.moved(transform)
    return _shape_workplane(cq, thread_shape), _shape_workplane(cq, root_shape)


def _execute_thread(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    params = _feature_parameters(feature)
    feature_id = str(feature["id"])
    representation = str(params.get("representation", "cosmetic")).lower()
    if representation not in {"cosmetic", "modeled"}:
        raise FeatureExecutionError(
            "invalid_parameter", "thread representation must be cosmetic or modeled"
        )
    internal = bool(params.get("internal", str(params.get("thread_type", "external")).lower() == "internal"))
    handedness = str(params.get("handedness", "right")).lower()
    if handedness not in {"left", "right"}:
        raise FeatureExecutionError("invalid_parameter", "thread handedness must be left or right")
    diameter = _number(
        params.get("diameter_mm", params.get("major_diameter_mm", params.get("diameter"))),
        "thread.diameter_mm",
        positive=True,
    )
    pitch = _number(params.get("pitch_mm", params.get("pitch")), "thread.pitch_mm", positive=True)
    length = _number(params.get("length_mm", params.get("length")), "thread.length_mm", positive=True)
    center = _vector(params.get("center_mm", (0.0, 0.0, 0.0)), "thread.center_mm")
    axis = _unit_vector(params.get("axis", (0.0, 0.0, 1.0)), "thread.axis")
    if representation == "cosmetic":
        if context.shape is None:
            raise FeatureExecutionError("missing_input", "cosmetic thread requires an existing body")
        context.warnings.append(
            f"{feature_id}: cosmetic thread is metadata only and is not modeled geometry"
        )
        return context.shape, context.shape, f"metadata_only:{'internal' if internal else 'external'}:cosmetic"
    default_height = min(0.61343 * pitch, diameter * 0.12)
    thread_height = _number(params.get("thread_height_mm", default_height), "thread.thread_height_mm", positive=True)
    thread_tool, root_tool = _thread_tool(
        context,
        diameter=diameter,
        pitch=pitch,
        length=length,
        center=center,
        axis=axis,
        handedness=handedness,
        thread_height=thread_height,
    )
    if internal:
        if context.shape is None:
            raise FeatureExecutionError("missing_input", "modeled internal thread requires an existing body")
        pilot = context.shape.cut(root_tool)
        result = pilot.cut(thread_tool)
        tool = thread_tool.union(root_tool)
        mode = "subtract:internal:modeled"
    else:
        tool = root_tool.union(thread_tool)
        operation = _operation(feature, default="new" if context.shape is None else "add")
        result = _apply_operation(context, tool, operation)
        mode = f"{operation}:external:modeled"
    return result, tool, mode


def _selector(
    context: _ExecutionContext,
    feature: Mapping[str, Any],
    *,
    topology_type: str,
    default: Mapping[str, Any] | None,
) -> tuple[Any, ...]:
    params = _feature_parameters(feature)
    raw = params.get(f"{topology_type}_selector", params.get("selector", default))
    if not isinstance(raw, Mapping):
        raise FeatureExecutionError(
            "missing_selector", f"{feature['kind']} requires a semantic {topology_type} selector"
        )
    selector = dict(raw)
    selector.setdefault("target_kind", topology_type)
    selector.setdefault("id", f"{feature['id']}.{topology_type}-selector")
    resolved = resolve_semantic_selector(
        context.shape,
        selector,
        owner_snapshots=context.owner_snapshots,
    )
    context.selector_observations.append(resolved.observation)
    return resolved.shapes


def _execute_shell(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    if context.shape is None:
        raise FeatureExecutionError("missing_input", "shell requires an existing solid body")
    params = _feature_parameters(feature)
    thickness = _number(
        params.get("thickness_mm", params.get("thickness")),
        "shell.thickness_mm",
        positive=True,
    )
    direction = str(params.get("direction", "inward")).lower()
    if direction not in {"inward", "outward"}:
        raise FeatureExecutionError("invalid_parameter", "shell direction must be inward or outward")
    remove_faces = params.get("remove_faces")
    if isinstance(remove_faces, Sequence) and not isinstance(remove_faces, (str, bytes)):
        selected_faces: list[Any] = []
        for raw_selector in remove_faces:
            if not isinstance(raw_selector, Mapping):
                raise FeatureExecutionError(
                    "invalid_selector", "shell remove_faces entries must be semantic selectors"
                )
            selector = dict(raw_selector)
            selector.setdefault("target_kind", "face")
            resolved = resolve_semantic_selector(
                context.shape,
                selector,
                owner_snapshots=context.owner_snapshots,
            )
            context.selector_observations.append(resolved.observation)
            selected_faces.extend(resolved.shapes)
        if not selected_faces:
            raise FeatureExecutionError("missing_selector", "shell remove_faces cannot be empty")
        faces = tuple(selected_faces)
    else:
        default = _default_face_selector(str(feature["id"]), (0.0, 0.0, 1.0))
        faces = _selector(context, feature, topology_type="face", default=default)
    kind = str(params.get("join", params.get("kind", "arc"))).lower()
    if kind not in {"arc", "intersection"}:
        raise FeatureExecutionError("invalid_parameter", "shell join must be arc or intersection")
    signed_thickness = -thickness if direction == "inward" else thickness
    result = context.shape.newObject(list(faces)).shell(signed_thickness, kind=kind)
    return result, result, f"replace:{direction}:{kind}"


def _edge_selector_intent(params: Mapping[str, Any]) -> tuple[str | None, Mapping[str, Any] | None]:
    raw = params.get("edge_selector", params.get("selector"))
    if not isinstance(raw, Mapping):
        return None, None
    raw_intent = raw.get("intent", raw.get("semantic_role"))
    if raw_intent is None:
        return None, raw
    intent = str(raw_intent).strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "outside_corner_edges": "rectangular_plate_outside_corner_edges",
        "outside_corners": "rectangular_plate_outside_corner_edges",
        "outside_end_edges": "shaft_outside_end_edges",
        "outside_start_edge": "shaft_outside_start_edge",
        "outside_end_edge": "shaft_outside_end_edge",
    }
    return aliases.get(intent, intent), raw


def _circle_edge_measurements(shape: Any) -> list[dict[str, Any]]:
    value = shape.val() if hasattr(shape, "val") else shape
    measured: list[dict[str, Any]] = []
    for edge in value.Edges():
        try:
            if str(edge.geomType()).upper() != "CIRCLE":
                continue
            radius = float(edge.radius())
            center = tuple(float(component) for component in edge.Center().toTuple())
        except Exception:
            continue
        measured.append({"center_mm": center, "radius_mm": radius})
    return measured


def _verify_plate_corner_fillet(
    before: Any,
    after: Any,
    *,
    radius_mm: float,
    selected_edge_count: int,
) -> dict[str, Any]:
    tolerance = max(1.0e-6, radius_mm * 1.0e-7)
    before_count = sum(
        abs(item["radius_mm"] - radius_mm) <= tolerance
        for item in _circle_edge_measurements(before)
    )
    after_radii = [
        item["radius_mm"]
        for item in _circle_edge_measurements(after)
        if abs(item["radius_mm"] - radius_mm) <= tolerance
    ]
    added_count = len(after_radii) - before_count
    expected_added_count = 2 * selected_edge_count
    if added_count != expected_added_count:
        raise FeatureExecutionError(
            "edge_treatment_measurement_failed",
            "fillet result did not contain the expected measured-radius boundary arcs",
            details={
                "added_radius_edge_count": added_count,
                "expected_added_radius_edge_count": expected_added_count,
                "radius_mm": radius_mm,
            },
        )
    return {
        "method": "post_geometry_circle_radius_delta",
        "requested_radius_mm": radius_mm,
        "measured_radius_mm": min(after_radii),
        "measured_radius_edge_count": added_count,
        "selected_edge_count": selected_edge_count,
        "status": "passed",
    }


def _verify_shaft_end_chamfer(
    after: Any,
    selected_edges: Sequence[Any],
    *,
    axis: Any,
    length_mm: float,
) -> dict[str, Any]:
    direction = _unit_vector(axis, "chamfer.edge_selector.direction")
    output_edges = _circle_edge_measurements(after)
    tolerance = max(1.0e-6, length_mm * 1.0e-6)
    measurements: list[dict[str, float]] = []
    for selected in selected_edges:
        try:
            source_radius = float(selected.radius())
            source_center = tuple(float(value) for value in selected.Center().toTuple())
        except Exception as exc:
            raise FeatureExecutionError(
                "edge_treatment_measurement_failed",
                "shaft end chamfer intent selected a non-circular edge",
            ) from exc
        source_projection = sum(a * b for a, b in zip(source_center, direction, strict=True))
        rim_radius = source_radius - length_mm
        rim_matches = [
            item
            for item in output_edges
            if abs(item["radius_mm"] - rim_radius) <= tolerance
            and abs(
                sum(
                    a * b
                    for a, b in zip(item["center_mm"], direction, strict=True)
                )
                - source_projection
            )
            <= tolerance
        ]
        shoulder_offsets = [
            abs(
                sum(
                    a * b
                    for a, b in zip(item["center_mm"], direction, strict=True)
                )
                - source_projection
            )
            for item in output_edges
            if abs(item["radius_mm"] - source_radius) <= tolerance
        ]
        matching_offsets = [
            offset for offset in shoulder_offsets if abs(offset - length_mm) <= tolerance
        ]
        if not rim_matches or not matching_offsets:
            raise FeatureExecutionError(
                "edge_treatment_measurement_failed",
                "chamfer result did not contain the expected 45-degree axial and radial setbacks",
                details={"length_mm": length_mm, "source_radius_mm": source_radius},
            )
        measurements.append(
            {
                "axial_setback_mm": min(matching_offsets),
                "radial_setback_mm": source_radius - rim_matches[0]["radius_mm"],
            }
        )
    return {
        "method": "post_geometry_circular_edge_setbacks",
        "requested_angle_deg": 45.0,
        "requested_length_mm": length_mm,
        "measured_edges": measurements,
        "selected_edge_count": len(selected_edges),
        "status": "passed",
    }


def _execute_fillet(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    if context.shape is None:
        raise FeatureExecutionError("missing_input", "fillet requires an existing solid body")
    params = _feature_parameters(feature)
    radius = _number(params.get("radius_mm", params.get("radius")), "fillet.radius_mm", positive=True)
    edges = _selector(
        context,
        feature,
        topology_type="edge",
        default=None,
    )
    try:
        result = context.shape.newObject(list(edges)).fillet(radius)
    except Exception as exc:
        raise FeatureExecutionError(
            "fillet_partial_failure",
            "OpenCascade rejected the selected fillet set; reduce radius or refine selector",
            details={"radius_mm": radius, "selected_edge_count": len(edges)},
        ) from exc
    intent, _selector_mapping = _edge_selector_intent(params)
    if intent == "rectangular_plate_outside_corner_edges":
        context.feature_evidence[str(feature["id"])] = {
            "edge_treatment_measurement": _verify_plate_corner_fillet(
                context.shape,
                result,
                radius_mm=radius,
                selected_edge_count=len(edges),
            )
        }
    return result, result, f"replace:fillet:{len(edges)}-edges"


def _execute_chamfer(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    if context.shape is None:
        raise FeatureExecutionError("missing_input", "chamfer requires an existing solid body")
    params = _feature_parameters(feature)
    length = _number(
        params.get("length_mm", params.get("distance_mm", params.get("distance"))),
        "chamfer.length_mm",
        positive=True,
    )
    second = params.get(
        "length2_mm",
        params.get("second_length_mm", params.get("distance_two")),
    )
    length2 = _number(second, "chamfer.length2_mm", positive=True) if second is not None else None
    edges = _selector(
        context,
        feature,
        topology_type="edge",
        default=None,
    )
    try:
        result = context.shape.newObject(list(edges)).chamfer(length, length2)
    except Exception as exc:
        raise FeatureExecutionError(
            "chamfer_partial_failure",
            "OpenCascade rejected the selected chamfer set; reduce length or refine selector",
            details={"length_mm": length, "selected_edge_count": len(edges)},
        ) from exc
    intent, selector_mapping = _edge_selector_intent(params)
    shaft_intents = {
        "shaft_outside_end_edges",
        "shaft_outside_start_edge",
        "shaft_outside_end_edge",
    }
    if intent in shaft_intents and length2 is None and selector_mapping is not None:
        axis = selector_mapping.get("direction", selector_mapping.get("axis"))
        context.feature_evidence[str(feature["id"])] = {
            "edge_treatment_measurement": _verify_shaft_end_chamfer(
                result,
                edges,
                axis=axis,
                length_mm=length,
            )
        }
    return result, result, f"replace:chamfer:{len(edges)}-edges"


def _translated(shape: Any, cq: Any, offset: Sequence[float]) -> Any:
    return shape.moved(cq.Location(cq.Vector(*offset)))


def _sample_polyline(
    points: Sequence[tuple[float, float, float]],
    count: int,
    *,
    spacing_mm: float | None = None,
) -> list[tuple[float, float, float]]:
    lengths = [math.dist(start, end) for start, end in zip(points, points[1:])]
    total = sum(lengths)
    if total <= 0.0:
        raise FeatureExecutionError("invalid_path", "pattern path has zero length")
    if spacing_mm is None:
        targets = (
            [total * index / (count - 1) for index in range(count)]
            if count > 1
            else [0.0]
        )
    else:
        targets = [spacing_mm * index for index in range(count)]
        if targets[-1] > total + 1.0e-9:
            raise FeatureExecutionError(
                "invalid_parameter",
                "path pattern spacing and count exceed the available path length",
                details={
                    "available_path_length_mm": total,
                    "requested_extent_mm": targets[-1],
                },
            )
    samples: list[tuple[float, float, float]] = []
    for target in targets:
        traversed = 0.0
        for segment_index, length in enumerate(lengths):
            if target <= traversed + length + 1.0e-12:
                ratio = min(1.0, max(0.0, (target - traversed) / length))
                start = points[segment_index]
                end = points[segment_index + 1]
                samples.append(tuple(start[axis] + ratio * (end[axis] - start[axis]) for axis in range(3)))
                break
            traversed += length
    return samples


def _pattern_distribution(params: Mapping[str, Any], *, default: str) -> str:
    distribution = str(params.get("distribution", default)).lower()
    if distribution not in {"spacing", "extent"}:
        raise FeatureExecutionError(
            "invalid_parameter",
            "pattern.distribution must be 'spacing' or 'extent'",
        )
    return distribution


def _pattern_pitch(value: float, count: int, *, distribution: str) -> float:
    if distribution == "extent" and count > 1:
        return value / (count - 1)
    return value


def _pattern_instances(
    context: _ExecutionContext,
    params: Mapping[str, Any],
    seed: Any,
) -> tuple[list[Any], str, int, str]:
    cq = context.cq
    pattern_type = str(params.get("pattern_type", params.get("type", "rectangular"))).lower()
    include_seed = bool(params.get("include_seed", False))
    seed_shape = seed.val() if hasattr(seed, "val") else seed
    instances: list[Any] = []
    if pattern_type in {"rectangular", "rect", "linear"}:
        distribution = _pattern_distribution(params, default="spacing")
        count_x = _count(params.get("count_x", params.get("count", 1)), "pattern.count_x")
        count_y = _count(params.get("count_y", params.get("count_two", 1)), "pattern.count_y")
        requested_x = _number(
            params.get("spacing_x_mm", params.get("spacing_mm", params.get("spacing", 0.0))),
            "pattern.spacing_x_mm",
            minimum=0.0,
        )
        requested_y = _number(
            params.get("spacing_y_mm", params.get("spacing_two", 0.0)),
            "pattern.spacing_y_mm",
            minimum=0.0,
        )
        spacing_x = _pattern_pitch(requested_x, count_x, distribution=distribution)
        spacing_y = _pattern_pitch(requested_y, count_y, distribution=distribution)
        if count_x > 1 and spacing_x <= 0.0 or count_y > 1 and spacing_y <= 0.0:
            noun = "extent" if distribution == "extent" else "spacing"
            raise FeatureExecutionError(
                "invalid_parameter",
                f"pattern {noun} must be positive when count exceeds one",
            )
        centered = bool(params.get("centered", False))
        for ix in range(count_x):
            for iy in range(count_y):
                dx = ix * spacing_x
                dy = iy * spacing_y
                if centered:
                    dx -= (count_x - 1) * spacing_x / 2.0
                    dy -= (count_y - 1) * spacing_y / 2.0
                if not include_seed and abs(dx) <= 1.0e-12 and abs(dy) <= 1.0e-12:
                    continue
                instances.append(_translated(seed_shape, cq, (dx, dy, 0.0)))
        return instances, "rectangular", count_x * count_y, distribution
    if pattern_type in {"circular", "polar"}:
        distribution = _pattern_distribution(params, default="extent")
        count = _count(params.get("count"), "pattern.count", minimum=2)
        angle = _number(
            params.get("angle_deg", params.get("total_angle_deg", params.get("angle", 360.0))),
            "pattern.angle_deg",
            positive=True,
        )
        if angle > 360.0 + 1.0e-9:
            raise FeatureExecutionError("invalid_parameter", "circular pattern angle cannot exceed 360 degrees")
        center = _vector(params.get("center_mm", (0.0, 0.0, 0.0)), "pattern.center_mm")
        axis = _unit_vector(params.get("axis", (0.0, 0.0, 1.0)), "pattern.axis")
        if distribution == "spacing":
            if angle * (count - 1) >= 360.0 - 1.0e-9:
                raise FeatureExecutionError(
                    "invalid_parameter",
                    "circular pattern spacing would duplicate or pass the seed at 360 degrees",
                )
            rotations = [angle * index for index in range(count)]
        else:
            divisor = count if abs(angle - 360.0) <= 1.0e-9 else count - 1
            rotations = [angle * index / divisor for index in range(count)]
        for rotation in rotations:
            if not include_seed and abs(rotation) <= 1.0e-12:
                continue
            instances.append(
                seed_shape.rotate(
                    cq.Vector(*center),
                    cq.Vector(*(center[axis_index] + axis[axis_index] for axis_index in range(3))),
                    rotation,
                )
            )
        return instances, "circular", count, distribution
    if pattern_type == "path":
        distribution = _pattern_distribution(params, default="extent")
        raw_path = params.get("path", params.get("path_id"))
        if isinstance(raw_path, str):
            raw_path = _lookup_named(context.document, "paths", raw_path)
        if not isinstance(raw_path, Mapping):
            raise FeatureExecutionError("missing_input", "path pattern requires path")
        raw_points = raw_path.get("points", raw_path.get("points_mm"))
        if not isinstance(raw_points, Sequence) or isinstance(raw_points, (str, bytes)):
            raise FeatureExecutionError("invalid_path", "path pattern requires polyline points")
        points = [_vector(point, f"pattern.path.points[{index}]") for index, point in enumerate(raw_points)]
        if len(points) < 2:
            raise FeatureExecutionError("invalid_path", "path pattern requires at least two points")
        count = _count(params.get("count"), "pattern.count", minimum=2)
        spacing_mm = None
        if distribution == "spacing":
            spacing_mm = _number(
                params.get("spacing_mm", params.get("spacing")),
                "pattern.spacing_mm",
                positive=True,
            )
        samples = _sample_polyline(points, count, spacing_mm=spacing_mm)
        origin = samples[0]
        if bool(params.get("align_to_path", False)):
            context.warnings.append("path pattern alignment is recorded but seed orientation is preserved")
        for sample in samples:
            offset = tuple(sample[index] - origin[index] for index in range(3))
            if not include_seed and math.sqrt(sum(value * value for value in offset)) <= 1.0e-12:
                continue
            instances.append(_translated(seed_shape, cq, offset))
        return instances, "path", count, distribution
    raise FeatureExecutionError("invalid_parameter", f"unsupported pattern type {pattern_type!r}")


def _execute_pattern(context: _ExecutionContext, feature: Mapping[str, Any]) -> tuple[Any, Any, str]:
    params = _feature_parameters(feature)
    seed_id = params.get("seed_feature_id", params.get("seed_id"))
    if seed_id is None:
        raise FeatureExecutionError("missing_input", "pattern requires seed_feature_id")
    seed_id = str(seed_id)
    if seed_id not in context.raw_outputs:
        raise FeatureExecutionError("missing_reference", f"pattern seed {seed_id!r} does not exist")
    instances, pattern_type, requested_count, distribution = _pattern_instances(
        context, params, context.raw_outputs[seed_id]
    )
    if not instances:
        raise FeatureExecutionError("invalid_parameter", "pattern creates no additional instances")
    tool = _union_shapes(context.cq, instances)
    if feature.get("operation_explicit"):
        operation = _operation(feature, default="add")
    else:
        operation = context.output_modes.get(seed_id, "add")
        if operation == "new":
            operation = "add"
    result = _apply_operation(context, tool, operation)
    return (
        result,
        tool,
        f"{operation}:{pattern_type}:{distribution}:{requested_count}-instances",
    )


def _execute_contract_iii(
    context: _ExecutionContext,
    feature: Mapping[str, Any],
) -> tuple[Any, Any, str]:
    """Validate and execute one stable helper or inspection node."""

    try:
        node = validate_contract_iii_node(feature, path=f"features[{feature['id']}]")
    except ContractIIIError as exc:
        raise FeatureExecutionError(
            exc.code,
            str(exc),
            feature_id=str(feature["id"]),
            path=exc.path,
        ) from exc
    try:
        if isinstance(node, InterferenceCheckNode):
            if context.shape is None:
                raise FeatureHelperBackendError(
                    "missing_input",
                    "interference_check requires executed base and lid geometry",
                    path=f"features[{node.id}].parameters",
                )
            report = interference_check(
                context.cq,
                node,
                _terminal_body_outputs(context),
            )
            context.feature_evidence[node.id] = report
            return context.shape, report, "inspect"
        tool, evidence = build_helper_geometry(context.cq, node)
        operation = str(node.operation)
        result = _apply_operation(context, tool, operation)
        context.feature_evidence[node.id] = evidence
        return result, tool, f"{operation}:{node.kind}"
    except FeatureHelperBackendError as exc:
        raise FeatureExecutionError(
            exc.code,
            str(exc),
            feature_id=str(feature["id"]),
            path=exc.path,
        ) from exc


_EXECUTORS = {
    "extrude": _execute_extrude,
    "revolve": _execute_revolve,
    "sweep": _execute_sweep,
    "loft": _execute_loft,
    "hole": _execute_hole,
    "thread": _execute_thread,
    "shell": _execute_shell,
    "fillet": _execute_fillet,
    "chamfer": _execute_chamfer,
    "pattern": _execute_pattern,
    "boss": _execute_contract_iii,
    "hex_panel": _execute_contract_iii,
    "port_cutout": _execute_contract_iii,
    "tongue_groove_lip": _execute_contract_iii,
    "standoff": _execute_contract_iii,
    "interference_check": _execute_contract_iii,
}


def _dependency_order(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    features = list(document["features"])
    by_id = {str(feature["id"]): feature for feature in features}
    if len(by_id) != len(features):
        raise FeatureExecutionError("duplicate_feature_id", "feature ids must be unique")
    incoming: dict[str, set[str]] = {}
    for feature in features:
        feature_id = str(feature["id"])
        dependencies = _feature_dependency_ids(feature)
        missing = sorted(dependency for dependency in dependencies if dependency not in by_id)
        if missing:
            raise FeatureExecutionError(
                "missing_dependency",
                f"feature {feature_id!r} references missing dependencies {missing}",
                feature_id=feature_id,
            )
        incoming[feature_id] = dependencies
    order_index = {str(feature["id"]): index for index, feature in enumerate(features)}
    ready = sorted((feature_id for feature_id, values in incoming.items() if not values), key=order_index.get)
    ordered: list[Mapping[str, Any]] = []
    while ready:
        feature_id = ready.pop(0)
        ordered.append(by_id[feature_id])
        for other in sorted(incoming, key=order_index.get):
            if feature_id in incoming[other]:
                incoming[other].remove(feature_id)
                if not incoming[other] and by_id[other] not in ordered and other not in ready:
                    ready.append(other)
                    ready.sort(key=order_index.get)
    if len(ordered) != len(features):
        cyclic = sorted(feature_id for feature_id, values in incoming.items() if values)
        raise FeatureExecutionError("dependency_cycle", f"feature dependency cycle includes {cyclic}")
    return ordered


def _output_bindings(feature: Mapping[str, Any]) -> list[dict[str, str]]:
    raw = feature.get("output_refs", ())
    bindings: list[dict[str, str]] = []
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for index, value in enumerate(raw):
            if isinstance(value, Mapping):
                output_id = str(value.get("id", value.get("output_id", f"{feature['id']}:output:{index}")))
            else:
                output_id = str(value)
            bindings.append({"output_id": output_id, "role": "body"})
    if not bindings:
        role = "inspection_report" if feature["kind"] == "interference_check" else "body"
        bindings.append({"output_id": f"{feature['id']}:result", "role": role})
    return bindings


def _diagnostic_from_exception(exc: BaseException, feature_id: str | None) -> FeatureDiagnostic:
    if isinstance(exc, FeatureExecutionError):
        return FeatureDiagnostic(
            exc.code,
            str(exc),
            feature_id or exc.feature_id,
            exc.details,
            exc.path,
        )
    if isinstance(exc, SelectorResolutionError):
        details: dict[str, Any] = {"selector_id": exc.selector_id}
        if exc.candidate_count is not None:
            details["candidate_count"] = exc.candidate_count
        return FeatureDiagnostic(exc.code, str(exc), feature_id, details)
    return FeatureDiagnostic(
        "kernel_failure",
        f"{type(exc).__name__}: OpenCascade rejected the feature geometry",
        feature_id,
    )


def _shape_measurements(shape: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    value = shape.val() if hasattr(shape, "val") else shape
    solids = list(value.Solids())
    if solids:
        try:
            from cad_runner.topology_exporter import validate_shape

            measured = validate_shape(shape).as_metadata()
            evidence = {
                "api": "cad_runner.topology_exporter.validate_shape",
                "status": "passed",
            }
        except ImportError:
            measured = _local_measurements(value)
            evidence = {
                "api": "cad_generation.local_shape_measurement",
                "status": "passed",
                "warning": "public cad-runner API unavailable",
            }
        except Exception as exc:
            raise FeatureExecutionError(
                "geometry_validation_failed",
                f"public geometry validation failed ({type(exc).__name__})",
            ) from exc
        measured["watertight"] = bool(measured.get("is_valid") and measured.get("solid_count", 0) > 0)
        measured["bounds_mm"] = measured.get("bbox_mm")
        return measured, evidence
    measured = _local_measurements(value)
    measured.update({"solid_count": 0, "watertight": False, "volume_mm3": 0.0})
    return measured, {
        "api": "cad_generation.surface_measurement",
        "status": "passed",
        "applicability": "surface output has no watertight-solid claim",
    }


def _local_measurements(value: Any) -> dict[str, Any]:
    box = value.BoundingBox()
    minimum = [float(box.xmin), float(box.ymin), float(box.zmin)]
    maximum = [float(box.xmax), float(box.ymax), float(box.zmax)]
    solids = list(value.Solids())
    return {
        "bbox_mm": {"min": minimum, "max": maximum},
        "bounds_mm": {"min": minimum, "max": maximum},
        "bounding_box_diagonal_mm": math.sqrt(float(box.xlen) ** 2 + float(box.ylen) ** 2 + float(box.zlen) ** 2),
        "center_of_mass_mm": list(value.Center().toTuple()),
        "face_count": len(value.Faces()),
        "is_valid": bool(value.isValid()),
        "solid_count": len(solids),
        "volume_mm3": sum(float(solid.Volume()) for solid in solids),
    }


def _topology_map(context: _ExecutionContext) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "owners": _json_safe(context.owner_snapshots),
        "selector_resolutions": _json_safe(context.selector_observations),
        "raw_kernel_indexes_are_diagnostic_only": True,
    }


def _preview_scene(measurements: Mapping[str, Any], plan_hash: str, *, has_surface: bool) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "units": "mm",
        "nodes": [
            {
                "bounds_mm": measurements.get("bbox_mm", measurements.get("bounds_mm")),
                "geometry_artifact_role": "gltf" if not has_surface else "step",
                "id": f"body-{plan_hash[:12]}",
                "kind": "surface" if has_surface else "solid",
                "transform": [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
            }
        ],
    }


def _dfm_axis_record(kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Describe an explicit candidate axis without claiming it was evaluated."""

    vector: tuple[float, float, float] | None = None
    source: str | None = None
    if kind == "extrude":
        vector = _unit_vector(params.get("direction", (0.0, 0.0, 1.0)), "dfm.extrude.axis")
        source = "declared_direction" if "direction" in params else "kernel_default_direction"
    elif kind in {"hole", "thread"}:
        default = (0.0, 0.0, -1.0) if kind == "hole" else (0.0, 0.0, 1.0)
        vector = _unit_vector(
            params.get("axis", params.get("direction", default)),
            f"dfm.{kind}.axis",
        )
        source = (
            "declared_axis"
            if "axis" in params or "direction" in params
            else "kernel_default_axis"
        )
    elif kind == "revolve":
        start, end = _revolve_axis(params)
        delta = tuple(float(right) - float(left) for left, right in zip(start, end, strict=True))
        if len(delta) == 2:
            delta = (delta[0], delta[1], 0.0)
        vector = _unit_vector(delta, "dfm.revolve.axis")
        source = "resolved_revolve_axis"
    elif kind == "sweep":
        path = params.get("path")
        if isinstance(path, Mapping):
            if str(path.get("type", path.get("kind", "polyline"))).lower() == "helix":
                vector = _unit_vector(
                    path.get("direction", (0.0, 0.0, 1.0)),
                    "dfm.sweep.helix_axis",
                )
                source = "resolved_helix_axis"
            else:
                raw_points = path.get("points", path.get("points_mm"))
                if (
                    isinstance(raw_points, Sequence)
                    and not isinstance(raw_points, (str, bytes))
                    and len(raw_points) >= 2
                ):
                    start = _vector(raw_points[0], "dfm.sweep.path_start")
                    end = _vector(raw_points[1], "dfm.sweep.path_next")
                    vector = _unit_vector(
                        tuple(end[index] - start[index] for index in range(3)),
                        "dfm.sweep.start_tangent",
                    )
                    source = "resolved_path_start_tangent"
    if vector is None:
        return {
            "source": None,
            "status": "not_available",
            "vector": None,
        }
    return {
        "source": source,
        "status": "available",
        "vector": list(vector),
    }


def _safe_dfm_axis_record(kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return _dfm_axis_record(kind, params)
    except FeatureExecutionError:
        return {
            "reason_code": "axis_unresolved_from_feature_parameters",
            "source": None,
            "status": "not_available",
            "vector": None,
        }


def _dfm_facts(document: Mapping[str, Any], feature_results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    features = [feature for feature in document["features"] if not feature.get("suppressed")]
    counts = Counter(str(feature["kind"]) for feature in features)
    walls: list[dict[str, Any]] = []
    fillets: list[dict[str, Any]] = []
    chamfers: list[dict[str, Any]] = []
    holes: list[dict[str, Any]] = []
    threads: list[dict[str, Any]] = []
    tool_accessibility_records: list[dict[str, Any]] = []
    support_undercut_records: list[dict[str, Any]] = []
    pattern_instances = 0
    for feature in features:
        params = _feature_parameters(feature)
        feature_id = str(feature["id"])
        kind = str(feature["kind"])
        axis = _safe_dfm_axis_record(kind, params)
        support_undercut_records.append(
            {
                "evaluation_axis": axis,
                "feature_id": feature_id,
                "feature_kind": kind,
                "support": {
                    "reason": (
                        "Support demand requires an explicitly selected manufacturing "
                        "process and build orientation; neither is inferred from CAD geometry."
                    ),
                    "reason_code": "process_and_build_orientation_required",
                    "status": "not_evaluated",
                },
                "undercut": {
                    "reason": (
                        "Undercut detection requires a process-specific tool or pull direction "
                        "and occlusion analysis that this kernel did not run."
                    ),
                    "reason_code": "tool_direction_and_occlusion_analysis_required",
                    "status": "not_evaluated",
                },
            }
        )
        if kind == "shell" and params.get("thickness_mm", params.get("thickness")) is not None:
            walls.append(
                {
                    "feature_id": feature_id,
                    "thickness_mm": params.get("thickness_mm", params.get("thickness")),
                }
            )
        elif kind == "fillet":
            fillets.append({"feature_id": feature_id, "radius_mm": params.get("radius_mm", params.get("radius"))})
        elif kind == "chamfer":
            chamfers.append(
                {
                    "feature_id": feature_id,
                    "length_mm": params.get(
                        "length_mm", params.get("distance_mm", params.get("distance"))
                    ),
                }
            )
        elif kind == "hole":
            access_record = {
                "approach_axis": axis,
                "feature_id": feature_id,
                "feature_kind": kind,
                "reason": (
                    "No approach-envelope clearance or line-of-sight occlusion measurement "
                    "was run for this hole."
                ),
                "reason_code": "approach_clearance_not_measured",
                "status": "not_evaluated",
            }
            tool_accessibility_records.append(access_record)
            holes.append(
                {
                    "axis": axis["vector"],
                    "diameter_mm": params.get("diameter_mm", params.get("diameter")),
                    "feature_id": feature_id,
                    "fastener_standard": params.get("fastener_standard", params.get("standard")),
                    "hole_type": params.get("hole_type", params.get("type", "drilled")),
                    "termination": params.get("termination"),
                    "tool_accessibility": access_record,
                    "tool_accessibility_measured": False,
                }
            )
        elif kind == "thread":
            access_record = {
                "approach_axis": axis,
                "feature_id": feature_id,
                "feature_kind": kind,
                "reason": (
                    "No tap, die, or thread-mill approach-envelope clearance measurement "
                    "was run for this thread."
                ),
                "reason_code": "thread_tool_clearance_not_measured",
                "status": "not_evaluated",
            }
            tool_accessibility_records.append(access_record)
            threads.append(
                {
                    "axis": axis["vector"],
                    "diameter_mm": params.get(
                        "diameter_mm",
                        params.get("major_diameter_mm", params.get("diameter")),
                    ),
                    "feature_id": feature_id,
                    "handedness": params.get("handedness", "right"),
                    "length_mm": params.get("length_mm", params.get("length")),
                    "pitch_mm": params.get("pitch_mm", params.get("pitch")),
                    "representation": params.get("representation", "cosmetic"),
                    "standard": params.get("standard"),
                    "tool_accessibility": access_record,
                }
            )
        elif kind == "pattern":
            try:
                pattern_instances += int(params.get("count", params.get("count_x", 1))) * int(params.get("count_y", 1))
            except (TypeError, ValueError, OverflowError):
                pass
    return {
        "schema_version": 1,
        "source": "cad_generation.feature_kernel",
        "process_candidates": _json_safe(document.get("process_candidates", [])),
        "material": _json_safe(document.get("material")),
        "tolerances": _json_safe(document.get("tolerances", [])),
        "wall_thicknesses": walls,
        "fillets": fillets,
        "chamfers": chamfers,
        "holes": holes,
        "threads": threads,
        "feature_count": len(features),
        "feature_type_counts": dict(sorted(counts.items())),
        "pattern_instance_count": pattern_instances,
        "support_undercut": {
            "reason": (
                "Records expose candidate axes and explicit evaluability only; no "
                "manufacturing process or tool direction was assumed."
            ),
            "reason_code": "process_specific_analysis_not_run",
            "records": support_undercut_records,
            "status": "not_evaluated",
        },
        "tool_accessibility": {
            "reason": (
                "Approach axes are factual inputs, but clearance and occlusion were not measured."
                if tool_accessibility_records
                else "The feature plan contains no hole or thread accessibility candidates."
            ),
            "reason_code": (
                "clearance_and_occlusion_not_measured"
                if tool_accessibility_records
                else "no_accessibility_candidates"
            ),
            "records": tool_accessibility_records,
            "status": "not_evaluated",
        },
        "unnecessary_complexity_conclusion": None,
        "support_or_undercut_conclusion": None,
        "tool_accessibility_conclusion": None,
        "facts_only": True,
        "executed_feature_statuses": [
            {"feature_id": result["feature_id"], "status": result["status"]}
            for result in feature_results
        ],
    }


def _dfma_design_input(
    document: Mapping[str, Any],
    facts: Mapping[str, Any],
    measurements: Mapping[str, Any],
) -> dict[str, Any]:
    """Map only measured or explicitly declared facts into DFMA input."""

    material = document.get("material")
    material_name: str | None = None
    material_standard: bool | None = None
    material_records: list[dict[str, Any]] = []
    if isinstance(material, str) and material:
        material_name = material
        material_records.append({"name": material})
    elif isinstance(material, Mapping) and material.get("name"):
        material_name = str(material["name"])
        if isinstance(material.get("standard"), bool):
            material_standard = material["standard"]
        allowed_material = {
            key: material[key]
            for key in (
                "density_kg_m3",
                "evidence_ref",
                "name",
                "recyclable",
                "standard",
                "unit_cost",
            )
            if key in material
        }
        material_records.append(allowed_material)

    process_records: list[dict[str, Any]] = []
    process_name: str | None = None
    process_capability: float | None = None
    raw_processes = document.get("process_candidates", ())
    if isinstance(raw_processes, Sequence) and not isinstance(raw_processes, (str, bytes)):
        for raw in raw_processes:
            if isinstance(raw, str) and raw:
                record = {"name": raw}
            elif isinstance(raw, Mapping) and raw.get("name"):
                record = {
                    key: raw[key]
                    for key in (
                        "automation_suitable",
                        "capability_tolerance",
                        "evidence_ref",
                        "name",
                        "near_net_shape",
                        "setup_cost",
                        "standard",
                        "unit_cost",
                    )
                    if key in raw
                }
            else:
                continue
            process_records.append(record)
    if process_records:
        process_name = str(process_records[0]["name"])
        capability = process_records[0].get("capability_tolerance")
        if isinstance(capability, (int, float)) and not isinstance(capability, bool):
            process_capability = float(capability)

    part_tolerance: dict[str, Any] | None = None
    raw_tolerances = document.get("tolerances", ())
    if isinstance(raw_tolerances, Sequence) and not isinstance(raw_tolerances, (str, bytes)):
        for raw in raw_tolerances:
            if not isinstance(raw, Mapping) or not raw.get("feature"):
                continue
            allowed_tolerance = {
                key: raw[key]
                for key in (
                    "capability",
                    "evidence_ref",
                    "feature",
                    "functional_max",
                    "functional_min",
                    "minus",
                    "nominal",
                    "plus",
                )
                if key in raw
            }
            part_tolerance = allowed_tolerance
            break

    explicit_part = document.get("dfma_part")
    explicit_part = dict(explicit_part) if isinstance(explicit_part, Mapping) else {}
    known_boolean_fields = (
        "access_visibility",
        "disassemblable",
        "emphasized_asymmetry",
        "fixture_suitable",
        "flex_interconnect",
        "fundamentally_different_material_required",
        "gravity_assisted",
        "gripper_suitable",
        "mistake_proofed",
        "modular",
        "multifunctional",
        "near_net_shape",
        "nests_or_tangles",
        "relative_motion_required",
        "repairable",
        "self_locating",
        "separate_for_assembly_or_service",
        "serviceable",
        "sharp_edges",
        "single_axis_assembly",
        "standard_hardware",
        "standard_part",
        "symmetric",
        "worker_safe",
    )
    part: dict[str, Any] = {
        "id": str(document.get("body_id", document.get("document_id", "generated-body"))),
        "name": str(document.get("name", document.get("document_id", "generated body"))),
        "material": material_name,
        "material_standard": material_standard,
        "geometry": (
            "cadquery_solid"
            if measurements.get("solid_count", 0)
            else "cadquery_surface"
            if "solid_count" in measurements
            else None
        ),
        "process": process_name,
        "process_capability_tolerance": process_capability,
        "volume": measurements.get("volume_mm3"),
        "tolerance": part_tolerance,
        "attributes": {
            "cad_feature_count": facts.get("feature_count"),
            "cad_feature_type_counts": facts.get("feature_type_counts"),
            "cad_holes": facts.get("holes"),
            "cad_support_undercut": facts.get("support_undercut"),
            "cad_threads": facts.get("threads"),
            "cad_tool_accessibility": facts.get("tool_accessibility"),
            "cad_wall_thicknesses": facts.get("wall_thicknesses"),
        },
    }
    for field_name in known_boolean_fields:
        if isinstance(explicit_part.get(field_name), bool):
            part[field_name] = explicit_part[field_name]
    for field_name in (
        "connector_evidence_ref",
        "connector_type",
        "evidence_ref",
        "fastener_type",
        "function",
        "mass_kg",
        "quantity",
        "unit_cost",
    ):
        if field_name in explicit_part:
            part[field_name] = explicit_part[field_name]

    operations = document.get("assembly_operations", ())
    if not isinstance(operations, Sequence) or isinstance(operations, (str, bytes)):
        operations = ()
    tolerance_stacks = document.get("tolerance_stacks", ())
    if not isinstance(tolerance_stacks, Sequence) or isinstance(tolerance_stacks, (str, bytes)):
        tolerance_stacks = ()
    metadata = document.get("dfma_metadata", {})
    if not isinstance(metadata, Mapping):
        metadata = {}
    result: dict[str, Any] = {
        "materials": material_records,
        "metadata": dict(metadata),
        "operations": list(operations),
        "parts": [part],
        "processes": process_records,
        "tolerance_stacks": list(tolerance_stacks),
    }
    for field_name in ("target_cost", "target_volume", "theoretical_min_part_count"):
        if field_name in document:
            result[field_name] = document[field_name]
    return _json_safe(result)


def _evaluate_dfma(
    document: Mapping[str, Any],
    facts: Mapping[str, Any],
    measurements: Mapping[str, Any],
) -> dict[str, Any]:
    design = _dfma_design_input(document, facts, measurements)
    try:
        from dfma import evaluate_dfma
    except ImportError:
        return {
            "design_input": design,
            "findings": [],
            "status": "unavailable",
            "summary": {"reason": "lattice-dfma is unavailable"},
        }
    try:
        evaluation = evaluate_dfma(design)
        payload = evaluation.to_dict()
    except Exception as exc:
        raise FeatureExecutionError(
            "dfma_evaluation_failed",
            f"public DFMA evaluation failed ({type(exc).__name__})",
        ) from exc
    payload["design_input"] = design
    payload["evaluator"] = "dfma.evaluate_dfma"
    return _json_safe(payload)


def _inline_artifacts(
    canonical: Mapping[str, Any],
    source: str,
    topology_map: Mapping[str, Any],
    preview: Mapping[str, Any],
    evidence: Mapping[str, Any],
    provenance: Mapping[str, Any],
    dfm_facts: Mapping[str, Any],
    dfma_evaluation: Mapping[str, Any],
) -> tuple[dict[str, Any], ...]:
    payloads = {
        "canonical_ir": _canonical_json(canonical).encode(),
        "deterministic_source": source.encode(),
        "dfm_facts": _canonical_json(dfm_facts).encode(),
        "dfma_evaluation": _canonical_json(dfma_evaluation).encode(),
        "evidence": _canonical_json(evidence).encode(),
        "preview_scene": _canonical_json(preview).encode(),
        "provenance": _canonical_json(provenance).encode(),
        "topology_map": _canonical_json(topology_map).encode(),
    }
    return tuple(
        {
            "artifact_type": artifact_type,
            "inline": True,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size_bytes": len(payload),
        }
        for artifact_type, payload in sorted(payloads.items())
    )


def _write_bytes(path: Path, payload: bytes, *, mode: int = 0o600) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(payload)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)


def _replace_bytes(path: Path, payload: bytes) -> None:
    temporary = path.with_name(f".{path.name}.normalize-{os.getpid()}")
    _write_bytes(temporary, payload)
    os.replace(temporary, path)


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _unseal_runner_bundle(stage: Path) -> None:
    """Remove the runner marker before any deterministic byte rewrite."""

    marker = stage / "compilation_metadata.json"
    try:
        marker_info = marker.lstat()
    except OSError as exc:
        raise FeatureExecutionError(
            "artifact_normalization_failed",
            "runner bundle commit marker is unavailable before normalization",
        ) from exc
    if not stat.S_ISREG(marker_info.st_mode) or stat.S_ISLNK(marker_info.st_mode):
        raise FeatureExecutionError(
            "artifact_normalization_failed",
            "runner bundle commit marker is not a regular file",
        )
    marker.unlink()
    _fsync_directory(stage)


def _normalize_geometry_bundle(
    stage: Path,
    metadata: dict[str, Any],
    *,
    plan_hash: str,
) -> dict[str, Any]:
    """Normalize bytes only while unpublished, then rerun public verifiers."""

    _unseal_runner_bundle(stage)

    step_path = stage / "raw_geometry.step"
    step_text = step_path.read_text(encoding="utf-8")
    step_text = re.sub(
        r"(FILE_NAME\('Open CASCADE Shape Model',)'[^']*'",
        r"\1'1970-01-01T00:00:00'",
        step_text,
        count=1,
    )
    step_text = re.sub(
        r"(Open CASCADE STEP translator [0-9.]+) [0-9]+",
        r"\1 1",
        step_text,
    )
    _replace_bytes(step_path, step_text.encode("utf-8"))

    gltf_path = stage / "raw_geometry.gltf"
    gltf = json.loads(gltf_path.read_text(encoding="utf-8"))
    nodes = gltf.get("nodes", [])
    if nodes and isinstance(nodes[0], dict):
        nodes[0]["name"] = f"feature-plan-{plan_hash[:16]}"
    _replace_bytes(
        gltf_path,
        json.dumps(gltf, sort_keys=True, separators=(",", ":")).encode(),
    )

    # Prove every rewritten geometry bundle through the public runner surfaces.
    try:
        import cadquery as cq
        from cad_runner.gltf_verifier import verify_gltf_mesh
        from cad_runner.stl_verifier import verify_stl_mesh
        from cad_runner.topology_exporter import validate_shape

        imported = cq.importers.importStep(str(step_path))
        normalized_shape = validate_shape(imported).as_metadata()
        stl_measurements = verify_stl_mesh(
            stage / "raw_geometry.stl",
            expected_volume_mm3=float(normalized_shape["volume_mm3"]),
        ).as_metadata()
        gltf_verification = verify_gltf_mesh(gltf_path)
    except Exception as exc:
        raise FeatureExecutionError(
            "artifact_normalization_failed",
            f"normalized geometry verification failed ({type(exc).__name__})",
        ) from exc
    expected_shape = metadata.get("shape", {})
    if (
        normalized_shape.get("solid_count") != expected_shape.get("solid_count")
        or normalized_shape.get("is_valid") is not True
        or not math.isclose(
            float(normalized_shape.get("volume_mm3", 0.0)),
            float(expected_shape.get("volume_mm3", -1.0)),
            rel_tol=1.0e-9,
            abs_tol=1.0e-7,
        )
    ):
        raise FeatureExecutionError(
            "artifact_normalization_failed",
            "normalized STEP changed measured solid geometry",
        )

    mesh = metadata.setdefault("mesh", {})
    if not isinstance(mesh, dict):
        raise FeatureExecutionError(
            "artifact_normalization_failed", "runner mesh metadata is malformed"
        )
    mesh["gltf_verification"] = gltf_verification.measurements.as_metadata()
    mesh["stl_verification"] = stl_measurements
    metadata["checks"] = [
        {"code": "artifact_manifest_integrity", "status": "passed"},
        {"code": "gltf_mesh_integrity", "status": "passed"},
        {"code": "shape_sanity", "status": "passed"},
        {"code": "step_reimport", "status": "passed"},
        {"code": "stl_mesh_integrity", "status": "passed"},
    ]
    metadata["deterministic_normalization"] = {
        "gltf_root_name": f"feature-plan-{plan_hash[:16]}",
        "public_gltf_reverified": True,
        "public_stl_reverified": True,
        "schema_version": 1,
        "step_header_timestamp": "1970-01-01T00:00:00",
        "step_product_counter": 1,
        "step_reimport_verified": True,
    }
    metadata["step_reimport_verified"] = True
    return metadata


_SUPPLEMENT_FORMATS = {
    "canonical_ir.json": "canonical_ir",
    "feature_source.py": "deterministic_source",
    "dfm_facts.json": "dfm_facts",
    "dfma_evaluation.json": "dfma_evaluation",
    "evidence.json": "evidence",
    "preview_scene.json": "preview_scene",
    "provenance.json": "provenance",
    "topology_map.json": "topology_map",
}


def _bundle_payload_files(stage: Path) -> tuple[Path, ...]:
    payloads: list[Path] = []
    for path in sorted(stage.iterdir(), key=lambda item: item.name):
        if path.name == "compilation_metadata.json":
            continue
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise FeatureExecutionError(
                "artifact_normalization_failed",
                "artifact bundle contains a non-regular payload entry",
                details={"entry": path.name},
            )
        payloads.append(path)
    if not payloads:
        raise FeatureExecutionError(
            "artifact_normalization_failed", "artifact bundle contains no payload files"
        )
    return tuple(payloads)


def _reseal_geometry_bundle(stage: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    """Hash every payload and write the immutable commit marker last."""

    original_artifacts = metadata.get("artifacts", {})
    if not isinstance(original_artifacts, Mapping):
        raise FeatureExecutionError(
            "artifact_normalization_failed", "runner metadata omits artifact manifest"
        )
    payloads = _bundle_payload_files(stage)
    for path in payloads:
        path.chmod(0o444)
    _fsync_directory(stage)

    manifest: dict[str, dict[str, Any]] = {}
    footprints: dict[str, tuple[str, int]] = {}
    for path in payloads:
        footprint = _hash_file(path)
        footprints[path.name] = footprint
        original = original_artifacts.get(path.name, {})
        original_format = original.get("format") if isinstance(original, Mapping) else None
        manifest[path.name] = {
            "format": _SUPPLEMENT_FORMATS.get(
                path.name,
                str(original_format or path.suffix.lstrip(".")).lower(),
            ),
            "sha256": footprint[0],
            "size_bytes": footprint[1],
        }

    # Rehash immediately before committing; no payload writes are allowed after this point.
    for path in payloads:
        if _hash_file(path) != footprints[path.name]:
            raise FeatureExecutionError(
                "artifact_normalization_failed",
                "artifact bundle changed before commit marker publication",
                details={"entry": path.name},
            )
    metadata["artifacts"] = manifest
    metadata["bundle_commit"] = {
        "commit_marker": "compilation_metadata.json",
        "manifest_entry_count": len(manifest),
        "manifest_scope": "all_regular_payload_files_except_commit_marker",
        "payloads_read_only": True,
        "schema_version": 1,
        "written_last": True,
    }
    _write_bytes(
        stage / "compilation_metadata.json",
        _canonical_json(metadata).encode(),
        mode=0o444,
    )
    _fsync_directory(stage)
    return metadata


_REUSABLE_PAYLOAD_FORMATS = {
    **_SUPPLEMENT_FORMATS,
    "raw_geometry.bin": "gltf_resource",
    "raw_geometry.gltf": "gltf",
    "raw_geometry.step": "step",
    "raw_geometry.stl": "stl",
}
_REUSABLE_BUNDLE_KEYS = {
    "artifacts",
    "bundle_commit",
    "checks",
    "deterministic_normalization",
    "mesh",
    "schema_version",
    "shape",
    "step_reimport_verified",
    "units",
}
_REUSABLE_BUNDLE_CHECKS = [
    {"code": "artifact_manifest_integrity", "status": "passed"},
    {"code": "gltf_mesh_integrity", "status": "passed"},
    {"code": "shape_sanity", "status": "passed"},
    {"code": "step_reimport", "status": "passed"},
    {"code": "stl_mesh_integrity", "status": "passed"},
]
_REUSABLE_SHAPE_KEYS = {
    "bbox_mm",
    "bounding_box_diagonal_mm",
    "center_of_mass_mm",
    "face_count",
    "is_valid",
    "solid_count",
    "volume_mm3",
}
_REUSABLE_MESH_KEYS = {
    "angular_tolerance_rad",
    "gltf_verification",
    "linear_tolerance_auto_scaled",
    "linear_tolerance_floor_mm",
    "linear_tolerance_mm",
    "linear_tolerance_policy",
    "linear_tolerance_scale",
    "stl_verification",
}
_REUSABLE_PAYLOAD_MAX_BYTES = 64 * 1024 * 1024
_REUSABLE_MARKER_MAX_BYTES = 8 * 1024 * 1024


def _bundle_stat_identity(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _descriptor_footprint(
    descriptor: int,
    *,
    cancelled: Any = None,
) -> tuple[str, int]:
    before = os.fstat(descriptor)
    digest = hashlib.sha256()
    size = 0
    os.lseek(descriptor, 0, os.SEEK_SET)
    while chunk := os.read(descriptor, 1024 * 1024):
        _raise_if_execution_cancelled(cancelled)
        digest.update(chunk)
        size += len(chunk)
    after = os.fstat(descriptor)
    if _bundle_stat_identity(before) != _bundle_stat_identity(after) or size != after.st_size:
        raise FeatureExecutionError(
            "artifact_reuse_failed",
            "published artifact payload changed while it was read",
        )
    return digest.hexdigest(), size


def _read_descriptor_bytes(
    descriptor: int,
    *,
    maximum: int,
    cancelled: Any = None,
) -> bytes:
    info = os.fstat(descriptor)
    if not 1 <= info.st_size <= maximum:
        raise FeatureExecutionError(
            "artifact_reuse_failed",
            "published artifact commit marker exceeded its byte bound",
        )
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = info.st_size
    while remaining:
        _raise_if_execution_cancelled(cancelled)
        chunk = os.read(descriptor, min(1024 * 1024, remaining))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    payload = b"".join(chunks)
    if len(payload) != info.st_size or _bundle_stat_identity(info) != _bundle_stat_identity(
        os.fstat(descriptor)
    ):
        raise FeatureExecutionError(
            "artifact_reuse_failed",
            "published artifact commit marker changed while it was read",
        )
    return payload


def _reuse_published_bundle(
    final: Path,
    *,
    expected_metadata: Mapping[str, Any],
    plan_hash: str,
    cancelled: Any,
) -> tuple[tuple[dict[str, Any], ...], Mapping[str, Any]]:
    """Re-admit only a descriptor-stable bundle equal to a current verified export."""

    directory_descriptor: int | None = None
    descriptors: dict[str, int] = {}
    try:
        _raise_if_execution_cancelled(cancelled)
        directory_flags = (
            os.O_RDONLY
            | os.O_DIRECTORY
            | os.O_NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0)
        )
        directory_descriptor = os.open(final, directory_flags)
        directory_before = os.fstat(directory_descriptor)
        directory_entry = os.stat(final, follow_symlinks=False)
        if (
            not stat.S_ISDIR(directory_before.st_mode)
            or stat.S_IMODE(directory_before.st_mode) != 0o700
            or directory_before.st_uid != os.getuid()
            or _bundle_stat_identity(directory_before)
            != _bundle_stat_identity(directory_entry)
        ):
            raise FeatureExecutionError(
                "artifact_reuse_failed",
                "published artifact bundle is not an owned sealed directory",
            )

        names = sorted(os.listdir(directory_descriptor))
        expected_names = sorted(
            {*_REUSABLE_PAYLOAD_FORMATS, "compilation_metadata.json"}
        )
        if names != expected_names:
            raise FeatureExecutionError(
                "artifact_reuse_failed",
                "published artifact bundle is incomplete",
            )

        file_flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        initial_identities: dict[str, tuple[int, ...]] = {}
        for name in names:
            _raise_if_execution_cancelled(cancelled)
            descriptor = os.open(name, file_flags, dir_fd=directory_descriptor)
            descriptors[name] = descriptor
            info = os.fstat(descriptor)
            maximum = (
                _REUSABLE_MARKER_MAX_BYTES
                if name == "compilation_metadata.json"
                else _REUSABLE_PAYLOAD_MAX_BYTES
            )
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o444
                or info.st_nlink != 1
                or info.st_uid != os.getuid()
                or not 1 <= info.st_size <= maximum
            ):
                raise FeatureExecutionError(
                    "artifact_reuse_failed",
                    "published artifact bundle contains an invalid payload",
                    details={"entry": name},
                )
            entry_info = os.stat(
                name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if _bundle_stat_identity(info) != _bundle_stat_identity(entry_info):
                raise FeatureExecutionError(
                    "artifact_reuse_failed",
                    "published artifact payload changed before verification",
                    details={"entry": name},
                )
            initial_identities[name] = _bundle_stat_identity(info)

        marker_bytes = _read_descriptor_bytes(
            descriptors["compilation_metadata.json"],
            maximum=_REUSABLE_MARKER_MAX_BYTES,
            cancelled=cancelled,
        )
        metadata = json.loads(marker_bytes)
        if (
            not isinstance(metadata, dict)
            or marker_bytes != _canonical_json(metadata).encode()
            or marker_bytes != _canonical_json(expected_metadata).encode()
            or set(metadata) != _REUSABLE_BUNDLE_KEYS
            or type(metadata.get("schema_version")) is not int
            or metadata["schema_version"] != 1
            or metadata.get("checks") != _REUSABLE_BUNDLE_CHECKS
            or metadata.get("step_reimport_verified") is not True
            or metadata.get("units")
            != {"angle": "rad", "length": "mm", "volume": "mm3"}
        ):
            raise FeatureExecutionError(
                "artifact_reuse_failed",
                "published artifact commit marker does not match the current export",
            )

        manifest = metadata.get("artifacts")
        bundle_commit = metadata.get("bundle_commit")
        normalization = metadata.get("deterministic_normalization")
        shape = metadata.get("shape")
        mesh = metadata.get("mesh")
        if (
            not isinstance(manifest, Mapping)
            or set(manifest) != set(_REUSABLE_PAYLOAD_FORMATS)
            or bundle_commit
            != {
                "commit_marker": "compilation_metadata.json",
                "manifest_entry_count": len(_REUSABLE_PAYLOAD_FORMATS),
                "manifest_scope": "all_regular_payload_files_except_commit_marker",
                "payloads_read_only": True,
                "schema_version": 1,
                "written_last": True,
            }
            or normalization
            != {
                "gltf_root_name": f"feature-plan-{plan_hash[:16]}",
                "public_gltf_reverified": True,
                "public_stl_reverified": True,
                "schema_version": 1,
                "step_header_timestamp": "1970-01-01T00:00:00",
                "step_product_counter": 1,
                "step_reimport_verified": True,
            }
            or not isinstance(shape, Mapping)
            or set(shape) != _REUSABLE_SHAPE_KEYS
            or shape.get("is_valid") is not True
            or not isinstance(mesh, Mapping)
            or set(mesh) != _REUSABLE_MESH_KEYS
            or not isinstance(mesh.get("gltf_verification"), Mapping)
            or not isinstance(mesh.get("stl_verification"), Mapping)
        ):
            raise FeatureExecutionError(
                "artifact_reuse_failed",
                "published artifact metadata violates the sealed bundle contract",
            )

        footprints: dict[str, tuple[str, int]] = {}
        for name, expected_format in _REUSABLE_PAYLOAD_FORMATS.items():
            _raise_if_execution_cancelled(cancelled)
            entry = manifest.get(name)
            footprint = _descriptor_footprint(
                descriptors[name],
                cancelled=cancelled,
            )
            if (
                not isinstance(entry, Mapping)
                or set(entry) != {"format", "sha256", "size_bytes"}
                or entry.get("format") != expected_format
                or not isinstance(entry.get("sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is None
                or type(entry.get("size_bytes")) is not int
                or entry["size_bytes"] <= 0
                or (entry["sha256"], entry["size_bytes"]) != footprint
            ):
                raise FeatureExecutionError(
                    "artifact_reuse_failed",
                    "published artifact payload does not match the current export",
                    details={"entry": name},
                )
            footprints[name] = footprint

        marker_footprint = (
            hashlib.sha256(marker_bytes).hexdigest(),
            len(marker_bytes),
        )
        footprints["compilation_metadata.json"] = marker_footprint
        for name, descriptor in descriptors.items():
            _raise_if_execution_cancelled(cancelled)
            footprint = _descriptor_footprint(
                descriptor,
                cancelled=cancelled,
            )
            entry_info = os.stat(
                name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
            if (
                footprint != footprints[name]
                or _bundle_stat_identity(os.fstat(descriptor))
                != initial_identities[name]
                or _bundle_stat_identity(entry_info) != initial_identities[name]
            ):
                raise FeatureExecutionError(
                    "artifact_reuse_failed",
                    "published artifact bundle changed after verification",
                    details={"entry": name},
                )

        directory_after = os.fstat(directory_descriptor)
        directory_entry_after = os.stat(final, follow_symlinks=False)
        if (
            _bundle_stat_identity(directory_after)
            != _bundle_stat_identity(directory_before)
            or _bundle_stat_identity(directory_entry_after)
            != _bundle_stat_identity(directory_before)
        ):
            raise FeatureExecutionError(
                "artifact_reuse_failed",
                "published artifact bundle changed while it was verified",
            )

        artifact_types = {
            **_SUPPLEMENT_FORMATS,
            "compilation_metadata.json": "compilation_metadata",
        }
        artifacts = tuple(
            {
                "artifact_type": artifact_types.get(
                    name,
                    str(manifest.get(name, {}).get("format", "")).lower(),
                ),
                "path": str(final / name),
                "sha256": footprints[name][0],
                "size_bytes": footprints[name][1],
            }
            for name in names
        )
        return artifacts, {
            "api": "cad_generation.feature_kernel._reuse_published_bundle",
            "bundle_commit": bundle_commit,
            "status": "passed",
            "checks": metadata["checks"],
            "deterministic_normalization": normalization,
            "reused_existing_bundle": True,
            "step_reimport_verified": True,
        }
    except FeatureExecutionError as exc:
        if exc.code in {"artifact_reuse_failed", "execution_canceled"}:
            raise
        raise FeatureExecutionError(
            "artifact_reuse_failed",
            "published artifact bundle could not be verified",
        ) from exc
    except Exception as exc:
        raise FeatureExecutionError(
            "artifact_reuse_failed",
            "published artifact bundle could not be verified",
        ) from exc
    finally:
        for descriptor in descriptors.values():
            try:
                os.close(descriptor)
            except OSError:
                pass
        if directory_descriptor is not None:
            try:
                os.close(directory_descriptor)
            except OSError:
                pass


def _publish_bundle(
    shape: Any,
    *,
    workspace: str | os.PathLike[str],
    generation: str,
    reuse_existing: bool,
    canonical: Mapping[str, Any],
    source: str,
    topology_map: Mapping[str, Any],
    preview: Mapping[str, Any],
    evidence: Mapping[str, Any],
    provenance: Mapping[str, Any],
    dfm_facts: Mapping[str, Any],
    dfma_evaluation: Mapping[str, Any],
    cancelled: Any,
) -> tuple[tuple[dict[str, Any], ...], Mapping[str, Any]]:
    _raise_if_execution_cancelled(cancelled)
    if not _SAFE_GENERATION.fullmatch(generation):
        raise FeatureExecutionError("invalid_generation", "generation id is not path-safe")
    root = Path(workspace).resolve()
    root.mkdir(parents=True, exist_ok=True)
    final = root / generation
    preexisting = final.exists() or final.is_symlink()
    if preexisting and not reuse_existing:
        raise FeatureExecutionError("artifact_conflict", "generation output already exists")
    private = Path(tempfile.mkdtemp(prefix=f".{generation}-", dir=root))
    try:
        try:
            from cad_runner.topology_exporter import export_geometry_bundle
        except ImportError as exc:
            raise FeatureExecutionError(
                "capability_missing", "public cad-runner artifact exporter is unavailable"
            ) from exc
        _raise_if_execution_cancelled(cancelled)
        metadata = export_geometry_bundle(shape, private)
        _raise_if_execution_cancelled(cancelled)
        metadata = _normalize_geometry_bundle(
            private,
            metadata,
            plan_hash=_plan_hash(canonical),
        )
        _raise_if_execution_cancelled(cancelled)
        supplements = {
            "canonical_ir.json": _canonical_json(canonical).encode(),
            "feature_source.py": source.encode(),
            "dfm_facts.json": _canonical_json(dfm_facts).encode(),
            "dfma_evaluation.json": _canonical_json(dfma_evaluation).encode(),
            "evidence.json": _canonical_json(evidence).encode(),
            "preview_scene.json": _canonical_json(preview).encode(),
            "provenance.json": _canonical_json(provenance).encode(),
            "topology_map.json": _canonical_json(topology_map).encode(),
        }
        for filename, payload in supplements.items():
            _raise_if_execution_cancelled(cancelled)
            _write_bytes(private / filename, payload)
        metadata = _reseal_geometry_bundle(private, metadata)
        _raise_if_execution_cancelled(cancelled)
        artifacts: list[dict[str, Any]] = []
        artifact_types = {
            **_SUPPLEMENT_FORMATS,
            "compilation_metadata.json": "compilation_metadata",
        }
        for path in sorted(private.iterdir(), key=lambda item: item.name):
            _raise_if_execution_cancelled(cancelled)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                raise FeatureExecutionError(
                    "artifact_normalization_failed",
                    "sealed artifact bundle contains a non-regular entry",
                    details={"entry": path.name},
                )
            sha256, size = _hash_file(path)
            export_entry = metadata.get("artifacts", {}).get(path.name, {})
            if path.name != "compilation_metadata.json" and (
                export_entry.get("sha256") != sha256
                or export_entry.get("size_bytes") != size
            ):
                raise FeatureExecutionError(
                    "artifact_normalization_failed",
                    "sealed artifact does not match the complete payload manifest",
                    details={"entry": path.name},
                )
            artifact_type = artifact_types.get(
                path.name, str(export_entry.get("format", path.suffix.lstrip("."))).lower()
            )
            artifacts.append(
                {
                    "artifact_type": artifact_type,
                    "path": str(final / path.name),
                    "sha256": sha256,
                    "size_bytes": size,
                }
            )
        artifact_evidence = {
            "api": "cad_runner.topology_exporter.export_geometry_bundle",
            "bundle_commit": metadata.get("bundle_commit", {}),
            "status": "passed",
            "checks": metadata.get("checks", []),
            "deterministic_normalization": metadata.get(
                "deterministic_normalization", {}
            ),
            "step_reimport_verified": metadata.get("step_reimport_verified", False),
        }
        if preexisting or final.exists() or final.is_symlink():
            if not reuse_existing:
                raise FeatureExecutionError(
                    "artifact_conflict",
                    "generation output already exists",
                )
            reused = _reuse_published_bundle(
                final,
                expected_metadata=metadata,
                plan_hash=_plan_hash(canonical),
                cancelled=cancelled,
            )
            _raise_if_execution_cancelled(cancelled)
            shutil.rmtree(private)
            return reused
        # All fallible enumeration and integrity checks occur while private;
        # this same-filesystem rename is the sole publication operation.
        _raise_if_execution_cancelled(cancelled)
        private.rename(final)
        return tuple(artifacts), artifact_evidence
    except BaseException:
        if private.exists():
            shutil.rmtree(private, ignore_errors=True)
        raise


def _execute_canonical(
    canonical: Mapping[str, Any],
    *,
    cq_module: Any | None,
    cancelled: Any,
) -> tuple[
    _ExecutionContext,
    list[dict[str, Any]],
    list[FeatureDiagnostic],
]:
    _raise_if_execution_cancelled(cancelled)
    context = _ExecutionContext(_cadquery(cq_module), canonical)
    results: list[dict[str, Any]] = []
    diagnostics: list[FeatureDiagnostic] = []
    try:
        ordered = _dependency_order(canonical)
    except BaseException as exc:
        diagnostics.append(_diagnostic_from_exception(exc, None))
        return context, results, diagnostics
    failed_features: set[str] = set()
    for feature in ordered:
        feature_id = str(feature["id"])
        if _execution_cancelled(cancelled):
            diagnostics.append(
                FeatureDiagnostic(
                    "execution_canceled",
                    "feature-plan execution was canceled",
                    feature_id,
                )
            )
            break
        dependencies = _feature_dependency_ids(feature)
        blocked = sorted(dependencies & failed_features)
        if blocked:
            diagnostic = FeatureDiagnostic(
                "dependency_failed",
                f"feature depends on failed features {blocked}",
                feature_id,
                {"failed_dependencies": blocked},
            )
            diagnostics.append(diagnostic)
            results.append(
                {
                    "diagnostics": [diagnostic.as_mapping()],
                    "feature_id": feature_id,
                    "output_bindings": [],
                    "status": "blocked",
                    "tool_id": feature["kind"],
                    "topology_observations": {},
                }
            )
            failed_features.add(feature_id)
            continue
        if feature.get("suppressed"):
            context.feature_modes[feature_id] = {
                "effective": "suppressed",
                "requested": feature.get("operation"),
                "tool_id": feature["kind"],
            }
            results.append(
                {
                    "diagnostics": [],
                    "feature_id": feature_id,
                    "output_bindings": [],
                    "status": "suppressed",
                    "tool_id": feature["kind"],
                    "topology_observations": {},
                }
            )
            continue
        prior_active_shape = context.shape
        prior_active_body_id = context.active_body_id
        target_body_id: str | None = None
        selector_start = len(context.selector_observations)
        profile_start = len(context.profile_compilations)
        context.active_feature_id = feature_id
        try:
            if feature["kind"] == "interference_check":
                context.active_body_id = None
                context.shape = _combined_body_shape(context)
            else:
                target_body_id = _resolve_feature_body_id(context, feature)
                context.active_body_id = target_body_id
                context.shape = context.body_shapes.get(target_body_id)
            result_shape, raw_output, effective_mode = _EXECUTORS[str(feature["kind"])](context, feature)
            _raise_if_execution_cancelled(cancelled)
            if result_shape is None:
                raise FeatureExecutionError("kernel_failure", "feature produced no geometry")
            native_result = result_shape.val()
            if native_result is None or not native_result.Vertices():
                raise FeatureExecutionError("empty_result", "feature produced empty geometry")
            if not native_result.isValid():
                raise FeatureExecutionError("invalid_geometry", "feature produced invalid OpenCascade geometry")
            context.shape = result_shape
            if target_body_id is not None:
                context.body_shapes[target_body_id] = result_shape
                context.feature_body_ids[feature_id] = target_body_id
            context.raw_outputs[feature_id] = raw_output
            context.result_outputs[feature_id] = result_shape
            context.output_modes[feature_id] = effective_mode.split(":", 1)[0]
            snapshot = snapshot_topology(result_shape)
            context.owner_snapshots[feature_id] = snapshot
            mode_record = {
                "effective": effective_mode,
                "requested": feature.get("operation"),
                "tool_id": feature["kind"],
                "tool_number": _EXECUTOR_TOOL_NUMBERS[str(feature["kind"])],
            }
            if target_body_id is not None:
                mode_record["body_id"] = target_body_id
            context.feature_modes[feature_id] = mode_record
            results.append(
                {
                    "diagnostics": [],
                    "evidence": _json_safe(context.feature_evidence.get(feature_id, {})),
                    "feature_id": feature_id,
                    "output_bindings": _output_bindings(feature),
                    "status": "success",
                    "tool_id": feature["kind"],
                    "tool_number": _EXECUTOR_TOOL_NUMBERS[str(feature["kind"])],
                    "topology_observations": {
                        "output": snapshot,
                        "profile_compilations": context.profile_compilations[profile_start:],
                        "selectors": context.selector_observations[selector_start:],
                    },
                }
            )
            context.active_feature_id = None
        except BaseException as exc:
            context.shape = prior_active_shape
            context.active_body_id = prior_active_body_id
            del context.profile_compilations[profile_start:]
            context.feature_evidence.pop(feature_id, None)
            context.active_feature_id = None
            diagnostic = _diagnostic_from_exception(exc, feature_id)
            diagnostics.append(diagnostic)
            failed_features.add(feature_id)
            results.append(
                {
                    "diagnostics": [diagnostic.as_mapping()],
                    "feature_id": feature_id,
                    "output_bindings": [],
                    "status": "failed",
                    "tool_id": feature["kind"],
                    "tool_number": _EXECUTOR_TOOL_NUMBERS[str(feature["kind"])],
                    "topology_observations": {
                        "selectors": context.selector_observations[selector_start:]
                    },
                }
            )
    if _execution_cancelled(cancelled):
        if not diagnostics or diagnostics[-1].code != "execution_canceled":
            diagnostics.append(
                FeatureDiagnostic(
                    "execution_canceled",
                    "feature-plan execution was canceled",
                )
            )
        return context, results, diagnostics
    context.shape = _combined_body_shape(context)
    context.active_body_id = None
    return context, results, diagnostics


def _profile_compilation_evidence(context: _ExecutionContext) -> dict[str, Any]:
    try:
        import OCP

        ocp_version = str(getattr(OCP, "__version__", "unknown"))
    except ImportError:
        ocp_version = "unavailable"
    records = list(context.profile_compilations)
    return {
        "compiler": PROFILE_COMPILER_ID,
        "determinism_boundary": (
            "canonical within the pinned CadQuery/OCP toolchain; geometry and artifact hashes "
            "may change after a kernel upgrade"
        ),
        "records": records,
        "schema_version": 1,
        "status": "passed" if records else "not_applicable",
        "toolchain": {
            "cadquery": str(getattr(context.cq, "__version__", "unknown")),
            "ocp": ocp_version,
        },
    }


def execute_feature_plan(
    plan: Any,
    *,
    workspace: str | os.PathLike[str] | None = None,
    generation: str | int | None = None,
    dry_run: bool = False,
    export_artifacts: bool = True,
    reuse_existing_artifacts: bool = False,
    cancelled: Any = None,
    cq_module: Any | None = None,
) -> FeatureExecutionResult:
    """Execute a deterministic feature document and return a provider payload.

    Failed recomputes retain the last valid in-memory shape and never publish a
    new generation.  ``dry_run`` canonicalizes and dependency-checks the plan
    without loading CadQuery or mutating the workspace.
    """

    try:
        _raise_if_execution_cancelled(cancelled)
        canonical = canonicalize_feature_plan(plan)
        source = generate_feature_source(canonical)
        _raise_if_execution_cancelled(cancelled)
    except BaseException as exc:
        diagnostic = _diagnostic_from_exception(exc, None)
        return FeatureExecutionResult(
            status="failed",
            canonical_ir={},
            source="",
            diagnostics=(diagnostic,),
        )
    digest = _plan_hash(canonical)
    base_provenance = {
        "canonical_angle_unit": "degree",
        "canonical_length_unit": "mm",
        "document_id": canonical.get("document_id"),
        "feature_plan_sha256": digest,
        "kernel_protocol_version": KERNEL_PROTOCOL_VERSION,
        "kernel_version": KERNEL_VERSION,
        "original_units": canonical.get("units"),
        "source_kind": "trusted_feature_kernel_replay",
    }
    if dry_run:
        try:
            _raise_if_execution_cancelled(cancelled)
            ordered = _dependency_order(canonical)
            feature_results = tuple(
                {
                    "diagnostics": [],
                    "feature_id": feature["id"],
                    "output_bindings": _output_bindings(feature),
                    "status": "suppressed" if feature.get("suppressed") else "planned",
                    "tool_id": feature["kind"],
                    "tool_number": _EXECUTOR_TOOL_NUMBERS[str(feature["kind"])],
                    "topology_observations": {},
                }
                for feature in ordered
            )
            dfm_facts = _dfm_facts(canonical, feature_results)
            dfma_evaluation = _evaluate_dfma(canonical, dfm_facts, {})
            provenance = {**base_provenance, "dry_run": True}
            evidence = {
                "dry_run": {
                    "geometry_executed": False,
                    "status": "passed",
                    "workspace_mutated": False,
                }
            }
            artifacts = _inline_artifacts(
                canonical,
                source,
                {},
                {},
                evidence,
                provenance,
                dfm_facts,
                dfma_evaluation,
            )
            return FeatureExecutionResult(
                status="dry_run",
                canonical_ir=canonical,
                source=source,
                artifacts=artifacts,
                evidence=evidence,
                provenance=provenance,
                dfm_facts=dfm_facts,
                dfma_evaluation=dfma_evaluation,
                feature_results=feature_results,
            )
        except BaseException as exc:
            diagnostic = _diagnostic_from_exception(exc, None)
            return FeatureExecutionResult(
                status="failed",
                canonical_ir=canonical,
                source=source,
                provenance=base_provenance,
                diagnostics=(diagnostic,),
            )

    try:
        context, feature_results, diagnostics = _execute_canonical(
            canonical,
            cq_module=cq_module,
            cancelled=cancelled,
        )
    except BaseException as exc:
        diagnostic = _diagnostic_from_exception(exc, None)
        return FeatureExecutionResult(
            status="failed",
            canonical_ir=canonical,
            source=source,
            provenance=base_provenance,
            diagnostics=(diagnostic,),
        )
    if diagnostics:
        last_valid = next(
            (
                result["feature_id"]
                for result in reversed(feature_results)
                if result["status"] == "success"
            ),
            None,
        )
        provenance = {
            **base_provenance,
            "dry_run": False,
            "failed_recompute_isolated": True,
            "last_valid_feature_id": last_valid,
        }
        topology_map = _topology_map(context)
        dfm_facts = _dfm_facts(canonical, feature_results)
        measurements: Mapping[str, Any] = {}
        evidence: Mapping[str, Any] = {
            "geometry": {"status": "not_published"},
            "profile_compilation": _profile_compilation_evidence(context),
        }
        if context.shape is not None:
            try:
                measurements, measurement_evidence = _shape_measurements(context.shape)
                evidence = {
                    "geometry": {
                        **measurement_evidence,
                        "scope": "last_valid_feature_state",
                    },
                    "profile_compilation": _profile_compilation_evidence(context),
                }
            except FeatureExecutionError:
                pass
        preview = (
            _preview_scene(measurements, digest, has_surface=measurements.get("solid_count") == 0)
            if measurements
            else {}
        )
        dfma_evaluation = _evaluate_dfma(canonical, dfm_facts, measurements)
        artifacts = _inline_artifacts(
            canonical,
            source,
            topology_map,
            preview,
            evidence,
            provenance,
            dfm_facts,
            dfma_evaluation,
        )
        return FeatureExecutionResult(
            status="failed",
            canonical_ir=canonical,
            source=source,
            artifacts=artifacts,
            measurements=measurements,
            topology_map=topology_map,
            preview_scene=preview,
            evidence=evidence,
            provenance=provenance,
            dfm_facts=dfm_facts,
            dfma_evaluation=dfma_evaluation,
            warnings=tuple(context.warnings),
            diagnostics=tuple(diagnostics),
            feature_modes=context.feature_modes,
            feature_results=tuple(feature_results),
            shape=context.shape,
        )
    if context.shape is None:
        diagnostic = FeatureDiagnostic("empty_result", "feature plan produced no unsuppressed geometry")
        return FeatureExecutionResult(
            status="failed",
            canonical_ir=canonical,
            source=source,
            provenance=base_provenance,
            diagnostics=(diagnostic,),
            feature_results=tuple(feature_results),
        )
    if _execution_cancelled(cancelled):
        return FeatureExecutionResult(
            status="failed",
            canonical_ir=canonical,
            source=source,
            provenance=base_provenance,
            diagnostics=(
                FeatureDiagnostic(
                    "execution_canceled",
                    "feature-plan execution was canceled",
                ),
            ),
            feature_modes=context.feature_modes,
            feature_results=tuple(feature_results),
            shape=context.shape,
        )
    try:
        measurements, measurement_evidence = _shape_measurements(context.shape)
    except FeatureExecutionError as exc:
        diagnostic = _diagnostic_from_exception(exc, None)
        return FeatureExecutionResult(
            status="failed",
            canonical_ir=canonical,
            source=source,
            provenance=base_provenance,
            diagnostics=(diagnostic,),
            feature_modes=context.feature_modes,
            feature_results=tuple(feature_results),
            shape=context.shape,
        )
    topology_map = _topology_map(context)
    has_surface = measurements.get("solid_count") == 0
    preview = _preview_scene(measurements, digest, has_surface=has_surface)
    provenance = {
        **base_provenance,
        "dry_run": False,
        "feature_provenance": [
            {
                "feature_id": feature["id"],
                "input_refs": feature.get("input_refs", []),
                "mode": context.feature_modes.get(str(feature["id"])),
                "provenance": feature.get("provenance", {}),
            }
            for feature in canonical["features"]
        ],
    }
    dfm_facts = _dfm_facts(canonical, feature_results)
    dfma_evaluation = _evaluate_dfma(canonical, dfm_facts, measurements)
    evidence: dict[str, Any] = {
        "geometry": measurement_evidence,
        "profile_compilation": _profile_compilation_evidence(context),
    }
    artifacts = _inline_artifacts(
        canonical,
        source,
        topology_map,
        preview,
        evidence,
        provenance,
        dfm_facts,
        dfma_evaluation,
    )
    if workspace is not None and export_artifacts:
        if has_surface:
            context.warnings.append(
                "surface result is measured in memory; solid-only cad-runner bundle export is not applicable"
            )
        else:
            generation_id = str(generation if generation is not None else f"generation-{digest[:12]}")
            try:
                artifacts, artifact_evidence = _publish_bundle(
                    context.shape,
                    workspace=workspace,
                    generation=generation_id,
                    reuse_existing=reuse_existing_artifacts,
                    canonical=canonical,
                    source=source,
                    topology_map=topology_map,
                    preview=preview,
                    evidence=evidence,
                    provenance=provenance,
                    dfm_facts=dfm_facts,
                    dfma_evaluation=dfma_evaluation,
                    cancelled=cancelled,
                )
                evidence["artifacts"] = artifact_evidence
            except BaseException as exc:
                diagnostic = _diagnostic_from_exception(exc, None)
                return FeatureExecutionResult(
                    status="failed",
                    canonical_ir=canonical,
                    source=source,
                    artifacts=artifacts,
                    measurements=measurements,
                    topology_map=topology_map,
                    preview_scene=preview,
                    evidence=evidence,
                    provenance=provenance,
                    dfm_facts=dfm_facts,
                    dfma_evaluation=dfma_evaluation,
                    warnings=tuple(context.warnings),
                    diagnostics=(diagnostic,),
                    feature_modes=context.feature_modes,
                    feature_results=tuple(feature_results),
                    shape=context.shape,
                )
    if _execution_cancelled(cancelled):
        return FeatureExecutionResult(
            status="failed",
            canonical_ir=canonical,
            source=source,
            artifacts=tuple(artifacts),
            measurements=measurements,
            topology_map=topology_map,
            preview_scene=preview,
            evidence=evidence,
            provenance=provenance,
            dfm_facts=dfm_facts,
            dfma_evaluation=dfma_evaluation,
            warnings=tuple(context.warnings),
            diagnostics=(
                FeatureDiagnostic(
                    "execution_canceled",
                    "feature-plan execution was canceled",
                ),
            ),
            feature_modes=context.feature_modes,
            feature_results=tuple(feature_results),
            shape=context.shape,
        )
    return FeatureExecutionResult(
        status="success",
        canonical_ir=canonical,
        source=source,
        artifacts=tuple(artifacts),
        measurements=measurements,
        topology_map=topology_map,
        preview_scene=preview,
        evidence=evidence,
        provenance=provenance,
        dfm_facts=dfm_facts,
        dfma_evaluation=dfma_evaluation,
        warnings=tuple(context.warnings),
        diagnostics=(),
        feature_modes=context.feature_modes,
        feature_results=tuple(feature_results),
        shape=context.shape,
    )


def build_feature_shape(plan: Any, *, cq_module: Any | None = None) -> Any:
    """Build native CadQuery geometry or raise the first typed diagnostic."""

    result = execute_feature_plan(
        plan,
        cq_module=cq_module,
        export_artifacts=False,
    )
    if result.status != "success" or result.shape is None:
        diagnostic = result.diagnostics[0] if result.diagnostics else FeatureDiagnostic(
            "kernel_failure", "feature plan did not produce geometry"
        )
        raise FeatureExecutionError(
            diagnostic.code,
            diagnostic.message,
            feature_id=diagnostic.feature_id,
            details=diagnostic.details,
            path=diagnostic.path,
        )
    return result.shape


__all__ = [
    "CONTRACT_III_TOOL_NUMBERS",
    "FEATURE_TOOL_NUMBERS",
    "KERNEL_PROTOCOL_VERSION",
    "KERNEL_VERSION",
    "FeatureDiagnostic",
    "FeatureExecutionError",
    "FeatureExecutionResult",
    "build_feature_shape",
    "canonicalize_feature_plan",
    "execute_feature_plan",
    "generate_feature_source",
]
