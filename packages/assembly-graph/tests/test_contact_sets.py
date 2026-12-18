from __future__ import annotations

import pytest

from assembly_graph.contact import (
    AABB,
    CollisionShape,
    ContactDetector,
    ContactSet,
    Sphere,
    detect_contact,
    first_contact_during_drive,
)
from assembly_graph.kinematics import (
    AssemblyKinematics,
    ComponentDefinition,
    JointDefinition,
    JointLimits,
)
from assembly_graph.provenance import EvidenceScope
from assembly_graph.transform import Pose


UNIT_BOX = AABB((-0.5, -0.5, -0.5), (0.5, 0.5, 0.5))


def test_static_aabb_contact_reports_clearance_penetration_and_witnesses() -> None:
    left = CollisionShape("left", UNIT_BOX)
    right = CollisionShape("right", UNIT_BOX)

    separated = detect_contact(
        left,
        right,
        {"left": Pose(), "right": Pose(t=(3.0, 0.0, 0.0))},
    )
    assert separated.status == "separated"
    assert separated.clearance_mm == pytest.approx(2.0)
    assert separated.penetration_mm == 0.0
    assert separated.witness_a[0] == pytest.approx(0.5)
    assert separated.witness_b[0] == pytest.approx(2.5)
    assert not separated.broad_phase_passed
    assert separated.exact_method == "world_aabb_broad_phase"
    assert separated.evidence_scope is EvidenceScope.DECLARED_COLLISION_PROXY

    touching = detect_contact(
        left,
        right,
        {"left": Pose(), "right": Pose(t=(1.0, 0.0, 0.0))},
    )
    assert touching.status == "touching"
    assert touching.clearance_mm == 0.0
    assert touching.penetration_mm == 0.0

    interference = detect_contact(
        left,
        right,
        {"left": Pose(), "right": Pose(t=(0.75, 0.0, 0.0))},
    )
    assert interference.status == "interference"
    assert interference.penetration_mm == pytest.approx(0.25)


def test_exact_sphere_checks_do_not_depend_only_on_broad_phase() -> None:
    observation = detect_contact(
        CollisionShape("a", Sphere((0.0, 0.0, 0.0), 1.0)),
        CollisionShape("b", Sphere((0.0, 0.0, 0.0), 1.0)),
        {"a": Pose(), "b": Pose(t=(1.5, 0.0, 0.0))},
    )
    assert observation.status == "interference"
    assert observation.penetration_mm == pytest.approx(0.5)
    assert observation.exact_method == "sphere_sphere"


def test_contact_sets_bind_pairs_and_groups_and_respect_exclusions() -> None:
    contact_set = ContactSet(
        "fixture-contacts",
        pairs=(("base", "slider"),),
        groups=(("base", "slider", "stop"),),
        between_groups=((('base',), ("guard", "stop")),),
        exclusions=(("base", "stop"), ("slider", "stop")),
    )

    assert contact_set.candidate_pairs() == (
        ("base", "guard"),
        ("base", "slider"),
    )


def test_coarse_slider_drive_finds_first_contact_without_tunneling() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("fixture"), ComponentDefinition("piston")],
        [
            JointDefinition(
                "stroke",
                "fixture",
                "piston",
                "prismatic",
                axis=(1.0, 0.0, 0.0),
                limits=JointLimits(-10.0, 10.0),
            )
        ],
    )
    # Only start/end samples: the piston is clear at both ends and crosses the stop.
    drive = assembly.drive_joint("stroke", -10.0, 10.0, steps=2, duration_s=4.0)
    shapes = (
        CollisionShape("fixture", AABB((-1.0, -2.0, -2.0), (1.0, 2.0, 2.0))),
        CollisionShape("piston", UNIT_BOX),
    )
    result = first_contact_during_drive(
        drive,
        shapes,
        ContactSet("piston-stop", pairs=(("fixture", "piston"),)),
        parameter_tolerance=1e-7,
    )

    assert result is not None
    assert result.refined
    assert result.parameter == pytest.approx(-1.5, abs=1e-6)
    assert result.time_s == pytest.approx(1.7, abs=1e-6)
    assert result.observation.status in {"touching", "interference"}
    assert result.observation.pose_b is not None
    assert result.poses["piston"].t[0] == pytest.approx(-1.5, abs=1e-6)


def test_contact_limited_hinge_linkage_records_first_pose_and_parameter() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("ground"), ComponentDefinition("link")],
        [
            JointDefinition(
                "hinge",
                "ground",
                "link",
                "revolute",
                limits=JointLimits(0.0, 90.0),
            )
        ],
    )
    drive = assembly.drive_joint("hinge", 0.0, 90.0, steps=3, duration_s=3.0)
    detector = ContactDetector(
        (
            CollisionShape("link", AABB((0.0, -0.35, -0.5), (10.0, 0.35, 0.5))),
            CollisionShape(
                "ground",
                AABB((6.6, 6.6, -1.0), (7.4, 7.4, 1.0)),
                id="diagonal-stop",
            ),
        )
    )
    result = detector.first_contact(
        ContactSet("link-stop", groups=(("ground", "link"),)),
        drive,
        parameter_tolerance=1e-5,
    )

    assert result is not None
    assert 35.0 < result.parameter < 50.0
    assert 1.0 < result.time_s < 2.0
    assert result.observation.component_a == "ground"
    assert result.observation.component_b == "link"
    assert result.observation.broad_phase_passed


def test_excluded_pair_is_not_evaluated_during_drive() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("fixed"), ComponentDefinition("moving")],
        [
            JointDefinition(
                "slide",
                "fixed",
                "moving",
                "prismatic",
                axis=(1.0, 0.0, 0.0),
                limits=JointLimits(-2.0, 2.0),
            )
        ],
    )
    drive = assembly.drive_joint("slide", -2.0, 2.0, steps=2)
    detector = ContactDetector(
        (CollisionShape("fixed", UNIT_BOX), CollisionShape("moving", UNIT_BOX))
    )
    contact_set = ContactSet(
        "excluded",
        groups=(("fixed", "moving"),),
        exclusions=(("moving", "fixed"),),
    )

    assert detector.observe(contact_set, drive[0].poses) == ()
    assert detector.first_contact(contact_set, drive) is None


def test_rotational_sweep_does_not_rely_on_endpoint_aabbs() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("ground"), ComponentDefinition("sweeper")],
        [
            JointDefinition(
                "turn",
                "ground",
                "sweeper",
                "revolute",
                limits=JointLimits(0.0, 180.0),
            )
        ],
    )
    # At both endpoints the thin arm lies on the X axis. It crosses this stop
    # near 90 degrees, outside the union of endpoint world AABBs.
    drive = assembly.drive_joint("turn", 0.0, 180.0, steps=2)
    detector = ContactDetector(
        (
            CollisionShape("sweeper", AABB((0.0, -0.2, -0.2), (10.0, 0.2, 0.2))),
            CollisionShape("ground", AABB((-0.5, 8.5, -0.5), (0.5, 9.5, 0.5))),
        )
    )

    result = detector.first_contact(
        ContactSet("rotating-stop", pairs=(("ground", "sweeper"),)),
        drive,
        parameter_tolerance=1e-4,
    )
    assert result is not None
    assert 80.0 < result.parameter < 90.0
