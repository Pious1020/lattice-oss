"""Tests for lid-boss versus standoff separation contracts using actual pattern positions."""

import math
import pytest
from assembly_graph.patterns import expand_pattern, Vec2


def euclidean_distance(p1: Vec2, p2: Vec2) -> float:
    return math.sqrt((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2)


def test_boss_standoff_perfect_alignment_rect():
    """Verify that when lid-bosses and standoffs use identical rectangular patterns, they align perfectly."""
    lid_pattern_spec = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": 50.0,
        "dy_mm": 30.0,
        "center_mm": (10.0, 5.0),
    }
    standoff_pattern_spec = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": 50.0,
        "dy_mm": 30.0,
        "center_mm": (10.0, 5.0),
    }

    lid_positions = expand_pattern(lid_pattern_spec)
    standoff_positions = expand_pattern(standoff_pattern_spec)

    assert len(lid_positions) == 4
    assert len(standoff_positions) == 4

    # Pairwise matching check
    for p_lid in lid_positions:
        # Find the closest standoff
        min_dist = min(euclidean_distance(p_lid, p_st) for p_st in standoff_positions)
        assert min_dist == pytest.approx(0.0, abs=1e-6)


def test_boss_standoff_perfect_alignment_circular():
    """Verify that when lid-bosses and standoffs use identical circular patterns, they align perfectly."""
    lid_pattern_spec = {
        "pattern": "circular",
        "n": 6,
        "radius_mm": 40.0,
        "start_deg": 15.0,
        "center_mm": (0.0, 0.0),
    }
    standoff_pattern_spec = {
        "pattern": "circular",
        "n": 6,
        "radius_mm": 40.0,
        "start_deg": 15.0,
        "center_mm": (0.0, 0.0),
    }

    lid_positions = expand_pattern(lid_pattern_spec)
    standoff_positions = expand_pattern(standoff_pattern_spec)

    assert len(lid_positions) == 6
    assert len(standoff_positions) == 6

    for p_lid in lid_positions:
        min_dist = min(euclidean_distance(p_lid, p_st) for p_st in standoff_positions)
        assert min_dist == pytest.approx(0.0, abs=1e-6)


def test_boss_standoff_separation_clearance_by_offset():
    """Verify separation distance when a standoff pattern is offset from the lid-boss pattern."""
    lid_pattern_spec = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": 40.0,
        "dy_mm": 40.0,
        "center_mm": (0.0, 0.0),
    }
    # Offset standoffs by 10mm in X and Y
    standoff_pattern_spec = {
        "pattern": "rect",
        "nx": 2,
        "ny": 2,
        "dx_mm": 40.0,
        "dy_mm": 40.0,
        "center_mm": (10.0, 10.0),
    }

    lid_positions = expand_pattern(lid_pattern_spec)
    standoff_positions = expand_pattern(standoff_pattern_spec)

    # For each lid boss, find closest standoff and check distance is equal to sqrt(10^2 + 10^2)
    expected_min_distance = math.sqrt(10.0**2 + 10.0**2)
    for p_lid in lid_positions:
        min_dist = min(euclidean_distance(p_lid, p_st) for p_st in standoff_positions)
        assert min_dist == pytest.approx(expected_min_distance, abs=1e-6)


def test_boss_standoff_insufficient_clearance():
    """Verify detection when lid-bosses and standoffs are too close but not aligned (clash/clearance issue)."""
    # Suppose we require either perfect alignment (dist < 0.1) or safe clearance (dist >= 5.0)
    lid_pattern_spec = {
        "pattern": "points",
        "points": [[0.0, 0.0], [20.0, 20.0]],
    }
    # One standoff is perfectly aligned (at 0,0), the other is slightly misaligned (at 20.0, 22.0)
    standoff_pattern_spec = {
        "pattern": "points",
        "points": [[0.0, 0.0], [20.0, 22.0]],
    }

    lid_positions = expand_pattern(lid_pattern_spec)
    standoff_positions = expand_pattern(standoff_pattern_spec)

    # Check first pair (perfect alignment)
    dist1 = min(euclidean_distance(lid_positions[0], p_st) for p_st in standoff_positions)
    assert dist1 == pytest.approx(0.0, abs=1e-6)

    # Check second pair (misalignment / clearance violation)
    dist2 = min(euclidean_distance(lid_positions[1], p_st) for p_st in standoff_positions)
    assert dist2 == pytest.approx(2.0, abs=1e-6)
    # Distance is 2.0 mm, which violates a 5.0 mm clearance if not aligned!
    assert dist2 > 0.1  # Not aligned
    assert dist2 < 5.0  # Fails clearance


def test_boss_standoff_different_patterns():
    """Test patterns with different structures (e.g. line vs circular) and verify separation computation."""
    lid_spec = {
        "pattern": "line",
        "n": 3,
        "pitch_mm": 10.0,
        "axis": "x",
        "center_mm": (0.0, 0.0),
    }
    standoff_spec = {
        "pattern": "circular",
        "n": 4,
        "radius_mm": 15.0,
        "center_mm": (0.0, 0.0),
    }

    lid_positions = expand_pattern(lid_spec)
    standoff_positions = expand_pattern(standoff_spec)

    # Check minimum separation between any boss and any standoff
    all_distances = [
        euclidean_distance(p_lid, p_st)
        for p_lid in lid_positions
        for p_st in standoff_positions
    ]
    min_separation = min(all_distances)
    # The line pattern has points at (-10, 0), (0, 0), (10, 0)
    # Circular pattern has points at radius 15.0: (15, 0), (0, 15), (-15, 0), (0, -15)
    # The closest points should be (10, 0) and (15, 0) -> distance is 5.0
    assert min_separation == pytest.approx(5.0, abs=1e-6)
