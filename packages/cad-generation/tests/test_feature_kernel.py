from __future__ import annotations

import hashlib
import json
import math
import stat
from threading import Event

import pytest

from cad_generation import (
    FEATURE_TOOL_NUMBERS,
    FeatureExecutionError,
    build_feature_shape,
    canonicalize_feature_plan,
    execute_feature_plan,
    generate_feature_source,
)


def extrude_feature(
    feature_id: str = "base",
    *,
    width: float = 20,
    height: float = 10,
    distance: float = 5,
    operation: str = "new",
    body_id: str | None = None,
    **parameters,
):
    feature = {
        "id": feature_id,
        "kind": "extrude",
        "operation": operation,
        "parameters": {
            "distance_mm": distance,
            "profile": {"type": "rectangle", "width_mm": width, "height_mm": height},
            **parameters,
        },
    }
    if body_id is not None:
        feature["body_id"] = body_id
    return feature


def outside_corner_edge_selector(
    selector_id: str = "outside-corner-edges",
    *,
    owner_feature_id: str | None = None,
):
    selector = {
        "id": selector_id,
        "target_kind": "edge",
        "intent": "outside_corner_edges",
        "direction": [0, 0, 1],
    }
    if owner_feature_id is not None:
        selector["owner_feature_id"] = owner_feature_id
    return selector


def execute(features, **document):
    result = execute_feature_plan(
        {"document_id": "test-document", "features": features, **document},
        export_artifacts=False,
    )
    assert result.status == "success", [diagnostic.as_mapping() for diagnostic in result.diagnostics]
    return result


def test_tool_12_extrude_executes_real_add_subtract_intersect_and_draft_modes():
    base = extrude_feature(width=20, height=20, distance=5)
    cutter = {
        "id": "tool",
        "kind": 12,
        "operation": "subtract",
        "parameters": {
            "distance_mm": 5,
            "profile": {"type": "circle", "radius_mm": 6},
        },
    }
    subtract = execute([base, cutter])
    intersect = execute([base, {**cutter, "operation": "intersect"}])
    additive = execute(
        [
            base,
            {
                **cutter,
                "operation": "add",
                "parameters": {
                    **cutter["parameters"],
                    "profile": {
                        "type": "circle",
                        "radius_mm": 6,
                        "center_mm": [12, 0],
                    },
                },
            },
        ]
    )
    assert subtract.measurements["volume_mm3"] == pytest.approx(
        2000 - math.pi * 6**2 * 5, rel=1e-7
    )
    assert intersect.measurements["volume_mm3"] == pytest.approx(math.pi * 6**2 * 5, rel=1e-7)
    assert additive.measurements["volume_mm3"] > 2000
    assert additive.feature_modes["tool"]["effective"].startswith("add:")

    symmetric = execute(
        [extrude_feature(distance=10, symmetric=True)]
    )
    two_sided = execute(
        [
            extrude_feature(
                distance=1,
                two_sided=True,
                distance_positive_mm=7,
                distance_negative_mm=3,
            )
        ]
    )
    drafted = execute([extrude_feature(distance=10, taper_deg=5)])
    assert symmetric.measurements["bbox_mm"]["min"][2] == pytest.approx(-5)
    assert symmetric.measurements["bbox_mm"]["max"][2] == pytest.approx(5)
    assert two_sided.measurements["bbox_mm"]["min"][2] == pytest.approx(-3)
    assert two_sided.measurements["bbox_mm"]["max"][2] == pytest.approx(7)
    assert drafted.measurements["volume_mm3"] < 20 * 10 * 10


def test_named_new_bodies_are_retained_in_a_non_fusing_compound():
    result = execute(
        [
            extrude_feature(
                "left",
                width=10,
                height=10,
                distance=2,
                body_id="left-body",
                origin_mm=[-10, 0, 0],
            ),
            extrude_feature(
                "right",
                width=10,
                height=10,
                distance=3,
                body_id="right-body",
                origin_mm=[10, 0, 0],
            ),
        ]
    )

    assert result.measurements["solid_count"] == 2
    assert result.measurements["volume_mm3"] == pytest.approx(500)
    assert result.measurements["bbox_mm"]["min"] == pytest.approx([-15, -5, 0])
    assert result.measurements["bbox_mm"]["max"] == pytest.approx([15, 5, 3])
    assert result.feature_modes["left"]["body_id"] == "left-body"
    assert result.feature_modes["right"]["body_id"] == "right-body"


def test_touching_named_bodies_remain_two_solids():
    result = execute(
        [
            extrude_feature(
                "left",
                width=10,
                height=10,
                distance=2,
                body_id="left-body",
                origin_mm=[-5, 0, 0],
            ),
            extrude_feature(
                "right",
                width=10,
                height=10,
                distance=2,
                body_id="right-body",
                origin_mm=[5, 0, 0],
            ),
        ]
    )

    assert result.measurements["solid_count"] == 2
    assert result.measurements["volume_mm3"] == pytest.approx(400)


def test_shell_hole_and_helper_each_target_their_named_body():
    result = execute(
        [
            extrude_feature(
                "base-blank",
                width=20,
                height=20,
                distance=6,
                body_id="base-body",
            ),
            {
                "id": "base-shell",
                "kind": "shell",
                "body_id": "base-body",
                "dependencies": ["base-blank"],
                "parameters": {"direction": "inward", "thickness_mm": 1},
            },
            extrude_feature(
                "lid-blank",
                width=10,
                height=10,
                distance=4,
                body_id="lid-body",
                origin_mm=[30, 0, 0],
            ),
            {
                "id": "lid-hole",
                "kind": "hole",
                "body_id": "lid-body",
                "dependencies": ["lid-blank"],
                "parameters": {
                    "center_mm": [30, 0, 4],
                    "diameter_mm": 2,
                    "termination": "through",
                },
            },
            {
                "id": "base-standoff",
                "kind": "standoff",
                "operation": "add",
                "body_id": "base-body",
                "dependencies": ["base-shell"],
                "parameters": {
                    "bore_diameter_mm": 2,
                    "center_mm": [0, 0, 0],
                    "height_mm": 3,
                    "outer_diameter_mm": 4,
                },
            },
        ]
    )

    expected_base = 20 * 20 * 6 - 18 * 18 * 5 + math.pi * (2**2 - 1**2) * 2
    expected_lid = 10 * 10 * 4 - math.pi * 1**2 * 4
    assert result.measurements["solid_count"] == 2
    assert result.measurements["volume_mm3"] == pytest.approx(
        expected_base + expected_lid,
        rel=1e-7,
    )
    assert result.feature_modes["base-shell"]["body_id"] == "base-body"
    assert result.feature_modes["lid-hole"]["body_id"] == "lid-body"
    assert result.feature_modes["base-standoff"]["body_id"] == "base-body"


def test_bodyless_legacy_plan_keeps_single_body_behavior():
    result = execute(
        [
            extrude_feature(width=10, height=10, distance=2),
            extrude_feature(
                "flange",
                width=14,
                height=14,
                distance=1,
                operation="add",
            ),
        ]
    )

    assert result.measurements["solid_count"] == 1
    assert result.measurements["volume_mm3"] == pytest.approx(10 * 10 * 2 + 96)
    assert result.feature_modes["base"]["body_id"] == result.feature_modes["flange"][
        "body_id"
    ]


def test_bodyless_feature_fails_when_multiple_targets_are_ambiguous():
    result = execute_feature_plan(
        {
            "document_id": "ambiguous-body-document",
            "features": [
                extrude_feature("left", body_id="left-body", origin_mm=[-20, 0, 0]),
                extrude_feature("right", body_id="right-body", origin_mm=[20, 0, 0]),
                extrude_feature("ambiguous", operation="add"),
            ],
        },
        export_artifacts=False,
    )

    assert result.status == "failed"
    assert result.diagnostics[0].code == "ambiguous_body"
    assert result.diagnostics[0].details == {
        "candidate_body_ids": ["left-body", "right-body"]
    }
    assert result.measurements["solid_count"] == 2


