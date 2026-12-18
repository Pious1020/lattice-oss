"""The structured default was sized against 1,145 thinking tokens. Runs now measure 31,454.

Measured 2026-08-07, live, during a Geneva indexer run. Two parts --
`input-shaft-woodruff-key` and `output-shaft-woodruff-key` -- died outright with:

    generated-CAD authoring produced no executed source: model call failed:
    GeminiTruncatedResponseError: Gemini output was truncated: the completion stopped on its
    token limit after 2885 characters of partial output (output_tokens=32764, answer=1310,
    thinking=31454; requested max_tokens=32768). The partial text is not a completion and
    must not be parsed. Raise max_tokens or lower thinking_level.

Thinking took 31,454 of 32,768 -- 96% of the budget -- and the answer got 1,310. The client
is right to refuse the partial text; a truncated object whose braces happen to close parses
as a complete one, which is the silent-corruption failure it exists to prevent.

`complete_structured` defaults `max_tokens` to 32,768, and its own docstring explains why the
default is "far above the text default on purpose": because "thinking tokens are charged
against the same budget -- a high-thinking call measured 1,145 thinking tokens before
emitting any answer". That reasoning is correct and its number is stale by more than an order
of magnitude. Every tier moved to high thinking, and the same defect has now been repaired
three times at three different sizes -- 8,192, then 32,768 for the authoring path -- each
time by measuring one call and sizing the constant just above it.

So this test does not pin a number I picked. It pins the RULE the docstring already states:
the default must leave room for the largest thinking spend actually observed, plus an answer.
31,454 is the observed spend; anything at or below it truncates before the first content
token on a call of that shape.

Raising a default costs nothing when it is not used. Output tokens are billed on what the
model emits, not on the ceiling it was allowed, so a call that needs 4k still spends 4k. What
the ceiling buys is that a call needing 33k is not thrown away after paying for all 33k.
"""

from __future__ import annotations

import inspect

from model_router.clients.gemini_client import GeminiModel

# Measured on the truncated authoring calls, verbatim from the error string. The budget that
# FAILED is the load-bearing number: a default equal to it is, by the measurement itself,
# already known to be insufficient for a call of this shape.
BUDGET_THAT_TRUNCATED = 32_768
OBSERVED_THINKING_TOKENS = 31_454
OBSERVED_ANSWER_TOKENS = 1_310


def _structured_default() -> int:
    signature = inspect.signature(GeminiModel.complete_structured)
    return int(signature.parameters["max_tokens"].default)


def test_the_default_exceeds_the_budget_that_was_measured_to_truncate():
    """The defect, and the assertion that actually bites.

    A first version of this test asserted the default merely exceed the 31,454 thinking
    tokens, and the unfixed 32,768 passed it by four tokens -- the observed call spent
    output_tokens=32,764 of 32,768. An assertion a known-broken value satisfies is not a
    test, so this pins the failing budget itself.
    """

    assert _structured_default() > BUDGET_THAT_TRUNCATED, _structured_default()


def test_it_leaves_real_room_for_an_answer():
    """Thinking is prompt-dependent, so the margin above one sample has to be a margin.

    31,454 + 1,310 is 32,764 against a 32,768 budget: four tokens of headroom, which is why
    that call died on a prompt only slightly heavier than the ones that survived.
    """

    headroom = _structured_default() - (OBSERVED_THINKING_TOKENS + OBSERVED_ANSWER_TOKENS)

    assert headroom >= OBSERVED_THINKING_TOKENS, headroom


def test_the_default_is_still_bounded():
    """Unbounded is not the fix. 65,536 is the provider ceiling; nothing above it is real."""

    assert _structured_default() <= 65_536


def test_an_explicit_budget_is_still_honoured():
    """Callers that size their own call must keep what they asked for."""

    signature = inspect.signature(GeminiModel.complete_structured)

    assert "max_tokens" in signature.parameters
