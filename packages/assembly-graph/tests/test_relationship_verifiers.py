from __future__ import annotations

import hashlib
import math
from dataclasses import replace

import cadquery as cq
import pytest

from assembly_graph.kinematics import (
    AssemblyKinematics,
    ComponentDefinition,
    JointDefinition,
    JointInterface,
)
from assembly_graph.provenance import (
    EvidenceProvenance,
    EvidenceScope,
    InstanceBinding,
    drive_pose_state_sha256,
    instance_source_sha256,
    pose_state_sha256,
)
from assembly_graph.transform import Pose
from assembly_graph.verdicts import VerdictStatus
from assembly_graph.verification import (
    measure_component_mass_properties,
    measure_rotational_phase,
    verify_kinematic_loop_closure,
    verify_mass_properties,
    verify_rotational_phase,
)


def _provenance(
    instance_ids: tuple[str, ...],
    scope: EvidenceScope,
    label: str,
    pose_sha256: str,
) -> EvidenceProvenance:
    digest = hashlib.sha256(label.encode()).hexdigest()
    artifact_bound = scope in {
        EvidenceScope.IMPORTED_ARTIFACT,
        EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
    }
    return EvidenceProvenance(
        assembly_revision_id=f"revision-{label}",
        instances=tuple(
            InstanceBinding(
                instance_id,
                digest if artifact_bound else None,
                body_id=f"body-{instance_id}" if artifact_bound else None,
            )
            for instance_id in instance_ids
        ),
        pose_state_sha256=pose_sha256,
        source_sha256=digest,
        scope=scope,
    )


def _rigid_loop(*, closure_offset_mm: float) -> AssemblyKinematics:
    return AssemblyKinematics(
        [ComponentDefinition("base"), ComponentDefinition("link")],
        [
            JointDefinition("place", "base", "link", "rigid"),
            JointDefinition(
                "close",
                "base",
                "link",
                "rigid",
                parent_interface="closure-origin",
            ),
        ],
        interfaces=[
            JointInterface(
                "closure-origin",
                "base",
                pose=Pose(t=(closure_offset_mm, 0.0, 0.0)),
            )
        ],
    )


def test_loop_closure_verifier_accepts_closed_geometry_and_rejects_seeded_offset() -> None:
    correct_result = _rigid_loop(closure_offset_mm=0.0).solve(strict=False)
    defect_result = _rigid_loop(closure_offset_mm=0.25).solve(strict=False)

    correct = verify_kinematic_loop_closure("loop", correct_result)
    defect = verify_kinematic_loop_closure("loop", defect_result)

    assert len(correct_result.loop_closure_checks) == 1
    assert correct.status is VerdictStatus.VERIFIED_CORRECT
    assert defect.status is VerdictStatus.VERIFIED_WRONG
    assert defect.observed["maximum_translation_error_mm"] == 0.25


def _slider_crank_result(*, modeled_rod_length_mm: float):
    crank_radius = 10.0
    actual_rod_length = 40.0
    crank_angle_deg = 60.0
    crank_angle = math.radians(crank_angle_deg)
    piston_x = crank_radius * math.cos(crank_angle) + math.sqrt(
        actual_rod_length**2 - (crank_radius * math.sin(crank_angle)) ** 2
    )
    rod_angle_deg = math.degrees(
        math.atan2(
            -crank_radius * math.sin(crank_angle),
            piston_x - crank_radius * math.cos(crank_angle),
        )
    )
    assembly = AssemblyKinematics(
        [
            ComponentDefinition("block"),
            ComponentDefinition("crank"),
            ComponentDefinition("rod"),
            ComponentDefinition("piston"),
        ],
        [
            JointDefinition(
                "a-crank",
                "block",
                "crank",
                "revolute",
                parent_interface="main-bearing",
                child_interface="crank-center",
                initial_position=crank_angle_deg,
            ),
            JointDefinition(
                "b-crank-pin",
                "crank",
                "rod",
                "revolute",
                parent_interface="crank-pin",
                child_interface="rod-big-end",
                initial_position=rod_angle_deg - crank_angle_deg,
            ),
            JointDefinition(
                "c-wrist-pin",
                "rod",
                "piston",
                "revolute",
                parent_interface="rod-small-end",
                child_interface="piston-pin",
                initial_position=-rod_angle_deg,
            ),
            JointDefinition(
                "z-bore-slider",
                "block",
                "piston",
                "prismatic",
                parent_interface="bore-axis",
                child_interface="piston-axis",
                axis=(1.0, 0.0, 0.0),
                initial_position=piston_x,
            ),
        ],
        interfaces=[
            JointInterface("main-bearing", "block"),
            JointInterface("crank-center", "crank"),
            JointInterface("crank-pin", "crank", pose=Pose(t=(crank_radius, 0.0, 0.0))),
            JointInterface("rod-big-end", "rod"),
            JointInterface(
                "rod-small-end",
                "rod",
                pose=Pose(t=(modeled_rod_length_mm, 0.0, 0.0)),
            ),
            JointInterface("piston-pin", "piston"),
            JointInterface("bore-axis", "block"),
            JointInterface("piston-axis", "piston"),
        ],
    )
    return assembly.solve(strict=False)


