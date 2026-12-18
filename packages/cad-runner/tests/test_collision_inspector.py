"""Real-kernel unit contract for collision and clearance inspection."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest


cq = pytest.importorskip("cadquery")

import cad_runner.collision_inspector as collision_module  # noqa: E402
import cad_runner.reference_geometry as reference_geometry  # noqa: E402
from cad_runner.collision_inspector import (  # noqa: E402
    CollisionInspectionError,
    CollisionInspector,
    ReferenceProvenanceError,
    StepLoadError,
    audit_bounding_box,
    audit_clearances,
    check_forbidden_zone_clashes,
    classify_faces,
    inspect_geometry,
    inspect_step,
    load_posed_reference_export,
    load_step_shape,
    shape_distance_mm,
)


def _box(x: float, y: float, z: float, *, at=(0.0, 0.0, 0.0)):
    return cq.Workplane("XY").box(x, y, z).translate(at).val()


def _assert_json_ready(value: object) -> None:
    json.dumps(value, allow_nan=False)


def _posed_reference_export(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    step = tmp_path / "posed-reference.step"
    cq.exporters.export(
        _box(10.0, 12.0, 14.0, at=(2.0, -3.0, 4.0)),
        str(step),
    )
    step_bytes = step.read_bytes()
    source_bytes = b"source-reference.step"
    posed_export: dict[str, object] = {
        "path": str(step),
        "sha256": hashlib.sha256(step_bytes).hexdigest(),
        "size_bytes": len(step_bytes),
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "source_size_bytes": len(source_bytes),
        "target_frame_id": "frm-enclosure",
        "pose": {
            "translation_mm": [2.0, -3.0, 4.0],
            "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
        },
        "length_unit": "mm",
        "coordinate_convention": "right-handed-z-up",
        "solid_count": 1,
        "is_valid": True,
        "reimport_verified": True,
        "volume_mm3": 1680.0,
        "bbox_mm": {
            "min": [-3.0, -9.0, -3.0],
            "max": [7.0, 3.0, 11.0],
        },
        "center_of_mass_mm": [2.0, -3.0, 4.0],
    }
    return step, posed_export


def _posed_reference_expectations(
    posed_export: dict[str, object],
    *,
    target_frame_id: str = "frm-enclosure",
) -> dict[str, object]:
    return {
        "expected_target_frame_id": target_frame_id,
        "expected_source_sha256": posed_export["source_sha256"],
        "expected_source_size_bytes": posed_export["source_size_bytes"],
        "expected_pose": posed_export["pose"],
    }


def _all_solid_posed_reference_export(
    tmp_path: Path,
) -> tuple[Path, dict[str, object]]:
    source = tmp_path / "multi-solid-source.step"
    output = tmp_path / "multi-solid-posed.step"
    compound = cq.Compound.makeCompound(
        [
            _box(4.0, 6.0, 8.0, at=(-6.0, 0.0, 0.0)),
            _box(3.0, 5.0, 7.0, at=(7.0, 2.0, 1.0)),
        ]
    )
    cq.exporters.export(compound, str(source))
    source_bytes = source.read_bytes()
    pose = {
        "translation_mm": [3.0, -2.0, 1.0],
        "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
    }
    facts = reference_geometry._measure(
        {
            "source_path": str(source),
            "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
            "source_size_bytes": len(source_bytes),
            "artifact_id": "artifact:reference:multi",
            "body_id": "body:reference:multi",
            "source_datum_id": "frm-reference-source",
            "target_frame_id": "frm-enclosure",
            "transform_id": "xf-reference-to-enclosure",
            "pose": pose,
            "posed_export_path": str(output),
            "hole_probes": [],
            "length_unit": "mm",
            "coordinate_convention": "right-handed-z-up",
        }
    )
    return output, facts["posed_export"]


def test_bounding_box_audit_reports_measured_dimensions_and_exceeded_axis() -> None:
    shape = _box(10.0, 20.0, 30.0)

    report = audit_bounding_box(shape, (12.0, 18.0, 30.0))

    _assert_json_ready(report)
    assert report["ok"] is False
    assert report["measured_dimensions_mm"] == pytest.approx([10.0, 20.0, 30.0])
    assert report["max_dimensions_mm"] == pytest.approx([12.0, 18.0, 30.0])
    assert report["exceeded_axes"] == ["y"]


def test_bounding_box_audit_accepts_shape_within_all_limits() -> None:
    report = audit_bounding_box(_box(10.0, 20.0, 30.0), (10.0, 20.0, 30.0))

    _assert_json_ready(report)
    assert report["ok"] is True
    assert report["exceeded_axes"] == []


def test_bounding_box_reports_when_tolerance_accepts_small_overage() -> None:
    report = audit_bounding_box(
        _box(10.0, 10.0, 10.0),
        (9.99999995, 10.0, 10.0),
        tolerance_mm=1e-7,
    )

    assert report["ok"] is True
    assert report["margin_mm"][0] < 0.0
    assert report["effective_margin_mm"][0] > 0.0
    assert report["tolerance_accepted_axes"] == ["x"]


def test_boolean_clash_reports_forbidden_zone_and_intersection_volume() -> None:
    generated = _box(10.0, 10.0, 10.0)
    forbidden_zones = {
        "pcb-reference": _box(4.0, 4.0, 4.0),
        "remote-screw-head": _box(2.0, 2.0, 2.0, at=(20.0, 0.0, 0.0)),
    }

    report = check_forbidden_zone_clashes(generated, forbidden_zones)

    _assert_json_ready(report)
    assert report["has_clashes"] is True
    assert len(report["clashes"]) == 1
    assert report["clashes"][0]["zone_id"] == "pcb-reference"
    assert report["clashes"][0]["intersection_volume_mm3"] == pytest.approx(
        64.0, rel=1e-9, abs=1e-7
    )


def test_valid_non_colliding_shape_passes_clash_inspection() -> None:
    generated = _box(10.0, 10.0, 10.0)
    forbidden_zones = {
        "pcb-reference": _box(4.0, 4.0, 4.0, at=(20.0, 0.0, 0.0)),
        "screw-head": _box(2.0, 2.0, 2.0, at=(-20.0, 0.0, 0.0)),
    }

    report = check_forbidden_zone_clashes(generated, forbidden_zones)

    _assert_json_ready(report)
    assert report["has_clashes"] is False
    assert report["clashes"] == []
    assert all(record["broad_phase"] == "disjoint_aabb" for record in report["results"])
    assert all(record["aabb_separation_lower_bound_mm"] > 0.0 for record in report["results"])


def test_face_contact_is_not_reported_as_volumetric_interference() -> None:
    generated = _box(10.0, 10.0, 10.0)
    touching_zone = _box(2.0, 2.0, 2.0, at=(6.0, 0.0, 0.0))

    report = check_forbidden_zone_clashes(generated, {"touching": touching_zone})

    _assert_json_ready(report)
    assert report["has_clashes"] is False
    assert report["clashes"] == []
    assert report["contact_zone_ids"] == ["touching"]
    assert report["results"][0]["contact_only"] is True
    assert report["results"][0]["minimum_distance_mm"] == 0.0
    assert shape_distance_mm(generated, touching_zone) == pytest.approx(0.0)
    clearance = audit_clearances(
        generated,
        {"touching": touching_zone},
        minimum_clearance_mm=0.1,
    )
    assert clearance["ok"] is False
    assert clearance["violations"][0]["measured_clearance_mm"] == pytest.approx(0.0)


def test_positive_microscopic_gap_is_not_labeled_as_contact() -> None:
    generated = _box(10.0, 10.0, 10.0)
    separated = _box(1.0, 1.0, 1.0, at=(5.50000005, 0.0, 0.0))

    report = check_forbidden_zone_clashes(generated, {"separated": separated})

    assert report["ok"] is True
    assert report["contact_zone_ids"] == []
    assert report["results"][0]["contact_only"] is False
    assert report["results"][0]["minimum_distance_mm"] > 0.0


def test_subthreshold_positive_overlap_still_fails_closed() -> None:
    generated = _box(10.0, 10.0, 10.0)
    overlap_mm = 0.0005
    zone = _box(1.0, 1.0, 1.0, at=(5.5 - overlap_mm, 0.0, 0.0))

    report = check_forbidden_zone_clashes(
        generated,
        {"tiny-overlap": zone},
        volume_tolerance_mm3=0.001,
    )

    assert report["ok"] is False
    assert report["clash_count"] == 1
    assert report["has_subthreshold_overlaps"] is True
    assert report["subthreshold_overlap_zone_ids"] == ["tiny-overlap"]
    assert report["results"][0]["subthreshold_overlap"] is True
    assert report["results"][0]["contact_only"] is False
    assert report["results"][0]["intersection_bounds_mm"] is not None


def test_forbidden_zone_results_are_sorted_by_stable_zone_id() -> None:
    generated = _box(10.0, 10.0, 10.0)
    zones_in_reverse_order = {
        "z-screw": _box(2.0, 2.0, 2.0),
        "a-pcb": _box(4.0, 4.0, 4.0),
    }

    report = check_forbidden_zone_clashes(generated, zones_in_reverse_order)

    assert report["checked_zone_ids"] == ["a-pcb", "z-screw"]
    assert [detail["zone_id"] for detail in report["clashes"]] == [
        "a-pcb",
        "z-screw",
    ]


def test_shape_distance_measures_minimum_clearance_in_millimetres() -> None:
    generated = _box(10.0, 10.0, 10.0)
    component = _box(2.0, 2.0, 2.0, at=(8.0, 0.0, 0.0))

    assert shape_distance_mm(generated, component) == pytest.approx(2.0, rel=1e-9, abs=1e-7)


def test_shape_distance_is_zero_for_intersecting_bodies() -> None:
    assert shape_distance_mm(_box(10.0, 10.0, 10.0), _box(2.0, 2.0, 2.0)) == pytest.approx(
        0.0, abs=1e-7
    )


def test_clearance_audit_reports_each_target_and_only_failed_minimums() -> None:
    generated = _box(10.0, 10.0, 10.0)
    targets = {
        "component": {
            "shape": _box(2.0, 2.0, 2.0, at=(9.0, 0.0, 0.0)),
            "minimum_clearance_mm": 2.5,
        },
        "wall": {
            "shape": _box(2.0, 2.0, 2.0, at=(-8.0, 0.0, 0.0)),
            "minimum_clearance_mm": 2.5,
        },
    }

    report = audit_clearances(generated, targets)

    _assert_json_ready(report)
    assert report["ok"] is False
    by_id = {record["target_id"]: record for record in report["results"]}
    assert by_id["component"]["ok"] is True
    assert by_id["component"]["measured_clearance_mm"] == pytest.approx(3.0)
    assert by_id["component"]["minimum_clearance_mm"] == 2.5
    assert by_id["component"]["margin_mm"] == pytest.approx(0.5)
    assert by_id["component"]["deficit_mm"] == 0.0
    assert by_id["wall"]["ok"] is False
    assert by_id["wall"]["measured_clearance_mm"] == pytest.approx(2.0)
    assert by_id["wall"]["minimum_clearance_mm"] == 2.5
    assert by_id["wall"]["margin_mm"] == pytest.approx(-0.5)
    assert by_id["wall"]["deficit_mm"] == pytest.approx(0.5)
    assert [record["target_id"] for record in report["violations"]] == ["wall"]


def test_common_clearance_minimum_accepts_valid_non_colliding_shape() -> None:
    report = audit_clearances(
        _box(10.0, 10.0, 10.0),
        {"component": _box(2.0, 2.0, 2.0, at=(8.0, 0.0, 0.0))},
        minimum_clearance_mm=2.0,
    )

    _assert_json_ready(report)
    assert report["ok"] is True
    assert report["violations"] == []
    assert report["results"][0]["measured_clearance_mm"] == pytest.approx(2.0)


def test_clearance_tolerance_handles_kernel_noise_at_the_exact_threshold() -> None:
    generated = _box(10.0, 10.0, 10.0)
    target = {"component": _box(2.0, 2.0, 2.0, at=(8.0, 0.0, 0.0))}

    tolerant = audit_clearances(
        generated,
        target,
        minimum_clearance_mm=2.00000005,
        tolerance_mm=1e-7,
    )
    exact = audit_clearances(
        generated,
        target,
        minimum_clearance_mm=2.00000005,
        tolerance_mm=0.0,
    )

    assert tolerant["ok"] is True
    assert exact["ok"] is False
    tolerant_record = tolerant["results"][0]
    assert tolerant_record["margin_mm"] < 0.0
    assert tolerant_record["effective_margin_mm"] > 0.0
    assert tolerant_record["tolerance_accepted"] is True
    assert exact["results"][0]["tolerance_accepted"] is False


def test_combined_geometry_report_passes_when_every_requested_check_passes() -> None:
    report = inspect_geometry(
        _box(10.0, 10.0, 10.0),
        max_dimensions_mm=(10.0, 10.0, 10.0),
        forbidden_zones={"remote-zone": _box(2.0, 2.0, 2.0, at=(20.0, 0.0, 0.0))},
        clearance_targets={"component": _box(2.0, 2.0, 2.0, at=(9.0, 0.0, 0.0))},
        minimum_clearance_mm=3.0,
    )

    _assert_json_ready(report)
    assert report["kind"] == "collision_inspection"
    assert report["status"] == "pass"
    assert report["ok"] is True
    assert report["length_unit"] == "mm"
    assert report["coordinate_convention"] == "right-handed-z-up"
    assert report["bounding_box"]["ok"] is True
    assert report["clashes"]["ok"] is True
    assert report["clearances"]["ok"] is True


def test_combined_geometry_report_fails_with_actionable_details_for_each_check() -> None:
    report = inspect_geometry(
        _box(10.0, 10.0, 10.0),
        max_dimensions_mm=(9.0, 10.0, 10.0),
        forbidden_zones={"pcb": _box(2.0, 2.0, 2.0)},
        clearance_targets={"wall": _box(2.0, 2.0, 2.0)},
        minimum_clearance_mm=1.0,
    )

    _assert_json_ready(report)
    assert report["status"] == "fail"
    assert report["ok"] is False
    assert report["bounding_box"]["exceeded_axes"] == ["x"]
    assert report["clashes"]["clashes"][0]["zone_id"] == "pcb"
    assert report["clearances"]["violations"][0]["target_id"] == "wall"


def test_face_classification_is_json_ready_and_deterministic() -> None:
    shape = _box(10.0, 10.0, 10.0)

    first = classify_faces(shape)
    second = classify_faces(shape)

    _assert_json_ready(first)
    assert first == second
    assert len(first) == 6
    assert [face["index"] for face in first] == list(range(6))
    assert {face["geometry_type"] for face in first} == {"PLANE"}
    assert sum(face["area_mm2"] for face in first) == pytest.approx(600.0)
    assert {face["normal_sample"] for face in first} == {
        "face.normalAt-default-parametric-location"
    }
    assert all(
        sum(component * component for component in face["normal"]) == pytest.approx(1.0)
        for face in first
    )


def test_collision_inspector_facade_matches_functional_report() -> None:
    shape = _box(10.0, 10.0, 10.0)
    configuration = {
        "max_dimensions_mm": (10.0, 10.0, 10.0),
        "forbidden_zones": {"remote-zone": _box(2.0, 2.0, 2.0, at=(20.0, 0.0, 0.0))},
        "clearance_targets": {"component": _box(2.0, 2.0, 2.0, at=(9.0, 0.0, 0.0))},
        "minimum_clearance_mm": 3.0,
        "include_face_classification": True,
    }

    expected = inspect_geometry(shape, **configuration)
    actual = CollisionInspector(**configuration).inspect_geometry(shape)

    assert actual == expected


def test_collision_inspector_snapshots_mutable_configuration_and_geometry() -> None:
    limits = [10.0, 10.0, 10.0]
    zone_workplane = cq.Workplane("XY").box(2.0, 2.0, 2.0).translate((20.0, 0.0, 0.0))
    target_workplane = cq.Workplane("XY").box(2.0, 2.0, 2.0).translate((9.0, 0.0, 0.0))
    zone_spec = {"shape": zone_workplane}
    target_spec = {
        "shape": target_workplane,
        "minimum_clearance_mm": 3.0,
    }
    zones = {"remote-zone": zone_spec}
    targets = {"component": target_spec}
    inspector = CollisionInspector(
        max_dimensions_mm=limits,
        forbidden_zones=zones,
        clearance_targets=targets,
    )
    shape = _box(10.0, 10.0, 10.0)
    before = inspector.inspect_geometry(shape)

    limits[0] = 1.0
    zone_spec["shape"] = _box(2.0, 2.0, 2.0)
    target_spec["minimum_clearance_mm"] = 100.0
    zone_workplane.objects[:] = [_box(2.0, 2.0, 2.0)]
    target_workplane.objects[:] = [_box(2.0, 2.0, 2.0)]
    zones.clear()
    targets.clear()

    assert inspector.inspect_geometry(shape) == before


@pytest.mark.parametrize("audit_kind", ["forbidden", "clearance"])
def test_declared_inspection_frame_requires_every_reference_frame(
    audit_kind: str,
) -> None:
    remote = _box(2.0, 2.0, 2.0, at=(20.0, 0.0, 0.0))
    kwargs = (
        {"forbidden_zones": {"reference": remote}}
        if audit_kind == "forbidden"
        else {
            "clearance_targets": {"reference": remote},
            "minimum_clearance_mm": 1.0,
        }
    )

    with pytest.raises(CollisionInspectionError, match="declare target_frame_id"):
        inspect_geometry(
            _box(10.0, 10.0, 10.0),
            target_frame_id="frm-enclosure",
            **kwargs,
        )


def test_reference_frame_match_is_reported_and_mismatch_fails_closed() -> None:
    reference = {
        "shape": _box(2.0, 2.0, 2.0, at=(20.0, 0.0, 0.0)),
        "target_frame_id": "frm-enclosure",
    }
    report = inspect_geometry(
        _box(10.0, 10.0, 10.0),
        forbidden_zones={"reference": reference},
        target_frame_id="frm-enclosure",
    )

    assert report["ok"] is True
    assert report["target_frame_id"] == "frm-enclosure"
    with pytest.raises(CollisionInspectionError, match="does not match"):
        CollisionInspector(
            forbidden_zones={"reference": reference},
            target_frame_id="frm-other",
        )


def test_combined_step_report_loads_real_step_and_preserves_source(tmp_path: Path) -> None:
    step = tmp_path / "raw_geometry.step"
    cq.exporters.export(cq.Workplane("XY").box(10.0, 10.0, 10.0), str(step))

    report = inspect_step(
        step,
        max_dimensions_mm=(10.0, 10.0, 10.0),
        forbidden_zones={"remote-zone": _box(2.0, 2.0, 2.0, at=(20.0, 0.0, 0.0))},
        clearance_targets={"component": _box(2.0, 2.0, 2.0, at=(9.0, 0.0, 0.0))},
        minimum_clearance_mm=3.0,
    )

    _assert_json_ready(report)
    assert report["status"] == "pass"
    assert report["ok"] is True
    assert report["source_step"] == str(step)
    provenance = report["source_provenance"]
    assert provenance["path"] == str(step.resolve())
    assert provenance["sha256"] == hashlib.sha256(step.read_bytes()).hexdigest()
    assert provenance["size_bytes"] == step.stat().st_size
    assert provenance["solid_count"] == 1
    assert report["requested_checks"] == [
        "bounding_box",
        "clashes",
        "clearances",
    ]
    assert report["summary"] == {
        "requested_check_count": 3,
        "failed_check_count": 0,
        "clash_count": 0,
        "clearance_violation_count": 0,
    }


def test_combined_step_rejects_source_change_during_audit(monkeypatch, tmp_path: Path) -> None:
    step = tmp_path / "raw_geometry.step"
    cq.exporters.export(cq.Workplane("XY").box(10.0, 10.0, 10.0), str(step))
    original_inspect_geometry = collision_module.inspect_geometry

    def mutate_after_measurement(shape, **inspection):
        report = original_inspect_geometry(shape, **inspection)
        step.write_bytes(step.read_bytes() + b"\nchanged during audit\n")
        return report

    monkeypatch.setattr(collision_module, "inspect_geometry", mutate_after_measurement)

    with pytest.raises(StepLoadError, match="changed during collision inspection"):
        inspect_step(step, max_dimensions_mm=(10.0, 10.0, 10.0))


def test_multi_solid_step_retains_full_assembly_bounds(tmp_path: Path) -> None:
    left = _box(2.0, 2.0, 2.0, at=(-5.0, 0.0, 0.0))
    right = _box(2.0, 2.0, 2.0, at=(5.0, 0.0, 0.0))
    assembly = cq.Compound.makeCompound([left, right])
    step = tmp_path / "two-body-assembly.step"
    cq.exporters.export(assembly, str(step))

    loaded = load_step_shape(step)
    report = audit_bounding_box(loaded, (12.0, 2.0, 2.0))

    assert len(loaded.Solids()) == 2
    assert report["ok"] is True
    assert report["measured_dimensions_mm"] == pytest.approx([12.0, 2.0, 2.0])
    assert report["bounds_mm"]["min"] == pytest.approx([-6.0, -1.0, -1.0])
    assert report["bounds_mm"]["max"] == pytest.approx([6.0, 1.0, 1.0])


def test_posed_reference_loader_reverifies_step_and_returns_provenance(
    tmp_path: Path,
) -> None:
    step, posed_export = _posed_reference_export(tmp_path)

    shape, provenance = load_posed_reference_export(
        posed_export,
        **_posed_reference_expectations(posed_export),
    )

    _assert_json_ready(provenance)
    assert len(shape.Solids()) == 1
    assert shape.Volume() == pytest.approx(1680.0)
    assert set(provenance) == set(posed_export)
    assert provenance["path"] == str(step.resolve())
    assert provenance["sha256"] == hashlib.sha256(step.read_bytes()).hexdigest()
    assert provenance["target_frame_id"] == "frm-enclosure"
    assert provenance["solid_count"] == 1
    assert provenance["bbox_mm"]["min"] == pytest.approx([-3.0, -9.0, -3.0])
    assert provenance["bbox_mm"]["max"] == pytest.approx([7.0, 3.0, 11.0])
    assert provenance["center_of_mass_mm"] == pytest.approx([2.0, -3.0, 4.0])


def test_posed_reference_loader_preserves_and_reverifies_every_solid(
    tmp_path: Path,
) -> None:
    step, posed_export = _all_solid_posed_reference_export(tmp_path)

    shape, provenance = load_posed_reference_export(
        posed_export,
        **_posed_reference_expectations(posed_export),
    )

    _assert_json_ready(provenance)
    assert step.read_bytes()
    assert len(shape.Solids()) == 2
    assert provenance["solid_count"] == 2
    assert provenance["solid_policy"] == "all_relevant_solids"
    assert [solid["topology_ordinal"] for solid in provenance["solids"]] == [0, 1]
    assert [solid["body_id"] for solid in provenance["solids"]] == [
        "body:reference:multi:member:0",
        "body:reference:multi:member:1",
    ]
    assert len({solid["solid_id"] for solid in provenance["solids"]}) == 2
    assert provenance["volume_mm3"] == pytest.approx(297.0)
    assert provenance["obb_mm"]["method_version"] == "occ-step-measurement/v2"


@pytest.mark.parametrize("tamper_kind", ["solid_id", "solid_volume", "oriented_bound"])
def test_all_solid_posed_reference_loader_rejects_tampered_member_evidence(
    tmp_path: Path,
    tamper_kind: str,
) -> None:
    _, posed_export = _all_solid_posed_reference_export(tmp_path)
    tampered = copy.deepcopy(posed_export)
    if tamper_kind == "solid_id":
        tampered["solids"][1]["solid_id"] = "solid-00000000000000000000"
        message = "stable"
    elif tamper_kind == "solid_volume":
        tampered["solids"][1]["volume_mm3"] += 1.0
        message = "measurements"
    else:
        tampered["obb_mm"]["size_mm"][0] += 1.0
        message = "oriented bounds"

    with pytest.raises(ReferenceProvenanceError, match=message):
        load_posed_reference_export(
            tampered,
            **_posed_reference_expectations(posed_export),
        )


def test_posed_reference_loader_rejects_target_frame_mismatch(
    tmp_path: Path,
) -> None:
    _, posed_export = _posed_reference_export(tmp_path)

    with pytest.raises(ReferenceProvenanceError, match="target frame"):
        load_posed_reference_export(
            posed_export,
            **_posed_reference_expectations(posed_export, target_frame_id="frm-other"),
        )


def test_posed_reference_loader_requires_independent_source_identity(
    tmp_path: Path,
) -> None:
    _, posed_export = _posed_reference_export(tmp_path)
    expectations = _posed_reference_expectations(posed_export)
    expectations["expected_source_sha256"] = "0" * 64

    with pytest.raises(ReferenceProvenanceError, match="source identity"):
        load_posed_reference_export(posed_export, **expectations)


def test_posed_reference_loader_requires_independent_expected_pose(
    tmp_path: Path,
) -> None:
    _, posed_export = _posed_reference_export(tmp_path)
    expectations = _posed_reference_expectations(posed_export)
    expectations["expected_pose"] = {
        "translation_mm": [3.0, -3.0, 4.0],
        "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
    }

    with pytest.raises(ReferenceProvenanceError, match="expected transform"):
        load_posed_reference_export(posed_export, **expectations)


def test_posed_reference_loader_rejects_step_hash_tamper(tmp_path: Path) -> None:
    step, posed_export = _posed_reference_export(tmp_path)
    step.write_bytes(step.read_bytes() + b"\n/* tampered after attestation */\n")

    with pytest.raises(ReferenceProvenanceError, match="hash"):
        load_posed_reference_export(
            posed_export,
            **_posed_reference_expectations(posed_export),
        )


def test_posed_reference_loader_rejects_non_unit_quaternion(
    tmp_path: Path,
) -> None:
    _, posed_export = _posed_reference_export(tmp_path)
    posed_export["pose"]["rotation_quat_wxyz"] = [0.0, 0.0, 0.0, 0.0]

    with pytest.raises(ReferenceProvenanceError, match="unit quaternion"):
        load_posed_reference_export(
            posed_export,
            **_posed_reference_expectations(posed_export),
        )


def test_posed_reference_loader_rejects_non_exact_provenance_schema(
    tmp_path: Path,
) -> None:
    _, posed_export = _posed_reference_export(tmp_path)
    posed_export["unverified_note"] = "not part of the attested schema"

    with pytest.raises(ReferenceProvenanceError, match="exact keys"):
        load_posed_reference_export(
            posed_export,
            **_posed_reference_expectations(posed_export),
        )


@pytest.mark.parametrize(
    ("field", "tampered_value", "message"),
    [
        ("length_unit", "in", "length_unit"),
        ("size_bytes", 1, "size"),
        ("solid_count", 2, "solid_count"),
        ("volume_mm3", 1681.0, "measurements"),
        (
            "bbox_mm",
            {"min": [-4.0, -9.0, -3.0], "max": [7.0, 3.0, 11.0]},
            "measurements",
        ),
        ("center_of_mass_mm", [3.0, -3.0, 4.0], "measurements"),
    ],
)
def test_posed_reference_loader_rejects_unverified_physical_evidence(
    tmp_path: Path,
    field: str,
    tampered_value: object,
    message: str,
) -> None:
    _, posed_export = _posed_reference_export(tmp_path)
    posed_export[field] = tampered_value

    with pytest.raises(ReferenceProvenanceError, match=message):
        load_posed_reference_export(
            posed_export,
            **_posed_reference_expectations(posed_export),
        )


def test_combined_inspection_rejects_request_with_no_physical_audit() -> None:
    with pytest.raises(CollisionInspectionError, match="requires"):
        inspect_geometry(_box(10.0, 10.0, 10.0))


@pytest.mark.parametrize(
    "inspection",
    [
        {"forbidden_zones": {}},
        {"forbidden_zones": []},
        {"clearance_targets": {}, "minimum_clearance_mm": 1.0},
        {"clearance_targets": [], "minimum_clearance_mm": 1.0},
    ],
)
def test_combined_inspection_rejects_empty_physical_audit_collections(
    inspection,
) -> None:
    with pytest.raises(CollisionInspectionError, match="empty|at least|requires"):
        inspect_geometry(_box(10.0, 10.0, 10.0), **inspection)


def test_linear_tolerance_above_safety_cap_is_rejected() -> None:
    with pytest.raises(CollisionInspectionError, match="tolerance_mm.*at most"):
        audit_bounding_box(
            _box(10.0, 10.0, 10.0),
            (10.0, 10.0, 10.0),
            tolerance_mm=0.001001,
        )


def test_volume_tolerance_above_safety_cap_is_rejected() -> None:
    with pytest.raises(CollisionInspectionError, match="volume_tolerance_mm3.*at most"):
        check_forbidden_zone_clashes(
            _box(10.0, 10.0, 10.0),
            {"zone": _box(2.0, 2.0, 2.0)},
            volume_tolerance_mm3=0.001001,
        )


@pytest.mark.parametrize(
    "limits",
    [
        (10.0, 10.0),
        (10.0, 0.0, 10.0),
        (10.0, float("nan"), 10.0),
        (10.0, True, 10.0),
    ],
)
def test_bounding_box_rejects_bad_dimension_limits(limits) -> None:
    with pytest.raises(CollisionInspectionError, match="max_dimensions_mm"):
        audit_bounding_box(_box(10.0, 10.0, 10.0), limits)


def test_clearance_audit_rejects_target_without_required_minimum() -> None:
    with pytest.raises(CollisionInspectionError, match="minimum_clearance_mm"):
        audit_clearances(
            _box(10.0, 10.0, 10.0),
            {"component": _box(2.0, 2.0, 2.0, at=(8.0, 0.0, 0.0))},
        )


@pytest.mark.parametrize(
    "minimum_clearance_mm",
    [0.0, -0.1, float("nan"), float("inf")],
)
@pytest.mark.parametrize("per_target", [False, True], ids=["common", "per-target"])
def test_clearance_audit_rejects_nonpositive_or_nonfinite_minimum(
    minimum_clearance_mm: float,
    per_target: bool,
) -> None:
    generated = _box(10.0, 10.0, 10.0)
    component = _box(2.0, 2.0, 2.0, at=(8.0, 0.0, 0.0))
    targets = (
        {
            "component": {
                "shape": component,
                "minimum_clearance_mm": minimum_clearance_mm,
            }
        }
        if per_target
        else {"component": component}
    )

    with pytest.raises(CollisionInspectionError, match="minimum_clearance_mm"):
        audit_clearances(
            generated,
            targets,
            None if per_target else minimum_clearance_mm,
        )


def test_bounding_box_rejects_degenerate_non_solid_geometry() -> None:
    edge = cq.Edge.makeLine(cq.Vector(0.0, 0.0, 0.0), cq.Vector(10.0, 0.0, 0.0))

    with pytest.raises(CollisionInspectionError, match="positive finite volume"):
        audit_bounding_box(edge, (10.0, 10.0, 10.0))


@pytest.mark.parametrize("kind", ["missing", "wrong-suffix", "symlink"])
def test_step_loader_rejects_untrusted_paths(tmp_path: Path, kind: str) -> None:
    if kind == "missing":
        candidate = tmp_path / "missing.step"
    elif kind == "wrong-suffix":
        candidate = tmp_path / "geometry.txt"
        candidate.write_bytes(b"not admitted as STEP")
    else:
        source = tmp_path / "source.step"
        source.write_bytes(b"must not be read through a symlink")
        candidate = tmp_path / "linked.step"
        try:
            candidate.symlink_to(source)
        except OSError as exc:  # pragma: no cover - restricted Windows hosts
            pytest.skip(f"host cannot create symlinks: {exc}")

    with pytest.raises(StepLoadError, match="STEP"):
        load_step_shape(candidate)


def test_unparseable_step_raises_specific_validation_error(tmp_path: Path) -> None:
    malformed = tmp_path / "malformed.step"
    malformed.write_bytes(
        b"ISO-10303-21;\nHEADER;\nTHIS IS NOT VALID STEP DATA;\nEND-ISO-10303-21;\n"
    )

    with pytest.raises(StepLoadError, match="STEP|step|parse|import"):
        load_step_shape(malformed)
