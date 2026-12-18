"""Tests for candidate interference pairs calculation."""

from __future__ import annotations

from design_state.models import Component, GeometryRef, FastenerSpec
from assembly_graph.transform import Pose, quat_from_axis_angle
from assembly_graph.pairs import aabb_overlap, candidate_pairs


def make_comp(
    id: str,
    kind: str,
    bbox: tuple[float, float, float] | None = None,
    is_fastener: bool = False,
) -> Component:
    """Helper to construct a Component for testing."""
    geometry = GeometryRef(kind="none" if bbox is None else "generated", bbox_mm=bbox)
    fastener = None
    if is_fastener:
        fastener = FastenerSpec(
            standard="ISO 7380",
            thread="M3",
            length_mm=10.0,
            head="cap",
        )
    return Component(
        id=id,
        name=f"Name for {id}",
        kind=kind,
        geometry=geometry,
        fastener=fastener,
    )


def test_aabb_overlap_helper():
    # Identical boxes at origin (overlap with 0 margin)
    a_min = (-5.0, -5.0, -5.0)
    a_max = (5.0, 5.0, 5.0)
    assert aabb_overlap(a_min, a_max, a_min, a_max, margin=0.0) is True

    # Distant boxes (no overlap)
    b_min = (10.0, 0.0, 0.0)
    b_max = (20.0, 10.0, 10.0)
    assert aabb_overlap(a_min, a_max, b_min, b_max, margin=0.0) is False

    # Distant boxes that overlap with margin >= 2.5
    # Gap in X is 5.0 (between 5.0 and 10.0).
    # Inflation of margin on each box reduces gap by 2 * margin.
    # At margin = 2.4: gap reduction is 4.8. Gap is still 0.2. No overlap.
    # At margin = 2.5: gap reduction is 5.0. They touch. Overlap is True.
    assert aabb_overlap(a_min, a_max, b_min, b_max, margin=2.4) is False
    assert aabb_overlap(a_min, a_max, b_min, b_max, margin=2.5) is True

    # Touching boxes (should overlap even with 0 margin)
    c_min = (5.0, -5.0, -5.0)
    c_max = (15.0, 5.0, 5.0)
    assert aabb_overlap(a_min, a_max, c_min, c_max, margin=0.0) is True


def test_candidate_pairs_basic():
    # cmp-1: 10x10x10 at (0,0,0)
    # cmp-2: 10x10x10 at (10,0,0) -> touches cmp-1 at X=5.0
    # cmp-3: 10x10x10 at (20,0,0) -> touches cmp-2 at X=15.0, distant from cmp-1 (gap 10.0)
    c1 = make_comp("cmp-1", "reference", (10.0, 10.0, 10.0))
    c2 = make_comp("cmp-2", "generated", (10.0, 10.0, 10.0))
    c3 = make_comp("cmp-3", "standard", (10.0, 10.0, 10.0))

    poses = {
        "cmp-1": Pose(),
        "cmp-2": Pose(t=(10.0, 0.0, 0.0)),
        "cmp-3": Pose(t=(20.0, 0.0, 0.0)),
    }

    components = [c1, c2, c3]

    # With margin_mm = 0.0 (touching boxes overlap, distant boxes don't)
    pairs = candidate_pairs(components, poses, margin_mm=0.0)
    # cmp-1 touches cmp-2, cmp-2 touches cmp-3. cmp-1 and cmp-3 do not touch.
    assert pairs == [("cmp-1", "cmp-2"), ("cmp-2", "cmp-3")]

    # With margin_mm = 5.0:
    # cmp-1 and cmp-3 have gap 10.0. They should touch/overlap at margin_mm = 5.0
    pairs_margin = candidate_pairs(components, poses, margin_mm=5.0)
    assert pairs_margin == [("cmp-1", "cmp-2"), ("cmp-1", "cmp-3"), ("cmp-2", "cmp-3")]


