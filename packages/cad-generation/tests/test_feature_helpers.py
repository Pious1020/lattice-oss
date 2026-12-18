from __future__ import annotations

import math

import pytest

from cad_generation import execute_feature_plan


def _execute(features):
    return execute_feature_plan(
        {"document_id": "contract-iii-geometry", "features": features},
        export_artifacts=False,
    )


def _box(
    feature_id: str,
    *,
    width: float,
    height: float,
    depth: float,
    z: float = 0.0,
    operation: str = "new",
    body_id: str | None = None,
):
    feature = {
        "id": feature_id,
        "kind": "extrude",
        "operation": operation,
        "parameters": {
            "distance_mm": depth,
            "origin_mm": [0, 0, z],
            "profile": {"type": "rectangle", "width_mm": width, "height_mm": height},
        },
    }
    if body_id is not None:
        feature["body_id"] = body_id
    return feature


def test_boss_builds_measured_clearance_pocket_at_point_fifteen_radial() -> None:
    result = _execute(
        [
            {
                "id": "boss-lid",
                "kind": "boss",
                "operation": "new",
                "parameters": {
                    "center_mm": [0, 0, 0],
                    "outer_diameter_mm": 8,
                    "height_mm": 6,
                    "fastener_diameter_mm": 3,
                },
            }
        ]
    )

    assert result.status == "success", result.diagnostics
    evidence = result.feature_results[0]["evidence"]
    assert evidence["radial_clearance_mm"] == pytest.approx(0.15)
    assert evidence["pocket_diameter_mm"] == pytest.approx(3.3)
    expected = math.pi * ((8 / 2) ** 2 - (3.3 / 2) ** 2) * 6
    assert result.measurements["volume_mm3"] == pytest.approx(expected, rel=1.0e-6)


def test_standoff_is_a_real_through_bored_annular_solid() -> None:
    result = _execute(
        [
            {
                "id": "standoff-pcb",
                "kind": "standoff",
                "operation": "new",
                "parameters": {
                    "center_mm": [4, -3, 0],
                    "outer_diameter_mm": 7,
                    "height_mm": 5,
                    "bore_diameter_mm": 3.2,
                },
            }
        ]
    )

    expected = math.pi * ((7 / 2) ** 2 - (3.2 / 2) ** 2) * 5
    assert result.status == "success", result.diagnostics
    assert result.measurements["volume_mm3"] == pytest.approx(expected, rel=1.0e-6)
    assert result.feature_results[0]["evidence"]["bore_diameter_mm"] == pytest.approx(3.2)


def test_hex_panel_measures_at_least_thirty_percent_open_area() -> None:
    result = _execute(
        [
            {
                "id": "vent-panel",
                "kind": "hex_panel",
                "operation": "new",
                "parameters": {
                    "center_mm": [0, 0, 0],
                    "width_mm": 60,
                    "height_mm": 40,
                    "thickness_mm": 2,
                    "hex_flat_mm": 6,
                    "web_mm": 1,
                    "border_mm": 2,
                    "minimum_open_area_ratio": 0.30,
                },
            }
        ]
    )

    assert result.status == "success", result.diagnostics
    evidence = result.feature_results[0]["evidence"]
    measured_from_volume = (60 * 40 * 2 - result.measurements["volume_mm3"]) / (60 * 40 * 2)
    assert evidence["hex_count"] > 1
    assert evidence["measured_open_area_ratio"] == pytest.approx(measured_from_volume, rel=1e-7)
    assert measured_from_volume >= 0.30


def test_port_cutout_removes_actual_prismatic_volume() -> None:
    result = _execute(
        [
            _box("base", width=30, height=20, depth=5),
            {
                "id": "usb-port",
                "kind": "port_cutout",
                "operation": "subtract",
                "parameters": {
                    "center_mm": [0, 0, 2.5],
                    "width_mm": 8,
                    "height_mm": 4,
                    "depth_mm": 8,
                    "axis": "+z",
                },
            },
        ]
    )

    assert result.status == "success", result.diagnostics
    assert result.measurements["volume_mm3"] == pytest.approx(30 * 20 * 5 - 8 * 4 * 5)
    assert result.feature_results[1]["evidence"]["cutter_volume_mm3"] == pytest.approx(8 * 4 * 8)


