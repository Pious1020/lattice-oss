"""Closed model-facing schemas for the production CAD-domain provider.

The tooling runtime intentionally supports a small deterministic JSON-Schema
subset.  These schemas use only that subset and mirror the stricter semantic
admission performed by each handler.  Cross-field invariants (for example a
``kind`` selecting the matching parameter branch) are rechecked by the handler
before any kernel work.
"""

from __future__ import annotations

import copy
from typing import Any

from .analysis_contracts import ANALYSIS_KINDS, ANALYSIS_PARAMETER_CONTRACTS
from .contracts import DOMAIN_TOOL_IDS


def input_schema(tool_id: str) -> dict[str, Any]:
    """Return a private copy of the closed invocation-argument schema."""

    if tool_id not in DOMAIN_TOOL_IDS:
        raise KeyError(tool_id)
    return _obj(
        {
            "document_id": _id(),
            "input_artifacts": _array(_artifact(), maximum=64),
            "plan": copy.deepcopy(_PLANS[tool_id]),
            "schema_version": {"const": 1},
            "units": _enum("inch", "mm"),
        },
        required=("document_id", "plan", "schema_version", "units"),
    )


def _obj(properties: dict[str, Any], *, required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "additionalProperties": False,
        "properties": properties,
        "required": list(required),
        "type": "object",
    }


def _array(items: dict[str, Any], *, minimum: int = 0, maximum: int = 2_048) -> dict[str, Any]:
    return {
        "items": items,
        "maxItems": maximum,
        "minItems": minimum,
        "type": "array",
    }


def _enum(*values: str) -> dict[str, Any]:
    return {"enum": list(values), "type": "string"}


def _string(maximum: int = 16_384) -> dict[str, Any]:
    return {"maxLength": maximum, "type": "string"}


def _id() -> dict[str, Any]:
    return {
        "maxLength": 128,
        "pattern": "^[A-Za-z][A-Za-z0-9_.:-]{0,127}$",
        "type": "string",
    }


def _sha256() -> dict[str, Any]:
    return {"pattern": "^[a-f0-9]{64}$", "type": "string"}


def _number(minimum: float = -1_000_000, maximum: float = 1_000_000) -> dict[str, Any]:
    # Preserve legacy descriptor shapes when their lower bound is negative.
    # New contracts that require an exact signed interval use _bounded_number.
    result: dict[str, Any] = {"type": "number"}
    if minimum >= 0:
        result["minimum"] = minimum
    if maximum >= 0:
        result["maximum"] = maximum
    return result


def _bounded_number(minimum: float, maximum: float) -> dict[str, Any]:
    """Return an inclusive numeric interval, including signed lower bounds."""

    return {"maximum": maximum, "minimum": minimum, "type": "number"}


def _positive(maximum: float = 1_000_000) -> dict[str, Any]:
    return {"exclusiveMinimum": 0, "maximum": maximum, "type": "number"}


def _integer(minimum: int = 0, maximum: int = 2_048) -> dict[str, Any]:
    return {"maximum": maximum, "minimum": minimum, "type": "integer"}


def _vector(size: int) -> dict[str, Any]:
    return {
        "maxItems": size,
        "minItems": size,
        "prefixItems": [_number() for _ in range(size)],
        "type": "array",
    }


def _positive_vector(size: int) -> dict[str, Any]:
    return {
        "maxItems": size,
        "minItems": size,
        "prefixItems": [_positive() for _ in range(size)],
        "type": "array",
    }


def _artifact() -> dict[str, Any]:
    return _obj(
        {"artifact_id": _id(), "media_type": _string(128), "sha256": _sha256()},
        required=("artifact_id", "media_type", "sha256"),
    )


def _string_array(maximum: int = 256) -> dict[str, Any]:
    return _array(_id(), maximum=maximum)


def _draft_properties() -> dict[str, Any]:
    return _obj(
        {
            "color": _integer(1, 255),
            "group": _string(128),
            "linetype": _string(64),
            "lineweight": _integer(0, 211),
        }
    )


