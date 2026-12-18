"""Deterministic JSON-schema descriptors for parametric tools 1 through 21."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .contracts import MAX_PROTOCOL_ITEMS, PROTOCOL_VERSION, PROVIDER_ID, TOOL_VERSION

_SCHEMA_URI = "https://json-schema.org/draft/2020-12/schema"
_NUMBER = {"type": "number"}
_POSITIVE = {"type": "number", "exclusiveMinimum": 0}
_NONNEGATIVE = {"type": "number", "minimum": 0}
_VEC2 = {
    "type": "array",
    "prefixItems": [_NUMBER, _NUMBER],
    "minItems": 2,
    "maxItems": 2,
}
_VEC3 = {
    "type": "array",
    "prefixItems": [_NUMBER, _NUMBER, _NUMBER],
    "minItems": 3,
    "maxItems": 3,
}
_POINTS2 = {"type": "array", "items": _VEC2, "minItems": 2}
_POINT_2_OR_3 = {"oneOf": [_VEC2, _VEC3]}
_POINTS_2_OR_3 = {
    "type": "array",
    "items": _POINT_2_OR_3,
    "minItems": 1,
    "maxItems": 256,
}
_ID = {"type": "string", "pattern": "^[A-Za-z][A-Za-z0-9_.:-]{0,127}$"}
_GENERATION_ID = {
    "type": "string",
    "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$",
}
_PATTERN_COUNT = {
    "type": "integer",
    "minimum": 1,
    "maximum": MAX_PROTOCOL_ITEMS,
}
_OBJECT = {"type": "object"}


def _axis_reference_schema() -> dict[str, Any]:
    return {
        "oneOf": [
            {"type": "string", "enum": ["X", "Y"]},
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["reference"],
                "properties": {
                    "reference": {"enum": ["X", "Y"]},
                },
            },
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["start_mm", "end_mm"],
                "properties": {"start_mm": _VEC2, "end_mm": _VEC2},
            },
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["start_mm", "end_mm"],
                "properties": {"start_mm": _VEC3, "end_mm": _VEC3},
            },
        ]
    }


@dataclass(frozen=True, slots=True)
class _ToolSpec:
    sequence: int
    tool_id: str
    category: str
    description: str
    required: tuple[str, ...]
    properties: dict[str, Any]
    risk_class: str
    capabilities: tuple[str, ...]
    artifact_types: tuple[str, ...]
    evidence: tuple[str, ...]


_SKETCH_ARTIFACTS = ("canonical_ir", "preview_scene")
_SKETCH_EVIDENCE = (
    "entity_mapping",
    "profile_state",
    "solver_status",
    "independent_validation",
)
_SOLID_ARTIFACTS = (
    "canonical_ir",
    "deterministic_source",
    "step",
    "stl",
    "topology_map",
    "preview_scene",
    "dfm_facts",
    "dfma_evaluation",
)
_SOLID_EVIDENCE = (
    "measured_bounds",
    "solid_count",
    "validity",
    "watertight",
    "feature_provenance",
)


def _selector_schema() -> dict[str, Any]:
    geometry_predicate = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "value"],
        "properties": {
            "kind": {"const": "geometry_class"},
            "value": {
                "oneOf": [
                    {"type": "string", "minLength": 1},
                    {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "maxItems": 16,
                    },
                ]
            },
        },
    }
    axis_predicate = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "direction"],
        "properties": {
            "kind": {"enum": ["axis_parallel", "direction", "normal"]},
            "direction": _VEC3,
            "tol_deg": {"type": "number", "minimum": 0, "maximum": 180},
        },
    }
    measure_predicate = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "field", "op", "value"],
        "properties": {
            "kind": {"const": "measure"},
            "field": {"enum": ["length_mm", "radius_mm", "diameter_mm", "area_mm2"]},
            "op": {"enum": ["eq", "gt", "gte", "lt", "lte"]},
            "value": _NUMBER,
            "tol_mm": _NONNEGATIVE,
        },
    }
    centroid_predicate = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "value"],
        "properties": {
            "kind": {"const": "centroid"},
            "value": _VEC3,
            "tol_mm": _NONNEGATIVE,
        },
    }
    owner_predicate = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", "feature_id"],
        "properties": {
            "kind": {"const": "adjacent_owner"},
            "feature_id": _ID,
        },
    }
    disambiguator = {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind"],
        "properties": {
            "kind": {"enum": ["extremum_along", "nearest_to", "largest", "smallest"]},
            "direction": _VEC3,
            "sense": {"enum": ["min", "max"]},
            "rank": {"type": "integer", "minimum": 0},
            "point_mm": _VEC3,
            "field": {"enum": ["length_mm", "radius_mm", "diameter_mm", "area_mm2"]},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "id",
            "owner_feature_id",
            "target_kind",
            "predicates",
            "cardinality",
        ],
        "properties": {
            "id": _ID,
            "owner_feature_id": _ID,
            "target_kind": {"enum": ["edge", "face", "vertex"]},
            "predicates": {
                "type": "array",
                "items": {
                    "oneOf": [
                        geometry_predicate,
                        axis_predicate,
                        measure_predicate,
                        centroid_predicate,
                        owner_predicate,
                    ]
                },
                "minItems": 1,
                "maxItems": 16,
            },
            "cardinality": {"enum": ["exactly_one", "all", "at_least_one"]},
            "disambiguator": {"oneOf": [disambiguator, {"type": "null"}]},
        },
    }


def _sketch(
    sequence: int,
    tool_id: str,
    description: str,
    required: tuple[str, ...],
    properties: dict[str, Any],
) -> _ToolSpec:
    common = {
        "document": _OBJECT,
        "document_id": _ID,
        "body_id": _ID,
        "construction": {"type": "boolean"},
        "feature_id": _ID,
        "sketch_id": _ID,
        "workplane": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "origin", "x_axis", "y_axis", "normal"],
            "properties": {
                "id": _ID,
                "origin": _VEC3,
                "x_axis": _VEC3,
                "y_axis": _VEC3,
                "normal": _VEC3,
            },
        },
        **properties,
    }
    return _ToolSpec(
        sequence,
        tool_id,
        "sketch",
        description,
        required,
        common,
        "parametric_edit",
        ("parametric_ir_v2",),
        _SKETCH_ARTIFACTS,
        _SKETCH_EVIDENCE,
    )


def _solid(
    sequence: int,
    tool_id: str,
    description: str,
    required: tuple[str, ...],
    properties: dict[str, Any],
) -> _ToolSpec:
    common = {
        "document": _OBJECT,
        "document_id": _ID,
        "feature_id": _ID,
        "plan": _OBJECT,
        "base_generation": _GENERATION_ID,
        "replace_existing": {"type": "boolean"},
        "operation": {"enum": ["add", "subtract", "intersect", "new"]},
        "selector": _selector_schema(),
        **properties,
    }
    return _ToolSpec(
        sequence,
        tool_id,
        "solid_feature",
        description,
        required,
        common,
        "kernel_geometry",
        ("cadquery", "opencascade", "geometry_evidence_v1"),
        _SOLID_ARTIFACTS,
        _SOLID_EVIDENCE,
    )


_SPECS = (
    _sketch(1, "sketch.line", "Create a finite line between two workplane points.",
            ("start", "end"), {"start": _VEC2, "end": _VEC2}),
    _sketch(2, "sketch.rectangle", "Create a rectangle by center/size or opposite corners.",
            ("mode",), {
                "mode": {"enum": ["center", "corners"]},
                "center": _VEC2,
                "width": _POSITIVE,
                "height": _POSITIVE,
                "corner_a": _VEC2,
                "corner_b": _VEC2,
            }),
    _sketch(3, "sketch.circle", "Create a circle from a radius or diameter.",
            ("center",), {
                "center": _VEC2,
                "radius": _POSITIVE,
                "diameter": _POSITIVE,
            }),
    _sketch(4, "sketch.arc", "Create an arc by three points, tangent, or center/endpoints.",
            ("mode",), {
                "mode": {"enum": ["three_points", "tangent", "center_endpoints"]},
                "start": _VEC2,
                "middle": _VEC2,
                "end": _VEC2,
                "center": _VEC2,
                "tangent": _VEC2,
                "clockwise": {"type": "boolean"},
                "major": {"type": "boolean"},
            }),
    _sketch(5, "sketch.spline", "Create a control-point or interpolation spline.",
            ("mode", "points"), {
                "mode": {"enum": ["control", "interpolation"]},
                "points": _POINTS2,
                "degree": {"type": "integer", "minimum": 1, "maximum": 9},
                "continuity": {"enum": ["C0", "C1", "C2", "G1", "G2"]},
                "closed": {"type": "boolean"},
            }),
    _sketch(6, "sketch.offset", "Offset stable sketch entities with explicit lineage.",
            ("document", "entity_ids", "distance"), {
                "entity_ids": {"type": "array", "items": _ID, "minItems": 1},
                "distance": _POSITIVE,
                "side": {"enum": ["left", "right", "both"]},
            }),
    _sketch(7, "sketch.mirror", "Mirror stable sketch entities about a semantic axis.",
            ("document", "entity_ids", "axis_start", "axis_end"), {
                "entity_ids": {"type": "array", "items": _ID, "minItems": 1},
                "axis_start": _VEC2,
                "axis_end": _VEC2,
            }),
    _sketch(8, "sketch.trim", "Trim an entity at an unambiguous intersection.",
            ("document", "entity_id", "cutter_entity_ids", "trim_point"), {
                "entity_id": _ID,
                "cutter_entity_ids": {
                    "type": "array",
                    "items": _ID,
                    "minItems": 1,
                    "maxItems": 64,
                },
                "trim_point": _VEC2,
            }),
    _sketch(9, "sketch.extend", "Extend an entity to an unambiguous target intersection.",
            ("document", "entity_id", "target_entity_ids", "endpoint"), {
                "entity_id": _ID,
                "target_entity_ids": {
                    "type": "array",
                    "items": _ID,
                    "minItems": 1,
                    "maxItems": 64,
                },
                "endpoint": {"enum": ["start", "end"]},
            }),
    _sketch(10, "sketch.dimension", "Add a canonical metric or angular sketch dimension.",
            ("document", "dimension_type", "value"), {
                "dimension_type": {"enum": [
                    "length", "horizontal_distance", "vertical_distance", "point_distance",
                    "angle", "radius", "diameter",
                ]},
                "entity_ids": {"type": "array", "items": _ID, "minItems": 1, "maxItems": 2},
                "references": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["entity_id", "point"],
                        "properties": {
                            "entity_id": _ID,
                            "point": {"enum": ["start", "end", "center", "mid", "entity"]},
                        },
                    },
                    "minItems": 2,
                    "maxItems": 2,
                },
                "value": _NUMBER,
                "unit": {"enum": ["mm", "cm", "m", "in", "deg", "rad"]},
            }),
    _sketch(11, "sketch.constraint", "Add a geometric constraint with solver diagnostics.",
            ("document", "constraint_type"), {
                "constraint_type": {"enum": [
                    "horizontal", "vertical", "coincident", "tangent", "equal", "parallel",
                    "perpendicular", "concentric", "fixed",
                ]},
                "entity_ids": {"type": "array", "items": _ID, "minItems": 1, "maxItems": 64},
                "references": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["entity_id", "point"],
                        "properties": {
                            "entity_id": _ID,
                            "point": {"enum": ["start", "end", "center", "mid", "entity"]},
                        },
                    },
                    "minItems": 2,
                    "maxItems": 2,
                },
            }),
    _solid(12, "solid.extrude", "Extrude a profile additively, subtractively, symmetrically, or two-sided.",
           ("profile", "distance"), {
               "profile": _OBJECT,
               "distance": _POSITIVE,
               "direction": _VEC3,
               "origin_mm": _VEC3,
               "symmetric": {"type": "boolean"},
               "distance_two": _NONNEGATIVE,
               "draft_angle": _NUMBER,
           }),
    _solid(13, "solid.revolve", "Revolve a profile around a semantic axis for a partial or full angle.",
           ("profile", "axis", "angle"), {
               "profile": _OBJECT,
               "axis": _axis_reference_schema(),
               "angle": _POSITIVE,
           }),
    _solid(14, "solid.sweep", "Sweep a profile along a path with explicit orientation behavior.",
           ("profile", "path"), {
               "profile": _OBJECT,
               "path": _OBJECT,
               "orientation": {"enum": ["corrected", "frenet"]},
               "result": {"enum": ["solid", "surface"]},
               "transition": {"enum": ["right", "round", "transformed"]},
           }),
    _solid(15, "solid.loft", "Loft ordered profiles into a solid or surface.",
           ("profiles",), {
               "profiles": {"type": "array", "items": _OBJECT, "minItems": 2},
               "result": {"enum": ["solid", "surface"]},
               "transition": {"enum": ["smooth", "ruled"]},
           }),
    _solid(16, "solid.hole", "Cut drilled, clearance, tapped, countersunk, or counterbored holes.",
           ("hole_type", "diameter", "depth"), {
               "hole_type": {"enum": [
                   "drilled", "clearance", "tapped", "countersunk", "counterbored",
               ]},
               "diameter": _POSITIVE,
               "depth": {"oneOf": [_POSITIVE, {"const": "through"}]},
               "termination": {"enum": ["through", "blind"]},
               "axis": _VEC3,
               "center_mm": _VEC3,
               "centers_mm": {"type": "array", "items": _VEC3, "minItems": 1},
               "points": _POINTS_2_OR_3,
               "face_selector": _selector_schema(),
               "standard": {"type": "string"},
               "thread_size": {"type": "string"},
               "minor_diameter_mm": _POSITIVE,
               "thread_standard": {"type": "string"},
               "counter_diameter": _POSITIVE,
               "counter_depth": _POSITIVE,
               "countersink_angle": {
                   "type": "number",
                   "exclusiveMinimum": 0,
                   "exclusiveMaximum": 180,
               },
           }),
    _solid(17, "solid.thread", "Create modeled or explicitly cosmetic internal/external threads.",
           ("thread_type", "representation", "diameter", "pitch", "length"), {
               "thread_type": {"enum": ["internal", "external"]},
               "representation": {"enum": ["modeled", "cosmetic"]},
               "diameter": _POSITIVE,
               "pitch": _POSITIVE,
               "length": _POSITIVE,
               "handedness": {"enum": ["right", "left"]},
               "center_mm": _VEC3,
               "axis": _VEC3,
               "thread_height_mm": _POSITIVE,
               "standard": {"type": "string"},
           }),
    _solid(18, "solid.shell", "Shell a body inward or outward while removing semantic faces.",
           ("thickness", "remove_faces"), {
               "thickness": _POSITIVE,
               "direction": {"enum": ["inward", "outward"]},
               "join": {"enum": ["arc", "intersection"]},
               "remove_faces": {"type": "array", "items": _selector_schema(), "minItems": 1},
           }),
    _solid(19, "solid.fillet", "Fillet edges selected by stable semantic predicates.",
           ("radius", "selector"), {"radius": _POSITIVE}),
    _solid(20, "solid.chamfer", "Chamfer edges selected by stable semantic predicates.",
           ("distance", "selector"), {"distance": _POSITIVE, "distance_two": _POSITIVE}),
    _solid(21, "solid.pattern", "Pattern a seed rectangularly, circularly, or along a path.",
           ("pattern_type", "seed_feature_id", "count"), {
               "pattern_type": {"enum": ["rectangular", "circular", "path"]},
               "seed_feature_id": _ID,
               "count": _PATTERN_COUNT,
               "spacing": _POSITIVE,
               "count_two": _PATTERN_COUNT,
               "spacing_two": _POSITIVE,
               "angle": {"type": "number", "exclusiveMinimum": 0, "maximum": 360},
               "path": _OBJECT,
               "distribution": {"enum": ["spacing", "extent"]},
               "center_mm": _VEC3,
               "axis": _VEC3,
               "centered": {"type": "boolean"},
               "align_to_path": {"type": "boolean"},
               "include_seed": {"type": "boolean"},
           }),
)


def _argument_schema(spec: _ToolSpec) -> dict[str, Any]:
    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": list(spec.required),
        "properties": spec.properties,
    }
    conditional: dict[str, tuple[tuple[str, ...], ...]] = {
        "sketch.rectangle": (
            ("mode=center", "center", "width", "height"),
            ("mode=corners", "corner_a", "corner_b"),
        ),
        "sketch.arc": (
            ("mode=three_points", "start", "middle", "end"),
            ("mode=tangent", "start", "end", "tangent"),
            ("mode=center_endpoints", "center", "start", "end"),
        ),
        "sketch.circle": (("radius",), ("diameter",)),
    }
    branches = conditional.get(spec.tool_id)
    if branches:
        one_of = []
        for fields in branches:
            branch: dict[str, Any] = {"required": []}
            mode_marker = fields[0] if fields and fields[0].startswith("mode=") else None
            required = fields[1:] if mode_marker else fields
            branch["required"] = list(required)
            if mode_marker:
                branch["properties"] = {"mode": {"const": mode_marker.split("=", 1)[1]}}
            elif spec.tool_id == "sketch.circle":
                other = "diameter" if fields[0] == "radius" else "radius"
                branch["properties"] = {other: {"const": None}}
            one_of.append(branch)
        schema["oneOf"] = one_of
    if spec.tool_id == "sketch.dimension":
        dimension_branches = []
        for kind in ("length", "radius", "diameter"):
            dimension_branches.append({
                "required": ["entity_ids"],
                "properties": {
                    "dimension_type": {"const": kind},
                    "entity_ids": {
                        "type": "array",
                        "items": _ID,
                        "minItems": 1,
                        "maxItems": 1,
                    },
                },
            })
        dimension_branches.append({
            "required": ["entity_ids"],
            "properties": {
                "dimension_type": {"const": "angle"},
                "entity_ids": {
                    "type": "array",
                    "items": _ID,
                    "minItems": 2,
                    "maxItems": 2,
                },
            },
        })
        for kind in ("horizontal_distance", "vertical_distance", "point_distance"):
            dimension_branches.append({
                "required": ["references"],
                "properties": {"dimension_type": {"const": kind}},
            })
        schema["oneOf"] = dimension_branches
    if spec.tool_id == "sketch.constraint":
        constraint_branches = []
        for kind in ("horizontal", "vertical"):
            constraint_branches.append({
                "required": ["entity_ids"],
                "properties": {
                    "constraint_type": {"const": kind},
                    "entity_ids": {
                        "type": "array",
                        "items": _ID,
                        "minItems": 1,
                        "maxItems": 1,
                    },
                },
            })
        constraint_branches.append({
            "required": ["references"],
            "properties": {"constraint_type": {"const": "coincident"}},
        })
        for kind in ("tangent", "equal", "parallel", "perpendicular", "concentric"):
            constraint_branches.append({
                "required": ["entity_ids"],
                "properties": {
                    "constraint_type": {"const": kind},
                    "entity_ids": {
                        "type": "array",
                        "items": _ID,
                        "minItems": 2,
                        "maxItems": 2,
                    },
                },
            })
        constraint_branches.append({
            "required": ["entity_ids"],
            "properties": {"constraint_type": {"const": "fixed"}},
        })
        schema["oneOf"] = constraint_branches

    if spec.category == "solid_feature":
        # A call may start a new plan, or supply exactly one prior plan/document.
        # Explicitly supplying both is ambiguous and therefore invalid.
        schema.setdefault("allOf", []).append({
            "oneOf": [
                {
                    "required": ["plan"],
                    "properties": {"document": {"const": None}},
                },
                {
                    "required": ["document"],
                    "properties": {"plan": {"const": None}},
                },
                {
                    "properties": {
                        "plan": {"const": None},
                        "document": {"const": None},
                    }
                },
            ]
        })

    body_context = {"oneOf": [{"required": ["plan"]}, {"required": ["document"]}]}
    if spec.tool_id == "solid.hole":
        schema.setdefault("allOf", []).extend([
            body_context,
            {
                "oneOf": [
                    {
                        "properties": {
                            "depth": {"const": "through"},
                            "termination": {"const": "through"},
                        }
                    },
                    {
                        "properties": {
                            "depth": _POSITIVE,
                            "termination": {"const": "blind"},
                        }
                    },
                ]
            },
            {
                "oneOf": [
                    {
                        "properties": {
                            "hole_type": {
                                "enum": ["drilled", "clearance", "tapped"]
                            }
                        }
                    },
                    {
                        "required": ["counter_diameter", "counter_depth"],
                        "properties": {"hole_type": {"const": "counterbored"}},
                    },
                    {
                        "required": ["counter_diameter"],
                        "properties": {"hole_type": {"const": "countersunk"}},
                    },
                ]
            },
        ])
    elif spec.tool_id == "solid.thread":
        schema.setdefault("allOf", []).append({
            "oneOf": [
                {
                    "properties": {
                        "representation": {"const": "modeled"},
                        "thread_type": {"const": "external"},
                    }
                },
                {
                    **body_context,
                    "properties": {
                        "representation": {"const": "modeled"},
                        "thread_type": {"const": "internal"},
                    },
                },
                {
                    **body_context,
                    "properties": {"representation": {"const": "cosmetic"}},
                },
            ]
        })
    elif spec.tool_id in {
        "solid.shell",
        "solid.fillet",
        "solid.chamfer",
        "solid.pattern",
    }:
        schema.setdefault("allOf", []).append(body_context)

    if spec.tool_id == "solid.pattern":
        repeated_count = {
            "type": "integer",
            "minimum": 2,
            "maximum": MAX_PROTOCOL_ITEMS,
        }
        schema.setdefault("allOf", []).append({
            "oneOf": [
                {
                    "required": ["spacing"],
                    "properties": {
                        "pattern_type": {"const": "rectangular"},
                        "count": repeated_count,
                    },
                },
                {
                    "properties": {
                        "pattern_type": {"const": "circular"},
                        "count": repeated_count,
                    }
                },
                {
                    "required": ["path", "distribution", "spacing"],
                    "properties": {
                        "pattern_type": {"const": "path"},
                        "distribution": {"const": "spacing"},
                        "count": repeated_count,
                    },
                },
                {
                    "required": ["path"],
                    "properties": {
                        "pattern_type": {"const": "path"},
                        "distribution": {"const": "extent"},
                        "count": repeated_count,
                    },
                },
            ]
        })
    return schema


def _input_schema(spec: _ToolSpec) -> dict[str, Any]:
    return {
        "$schema": _SCHEMA_URI,
        "type": "object",
        "additionalProperties": False,
        "required": [
            "call_id",
            "tool_id",
            "tool_version",
            "arguments",
            "workspace",
            "generation",
            "dry_run",
        ],
        "properties": {
            "call_id": _ID,
            "tool_id": {"const": spec.tool_id},
            "tool_version": {"const": TOOL_VERSION},
            "arguments": _argument_schema(spec),
            "workspace": {"type": "string", "minLength": 1},
            "generation": _GENERATION_ID,
            "dry_run": {"type": "boolean"},
        },
    }


def _output_schema() -> dict[str, Any]:
    return {
        "$schema": _SCHEMA_URI,
        "type": "object",
        "additionalProperties": False,
        "required": [
            "status",
            "artifacts",
            "measurements",
            "evidence",
            "warnings",
            "provenance",
            "error",
        ],
        "properties": {
            "status": {"enum": ["success", "dry_run", "failure"]},
            "artifacts": {"type": ["array", "object"]},
            "measurements": {"type": "object"},
            "evidence": {"type": ["array", "object"]},
            "warnings": {"type": "array", "items": {"type": "string"}},
            "provenance": {"type": "object"},
            "error": {"type": ["object", "null"]},
        },
    }


def build_descriptors() -> tuple[dict[str, Any], ...]:
    descriptors = []
    for spec in sorted(_SPECS, key=lambda item: item.tool_id):
        descriptors.append({
            "protocol_version": PROTOCOL_VERSION,
            "provider_id": PROVIDER_ID,
            "tool_id": spec.tool_id,
            "version": TOOL_VERSION,
            "sequence": spec.sequence,
            "category": spec.category,
            "description": spec.description,
            "input_schema": _input_schema(spec),
            "output_schema": _output_schema(),
            "risk_class": spec.risk_class,
            "required_capabilities": list(spec.capabilities),
            "artifact_types": list(spec.artifact_types),
            "evidence_requirements": list(spec.evidence),
        })
    return tuple(descriptors)


def canonical_descriptor_json() -> str:
    """Return byte-stable descriptor serialization for hashes and discovery tests."""

    return json.dumps(build_descriptors(), sort_keys=True, separators=(",", ":"))


TOOL_IDS = tuple(spec.tool_id for spec in sorted(_SPECS, key=lambda item: item.sequence))