def test_explicit_body_targets_are_validated_before_execution():
    invalid_id = execute_feature_plan(
        {
            "document_id": "invalid-body-id-document",
            "features": [extrude_feature(body_id="invalid body")],
        },
        export_artifacts=False,
    )
    missing_body = execute_feature_plan(
        {
            "document_id": "missing-body-document",
            "features": [
                extrude_feature(
                    "orphan-add",
                    body_id="missing-body",
                    operation="add",
                )
            ],
        },
        export_artifacts=False,
    )

    assert invalid_id.status == "failed"
    assert invalid_id.diagnostics[0].code == "invalid_stable_id"
    assert missing_body.status == "failed"
    assert missing_body.diagnostics[0].code == "missing_body"


def test_tool_13_revolve_executes_partial_and_full_geometry():
    profile = {
        "type": "rectangle",
        "width_mm": 2,
        "height_mm": 8,
        "center_mm": [5, 0],
    }
    partial = execute(
        [
            {
                "id": "revolve",
                "tool_id": 13,
                "operation": "new",
                "parameters": {"angle_deg": 180, "axis": "Y", "profile": profile},
            }
        ]
    )
    full = execute(
        [
            {
                "id": "revolve",
                "kind": "revolve",
                "operation": "new",
                "parameters": {"angle_deg": 360, "axis": "Y", "profile": profile},
            }
        ]
    )
    expected = math.pi * (6**2 - 4**2) * 8
    assert full.measurements["volume_mm3"] == pytest.approx(expected, rel=1e-7)
    assert partial.measurements["volume_mm3"] == pytest.approx(expected / 2, rel=1e-7)
    assert full.feature_modes["revolve"]["effective"] == "new:full"
    assert partial.feature_modes["revolve"]["effective"] == "new:partial"


def test_tool_14_sweep_reports_orientation_and_never_calls_surface_watertight():
    path = {"type": "polyline", "points": [[0, 0, 0], [0, 0, 10], [10, 0, 20]]}
    modes = {}
    for orientation in ("corrected", "frenet"):
        result = execute(
            [
                {
                    "id": "sweep",
                    "kind": 14,
                    "operation": "new",
                    "parameters": {
                        "orientation": orientation,
                        "path": path,
                        "profile": {"type": "circle", "radius_mm": 2},
                        "result_type": "solid",
                    },
                }
            ]
        )
        modes[orientation] = result.feature_modes["sweep"]["effective"]
        assert result.measurements["solid_count"] == 1
        assert result.measurements["watertight"] is True
    assert modes == {
        "corrected": "new:solid:corrected",
        "frenet": "new:solid:frenet",
    }

    surface = execute(
        [
            {
                "id": "sweep",
                "kind": "sweep",
                "operation": "new",
                "parameters": {
                    "orientation": "frenet",
                    "path": path,
                    "profile": {"type": "circle", "radius_mm": 2},
                    "result_type": "surface",
                },
            }
        ]
    )
    assert surface.measurements["solid_count"] == 0
    assert surface.measurements["watertight"] is False
    assert surface.preview_scene["nodes"][0]["kind"] == "surface"
    assert "no watertight-solid claim" in surface.evidence["geometry"]["applicability"]


@pytest.mark.parametrize("ruled", [False, True])
def test_tool_15_loft_executes_smoothed_and_ruled_solids(ruled):
    result = execute(
        [
            {
                "id": "loft",
                "kind": "loft",
                "operation": "new",
                "parameters": {
                    "profiles": [
                        {"type": "rectangle", "width_mm": 10, "height_mm": 8, "z_mm": 0},
                        {"type": "circle", "radius_mm": 3, "z_mm": 10},
                    ],
                    "result_type": "solid",
                    "ruled": ruled,
                },
            }
        ]
    )
    assert result.measurements["solid_count"] == 1
    assert result.measurements["bbox_mm"]["min"] == pytest.approx(
        [-5, -4, 0], abs=1e-6
    )
    assert result.measurements["bbox_mm"]["max"] == pytest.approx(
        [5, 4, 10], abs=1e-6
    )
    assert result.feature_modes["loft"]["effective"].endswith(
        "ruled" if ruled else "smoothed"
    )


def test_tool_15_loft_surface_is_truthful():
    result = execute(
        [
            {
                "id": "loft",
                "kind": 15,
                "operation": "new",
                "parameters": {
                    "profiles": [
                        {"type": "circle", "radius_mm": 5, "z_mm": 0},
                        {"type": "circle", "radius_mm": 2, "z_mm": 8},
                    ],
                    "result_type": "surface",
                },
            }
        ]
    )
    assert result.measurements["solid_count"] == 0
    assert result.measurements["watertight"] is False
    assert result.feature_modes["loft"]["effective"] == "new:surface:smoothed"


@pytest.mark.parametrize(
    ("hole_type", "extra"),
    [
        ("drilled", {}),
        ("clearance", {"fastener_standard": "M4"}),
        ("tapped", {"minor_diameter_mm": 3.3, "thread_standard": "M4x0.7"}),
        (
            "counterbore",
            {"counterbore_diameter_mm": 8, "counterbore_depth_mm": 2},
        ),
        (
            "countersink",
            {"countersink_diameter_mm": 8, "countersink_angle_deg": 90},
        ),
    ],
)
def test_tool_16_hole_executes_all_hole_kinds(hole_type, extra):
    result = execute(
        [
            extrude_feature(width=30, height=20, distance=10),
            {
                "id": "hole",
                "kind": 16,
                "parameters": {
                    "axis": [0, 0, -1],
                    "center_mm": [0, 0, 10],
                    "diameter_mm": 4,
                    "hole_type": hole_type,
                    "termination": "through",
                    **extra,
                },
            },
        ]
    )
    assert result.measurements["volume_mm3"] < 30 * 20 * 10
    assert result.feature_modes["hole"]["effective"] == f"subtract:{hole_type}:through"
    if hole_type == "tapped":
        assert "thread geometry requires tool 17" in result.warnings[0]


def test_tool_16_hole_distinguishes_blind_and_through_depth():
    base = extrude_feature(width=30, height=20, distance=10)
    common = {
        "id": "hole",
        "kind": "hole",
        "parameters": {
            "center_mm": [0, 0, 10],
            "diameter_mm": 4,
            "hole_type": "drilled",
        },
    }
    blind = execute(
        [base, {**common, "parameters": {**common["parameters"], "termination": "blind", "depth_mm": 3}}]
    )
    through = execute(
        [base, {**common, "parameters": {**common["parameters"], "termination": "through"}}]
    )
    assert blind.measurements["volume_mm3"] > through.measurements["volume_mm3"]
    assert blind.feature_modes["hole"]["effective"].endswith(":blind")


def test_tool_17_thread_distinguishes_cosmetic_from_modeled_external_and_internal():
    shaft = {
        "id": "shaft",
        "kind": "extrude",
        "operation": "new",
        "parameters": {
            "distance_mm": 8,
            "profile": {"type": "circle", "radius_mm": 4.4},
        },
    }
    common = {
        "id": "thread",
        "kind": 17,
        "parameters": {
            "diameter_mm": 10,
            "handedness": "left",
            "length_mm": 8,
            "pitch_mm": 2,
            "thread_type": "external",
        },
    }
    cosmetic = execute(
        [shaft, {**common, "parameters": {**common["parameters"], "representation": "cosmetic"}}]
    )
    modeled = execute(
        [shaft, {**common, "parameters": {**common["parameters"], "representation": "modeled"}}]
    )
    modeled_right = execute(
        [
            shaft,
            {
                **common,
                "parameters": {
                    **common["parameters"],
                    "handedness": "right",
                    "representation": "modeled",
                },
            },
        ]
    )
    assert cosmetic.measurements["volume_mm3"] == pytest.approx(math.pi * 4.4**2 * 8)
    assert modeled.measurements["volume_mm3"] > cosmetic.measurements["volume_mm3"]
    assert modeled.measurements["is_valid"] is True
    assert modeled_right.measurements["is_valid"] is True
    assert modeled.measurements["solid_count"] == 1
    assert modeled_right.measurements["solid_count"] == 1
    assert modeled.measurements["volume_mm3"] == pytest.approx(
        modeled_right.measurements["volume_mm3"], rel=1e-4
    )
    assert cosmetic.feature_modes["thread"]["effective"].endswith(":cosmetic")
    assert modeled.feature_modes["thread"]["effective"] == "add:external:modeled"
    assert modeled_right.feature_modes["thread"]["effective"] == "add:external:modeled"
    assert "metadata only and is not modeled geometry" in cosmetic.warnings[0]

    internal = execute(
        [
            {
                "id": "body",
                "kind": "extrude",
                "operation": "new",
                "parameters": {
                    "distance_mm": 10,
                    "profile": {"type": "circle", "radius_mm": 8},
                },
            },
            {
                **common,
                "parameters": {
                    **common["parameters"],
                    "handedness": "right",
                    "representation": "modeled",
                    "thread_type": "internal",
                },
            },
        ]
    )
    assert internal.feature_modes["thread"]["effective"] == "subtract:internal:modeled"
    assert internal.measurements["volume_mm3"] < math.pi * 8**2 * 10


