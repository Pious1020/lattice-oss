"""32,768 is not enough either. The same defect, one level up, with the number to prove it.

Measured 2026-08-06 on the unseen Geneva indexer, run 10, verbatim from the run log:

    GeminiTruncatedResponseError: Gemini output was truncated: the completion stopped on
    its token limit after 3354 characters of partial output (output_tokens=32763,
    answer=1307, thinking=31456; requested max_tokens=32768)

Thinking took 31,456 of 32,768 and the answer got 1,307 tokens. A retaining circlip produced
no source at all.

THIS IS THE THIRD TIME TODAY AND THE THIRD SIZE. It was 8,192 in the morning, where thinking
measured 7,864 and the answer got 324. `9d2763b35` raised it to 32,768 on a rule I stated
there: size the flat term from the LARGEST thinking spend seen, not the smallest. Then I
sized it from 7,864 -- four times a figure measured on a SHORT prompt -- and an authoring
prompt is not short.

The rule was right and I applied it to the wrong measurement. 31,456 is what thinking costs
on a real authoring call, so that is the number this budget must clear, and it must clear it
by enough that the answer is not what gets squeezed.

WHY NOT SIMPLY THE CEILING. 65,536 is the provider's limit, so nothing above it is
requestable, and every token of headroom here is one the model may spend thinking rather
than answering. But a budget that leaves 1,307 tokens for a CAD module is not a budget at
all -- the authored source of a Geneva star wheel is 64 lines -- and the only lever this
layer has is the ceiling. Take it, and record that the real fix is a lower thinking level on
the authoring call, which needs a per-call override the bounded transport does not carry.
"""

from __future__ import annotations

from agent_orchestrator.generated_cad import HIGH_THINKING_OUTPUT_TOKENS

# From the run 10 truncation line above.
MEASURED_AUTHORING_THINKING = 31_456
MEASURED_TRUNCATED_ANSWER = 1_307
PROVIDER_CEILING = 65_536


def test_the_budget_clears_the_thinking_an_authoring_call_actually_spends():
    """The defect: 31,456 of 32,768 went to thinking and a part produced no source."""

    assert HIGH_THINKING_OUTPUT_TOKENS > MEASURED_AUTHORING_THINKING


def test_what_is_left_is_a_usable_answer_not_a_remainder():
    """1,307 tokens is not a CAD module. A Geneva star wheel's source is 64 lines."""

    for_the_answer = HIGH_THINKING_OUTPUT_TOKENS - MEASURED_AUTHORING_THINKING

    assert for_the_answer > MEASURED_TRUNCATED_ANSWER * 10


def test_it_does_not_exceed_what_the_provider_will_accept():
    """A budget above the ceiling is refused at the transport, which is worse than tight."""

    assert HIGH_THINKING_OUTPUT_TOKENS <= PROVIDER_CEILING
