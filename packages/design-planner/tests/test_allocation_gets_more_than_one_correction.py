"""A rejected allocation must get more than one chance to act on its rejection.

WHY THIS FILE EXISTS
`allocate_dimensions` gave the model two attempts. The first is the original ask; the
second is the only one that has ever seen a rejection. So the model gets exactly ONE
correction, and if that correction is imperfect the whole design dies before a single
solid is authored.

Measured on `bench-72-20260803-010505`, three of ten designs lost every part this way --
29 parts, against 20 lost to publication refusal across the other seven designs:

    bookshelf  returned 1 of 6 parts, missing 5 keys. 4691 and 4630 output tokens, so
               not truncation: a 19-part gearbox allocates inside that budget.
    gearbox    split one planned part in two -- missing
               `input-shaft-deep-groove-ball-bearing`, unexpected `input-shaft-bearing-a`
               and `input-shaft-bearing-b`. One bearing at each end of a shaft is correct
               engineering; the contract wants the planner's key verbatim.
    turbine    wrote prose where arithmetic was required, on ONE feature of ONE part:
               "matches turbine shaft diameter of 40 mm for interference fit". Six parts
               discarded for it.

Every one of those rejections was accurate and specific, and `_rejection_detail` puts all
of them in the prompt. The channel is not the problem any more -- the budget of attempts
is. Each retry also carries the accumulated rejections, so a third attempt sees strictly
more than the second did.

The cost is bounded and only paid on the failing path: an allocation call measured 3108
in / 4691 out tokens, so two further attempts are cents against a design that otherwise
produces nothing at all.

This is NOT a claim that more attempts always converge. The gearbox disagreement is
semantic and may never resolve. It is a claim that one correction is too few to find out.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from design_planner.dimensional_allocation import (
    AllocationUnavailable,
    allocate_dimensions,
)

_PARTS = [{"key": "left-panel", "name": "Left Panel"}]

_GOOD = {
    "parts": [
        {
            "part_key": "left-panel",
            "part_name": "Left Panel",
            "dimensions": [
                {
                    "axis": axis,
                    "value_mm": value,
                    "basis": "stated",
                    "derivation": f"{value:g} = {value:g} (stated in the request)",
                }
                for axis, value in (("x", 100.0), ("y", 50.0), ("z", 18.0))
            ],
            "features": [],
            "geometric_description": "flat rectangular plate",
            "manufacturing_process": "milled",
            "manufacturing_process_derivation": "milled stated in the request",
            "material": "6061-T6 aluminum",
            "material_derivation": "6061-T6 aluminum stated in the request",
        }
    ]
}

# The real shape of the bookshelf failure: a VALID allocation that covers the wrong part.
# An empty list would be rejected by the schema instead and would exercise a different
# retry branch, so the reproduction has to carry a well-formed part with the wrong key.
_MISSES_COVERAGE = {
    "parts": [
        {
            **_GOOD["parts"][0],
            "part_key": "some-other-panel",
            "part_name": "Some Other Panel",
        }
    ]
}


class _Model:
    """Fails a stated number of times, then allocates correctly.

    Records every prompt so a test can assert the rejection actually reached the model,
    rather than assuming the retry loop passed it along.
    """

    structured_output_version = 1

    def __init__(self, failures: int) -> None:
        self._remaining = failures
        self.prompts: list[str] = []

    def complete_structured(
        self, prompt: str, schema: Any, max_tokens: int = 32_768
    ) -> str:  # noqa: ARG002
        self.prompts.append(prompt)
        if self._remaining > 0:
            self._remaining -= 1
            return json.dumps(_MISSES_COVERAGE)
        return json.dumps(_GOOD)


def test_one_bad_answer_still_allocates() -> None:
    """The case that already worked: one rejection, one correction, done."""

    model = _Model(failures=1)

    allocation = allocate_dimensions(model, "a shelf", _PARTS)

    assert [part.part_key for part in allocation.parts] == ["left-panel"]
    assert len(model.prompts) == 2


def test_a_model_that_needs_two_corrections_is_not_abandoned() -> None:
    """The reproduction. Two bad answers must not end the design.

    All three lost designs failed on their second attempt, which was their first and only
    correction. This is the case that decides whether a design survives to authoring.
    """

    model = _Model(failures=2)

    allocation = allocate_dimensions(model, "a shelf", _PARTS)

    assert [part.part_key for part in allocation.parts] == ["left-panel"]
    assert len(model.prompts) == 3


def test_each_retry_carries_the_rejection_that_caused_it() -> None:
    """A further attempt is only worth paying for if it is told what was wrong.

    Asserts against the real prompts the loop built, so a retry that silently resent the
    original ask would fail here rather than look like a free extra chance.
    """

    model = _Model(failures=2)

    allocate_dimensions(model, "a shelf", _PARTS)

    assert "REJECTED" not in model.prompts[0]
    assert "cover every part exactly once" in model.prompts[1]
    assert model.prompts[2].count("REJECTED") >= 2, model.prompts[2][-400:]


def test_a_model_that_never_complies_still_fails_closed() -> None:
    """The budget must stay finite. An endlessly wrong model is still a refusal."""

    model = _Model(failures=99)

    with pytest.raises(AllocationUnavailable) as caught:
        allocate_dimensions(model, "a shelf", _PARTS)

    assert "cover every part exactly once" in str(caught.value)


def test_the_attempt_budget_is_bounded() -> None:
    """Pins the ceiling, so a later change cannot turn a failure into a spend spiral.

    An allocation call measured 3108 in / 4691 out tokens. The budget buys corrections
    for a design that would otherwise produce nothing; it must not become a loop.
    """

    model = _Model(failures=99)

    with pytest.raises(AllocationUnavailable):
        allocate_dimensions(model, "a shelf", _PARTS)

    assert 3 <= len(model.prompts) <= 5, len(model.prompts)