@pytest.mark.parametrize(
    ("axis", "center", "overlap_mm", "bbox_min", "bbox_max"),
    [
        ("+z", [0, 0, 2.5], 5, [-4, -2, -1.5], [4, 2, 6.5]),
        ("-y", [0, -10, 2.5], 4, [-4, -14, 0.5], [4, -6, 4.5]),
    ],
)
def test_rounded_port_cutout_uses_pinned_compatible_edge_fillets_and_subtracts(
    axis: str,
    center: list[float],
    overlap_mm: float,
    bbox_min: list[float],
    bbox_max: list[float],
) -> None:
    result = _execute(
        [
            _box("base", width=30, height=20, depth=5),
            {
                "id": "rounded-port",
                "kind": "port_cutout",
                "operation": "subtract",
                "parameters": {
                    "axis": axis,
                    "center_mm": center,
                    "corner_radius_mm": 1,
                    "depth_mm": 8,
                    "height_mm": 4,
                    "width_mm": 8,
                },
            },
        ]
    )

    rounded_area = 8 * 4 - (4 - math.pi) * 1**2
    evidence = result.feature_results[1]["evidence"]
    assert result.status == "success", result.diagnostics
    assert result.measurements["volume_mm3"] == pytest.approx(
        30 * 20 * 5 - rounded_area * overlap_mm,
        rel=1e-7,
    )
    assert evidence["corner_radius_mm"] == pytest.approx(1)
    assert evidence["cutter_volume_mm3"] == pytest.approx(rounded_area * 8, rel=1e-7)
    assert evidence["cutter_bbox_mm"]["min"] == pytest.approx(bbox_min)
    assert evidence["cutter_bbox_mm"]["max"] == pytest.approx(bbox_max)


def test_tongue_lip_adds_a_measured_rectangular_ring() -> None:
    result = _execute(
        [
            _box("lid", width=30, height=24, depth=2),
            {
                "id": "lid-tongue",
                "kind": "tongue_groove_lip",
                "operation": "add",
                "parameters": {
                    "center_mm": [0, 0, 2],
                    "outer_width_mm": 20,
                    "outer_depth_mm": 14,
                    "lip_width_mm": 2,
                    "height_mm": 1.5,
                    "role": "tongue",
                },
            },
        ]
    )

    ring_volume = (20 * 14 - 16 * 10) * 1.5
    assert result.status == "success", result.diagnostics
    assert result.feature_results[1]["evidence"]["volume_mm3"] == pytest.approx(ring_volume)
    assert result.measurements["volume_mm3"] == pytest.approx(30 * 24 * 2 + ring_volume)


def test_groove_cutter_applies_radial_clearance_to_both_ring_boundaries() -> None:
    result = _execute(
        [
            _box("base", width=30, height=24, depth=3),
            {
                "id": "base-groove",
                "kind": "tongue_groove_lip",
                "operation": "subtract",
                "parameters": {
                    "center_mm": [0, 0, 2],
                    "outer_width_mm": 20,
                    "outer_depth_mm": 14,
                    "lip_width_mm": 2,
                    "height_mm": 1,
                    "role": "groove",
                    "radial_clearance_mm": 0.15,
                },
            },
        ]
    )

    assert result.status == "success", result.diagnostics
    evidence = result.feature_results[1]["evidence"]
    assert evidence["outer_width_mm"] == pytest.approx(20.3)
    assert evidence["outer_depth_mm"] == pytest.approx(14.3)
    assert evidence["inner_width_mm"] == pytest.approx(15.7)
    assert evidence["inner_depth_mm"] == pytest.approx(9.7)
    assert 30 * 24 * 3 - result.measurements["volume_mm3"] == pytest.approx(
        evidence["volume_mm3"]
    )


