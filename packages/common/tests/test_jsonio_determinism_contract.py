import pytest
from common import jsonio


def test_sorted_keys():
    # Test sorted keys: nested dictionaries with different insertion orders
    data_a = {"b": 2, "a": {"d": 4, "c": 3}}
    data_b = {"a": {"c": 3, "d": 4}, "b": 2}
    
    serialized_a = jsonio.dumps(data_a)
    serialized_b = jsonio.dumps(data_b)
    
    assert serialized_a == serialized_b
    # Verify that the keys are lexicographically sorted in the output
    assert '"a":' in serialized_a
    assert '"b":' in serialized_a
    assert serialized_a.index('"a":') < serialized_a.index('"b":')


def test_normalized_negative_zero():
    # Test normalized negative zero: -0.0 should be converted/serialized to 0.0
    data_neg = {"val": -0.0}
    data_pos = {"val": 0.0}
    
    assert jsonio.dumps(data_neg) == jsonio.dumps(data_pos)
    
    # Test nested array and deep structures
    assert jsonio.dumps([-0.0]) == jsonio.dumps([0.0])
    assert jsonio.dumps({"x": [-0.0, {"y": -0.0}]}) == jsonio.dumps({"x": [0.0, {"y": 0.0}]})


def test_float_rounding():
    # Test float rounding: rounded to 9 decimal places
    # 1.0000000001 -> 1.0
    # 1.2345678901 -> 1.23456789
    # 1.2345678909 -> 1.234567891
    assert jsonio.dumps(1.0000000001) == jsonio.dumps(1.0)
    assert jsonio.dumps(1.2345678901) == jsonio.dumps(1.23456789)
    assert jsonio.dumps(1.2345678909) == jsonio.dumps(1.234567891)
    
    # Test rounding inside lists and dicts
    assert jsonio.dumps({"a": [1.0000000001]}) == jsonio.dumps({"a": [1.0]})


def test_non_finite_rejection():
    # Test non-finite rejection: math.inf, -math.inf, math.nan should raise ValueError
    with pytest.raises(ValueError, match="non-finite float in state"):
        jsonio.dumps(float("inf"))
        
    with pytest.raises(ValueError, match="non-finite float in state"):
        jsonio.dumps(float("-inf"))
        
    with pytest.raises(ValueError, match="non-finite float in state"):
        jsonio.dumps(float("nan"))
        
    with pytest.raises(ValueError, match="non-finite float in state"):
        jsonio.dumps({"nested": [1.0, float("inf")]})
