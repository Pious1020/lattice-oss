import pytest
from design_state.enclosure_planner import plan_enclosure_dimensions

def test_plan_enclosure_dimensions_valid():
    result = plan_enclosure_dimensions([100.0, 80.0, 15.0], 2.0)
    assert result == {
        'base_size_x': 104.0,
        'base_size_y': 84.0,
        'base_height': 17.0
    }

def test_plan_enclosure_dimensions_invalid_length():
    with pytest.raises(ValueError):
        plan_enclosure_dimensions([100.0, 80.0], 2.0)

def test_plan_enclosure_dimensions_not_list():
    with pytest.raises(ValueError):
        plan_enclosure_dimensions((100.0, 80.0, 15.0), 2.0)

def test_plan_enclosure_dimensions_invalid_types():
    with pytest.raises(ValueError):
        plan_enclosure_dimensions([100.0, "80.0", 15.0], 2.0)
