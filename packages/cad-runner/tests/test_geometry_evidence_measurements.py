"""Real CadQuery/OpenCascade fixtures for Goal 5 measured geometry evidence."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

cq = pytest.importorskip("cadquery")

from cad_runner.step_measurements import (  # noqa: E402
    evaluate_bound_condition,
    measure_step_file,
)
from cad_runner.units import (  # noqa: E402
    UnitNormalizationError,
    normalize_length,
    normalize_tolerance,
    verify_normalized_length,
)


def _export(workplane_or_shape, path: Path) -> tuple[Path, str]:
    cq.exporters.export(workplane_or_shape, str(path))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, digest


@pytest.mark.parametrize(
    ("kind", "builder", "expected"),
    [
        (
            "through",
            lambda: cq.Workplane("XY")
            .box(20.0, 20.0, 10.0)
            .faces(">Z")
            .workplane()
            .hole(4.0),
            {"through": True, "blind": False, "depth_mm": 10.0},
        ),
        (
            "blind",
            lambda: cq.Workplane("XY")
            .box(20.0, 20.0, 10.0)
            .faces(">Z")
            .workplane()
            .hole(4.0, 5.0),
            {"through": False, "blind": True, "depth_mm": 5.0},
        ),
        (
            "counterbore",
            lambda: cq.Workplane("XY")
            .box(20.0, 20.0, 10.0)
            .faces(">Z")
            .workplane()
            .cboreHole(4.0, 8.0, 2.0),
            {"through": True, "counterbore_diameter_mm": 8.0, "depth_mm": 10.0},
        ),
        (
            "countersink",
            lambda: cq.Workplane("XY")
            .box(20.0, 20.0, 10.0)
            .faces(">Z")
            .workplane()
            .cskHole(4.0, 8.0, 90.0),
            {"through": True, "countersink_angle_deg": 90.0, "depth_mm": 10.0},
        ),
    ],
)
def test_step_bores_are_measured_from_reimported_brep(
    tmp_path: Path, kind: str, builder, expected: dict[str, float | bool]
) -> None:
    step, digest = _export(builder(), tmp_path / f"{kind}.step")

    result = measure_step_file(
        step,
        expected_sha256=digest,
        hole_probes=[
            {
                "id": "center-bore",
                "center_mm": [0.0, 0.0, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "diameter_mm": 4.0,
                "center_tolerance_mm": 0.01,
                "diameter_tolerance_mm": 0.01,
                "axial_tolerance_mm": 5.0,
            }
        ],
    )

    assert result["status"] == "ok", result
    facts = result["facts"]
    base = next(hole for hole in facts["holes"] if hole["diameter_mm"] == 4.0)
    assert base["artifact_sha256"] == digest
    assert base["topology_refs"]
    assert all(ref["solid_id"] == base["solid_id"] for ref in base["topology_refs"])
    assert facts["hole_probe_results"][0]["matched"] is True
    assert base["through"] is expected["through"]
    if "blind" in expected:
        assert base["blind"] is expected["blind"]
    assert base["depth_mm"] == pytest.approx(expected["depth_mm"], abs=1e-6)
    if "counterbore_diameter_mm" in expected:
        assert base["counterbore"]["diameter_mm"] == pytest.approx(
            expected["counterbore_diameter_mm"]
        )
        assert base["counterbore"]["depth_mm"] == pytest.approx(2.0)
    if "countersink_angle_deg" in expected:
        assert base["countersink"]["included_angle_deg"] == pytest.approx(
            expected["countersink_angle_deg"]
        )
        assert base["countersink"]["major_diameter_mm"] == pytest.approx(8.0)


def test_interrupted_bore_is_measured_without_being_promoted_to_complete_hole(
    tmp_path: Path,
) -> None:
    body = cq.Workplane("XY").box(36.0, 30.0, 18.0)
    bore = cq.Workplane("XY").circle(6.0).extrude(20.0, both=True)
    slit = cq.Workplane("XY").box(2.0, 12.0, 20.0).translate((0.0, 9.0, 0.0))
    step, digest = _export(body.cut(bore).cut(slit), tmp_path / "split-clamp.step")

    result = measure_step_file(step, expected_sha256=digest)

    assert result["status"] == "ok", result
    facts = result["facts"]
    surface = next(
        item
        for item in facts["cylindrical_surfaces"]
        if item["diameter_mm"] == pytest.approx(12.0)
    )
    assert surface["radius_mm"] == pytest.approx(6.0)
    assert surface["axis"] == pytest.approx([0.0, 0.0, 1.0])
    assert surface["through"] is True
    assert surface["circumferential_coverage_complete"] is False
    assert surface["feature_kind"] == "open_profile_through_bore"
    assert surface["artifact_sha256"] == digest
    assert surface["topology_refs"]
    assert not any(hole["diameter_mm"] == pytest.approx(12.0) for hole in facts["holes"])


def test_rotated_step_has_distinct_aabb_and_oriented_bounds(tmp_path: Path) -> None:
    rotated = cq.Workplane("XY").box(30.0, 20.0, 10.0).rotate(
        (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 30.0
    )
    step, digest = _export(rotated, tmp_path / "rotated.step")

    result = measure_step_file(step, expected_sha256=digest)

    assert result["status"] == "ok", result
    facts = result["facts"]
    aabb = facts["bounding_box_mm"]
    obb = facts["oriented_bounding_box_mm"]
    assert aabb["x_size"] > 30.0
    assert aabb["y_size"] > 20.0
    assert sorted(obb["size_mm"], reverse=True) == pytest.approx(
        [30.0, 20.0, 10.0], abs=1e-5
    )
    comparison = evaluate_bound_condition(
        facts,
        {
            "bound_kind": "oriented",
            "length_unit": "mm",
            "size_mm": [30.0, 20.0, 10.0],
            "tolerance_mm": 0.01,
        },
    )
    assert comparison["status"] == "pass"


def test_nested_multisolid_step_preserves_all_solids_and_stable_ids(
    tmp_path: Path,
) -> None:
    board = cq.Workplane("XY").box(40.0, 30.0, 1.6).val()
    connector = cq.Workplane("XY").box(10.0, 8.0, 4.0).translate((20.0, 0.0, 3.0)).val()
    repeated = cq.Workplane("XY").box(10.0, 8.0, 4.0).translate((-20.0, 0.0, 3.0)).val()
    nested = cq.Compound.makeCompound(
        [board, cq.Compound.makeCompound([connector, repeated])]
    )
    step, digest = _export(nested, tmp_path / "assembly.step")

    first = measure_step_file(step, expected_sha256=digest)
    second = measure_step_file(step, expected_sha256=digest)

    assert first["status"] == second["status"] == "ok"
    facts = first["facts"]
    assert facts["solid_count"] == 3
    assert facts["solid_policy"] == "all_relevant_solids"
    assert facts["bounding_box_mm"]["x_size"] == pytest.approx(50.0)
    assert [record["solid_id"] for record in facts["solids"]] == [
        record["solid_id"] for record in second["facts"]["solids"]
    ]
    assert len({record["solid_id"] for record in facts["solids"]}) == 3
    assert all(record["artifact_sha256"] == digest for record in facts["solids"])
    duplicate_records = [
        record for record in facts["solids"] if "duplicate_geometry_of" in record
    ]
    assert duplicate_records
    assert duplicate_records[0]["coincident_duplicate"] is False


def test_axis_aligned_prismatic_shell_has_exact_boundary_pair_evidence(
    tmp_path: Path,
) -> None:
    outer = cq.Workplane("XY").box(30.0, 30.0, 20.0)
    inner = cq.Workplane("XY").box(26.0, 26.0, 18.0).translate((0.0, 0.0, 2.0))
    shell = outer.cut(inner)
    step, digest = _export(shell, tmp_path / "shell.step")

    result = measure_step_file(step, expected_sha256=digest)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert facts["wall_thickness_evidence_complete"] is True
    assert facts["minimum_wall_thickness_mm"] == pytest.approx(2.0, abs=1e-6)
    assert (
        facts["wall_thickness_scope"]
        == "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    summary = facts["wall_thickness_solid_summaries"][0]
    assert summary["coverage"]["adequate"] is True
    assert summary["coverage"]["bounded"] is True
    assert summary["uncertainty_mm"] > 0.0


def test_rounded_cavity_ignores_perpendicular_air_diagonals(
    tmp_path: Path,
) -> None:
    outer = cq.Workplane("XY").box(30.0, 30.0, 20.0)
    inner = (
        cq.Workplane("XY")
        .box(26.0, 26.0, 18.0)
        .edges("|Z")
        .fillet(1.0)
        .translate((0.0, 0.0, 2.0))
    )
    step, digest = _export(outer.cut(inner), tmp_path / "rounded-shell.step")

    result = measure_step_file(step, expected_sha256=digest)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert facts["wall_thickness_evidence_complete"] is True
    assert (
        facts["wall_thickness_scope"]
        == "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    assert facts["minimum_wall_thickness_mm"] == pytest.approx(2.0, abs=1e-6)


def test_narrow_air_slot_is_not_misreported_as_a_material_wall(
    tmp_path: Path,
) -> None:
    """A closer air-only face pair must not displace the real material wall."""

    left_arm = cq.Workplane("XY").box(2.0, 10.0, 12.0).translate((-1.5, 0.0, 0.0))
    right_arm = cq.Workplane("XY").box(2.0, 10.0, 12.0).translate((1.5, 0.0, 0.0))
    base = cq.Workplane("XY").box(5.0, 2.0, 12.0).translate((0.0, -4.0, 0.0))
    step, digest = _export(
        left_arm.union(right_arm).union(base),
        tmp_path / "narrow-air-slot.step",
    )

    result = measure_step_file(step, expected_sha256=digest)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert facts["wall_thickness_evidence_complete"] is False
    assert facts["wall_thickness_scope"] == "incomplete_automatic_face_centers"
    assert facts["minimum_wall_thickness_mm"] is None
    assert all(
        record.get("thickness_mm") != pytest.approx(1.0, abs=1e-6)
        for record in facts["wall_thickness_probes"]
        if record["status"] == "measured"
    )


def test_conical_shell_remains_outside_exact_prismatic_scope(tmp_path: Path) -> None:
    outer = cq.Workplane("XY").box(30.0, 30.0, 20.0)
    tapered_cavity = (
        cq.Workplane("XY", origin=(0.0, 0.0, 2.0))
        .circle(8.0)
        .workplane(offset=18.0)
        .circle(10.0)
        .loft(combine=True)
    )
    step, digest = _export(outer.cut(tapered_cavity), tmp_path / "tapered-shell.step")

    result = measure_step_file(step, expected_sha256=digest)

    assert result["status"] == "ok", result
    facts = result["facts"]
    assert facts["wall_thickness_evidence_complete"] is False
    assert facts["minimum_wall_thickness_mm"] is None
    assert facts["wall_thickness_scope"] == "incomplete_automatic_face_centers"


def test_bounded_critical_zone_wall_sampling_declares_coverage_and_resolution(
    tmp_path: Path,
) -> None:
    outer = cq.Workplane("XY").box(30.0, 30.0, 20.0)
    inner = cq.Workplane("XY").box(26.0, 26.0, 18.0).translate((0.0, 0.0, 2.0))
    step, digest = _export(outer.cut(inner), tmp_path / "critical-zone-shell.step")
    base_probe = {
        "id": "connector-wall",
        "point_mm": [15.0, 0.0, 0.0],
        "normal": [1.0, 0.0, 0.0],
        "max_distance_mm": 5.0,
    }

    incomplete = measure_step_file(
        step,
        expected_sha256=digest,
        wall_probes=[base_probe],
    )
    assert incomplete["status"] == "ok"
    assert incomplete["facts"]["wall_thickness_probes"][0]["status"] == "measured"
    assert incomplete["facts"]["wall_thickness_evidence_complete"] is False
    assert incomplete["facts"]["minimum_wall_thickness_mm"] is None

    complete = measure_step_file(
        step,
        expected_sha256=digest,
        wall_probes=[
            {
                **base_probe,
                "critical_zone_id": "connector-cutout-zone",
                "sample_spacing_mm": 0.5,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            }
        ],
    )
    assert complete["status"] == "ok", complete
    facts = complete["facts"]
    assert facts["wall_thickness_evidence_complete"] is True
    assert facts["minimum_wall_thickness_mm"] == pytest.approx(2.0, abs=1e-6)
    assert facts["wall_thickness_scope"] == "configured_critical_zones"
    coverage = facts["wall_thickness_solid_summaries"][0]["wall_thickness_coverage"]
    assert coverage["adequate"] is True
    assert coverage["coverage_fraction"] == 1.0
    assert coverage["required_coverage_fraction"] == 1.0
    assert coverage["maximum_sample_spacing_mm"] == 0.5


def test_imperial_intake_converts_once_and_rejects_unit_drift() -> None:
    normalized = normalize_length(1.0, unit="inch", intake_id="fixture-width")
    assert normalized.value_mm == pytest.approx(25.4)
    assert normalized.conversion_count == 1
    verify_normalized_length(normalized)

    with pytest.raises(UnitNormalizationError, match="second conversion"):
        normalize_length(normalized, unit="mm", intake_id="double")
    with pytest.raises(UnitNormalizationError, match="unitless"):
        normalize_length(25.4, unit=None, intake_id="missing-unit")
    with pytest.raises(UnitNormalizationError, match="smaller"):
        normalize_tolerance(
            1.0,
            unit="inch",
            intake_id="bad-tolerance",
            nominal_mm=10.0,
        )
