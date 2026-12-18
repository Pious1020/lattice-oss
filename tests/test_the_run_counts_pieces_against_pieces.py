"""A count's numerator and denominator must be counting the same thing.

Measured 2026-08-06, the first run with repeated parts to reach a summary line --
an enclosure of 7 designs and 13 pieces:

    4/7 parts PUBLISHED · 12/7 geometry verified

Twelve of seven. `authored` and `geometry_verified` count `outcome.parts`, which
holds one entry per PIECE, while `part_count` is assigned from the DEFINITION list
before occurrences are expanded and never updated.

The display is the harmless half. The retained record computes:

    parts_not_published = part_count - authored          7 - 4  =  3   (really 9)
    parts_no_solid      = part_count - geometry_verified 7 - 12 = -5

A negative part count is not a rounding problem, and `parts_not_published` reading 3
when nine pieces did not publish overstates the run.

It also reaches a gate: `_assembly_succeeded` tests `outcome.authored !=
outcome.part_count`, which compares a piece count against a design count, so a run
where every piece published can still fail that equality whenever any part has a
quantity above one.

This never showed up before because no run with a quantity above one had reached a
summary -- the V8 runs were killed or died earlier.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from make_assembly import AssemblyOutcome, PartOutcome  # noqa: E402


def _piece(index: int, *, ok: bool, solid: bool) -> PartOutcome:
    return PartOutcome(
        key=f"piece-{index}",
        name=f"Piece {index}",
        brief="brief",
        ok=ok,
        geometry_verified=solid,
    )


@pytest.fixture
def enclosure() -> AssemblyOutcome:
    """The measured run: 7 designs, 13 pieces, 4 published, 12 with a solid."""

    outcome = AssemblyOutcome(request="an enclosure")
    outcome.parts = [
        _piece(index, ok=index < 4, solid=index < 12) for index in range(13)
    ]
    outcome.part_count = len(outcome.parts)
    return outcome


def test_no_retained_count_is_negative(enclosure):
    """A negative number of parts is not a state the world can be in."""

    record = enclosure.as_json()

    negative = {
        key: value
        for key, value in record.items()
        if isinstance(value, int) and not isinstance(value, bool) and value < 0
    }
    assert negative == {}, f"negative counts in the retained record: {negative}"


def test_the_unpublished_count_matches_the_pieces_that_did_not_publish(enclosure):
    """9 of 13 pieces did not publish, so the record must say 9."""

    record = enclosure.as_json()

    assert record["parts_not_published"] == 9
    assert record["parts_no_solid"] == 1


def test_the_denominator_is_never_smaller_than_its_numerator(enclosure):
    """The summary prints authored/part_count and geometry_verified/part_count."""

    assert enclosure.authored <= enclosure.part_count
    assert enclosure.geometry_verified <= enclosure.part_count


def test_a_run_where_every_piece_published_counts_as_complete():
    """`_assembly_succeeded` compares authored against part_count for equality.

    With a piece count on one side and a design count on the other, a perfect run
    fails that test whenever any part has a quantity above one.
    """

    import make_assembly

    outcome = AssemblyOutcome(request="an enclosure")
    outcome.parts = [_piece(index, ok=True, solid=True) for index in range(13)]
    outcome.part_count = len(outcome.parts)
    outcome.interface_count = 2
    outcome.assembly_verdict = {
        "assembly_verification": "verified_correct",
        "assemblability_verification": "verified_correct",
        "interface_contact_verification": "verified_correct",
    }

    assert outcome.authored == outcome.part_count
    assert make_assembly._assembly_succeeded(outcome) is True
