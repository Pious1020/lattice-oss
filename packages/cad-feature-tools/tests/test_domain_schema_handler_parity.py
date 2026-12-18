from __future__ import annotations

from copy import deepcopy

import pytest

from cad_feature_tools.domain_v1 import sheet_metal, solids, surfaces
from cad_feature_tools.domain_v1.contracts import DomainExecutionError
from cad_feature_tools.domain_v1.provider import CadDomainProvider
from cad_feature_tools.domain_v1.schemas import input_schema
from cad_feature_tools.schema_validation import SchemaValidationError, validate_schema


def _arguments(tool_id: str, plan: dict[str, object]) -> dict[str, object]:
    return {
        "document_id": f"parity-{tool_id.replace('.', '-')}",
        "plan": plan,
        "schema_version": 1,
        "units": "mm",
    }


SOLID_FEATURES = {
    "boolean": {
        "operation": "cut",
        "tool": {
            "kind": "box",
            "parameters": {"length": 2, "width": 2, "height": 2},
        },
    },
    "edge_finish": {"operation": "fillet", "distance": 1, "selector": "edge-main"},
    "hole": {"hole_type": "simple", "diameter": 3, "depth": 4, "positions": [[0, 0]]},
    "mirror": {"plane": "YZ"},
    "pattern": {"pattern_type": "linear", "count": 2, "spacing": 10},
    "rib": {"height": 3, "path": [[-4, 0], [4, 0]], "thickness": 1},
    "scale": {"factors": [1.1, 1.0, 0.9]},
    "semantic_selector": {"selector": "face-main"},
    "shell": {"remove_face_selector": "face-main", "thickness": 1},
    "thread": {
        "diameter": 8,
        "length": 5,
        "pitch": 1.25,
        "representation": "cosmetic",
        "thread_type": "external",
    },
    "translate_rotate": {"translation": [1, 2, 3]},
}

SOLID_REQUIRED = {
    "boolean": "operation",
    "edge_finish": "distance",
    "hole": "diameter",
    "mirror": "plane",
    "pattern": "spacing",
    "rib": "height",
    "scale": "factors",
    "semantic_selector": "selector",
    "shell": "thickness",
    "thread": "pitch",
}


@pytest.mark.parametrize("kind", SOLID_FEATURES)
def test_solid_feature_schema_and_handler_admit_the_same_kind_shape(kind: str) -> None:
    node = {"id": f"feature-{kind}", "kind": kind, "parameters": SOLID_FEATURES[kind]}
    plan = {
        "bodies": [
            {
                "id": "body-main",
                "base": {
                    "kind": "box",
                    "parameters": {"length": 30, "width": 20, "height": 10},
                },
                "features": [node],
            }
        ],
        "exports": ["step"],
    }

    validate_schema(_arguments("solid.model", plan), input_schema("solid.model"), path="arguments")
    assert solids._features([node], path="arguments.plan.bodies[0].features")[0]["kind"] == kind

    invalid = deepcopy(node)
    if kind == "translate_rotate":
        invalid["parameters"]["unsupported"] = True
    else:
        del invalid["parameters"][SOLID_REQUIRED[kind]]
    invalid_plan = deepcopy(plan)
    invalid_plan["bodies"][0]["features"] = [invalid]
    with pytest.raises(SchemaValidationError):
        validate_schema(
            _arguments("solid.model", invalid_plan),
            input_schema("solid.model"),
            path="arguments",
        )
    with pytest.raises(DomainExecutionError) as handler_failure:
        solids._features([invalid], path="arguments.plan.bodies[0].features")
    assert handler_failure.value.code in {"missing_field", "unknown_field"}
    assert handler_failure.value.path


