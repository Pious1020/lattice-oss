from __future__ import annotations

import cadquery as cq

from cad_runner.assemblability import (
    verify_assemblability,
    verify_assemblability_step_files,
    verify_closed_bore_capture,
    verify_insertion_path,
)


def _annulus(inner: float, outer: float, height: float, z: float = 0.0):
    return (
        cq.Workplane("XY")
        .workplane(offset=z)
        .circle(outer)
        .circle(inner)
        .extrude(height, combine=False)
        .val()
    )


def _captured_crank():
    journal = cq.Workplane("XY").workplane(offset=5).circle(10).extrude(20)
    left_web = cq.Workplane("XY").workplane(offset=3).circle(14).extrude(4)
    right_web = cq.Workplane("XY").workplane(offset=23).circle(14).extrude(4)
    return journal.union(left_web).union(right_web).val()


def _capture_constraint(ring_id: str = "rod"):
    return {
        "id": "big-end-captured-on-crank",
        "ring_part_id": ring_id,
        "shaft_part_id": "crank",
        "axis_point_mm": [0, 0, 15],
        "axis_direction": [0, 0, 1],
        "bore_diameter_mm": 20.2,
        "closure_outer_diameter_mm": 24,
        "closure_probe_thickness_mm": 0.5,
        "blocker_offsets_mm": [-10, 10],
        "blocker_outer_diameter_mm": 24,
        "blocker_probe_thickness_mm": 0.5,
        "journal_probe_diameter_mm": 19.8,
        "journal_span_offsets_mm": [-9.5, 9.5],
    }


def test_linear_path_is_continuously_certified_from_exact_distance_bounds():
    moving = cq.Workplane("XY").box(4, 4, 4).val()
    obstacle = cq.Workplane("XY").box(4, 4, 4).translate((30, 0, 0)).val()

    result = verify_insertion_path(
        {"moving": moving},
        {"obstacle": obstacle},
        {"id": "from-left", "kind": "linear", "start_offset_mm": [-20, 0, 0]},
    )

    assert result["status"] == "verified_correct"
    assert result["collision_witness"] is None
    assert result["continuous_certification"].endswith("rigid_motion_lipschitz_bound")


def test_linear_path_reports_exact_collision_witness():
    moving = cq.Workplane("XY").box(4, 4, 4).val()
    obstacle = cq.Workplane("XY").box(4, 4, 4).translate((-10, 0, 0)).val()

    result = verify_insertion_path(
        {"moving": moving},
        {"obstacle": obstacle},
        {"id": "blocked", "kind": "linear", "start_offset_mm": [-20, 0, 0]},
    )

    assert result["status"] == "verified_wrong"
    assert result["collision_witness"]["collisions"][0]["obstacle_part_id"] == "obstacle"
    assert result["collision_witness"]["collisions"][0]["intersection_volume_mm3"] > 0


def test_one_piece_ring_between_two_webs_is_geometry_witnessed_as_captured():
    ring = _annulus(10.1, 14, 4, z=13)
    result = verify_closed_bore_capture(
        {"rod": ring, "crank": _captured_crank()},
        _capture_constraint(),
    )

    assert result["status"] == "verified_wrong"
    assert result["closure_band"]["fully_contained"] is True
    assert result["journal_core"]["fully_contained"] is True
    assert [item["fully_contained"] for item in result["blocking_bands"]] == [
        True,
        True,
    ]


def test_missing_full_annular_band_does_not_fabricate_capture_proof():
    ring = _annulus(10.1, 14, 4, z=13)
    half_space = cq.Workplane("XY").box(40, 19.8, 10).translate((0, -10.1, 15)).val()
    open_half = ring.intersect(half_space)

    result = verify_closed_bore_capture(
        {"rod": open_half, "crank": _captured_crank()},
        _capture_constraint(),
    )

    assert result["status"] == "not_verifiable"
    assert result["closure_band"]["fully_contained"] is False


def test_split_ring_halves_have_a_certified_ordered_installation_sequence():
    ring = _annulus(10.1, 14, 4, z=13)
    lower_clip = cq.Workplane("XY").box(40, 19.9, 10).translate((0, -10.05, 15)).val()
    upper_clip = cq.Workplane("XY").box(40, 19.9, 10).translate((0, 10.05, 15)).val()
    lower = ring.intersect(lower_clip)
    upper = ring.intersect(upper_clip)
    crank = _captured_crank()
    plan = {
        "initially_installed": ["crank"],
        "install_units": [
            {
                "id": "rod-body",
                "part_ids": ["rod_body"],
                "candidate_paths": [
                    {
                        "id": "body-from-negative-y",
                        "kind": "linear",
                        "start_offset_mm": [0, -35, 0],
                    }
                ],
            },
            {
                "id": "rod-cap",
                "part_ids": ["rod_cap"],
                "requires": ["rod-body"],
                "candidate_paths": [
                    {
                        "id": "cap-from-positive-y",
                        "kind": "linear",
                        "start_offset_mm": [0, 35, 0],
                    }
                ],
            },
        ],
    }

    report = verify_assemblability(
        {"crank": crank, "rod_body": lower, "rod_cap": upper},
        plan,
    )

    assert report["verdict"] == "verified_correct"
    assert report["assembly_sequence"] == [
        {"unit_id": "rod-body", "path_id": "body-from-negative-y"},
        {"unit_id": "rod-cap", "path_id": "cap-from-positive-y"},
    ]
    assert {"before": "rod-body", "after": "rod-cap"} in report["required_order_relations"]


