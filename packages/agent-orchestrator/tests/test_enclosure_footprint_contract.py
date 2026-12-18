import pytest
from agent_orchestrator.pipeline import rectangular_enclosure_footprint

def test_asymmetric_clearances():
    # Test case 1: Asymmetric clearance in x and y
    footprint = rectangular_enclosure_footprint(
        pcb_x_mm=10.0,
        pcb_y_mm=20.0,
        left_clearance_mm=1.0,
        right_clearance_mm=5.0,
        front_clearance_mm=2.0,
        back_clearance_mm=6.0,
        wall_mm=2.0,
    )
    assert footprint.outer_x_mm == 20.0
    assert footprint.outer_y_mm == 32.0
    assert footprint.pcb_offset_x_mm == 2.0
    assert footprint.pcb_offset_y_mm == 2.0

def test_symmetric_clearances():
    # Test case 2: Symmetric clearance
    footprint = rectangular_enclosure_footprint(
        pcb_x_mm=10.0,
        pcb_y_mm=20.0,
        left_clearance_mm=3.0,
        right_clearance_mm=3.0,
        front_clearance_mm=4.0,
        back_clearance_mm=4.0,
        wall_mm=1.5,
    )
    assert footprint.outer_x_mm == 19.0
    assert footprint.outer_y_mm == 31.0
    assert footprint.pcb_offset_x_mm == 0.0
    assert footprint.pcb_offset_y_mm == 0.0

def test_zero_clearances():
    # Test case 3: Zero clearance
    footprint = rectangular_enclosure_footprint(
        pcb_x_mm=10.0,
        pcb_y_mm=20.0,
        left_clearance_mm=0.0,
        right_clearance_mm=0.0,
        front_clearance_mm=0.0,
        back_clearance_mm=0.0,
        wall_mm=1.0,
    )
    assert footprint.outer_x_mm == 12.0
    assert footprint.outer_y_mm == 22.0
    assert footprint.pcb_offset_x_mm == 0.0
    assert footprint.pcb_offset_y_mm == 0.0

def test_negative_clearance_errors():
    # Test case 4: Negative clearances should raise ValueError
    with pytest.raises(ValueError, match="PCB dimensions and wall must be positive; clearances cannot be negative"):
        rectangular_enclosure_footprint(
            pcb_x_mm=10.0,
            pcb_y_mm=20.0,
            left_clearance_mm=-1.0,
            right_clearance_mm=1.0,
            front_clearance_mm=1.0,
            back_clearance_mm=1.0,
            wall_mm=1.0,
        )

    with pytest.raises(ValueError, match="PCB dimensions and wall must be positive; clearances cannot be negative"):
        rectangular_enclosure_footprint(
            pcb_x_mm=10.0,
            pcb_y_mm=20.0,
            left_clearance_mm=1.0,
            right_clearance_mm=1.0,
            front_clearance_mm=-1.0,
            back_clearance_mm=1.0,
            wall_mm=1.0,
        )

def test_invalid_dimensions():
    # Test case 5: Non-positive PCB or wall should raise ValueError
    for pcb_x, pcb_y, wall in [(0, 10, 1), (10, 0, 1), (10, 10, 0), (-5, 10, 1)]:
        with pytest.raises(ValueError, match="PCB dimensions and wall must be positive; clearances cannot be negative"):
            rectangular_enclosure_footprint(
                pcb_x_mm=pcb_x,
                pcb_y_mm=pcb_y,
                left_clearance_mm=1.0,
                right_clearance_mm=1.0,
                front_clearance_mm=1.0,
                back_clearance_mm=1.0,
                wall_mm=wall,
            )