def test_slider_crank_loop_closure_rejects_seeded_short_connecting_rod() -> None:
    correct = verify_kinematic_loop_closure(
        "slider-crank-loop", _slider_crank_result(modeled_rod_length_mm=40.0)
    )
    defect = verify_kinematic_loop_closure(
        "slider-crank-loop", _slider_crank_result(modeled_rod_length_mm=39.0)
    )

    assert correct.status is VerdictStatus.VERIFIED_CORRECT
    assert defect.status is VerdictStatus.VERIFIED_WRONG
    assert defect.observed["maximum_translation_error_mm"] == pytest.approx(1.0)


def test_loop_closure_without_a_cycle_is_not_verifiable() -> None:
    tree = AssemblyKinematics(
        [ComponentDefinition("base"), ComponentDefinition("link")],
        [JointDefinition("only-edge", "base", "link", "rigid")],
    )

    verdict = verify_kinematic_loop_closure("tree", tree.solve(strict=False))

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert verdict.witnessed is False


def _phase_drive(*, follower_moves_with_driver: bool, steps: int = 73):
    follower_parent = "driver" if follower_moves_with_driver else "base"
    assembly = AssemblyKinematics(
        [
            ComponentDefinition("base"),
            ComponentDefinition("driver"),
            ComponentDefinition("follower"),
        ],
        [
            JointDefinition("drive", "base", "driver", "revolute"),
            JointDefinition("follower-mount", follower_parent, "follower", "rigid"),
        ],
    )
    return assembly.drive_joint("drive", 0.0, 360.0, steps=steps)


def test_phase_verifier_catches_seeded_uncoupled_follower_from_real_drives() -> None:
    correct_drive = _phase_drive(follower_moves_with_driver=True)
    defect_drive = _phase_drive(follower_moves_with_driver=False)
    correct_provenance = _provenance(
        ("driver", "follower"),
        EvidenceScope.KINEMATIC_MODEL,
        "phase-coupled",
        drive_pose_state_sha256(correct_drive.samples),
    )
    defect_provenance = _provenance(
        ("driver", "follower"),
        EvidenceScope.KINEMATIC_MODEL,
        "phase-uncoupled",
        drive_pose_state_sha256(defect_drive.samples),
    )
    correct_evidence = measure_rotational_phase(
        correct_drive,
        "driver",
        "follower",
        provenance=correct_provenance,
    )
    defect_evidence = measure_rotational_phase(
        defect_drive,
        "driver",
        "follower",
        provenance=defect_provenance,
    )

    correct = verify_rotational_phase(
        "timing",
        "driver",
        "follower",
        1.0,
        0.0,
        correct_evidence,
        expected_provenance=correct_provenance,
        required_driver_span_deg=360.0,
    )
    defect = verify_rotational_phase(
        "timing",
        "driver",
        "follower",
        1.0,
        0.0,
        defect_evidence,
        expected_provenance=defect_provenance,
        required_driver_span_deg=360.0,
    )

    assert correct.status is VerdictStatus.VERIFIED_CORRECT
    assert defect.status is VerdictStatus.VERIFIED_WRONG
    assert defect.observed["maximum_phase_error_deg"] > 90.0


def test_phase_verifier_refuses_inadequate_cycle_coverage() -> None:
    drive = _phase_drive(follower_moves_with_driver=True, steps=2)
    provenance = _provenance(
        ("driver", "follower"),
        EvidenceScope.KINEMATIC_MODEL,
        "phase-coarse",
        drive_pose_state_sha256(drive.samples),
    )
    evidence = measure_rotational_phase(
        drive,
        "driver",
        "follower",
        provenance=provenance,
    )

    verdict = verify_rotational_phase(
        "timing",
        "driver",
        "follower",
        1.0,
        0.0,
        evidence,
        expected_provenance=provenance,
        required_driver_span_deg=360.0,
    )

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert verdict.witnessed is False


def test_phase_verifier_rejects_stale_assembly_provenance() -> None:
    drive = _phase_drive(follower_moves_with_driver=True)
    pose_sha256 = drive_pose_state_sha256(drive.samples)
    measured_provenance = _provenance(
        ("driver", "follower"),
        EvidenceScope.KINEMATIC_MODEL,
        "phase-old-revision",
        pose_sha256,
    )
    current_provenance = _provenance(
        ("driver", "follower"),
        EvidenceScope.KINEMATIC_MODEL,
        "phase-current-revision",
        pose_sha256,
    )
    evidence = measure_rotational_phase(
        drive,
        "driver",
        "follower",
        provenance=measured_provenance,
    )

    verdict = verify_rotational_phase(
        "timing",
        "driver",
        "follower",
        1.0,
        0.0,
        evidence,
        expected_provenance=current_provenance,
        required_driver_span_deg=360.0,
    )

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "does not match the current assembly state" in verdict.reason