def test_tool_18_shell_executes_inward_and_outward_selected_face_removal():
    base = extrude_feature(width=20, height=10, distance=8)
    inward = execute(
        [base, {"id": "shell", "kind": 18, "parameters": {"direction": "inward", "thickness_mm": 1}}]
    )
    outward = execute(
        [base, {"id": "shell", "kind": "shell", "parameters": {"direction": "outward", "thickness_mm": 1}}]
    )
    assert inward.measurements["volume_mm3"] == pytest.approx(592)
    assert outward.measurements["volume_mm3"] > inward.measurements["volume_mm3"]
    assert outward.measurements["bbox_mm"]["min"] == pytest.approx([-11, -6, -1])
    assert inward.feature_modes["shell"]["effective"].startswith("replace:inward")
    assert outward.feature_modes["shell"]["effective"].startswith("replace:outward")


def test_rectangular_plate_outside_corner_intent_selects_four_edges_and_measures_radius():
    radius = 5.0
    result = execute(
        [
            extrude_feature(width=120, height=80, distance=6),
            {
                "id": "outside-corner-radii",
                "kind": "fillet",
                "parameters": {
                    "radius_mm": radius,
                    "edge_selector": {
                        "id": "plate-outside-corners",
                        "target_kind": "edge",
                        "intent": "outside_corner_edges",
                        "direction": [0, 0, 1],
                    },
                },
            },
        ]
    )

    expected_volume = 120 * 80 * 6 - radius**2 * (4 - math.pi) * 6
    assert result.measurements["volume_mm3"] == pytest.approx(expected_volume)
    resolution = result.topology_map["selector_resolutions"][0]
    assert resolution["intent"] == "rectangular_plate_outside_corner_edges"
    assert resolution["expected_count"] == 4
    assert len(resolution["observed"]) == 4
    evidence = result.feature_results[-1]["evidence"]["edge_treatment_measurement"]
    assert evidence == {
        "measured_radius_edge_count": 8,
        "measured_radius_mm": pytest.approx(radius),
        "method": "post_geometry_circle_radius_delta",
        "requested_radius_mm": radius,
        "selected_edge_count": 4,
        "status": "passed",
    }


def test_rectangular_plate_outside_corner_intent_fails_if_inner_edges_also_match():
    result = execute_feature_plan(
        {
            "document_id": "ambiguous-plate-corners",
            "features": [
                extrude_feature(width=120, height=80, distance=6),
                {
                    "id": "rectangular-opening",
                    "kind": "extrude",
                    "operation": "subtract",
                    "parameters": {
                        "distance_mm": 6,
                        "profile": {
                            "type": "rectangle",
                            "width_mm": 20,
                            "height_mm": 10,
                        },
                    },
                },
                {
                    "id": "outside-corner-radii",
                    "kind": "fillet",
                    "parameters": {
                        "radius_mm": 5,
                        "edge_selector": {
                            "target_kind": "edge",
                            "intent": "outside_corner_edges",
                            "direction": [0, 0, 1],
                        },
                    },
                },
            ],
        },
        export_artifacts=False,
    )

    assert result.status == "failed"
    assert result.diagnostics[0].code == "selector_count_mismatch"
    assert result.diagnostics[0].details["candidate_count"] == 8


def test_stepped_hollow_shaft_outside_end_intent_selects_outer_edges_and_measures_chamfers():
    result = execute(
        [
            {
                "id": "stepped-hollow-shaft",
                "kind": "revolve",
                "operation": "new",
                "parameters": {
                    "angle_deg": 360,
                    "axis": "Y",
                    "profile": {
                        "type": "polygon",
                        "closed": True,
                        "points": [
                            [3, 0],
                            [10, 0],
                            [10, 10],
                            [7, 10],
                            [7, 30],
                            [10, 30],
                            [10, 40],
                            [3, 40],
                        ],
                    },
                },
            },
            {
                "id": "outside-end-chamfers",
                "kind": "chamfer",
                "parameters": {
                    "length_mm": 1,
                    "edge_selector": {
                        "id": "shaft-outside-end-edges",
                        "target_kind": "edge",
                        "intent": "outside_end_edges",
                        "direction": [0, 1, 0],
                    },
                },
            },
        ]
    )

    resolution = result.topology_map["selector_resolutions"][0]
    assert resolution["intent"] == "shaft_outside_end_edges"
    assert resolution["expected_count"] == 2
    assert [
        item["fingerprint"]["dimensions"]["radius_mm"]
        for item in resolution["observed"]
    ] == [10, 10]
    assert [
        item["fingerprint"]["centroid_mm"][1] for item in resolution["observed"]
    ] == [0, 40]
    evidence = result.feature_results[-1]["evidence"]["edge_treatment_measurement"]
    assert evidence["method"] == "post_geometry_circular_edge_setbacks"
    assert evidence["requested_angle_deg"] == 45
    assert evidence["requested_length_mm"] == 1
    assert evidence["selected_edge_count"] == 2
    assert evidence["measured_edges"] == [
        {"axial_setback_mm": pytest.approx(1), "radial_setback_mm": pytest.approx(1)},
        {"axial_setback_mm": pytest.approx(1), "radial_setback_mm": pytest.approx(1)},
    ]
    expected_volume = math.pi * (2620 - 58 / 3)
    assert result.measurements["volume_mm3"] == pytest.approx(expected_volume)


def test_tool_19_fillet_uses_semantic_selector_and_reports_partial_failure():
    base = extrude_feature(width=20, height=10, distance=8)
    selector = {
        "id": "vertical-edges",
        "owner_feature_id": "base",
        "target_kind": "edge",
        "predicates": [
            {"kind": "curve", "value": "line"},
            {"kind": "axis_parallel", "direction": [0, 0, 1], "tol_deg": 0.1},
        ],
        "cardinality": "all",
    }
    result = execute(
        [base, {"id": "fillet", "kind": 19, "parameters": {"radius_mm": 1, "selector": selector}}]
    )
    assert result.measurements["volume_mm3"] < 1600
    assert result.feature_modes["fillet"]["effective"] == "replace:fillet:4-edges"
    assert result.topology_map["selector_resolutions"][0]["selector_id"] == "vertical-edges"

    failed = execute_feature_plan(
        {
            "document_id": "fillet-failure-document",
            "features": [
                base,
                {
                    "id": "fillet",
                    "kind": "fillet",
                    "parameters": {
                        "radius_mm": 100,
                        "edge_selector": outside_corner_edge_selector(),
                    },
                },
            ]
        },
        export_artifacts=False,
    )
    assert failed.status == "failed"
    assert failed.diagnostics[0].code == "fillet_partial_failure"
    assert failed.diagnostics[0].details["selected_edge_count"] == 4
    assert failed.provenance["last_valid_feature_id"] == "base"
    assert failed.measurements["volume_mm3"] == pytest.approx(1600)


