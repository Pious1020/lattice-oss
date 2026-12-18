"""Goal 6 runtime adapters for advanced CAD tools 22 through 36.

The adapter returns descriptor mappings instead of importing ``tool_runtime``.
Goal 6 deliberately admits that dependency-free form and converts it to its own
strict ``ToolDescriptor`` at the trusted entry-point boundary.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from functools import partial
from threading import RLock
from typing import Any

from .protocol import ExecutionContext, ToolExecutionError, ToolRequest, jsonable
from .provider import DESCRIPTORS, AdvancedCadProvider


RUNTIME_NAMESPACE = "lattice.cad_tools.v1"
RUNTIME_TOOL_VERSION = "1.0.0"


def _object(
    properties: Mapping[str, dict[str, Any]],
    required: tuple[str, ...] = (),
    *,
    additional: bool = False,
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": additional,
    }


def _array(
    items: dict[str, Any],
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "array", "items": items}
    if minimum is not None:
        schema["minItems"] = minimum
    if maximum is not None:
        schema["maxItems"] = maximum
    return schema


def _string(*values: str) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string", "minLength": 1}
    if values:
        schema["enum"] = list(values)
    return schema


def _number(*, minimum: float | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "number"}
    if minimum is not None:
        schema["minimum"] = minimum
    return schema


def _integer(*, minimum: int | None = None, maximum: int | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "integer"}
    if minimum is not None:
        schema["minimum"] = minimum
    if maximum is not None:
        schema["maximum"] = maximum
    return schema


_BOOLEAN = {"type": "boolean"}
_FREE_OBJECT = _object({}, additional=True)
_POINT = _array(_number(), minimum=3, maximum=3)
_POINTS = _array(_POINT, minimum=1)
_STRINGS = _array(_string(), minimum=1)
_PAIR = _array(_string(), minimum=2, maximum=2)
_PAIRS = _array(_PAIR, minimum=1)
_GROUP = _array(_string(), minimum=1)
_GROUPS = _array(_GROUP, minimum=1)
_BETWEEN_GROUPS = _array(_array(_GROUP, minimum=2, maximum=2), minimum=1)

_CAGE = _object(
    {
        "positions": _array(_POINT, minimum=3),
        "vertices": _array(_POINT, minimum=3),
        "edges": _array(_array(_integer(minimum=0), minimum=2, maximum=2)),
        "faces": _array(_array(_integer(minimum=0), minimum=3), minimum=1),
        "closed": _BOOLEAN,
        "vertex_ids": _array(_string(), minimum=3),
    },
    ("faces",),
)


_PARAMETERS: dict[int, dict[str, Any]] = {
    22: _object(
        {
            "cage": _CAGE,
            "component_id": _string(),
            "subdivision_level": _integer(minimum=0, maximum=6),
            "symmetry": _string("none", "x", "y", "z"),
        },
        ("cage",),
    ),
    23: _object(
        {
            "form_node_id": _string(),
            "selection_ids": _STRINGS,
            "selection_kind": _string("vertex", "edge", "face", "region"),
            "operation": _string("translate", "rotate", "scale", "crease"),
            "values": _array(_number(), minimum=1, maximum=4),
            "falloff_radius": _number(minimum=0),
            "preserve_symmetry": _BOOLEAN,
        },
        ("form_node_id", "selection_ids", "operation", "values"),
    ),
    24: _object(
        {
            "surface_node_id": _string(),
            "thickness_mm": _number(minimum=0),
            "direction": _string("inward", "outward", "two_sided", "two-sided"),
            "tolerance_mm": _number(minimum=0),
        },
        ("surface_node_id", "thickness_mm", "direction"),
    ),
    25: _object(
        {
            "boundary_refs": _STRINGS,
            "boundary": _POINTS,
            "continuity": _string("position", "tangent", "curvature", "G0", "G1", "G2"),
            "tolerance_mm": _number(minimum=0),
        },
        ("boundary_refs",),
    ),
    26: _object(
        {
            "surface_node_ids": _array(_string(), minimum=2),
            "tolerance_mm": _number(minimum=0),
        },
        ("surface_node_ids", "tolerance_mm"),
    ),
    27: _object(
        {
            "id": _string(),
            "component_a": _string(),
            "component_b": _string(),
            "joint_type": _string("rigid", "revolute", "slider", "prismatic"),
            "interface_a": _string(),
            "interface_b": _string(),
            "axis": _POINT,
            "lower_limit": _number(),
            "upper_limit": _number(),
            "reference_position": _number(),
        },
        ("component_a", "component_b", "joint_type", "interface_a", "interface_b"),
    ),
    28: _object(
        {
            "id": _string(),
            "component_a": _string(),
            "component_b": _string(),
            "joint_type": _string("rigid", "revolute", "slider", "prismatic"),
            "interface_a": _string(),
            "interface_b": _string(),
            "axis": _POINT,
            "lower_limit": _number(),
            "upper_limit": _number(),
            "reference_position": _number(),
            "initial_position": _number(),
            "preserve_current_placement": _BOOLEAN,
        },
        (
            "component_a",
            "component_b",
            "joint_type",
            "interface_a",
            "interface_b",
            "preserve_current_placement",
        ),
    ),
    29: _object(
        {
            "joint_node_id": _string(),
            "assembly": _string(),
            "start": _number(),
            "stop": _number(),
            "samples": _integer(minimum=2, maximum=1000),
            "duration_s": _number(minimum=0),
        },
        ("joint_node_id", "start", "stop"),
    ),
    30: _object(
        {
            "id": _string(),
            "component_pairs": _PAIRS,
            "excluded_pairs": _array(_PAIR),
            "groups": _GROUPS,
            "between_groups": _BETWEEN_GROUPS,
            "shapes": _STRINGS,
            "drive": _string(),
        },
        ("component_pairs",),
    ),
    31: _object(
        {
            "measurement": _string(
                "distance",
                "minimum_clearance",
                "angle",
                "length",
                "radius",
                "diameter",
                "area",
                "volume",
                "center_of_mass",
                "bounding_box",
            ),
            "references": _STRINGS,
            "density_kg_m3": _number(minimum=0),
        },
        ("measurement", "references"),
    ),
    32: _object(
        {
            "body_refs": _STRINGS,
            "plane_ref": _string(),
            "tolerance_mm": _number(minimum=0),
            "wall_distances": _BOOLEAN,
        },
        ("body_refs", "plane_ref"),
    ),
    33: _object(
        {
            "component_refs": _array(_string(), minimum=2),
            "excluded_pairs": _array(_PAIR),
            "include_contact_only": _BOOLEAN,
            "tolerance_mm": _number(minimum=0),
        },
        ("component_refs",),
    ),
    34: _object(
        {
            "id": _string(),
            "method": _string("offset", "angled", "three_point", "tangent", "midplane"),
            "references": _array(_string(), minimum=1, maximum=3),
            "origin": _POINT,
            "normal": _POINT,
            "x_axis": _POINT,
            "point": _POINT,
            "offset_mm": _number(),
            "angle_deg": _number(),
        },
        ("method", "references"),
    ),
    35: _object(
        {
            "id": _string(),
            "method": _string("cylinder", "cone", "two_points", "intersection"),
            "references": _array(_string(), minimum=1, maximum=2),
            "origin": _POINT,
            "direction": _POINT,
        },
        ("method", "references"),
    ),
    36: _object(
        {
            "id": _string(),
            "method": _string("coordinates", "center", "intersection", "projection"),
            "references": _array(_string(), maximum=3),
            "coordinates_mm": _POINT,
            "position": _POINT,
            "tolerance": _number(minimum=0),
        },
        ("method",),
    ),
}

_RESULT_SCHEMA = _object(
    {
        "status": _string("success"),
        "result": _FREE_OBJECT,
        "evidence": _FREE_OBJECT,
        "diagnostics": _array({"type": "string"}),
    },
    ("status", "result", "evidence", "diagnostics"),
)


def _runtime_descriptor(tool_number: int) -> dict[str, Any]:
    descriptor = next(item for item in DESCRIPTORS if item.tool_id == tool_number)
    risk = "analysis" if tool_number in {31, 32, 33} else "mutation"
    return {
        "namespace": RUNTIME_NAMESPACE,
        "tool_number": tool_number,
        "tool_id": f"advanced_cad.{descriptor.name}",
        "version": RUNTIME_TOOL_VERSION,
        "description": (
            f"{descriptor.notes} Capability tier: {descriptor.capability_tier}."
        ),
        "parameters": copy.deepcopy(_PARAMETERS[tool_number]),
        "result": copy.deepcopy(_RESULT_SCHEMA),
        "capabilities": [],
        "risk": risk,
        "approval_required": False,
        "containment": "none",
        "timeout_s": 30.0,
        "max_retries": 0,
    }


RUNTIME_DESCRIPTORS: tuple[dict[str, Any], ...] = tuple(
    _runtime_descriptor(tool_number) for tool_number in range(22, 37)
)
_RUNTIME_BY_NUMBER = {
    descriptor["tool_number"]: descriptor for descriptor in RUNTIME_DESCRIPTORS
}


class RuntimeProviderBridge:
    """Generation-isolated typed context behind Goal 6 entry-point handlers."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._provider = AdvancedCadProvider()
        self._generation: str | None = None
        self._context = ExecutionContext()

    def reset(self) -> None:
        with self._lock:
            self._generation = None
            self._context = ExecutionContext()

    def bind(self, generation: str, identifier: str, value: Any) -> Any:
        """Allow a trusted host to seed assembly or imported-geometry bindings."""

        if not generation:
            raise ValueError("runtime binding requires a generation")
        with self._lock:
            self._select_generation(generation)
            return self._context.bind(identifier, value)

    def execute(self, tool_number: int, invocation: Any) -> dict[str, Any]:
        checkpoint = getattr(invocation, "checkpoint", None)
        if callable(checkpoint):
            checkpoint()
        arguments = getattr(invocation, "arguments", invocation)
        if not isinstance(arguments, Mapping):
            raise TypeError("runtime CAD invocation arguments must be a mapping")
        generation = str(getattr(invocation, "generation", "direct"))
        call_id = str(getattr(invocation, "call_id", f"direct-{tool_number}"))
        with self._lock:
            self._select_generation(generation)
            execution = self._provider.execute(
                ToolRequest(tool_number, dict(arguments), request_id=call_id),
                context=self._context,
            )
            if not execution.ok:
                raise ToolExecutionError(execution)
            if callable(checkpoint):
                checkpoint()
            return {
                "output": {
                    "status": "success",
                    "result": _result_object(execution.result),
                    "evidence": _result_object(execution.evidence),
                    "diagnostics": list(execution.diagnostics),
                },
                "artifacts": [],
                "events": [],
            }

    def _select_generation(self, generation: str) -> None:
        if self._generation != generation:
            self._generation = generation
            self._context = ExecutionContext()


