import pytest
from design_state.cable_zones import calculate_cable_clearance_zone

def test_calculate_cable_clearance_zone_success():
    res = calculate_cable_clearance_zone(10.0, 5.0)
    assert res['min_bend_radius_mm'] == 50.0
    assert res['clearance_envelope_mm'] == [100.0, 100.0, 150.0]

def test_calculate_cable_clearance_zone_invalid_inputs():
    with pytest.raises(ValueError):
        calculate_cable_clearance_zone(-1.0, 5.0)
    with pytest.raises(ValueError):
        calculate_cable_clearance_zone(10.0, 0.0)
    with pytest.raises(ValueError):
        calculate_cable_clearance_zone(0.0, -2.0)