def test_tool_20_chamfer_executes_two_distance_mode_and_reports_partial_failure():
    base = extrude_feature(width=20, height=10, distance=8)
    result = execute(
        [
            base,
            {
                "id": "chamfer",
                "kind": 20,
                "parameters": {
                    "length_mm": 1,
                    "length2_mm": 0.5,
                    "edge_selector": outside_corner_edge_selector(),
                },
            },
        ]
    )
    assert result.measurements["volume_mm3"] < 1600
    assert result.feature_modes["chamfer"]["effective"] == "replace:chamfer:4-edges"

    failed = execute_feature_plan(
        {
            "document_id": "chamfer-failure-document",
            "features": [
                base,
                {
                    "id": "chamfer",
                    "kind": "chamfer",
                    "parameters": {
                        "length_mm": 100,
                        "edge_selector": outside_corner_edge_selector(),
                    },
                },
            ]
        },
        export_artifacts=False,
    )
    assert failed.status == "failed"
    assert failed.diagnostics[0].code == "chamfer_partial_failure"
    assert failed.diagnostics[0].details["selected_edge_count"] == 4


@pytest.mark.parametrize(
    ("parameters", "expected_mode", "expected_solids"),
    [
        (
            {"pattern_type": "rectangular", "count_x": 3, "spacing_x_mm": 10},
            "add:rectangular:spacing:3-instances",
            3,
        ),
        (
            {"pattern_type": "circular", "count": 4, "angle_deg": 360},
            "add:circular:extent:4-instances",
            4,
        ),
        (
            {
                "pattern_type": "path",
                "count": 3,
                "path": {"points": [[0, 0, 0], [0, 10, 0], [10, 10, 0]]},
            },
            "add:path:extent:3-instances",
            3,
        ),
    ],
)
def test_tool_21_executes_rectangular_circular_and_path_patterns(
    parameters, expected_mode, expected_solids
):
    seed = {
        "id": "seed",
        "kind": "extrude",
        "operation": "new",
        "parameters": {
            "distance_mm": 3,
            "profile": {"type": "circle", "radius_mm": 2, "center_mm": [5, 0]},
        },
    }
    result = execute(
        [
            seed,
            {
                "id": "pattern",
                "kind": 21,
                "operation": "add",
                "parameters": {"seed_feature_id": "seed", **parameters},
            },
        ]
    )
    assert result.measurements["solid_count"] == expected_solids
    assert result.feature_modes["pattern"]["effective"] == expected_mode
    assert result.provenance["feature_provenance"][1]["feature_id"] == "pattern"


def test_pattern_inherits_subtractive_seed_mode_and_counts_seed_once():
    result = execute(
        [
            extrude_feature(width=40, height=20, distance=5),
            {
                "id": "hole",
                "kind": "hole",
                "parameters": {
                    "center_mm": [-10, 0, 5],
                    "diameter_mm": 3,
                    "termination": "through",
                },
            },
            {
                "id": "pattern",
                "kind": "pattern",
                "parameters": {
                    "count_x": 3,
                    "pattern_type": "rectangular",
                    "seed_feature_id": "hole",
                    "spacing_x_mm": 10,
                },
            },
        ]
    )
    expected = 40 * 20 * 5 - 3 * math.pi * (3 / 2) ** 2 * 5
    assert result.measurements["volume_mm3"] == pytest.approx(expected, rel=1e-7)
    assert result.feature_modes["pattern"]["effective"].startswith("subtract:")


def test_pattern_keeps_raw_seed_tool_after_another_body_becomes_active():
    result = execute(
        [
            extrude_feature(
                "plate",
                width=40,
                height=20,
                distance=5,
                body_id="plate-body",
            ),
            {
                "id": "seed-hole",
                "kind": "hole",
                "body_id": "plate-body",
                "dependencies": ["plate"],
                "parameters": {
                    "center_mm": [-10, 0, 5],
                    "diameter_mm": 3,
                    "termination": "through",
                },
            },
            extrude_feature(
                "marker",
                width=5,
                height=5,
                distance=5,
                body_id="marker-body",
                origin_mm=[0, 30, 0],
            ),
            {
                "id": "hole-pattern",
                "kind": "pattern",
                "body_id": "plate-body",
                "parameters": {
                    "count_x": 3,
                    "pattern_type": "rectangular",
                    "seed_feature_id": "seed-hole",
                    "spacing_x_mm": 10,
                },
            },
        ]
    )

    expected_plate = 40 * 20 * 5 - 3 * math.pi * (3 / 2) ** 2 * 5
    assert result.measurements["solid_count"] == 2
    assert result.measurements["volume_mm3"] == pytest.approx(
        expected_plate + 5 * 5 * 5,
        rel=1e-7,
    )
    assert result.feature_modes["hole-pattern"]["body_id"] == "plate-body"


def test_failed_body_edit_rolls_back_only_its_target_and_other_body_continues():
    successful_features = [
        extrude_feature(
            "base",
            width=10,
            height=10,
            distance=2,
            body_id="base-body",
        ),
        extrude_feature(
            "lid",
            width=10,
            height=10,
            distance=2,
            body_id="lid-body",
            origin_mm=[30, 0, 0],
        ),
        {
            "id": "base-boss",
            "kind": "boss",
            "operation": "add",
            "body_id": "base-body",
            "dependencies": ["base"],
            "parameters": {
                "center_mm": [0, 0, 1.5],
                "outer_diameter_mm": 4,
                "height_mm": 2,
                "fastener_diameter_mm": 2,
            },
        },
    ]
    expected = execute(successful_features)
    failed = execute_feature_plan(
        {
            "document_id": "body-rollback-document",
            "features": [
                *successful_features[:2],
                {
                    "id": "bad-lid-fillet",
                    "kind": "fillet",
                    "body_id": "lid-body",
                    "dependencies": ["lid"],
                    "parameters": {
                        "radius_mm": 100,
                        "edge_selector": outside_corner_edge_selector(),
                    },
                },
                successful_features[2],
            ],
        },
        export_artifacts=False,
    )

    assert failed.status == "failed"
    assert [item["status"] for item in failed.feature_results] == [
        "success",
        "success",
        "failed",
        "success",
    ]
    assert failed.diagnostics[0].code == "fillet_partial_failure"
    assert failed.measurements["solid_count"] == 2
    assert failed.measurements["volume_mm3"] == pytest.approx(
        expected.measurements["volume_mm3"],
        rel=1e-7,
    )


def test_rectangular_pattern_distribution_distinguishes_spacing_from_total_extent():
    seed = extrude_feature(width=2, height=2, distance=1)
    spacing = execute(
        [
            seed,
            {
                "id": "pattern",
                "kind": "pattern",
                "parameters": {
                    "count_x": 3,
                    "distribution": "spacing",
                    "pattern_type": "rectangular",
                    "seed_feature_id": "base",
                    "spacing_x_mm": 12,
                },
            },
        ]
    )
    extent = execute(
        [
            seed,
            {
                "id": "pattern",
                "kind": "pattern",
                "parameters": {
                    "count_x": 3,
                    "distribution": "extent",
                    "pattern_type": "rectangular",
                    "seed_feature_id": "base",
                    "spacing_x_mm": 12,
                },
            },
        ]
    )
    assert spacing.measurements["bbox_mm"]["max"][0] == pytest.approx(25)
    assert extent.measurements["bbox_mm"]["max"][0] == pytest.approx(13)
    assert spacing.measurements["volume_mm3"] == pytest.approx(
        extent.measurements["volume_mm3"]
    )
    assert spacing.feature_modes["pattern"]["effective"] == (
        "add:rectangular:spacing:3-instances"
    )
    assert extent.feature_modes["pattern"]["effective"] == (
        "add:rectangular:extent:3-instances"
    )


def test_path_pattern_distribution_distinguishes_spacing_from_total_extent():
    seed = extrude_feature(width=2, height=2, distance=1)
    path = {"points": [[0, 0, 0], [12, 0, 0]]}
    spacing = execute(
        [
            seed,
            {
                "id": "pattern",
                "kind": "pattern",
                "parameters": {
                    "count": 3,
                    "distribution": "spacing",
                    "path": path,
                    "pattern_type": "path",
                    "seed_feature_id": "base",
                    "spacing_mm": 3,
                },
            },
        ]
    )
    extent = execute(
        [
            seed,
            {
                "id": "pattern",
                "kind": "pattern",
                "parameters": {
                    "count": 3,
                    "distribution": "extent",
                    "path": path,
                    "pattern_type": "path",
                    "seed_feature_id": "base",
                    "spacing_mm": 3,
                },
            },
        ]
    )
    assert spacing.measurements["bbox_mm"]["max"][0] == pytest.approx(7)
    assert extent.measurements["bbox_mm"]["max"][0] == pytest.approx(13)
    assert spacing.feature_modes["pattern"]["effective"] == (
        "add:path:spacing:3-instances"
    )
    assert extent.feature_modes["pattern"]["effective"] == (
        "add:path:extent:3-instances"
    )


