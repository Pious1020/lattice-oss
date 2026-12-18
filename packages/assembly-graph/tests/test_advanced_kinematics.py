from __future__ import annotations

import pytest

from assembly_graph.kinematics import (
    AssemblyKinematics,
    ClosedLoopError,
    ComponentDefinition,
    JointDefinition,
    JointInterface,
    JointLimits,
    LocalFrame,
)
from assembly_graph.transform import Pose


def test_revolute_hinge_limits_zero_and_drive_are_deterministic() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("leaf"), ComponentDefinition("pin")],
        [
            JointDefinition(
                "hinge",
                "pin",
                "leaf",
                "revolute",
                limits=JointLimits(-15.0, 105.0),
                reference_position=15.0,
                initial_position=15.0,
            )
        ],
    )

    assert assembly.joints["hinge"].zero_position == 15.0
    assert assembly.forward_kinematics({"hinge": 105.0})["leaf"].apply((1.0, 0.0, 0.0)) == (
        pytest.approx(0.0, abs=1e-12),
        pytest.approx(1.0),
        pytest.approx(0.0),
    )
    drive = assembly.drive_joint("hinge", -15.0, 105.0, steps=5, duration_s=2.0)
    assert [sample.parameter for sample in drive] == [-15.0, 15.0, 45.0, 75.0, 105.0]
    assert [sample.time_s for sample in drive] == [0.0, 0.5, 1.0, 1.5, 2.0]
    assert drive[2].poses == assembly.drive_joint(
        "hinge", -15.0, 105.0, steps=5, duration_s=2.0
    )[2].poses
    with pytest.raises(ValueError, match="outside limits"):
        assembly.forward_kinematics({"hinge": 106.0})


def test_slider_piston_local_frames_interfaces_and_dependency_state() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("cylinder"), ComponentDefinition("piston")],
        [
            JointDefinition(
                "stroke",
                "cylinder",
                "piston",
                "slider",
                parent_interface="axis-origin",
                child_interface="piston-origin",
                axis=(1.0, 0.0, 0.0),
                limits=JointLimits(0.0, 40.0),
            )
        ],
        frames=[LocalFrame("cylinder-frame", "cylinder", Pose(t=(5.0, 0.0, 0.0)))],
        interfaces=[
            JointInterface("axis-origin", "cylinder", "cylinder-frame"),
            JointInterface("piston-origin", "piston"),
        ],
    )

    assert assembly.dependency_state.dirty_components == ("cylinder", "piston")
    assembly.set_joint_position("stroke", 25.0)
    poses = assembly.forward_kinematics()
    assert poses["piston"].t == pytest.approx((30.0, 0.0, 0.0))
    assert assembly.degrees_of_freedom().total == 1
    assert assembly.degrees_of_freedom().moving_components == ("piston",)
    assert assembly.dependency_state.dirty_components == ()
    state = assembly.set_joint_position("stroke", 10.0)
    assert state.revision == 2
    assert state.dirty_components == ("piston",)
    assert assembly.forward_kinematics()["piston"].t == pytest.approx((15.0, 0.0, 0.0))


def test_as_built_rigid_fixture_preserves_current_placement() -> None:
    assembly = AssemblyKinematics(
        [
            ComponentDefinition("fixture", Pose(t=(5.0, 2.0, 0.0))),
            ComponentDefinition("part", Pose(t=(17.0, 4.0, 3.0))),
        ],
        [JointDefinition("clamp", "fixture", "part", "rigid", as_built=True)],
    )

    poses = assembly.forward_kinematics()
    assert poses["fixture"].t == (5.0, 2.0, 0.0)
    assert poses["part"].t == pytest.approx((17.0, 4.0, 3.0))
    report = assembly.degrees_of_freedom()
    assert report.total == 0
    assert report.fixed_components == ("fixture", "part")


def test_as_built_revolute_moves_about_interface_without_initial_jump() -> None:
    assembly = AssemblyKinematics(
        [
            ComponentDefinition("base"),
            ComponentDefinition("arm", Pose(t=(10.0, 0.0, 0.0))),
        ],
        [
            JointDefinition(
                "pivot",
                "base",
                "arm",
                "revolute",
                parent_interface="pivot-origin",
                as_built=True,
            )
        ],
        interfaces=[JointInterface("pivot-origin", "base")],
    )

    assert assembly.forward_kinematics({"pivot": 0.0})["arm"].t == (10.0, 0.0, 0.0)
    moved = assembly.forward_kinematics({"pivot": 90.0})["arm"]
    assert moved.t == pytest.approx((0.0, 10.0, 0.0), abs=1e-12)


def test_closed_loop_inconsistency_is_reported_and_strict_by_default() -> None:
    assembly = AssemblyKinematics(
        [ComponentDefinition("base"), ComponentDefinition("link")],
        [
            JointDefinition("a-place", "base", "link", "rigid"),
            JointDefinition(
                "z-check",
                "base",
                "link",
                "rigid",
                parent_interface="offset",
            ),
        ],
        interfaces=[JointInterface("offset", "base", pose=Pose(t=(1.0, 0.0, 0.0)))],
    )

    with pytest.raises(ClosedLoopError, match="closed-loop") as caught:
        assembly.forward_kinematics()
    assert caught.value.inconsistencies[0].translation_error_mm == pytest.approx(1.0)
    result = assembly.solve(strict=False)
    assert result.loop_inconsistencies[0].joint_id == "z-check"
    report = assembly.degrees_of_freedom()
    assert report.total is None
    assert report.status == "not_evaluated"
    assert report.closed_loop_edges == ("a-place", "z-check")


@pytest.mark.parametrize(
    ("revolute_id", "rigid_id", "reverse_order"),
    [
        ("a-turn", "z-lock", False),
        ("a-turn", "z-lock", True),
        ("z-turn", "a-lock", False),
        ("z-turn", "a-lock", True),
    ],
)
def test_rigid_closed_loop_removes_revolute_mobility_independent_of_ids_and_order(
    revolute_id: str, rigid_id: str, reverse_order: bool
) -> None:
    joints = [
        JointDefinition(revolute_id, "base", "link", "revolute"),
        JointDefinition(rigid_id, "base", "link", "rigid"),
    ]
    if reverse_order:
        joints.reverse()
    assembly = AssemblyKinematics(
        [ComponentDefinition("base"), ComponentDefinition("link")],
        joints,
    )

    report = assembly.degrees_of_freedom()
    assert report.total == 0
    assert report.status == "evaluated"
    assert report.basis == "instantaneous_constraint_jacobian"
    assert report.closed_loop_edges == tuple(sorted((revolute_id, rigid_id)))
    assert report.moving_components == ()
    with pytest.raises(ClosedLoopError):
        assembly.forward_kinematics({revolute_id: 1.0})


def test_ids_and_references_are_validated() -> None:
    with pytest.raises(ValueError, match="duplicate component"):
        AssemblyKinematics(
            [ComponentDefinition("same"), ComponentDefinition("same")],
            [],
        )
    with pytest.raises(KeyError, match="unknown parent"):
        AssemblyKinematics(
            [ComponentDefinition("child")],
            [JointDefinition("bad", "missing", "child", "rigid")],
        )
