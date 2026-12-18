import pytest
from pydantic import ValidationError

from cad_ir.connectors import cutout_for_connector, list_connectors


def test_list_connectors():
    names = list_connectors()
    assert "usb_c" in names
    assert "usb_a" in names
    assert "barrel_5_5" in names
    assert "sd_card" in names
    assert len(names) == 7


def test_usb_c_dims_incl_clearance():
    cutout = cutout_for_connector(
        name="usb_c",
        wall="+x",
        center_u_mm=10.0,
        center_z_mm=5.0,
        feature_id="usb-c-1",
        clearance_mm=0.6,
    )
    # usb_c base: 9.6 x 3.8. Nominal connector radius is metadata;
    # current deterministic cutout geometry is explicitly rectangular.
    # with 0.6 per side: w=9.6+1.2=10.8, h=3.8+1.2=5.0
    assert cutout.width_mm == pytest.approx(10.8)
    assert cutout.height_mm == pytest.approx(5.0)
    assert cutout.corner_radius_mm == 0.0
    assert cutout.id == "usb-c-1"
    assert cutout.wall == "+x"
    assert cutout.center_u_mm == 10.0
    assert cutout.center_z_mm == 5.0


def test_unknown_name_raises():
    with pytest.raises(ValueError, match="Unknown connector name: unknown_connector"):
        cutout_for_connector(
            name="unknown_connector",
            wall="+x",
            center_u_mm=10.0,
            center_z_mm=5.0,
            feature_id="test",
        )


def test_cutout_validates_via_pydantic():
    # If Cutout validates on init, passing an invalid wall should raise ValidationError
    with pytest.raises(ValidationError):
        cutout_for_connector(
            name="usb_a",
            wall="invalid_wall",  # type: ignore
            center_u_mm=10.0,
            center_z_mm=5.0,
            feature_id="test",
        )


def test_usb_c_cutout_dimensions():
    from cad_ir.connectors import usb_c_cutout
    center = (0.0, 0.0, 0.0)
    normal = (0.0, 0.0, 1.0)
    cutout = usb_c_cutout(center, normal, clearance_mm=0.3)
    
    assert cutout['kind'] == 'cutout'
    assert cutout['center'] == center
    assert cutout['normal'] == normal
    assert cutout['width_mm'] == 9.6 + 2 * 0.3
    assert cutout['height_mm'] == 3.8 + 2 * 0.3


def test_plug_clearance_ok():
    from cad_ir.connectors import usb_c_cutout, plug_clearance_ok
    center = (0.0, 0.0, 0.0)
    normal = (0.0, 0.0, 1.0)
    cutout = usb_c_cutout(center, normal, clearance_mm=0.3)
    assert plug_clearance_ok(cutout) is True
    
    # Test with too small cutout
    small_cutout = {
        'kind': 'cutout',
        'center': center,
        'width_mm': 8.9,
        'height_mm': 3.8,
        'normal': normal
    }
    assert plug_clearance_ok(small_cutout) is False