@pytest.mark.parametrize(
    ("kind", "parameters"),
    [
        ("fillet", {"radius_mm": 1}),
        ("fillet", {"radius_mm": 1, "edge_selector": None}),
        ("chamfer", {"length_mm": 1}),
        ("chamfer", {"length_mm": 1, "edge_selector": None}),
    ],
)
def test_edge_treatment_omitted_or_null_selector_fails_closed(kind, parameters):
    result = execute_feature_plan(
        {
            "document_id": "missing-selector-document",
            "features": [
                extrude_feature(),
                {"id": kind, "kind": kind, "parameters": parameters},
            ],
        },
        export_artifacts=False,
    )

    assert result.status == "failed"
    assert result.diagnostics[0].code == "missing_selector"
    assert result.diagnostics[0].feature_id == kind


def test_semantic_selector_rejects_ambiguity_and_ignores_debug_kernel_index_input():
    result = execute_feature_plan(
        {
            "document_id": "selector-failure-document",
            "features": [
                extrude_feature(),
                {
                    "id": "fillet",
                    "kind": "fillet",
                    "parameters": {
                        "radius_mm": 1,
                        "selector": {
                            "debug_kernel_index": 0,
                            "geometry_class": "line",
                            "id": "ambiguous",
                            "target_kind": "edge",
                        },
                    },
                },
            ]
        },
        export_artifacts=False,
    )
    assert result.status == "failed"
    assert result.diagnostics[0].code == "selector_ambiguous"
    assert result.diagnostics[0].details["candidate_count"] == 12
    assert result.topology_map["raw_kernel_indexes_are_diagnostic_only"] is True


def test_failed_recompute_keeps_last_valid_shape_and_does_not_publish(tmp_path):
    result = execute_feature_plan(
        {
            "document_id": "failed-recompute-document",
            "features": [
                extrude_feature(),
                {
                    "id": "bad-hole",
                    "kind": "hole",
                    "parameters": {"diameter_mm": -1, "termination": "through"},
                },
            ]
        },
        workspace=tmp_path,
        generation="failed-generation",
    )
    assert result.status == "failed"
    assert result.provenance["failed_recompute_isolated"] is True
    assert result.provenance["last_valid_feature_id"] == "base"
    assert result.measurements["volume_mm3"] == pytest.approx(1000)
    assert not (tmp_path / "failed-generation").exists()


