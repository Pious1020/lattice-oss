"""Acceptance tests for concentric and fastened mate kinds (Task U16)."""


import pytest
from assembly_graph.mates import SOLVABLE_KINDS, solve_mate
from assembly_graph import solve_assembly
from design_state import Interface, Mate, MateSide

from assembly_graph.transform import Pose


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ifc(id_: str, comp: str, origin: tuple, normal: tuple = (0, 0, 1)) -> Interface:
    return Interface(
        id=id_,
        component=comp,
        kind="hole_pattern",
        frame=f"frm-{comp[4:]}",
        spec={"origin_in_frame": list(origin), "normal": list(normal)},
        stable_key=f"{comp}/{id_}",
    )


def _pose_identity() -> Pose:
    return Pose()


# ---------------------------------------------------------------------------
# SOLVABLE_KINDS coverage
# ---------------------------------------------------------------------------


def test_new_kinds_in_solvable_kinds():
    assert "concentric" in SOLVABLE_KINDS
    assert "fastened" in SOLVABLE_KINDS


# ---------------------------------------------------------------------------
# concentric — axial_offset_mm = 5  →  B origin must be 5 mm along A's normal
# ---------------------------------------------------------------------------


def test_concentric_axial_offset_5():
    """B's component origin shifts 5 mm along A's interface normal (+Z world)."""
    # A: interface at world origin, normal +Z; component is at world origin.
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 0), normal=(0, 0, 1))
    # B: interface at its own origin (0,0,0), normal -Z (will face A).
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, -1))

    mate = Mate(
        id="mate-conc",
        kind="concentric",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={"axial_offset_mm": 5.0},
    )

    poses = solve_assembly(
        [mate],
        {i.id: i for i in (ifc_a, ifc_b)},
        root_component="cmp-a",
    )

    b_pose = poses["cmp-b"]
    # B component origin (0,0,0 in B's frame) maps to (0,0,5) in world.
    assert b_pose.apply((0.0, 0.0, 0.0)) == pytest.approx((0.0, 0.0, 5.0), abs=1e-9)


def test_concentric_zero_offset_origins_coincide():
    """With axial_offset_mm=0 (default), origins coincide on the XY plane."""
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 0))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, -1))

    mate = Mate(
        id="mate-conc-zero",
        kind="concentric",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={},
    )

    poses = solve_assembly(
        [mate],
        {i.id: i for i in (ifc_a, ifc_b)},
        root_component="cmp-a",
    )

    b_pose = poses["cmp-b"]
    origin_world = b_pose.apply((0.0, 0.0, 0.0))
    assert origin_world == pytest.approx((0.0, 0.0, 0.0), abs=1e-9)


def test_concentric_anti_parallel_normals_default():
    """By default, concentric aligns z-axes anti-parallel (facing each other)."""
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 0), normal=(0, 0, 1))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, 1))  # B's interface also +Z

    mate = Mate(
        id="mate-conc-ap",
        kind="concentric",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={},
    )

    poses = solve_assembly(
        [mate],
        {i.id: i for i in (ifc_a, ifc_b)},
        root_component="cmp-a",
    )

    b_pose = poses["cmp-b"]
    # B's +Z in component frame should point -Z in world (anti-parallel to A's +Z).
    rotated_z = b_pose.rotate((0.0, 0.0, 1.0))
    assert rotated_z == pytest.approx((0.0, 0.0, -1.0), abs=1e-9)


def test_concentric_align_normals_parallel():
    """align_normals=1 makes the two interface z-axes parallel (same direction)."""
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 0), normal=(0, 0, 1))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, 1))

    mate = Mate(
        id="mate-conc-par",
        kind="concentric",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={"align_normals": 1},
    )

    poses = solve_assembly(
        [mate],
        {i.id: i for i in (ifc_a, ifc_b)},
        root_component="cmp-a",
    )

    b_pose = poses["cmp-b"]
    rotated_z = b_pose.rotate((0.0, 0.0, 1.0))
    assert rotated_z == pytest.approx((0.0, 0.0, 1.0), abs=1e-9)


