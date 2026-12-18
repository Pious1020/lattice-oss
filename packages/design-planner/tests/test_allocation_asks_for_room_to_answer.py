"""Allocation must state a token budget, like placement already does.

Measured 2026-08-06 on a full V8 run that never built a single part:

    plan: 23 part designs, 228 pieces, 8 interfaces
    GeminiTruncatedResponseError: Gemini output was truncated: the completion stopped
    on its token limit after 217465 characters of partial output (output_tokens=32753)

32,753 is the 32,768 default that `complete_structured` hands a caller who states
nothing. 1a16b68b, dd08ea831 and 402eec0b7 fixed exactly this for PLACEMENT and never
checked the other callers. `dimensional_allocation.py:784` calls
`complete_structured(prompt, schema)` with no budget at all.

COUNT ALONE DOES NOT PREDICT IT, which is why this is headroom rather than arithmetic.
Run 6 allocated 24 designs and run 9 allocated 28, both inside the same default; this run
died on 23. The response carries a derivation string per axis per part, and how much prose
a model spends on "740 - 25 = 715" varies far more than the part count does.

So the budget scales with the design count AND floors well above the value that failed,
and the cap is the provider ceiling so an assembly too large to allocate reaches a stated
refusal rather than a transport error.
"""

from __future__ import annotations

import pytest

from design_planner.dimensional_allocation import allocation_token_budget

INHERITED_DEFAULT = 32_768
MEASURED_FAILURE = 32_753


@pytest.mark.parametrize("designs", [1, 6, 20, 23, 28, 36])
def test_every_realistic_decomposition_gets_more_than_the_value_that_failed(designs):
    """23 designs died at 32,753. Nothing may be offered that little again."""

    assert allocation_token_budget(designs) > MEASURED_FAILURE
    assert allocation_token_budget(designs) >= INHERITED_DEFAULT


def test_a_bigger_decomposition_gets_a_bigger_budget():
    """A 36-design engine has more to say than a 6-design bracket."""

    assert allocation_token_budget(36) > allocation_token_budget(6)


def test_the_budget_stays_inside_the_provider_ceiling():
    """Above the ceiling the call is refused at the transport, which is not a verdict."""

    from design_planner.dimensional_allocation import ALLOCATION_MAX_OUTPUT_TOKENS

    assert allocation_token_budget(10_000) == ALLOCATION_MAX_OUTPUT_TOKENS
    assert ALLOCATION_MAX_OUTPUT_TOKENS <= 65_536


def test_the_allocator_actually_states_it():
    """A budget nothing passes is a number in a file.

    Checked at the call site because this defect was a MISSING ARGUMENT, not a wrong one,
    and three of tonight's wiring errors were found only by looking at what the caller
    really does.
    """

    import inspect

    from design_planner import dimensional_allocation

    source = inspect.getsource(dimensional_allocation.allocate_dimensions)
    assert "allocation_token_budget" in source, (
        "allocate_dimensions does not state a budget, so it inherits 32,768"
    )