def test_canonical_source_and_protocol_payload_are_deterministic_and_replayable():
    plan = {"document_id": "deterministic-source-document", "features": [extrude_feature()]}
    canonical_a = canonicalize_feature_plan(plan)
    canonical_b = canonicalize_feature_plan(plan)
    source_a = generate_feature_source(plan)
    source_b = generate_feature_source(plan)
    assert canonical_a == canonical_b
    assert source_a == source_b
    assert "feature_plan_sha256:" in source_a

    namespace = {}
    exec(source_a, namespace)
    replayed = namespace["build"]({})
    assert replayed.val().Volume() == pytest.approx(1000)

    result = execute([extrude_feature()])
    payload = result.as_mapping()
    assert json.loads(json.dumps(payload))["status"] == "success"
    assert FEATURE_TOOL_NUMBERS == {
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


@pytest.mark.parametrize(
    ("plan", "expected_code"),
    [
        ({"features": [extrude_feature()]}, "missing_document_id"),
        (
            {"document_id": "1-invalid", "features": [extrude_feature()]},
            "invalid_stable_id",
        ),
        (
            {
                "document_id": "stable-document",
                "features": [{key: value for key, value in extrude_feature().items() if key != "id"}],
            },
            "missing_feature_id",
        ),
        (
            {
                "document_id": "stable-document",
                "features": [{**extrude_feature(), "id": "invalid id"}],
            },
            "invalid_stable_id",
        ),
    ],
)
def test_kernel_boundary_rejects_missing_or_invalid_stable_ids(plan, expected_code):
    result = execute_feature_plan(plan, export_artifacts=False)
    assert result.status == "failed"
    assert result.canonical_ir == {}
    assert result.diagnostics[0].code == expected_code


def test_canonicalization_raises_typed_error_for_missing_feature_id():
    with pytest.raises(FeatureExecutionError) as failure:
        canonicalize_feature_plan(
            {
                "document_id": "stable-document",
                "features": [
                    {key: value for key, value in extrude_feature().items() if key != "id"}
                ],
            }
        )
    assert failure.value.code == "missing_feature_id"


def test_dry_run_does_not_load_geometry_or_mutate_workspace(tmp_path):
    result = execute_feature_plan(
        {"document_id": "dry-run-document", "features": [extrude_feature()]},
        workspace=tmp_path,
        generation="dry-generation",
        dry_run=True,
        cq_module=object(),
    )
    assert result.status == "dry_run"
    assert result.evidence["dry_run"]["geometry_executed"] is False
    assert result.evidence["dry_run"]["workspace_mutated"] is False
    assert not (tmp_path / "dry-generation").exists()


def test_dfm_facts_are_raw_and_public_dfma_evaluation_is_separate():
    result = execute(
        [
            extrude_feature(),
            {
                "id": "fillet",
                "kind": "fillet",
                "parameters": {
                    "radius_mm": 1,
                    "edge_selector": outside_corner_edge_selector(),
                },
            },
            {
                "id": "hole",
                "kind": "hole",
                "parameters": {
                    "center_mm": [0, 0, 5],
                    "diameter_mm": 3,
                    "fastener_standard": "M3",
                    "termination": "through",
                },
            },
        ],
        material={"name": "6061-T6 aluminum", "standard": True},
        process_candidates=[{"name": "cnc_milling", "capability_tolerance": 0.1}],
        tolerances=[
            {
                "capability": 0.1,
                "evidence_ref": "spec:tolerance-overall",
                "feature": "overall",
                "minus": 0.2,
                "nominal": 20,
                "plus": 0.2,
            }
        ],
    )
    assert result.dfm_facts["facts_only"] is True
    assert result.dfm_facts["unnecessary_complexity_conclusion"] is None
    assert result.dfm_facts["support_or_undercut_conclusion"] is None
    assert result.dfm_facts["holes"][0]["fastener_standard"] == "M3"
    accessibility = result.dfm_facts["tool_accessibility"]
    assert accessibility["status"] == "not_evaluated"
    assert accessibility["reason_code"] == "clearance_and_occlusion_not_measured"
    assert accessibility["records"][0]["approach_axis"] == {
        "source": "kernel_default_axis",
        "status": "available",
        "vector": [0.0, 0.0, -1.0],
    }
    assert accessibility["records"][0]["reason_code"] == (
        "approach_clearance_not_measured"
    )
    support = result.dfm_facts["support_undercut"]
    assert support["status"] == "not_evaluated"
    hole_record = next(
        record for record in support["records"] if record["feature_id"] == "hole"
    )
    assert hole_record["evaluation_axis"]["vector"] == [0.0, 0.0, -1.0]
    assert hole_record["support"]["status"] == "not_evaluated"
    assert hole_record["undercut"]["reason_code"] == (
        "tool_direction_and_occlusion_analysis_required"
    )
    assert result.dfma_evaluation["evaluator"] == "dfma.evaluate_dfma"
    tolerance_finding = next(
        finding
        for finding in result.dfma_evaluation["findings"]
        if finding["rule_id"] == "functional_tolerance:test-document"
    )
    assert tolerance_finding["status"] == "pass"
    assert any(
        finding["status"] == "not_evaluated"
        for finding in result.dfma_evaluation["findings"]
    )


def test_clamshell_shells_retain_two_named_solids_and_full_bounds():
    result = execute(
        [
            extrude_feature(
                "base-blank",
                width=100,
                height=75,
                distance=30,
                body_id="base-body",
            ),
            {
                "id": "base-shell",
                "kind": "shell",
                "body_id": "base-body",
                "dependencies": ["base-blank"],
                "parameters": {"direction": "inward", "thickness_mm": 2.5},
            },
            extrude_feature(
                "lid-blank",
                width=100,
                height=75,
                distance=5,
                body_id="lid-body",
                origin_mm=[0, 0, 30],
            ),
            {
                "id": "lid-shell",
                "kind": "shell",
                "body_id": "lid-body",
                "dependencies": ["lid-blank"],
                "parameters": {"direction": "inward", "thickness_mm": 2.5},
            },
        ]
    )

    expected_base = 100 * 75 * 30 - 95 * 70 * 27.5
    expected_lid = 100 * 75 * 5 - 95 * 70 * 2.5
    assert result.measurements["solid_count"] == 2
    assert result.measurements["volume_mm3"] == pytest.approx(
        expected_base + expected_lid,
        rel=1e-7,
    )
    assert result.measurements["bbox_mm"]["min"] == pytest.approx([-50, -37.5, 0])
    assert result.measurements["bbox_mm"]["max"] == pytest.approx([50, 37.5, 35])


def test_multibody_bundle_reimports_two_step_solids_and_nontrivial_stl(tmp_path):
    result = execute_feature_plan(
        {
            "document_id": "multibody-export-document",
            "features": [
                extrude_feature(
                    "base",
                    width=20,
                    height=20,
                    distance=4,
                    body_id="base-body",
                    origin_mm=[-15, 0, 0],
                ),
                extrude_feature(
                    "lid",
                    width=20,
                    height=20,
                    distance=3,
                    body_id="lid-body",
                    origin_mm=[15, 0, 8],
                ),
            ],
        },
        workspace=tmp_path,
        generation="multibody-bundle",
    )

    assert result.status == "success", result.diagnostics
    artifacts = {item["artifact_type"]: item for item in result.artifacts}
    import cadquery as cq

    imported = cq.importers.importStep(artifacts["step"]["path"])
    assert len(imported.solids().vals()) == 2
    assert artifacts["stl"]["size_bytes"] > 684
    assert result.evidence["artifacts"]["step_reimport_verified"] is True


def test_artifact_bundle_is_hash_deterministic_and_publicly_verified(tmp_path):
    plan = {"document_id": "artifact-document", "features": [extrude_feature(width=8, height=6, distance=3)]}
    first = execute_feature_plan(plan, workspace=tmp_path, generation="generation-a")
    second = execute_feature_plan(plan, workspace=tmp_path, generation="generation-b")
    assert first.status == second.status == "success"
    first_hashes = {artifact["artifact_type"]: artifact["sha256"] for artifact in first.artifacts}
    second_hashes = {artifact["artifact_type"]: artifact["sha256"] for artifact in second.artifacts}
    for artifact_type in (
        "canonical_ir",
        "compilation_metadata",
        "deterministic_source",
        "dfm_facts",
        "dfma_evaluation",
        "gltf",
        "gltf_resource",
        "step",
        "stl",
        "topology_map",
    ):
        assert first_hashes[artifact_type] == second_hashes[artifact_type]
    assert first.evidence["artifacts"]["step_reimport_verified"] is True
    assert first.evidence["artifacts"]["deterministic_normalization"] == {
        "gltf_root_name": first.evidence["artifacts"]["deterministic_normalization"][
            "gltf_root_name"
        ],
        "public_gltf_reverified": True,
        "public_stl_reverified": True,
        "schema_version": 1,
        "step_header_timestamp": "1970-01-01T00:00:00",
        "step_product_counter": 1,
        "step_reimport_verified": True,
    }
    stage = tmp_path / "generation-a"
    marker = stage / "compilation_metadata.json"
    metadata = json.loads(marker.read_text(encoding="utf-8"))
    payload_names = {
        path.name for path in stage.iterdir() if path.name != marker.name
    }
    assert set(metadata["artifacts"]) == payload_names
    assert metadata["bundle_commit"] == {
        "commit_marker": "compilation_metadata.json",
        "manifest_entry_count": len(payload_names),
        "manifest_scope": "all_regular_payload_files_except_commit_marker",
        "payloads_read_only": True,
        "schema_version": 1,
        "written_last": True,
    }
    for filename, descriptor in metadata["artifacts"].items():
        path = stage / filename
        payload = path.read_bytes()
        assert hashlib.sha256(payload).hexdigest() == descriptor["sha256"]
        assert len(payload) == descriptor["size_bytes"]
        assert stat.S_IMODE(path.stat().st_mode) == 0o444
    assert stat.S_IMODE(marker.stat().st_mode) == 0o444
    assert {artifact["artifact_type"] for artifact in first.artifacts}.issuperset(
        {
            "canonical_ir",
            "compilation_metadata",
            "deterministic_source",
            "dfm_facts",
            "dfma_evaluation",
            "evidence",
            "gltf",
            "preview_scene",
            "provenance",
            "step",
            "stl",
            "topology_map",
        }
    )


def test_published_bundle_replay_is_explicit_and_exact(tmp_path):
    plan = {
        "document_id": "artifact-replay-document",
        "features": [extrude_feature(width=8, height=6, distance=3)],
    }
    first = execute_feature_plan(plan, workspace=tmp_path, generation="replay-generation")
    conflict = execute_feature_plan(plan, workspace=tmp_path, generation="replay-generation")
    replay = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation="replay-generation",
        reuse_existing_artifacts=True,
    )

    assert first.status == replay.status == "success"
    assert conflict.status == "failed"
    assert [item.code for item in conflict.diagnostics] == ["artifact_conflict"]
    assert replay.evidence["artifacts"]["reused_existing_bundle"] is True
    assert {
        item["artifact_type"]: (item["path"], item["sha256"], item["size_bytes"])
        for item in replay.artifacts
    } == {
        item["artifact_type"]: (item["path"], item["sha256"], item["size_bytes"])
        for item in first.artifacts
    }


def test_published_bundle_replay_rejects_tampering_and_plan_mismatch(tmp_path):
    plan = {
        "document_id": "artifact-replay-integrity-document",
        "features": [extrude_feature(width=8, height=6, distance=3)],
    }
    first = execute_feature_plan(plan, workspace=tmp_path, generation="integrity-generation")
    assert first.status == "success"

    mismatched_plan = {
        **plan,
        "features": [extrude_feature(width=9, height=6, distance=3)],
    }
    mismatch = execute_feature_plan(
        mismatched_plan,
        workspace=tmp_path,
        generation="integrity-generation",
        reuse_existing_artifacts=True,
    )
    assert mismatch.status == "failed"
    assert [item.code for item in mismatch.diagnostics] == ["artifact_reuse_failed"]

    canonical = tmp_path / "integrity-generation" / "canonical_ir.json"
    canonical.chmod(0o644)
    canonical.write_bytes(canonical.read_bytes() + b"\n")
    canonical.chmod(0o444)
    tampered = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation="integrity-generation",
        reuse_existing_artifacts=True,
    )
    assert tampered.status == "failed"
    assert [item.code for item in tampered.diagnostics] == ["artifact_reuse_failed"]


def test_published_bundle_replay_rejects_self_consistent_stale_provenance(tmp_path):
    plan = {
        "document_id": "artifact-replay-stale-document",
        "features": [extrude_feature(width=8, height=6, distance=3)],
    }
    first = execute_feature_plan(plan, workspace=tmp_path, generation="stale-generation")
    assert first.status == "success"
    bundle = tmp_path / "stale-generation"
    provenance_path = bundle / "provenance.json"
    marker_path = bundle / "compilation_metadata.json"
    provenance = json.loads(provenance_path.read_bytes())
    provenance["kernel_version"] = "stale-kernel-version"
    provenance_bytes = json.dumps(
        provenance,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    provenance_path.chmod(0o644)
    provenance_path.write_bytes(provenance_bytes)
    provenance_path.chmod(0o444)
    marker = json.loads(marker_path.read_bytes())
    marker["artifacts"]["provenance.json"].update(
        {
            "sha256": hashlib.sha256(provenance_bytes).hexdigest(),
            "size_bytes": len(provenance_bytes),
        }
    )
    marker_path.chmod(0o644)
    marker_path.write_bytes(
        json.dumps(marker, sort_keys=True, separators=(",", ":")).encode()
    )
    marker_path.chmod(0o444)

    replay = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation="stale-generation",
        reuse_existing_artifacts=True,
    )

    assert replay.status == "failed"
    assert [item.code for item in replay.diagnostics] == ["artifact_reuse_failed"]