SURFACE_FEATURES = {
    "planar": {"origin": [0, 0, 0], "normal": [0, 0, 1], "width": 20, "height": 10},
    "extruded": {"start": [0, 0, 0], "end": [10, 0, 0], "vector": [0, 0, 5]},
    "revolved": {"axis": [0, 0, 1], "axis_origin": [0, 0, 0], "height": 8, "radius": 4},
    "boundary_loft": {
        "sections": [
            {"points": [[-4, -3, 0], [4, -3, 0], [4, 3, 0], [-4, 3, 0]], "closed": True},
            {"points": [[-2, -2, 6], [2, -2, 6], [2, 2, 6], [-2, 2, 6]], "closed": True},
        ]
    },
    "ruled": {
        "sections": [
            {"points": [[-4, -3, 0], [4, -3, 0], [4, 3, 0], [-4, 3, 0]], "closed": True},
            {"points": [[-2, -2, 6], [2, -2, 6], [2, 2, 6], [-2, 2, 6]], "closed": True},
        ]
    },
    "filled_patch": {
        "boundary": [[-4, -3, 0], [4, -3, 0], [4, 3, 0], [-4, 3, 0]],
        "continuity": "G0",
    },
    "subdivision": {
        "vertices": [[0, 0, 0], [10, 0, 0], [0, 10, 0]],
        "faces": [[0, 1, 2]],
    },
}

SURFACE_REQUIRED = {
    "planar": "normal",
    "extruded": "vector",
    "revolved": "axis",
    "boundary_loft": "sections",
    "ruled": "sections",
    "filled_patch": "boundary",
    "subdivision": "faces",
}


@pytest.mark.parametrize("kind", SURFACE_FEATURES)
def test_surface_schema_and_handler_admit_the_same_kind_shape(kind: str) -> None:
    node = {"id": f"surface-{kind}", "kind": kind, "parameters": SURFACE_FEATURES[kind]}
    plan = {"surfaces": [node], "exports": ["step"]}

    validate_schema(
        _arguments("surface.model", plan), input_schema("surface.model"), path="arguments"
    )
    shape, _evidence = surfaces._build(kind, deepcopy(SURFACE_FEATURES[kind]), scale=1.0)
    assert shape is not None

    invalid = deepcopy(node)
    del invalid["parameters"][SURFACE_REQUIRED[kind]]
    with pytest.raises(SchemaValidationError):
        validate_schema(
            _arguments("surface.model", {"surfaces": [invalid], "exports": ["step"]}),
            input_schema("surface.model"),
            path="arguments",
        )
    with pytest.raises(DomainExecutionError) as handler_failure:
        surfaces._build(kind, invalid["parameters"], scale=1.0)
    assert handler_failure.value.code == "missing_field"
    assert handler_failure.value.path


SURFACE_MODIFIERS = {
    "offset": {"distance": 1, "normal": [0, 0, 1]},
    "project_curve": {"curve_points": [[0, 0, 0], [1, 0, 0]], "surface_type": "plane"},
    "sculpt_boolean": {"box_min": [-1, -1, -1], "box_max": [1, 1, 1], "operation": "cut"},
    "trim_extend": {"box_min": [-1, -1, -1], "box_max": [1, 1, 1], "mode": "trim"},
}


@pytest.mark.parametrize("kind", SURFACE_MODIFIERS)
def test_surface_modifier_schema_is_discriminated_before_handler(kind: str) -> None:
    modifier = {"id": f"modifier-{kind}", "kind": kind, "parameters": SURFACE_MODIFIERS[kind]}
    surface = {
        "id": "surface-planar",
        "kind": "planar",
        "parameters": SURFACE_FEATURES["planar"],
        "modifiers": [modifier],
    }
    plan = {"surfaces": [surface], "exports": ["step"]}
    validate_schema(
        _arguments("surface.model", plan), input_schema("surface.model"), path="arguments"
    )
    assert surfaces._modifiers([modifier], path="arguments.plan.surfaces[0].modifiers")[0][
        "kind"
    ] == kind