def _result_object(value: Any) -> dict[str, Any]:
    payload = jsonable(value)
    return dict(payload) if isinstance(payload, Mapping) else {"value": payload}


runtime_bridge = RuntimeProviderBridge()


def runtime_descriptor(tool_number: int) -> dict[str, Any]:
    try:
        return copy.deepcopy(_RUNTIME_BY_NUMBER[tool_number])
    except KeyError as exc:
        raise ValueError(f"unknown advanced CAD runtime tool number {tool_number}") from exc


def runtime_record(tool_number: int) -> tuple[dict[str, Any], Any]:
    """Return the dependency-free record shape admitted by Goal 6."""

    return runtime_descriptor(tool_number), partial(runtime_bridge.execute, tool_number)


def provide_022_form_sculpt() -> tuple[dict[str, Any], Any]:
    return runtime_record(22)


def provide_023_edit_form() -> tuple[dict[str, Any], Any]:
    return runtime_record(23)


def provide_024_thicken() -> tuple[dict[str, Any], Any]:
    return runtime_record(24)


def provide_025_patch() -> tuple[dict[str, Any], Any]:
    return runtime_record(25)


def provide_026_stitch() -> tuple[dict[str, Any], Any]:
    return runtime_record(26)


def provide_027_joint() -> tuple[dict[str, Any], Any]:
    return runtime_record(27)


def provide_028_as_built_joint() -> tuple[dict[str, Any], Any]:
    return runtime_record(28)


def provide_029_drive_joints() -> tuple[dict[str, Any], Any]:
    return runtime_record(29)


def provide_030_contact_sets() -> tuple[dict[str, Any], Any]:
    return runtime_record(30)


def provide_031_measure() -> tuple[dict[str, Any], Any]:
    return runtime_record(31)


def provide_032_section_analysis() -> tuple[dict[str, Any], Any]:
    return runtime_record(32)


def provide_033_interference() -> tuple[dict[str, Any], Any]:
    return runtime_record(33)


def provide_034_construct_plane() -> tuple[dict[str, Any], Any]:
    return runtime_record(34)


def provide_035_construct_axis() -> tuple[dict[str, Any], Any]:
    return runtime_record(35)


def provide_036_construct_point() -> tuple[dict[str, Any], Any]:
    return runtime_record(36)