def _draft_common(extra: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return _obj(
        {
            "id": _id(),
            "kind": _string(32),
            "layer": _string(128),
            "properties": _draft_properties(),
            **extra,
        },
        required=("id", "kind", *required),
    )


def _draft_entity() -> dict[str, Any]:
    return {
        "oneOf": [
            _draft_common(
                {"kind": {"const": "line"}, "start": _vector(2), "end": _vector(2)},
                ("start", "end"),
            ),
            _draft_common(
                {
                    "kind": {"const": "polyline"},
                    "points": _array(_vector(2), minimum=2, maximum=256),
                    "closed": {"type": "boolean"},
                },
                ("points",),
            ),
            _draft_common(
                {
                    "kind": {"const": "rectangle"},
                    "center": _vector(2),
                    "width": _positive(),
                    "height": _positive(),
                    "rotation_deg": _number(-36_000, 36_000),
                },
                ("center", "width", "height"),
            ),
            _draft_common(
                {
                    "kind": {"const": "polygon"},
                    "center": _vector(2),
                    "radius": _positive(),
                    "sides": _integer(3, 256),
                    "rotation_deg": _number(-36_000, 36_000),
                },
                ("center", "radius", "sides"),
            ),
            _draft_common(
                {"kind": {"const": "circle"}, "center": _vector(2), "radius": _positive()},
                ("center", "radius"),
            ),
            _draft_common(
                {
                    "kind": {"const": "arc"},
                    "center": _vector(2),
                    "radius": _positive(),
                    "start_angle_deg": _number(-36_000, 36_000),
                    "end_angle_deg": _number(-36_000, 36_000),
                },
                ("center", "radius", "start_angle_deg", "end_angle_deg"),
            ),
            *[
                _draft_common(
                    {
                        "kind": {"const": kind},
                        "insert": _vector(2),
                        "text": _string(4_096),
                        "height": _positive(),
                        "rotation_deg": _number(-36_000, 36_000),
                    },
                    ("insert", "text", "height"),
                )
                for kind in ("text", "mtext")
            ],
            _draft_common(
                {
                    "kind": {"const": "hatch"},
                    "boundary_ids": _string_array(32),
                    "pattern": _string(64),
                    "scale": _positive(),
                    "angle_deg": _number(-36_000, 36_000),
                },
                ("boundary_ids",),
            ),
            _draft_common(
                {
                    "kind": {"const": "dimension"},
                    "dimension_type": _enum(
                        "aligned", "angular", "diameter", "linear", "ordinate", "radius"
                    ),
                    "references": _string_array(4),
                    "location": _vector(2),
                    "prefix": _string(64),
                    "suffix": _string(64),
                    "override": {"type": ["null", "number"]},
                },
                ("dimension_type", "references", "location"),
            ),
            _draft_common(
                {
                    "kind": {"const": "insert"},
                    "block_name": _id(),
                    "insert": _vector(2),
                    "scale": _positive(),
                    "rotation_deg": _number(-36_000, 36_000),
                },
                ("block_name", "insert"),
            ),
            _draft_common({"kind": {"const": "point"}, "point": _vector(2)}, ("point",)),
        ]
    }


def _drafting_plan() -> dict[str, Any]:
    operation = _obj(
        {
            "id": _id(),
            "kind": _enum(
                "array_polar",
                "array_rectangular",
                "break",
                "chamfer",
                "divide",
                "explode",
                "extend",
                "fillet",
                "match_properties",
                "measure",
                "mirror",
                "offset",
                "rotate",
                "scale",
                "trim",
            ),
            "entity_ids": _string_array(),
            "angle_deg": _number(-36_000, 36_000),
            "axis_end": _vector(2),
            "axis_start": _vector(2),
            "count": _integer(1, 256),
            "count_x": _integer(1, 256),
            "count_y": _integer(1, 256),
            "distance": _number(),
            "factor": _positive(),
            "new_end": _vector(2),
            "new_start": _vector(2),
            "origin": _vector(2),
            "point": _vector(2),
            "property_source_id": _id(),
            "radius": _positive(),
            "spacing": _positive(),
            "spacing_x": _positive(),
            "spacing_y": _positive(),
            "target_id": _id(),
        },
        required=("id", "kind", "entity_ids"),
    )
    reference = _obj(
        {"entity_id": _id(), "point": _enum("start", "end", "center")},
        required=("entity_id", "point"),
    )
    constraint = _obj(
        {
            "id": _id(),
            "kind": _string(64),
            "entity_ids": _string_array(8),
            "references": _array(reference, maximum=8),
            "tolerance": _positive(1.0),
        },
        required=("id", "kind", "entity_ids"),
    )
    query = _obj(
        {
            "id": _id(),
            "kind": _enum("center", "endpoint", "length", "midpoint", "nearest", "ortho"),
            "entity_id": _id(),
            "direction": _vector(2),
            "origin": _vector(2),
            "point": _vector(2),
        },
        required=("id", "kind", "entity_id"),
    )
    layer = _obj(
        {
            "name": _string(128),
            "color": _integer(1, 255),
            "linetype": _string(64),
            "lineweight": _integer(0, 211),
        },
        required=("name",),
    )
    block = _obj(
        {"name": _id(), "entities": _array(_draft_entity(), maximum=512)},
        required=("name", "entities"),
    )
    return _obj(
        {
            "blocks": _array(block, maximum=64),
            "constraints": _array(constraint, maximum=256),
            "entities": _array(_draft_entity(), maximum=512),
            "exports": _array(_enum("dxf", "svg"), minimum=1, maximum=2),
            "layers": _array(layer, minimum=1, maximum=64),
            "operations": _array(operation, maximum=256),
            "queries": _array(query, maximum=256),
        },
        required=("entities", "exports"),
    )


def _profile() -> dict[str, Any]:
    return {
        "oneOf": [
            _obj({"type": {"const": "circle"}, "radius": _positive()}, required=("type", "radius")),
            _obj(
                {
                    "type": {"const": "annulus"},
                    "inner_radius": _positive(),
                    "outer_radius": _positive(),
                },
                required=("type", "inner_radius", "outer_radius"),
            ),
            _obj(
                {
                    "type": {"const": "rectangle"},
                    "width": _positive(),
                    "height": _positive(),
                    "centered": {"type": "boolean"},
                },
                required=("type", "width", "height"),
            ),
            _obj(
                {"type": {"const": "slot"}, "length": _positive(), "width": _positive()},
                required=("type", "length", "width"),
            ),
            _obj(
                {
                    "type": {"const": "polygon"},
                    "points": _array(_vector(2), minimum=3, maximum=256),
                },
                required=("type", "points"),
            ),
        ]
    }


def _selector() -> dict[str, Any]:
    dimension_values = _obj(
        {
            "area_mm2": _positive(),
            "diameter_mm": _positive(),
            "length_mm": _positive(),
            "radius_mm": _positive(),
        }
    )
    return _obj(
        {
            "id": _id(),
            "target_kind": _enum("edge", "face", "vertex"),
            "topology_type": _enum("edge", "face", "vertex"),
            "geometry_class": _string(64),
            "direction": _vector(3),
            "dimensions": dimension_values,
            "tolerance": _positive(100.0),
            "linear_tolerance_mm": _positive(100.0),
            "angular_tolerance_deg": _positive(180.0),
            "cardinality": _enum("all", "at_least_one", "exactly_one"),
            "owner_feature_id": _id(),
            "disambiguator": _enum("largest", "smallest", "first", "last"),
        },
        required=("id",),
    )


def _base_parameters() -> dict[str, dict[str, Any]]:
    section = _obj({"z": _number(), "profile": _profile()}, required=("z", "profile"))
    interface = _obj(
        {
            "kind": _enum("round", "keyed", "spline"),
            "diameter": _positive(),
            "fit_clearance": _number(0),
            "keyway_depth": _positive(),
            "keyway_width": _positive(),
            "module": _positive(),
            "pressure_angle_deg": _positive(180),
            "teeth": _integer(3, 512),
        },
        required=("kind",),
    )
    schemas = [
            _obj(
                {
                    "length": _positive(),
                    "width": _positive(),
                    "height": _positive(),
                    "centered": {"type": "boolean"},
                    "origin": _vector(3),
                },
                required=("length", "width", "height"),
            ),
            _obj(
                {
                    "radius": _positive(),
                    "height": _positive(),
                    "angle_deg": _positive(360),
                    "axis": _vector(3),
                    "origin": _vector(3),
                },
                required=("radius", "height"),
            ),
            _obj(
                {
                    "bottom_radius": _positive(),
                    "top_radius": _number(0),
                    "height": _positive(),
                    "axis": _vector(3),
                    "origin": _vector(3),
                },
                required=("bottom_radius", "top_radius", "height"),
            ),
            _obj(
                {"radius": _positive(), "angle_deg": _positive(360), "origin": _vector(3)},
                required=("radius",),
            ),
            _obj(
                {
                    "major_radius": _positive(),
                    "minor_radius": _positive(),
                    "angle_deg": _positive(360),
                    "origin": _vector(3),
                },
                required=("major_radius", "minor_radius"),
            ),
            _obj(
                {
                    "profile": _profile(),
                    "distance": _positive(),
                    "both": {"type": "boolean"},
                    "taper_deg": _number(-89, 89),
                },
                required=("profile", "distance"),
            ),
            _obj(
                {
                    "profile": _profile(),
                    "angle_deg": _positive(360),
                    "axis_start": _vector(2),
                    "axis_end": _vector(2),
                },
                required=("profile", "angle_deg"),
            ),
            _obj(
                {
                    "profile": _obj(
                        {"type": {"const": "circle"}, "radius": _positive()},
                        required=("type", "radius"),
                    ),
                    "path": _array(_vector(3), minimum=2, maximum=128),
                    "frenet": {"type": "boolean"},
                    "transition": _enum("right", "round", "transformed"),
                },
                required=("profile", "path"),
            ),
            _obj(
                {"sections": _array(section, minimum=2, maximum=64), "ruled": {"type": "boolean"}},
                required=("sections",),
            ),
            _obj(
                {"artifact_id": _id(), "sha256": _sha256(), "format": _enum("iges", "step")},
                required=("artifact_id", "sha256", "format"),
            ),
            _obj(
                {
                    "teeth": _integer(6, 512),
                    "pitch": _positive(),
                    "roller_diameter": _positive(),
                    "thickness": _positive(),
                    "bore_diameter": _positive(),
                    "clearance": _number(0),
                    "hub_diameter": _positive(),
                    "hub_thickness": _positive(),
                    "interface": interface,
                    "tooth_style": _string(64),
                },
                required=("teeth", "pitch", "roller_diameter", "thickness", "bore_diameter"),
            ),
        ]
    kinds = (
        "box",
        "cylinder",
        "cone",
        "sphere",
        "torus",
        "extrude",
        "revolve",
        "sweep",
        "loft",
        "import_body",
        "sprocket",
    )
    return dict(zip(kinds, schemas, strict=True))


def _feature_parameters() -> dict[str, dict[str, Any]]:
    base_parameters = _base_parameters()
    tool = {
        "oneOf": [
            _obj(
                {"kind": {"const": kind}, "parameters": base_parameters[kind]},
                required=("kind", "parameters"),
            )
            for kind in base_parameters
            if kind not in {"import_body", "sprocket"}
        ]
    }
    selector_value = {"oneOf": [_id(), _selector()]}
    schemas = [
            _obj(
                {"operation": _enum("cut", "intersect", "union"), "tool": tool},
                required=("operation", "tool"),
            ),
            _obj(
                {
                    "operation": _enum("chamfer", "fillet"),
                    "distance": _positive(),
                    "second_distance": _positive(),
                    "selector": selector_value,
                },
                required=("operation", "distance", "selector"),
            ),
            {
                "oneOf": [
                    _obj(
                        {
                            "hole_type": {"const": "simple"},
                            "diameter": _positive(),
                            "depth": _positive(),
                            "positions": _array(_vector(2), maximum=256),
                            "through": {"type": "boolean"},
                        },
                        required=("hole_type", "diameter", "depth", "positions"),
                    ),
                    _obj(
                        {
                            "hole_type": {"const": "counterbore"},
                            "diameter": _positive(),
                            "depth": _positive(),
                            "positions": _array(_vector(2), maximum=256),
                            "counterbore_depth": _positive(),
                            "counterbore_diameter": _positive(),
                            "through": {"type": "boolean"},
                        },
                        required=("hole_type", "diameter", "depth", "positions", "counterbore_depth", "counterbore_diameter"),
                    ),
                    _obj(
                        {
                            "hole_type": {"const": "countersink"},
                            "diameter": _positive(),
                            "depth": _positive(),
                            "positions": _array(_vector(2), maximum=256),
                            "countersink_angle_deg": _positive(180),
                            "countersink_diameter": _positive(),
                            "through": {"type": "boolean"},
                        },
                        required=("hole_type", "diameter", "depth", "positions", "countersink_angle_deg", "countersink_diameter"),
                    ),
                ]
            },
            _obj(
                {
                    "plane": {"oneOf": [_enum("XY", "XZ", "YZ"), _vector(3)]},
                    "base_point": _vector(3),
                    "union": {"type": "boolean"},
                },
                required=("plane",),
            ),
            {
                "oneOf": [
                    _obj(
                        {
                            "pattern_type": {"const": "linear"},
                            "count": _integer(2, 256),
                            "count_y": _integer(1, 256),
                            "fuse": {"type": "boolean"},
                            "spacing": _positive(),
                            "spacing_y": _positive(),
                        },
                        required=("pattern_type", "count", "spacing"),
                    ),
                    _obj(
                        {
                            "pattern_type": {"const": "circular"},
                            "count": _integer(2, 256),
                            "angle_deg": _positive(360),
                            "axis": _vector(3),
                            "center": _vector(3),
                            "fuse": {"type": "boolean"},
                        },
                        required=("pattern_type", "count"),
                    ),
                ]
            },
            _obj(
                {
                    "height": _positive(),
                    "path": _array(_vector(2), minimum=2, maximum=2),
                    "thickness": _positive(),
                    "draft_deg": _number(0, 45),
                },
                required=("height", "path", "thickness"),
            ),
            _obj({"factors": _positive_vector(3), "origin": _vector(3)}, required=("factors",)),
            _obj({"selector": selector_value}, required=("selector",)),
            _obj(
                {
                    "remove_face_selector": selector_value,
                    "thickness": _positive(),
                    "direction": _enum("inward", "outward"),
                    "join": _enum("arc", "intersection"),
                },
                required=("remove_face_selector", "thickness"),
            ),
            _obj(
                {
                    "diameter": _positive(),
                    "length": _positive(),
                    "pitch": _positive(),
                    "representation": _enum("cosmetic", "modeled"),
                    "thread_type": _enum("external", "internal"),
                    "handedness": _enum("left", "right"),
                    "origin": _vector(3),
                    "thread_height": _positive(),
                },
                required=("diameter", "length", "pitch", "representation", "thread_type"),
            ),
            _obj(
                {
                    "axis_end": _vector(3),
                    "axis_start": _vector(3),
                    "rotation_deg": _number(-36_000, 36_000),
                    "translation": _vector(3),
                }
            ),
        ]
    kinds = (
        "boolean",
        "edge_finish",
        "hole",
        "mirror",
        "pattern",
        "rib",
        "scale",
        "semantic_selector",
        "shell",
        "thread",
        "translate_rotate",
    )
    return dict(zip(kinds, schemas, strict=True))


def _solid_plan() -> dict[str, Any]:
    base_parameters = _base_parameters()
    base = {
        "oneOf": [
            _obj(
                {"id": _id(), "kind": {"const": kind}, "parameters": parameters},
                required=("kind", "parameters"),
            )
            for kind, parameters in base_parameters.items()
        ]
    }
    feature_parameters = _feature_parameters()
    feature = {
        "oneOf": [
            _obj(
                {"id": _id(), "kind": {"const": kind}, "parameters": parameters},
                required=("id", "kind", "parameters"),
            )
            for kind, parameters in feature_parameters.items()
        ]
    }
    body = _obj(
        {
            "id": _id(),
            "base": base,
            "features": _array(feature, maximum=256),
            "material": _string(128),
            "name": _string(200),
        },
        required=("id", "base"),
    )
    construction = _obj(
        {
            "id": _id(),
            "kind": _enum("axis", "plane"),
            "origin": _vector(3),
            "direction": _vector(3),
        },
        required=("id", "kind", "origin", "direction"),
    )
    return _obj(
        {
            "bodies": _array(body, minimum=1, maximum=64),
            "construction_geometry": _array(construction, maximum=128),
            "selectors": _array(_selector(), maximum=256),
            "exports": _array(_enum("step", "stl"), minimum=1, maximum=2),
        },
        required=("bodies", "exports"),
    )


def _surface_parameters() -> dict[str, dict[str, Any]]:
    section = _obj(
        {"points": _array(_vector(3), minimum=2, maximum=256), "closed": {"type": "boolean"}},
        required=("points",),
    )
    schemas = [
            _obj(
                {
                    "origin": _vector(3),
                    "normal": _vector(3),
                    "width": _positive(),
                    "height": _positive(),
                },
                required=("origin", "normal", "width", "height"),
            ),
            _obj(
                {"start": _vector(3), "end": _vector(3), "vector": _vector(3)},
                required=("start", "end", "vector"),
            ),
            _obj(
                {
                    "axis": _vector(3),
                    "axis_origin": _vector(3),
                    "height": _positive(),
                    "radius": _positive(),
                    "angle_deg": _positive(360),
                },
                required=("axis", "axis_origin", "height", "radius"),
            ),
            _obj(
                {"sections": _array(section, minimum=2, maximum=64), "closed": {"type": "boolean"}},
                required=("sections",),
            ),
            _obj(
                {
                    "boundary": _array(_vector(3), minimum=3, maximum=256),
                    "continuity": _enum("G0", "G1", "G2"),
                },
                required=("boundary", "continuity"),
            ),
            _obj(
                {
                    "vertices": _array(_vector(3), minimum=3, maximum=2_048),
                    "faces": _array(
                        _array(_integer(0, 2_047), minimum=3, maximum=32), minimum=1, maximum=2_048
                    ),
                    "subdivision_level": _integer(0, 6),
                },
                required=("vertices", "faces"),
            ),
        ]
    return {
        "planar": schemas[0],
        "extruded": schemas[1],
        "revolved": schemas[2],
        "boundary_loft": schemas[3],
        "ruled": schemas[3],
        "filled_patch": schemas[4],
        "subdivision": schemas[5],
    }


def _surface_plan() -> dict[str, Any]:
    modifier_parameters = dict(
        zip(
            ("offset", "project_curve", "sculpt_boolean", "trim_extend"),
            [
            _obj({"distance": _number(), "normal": _vector(3)}, required=("distance", "normal")),
            {
                "oneOf": [
                    _obj(
                        {
                            "curve_points": _array(_vector(3), minimum=2, maximum=512),
                            "surface_type": {"const": "plane"},
                        },
                        required=("curve_points", "surface_type"),
                    ),
                    _obj(
                        {
                            "curve_points": _array(_vector(3), minimum=2, maximum=512),
                            "surface_type": {"const": "cylinder"},
                            "radius": _positive(),
                        },
                        required=("curve_points", "surface_type", "radius"),
                    ),
                ]
            },
            _obj(
                {
                    "box_max": _vector(3),
                    "box_min": _vector(3),
                    "operation": _enum("cut", "intersect", "union"),
                },
                required=("box_max", "box_min", "operation"),
            ),
            _obj(
                {"box_max": _vector(3), "box_min": _vector(3), "mode": _enum("extend", "trim")},
                required=("box_max", "box_min", "mode"),
            ),
            ],
            strict=True,
        )
    )
    modifier = {
        "oneOf": [
            _obj(
                {"id": _id(), "kind": {"const": kind}, "parameters": parameters},
                required=("id", "kind", "parameters"),
            )
            for kind, parameters in modifier_parameters.items()
        ]
    }
    surface_parameters = _surface_parameters()
    surface = {
        "oneOf": [
            _obj(
                {
                    "id": _id(),
                    "kind": {"const": kind},
                    "parameters": parameters,
                    "modifiers": _array(modifier, maximum=64),
                },
                required=("id", "kind", "parameters"),
            )
            for kind, parameters in surface_parameters.items()
        ]
    }
    return _obj(
        {
            "surfaces": _array(surface, minimum=1, maximum=128),
            "exports": _array(_enum("step", "stl"), minimum=1, maximum=2),
            "sew": {"type": "boolean"},
            "tolerance": _bounded_number(1.0e-12, 1.0),
        },
        required=("surfaces", "exports"),
    )


def _pose() -> dict[str, Any]:
    rotation = _obj(
        {"axis": _vector(3), "angle_deg": _number(-36_000, 36_000)}, required=("axis", "angle_deg")
    )
    return _obj({"translation": _vector(3), "rotation": rotation})


def _assembly_plan() -> dict[str, Any]:
    shape_parameters = {
        "oneOf": [
            _obj(
                {"length": _positive(), "width": _positive(), "height": _positive()},
                required=("length", "width", "height"),
            ),
            _obj({"radius": _positive(), "height": _positive()}, required=("radius", "height")),
            _obj(
                {"artifact_id": _id(), "format": _enum("iges", "step"), "sha256": _sha256()},
                required=("artifact_id", "format", "sha256"),
            ),
        ]
    }
    shape = _obj(
        {"kind": _enum("box", "cylinder", "import"), "parameters": shape_parameters},
        required=("kind", "parameters"),
    )
    component = _obj(
        {
            "id": _id(),
            "shape": shape,
            "density_g_cm3": _positive(30),
            "initial_pose": _pose(),
            "material": _string(128),
            "name": _string(128),
            "part_number": _string(128),
            "subassembly_id": _string(128),
            "vendor": _string(128),
        },
        required=("id", "shape"),
    )
    limits = _obj({"lower": _number(), "upper": _number()})
    mate = _obj(
        {
            "id": _id(),
            "parent": _id(),
            "child": _id(),
            "type": _enum(
                "concentric", "flush", "parallel", "prismatic", "revolute", "rigid", "slider"
            ),
            "as_built": {"type": "boolean"},
            "axis": _vector(3),
            "child_frame": _pose(),
            "initial_position": _number(),
            "limits": limits,
            "motion_kind": _enum("prismatic", "revolute", "rigid"),
            "parent_frame": _pose(),
            "reference_position": _number(),
        },
        required=("id", "parent", "child", "type"),
    )
    relation = _obj(
        {
            "id": _id(),
            "type": _enum("cam", "chain", "gear", "rack_pinion"),
            "driver_joint": _id(),
            "follower_joint": _id(),
            "base_radius": _number(0),
            "driver_teeth": _integer(3, 1_000),
            "follower_teeth": _integer(3, 1_000),
            "pitch": _positive(),
            "link_count": _integer(4, 10_000),
            "center_distance": _positive(),
            "closure_tolerance_links": _number(0, 0.5),
            "lift": _positive(),
            "offset": _number(),
            "phase_deg": _number(-36_000, 36_000),
            "pinion_pitch_diameter": _positive(),
            "ratio": _number(-1_000, 1_000),
        },
        required=("id", "type", "driver_joint", "follower_joint"),
    )
    motion = _obj(
        {
            "driver_joint": _id(),
            "start": _number(),
            "end": _number(),
            "samples": _integer(2, 121),
            "duration_s": _number(0, 3_600),
        },
        required=("driver_joint", "start", "end", "samples"),
    )
    contact = _obj(
        {"id": _id(), "first": _id(), "second": _id(), "minimum_clearance": _number(0)},
        required=("id", "first", "second", "minimum_clearance"),
    )
    exploded_vector = _obj(
        {"component_id": _id(), "vector": _vector(3)},
        required=("component_id", "vector"),
    )
    exploded = _obj({"vectors": _array(exploded_vector, maximum=128)}, required=("vectors",))
    return _obj(
        {
            "components": _array(component, minimum=1, maximum=128),
            "mates": _array(mate, maximum=256),
            "relations": _array(relation, maximum=128),
            "motion": motion,
            "contact_pairs": _array(contact, maximum=128),
            "exploded": exploded,
            "exports": _array(_enum("exploded_step", "step"), minimum=1, maximum=2),
        },
        required=("components", "mates", "exports"),
    )


def _drawing_plan() -> dict[str, Any]:
    model = _obj(
        {"artifact_id": _id(), "format": _enum("iges", "step"), "sha256": _sha256()},
        required=("artifact_id", "format", "sha256"),
    )
    sheet = _obj(
        {
            "standard": _enum("a0", "a1", "a2", "a3", "a4", "custom", "letter", "tabloid"),
            "orientation": _enum("landscape", "portrait"),
            "height": _positive(2_000),
            "width": _positive(2_000),
        },
        required=("standard", "orientation"),
    )
    title = _obj(
        {
            "date": _string(64),
            "drawing_number": _string(128),
            "author": _string(128),
            "revision": _string(64),
            "title": _string(256),
            "approval": _string(128),
            "organization": _string(128),
        },
        required=("date", "drawing_number", "author", "revision", "title"),
    )
    section_plane = _obj(
        {"normal": _vector(3), "origin": _vector(3)}, required=("normal", "origin")
    )
    view = _obj(
        {
            "id": _id(),
            "type": _enum(
                "aligned", "base", "break", "detail", "isometric", "projected", "section"
            ),
            "origin": _vector(2),
            "size": _vector(2),
            "break_gap": _positive(),
            "detail_center": _vector(2),
            "detail_radius": _positive(),
            "direction": _vector(3),
            "label": _string(64),
            "scale": {"oneOf": [{"const": "auto"}, _positive()]},
            "section_plane": section_plane,
            "show_hidden": {"type": "boolean"},
            "source_view": _id(),
        },
        required=("id", "type", "origin", "size"),
    )
    tolerance = _obj({"lower": _number(), "upper": _number()})
    dimension = _obj(
        {
            "id": _id(),
            "type": _enum("angular", "diameter", "hole_callout", "linear", "ordinate", "radial"),
            "points": _array(_vector(2), minimum=1, maximum=4),
            "value": _number(),
            "datum": _string(32),
            "prefix": _string(64),
            "suffix": _string(64),
            "text": _string(128),
            "tolerance": tolerance,
            "unit": _enum("deg", "inch", "mm"),
        },
        required=("id", "type", "points", "value"),
    )
    annotation = _obj(
        {
            "id": _id(),
            "type": _enum(
                "center_mark", "centerline", "datum", "gdt", "mbd", "note", "surface_finish"
            ),
            "view_id": _id(),
            "position": _vector(2),
            "text": _string(512),
            "datum_refs": _array(_string(32), maximum=8),
            "feature_ref": _string(128),
            "standard": _string(128),
            "symbol": _string(64),
        },
        required=("id", "type", "view_id", "position", "text"),
    )
    revision = _obj(
        {
            "author": _string(128),
            "date": _string(64),
            "description": _string(512),
            "revision": _string(64),
        },
        required=("author", "date", "description", "revision"),
    )
    return _obj(
        {
            "model": model,
            "sheet": sheet,
            "title_block": title,
            "views": _array(view, minimum=1, maximum=32),
            "dimensions": _array(dimension, maximum=256),
            "annotations": _array(annotation, maximum=256),
            "revision_table": _array(revision, maximum=64),
            "exports": _array(_enum("dxf", "pdf", "svg"), minimum=1, maximum=3),
        },
        required=(
            "model",
            "sheet",
            "title_block",
            "views",
            "dimensions",
            "annotations",
            "revision_table",
            "exports",
        ),
    )


def _analysis_plan() -> dict[str, Any]:
    parameter_fields = {
        "alternating_stress_mpa": _positive(),
        "allowable_deflection": _positive(),
        "area": _positive(),
        "basquin_exponent": _number(0.01, 1.0),
        "cold_temperature_c": _bounded_number(-273.15, 5_000),
        "configuration": _enum("crossed", "open"),
        "contact_area": _positive(),
        "contact_resistance_k_w": _number(0),
        "coupler": _positive(),
        "crank": _positive(),
        "density_kg_m3": _positive(),
        "drop_height": _positive(),
        "effective_length_factor": _positive(),
        "elastic_modulus_mpa": _positive(),
        "endurance_limit_mpa": _positive(),
        "filter_radius": _number(1.0, 10.0),
        "gravity_m_s2": _positive(),
        "ground": _positive(),
        "height": _positive(),
        "height_max": _positive(),
        "height_min": _positive(),
        "height_step": _positive(),
        "hot_temperature_c": _bounded_number(-273.15, 5_000),
        "hydraulic_diameter": _positive(),
        "input_end_deg": _bounded_number(-36_000, 36_000),
        "input_start_deg": _bounded_number(-36_000, 36_000),
        "conductivity_w_mk": _positive(),
        "length": _positive(),
        "load_n": _positive(),
        "mass_kg": _positive(),
        "max_iterations": _integer(5, 100),
        "mean_stress_mpa": _bounded_number(-100_000, 100_000),
        "mode_count": _integer(1, 4),
        "nelx": _integer(4, 24),
        "nely": _integer(2, 12),
        "notch_factor": _positive(),
        "penalization": _number(1.0, 5.0),
        "poisson_ratio": _number(0, 0.49),
        "reference_cycles": _positive(),
        "rocker": _positive(),
        "roughness": _positive(),
        "safety_factor": _positive(),
        "stopping_distance": _positive(),
        "tolerance": _number(0.00001, 0.2),
        "ultimate_strength_mpa": _positive(),
        "viscosity_pa_s": _positive(),
        "volume_flow_m3_s": _positive(),
        "volume_fraction": _number(0.1, 0.9),
        "width": _positive(),
        "width_max": _positive(),
        "width_min": _positive(),
        "width_step": _positive(),
        "yield_strength_mpa": _positive(),
    }
    plan = _obj(
        {
            "kind": _enum(*ANALYSIS_KINDS),
            "name": _string(256),
            # The matching oneOf branch below supplies the exact closed object.
            "parameters": {},
            "field_samples": _integer(5, 401),
        },
        required=("kind", "parameters"),
    )
    branches = []
    for kind, contract in ANALYSIS_PARAMETER_CONTRACTS.items():
        admitted = (*contract.required, *contract.optional)
        fields = {name: copy.deepcopy(parameter_fields[name]) for name in admitted}
        if kind == "static_stress":
            fields["poisson_ratio"] = _number(0, 0.499)
        branches.append(
            {
                "properties": {
                    "kind": {"const": kind},
                    "parameters": _obj(fields, required=contract.required),
                }
            }
        )
    plan["oneOf"] = branches
    return plan


def _sheet_plan() -> dict[str, Any]:
    base = _obj(
        {
            "depth": _positive(),
            "inside_radius": _number(0),
            "k_factor": _number(0, 1),
            "kind": _enum("open_frame", "plate"),
            "material": _string(128),
            "thickness": _positive(),
            "width": _positive(),
        },
        required=("depth", "inside_radius", "k_factor", "kind", "material", "thickness", "width"),
    )
    edge = _enum("back", "front", "left", "right")
    flange = _obj(
        {
            "angle_deg": {"const": 90},
            "edge": edge,
            "length": _positive(),
            "miter_end": _number(0),
            "miter_start": _number(0),
        },
        required=("angle_deg", "edge", "length"),
    )
    corner = _obj(
        {
            "corner": _enum("back_left", "back_right", "front_left", "front_right"),
            "size": _positive(),
            "gap": _number(0),
        },
        required=("corner", "size"),
    )
    cut = _obj(
        {
            "center": _vector(2),
            "shape": _enum("circle", "rectangle", "slot"),
            "size": _positive_vector(2),
            "target": _enum("back", "base", "front", "left", "right"),
        },
        required=("center", "shape", "size", "target"),
    )
    formed = _obj(
        {
            "center": _vector(2),
            "height": _positive(),
            "length": _positive(),
            "orientation": _enum("x", "y"),
            "width": _positive(),
        },
        required=("center", "height", "length", "orientation", "width"),
    )
    parameters = {
        "break_corner": corner,
        "closed_corner": corner,
        "cut_normal": cut,
        "edge_flange": flange,
        "hem": _obj(
            {"edge": edge, "hem_type": _enum("closed", "open", "teardrop"), "length": _positive(), "gap": _number(0)},
            required=("edge", "hem_type", "length"),
        ),
        "jog": _obj(
            {"axis": _enum("x", "y"), "offset": _positive(), "position": _number(), "width": _positive()},
            required=("axis", "offset", "position", "width"),
        ),
        "lofted_bend": _obj(
            {
                "height": _positive(),
                "round_diameter": _positive(),
                "square_depth": _positive(),
                "square_width": _positive(),
                "sections": _integer(8, 128),
            },
            required=("height", "round_diameter", "square_depth", "square_width"),
        ),
        "louver": formed,
        "miter_flange": flange,
        "rib": formed,
        "unfold_refold_cut": cut,
        "vent_grill": _obj(
            {
                "columns": _integer(1, 100),
                "diameter": _positive(),
                "pitch_x": _positive(),
                "pitch_y": _positive(),
                "rows": _integer(1, 100),
                "start": _vector(2),
            },
            required=("columns", "diameter", "pitch_x", "pitch_y", "rows", "start"),
        ),
    }
    feature = {
        "oneOf": [
            _obj(
                {"id": _id(), "kind": {"const": kind}, "parameters": parameter_schema},
                required=("id", "kind", "parameters"),
            )
            for kind, parameter_schema in parameters.items()
        ]
    }
    return _obj(
        {
            "base": base,
            "features": _array(feature, maximum=256),
            "exports": _array(_enum("flat_dxf", "step"), minimum=1, maximum=2),
            "flat_pattern_tolerance": _bounded_number(1.0e-6, 5.0),
        },
        required=("base", "features", "exports"),
    )


def _exchange_plan() -> dict[str, Any]:
    source = _obj(
        {
            "artifact_id": _id(),
            "format": _enum("3mf", "dwg", "dxf", "iges", "step", "stl"),
            "sha256": _sha256(),
        },
        required=("artifact_id", "format", "sha256"),
    )
    metadata = _obj(
        {
            "part_number": _string(128),
            "vendor": _string(128),
            "material": _string(128),
            "description": _string(512),
        },
        required=("part_number", "vendor", "material"),
    )
    dependency = _obj(
        {
            "artifact_id": _id(),
            "format": _enum("3mf", "dxf", "iges", "step", "stl"),
            "sha256": _sha256(),
        },
        required=("artifact_id", "sha256"),
    )
    cleanup = _obj(
        {"overkill_tolerance": _positive(100), "purge": {"type": "boolean"}},
        required=("overkill_tolerance", "purge"),
    )
    version = _obj(
        {
            "commit_sha": _string(128),
            "document_revision": _string(128),
            "repository_id": _string(256),
        },
        required=("commit_sha", "document_revision", "repository_id"),
    )
    remote = _obj(
        {
            "direction": _enum("pull", "push"),
            "expected_revision": _string(128),
            "perform": {"type": "boolean"},
            "remote_id": _string(256),
        },
        required=("direction", "expected_revision", "perform", "remote_id"),
    )
    package = _obj({"name": _string(128)}, required=("name",))
    return _obj(
        {
            "source": source,
            "dependencies": _array(dependency, maximum=64),
            "exports": _array(_enum("3mf", "dxf", "iges", "package", "step", "stl"), maximum=6),
            "metadata": metadata,
            "cleanup": cleanup,
            "version_link": version,
            "remote_sync": remote,
            "package": package,
        },
        required=("exports", "metadata"),
    )


_PLANS = {
    "drafting.document": _drafting_plan(),
    "solid.model": _solid_plan(),
    "surface.model": _surface_plan(),
    "assembly.mechanism": _assembly_plan(),
    "drawing.detail": _drawing_plan(),
    "analysis.engineering": _analysis_plan(),
    "sheet_metal.model": _sheet_plan(),
    "data.exchange": _exchange_plan(),
}
