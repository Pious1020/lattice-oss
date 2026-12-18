import pytest

from agent_orchestrator.pipeline import rectangular_enclosure_footprint


def test_rectangular_enclosure_footprint_preserves_asymmetric_clearance():
    footprint = rectangular_enclosure_footprint(
        60, 40, left_clearance_mm=4, right_clearance_mm=10,
        front_clearance_mm=3, back_clearance_mm=5, wall_mm=2,
    )
    assert footprint.outer_x_mm == 78
    assert footprint.outer_y_mm == 52
    assert footprint.pcb_offset_x_mm == 3
    assert footprint.pcb_offset_y_mm == 1


def test_rectangular_enclosure_footprint_rejects_invalid_dimensions():
    with pytest.raises(ValueError, match="positive"):
        rectangular_enclosure_footprint(0, 40, left_clearance_mm=1, right_clearance_mm=1,
                                        front_clearance_mm=1, back_clearance_mm=1, wall_mm=2)
