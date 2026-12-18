"""A truncation must say which budget it exhausted, not only how much it spent.

Measured 2026-08-06. The 311-piece V8 run built and verified 290 parts and produced no
assembly verdict, because placement came back with:

    placement unavailable: Gemini output was truncated: the completion stopped on its
    token limit after 65994 characters of partial output (output_tokens=25551)

That message cannot be diagnosed. `placement_token_budget(311)` returns 4096 + 311*170 =
56,966, and even its floor is 32,768, so the number reported is under HALF of the smallest
budget that call could have asked for. Two different defects produce exactly this text:

  * the budget never reached the provider, and something capped the request at 25,551
  * the budget did reach it, and thinking spent the rest before the answer ran out

The two need opposite fixes -- one is a wiring bug, the other calls for a lower thinking
level -- and the message distinguishes them not at all. Reading the code cannot settle it
either: `_result` is a staticmethod that never sees `max_tokens`, so the one number that
separates the two cases is not in scope at the point of the raise.

`output_tokens` is a SUM: candidatesTokenCount + thoughtsTokenCount + toolUsePromptTokenCount.
A provider that omits `thoughtsTokenCount` from a truncated response therefore reports only
the answer, and the missing thinking is invisible. So the split has to be shown too, and an
absent thinking count has to read as absent rather than as zero.
"""

from __future__ import annotations

import pytest

from model_router.clients.gemini_client import GeminiTruncatedResponseError

from test_gemini_client import _model


def _truncated(candidates: int, thoughts: int | None, text: str = "x" * 40) -> dict[str, object]:
    usage: dict[str, object] = {"promptTokenCount": 900, "candidatesTokenCount": candidates}
    if thoughts is not None:
        usage["thoughtsTokenCount"] = thoughts
    return {
        "candidates": [
            {"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": text}]}}
        ],
        "usageMetadata": usage,
    }


def test_the_message_names_the_budget_that_was_requested():
    """The one number that separates a wiring bug from an honest overrun."""

    model = _model(lambda _r: _truncated(25_551, None), max_retries=0)

    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        model.complete_structured("place these", {"type": "object"}, 56_966)

    assert "56966" in str(excinfo.value), (
        "a truncation that does not name its own budget cannot be diagnosed: "
        f"{excinfo.value}"
    )


def test_an_absent_thinking_count_reads_as_unreported_not_as_zero():
    """Silence from the provider is not a measurement of zero.

    This is the whole ambiguity. If thinking is unreported and the message shows the
    spend as a bare total, a reader concludes the budget did not arrive.
    """

    model = _model(lambda _r: _truncated(25_551, None), max_retries=0)

    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        model.complete_structured("place these", {"type": "object"}, 56_966)

    message = str(excinfo.value)
    assert "thinking=unreported" in message, message
    assert "thinking=0" not in message


def test_a_reported_thinking_count_is_shown_against_the_answer():
    """When the provider does report it, the split settles the question outright."""

    model = _model(lambda _r: _truncated(25_551, 31_415), max_retries=0)

    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        model.complete_structured("place these", {"type": "object"}, 56_966)

    message = str(excinfo.value)
    assert "thinking=31415" in message, message
    assert "answer=25551" in message, message


def test_the_remedy_and_the_partial_text_rule_are_unchanged():
    """Both halves of the existing contract survive the added detail."""

    partial = '{"placements": [{"part_key": "cyl'
    model = _model(lambda _r: _truncated(25_551, None, partial), max_retries=0)

    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        model.complete_structured("place these", {"type": "object"}, 56_966)

    message = str(excinfo.value)
    assert "thinking_level" in message
    assert "max_tokens" in message
    assert partial not in message


def test_a_plain_completion_still_names_its_own_budget():
    """`complete` is the other door onto the same raise, and takes its own budget."""

    model = _model(lambda _r: _truncated(1_000, None), max_retries=0)

    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        model.complete("hi", 2_048)

    assert "2048" in str(excinfo.value)
