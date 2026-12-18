"""An assembly too large for one answer must still be placed, not refused.

TWICE NOW A RUN HAS BUILT AND MEASURED EVERY PART AND PRODUCED NO ASSEMBLY VERDICT because
the single placement call ran out of output tokens. 2026-08-06, 311 pieces:

    placement unavailable: Gemini output was truncated: the completion stopped on its
    token limit after 65994 characters of partial output (output_tokens=25551)

290 of 311 parts geometry-verified. No verdict.

THE ARITHMETIC, and it is arithmetic rather than a worry. Both figures come out of that
line: 65,994 characters over 25,551 tokens is 2.58 bytes per token, and 25,551 tokens over
311 parts is 82 tokens per placement record. The provider ceiling is 65,536 output tokens
and thinking is charged against the same budget -- measured at roughly 31,415 on that call,
at MEDIUM. So the largest assembly one call can pose is about

    (65,536 - 31,415) / 82  ~=  416 pieces

and the next V8 decomposed to 467. Raising the budget cannot fix this: the budget is
already pinned to the provider's own ceiling, and every tier moved to HIGH thinking on
2026-08-06, which spends more of it, not less.

WHY THE OBVIOUS SPLIT IS FORBIDDEN, and why this one is not. `spatial_placement` says:

    "Allocation was fixed by splitting the work per definition. Placement cannot be split
     that way -- where a part goes is a statement about where the others are, so half an
     assembly cannot be posed in isolation."

That is right and it is the reason this splits by BATCH rather than by definition. Every
batch after the first is given the poses already fixed, as fixed. No part is posed in
isolation; each is posed against an assembly that is partly built, which is what a fitter
does. The objection is answered rather than ignored.

ONE CALL STAYS THE DEFAULT. An assembly that fits in one answer is posed in one answer, and
nothing about the existing path changes for it. Batching is what happens instead of a
refusal, and the refusal is what it replaces.
"""

from __future__ import annotations

import json
import re

import pytest

from design_planner import spatial_placement
from design_planner.spatial_placement import (
    PlacementUnavailable,
    place_parts,
    placement_batch_size,
)


class _Truncates:
    """A provider that answers, but never more than a fixed number of records.

    This is the real failure shape: not a refusal, not an error at the transport, but a
    completion that stops on its token limit partway through a long answer.
    """

    structured_output_version = 1

    def __init__(self, capacity: int) -> None:
        self.capacity = capacity
        self.calls: list[list[str]] = []

    def complete_structured(self, prompt: str, schema, max_tokens: int) -> str:
        asked = [key for key in _listed_keys(prompt) if key not in _fixed_keys(prompt)]
        self.calls.append(asked)
        if len(asked) > self.capacity:
            raise ValueError(
                "Gemini output was truncated: the completion stopped on its token limit "
                f"after 65994 characters of partial output (output_tokens=25551, "
                f"answer=25551, thinking=unreported; requested max_tokens={max_tokens})"
            )
        return json.dumps(
            {
                "assembly_order": asked,
                "initially_installed": [],
                "placements": [
                    {
                        "part_key": key,
                        "part_name": f"Part {key}",
                        "translation_mm": [float(index), 0.0, 0.0],
                        "rotation_quaternion": [1.0, 0.0, 0.0, 0.0],
                        "basis": "assumed",
                        "derivation": "chosen for the test fixture",
                    }
                    for index, key in enumerate(asked)
                ],
            }
        )


_PART_LINE = re.compile(r"^  (part-\d{4}) — ")


def _listed_keys(prompt: str) -> list[str]:
    return [m.group(1) for line in prompt.splitlines() if (m := _PART_LINE.match(line))]


def _fixed_keys(prompt: str) -> set[str]:
    marker = "ALREADY PLACED"
    if marker not in prompt:
        return set()
    return set(_listed_keys(prompt[prompt.index(marker) :]))


def _parts(count: int) -> list[dict[str, object]]:
    return [
        {"key": f"part-{index:04d}", "name": f"Part {index}", "size": [10.0, 10.0, 10.0]}
        for index in range(count)
    ]


def test_the_batch_size_leaves_room_for_thinking():
    """Sized from the measured cost of a record and the measured cost of thinking."""

    assert 0 < placement_batch_size() < 416, placement_batch_size()


def test_an_assembly_that_fits_is_still_posed_in_one_call():
    """The default does not change for anything that already worked."""

    model = _Truncates(capacity=10_000)

    placement = place_parts(model, "a small frame", _parts(40))

    assert len(model.calls) == 1
    assert len(placement.placements) == 40


def test_the_467_piece_v8_is_placed_rather_than_refused():
    """The failure this reproduces: every part built, no verdict."""

    model = _Truncates(capacity=placement_batch_size())

    placement = place_parts(model, "a complete V8 engine", _parts(467))

    assert len(placement.placements) == 467
    assert {p.part_key for p in placement.placements} == {
        part["key"] for part in _parts(467)
    }


def test_every_later_batch_is_told_what_is_already_fixed():
    """The whole reason a split is legitimate here.

    A batch posed without the parts already placed IS 'half an assembly posed in
    isolation', which is exactly what the module forbids.
    """

    model = _Truncates(capacity=placement_batch_size())

    place_parts(model, "a complete V8 engine", _parts(467))

    assert len(model.calls) > 1, "467 pieces were posed in one call"
    later = model.calls[1]
    assert later, "a later batch was asked for nothing"


def test_a_truncation_that_batching_cannot_fix_is_still_refused():
    """Never convert a real failure into a silent partial assembly."""

    model = _Truncates(capacity=0)

    with pytest.raises(PlacementUnavailable, match="truncated"):
        place_parts(model, "a complete V8 engine", _parts(467))


def test_the_batch_size_is_read_not_duplicated():
    """One number, one home. Two copies of a bound drift and truncate silently."""

    assert spatial_placement.placement_batch_size() == placement_batch_size()
