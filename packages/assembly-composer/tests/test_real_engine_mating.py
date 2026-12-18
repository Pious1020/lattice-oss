from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from assembly_graph import (
    AssemblyPart,
    VerdictStatus,
    measure_cylindrical_feature,
    verify_cylindrical_fit,
    verify_mating_set_binding,
    verify_mating_set_for_motion,
)
from cad_runner import (
    run_generated_part_source,
    verify_generated_step_artifact,
    verify_generated_step_artifact_with_declared_structure,
)
from recipe_library import (
    parameterize_connecting_rod,
    parameterize_crankshaft_throw,
    parameterize_cylinder_liner,
    parameterize_piston,
    parameterize_wrist_pin,
)

from assembly_composer import (
    CONNECTING_ROD,
    CRANKSHAFT_THROW,
    CYLINDER_LINER,
    EnginePartArtifact,
    EngineVerificationOutcome,
    EngineVerificationRequest,
    PISTON,
    WRIST_PIN,
    compose_verified_mating_set,
    default_reciprocating_engine_mating_plan,
    engine_feature_selectors,
)


_BASE_PARAMETERS: Mapping[str, Mapping[str, Any]] = {
    PISTON: {
        "crown_thickness_mm": 2.0,
        "dome_height_mm": 8.0,
        "overall_height_mm": 70.0,
        "ring_groove_count": 3,
        "ring_groove_depth_mm": 4.0,
        "ring_groove_spacing_mm": 3.0,
        "ring_groove_width_mm": 2.0,
        "skirt_wall_thickness_mm": 9.0,
        "wrist_pin_axis_height_mm": 24.0,
    },
    CONNECTING_ROD: {
        "big_end_outer_diameter_mm": 68.0,
        "centre_to_centre_mm": 150.0,
        "edge_flange_width_mm": 4.0,
        "end_thickness_mm": 24.0,
        "minimum_boss_wall_mm": 6.0,
        "minimum_web_thickness_mm": 5.0,
        "shank_big_end_width_mm": 32.0,
        "shank_small_end_width_mm": 18.0,
        "small_end_outer_diameter_mm": 34.2,
        "web_thickness_mm": 6.0,
    },
    WRIST_PIN: {
        "inner_diameter_mm": 16.0,
        "length_mm": 60.0,
        "minimum_wall_thickness_mm": 2.0,
    },
}
_ALL_BASE_PARAMETERS: Mapping[str, Mapping[str, Any]] = {
    **_BASE_PARAMETERS,
    CRANKSHAFT_THROW: {
        "counterweight_diameter_mm": 70.0,
        "counterweight_offset_mm": 15.0,
        "main_journal_diameter_mm": 50.0,
        "main_journal_length_mm": 20.0,
        "minimum_web_radial_wall_mm": 5.0,
        "rod_journal_length_mm": 28.0,
        "throw_offset_mm": 20.0,
        "web_thickness_mm": 12.0,
    },
    CYLINDER_LINER: {
        "flange_outer_diameter_mm": 100.0,
        "flange_thickness_mm": 6.0,
        "length_mm": 150.0,
        "minimum_deck_land_mm": 5.0,
        "minimum_wall_thickness_mm": 4.0,
        "wall_thickness_mm": 5.0,
    },
}


def _build_part(selected: Any, output: Path, component_id: str) -> AssemblyPart:
    built = run_generated_part_source(
        selected.source,
        selected.runner_parameters(),
        output,
        name=component_id,
        timeout_s=90,
    )
    assert built.ok, (built.status, built.error_type, built.error)
    step_path = (output / f"{component_id}.step").resolve()
    payload = step_path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    declared_structure = selected.record.declared_output_structure
    if declared_structure is None:
        verified = verify_generated_step_artifact(
            step_path,
            expected_sha256=digest,
            expected_size_bytes=len(payload),
            canonical_stl_path=output / f"{component_id}-canonical.stl",
        )
    else:
        verified = verify_generated_step_artifact_with_declared_structure(
            step_path,
            expected_sha256=digest,
            expected_size_bytes=len(payload),
            expected_solid_count=declared_structure["expected_solid_count"],
            canonical_stl_path=output / f"{component_id}-canonical.stl",
        )
    assert verified.ok, (verified.status, verified.error_type, verified.error)
    return AssemblyPart(
        component_id,
        digest,
        artifact_path=str(step_path),
    )


