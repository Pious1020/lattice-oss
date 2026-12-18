from __future__ import annotations

from copy import deepcopy
import hashlib

import cadquery as cq
import pytest

from cad_runner.step_measurements import measure_step_file
from design_state import Component, FastenerSpec, Interface, PartSpec
from validator.checks import (
    CheckContext,
    chk_edge_distance,
    chk_hole_dia,
    chk_interfaces_realized,
    chk_solid,
    chk_wall_thickness,
)
from validator.checks_fasteners import chk_screw_clearance


def _interface(diameter: float = 3.4) -> Interface:
    return Interface(
        id="ifc-measured-holes",
        component="cmp-plate",
        kind="hole_pattern",
        frame="frm-plate",
        stable_key="plate/measured-holes",
        spec={
            "hole_dia_mm": diameter,
            "clearance_fit": "normal",
            "diameter_tolerance_mm": 0.05,
            "n": 2,
            "pitch_mm": 10.0,
            "axis": "x",
            "center_mm": [0.0, 0.0],
            "z_mm": 0.0,
        },
    )


def _fastener(thread: str = "M3") -> Component:
    return Component(
        id="cmp-screw",
        name="measured screws",
        kind="fastener",
        fastener=FastenerSpec(
            standard="ISO 4762",
            thread=thread,
            length_mm=8.0,
            qty=2,
            through_interfaces=["ifc-measured-holes"],
        ),
    )