def test_continuous_bound_finds_collision_between_disjoint_endpoint_and_midpoint_samples():
    moving = cq.Workplane("XY").box(4, 4, 4).val()
    obstacle = cq.Workplane("XY").box(4, 4, 4).translate((-5, 0, 0)).val()

    result = verify_insertion_path(
        {"moving": moving},
        {"obstacle": obstacle},
        {"id": "quarter-point-clash", "kind": "linear", "start_offset_mm": [-20, 0, 0]},
    )

    assert result["status"] == "verified_wrong"
    assert result["sample_count"] > 3
    assert result["collision_witness"]["path_parameter"] == 0.75


def test_declared_planar_final_contact_is_certified_only_when_path_moves_apart():
    body = cq.Workplane("XY").box(2, 4, 4).translate((1, 0, 0)).val()
    cap = cq.Workplane("XY").box(2, 4, 4).translate((-1, 0, 0)).val()

    result = verify_insertion_path(
        {"cap": cap},
        {"body": body},
        {
            "id": "cap-from-negative-x",
            "kind": "linear",
            "start_offset_mm": [-20, 0, 0],
            "allowed_final_contacts": [{"moving_part_id": "cap", "obstacle_part_id": "body"}],
        },
    )

    assert result["status"] == "verified_correct"
    evidence = result["allowed_final_contact_evidence"][0]
    assert evidence["status"] == "verified_correct"
    assert evidence["final_contact_only"] is True
    assert evidence["final_intersection_volume_mm3"] == 0


def test_compound_step_solids_can_be_bound_as_independent_install_parts(tmp_path):
    left = cq.Workplane("XY").box(2, 2, 2).translate((-5, 0, 0)).val()
    right = cq.Workplane("XY").box(2, 2, 2).translate((5, 0, 0)).val()
    path = tmp_path / "split.step"
    cq.exporters.export(cq.Compound.makeCompound([left, right]), str(path))

    report = verify_assemblability_step_files(
        {
            "left": {"path": path, "solid_index": 0},
            "right": {"path": path, "solid_index": 1},
        },
        {
            "install_units": [
                {
                    "id": "left",
                    "part_ids": ["left"],
                    "candidate_paths": [
                        {"id": "left-in", "kind": "linear", "start_offset_mm": [-20, 0, 0]}
                    ],
                },
                {
                    "id": "right",
                    "part_ids": ["right"],
                    "candidate_paths": [
                        {"id": "right-in", "kind": "linear", "start_offset_mm": [20, 0, 0]}
                    ],
                },
            ]
        },
    )

    assert report["verdict"] == "verified_correct"
    assert report["artifact_bindings"]["left"]["source_solid_count"] == 2
    assert report["artifact_bindings"]["right"]["solid_index"] == 1


def test_capture_proof_preempts_an_optimistic_declared_path():
    report = verify_assemblability(
        {"crank": _captured_crank(), "rod": _annulus(10.1, 14, 4, z=13)},
        {
            "initially_installed": ["crank"],
            "install_units": [
                {
                    "id": "rod",
                    "part_ids": ["rod"],
                    "candidate_paths": [
                        {
                            "id": "unsupported-complex-path-stand-in",
                            "kind": "rotation",
                            "axis_point_mm": [0, 0, 15],
                            "axis_direction": [1, 0, 0],
                            "start_angle_deg": 90,
                        }
                    ],
                }
            ],
            "capture_constraints": [_capture_constraint()],
            "coverage_requirements": [
                {
                    "id": "rod-on-crank",
                    "required_part_ids": ["rod", "crank"],
                },
                {
                    "id": "valves-into-head",
                    "required_part_ids": ["cylinder_head", "intake_valve"],
                },
            ],
        },
    )

    assert report["verdict"] == "verified_wrong"
    assert report["capture_checks"][0]["status"] == "verified_wrong"
    assert report["coverage_results"][0]["status"] == "verified_wrong"
    assert report["coverage_results"][1]["status"] == "not_verifiable"
    assert report["coverage_results"][1]["missing_part_ids"] == [
        "cylinder_head",
        "intake_valve",
    ]
