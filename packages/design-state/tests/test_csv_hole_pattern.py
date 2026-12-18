import pytest

from assembly_graph.patterns import expand_pattern
from design_state.library import parse_mounting_hole_csv


def test_csv_mounting_holes_use_the_shared_explicit_points_pattern():
    spec = parse_mounting_hole_csv("x_mm,y_mm\n0,0\n10.5,20\n")
    assert spec == {"pattern": "points", "points": [[0.0, 0.0], [10.5, 20.0]]}
    assert expand_pattern(spec) == [(0.0, 0.0), (10.5, 20.0)]


def test_csv_mounting_holes_rejects_empty_or_malformed_rows():
    with pytest.raises(ValueError, match="no mounting"):
        parse_mounting_hole_csv("x_mm,y_mm\n")
    with pytest.raises(ValueError, match="exactly"):
        parse_mounting_hole_csv("1,2,3\n")
