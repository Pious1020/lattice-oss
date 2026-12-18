import math
import pytest
from design_state.units import UnitRegistry

def test_parse_valid():
    assert UnitRegistry.parse("10mm") == (10.0, "mm")
    assert UnitRegistry.parse("2.5 in") == (2.5, "in")
    assert UnitRegistry.parse(" -45deg ") == (-45.0, "deg")
    assert UnitRegistry.parse("1e-3 inches") == (0.001, "inches")
    assert UnitRegistry.parse("+.5 degree") == (0.5, "degree")

def test_parse_invalid():
    with pytest.raises(ValueError):
        UnitRegistry.parse("10")
    with pytest.raises(ValueError):
        UnitRegistry.parse("mm")
    with pytest.raises(ValueError):
        UnitRegistry.parse("10 mm/s")
    with pytest.raises(ValueError):
        UnitRegistry.parse("10 unknown")

def test_convert_length():
    assert UnitRegistry.convert(1.0, "in", "mm") == pytest.approx(25.4)
    assert UnitRegistry.convert(25.4, "mm", "in") == pytest.approx(1.0)
    assert UnitRegistry.convert(2.0, "inches", "inch") == pytest.approx(2.0)
    assert UnitRegistry.convert(50.8, "mm", "inches") == pytest.approx(2.0)

def test_convert_angle():
    assert UnitRegistry.convert(180.0, "deg", "rad") == pytest.approx(math.pi)
    assert UnitRegistry.convert(math.pi, "rad", "deg") == pytest.approx(180.0)
    assert UnitRegistry.convert(90.0, "degree", "degrees") == pytest.approx(90.0)

def test_convert_invalid_mismatch():
    with pytest.raises(ValueError):
        UnitRegistry.convert(10.0, "mm", "deg")
    with pytest.raises(ValueError):
        UnitRegistry.convert(10.0, "rad", "in")

def test_parse_to():
    assert UnitRegistry.parse_to("1 in", "mm") == pytest.approx(25.4)
    assert UnitRegistry.parse_to("180deg", "rad") == pytest.approx(math.pi)
    with pytest.raises(ValueError):
        UnitRegistry.parse_to("180deg", "mm")