def test_published_bundle_replay_rejects_a_resealed_incomplete_bundle(tmp_path):
    plan = {
        "document_id": "artifact-replay-incomplete-document",
        "features": [extrude_feature(width=8, height=6, distance=3)],
    }
    first = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation="incomplete-generation",
    )
    assert first.status == "success"
    bundle = tmp_path / "incomplete-generation"
    marker_path = bundle / "compilation_metadata.json"
    marker = json.loads(marker_path.read_bytes())
    (bundle / "raw_geometry.stl").unlink()
    marker["artifacts"].pop("raw_geometry.stl")
    marker["bundle_commit"]["manifest_entry_count"] -= 1
    marker_path.chmod(0o644)
    marker_path.write_bytes(
        json.dumps(marker, sort_keys=True, separators=(",", ":")).encode()
    )
    marker_path.chmod(0o444)

    replay = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation="incomplete-generation",
        reuse_existing_artifacts=True,
    )

    assert replay.status == "failed"
    assert [item.code for item in replay.diagnostics] == ["artifact_reuse_failed"]


def test_published_bundle_replay_rejects_a_path_swap_during_verification(
    tmp_path,
    monkeypatch,
):
    import cad_generation.feature_kernel as feature_kernel

    plan = {
        "document_id": "artifact-replay-swap-document",
        "features": [extrude_feature(width=8, height=6, distance=3)],
    }
    first = execute_feature_plan(plan, workspace=tmp_path, generation="swap-generation")
    assert first.status == "success"
    canonical = tmp_path / "swap-generation" / "canonical_ir.json"
    replacement = tmp_path / "replacement-canonical.json"
    replacement.write_bytes(canonical.read_bytes())
    replacement.chmod(0o444)
    real_footprint = feature_kernel._descriptor_footprint
    calls = 0

    def _swap_after_first_payload_pass(descriptor, *, cancelled=None):
        nonlocal calls
        footprint = real_footprint(descriptor, cancelled=cancelled)
        calls += 1
        if calls == len(feature_kernel._REUSABLE_PAYLOAD_FORMATS):
            canonical.unlink()
            canonical.symlink_to(replacement)
        return footprint

    monkeypatch.setattr(
        feature_kernel,
        "_descriptor_footprint",
        _swap_after_first_payload_pass,
    )
    replay = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation="swap-generation",
        reuse_existing_artifacts=True,
    )

    assert replay.status == "failed"
    assert [item.code for item in replay.diagnostics] == ["artifact_reuse_failed"]


def test_feature_execution_stops_cooperatively_after_a_kernel_feature(
    monkeypatch,
):
    import cad_generation.feature_kernel as feature_kernel

    cancellation = Event()
    real_extrude = feature_kernel._EXECUTORS["extrude"]

    def _cancel_after_extrude(context, feature):
        result = real_extrude(context, feature)
        cancellation.set()
        return result

    monkeypatch.setitem(feature_kernel._EXECUTORS, "extrude", _cancel_after_extrude)
    result = execute_feature_plan(
        {
            "document_id": "cancel-after-feature-document",
            "features": [extrude_feature()],
        },
        export_artifacts=False,
        cancelled=cancellation,
    )

    assert result.status == "failed"
    assert [item.code for item in result.diagnostics] == ["execution_canceled"]


def test_broad_patterned_manifold_plate_composition_has_expected_measured_bounds_and_volume():
    result = execute(
        [
            extrude_feature(width=60, height=30, distance=8),
            {
                "id": "hole",
                "kind": "hole",
                "parameters": {
                    "center_mm": [-20, 0, 8],
                    "diameter_mm": 4,
                    "termination": "through",
                },
            },
            {
                "id": "hole-pattern",
                "kind": "pattern",
                "parameters": {
                    "count_x": 3,
                    "pattern_type": "rectangular",
                    "seed_feature_id": "hole",
                    "spacing_x_mm": 20,
                },
            },
            {
                "id": "edge-fillet",
                "kind": "fillet",
                "parameters": {
                    "radius_mm": 2,
                    "edge_selector": outside_corner_edge_selector(
                        "manifold-outside-corners", owner_feature_id="base"
                    ),
                },
            },
        ]
    )
    assert result.measurements["bbox_mm"]["min"] == pytest.approx([-30, -15, 0])
    assert result.measurements["bbox_mm"]["max"] == pytest.approx([30, 15, 8])
    assert 14_000 < result.measurements["volume_mm3"] < 14_100
    assert result.measurements["solid_count"] == 1
    assert [entry["status"] for entry in result.feature_results] == [
        "success",
        "success",
        "success",
        "success",
    ]


def test_broad_revolved_threaded_cap_composition_is_valid_and_measured():
    result = execute(
        [
            {
                "id": "cap-body",
                "kind": "revolve",
                "operation": "new",
                "parameters": {
                    "angle_deg": 360,
                    "axis": "Y",
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 4,
                        "height_mm": 10,
                        "center_mm": [6, 0],
                    },
                },
            },
            {
                "id": "internal-thread",
                "kind": "thread",
                "parameters": {
                    "diameter_mm": 10,
                    "length_mm": 8,
                    "pitch_mm": 2,
                    "representation": "modeled",
                    "thread_type": "internal",
                },
            },
        ]
    )
    assert result.measurements["is_valid"] is True
    assert result.measurements["solid_count"] == 1
    assert result.measurements["watertight"] is True
    assert result.feature_modes["internal-thread"]["effective"] == "subtract:internal:modeled"


def test_broad_swept_pipe_has_real_measurements():
    pipe = execute(
        [
            {
                "id": "pipe",
                "kind": "sweep",
                "operation": "new",
                "parameters": {
                    "orientation": "frenet",
                    "path": {
                        "type": "spline",
                        "points": [[0, 0, 0], [0, 0, 12], [8, 0, 20], [16, 4, 24]],
                    },
                    "profile": {"type": "annulus", "outer_radius_mm": 3, "inner_radius_mm": 2},
                    "result_type": "solid",
                },
            }
        ]
    )
    assert pipe.measurements["solid_count"] == 1
    assert pipe.measurements["volume_mm3"] > 100
    assert pipe.measurements["bbox_mm"]["max"][2] > 24


def test_broad_lofted_ergonomic_grip_has_real_measurements():
    grip = execute(
        [
            {
                "id": "grip",
                "kind": "loft",
                "operation": "new",
                "parameters": {
                    "profiles": [
                        {"type": "ellipse", "width_mm": 12, "height_mm": 8, "z_mm": 0},
                        {"type": "rectangle", "width_mm": 10, "height_mm": 6, "z_mm": 12},
                    ]
                },
            }
        ]
    )
    assert grip.measurements["solid_count"] == 1
    assert grip.measurements["bbox_mm"]["max"][2] == pytest.approx(12)


def test_broad_flanged_shaft_has_expected_bounds_and_volume():
    result = execute(
        [
            {
                "id": "shaft",
                "kind": "extrude",
                "operation": "new",
                "parameters": {
                    "distance_mm": 30,
                    "profile": {"type": "circle", "radius_mm": 5},
                },
            },
            {
                "id": "flange",
                "kind": "extrude",
                "operation": "add",
                "parameters": {
                    "distance_mm": 4,
                    "profile": {"type": "circle", "radius_mm": 10},
                },
            },
        ]
    )
    expected = math.pi * 5**2 * 30 + math.pi * (10**2 - 5**2) * 4
    assert result.measurements["bbox_mm"]["min"] == pytest.approx([-10, -10, 0])
    assert result.measurements["bbox_mm"]["max"] == pytest.approx([10, 10, 30])
    assert result.measurements["volume_mm3"] == pytest.approx(expected, rel=1e-7)


