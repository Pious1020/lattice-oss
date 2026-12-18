import pytest
from design_state.dimension import parse_dimension

def test_parse_dimension_success():
    # Test different units and case-insensitivity, spaces
    d1 = parse_dimension("12mm")
    assert d1.value == 12.0
    assert d1.unit == "mm"
    assert d1.source == "12mm"
    assert str(d1) == "12mm"
    assert d1.to_mm() == 12.0

    d2 = parse_dimension("0.5 in")
    assert d2.value == 0.5
    assert d2.unit == "in"
    assert d2.source == "0.5 in"
    assert str(d2) == "0.5 in"
    assert d2.to_mm() == 12.7

    d3 = parse_dimension("20MIL")
    assert d3.value == 20.0
    assert d3.unit == "MIL"
    assert d3.source == "20MIL"
    assert str(d3) == "20MIL"
    assert pytest.approx(d3.to_mm()) == 0.508

    d4 = parse_dimension("90 deg")
    assert d4.value == 90.0
    assert d4.unit == "deg"
    assert d4.source == "90 deg"
    assert str(d4) == "90 deg"
    with pytest.raises(ValueError, match="cannot be converted"):
        d4.to_mm()

def test_parse_dimension_failure():
    with pytest.raises(ValueError):
        parse_dimension("12abc")
    with pytest.raises(ValueError):
        parse_dimension("abc")
    with pytest.raises(ValueError):
        parse_dimension("12")
    with pytest.raises(ValueError):
        parse_dimension("")
