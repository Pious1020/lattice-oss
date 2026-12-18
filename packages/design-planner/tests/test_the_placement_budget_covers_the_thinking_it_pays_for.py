"""The flat part of the placement budget has to cover thinking, and 4,096 does not.

Measured 2026-08-06 on the 311-piece V8. The run built and verified 290 parts and produced
no assembly verdict:

    placement unavailable: Gemini output was truncated: the completion stopped on its
    token limit after 65994 characters of partial output (output_tokens=25551)

TWO NUMBERS FROM THAT LINE, both measured:

    65,994 characters of answer  /  25,551 tokens  =  2.58 bytes per token
    25,551 tokens  /  311 parts  =  82 tokens per placement record

The answer was never the problem. At 82 tokens a record the slope of 170 is more than
double what the answer actually costs, and the whole 311-part answer fits in 25,551 tokens
against a budget of 4096 + 311*170 = 56,966.

WHAT EXHAUSTED IT. `_result` sums candidatesTokenCount, thoughtsTokenCount and
toolUsePromptTokenCount into the reported figure, so a provider that omits the thinking
count from a truncated response reports the answer alone. 56,966 - 25,551 = 31,415 tokens
unaccounted for, which is thinking. That step is INFERRED, not measured -- the old message
did not print the requested budget, and could not distinguish this from a budget that never
reached the provider. The message now prints both, so the next truncation settles it.

Either way this constant is wrong. `_PLACEMENT_BUDGET_BASE_TOKENS` is the flat cost that
does not scale with the part count, thinking is explicitly named in its own comment as part
of what it covers, and it was sized at 4,096 from a measurement of 1,145 thinking tokens
taken on a small call. A 311-part layout is not that call. The flat term has to be sized
from the largest thinking spend seen, not the smallest.

THE CEILING THIS LEAVES, stated rather than discovered later. The provider ceiling is
65,536. With thinking at 31,415 and the answer at 82 tokens a part, the largest assembly
that can be posed in one call is about (65,536 - 31,415) / 82 = 416 parts. The V8 at 311
fits. A 500-piece assembly does not, and will truncate with a message that now says so
exactly.
"""

from __future__ import annotations

from design_planner import spatial_placement
from design_planner.spatial_placement import (
    PLACEMENT_MAX_OUTPUT_TOKENS,
    placement_token_budget,
)

# Both taken off the run-11 truncation line quoted above.
V8_PIECES = 311
# A LOWER BOUND, not the answer's size. 25,551 bought a PARTIAL answer -- the call was
# cut off mid-record -- so the complete one costs more than this and the margin below is
# not decoration.
PARTIAL_ANSWER_TOKENS = 25_551
# 56,966 asked minus 25,551 of answer. INFERRED -- see the module docstring.
INFERRED_THINKING_TOKENS = 31_415
# The answer was cut off, so the budget has to clear the partial by a real margin rather
# than tie it. A budget that exactly equals partial + thinking truncates in the same place.
_ANSWER_HEADROOM = 1.25


def test_the_v8_fits_its_answer_and_its_thinking_in_one_budget():
    """The failure this reproduces: 290 parts verified and no verdict."""

    budget = placement_token_budget(V8_PIECES)
    for_the_answer = budget - INFERRED_THINKING_TOKENS

    assert for_the_answer >= PARTIAL_ANSWER_TOKENS * _ANSWER_HEADROOM, (
        f"{V8_PIECES} parts were given {budget} tokens, leaving {for_the_answer} for an "
        f"answer whose truncated prefix already cost {PARTIAL_ANSWER_TOKENS}"
    )


def test_the_flat_term_alone_covers_the_measured_thinking():
    """Thinking does not scale with the part count, so the flat term must carry it.

    Pinned on the constant rather than only on the total, because a slope large enough to
    hide a too-small base would pass the test above and truncate a 40-part assembly.
    """

    assert spatial_placement._PLACEMENT_BUDGET_BASE_TOKENS >= INFERRED_THINKING_TOKENS


def test_a_small_assembly_gains_the_same_headroom():
    """Thinking is a flat cost, so a 9-piece enclosure is exposed to it identically.

    The 9-piece truncation that produced `_PLACEMENT_MIN_OUTPUT_TOKENS` was this same
    defect at the other end of the scale, and was patched with a floor equal to the
    inherited default rather than by sizing the flat term.
    """

    assert placement_token_budget(9) >= INFERRED_THINKING_TOKENS + 9 * 170


def test_the_budget_still_only_ever_grows():
    """The rule the previous fix wrote down, checked against this one."""

    for count in (1, 9, 40, 163, 311, 416):
        assert placement_token_budget(count) >= 32_768


def test_the_provider_ceiling_is_still_the_last_word():
    """An assembly too large to pose must reach a stated refusal, not a bad request."""

    assert placement_token_budget(4_096) == PLACEMENT_MAX_OUTPUT_TOKENS
    assert placement_token_budget(1_000_000) == PLACEMENT_MAX_OUTPUT_TOKENS
