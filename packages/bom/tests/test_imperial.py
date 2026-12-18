from __future__ import annotations

from bom.fasteners import JointStack
from bom.imperial import (
    THREADS_IMPERIAL,
    clearance_hole_imperial,
    in_to_mm,
    mm_to_in,
    nearest_metric_equivalent,
    select_screw_length_imperial,
)


def test_imperial_table_sanity():
    assert "4-40" in THREADS_IMPERIAL
    assert "6-32" in THREADS_IMPERIAL
    assert "8-32" in THREADS_IMPERIAL
    assert "10-24" in THREADS_IMPERIAL
    assert "1/4-20" in THREADS_IMPERIAL
    assert THREADS_IMPERIAL["1/4-20"][0] == 6.35
    assert THREADS_IMPERIAL["4-40"][1] == 0.635


def test_conversions():
    assert in_to_mm(1.0) == 25.4
    assert mm_to_in(25.4) == 1.0
    assert in_to_mm(0.5) == 12.7


def test_clearance_hole_imperial():
    assert clearance_hole_imperial("6-32", "close") == 3.7
    assert clearance_hole_imperial("6-32", "normal") == 4.0
    assert clearance_hole_imperial("1/4-20", "close") == 6.8
    assert clearance_hole_imperial("1/4-20", "normal") == 7.1


def test_nearest_metric_equivalent():
    # 4-40 major dia is 2.845. M3 is 3.0 (diff 0.155), M2.5 is 2.5 (diff 0.345)
    assert nearest_metric_equivalent("4-40") == "M3"
    # 6-32 major dia is 3.505. M3 is 3.0 (diff 0.505), M4 is 4.0 (diff 0.495)
    assert nearest_metric_equivalent("6-32") == "M4"
    # 8-32 major dia is 4.166. M4 is 4.0 (diff 0.166), M5 is 5.0 (diff 0.834)
    assert nearest_metric_equivalent("8-32") == "M4"
    # 1/4-20 major dia is 6.35. M6 is 6.0 (diff 0.35)
    assert nearest_metric_equivalent("1/4-20") == "M6"


def test_select_screw_length_imperial():
    # 6-32 pitch is 0.794. min engagement = 3 * 0.794 = 2.382
    stack = JointStack(layers_mm=[5.0], thread_engagement_target_mm=10.0)
    # lo = 5.0 + 2.382 = 7.382 mm
    # hi = 5.0 + 10.0 = 15.0 mm
    # standard lengths in mm: [6.35, 9.525, 12.7, 15.875, 19.05, 25.4]
    # first length between 7.382 and 15.0 is 9.525 (3/8")
    import pytest
    assert select_screw_length_imperial(stack, "6-32") == pytest.approx(9.525)
    
    # Needs at least 5.0 + 2.382 = 7.382 engagement, but target max depth is 1.0 (hi = 6.0).
    # Since hi < lo, and lengths won't fit, it should return None.
    stack_too_shallow = JointStack(layers_mm=[5.0], thread_engagement_target_mm=1.0)
    assert select_screw_length_imperial(stack_too_shallow, "6-32") is None
    
    # 1/4-20 pitch is 1.27. min engagement = 3 * 1.27 = 3.81
    # lo = 10.0 + 3.81 = 13.81
    # hi = 10.0 + 10.0 = 20.0
    # standard lengths in mm: [6.35, 9.525, 12.7, 15.875, 19.05, 25.4]
    # first length between 13.81 and 20.0 is 15.875 (5/8")
    stack2 = JointStack(layers_mm=[10.0], thread_engagement_target_mm=10.0)
    assert select_screw_length_imperial(stack2, "1/4-20") == pytest.approx(15.875)
