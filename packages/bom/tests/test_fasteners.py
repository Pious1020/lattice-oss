from bom import JointStack, clearance_hole, required_length, select_screw_length


def test_clearance_holes_match_iso273():
    assert clearance_hole("M2.5") == 2.9
    assert clearance_hole("M2.5", fit="close") == 2.7
    assert clearance_hole("M4") == 4.5


def test_screw_length_for_camera_stack():
    # 4mm plate + 1.6mm PCB, landing in a 3.4mm M2.5 heat-set insert
    stack = JointStack(layers_mm=[4.0, 1.6], thread_engagement_target_mm=3.4)
    lo, hi = required_length(stack, "M2.5")
    assert lo == 5.6 + 3 * 0.45  # grip + 3 threads
    assert hi == 9.0
    assert select_screw_length(stack, "M2.5") == 8.0


def test_impossible_stack_returns_none():
    # 2mm of thread available but a 60mm stack: no standard length fits window
    stack = JointStack(layers_mm=[60.0], thread_engagement_target_mm=0.5)
    assert select_screw_length(stack, "M3") is None