SHEET_FEATURES = {
    "break_corner": {"corner": "front_left", "size": 4},
    "closed_corner": {"corner": "front_right", "size": 4, "gap": 0.2},
    "cut_normal": {"center": [0, 0], "shape": "circle", "size": [4, 4], "target": "base"},
    "edge_flange": {"angle_deg": 90, "edge": "front", "length": 12},
    "hem": {"edge": "back", "hem_type": "open", "length": 6, "gap": 1},
    "jog": {"axis": "x", "offset": 2, "position": 0, "width": 8},
    "lofted_bend": {"height": 20, "round_diameter": 12, "square_depth": 16, "square_width": 16},
    "louver": {"center": [0, 0], "height": 2, "length": 12, "orientation": "x", "width": 3},
    "miter_flange": {"angle_deg": 90, "edge": "right", "length": 12, "miter_start": 2},
    "rib": {"center": [0, 0], "height": 2, "length": 12, "orientation": "y", "width": 3},
    "unfold_refold_cut": {"center": [0, 0], "shape": "slot", "size": [8, 3], "target": "base"},
    "vent_grill": {"columns": 3, "diameter": 3, "pitch_x": 6, "pitch_y": 6, "rows": 2, "start": [-6, -3]},
}

SHEET_REQUIRED = {
    "break_corner": "corner",
    "closed_corner": "size",
    "cut_normal": "size",
    "edge_flange": "angle_deg",
    "hem": "hem_type",
    "jog": "offset",
    "lofted_bend": "round_diameter",
    "louver": "orientation",
    "miter_flange": "edge",
    "rib": "height",
    "unfold_refold_cut": "target",
    "vent_grill": "pitch_x",
}

SHEET_BASE = {
    "depth": 60,
    "inside_radius": 1,
    "k_factor": 0.4,
    "kind": "plate",
    "material": "5052-H32",
    "thickness": 1,
    "width": 80,
}


@pytest.mark.parametrize("kind", SHEET_FEATURES)
def test_sheet_metal_schema_and_handler_admit_the_same_kind_shape(kind: str) -> None:
    node = {"id": f"sheet-{kind}", "kind": kind, "parameters": SHEET_FEATURES[kind]}
    plan = {"base": SHEET_BASE, "features": [node], "exports": ["step"]}

    validate_schema(
        _arguments("sheet_metal.model", plan),
        input_schema("sheet_metal.model"),
        path="arguments",
    )
    sheet_metal._base(SHEET_BASE, scale=1.0)
    assert sheet_metal._features([node], scale=1.0)[0]["kind"] == kind

    invalid = deepcopy(node)
    del invalid["parameters"][SHEET_REQUIRED[kind]]
    with pytest.raises(SchemaValidationError):
        validate_schema(
            _arguments(
                "sheet_metal.model",
                {"base": SHEET_BASE, "features": [invalid], "exports": ["step"]},
            ),
            input_schema("sheet_metal.model"),
            path="arguments",
        )
    with pytest.raises(DomainExecutionError) as handler_failure:
        sheet_metal._features([invalid], scale=1.0)
    assert handler_failure.value.code == "missing_field"
    assert handler_failure.value.path


def test_provider_returns_typed_code_and_path_for_schema_rejection(tmp_path) -> None:
    provider = CadDomainProvider(artifact_root=tmp_path)
    plan = {"base": SHEET_BASE, "features": [], "exports": ["step"]}
    plan["base"] = {**SHEET_BASE, "unexpected": True}

    result = provider.execute(
        {
            "arguments": _arguments("sheet_metal.model", plan),
            "contract_version": "lattice.cad-domain-invocation.v1",
            "generation": "parity-schema-rejection",
            "request_id": "request-parity-schema-rejection",
            "tool_id": "sheet_metal.model",
        }
    )

    assert result["status"] == "failure"
    assert result["diagnostics"][0]["code"] == "invalid_plan_schema"
    assert result["diagnostics"][0]["path"].endswith("plan.base.unexpected")