def test_broad_pulley_has_rims_bore_and_measured_single_solid():
    result = execute(
        [
            {
                "id": "hub",
                "kind": "extrude",
                "operation": "new",
                "parameters": {
                    "distance_mm": 8,
                    "profile": {"type": "circle", "radius_mm": 12},
                },
            },
            {
                "id": "rim-a",
                "kind": "extrude",
                "operation": "add",
                "parameters": {
                    "distance_mm": 2,
                    "profile": {"type": "circle", "radius_mm": 15},
                },
            },
            {
                "id": "rim-b",
                "kind": "extrude",
                "operation": "add",
                "parameters": {
                    "distance_mm": 2,
                    "origin_mm": [0, 0, 6],
                    "profile": {"type": "circle", "radius_mm": 15},
                },
            },
            {
                "id": "bore",
                "kind": "hole",
                "parameters": {
                    "center_mm": [0, 0, 8],
                    "diameter_mm": 10,
                    "termination": "through",
                },
            },
        ]
    )
    assert result.measurements["bbox_mm"]["min"] == pytest.approx([-15, -15, 0])
    assert result.measurements["bbox_mm"]["max"] == pytest.approx([15, 15, 8])
    assert result.measurements["solid_count"] == 1
    assert result.measurements["volume_mm3"] > 3_500


def test_broad_curved_hook_sweep_has_curved_bounds_and_watertight_volume():
    result = execute(
        [
            {
                "id": "hook",
                "kind": "sweep",
                "operation": "new",
                "parameters": {
                    "orientation": "frenet",
                    "path": {
                        "type": "spline",
                        "points": [[0, 0, 0], [0, 0, 12], [6, 0, 20], [14, 0, 16], [12, 0, 8]],
                    },
                    "profile": {"type": "circle", "radius_mm": 1.5},
                    "result_type": "solid",
                },
            }
        ]
    )
    bounds = result.measurements["bbox_mm"]
    assert bounds["max"][0] > 14
    assert bounds["max"][2] > 20
    assert result.measurements["volume_mm3"] > 150
    assert result.measurements["watertight"] is True


def test_broad_shelled_instrument_body_has_open_top_and_measured_wall_volume():
    result = execute(
        [
            extrude_feature(width=80, height=50, distance=24),
            {
                "id": "instrument-shell",
                "kind": "shell",
                "parameters": {"direction": "inward", "thickness_mm": 2},
            },
        ]
    )
    expected = 80 * 50 * 24 - 76 * 46 * 22
    assert result.measurements["bbox_mm"]["min"] == pytest.approx([-40, -25, 0])
    assert result.measurements["bbox_mm"]["max"] == pytest.approx([40, 25, 24])
    assert result.measurements["volume_mm3"] == pytest.approx(expected, rel=1e-7)
    assert result.dfm_facts["wall_thicknesses"][0]["thickness_mm"] == 2


def test_broad_revolved_knob_has_expected_axisymmetric_bounds():
    result = execute(
        [
            {
                "id": "knob",
                "kind": "revolve",
                "operation": "new",
                "parameters": {
                    "angle_deg": 360,
                    "axis": "Y",
                    "profile": {
                        "type": "polygon",
                        "points": [[0, -6], [8, -5], [10, 0], [8, 5], [0, 6]],
                    },
                },
            },
            {
                "id": "shaft-bore",
                "kind": "hole",
                "parameters": {
                    "axis": [0, -1, 0],
                    "center_mm": [0, 6, 0],
                    "diameter_mm": 4,
                    "termination": "through",
                },
            },
        ]
    )
    bounds = result.measurements["bbox_mm"]
    assert bounds["min"] == pytest.approx([-10, -5.75, -10], abs=1e-6)
    assert bounds["max"] == pytest.approx([10, 5.75, 10], abs=1e-6)
    assert result.measurements["solid_count"] == 1
    assert result.measurements["volume_mm3"] > 2_000


def test_broad_multi_feature_mounting_bracket_has_plate_wall_and_holes():
    result = execute(
        [
            extrude_feature(width=40, height=20, distance=4),
            {
                "id": "upright",
                "kind": "extrude",
                "operation": "add",
                "parameters": {
                    "direction": [0, 1, 0],
                    "distance_mm": 4,
                    "origin_mm": [0, -10, 0],
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 40,
                        "height_mm": 16,
                        "center_mm": [0, -8],
                    },
                },
            },
            {
                "id": "base-hole",
                "kind": "hole",
                "parameters": {
                    "center_mm": [-12, 0, 4],
                    "diameter_mm": 4,
                    "termination": "through",
                },
            },
            {
                "id": "base-hole-pattern",
                "kind": "pattern",
                "parameters": {
                    "count_x": 2,
                    "pattern_type": "rectangular",
                    "seed_feature_id": "base-hole",
                    "spacing_x_mm": 24,
                },
            },
            {
                "id": "upright-hole",
                "kind": "hole",
                "parameters": {
                    "axis": [0, 1, 0],
                    "center_mm": [0, -10, 10],
                    "diameter_mm": 5,
                    "termination": "through",
                },
            },
        ]
    )
    bounds = result.measurements["bbox_mm"]
    assert bounds["min"] == pytest.approx([-20, -10, 0], abs=1e-6)
    assert bounds["max"] == pytest.approx([20, 10, 16], abs=1e-6)
    assert result.measurements["solid_count"] == 1
    assert result.measurements["volume_mm3"] < 40 * 20 * 4 + 40 * 4 * 12
    assert result.measurements["watertight"] is True


def test_build_feature_shape_raises_typed_diagnostic_for_invalid_plan():
    with pytest.raises(FeatureExecutionError) as failure:
        build_feature_shape(
            {
                "document_id": "invalid-plan-document",
                "features": [
                    {
                        "id": "bad",
                        "kind": "extrude",
                        "parameters": {
                            "distance_mm": 0,
                            "profile": {"type": "circle", "radius_mm": 2},
                        },
                    }
                ]
            }
        )
    assert failure.value.code == "invalid_parameter"


def test_parametric_document_and_stable_sketch_ids_execute_directly():
    from cad_ir import (
        Body,
        CoordinateFrame,
        FeatureNode,
        ParametricDocument,
        Sketch,
        rectangle_by_center,
    )

    rectangle = rectangle_by_center("profile-rectangle", (0, 0), 20, 10)
    document = ParametricDocument(
        id="document-parametric",
        name="Parametric adapter proof",
        frames=(CoordinateFrame(id="frame-xy"),),
        bodies=(Body(id="body-main", name="Body", frame_id="frame-xy"),),
        sketches=(
            Sketch(
                id="sketch-profile",
                frame_id="frame-xy",
                body_id="body-main",
                entities=rectangle.entities,
            ),
        ),
        features=(
            FeatureNode(
                id="feature-extrude",
                kind="extrude",
                operation="new",
                body_id="body-main",
                sketch_id="sketch-profile",
                parameters={"distance_mm": 5},
            ),
        ),
    )
    result = execute_feature_plan(document, export_artifacts=False)
    assert result.status == "success"
    assert result.canonical_ir["document_id"] == "document-parametric"
    assert result.measurements["volume_mm3"] == pytest.approx(1000)
    assert result.feature_results[0]["output_bindings"][0]["output_id"] == (
        "feature-extrude:result"
    )


def test_contract_iii_dispatch_replaces_stub_without_changing_signature():
    result = execute_feature_plan(
        {
            "document_id": "contract-iii-stub-document",
            "features": [
                {
                    "id": "boss-lid-1",
                    "kind": "boss",
                    "operation": "new",
                    "parameters": {
                        "center_mm": [0, 0, 0],
                        "outer_diameter_mm": 8,
                        "height_mm": 6,
                        "fastener_diameter_mm": 3,
                    },
                }
            ],
        },
        export_artifacts=False,
    )

    assert result.status == "success"
    assert result.feature_results[0]["tool_id"] == "boss"
    assert result.feature_results[0]["evidence"]["pocket_diameter_mm"] == pytest.approx(3.3)