def _interference_plan(pcb_center_z: float):
    return [
        _box("base-solid", width=20, height=20, depth=2, body_id="base-body"),
        _box(
            "lid-solid",
            width=20,
            height=20,
            depth=2,
            z=10,
            body_id="lid-body",
        ),
        {
            "id": "pcb-interference",
            "kind": "interference_check",
            "operation": "inspect",
            "dependencies": ["base-solid", "lid-solid"],
            "parameters": {
                "base_feature_ids": ["base-solid"],
                "lid_feature_ids": ["lid-solid"],
                "pcb": {
                    "id": "pcb-stand-in",
                    "center_mm": [0, 0, pcb_center_z],
                    "size_mm": [8, 6, 1],
                },
            },
        },
    ]


def test_interference_check_locates_true_common_solid_collision() -> None:
    result = _execute(_interference_plan(1.0))

    assert result.status == "success", result.diagnostics
    report = result.feature_results[-1]["evidence"]
    assert report["status"] == "collision"
    assert report["passed"] is False
    assert report["collision_count"] == 1
    assert report["collisions"][0]["component"] == "base"
    assert report["collisions"][0]["feature_id"] == "base-solid"
    assert report["collisions"][0]["volume_mm3"] == pytest.approx(8 * 6 * 1)
    assert report["collisions"][0]["centroid_mm"] == pytest.approx([0, 0, 1])


def test_interference_check_passes_when_pcb_clears_lid_and_base() -> None:
    result = _execute(_interference_plan(6.0))

    assert result.status == "success", result.diagnostics
    report = result.feature_results[-1]["evidence"]
    assert report["status"] == "pass"
    assert report["passed"] is True
    assert report["collision_count"] == 0
    assert report["collisions"] == []


def test_interference_check_uses_terminal_body_not_raw_hole_cutter() -> None:
    result = _execute(
        [
            _box("base-solid", width=20, height=20, depth=2, body_id="base-body"),
            {
                "id": "base-hole",
                "kind": "hole",
                "body_id": "base-body",
                "dependencies": ["base-solid"],
                "parameters": {
                    "center_mm": [0, 0, 2],
                    "diameter_mm": 4,
                    "termination": "through",
                },
            },
            _box(
                "lid-solid",
                width=20,
                height=20,
                depth=2,
                z=10,
                body_id="lid-body",
            ),
            {
                "id": "pcb-interference",
                "kind": "interference_check",
                "operation": "inspect",
                "dependencies": ["base-hole", "lid-solid"],
                "parameters": {
                    "base_feature_ids": ["base-hole"],
                    "lid_feature_ids": ["lid-solid"],
                    "pcb": {
                        "id": "pcb-in-hole",
                        "center_mm": [0, 0, 1],
                        "size_mm": [2, 2, 1],
                    },
                },
            },
        ]
    )

    assert result.status == "success", result.diagnostics
    report = result.feature_results[-1]["evidence"]
    assert report["status"] == "pass"
    assert report["collisions"] == []


def test_interference_check_resolves_early_feature_to_latest_body_state() -> None:
    result = _execute(
        [
            _box("base-solid", width=20, height=20, depth=2, body_id="base-body"),
            {
                "id": "later-pocket",
                "kind": "hole",
                "body_id": "base-body",
                "dependencies": ["base-solid"],
                "parameters": {
                    "center_mm": [0, 0, 2],
                    "diameter_mm": 4,
                    "termination": "through",
                },
            },
            _box(
                "lid-solid",
                width=20,
                height=20,
                depth=2,
                z=10,
                body_id="lid-body",
            ),
            {
                "id": "pcb-interference",
                "kind": "interference_check",
                "operation": "inspect",
                "dependencies": ["later-pocket", "lid-solid"],
                "parameters": {
                    "base_feature_ids": ["base-solid"],
                    "lid_feature_ids": ["lid-solid"],
                    "pcb": {
                        "id": "pcb-in-later-pocket",
                        "center_mm": [0, 0, 1],
                        "size_mm": [2, 2, 1],
                    },
                },
            },
        ]
    )

    assert result.status == "success", result.diagnostics
    report = result.feature_results[-1]["evidence"]
    assert report["status"] == "pass"
    assert report["collisions"] == []