def test_candidate_pairs_fasteners_and_missing_geom_or_pose():
    c1 = make_comp("cmp-1", "reference", (10.0, 10.0, 10.0))
    c2 = make_comp("cmp-2", "generated", (10.0, 10.0, 10.0))
    # Fasteners (both kind="fastener" and fastener field check)
    fastener1 = make_comp("cmp-fastener-1", "fastener", (10.0, 10.0, 10.0), is_fastener=True)
    # fastener2 has standard kind but has a fastener spec (should be skipped)
    fastener2 = make_comp("cmp-fastener-2", "standard", (10.0, 10.0, 10.0), is_fastener=True)
    
    # Missing geometry bbox
    no_geom = make_comp("cmp-nogeom", "generated", bbox=None)
    
    # Missing pose
    no_pose = make_comp("cmp-nopose", "generated", (10.0, 10.0, 10.0))

    poses = {
        "cmp-1": Pose(),
        "cmp-2": Pose(t=(2.0, 0.0, 0.0)),
        "cmp-fastener-1": Pose(),
        "cmp-fastener-2": Pose(),
        "cmp-nogeom": Pose(),
        # cmp-nopose has no pose in poses dict
    }

    components = [c1, c2, fastener1, fastener2, no_geom, no_pose]
    pairs = candidate_pairs(components, poses, margin_mm=0.0)

    # Only cmp-1 and cmp-2 should pair up. All fasteners/missing properties should be excluded.
    assert pairs == [("cmp-1", "cmp-2")]


def test_candidate_pairs_rotated_pose():
    # cmp-1: 2x20x5 centered at (0, 0, 0).
    # Local X range: [-1, 1], Y range: [-10, 10], Z range: [-2.5, 2.5]
    c1 = make_comp("cmp-1", "reference", (2.0, 20.0, 5.0))

    # cmp-2: 20x2x5.
    # Local X range: [-10, 10], Y range: [-1, 1], Z range: [-2.5, 2.5]
    c2 = make_comp("cmp-2", "generated", (20.0, 2.0, 5.0))

    # Test Case A: cmp-2 rotated 90 degrees around Z and translated to X=10.0
    # 90 deg rotation maps local X ([-10, 10]) to world Y ([-10, 10]), and local Y ([-1, 1]) to world X ([-1, 1]).
    # Then translated by X=10.0:
    # World bounds for cmp-2: X range: [9, 11], Y range: [-10, 10]
    # cmp-1 world bounds: X range: [-1, 1], Y range: [-10, 10]
    # Gap in X is 9.0 - 1.0 = 8.0.
    q90 = quat_from_axis_angle((0.0, 0.0, 1.0), 90.0)
    poses_rot = {
        "cmp-1": Pose(),
        "cmp-2": Pose(t=(10.0, 0.0, 0.0), q=q90),
    }

    # Margin 2.0: gap 8.0 > 2 * 2.0 = 4.0. No overlap.
    assert candidate_pairs([c1, c2], poses_rot, margin_mm=2.0) == []
    # Margin 4.0: gap 8.0 <= 2 * 4.0 = 8.0. Overlap.
    assert candidate_pairs([c1, c2], poses_rot, margin_mm=4.0) == [("cmp-1", "cmp-2")]

    # Test Case B: cmp-2 NOT rotated, translated to X=10.0
    # World bounds for cmp-2: X range: [0, 20], Y range: [-1, 1]
    # cmp-1 world bounds: X range: [-1, 1], Y range: [-10, 10]
    # X overlap: [-1, 1] and [0, 20] overlap in [0, 1]
    # Y overlap: [-10, 10] and [-1, 1] overlap in [-1, 1]
    # Z overlap: [-2.5, 2.5] and [-2.5, 2.5] overlap in [-2.5, 2.5]
    # So they overlap even with margin = 0.0.
    poses_norot = {
        "cmp-1": Pose(),
        "cmp-2": Pose(t=(10.0, 0.0, 0.0)),
    }
    assert candidate_pairs([c1, c2], poses_norot, margin_mm=0.0) == [("cmp-1", "cmp-2")]


def test_candidate_pairs_deterministic_ordering():
    c1 = make_comp("cmp-1", "reference", (10.0, 10.0, 10.0))
    c2 = make_comp("cmp-2", "generated", (10.0, 10.0, 10.0))
    c3 = make_comp("cmp-3", "standard", (10.0, 10.0, 10.0))

    poses = {
        "cmp-1": Pose(),
        "cmp-2": Pose(),
        "cmp-3": Pose(),
    }

    # All three overlap with each other. Regardless of input list order,
    # output should be sorted lexicographically:
    # [('cmp-1', 'cmp-2'), ('cmp-1', 'cmp-3'), ('cmp-2', 'cmp-3')]
    expected = [("cmp-1", "cmp-2"), ("cmp-1", "cmp-3"), ("cmp-2", "cmp-3")]

    assert candidate_pairs([c1, c2, c3], poses, margin_mm=0.0) == expected
    assert candidate_pairs([c3, c2, c1], poses, margin_mm=0.0) == expected
    assert candidate_pairs([c2, c1, c3], poses, margin_mm=0.0) == expected