def _mass_evidence(second_x_mm: float):
    cube = cq.Workplane("XY").box(10.0, 10.0, 10.0).val()
    density = 1e-6
    revision = f"mass-layout-{second_x_mm:g}"
    artifact_sha256 = hashlib.sha256(b"shared-counterweight-cube").hexdigest()

    def provenance(component_id: str, x_mm: float) -> EvidenceProvenance:
        instances = (
            InstanceBinding(
                component_id,
                artifact_sha256,
                body_id="counterweight-body",
            ),
        )
        return EvidenceProvenance(
            assembly_revision_id=revision,
            instances=instances,
            pose_state_sha256=pose_state_sha256(
                {component_id: Pose(t=(x_mm, 0.0, 0.0))}
            ),
            source_sha256=instance_source_sha256(instances),
            scope=EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
        )

    provenance_a = provenance("counterweight-a", -10.0)
    provenance_b = provenance("counterweight-b", second_x_mm)
    evidence = (
        measure_component_mass_properties(
            "counterweight-a",
            cube,
            Pose(t=(-10.0, 0.0, 0.0)),
            density_kg_per_mm3=density,
            provenance=provenance_a,
        ),
        measure_component_mass_properties(
            "counterweight-b",
            cube,
            Pose(t=(second_x_mm, 0.0, 0.0)),
            density_kg_per_mm3=density,
            provenance=provenance_b,
        ),
    )
    return evidence, {
        "counterweight-a": provenance_a,
        "counterweight-b": provenance_b,
    }


def test_mass_cg_and_balance_verifier_catches_seeded_counterweight_offset() -> None:
    requirements = {
        "maximum_mass_kg": 0.003,
        "center_of_mass_bounds_mm": ((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)),
        "balance_axis": ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        "maximum_static_unbalance_kg_mm": 0.001,
    }
    correct_evidence, correct_provenance = _mass_evidence(10.0)
    defect_evidence, defect_provenance = _mass_evidence(20.0)
    correct = verify_mass_properties(
        "rotor-balance",
        ("counterweight-a", "counterweight-b"),
        correct_evidence,
        expected_provenance=correct_provenance,
        **requirements,
    )
    defect = verify_mass_properties(
        "rotor-balance",
        ("counterweight-a", "counterweight-b"),
        defect_evidence,
        expected_provenance=defect_provenance,
        **requirements,
    )

    assert correct.status is VerdictStatus.VERIFIED_CORRECT
    assert {
        item.provenance.instances[0].artifact_sha256 for item in correct_evidence
    } == {hashlib.sha256(b"shared-counterweight-cube").hexdigest()}
    assert {
        item.provenance.instances[0].instance_id for item in correct_evidence
    } == {"counterweight-a", "counterweight-b"}
    assert defect.status is VerdictStatus.VERIFIED_WRONG
    assert defect.location_mm == pytest.approx((5.0, 0.0, 0.0))
    assert defect.observed["static_unbalance_kg_mm"] == pytest.approx(0.01)
    assert defect.method_class == "exact_solid_volume_with_declared_density"


def test_mass_verifier_refuses_partial_component_evidence() -> None:
    evidence, provenance = _mass_evidence(10.0)
    verdict = verify_mass_properties(
        "robot-mass",
        ("counterweight-a", "counterweight-b"),
        evidence[:1],
        expected_provenance=provenance,
        maximum_mass_kg=1.0,
    )

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert verdict.witnessed is False


def test_mass_verifier_rejects_one_instance_relabelled_as_two_components() -> None:
    evidence, provenance = _mass_evidence(10.0)
    aliased = (
        evidence[0],
        replace(evidence[0], component_id="counterweight-b"),
    )

    verdict = verify_mass_properties(
        "rotor-balance",
        ("counterweight-a", "counterweight-b"),
        aliased,
        expected_provenance=provenance,
        maximum_mass_kg=1.0,
    )

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "does not cover the required physical instances" in verdict.reason


def test_mass_verifier_rejects_stale_instance_pose_binding() -> None:
    evidence, _ = _mass_evidence(10.0)
    _, current_provenance = _mass_evidence(20.0)

    verdict = verify_mass_properties(
        "rotor-balance",
        ("counterweight-a", "counterweight-b"),
        evidence,
        expected_provenance=current_provenance,
        maximum_mass_kg=1.0,
    )

    assert verdict.status is VerdictStatus.NOT_VERIFIABLE
    assert "does not match the current assembly state" in verdict.reason