def test_concentric_non_zero_interface_origin_plus_offset():
    """Interface A at z=3 + axial_offset 5 → B component origin at world z=8."""
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 3), normal=(0, 0, 1))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, -1))

    mate = Mate(
        id="mate-conc-off",
        kind="concentric",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={"axial_offset_mm": 5.0},
    )

    poses = solve_assembly(
        [mate],
        {i.id: i for i in (ifc_a, ifc_b)},
        root_component="cmp-a",
    )

    b_pose = poses["cmp-b"]
    # A's interface is at z=3 in world; +5 mm along A's +Z → B origin at z=8.
    assert b_pose.apply((0.0, 0.0, 0.0)) == pytest.approx((0.0, 0.0, 8.0), abs=1e-9)


# ---------------------------------------------------------------------------
# fastened — must produce identical pose to hole_pattern_align
# ---------------------------------------------------------------------------


def test_fastened_equals_hole_pattern_align():
    """fastened with same params must yield byte-identical pose to hole_pattern_align."""
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 4))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, -1))

    common_params = {"offset_mm": 2.0}

    mate_hpa = Mate(
        id="mate-hpa",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params=common_params,
    )
    mate_fas = Mate(
        id="mate-fas",
        kind="fastened",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params=common_params,
    )

    pose_hpa = solve_mate(mate_hpa, ifc_a, ifc_b, _pose_identity())
    pose_fas = solve_mate(mate_fas, ifc_a, ifc_b, _pose_identity())

    # Translation must match.
    assert pose_fas.apply((0.0, 0.0, 0.0)) == pytest.approx(
        pose_hpa.apply((0.0, 0.0, 0.0)), abs=1e-9
    )
    # Rotation must match (check several axes).
    for axis in [(1, 0, 0), (0, 1, 0), (0, 0, 1)]:
        assert pose_fas.rotate(axis) == pytest.approx(pose_hpa.rotate(axis), abs=1e-9)


def test_fastened_default_params_equals_hole_pattern_align():
    """fastened with no params also matches hole_pattern_align with no params."""
    ifc_a = _ifc("ifc-a", "cmp-a", (1, 2, 3))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0))

    mate_hpa = Mate(
        id="mate-hpa2",
        kind="hole_pattern_align",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={},
    )
    mate_fas = Mate(
        id="mate-fas2",
        kind="fastened",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={},
    )

    pose_hpa = solve_mate(mate_hpa, ifc_a, ifc_b, _pose_identity())
    pose_fas = solve_mate(mate_fas, ifc_a, ifc_b, _pose_identity())

    assert pose_fas.apply((0.0, 0.0, 0.0)) == pytest.approx(
        pose_hpa.apply((0.0, 0.0, 0.0)), abs=1e-9
    )
    for axis in [(1, 0, 0), (0, 1, 0), (0, 0, 1)]:
        assert pose_fas.rotate(axis) == pytest.approx(pose_hpa.rotate(axis), abs=1e-9)


def test_fastened_with_solve_assembly():
    """fastened works through solve_assembly (not just solve_mate directly)."""
    ifc_a = _ifc("ifc-a", "cmp-a", (0, 0, 4))
    ifc_b = _ifc("ifc-b", "cmp-b", (0, 0, 0), normal=(0, 0, -1))

    mate = Mate(
        id="mate-fas3",
        kind="fastened",
        a=MateSide(component="cmp-a", interface="ifc-a"),
        b=MateSide(component="cmp-b", interface="ifc-b"),
        params={"offset_mm": 2.0},
    )

    poses = solve_assembly(
        [mate],
        {i.id: i for i in (ifc_a, ifc_b)},
        root_component="cmp-a",
    )

    b_pose = poses["cmp-b"]
    # Same expected result as test_solve_mate_hole_pattern_align in test_graph.py.
    assert b_pose.apply((0.0, 0.0, 0.0)) == pytest.approx((0.0, 0.0, 6.0), abs=1e-9)
    assert b_pose.rotate((0.0, 0.0, -1.0)) == pytest.approx((0.0, 0.0, -1.0), abs=1e-9)
