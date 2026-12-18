from bom.fasteners import HEAT_SET_INSERTS, JointStack, clearance_hole
from bom.select import convert_thread, select_fastener


def test_select_fastener_insert():
    # M3 through 3mm plate + insert -> valid length
    engagement = HEAT_SET_INSERTS["M3"][0]  # 3.8
    stack = JointStack(layers_mm=[3.0], thread_engagement_target_mm=engagement)
    callout = select_fastener(stack, "M3")
    assert callout is not None
    assert callout["thread"] == "M3"
    # min required length = 3.0 + (3 * 0.5) = 4.5
    # max required length = 3.0 + 3.8 = 6.8
    # shortest standard length in [4, 5, 6, ...] is 5.0
    assert callout["length_mm"] == 5.0


def test_select_fastener_with_washer():
    # with_washer changes selected length when marginal
    engagement = HEAT_SET_INSERTS["M3"][0]
    stack = JointStack(layers_mm=[2.5], thread_engagement_target_mm=engagement)

    callout_no = select_fastener(stack, "M3", with_washer=False)
    assert callout_no is not None
    # without washer: grip = 2.5
    # min length = 2.5 + 1.5 = 4.0
    assert callout_no["length_mm"] == 4.0

    callout_yes = select_fastener(stack, "M3", with_washer=True)
    assert callout_yes is not None
    # with washer: thickness = 0.5 -> grip = 3.0
    # min length = 3.0 + 1.5 = 4.5 -> standard is 5.0
    assert callout_yes["length_mm"] == 5.0


def test_convert_thread():
    # M3->M4 conversion updates length + implies new clearance dia
    engagement_m3 = HEAT_SET_INSERTS["M3"][0]
    stack_m3 = JointStack(layers_mm=[2.5], thread_engagement_target_mm=engagement_m3)
    callout = select_fastener(stack_m3, "M3")
    assert callout is not None

    engagement_m4 = HEAT_SET_INSERTS["M4"][0]  # 4.7
    stack_m4 = JointStack(layers_mm=[2.5], thread_engagement_target_mm=engagement_m4)

    new_callout = convert_thread(callout, "M4", stack_m4)
    assert new_callout is not None
    assert new_callout["thread"] == "M4"
    assert new_callout["head"] == callout["head"]

    # M4 pitch = 0.7, 3 threads = 2.1
    # min length = 2.5 + 2.1 = 4.6 -> shortest standard is 5.0
    assert new_callout["length_mm"] == 5.0
    assert clearance_hole("M4") == 4.5


def test_impossible_stack():
    # impossible stack -> None
    stack = JointStack(layers_mm=[100.0], thread_engagement_target_mm=1.0)
    callout = select_fastener(stack, "M3")
    assert callout is None
