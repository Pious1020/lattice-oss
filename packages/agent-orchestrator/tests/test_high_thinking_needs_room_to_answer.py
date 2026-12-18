"""A budget sized for medium thinking does not survive high thinking.

Measured 2026-08-06, verbatim from a live run minutes after every tier moved to
thinking=high:

    GeminiTruncatedResponseError: Gemini output was truncated: the completion stopped on
    its token limit after 915 characters of partial output (output_tokens=8188,
    answer=324, thinking=7864; requested max_tokens=8192)

THINKING TOOK 96% OF THE BUDGET. The answer got 324 tokens. That split is only visible
because the truncation message was changed the same day to print it; the old message said
`output_tokens=8188` and nothing else, and the same failure would have read as "the model
wrote too much".

The consequence was not one part. In the first 25 parts of that run, 16 failed with

    generated-CAD recipe selection is not_attempted: invalid_selection_output;
    recipe_id=none; missing_keys=none

which is the same defect at the selection call: `max_tokens=min(max_tokens, 8_192)`, and
high thinking spends most of 8,192 before the selection object begins.

THE OLD TIER MAP WAS NOT ARBITRARY. It read "cheap and mid work carries medium", and this
is the reason -- the small-budget calls cannot afford high thinking. Moving them to high is
an owner directive, so the budgets move with them rather than the directive being quietly
reverted. Gemini charges thinking against `max_output_tokens`, so a call at high thinking
needs headroom for reasoning it did not need at medium.

These are not "unlimited". The provider ceiling is 65,536 and a real selection object is a
few hundred tokens; the room is for the reasoning in front of it.
"""

from __future__ import annotations

import pathlib
import re

from agent_orchestrator.generated_cad import HIGH_THINKING_OUTPUT_TOKENS

SOURCE = pathlib.Path(__file__).resolve().parents[1] / "agent_orchestrator/generated_cad.py"

# Measured on the run above: thinking spent this much before emitting any answer, on a
# SHORT prompt. It is a floor on what high thinking costs, not a typical figure.
MEASURED_HIGH_THINKING_TOKENS = 7_864


def test_the_budget_clears_measured_thinking_with_room_for_an_answer():
    """8,192 did not, and 16 of the first 25 parts of a live run were lost to it.

    Thinking scales with the question, not with the answer, and 7,864 was measured on a
    short one. A budget that merely EXCEEDS it still truncates the moment the prompt grows,
    which is exactly what 8,192 did: it cleared 7,864 by 328 tokens and produced 324.
    """

    assert HIGH_THINKING_OUTPUT_TOKENS >= MEASURED_HIGH_THINKING_TOKENS * 4


def test_the_budget_stays_under_the_provider_ceiling():
    """A budget above the ceiling is refused at the transport, which is worse."""

    assert HIGH_THINKING_OUTPUT_TOKENS <= 65_536


def test_no_literal_budget_was_left_behind():
    """The constant is worthless if a call site still carries its own number.

    Both sites were the same 8,192 written twice. Two copies of one bound is how this
    repository's most-found bug starts, and the second copy is the one nobody updates.
    """

    # Comments are stripped first: this module QUOTES the failing error string, which
    # contains "requested max_tokens=8192", and a scan that counted it would fail forever
    # on its own evidence.
    text = "\n".join(
        line for line in SOURCE.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    literals = [
        int(match.group(1).replace("_", ""))
        for match in re.finditer(r"max_tokens=(?:min\()?(?:max_tokens, )?(\d[\d_]*)", text)
    ]

    assert not literals, f"literal output budgets left at call sites: {sorted(set(literals))}"