@pytest.fixture(scope="module")
def produced_mating_parts(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("real-engine-mating")
    plan = default_reciprocating_engine_mating_plan()
    derived = plan.derive_recipe_parameters(_ALL_BASE_PARAMETERS)
    selected = {
        PISTON: parameterize_piston(derived[PISTON]),
        CONNECTING_ROD: parameterize_connecting_rod(derived[CONNECTING_ROD]),
        WRIST_PIN: parameterize_wrist_pin(derived[WRIST_PIN]),
        CRANKSHAFT_THROW: parameterize_crankshaft_throw(derived[CRANKSHAFT_THROW]),
        CYLINDER_LINER: parameterize_cylinder_liner(derived[CYLINDER_LINER]),
    }
    parts = {
        component_id: _build_part(item, root / component_id, component_id)
        for component_id, item in selected.items()
    }
    selectors = engine_feature_selectors()
    evidence = {
        "pin": measure_cylindrical_feature(
            parts[WRIST_PIN], selectors["wrist_pin.outer_diameter"]
        ),
        "piston": measure_cylindrical_feature(
            parts[PISTON], selectors["piston.wrist_pin_bore"]
        ),
        "rod_small": measure_cylindrical_feature(
            parts[CONNECTING_ROD], selectors["connecting_rod.small_end_bore"]
        ),
        "rod_big": measure_cylindrical_feature(
            parts[CONNECTING_ROD], selectors["connecting_rod.big_end_bore"]
        ),
        "crank": measure_cylindrical_feature(
            parts[CRANKSHAFT_THROW], selectors["crankshaft_throw.rod_journal"]
        ),
        "crank_main": measure_cylindrical_feature(
            parts[CRANKSHAFT_THROW], selectors["crankshaft_throw.main_journal"]
        ),
        "piston_outer": measure_cylindrical_feature(
            parts[PISTON], selectors["piston.outer_diameter"]
        ),
        "cylinder": measure_cylindrical_feature(
            parts[CYLINDER_LINER], selectors["cylinder_liner.cylinder_bore"]
        ),
    }
    return plan, derived, parts, evidence


def test_complete_plan_parameterizes_all_five_quarantined_generators() -> None:
    plan = default_reciprocating_engine_mating_plan()
    derived = plan.derive_recipe_parameters(_ALL_BASE_PARAMETERS)
    selected = (
        parameterize_piston(derived[PISTON]),
        parameterize_connecting_rod(derived[CONNECTING_ROD]),
        parameterize_wrist_pin(derived[WRIST_PIN]),
        parameterize_crankshaft_throw(derived[CRANKSHAFT_THROW]),
        parameterize_cylinder_liner(derived[CYLINDER_LINER]),
    )

    assert {requirement.id for requirement in plan.requirements} == {
        "pin-to-piston-boss",
        "pin-to-rod-small-end",
        "piston-to-cylinder-bore",
        "rod-big-end-to-crank-journal",
    }
    assert all(item.record.admission_status == "quarantined" for item in selected)
    assert all(item.record.validation_history == () for item in selected)


def test_pin_piston_and_rod_derive_one_host_fact_and_verify_from_real_solids(
    produced_mating_parts,
) -> None:
    plan, derived, parts, evidence = produced_mating_parts
    piston_requirement = plan.requirement("pin-to-piston-boss")
    rod_requirement = plan.requirement("pin-to-rod-small-end")
    expected_hashes = {
        component_id: part.artifact_sha256 for component_id, part in parts.items()
    }

    piston_fit = verify_cylindrical_fit(
        piston_requirement,
        evidence["piston"],
        evidence["pin"],
        expected_artifact_sha256=expected_hashes,
    )
    rod_fit = verify_cylindrical_fit(
        rod_requirement,
        evidence["rod_small"],
        evidence["pin"],
        expected_artifact_sha256=expected_hashes,
    )

    assert derived[WRIST_PIN]["outer_diameter_mm"] == pytest.approx(21.9865)
    assert derived[PISTON]["wrist_pin_bore_diameter_mm"] == pytest.approx(22.0105)
    assert derived[CONNECTING_ROD]["small_end_bore_diameter_mm"] == pytest.approx(22.0105)
    assert evidence["pin"].diameter_mm == pytest.approx(21.9865, abs=1e-5)
    assert evidence["piston"].diameter_mm == pytest.approx(22.0105, abs=1e-5)
    assert evidence["rod_small"].diameter_mm == pytest.approx(22.0105, abs=1e-5)
    assert piston_fit.status is VerdictStatus.VERIFIED_CORRECT
    assert rod_fit.status is VerdictStatus.VERIFIED_CORRECT
    assert piston_fit.observed["measured_clearance_mm"] == pytest.approx(0.024)
    assert rod_fit.observed["measured_clearance_mm"] == pytest.approx(0.024)
    assert piston_fit.observed["hole_artifact_sha256"] == parts[PISTON].artifact_sha256
    assert rod_fit.observed["hole_artifact_sha256"] == parts[CONNECTING_ROD].artifact_sha256
    assert piston_fit.observed["shaft_artifact_sha256"] == parts[WRIST_PIN].artifact_sha256


def test_all_four_running_interfaces_verify_from_the_five_real_generators(
    produced_mating_parts,
) -> None:
    plan, _derived, parts, evidence = produced_mating_parts
    evidence_by_interface = {
        "pin-to-piston-boss": (evidence["piston"], evidence["pin"]),
        "pin-to-rod-small-end": (evidence["rod_small"], evidence["pin"]),
        "rod-big-end-to-crank-journal": (evidence["rod_big"], evidence["crank"]),
        "piston-to-cylinder-bore": (evidence["cylinder"], evidence["piston_outer"]),
    }
    expected_hashes = {
        component_id: part.artifact_sha256 for component_id, part in parts.items()
    }

    verdicts = {
        interface_id: verify_cylindrical_fit(
            plan.requirement(interface_id),
            hole,
            shaft,
            expected_artifact_sha256=expected_hashes,
        )
        for interface_id, (hole, shaft) in evidence_by_interface.items()
    }

    assert all(
        verdict.status is VerdictStatus.VERIFIED_CORRECT
        for verdict in verdicts.values()
    ), {
        interface_id: (verdict.status.value, verdict.reason, dict(verdict.observed))
        for interface_id, verdict in verdicts.items()
    }
    assert all(
        verdict.observed["measured_clearance_mm"] > 0.0
        for verdict in verdicts.values()
    )


def test_verified_mating_set_binds_measured_placement_and_fails_closed_for_ground(
    produced_mating_parts,
) -> None:
    plan, _derived, parts, evidence = produced_mating_parts
    features = tuple(evidence.values())
    manifest = compose_verified_mating_set(plan, parts, features)
    repeated = compose_verified_mating_set(plan, parts, features)
    expected_hashes = {
        component_id: part.artifact_sha256 for component_id, part in parts.items()
    }
    placement = {
        relation.id: {quantity.id: quantity.value for quantity in relation.quantities}
        for relation in manifest.placement_relations
    }

    assert manifest.canonical_sha256 == repeated.canonical_sha256
    assert placement["connecting-rod-centre-distance"]["centre_distance_mm"] == pytest.approx(150.0)
    assert placement["crank-throw"]["throw_mm"] == pytest.approx(20.0)
    assert placement["piston-pin-axis-height"]["pin_axis_height_mm"] == pytest.approx(24.0)
    assert placement["piston-liner-common-axis"]["axis_offset_mm"] == pytest.approx(0.0, abs=1e-6)
    assert all(feature.axial_intervals_mm for feature in manifest.measured_features)
    assert len(manifest.fit_verdicts) == 4
    assert all(verdict.status is VerdictStatus.VERIFIED_CORRECT for verdict in manifest.fit_verdicts)
    assert manifest.ground_relation.evidence_kind.value == "declared"
    assert manifest.ground_relation.status is VerdictStatus.NOT_VERIFIABLE
    assert manifest.deck_relation.evidence_kind.value == "declared"
    assert manifest.deck_relation.status is VerdictStatus.NOT_VERIFIABLE
    assert manifest.mobility_contract.expected_functional_dof == 1
    assert manifest.mobility_contract.passive_dofs[0].id == "floating-wrist-pin-spin"
    assert "functional_dof" in manifest.mobility_contract.accounting_rule

    binding = verify_mating_set_binding(
        manifest,
        expected_artifact_sha256=expected_hashes,
    )
    serialized_binding = verify_mating_set_binding(
        manifest.to_dict(),
        expected_artifact_sha256=expected_hashes,
    )
    absent = verify_mating_set_binding(
        None,
        expected_artifact_sha256=expected_hashes,
    )
    stale = verify_mating_set_binding(
        manifest,
        expected_artifact_sha256={**expected_hashes, PISTON: "0" * 64},
    )
    motion = verify_mating_set_for_motion(
        manifest,
        expected_artifact_sha256=expected_hashes,
    )

    assert binding.status is VerdictStatus.VERIFIED_CORRECT
    assert serialized_binding.status is VerdictStatus.VERIFIED_CORRECT
    assert absent.status is VerdictStatus.NOT_VERIFIABLE
    assert stale.status is VerdictStatus.NOT_VERIFIABLE
    assert motion.status is VerdictStatus.NOT_VERIFIABLE
    assert motion.evidence_scope.value == "declared_placement"
    assert "declared" in motion.reason and "measured" in motion.reason

    request_parts = tuple(
        EnginePartArtifact(
            role=component_id,
            component_id=component_id,
            step_path=Path(part.artifact_path),
            artifact_sha256=part.artifact_sha256,
        )
        for component_id, part in sorted(parts.items())
    )
    request = EngineVerificationRequest(
        assembly_id="engine",
        parts=request_parts,
        valve_train_present=False,
        crankcase_present=False,
    )
    collision = EngineVerificationOutcome(
        mating_status="verified_correct",
        mating_reason="four measured fits pass",
        mobility_status="verified_correct",
        mobility_reason="one functional DOF after passive-spin quotient",
        motion_status="verified_wrong",
        motion_reason="collision at 95 degrees",
        functional_dof=1,
        mating_set=manifest,
        mating_set_sha256=manifest.canonical_sha256,
        motion_obstruction_roles=("cylinder_liner",),
    ).release_ledger(request)
    extra_functional_dof = EngineVerificationOutcome(
        mating_status="verified_correct",
        mating_reason="four measured fits pass",
        mobility_status="verified_correct",
        mobility_reason="reported mobility",
        motion_status="verified_correct",
        motion_reason="full cycle clear",
        functional_dof=2,
        mating_set=manifest,
        mating_set_sha256=manifest.canonical_sha256,
        motion_obstruction_roles=("cylinder_liner",),
    ).release_ledger(request)
    declared_placement = EngineVerificationOutcome(
        mating_status="verified_correct",
        mating_reason="four measured fits pass",
        mobility_status="verified_correct",
        mobility_reason="one functional DOF",
        motion_status="verified_correct",
        motion_reason="full cycle clear",
        functional_dof=1,
        mating_set=manifest,
        mating_set_sha256=manifest.canonical_sha256,
        motion_obstruction_roles=("cylinder_liner",),
    ).release_ledger(
        EngineVerificationRequest(
            assembly_id="engine",
            parts=request_parts,
            valve_train_present=False,
            crankcase_present=False,
            minimum_deck_clearance_mm=1.0,
        )
    )
    crankcase_omitted = EngineVerificationOutcome(
        mating_status="verified_correct",
        mating_reason="four measured fits pass",
        mobility_status="verified_correct",
        mobility_reason="one functional DOF",
        motion_status="verified_correct",
        motion_reason="full cycle clear",
        functional_dof=1,
        mating_set=manifest,
        mating_set_sha256=manifest.canonical_sha256,
        motion_obstruction_roles=("cylinder_liner",),
    ).release_ledger(
        EngineVerificationRequest(
            assembly_id="engine",
            parts=request_parts,
            valve_train_present=False,
            crankcase_present=True,
        )
    )

    assert collision.status is VerdictStatus.VERIFIED_WRONG
    assert collision.passed is False
    assert extra_functional_dof.status is VerdictStatus.VERIFIED_WRONG
    assert "required exactly 1" in extra_functional_dof.required_checks[2].reason
    assert declared_placement.status is VerdictStatus.NOT_VERIFIABLE
    assert "declared" in declared_placement.required_checks[3].reason
    assert crankcase_omitted.status is VerdictStatus.NOT_VERIFIABLE
    assert "crankcase" in crankcase_omitted.required_checks[3].reason


def test_interface_parameters_cannot_be_independently_supplied() -> None:
    plan = default_reciprocating_engine_mating_plan()
    independently_declared = {
        **_BASE_PARAMETERS,
        WRIST_PIN: {
            **_BASE_PARAMETERS[WRIST_PIN],
            "outer_diameter_mm": 22.0,
        },
    }

    with pytest.raises(ValueError, match="independently supplied host-owned interface"):
        plan.derive_recipe_parameters(independently_declared)


def test_real_generated_nominal_equal_pin_and_bore_are_not_a_running_fit(
    tmp_path: Path,
) -> None:
    plan = default_reciprocating_engine_mating_plan()
    requirement = plan.requirement("pin-to-piston-boss")
    nominal = {
        PISTON: {**_BASE_PARAMETERS[PISTON], "outer_diameter_mm": 86.0, "wrist_pin_bore_diameter_mm": 22.0},
        WRIST_PIN: {**_BASE_PARAMETERS[WRIST_PIN], "outer_diameter_mm": 22.0},
    }
    selected_piston = parameterize_piston(nominal[PISTON])
    selected_pin = parameterize_wrist_pin(nominal[WRIST_PIN])
    parts = {
        PISTON: _build_part(selected_piston, tmp_path / PISTON, PISTON),
        WRIST_PIN: _build_part(selected_pin, tmp_path / WRIST_PIN, WRIST_PIN),
    }
    selectors = engine_feature_selectors()
    piston = measure_cylindrical_feature(
        parts[PISTON], selectors["piston.wrist_pin_bore"]
    )
    pin = measure_cylindrical_feature(
        parts[WRIST_PIN], selectors["wrist_pin.outer_diameter"]
    )

    verdict = verify_cylindrical_fit(
        requirement,
        piston,
        pin,
        expected_artifact_sha256={
            component_id: part.artifact_sha256 for component_id, part in parts.items()
        },
    )

    assert piston.diameter_mm == pytest.approx(22.0, abs=1e-5)
    assert pin.diameter_mm == pytest.approx(22.0, abs=1e-5)
    assert verdict.status is VerdictStatus.VERIFIED_WRONG
    assert verdict.observed["measured_clearance_mm"] == pytest.approx(0.0, abs=1e-5)
    assert "nominal equality seizes" in verdict.reason
