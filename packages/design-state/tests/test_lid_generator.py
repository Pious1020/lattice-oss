import pytest
from design_state.lid_generator import generate_lid_spec

def test_screw_down_generation():
    dims = {"width": 100.0, "length": 80.0, "height": 10.0}
    spec = generate_lid_spec("screw_down", dims)
    assert spec["variant_type"] == "screw_down"
    assert spec["screw_count"] == 4
    assert len(spec["screw_locations"]) == 4
    assert spec["screw_locations"][1]["x"] == 98.0

def test_slide_generation():
    dims = {"width": 50.0, "length": 50.0, "height": 5.0}
    spec = generate_lid_spec("slide", dims)
    assert spec["variant_type"] == "slide"
    assert spec["groove_depth_mm"] == 1.5

def test_snap_fit_generation():
    dims = {"width": 30.0, "length": 40.0, "height": 8.0}
    spec = generate_lid_spec("snap_fit", dims)
    assert spec["variant_type"] == "snap_fit"
    assert spec["snap_count"] == 2

def test_invalid_variant_type():
    dims = {"width": 30.0, "length": 40.0}
    with pytest.raises(ValueError):
        generate_lid_spec("invalid_type", dims)