def _measured_plate(tmp_path):
    plate = (
        cq.Workplane("XY")
        .box(30.0, 30.0, 4.0)
        .faces(">Z")
        .workplane()
        .pushPoints([(-5.0, 0.0), (5.0, 0.0)])
        .hole(3.4)
    )
    step = tmp_path / "measured-plate.step"
    cq.exporters.export(plate, str(step))
    digest = hashlib.sha256(step.read_bytes()).hexdigest()
    result = measure_step_file(
        step,
        expected_sha256=digest,
        hole_probes=[
            {
                "id": f"ifc-measured-holes-{index}",
                "center_mm": [x, 0.0, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "diameter_mm": 3.4,
                "center_tolerance_mm": 0.01,
                "diameter_tolerance_mm": 0.01,
                "axial_tolerance_mm": 2.0,
            }
            for index, x in enumerate((-5.0, 5.0))
        ],
    )
    assert result["status"] == "ok", result
    return result


def test_declared_matching_hole_cannot_pass_without_step_measurement() -> None:
    interface = _interface()
    context = CheckContext(
        fasteners=[_fastener()],
        interfaces={interface.id: interface},
    )

    result = chk_hole_dia(context)[0]

    assert result.status == "not_evaluated"
    assert result.measured["selected_hole_dia_mm"] == 3.4
    assert result.measured["measured_holes"] == []


def test_legacy_exact_clearance_diameter_infers_fit_without_promoting_pass() -> None:
    interface = _interface(2.7).model_copy(
        update={"spec": {"hole_dia_mm": 2.7}}
    )
    context = CheckContext(
        fasteners=[_fastener("M2.5")],
        interfaces={interface.id: interface},
    )

    result = chk_hole_dia(context)[0]

    assert result.status == "not_evaluated"
    assert result.measured["fit"] == "close"
    assert result.measured["fit_source"] == "legacy_exact_declared_diameter"


def test_real_step_bores_drive_fastener_pattern_and_edge_passes(tmp_path) -> None:
    interface = _interface()
    measurement = _measured_plate(tmp_path)
    spec = PartSpec(
        id="spec-plate",
        component="cmp-plate",
        description="measured plate",
        must_satisfy_interfaces=[interface.id],
        parameters={"thickness_mm": 4.0},
        process="FDM",
    )
    context = CheckContext(
        spec=spec,
        fasteners=[_fastener()],
        interfaces={interface.id: interface},
        facts={"measured_geometry": measurement},
    )

    hole = chk_hole_dia(context)[0]
    realized = chk_interfaces_realized(context)[0]
    edge = chk_edge_distance(context)[0]
    solid = chk_solid(context)[0]

    assert hole.status == "pass"
    assert len(hole.measured["measured_holes"]) == 2
    assert all(item["topology_refs"] for item in hole.measured["measured_holes"])
    assert hole.measured["artifact_sha256"] == measurement["facts"]["source_sha256"]
    assert realized.status == "pass"
    assert edge.status == "pass"
    assert solid.status == "pass"


def test_assembly_hole_check_selects_only_the_owning_component(tmp_path) -> None:
    interface = _interface()
    measurement = _measured_plate(tmp_path)

    selected = chk_hole_dia(
        CheckContext(
            fasteners=[_fastener()],
            interfaces={interface.id: interface},
            facts={
                "parts": {"cmp-plate": {"measured_geometry": measurement}},
            },
        )
    )[0]
    assert selected.status == "pass"

    not_borrowed = chk_hole_dia(
        CheckContext(
            fasteners=[_fastener()],
            interfaces={interface.id: interface},
            facts={
                "parts": {"cmp-other": {"measured_geometry": measurement}},
                "measured_geometry": measurement,
            },
        )
    )[0]
    assert not_borrowed.status == "not_evaluated"
    assert not_borrowed.measured["measured_holes"] == []

    malformed = chk_hole_dia(
        CheckContext(
            fasteners=[_fastener()],
            interfaces={interface.id: interface},
            facts={
                "parts": {
                    "cmp-plate": {
                        "measured_geometry": {"status": "unexpected"},
                    }
                },
                "measured_geometry": measurement,
            },
        )
    )[0]
    assert malformed.status == "execution_error"


def test_measured_open_plate_proves_preinstall_access_and_head_land(tmp_path) -> None:
    interface = _interface().model_copy(
        update={
            "spec": {
                **_interface().spec,
                "installation_sequence": "preinstall_before_mating",
            }
        }
    )
    measurement = _measured_plate(tmp_path)
    assert (
        measurement["facts"]["wall_thickness_scope"]
        == "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    context = CheckContext(
        fasteners=[_fastener()],
        interfaces={interface.id: interface},
        facts={"parts": {"cmp-plate": {"measured_geometry": measurement}}},
    )

    results = chk_screw_clearance(context)
    access = next(
        result for result in results if "required_tool_access_dia_mm" in result.measured
    )
    pull_through = next(
        result for result in results if "hole_dia_mm" in result.measured
    )
    assert access.status == "pass"
    assert access.measured["measured_open_through_holes"] == 2
    assert pull_through.status == "pass"
    assert len(pull_through.measured["measured_radial_ligaments_mm"]) == 2

    no_sequence = interface.model_copy(
        update={"spec": {**interface.spec, "installation_sequence": None}}
    )
    no_sequence_results = chk_screw_clearance(
        CheckContext(
            fasteners=[_fastener()],
            interfaces={no_sequence.id: no_sequence},
            facts={"parts": {"cmp-plate": {"measured_geometry": measurement}}},
        )
    )
    no_sequence_access = next(
        result
        for result in no_sequence_results
        if "required_tool_access_dia_mm" in result.measured
    )
    assert no_sequence_access.status == "not_evaluated"

    incomplete = deepcopy(measurement)
    incomplete["facts"]["wall_thickness_evidence_complete"] = False
    incomplete["facts"]["wall_thickness_scope"] = "incomplete_automatic_face_centers"
    incomplete_results = chk_screw_clearance(
        CheckContext(
            fasteners=[_fastener()],
            interfaces={interface.id: interface},
            facts={"parts": {"cmp-plate": {"measured_geometry": incomplete}}},
        )
    )
    assert all(result.status == "not_evaluated" for result in incomplete_results)

    insufficient = deepcopy(measurement)
    for record in insufficient["facts"]["wall_thickness_probes"]:
        if record.get("status") == "measured":
            record["thickness_mm"] = 0.1
    insufficient_results = chk_screw_clearance(
        CheckContext(
            fasteners=[_fastener()],
            interfaces={interface.id: interface},
            facts={"parts": {"cmp-plate": {"measured_geometry": insufficient}}},
        )
    )
    insufficient_pull = next(
        result for result in insufficient_results if "hole_dia_mm" in result.measured
    )
    assert insufficient_pull.status == "fail"


def test_explicit_points_use_shared_pattern_count_for_realization_and_edge(
    tmp_path,
) -> None:
    interface = _interface().model_copy(
        update={
            "spec": {
                "pattern": "points",
                "points": [[-5.0, 0.0], [5.0, 0.0]],
                "hole_dia_mm": 3.4,
                "clearance_fit": "normal",
                "diameter_tolerance_mm": 0.05,
                "z_mm": 0.0,
            }
        }
    )
    measurement = _measured_plate(tmp_path)
    spec = PartSpec(
        id="spec-points-plate",
        component="cmp-plate",
        description="explicit-points measured plate",
        must_satisfy_interfaces=[interface.id],
        parameters={"thickness_mm": 4.0},
        process="FDM",
    )
    context = CheckContext(
        spec=spec,
        interfaces={interface.id: interface},
        facts={"measured_geometry": measurement},
    )

    assert chk_interfaces_realized(context)[0].status == "pass"
    assert chk_edge_distance(context)[0].status == "pass"


def test_connector_realization_requires_a_clear_executed_probe(tmp_path) -> None:
    connector = Interface(
        id="ifc-connector",
        component="cmp-plate",
        kind="connector_keepout",
        frame="frm-plate",
        stable_key="plate/connector",
        spec={"width_mm": 10.6, "height_mm": 4.8},
    )
    spec = PartSpec(
        id="spec-connector-plate",
        component="cmp-plate",
        description="connector probe fixture",
        must_satisfy_interfaces=[connector.id],
        parameters={"thickness_mm": 4.0},
        process="FDM",
    )
    measurement = _measured_plate(tmp_path)

    absent = chk_interfaces_realized(
        CheckContext(
            spec=spec,
            interfaces={connector.id: connector},
            facts={"measured_geometry": measurement, "hole_probes": []},
        )
    )[0]
    assert absent.status == "not_evaluated"

    clear_probe = {
        "id": "ifc-connector-0",
        "kind": "cutout_open",
        "clear": True,
        "opening_clear": True,
        "within_wall_bounds": True,
        "surrounding_material_present": True,
        "artifact_sha256": measurement["facts"]["source_sha256"],
    }
    clear = chk_interfaces_realized(
        CheckContext(
            spec=spec,
            interfaces={connector.id: connector},
            facts={
                "measured_geometry": measurement,
                "hole_probes": [clear_probe],
            },
        )
    )[0]
    assert clear.status == "pass"
    assert clear.measured["artifact_sha256"] == measurement["facts"]["source_sha256"]

    obstructed = chk_interfaces_realized(
        CheckContext(
            spec=spec,
            interfaces={connector.id: connector},
            facts={
                "measured_geometry": measurement,
                "hole_probes": [{**clear_probe, "clear": False}],
            },
        )
    )[0]
    assert obstructed.status == "fail"
    assert obstructed.measured["failing"]

    for field in (
        "opening_clear",
        "within_wall_bounds",
        "surrounding_material_present",
    ):
        malformed = chk_interfaces_realized(
            CheckContext(
                spec=spec,
                interfaces={connector.id: connector},
                facts={
                    "measured_geometry": measurement,
                    "hole_probes": [{**clear_probe, field: False}],
                },
            )
        )[0]
        assert malformed.status == "fail"

    wrong_artifact = chk_interfaces_realized(
        CheckContext(
            spec=spec,
            interfaces={connector.id: connector},
            facts={
                "measured_geometry": measurement,
                "hole_probes": [{**clear_probe, "artifact_sha256": "0" * 64}],
            },
        )
    )[0]
    assert wrong_artifact.status == "fail"

    duplicate = chk_interfaces_realized(
        CheckContext(
            spec=spec,
            interfaces={connector.id: connector},
            facts={
                "measured_geometry": measurement,
                "hole_probes": [clear_probe, dict(clear_probe)],
            },
        )
    )[0]
    assert duplicate.status == "fail"

    prefix_collision = chk_interfaces_realized(
        CheckContext(
            spec=spec,
            interfaces={connector.id: connector},
            facts={
                "measured_geometry": measurement,
                "hole_probes": [
                    {**clear_probe, "id": "ifc-connector-extension-0"},
                ],
            },
        )
    )[0]
    assert prefix_collision.status == "not_evaluated"


def test_edge_distance_never_promotes_unmatched_actual_geometry(tmp_path) -> None:
    interface = _interface()
    measurement = _measured_plate(tmp_path)
    for index, probe in enumerate(measurement["facts"]["hole_probe_results"]):
        probe["matched"] = False
        probe["actual"] = {
            **probe["actual"],
            "center_mm": [14.0, float(index), 0.0],
        }
    spec = PartSpec(
        id="spec-plate",
        component="cmp-plate",
        description="measured plate",
        must_satisfy_interfaces=[interface.id],
        parameters={"thickness_mm": 4.0},
        process="FDM",
    )

    result = chk_edge_distance(
        CheckContext(
            spec=spec,
            interfaces={interface.id: interface},
            facts={"measured_geometry": measurement},
        )
    )[0]

    assert result.status == "not_evaluated"
    assert result.measured["measured_hole_count"] == 0
    assert result.measured["unmatched_probe_count"] == 2
    assert result.measured["violations"] == []


def test_selected_fastener_mismatch_fails_against_actual_step_bores(tmp_path) -> None:
    interface = _interface(diameter=4.5)
    context = CheckContext(
        fasteners=[_fastener("M4")],
        interfaces={interface.id: interface},
        facts={"measured_geometry": _measured_plate(tmp_path)},
    )

    result = chk_hole_dia(context)[0]

    assert result.status == "fail"
    assert result.measured["selected_hole_dia_mm"] == 4.5
    assert result.measured["failures"]


def test_real_counterbore_is_verified_against_selected_fastener_policy(tmp_path) -> None:
    interface = _interface().model_copy(
        update={
            "spec": {
                "hole_dia_mm": 3.4,
                "clearance_fit": "normal",
                "diameter_tolerance_mm": 0.05,
                "recess_style": "counterbore",
                "recess_depth_tolerance_mm": 0.05,
                "center_mm": [0.0, 0.0],
                "z_mm": 0.0,
            }
        }
    )
    part = (
        cq.Workplane("XY")
        .box(20.0, 20.0, 6.0)
        .faces(">Z")
        .workplane()
        .cboreHole(3.4, 6.0, 3.2)
    )
    step = tmp_path / "counterbore.step"
    cq.exporters.export(part, str(step))
    measurement = measure_step_file(
        step,
        hole_probes=[
            {
                "id": "ifc-measured-holes-0",
                "center_mm": [0.0, 0.0, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "diameter_mm": 3.4,
                "center_tolerance_mm": 0.01,
                "diameter_tolerance_mm": 0.01,
                "axial_tolerance_mm": 3.0,
            }
        ],
    )
    context = CheckContext(
        fasteners=[_fastener()],
        interfaces={interface.id: interface},
        facts={"measured_geometry": measurement},
    )

    result = chk_hole_dia(context)[0]

    assert result.status == "pass"
    assert result.measured["selected_recess"] == {
        "style": "counterbore",
        "diameter_mm": 6.0,
        "depth_mm": 3.2,
        "included_angle_degrees": None,
        "source_standard": "LATTICE-FASTENER-POLICY",
    }


def test_invalid_recess_tolerance_is_a_stable_failure() -> None:
    interface = _interface().model_copy(
        update={
            "spec": {
                "hole_dia_mm": 3.4,
                "clearance_fit": "normal",
                "recess_style": "counterbore",
                "recess_depth_tolerance_mm": "unknown",
            }
        }
    )
    context = CheckContext(
        fasteners=[_fastener()],
        interfaces={interface.id: interface},
    )

    result = chk_hole_dia(context)[0]

    assert result.status == "fail"
    assert result.measured["recess_depth_tolerance_mm"] == "unknown"


def test_unsupported_fastener_is_explicit_not_substituted() -> None:
    interface = _interface()
    context = CheckContext(
        fasteners=[_fastener("#99-999")],
        interfaces={interface.id: interface},
    )

    result = chk_hole_dia(context)[0]

    assert result.status == "unsupported"
    assert "unsupported thread" in result.message.lower()


def test_failed_measurement_is_execution_error_never_pass() -> None:
    interface = _interface()
    context = CheckContext(
        fasteners=[_fastener()],
        interfaces={interface.id: interface},
        facts={
            "measured_geometry": {
                "status": "error",
                "error_type": "StepMeasurementError",
                "error": "OpenCascade could not classify the bore",
            }
        },
    )

    assert chk_hole_dia(context)[0].status == "execution_error"
    assert chk_solid(context)[0].status == "execution_error"


def test_exact_box_and_prismatic_shell_wall_measurements_pass(tmp_path) -> None:
    spec = PartSpec(
        id="spec-wall",
        component="cmp-wall",
        description="wall evidence fixture",
        must_satisfy_interfaces=[],
        parameters={"wall_mm": 2.0},
        process="FDM",
    )
    box_path = tmp_path / "box.step"
    cq.exporters.export(cq.Workplane("XY").box(20.0, 10.0, 4.0), str(box_path))
    box_measurement = measure_step_file(box_path)
    assert box_measurement["status"] == "ok"
    box_result = chk_wall_thickness(
        CheckContext(spec=spec, facts={"measured_geometry": box_measurement})
    )[0]
    assert box_result.status == "pass"
    assert box_result.measured["minimum_wall_thickness_mm"] == 4.0

    outer = cq.Workplane("XY").box(30.0, 30.0, 20.0)
    inner = cq.Workplane("XY").box(26.0, 26.0, 18.0).translate((0.0, 0.0, 2.0))
    shell_path = tmp_path / "shell.step"
    cq.exporters.export(outer.cut(inner), str(shell_path))
    shell_measurement = measure_step_file(shell_path)
    assert shell_measurement["status"] == "ok"
    shell_result = chk_wall_thickness(
        CheckContext(spec=spec, facts={"measured_geometry": shell_measurement})
    )[0]
    assert shell_result.status == "pass"
    assert shell_result.measured["global_coverage_complete"] is True
    assert shell_result.measured["minimum_wall_thickness_mm"] == pytest.approx(2.0)


def test_complete_critical_zone_does_not_claim_global_wall_coverage(tmp_path) -> None:
    spec = PartSpec(
        id="spec-critical-wall",
        component="cmp-critical-wall",
        description="critical-zone wall evidence fixture",
        must_satisfy_interfaces=[],
        parameters={"wall_mm": 2.0},
        process="FDM",
    )
    outer = cq.Workplane("XY").box(30.0, 30.0, 20.0)
    inner = cq.Workplane("XY").box(26.0, 26.0, 18.0).translate((0.0, 0.0, 2.0))
    step_path = tmp_path / "critical-zone-shell.step"
    cq.exporters.export(outer.cut(inner), str(step_path))
    measurement = measure_step_file(
        step_path,
        wall_probes=[
            {
                "id": "connector-wall",
                "point_mm": [15.0, 0.0, 0.0],
                "normal": [1.0, 0.0, 0.0],
                "max_distance_mm": 5.0,
                "critical_zone_id": "connector-cutout-zone",
                "sample_spacing_mm": 0.5,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            }
        ],
    )
    assert measurement["status"] == "ok"

    result = chk_wall_thickness(
        CheckContext(spec=spec, facts={"measured_geometry": measurement})
    )[0]

    assert result.status == "not_evaluated"
    assert result.measured["coverage_complete"] is True
    assert result.measured["global_coverage_complete"] is False
    assert result.measured["scope"] == "configured_critical_zones"


def test_complete_wall_evidence_with_empty_summaries_does_not_crash(tmp_path) -> None:
    spec = PartSpec(
        id="spec-wall-empty-summary",
        component="cmp-wall",
        description="wall evidence fixture",
        must_satisfy_interfaces=[],
        parameters={"wall_mm": 2.0},
        process="FDM",
    )
    step_path = tmp_path / "box-empty-summary.step"
    cq.exporters.export(cq.Workplane("XY").box(20.0, 10.0, 4.0), str(step_path))
    measurement = measure_step_file(step_path)
    assert measurement["status"] == "ok"
    measurement["facts"]["wall_thickness_solid_summaries"] = []

    result = chk_wall_thickness(
        CheckContext(spec=spec, facts={"measured_geometry": measurement})
    )[0]

    assert result.status == "pass"
    assert result.measured["uncertainty_mm"] == 0.0
