"""88% of the engine's joints were discarded by a cap in the wrong unit.

Measured 2026-08-07 on the unrestricted V8 run `a-complete-v8-engine-built-to-20260807-025423`,
which is the first run where declared joints reached the assembly at all. Its own log says:

    declared interfaces bounded: 1063 expanded pairs trimmed to 128

`_MAX_DECLARED_INTERFACES = 128` was sized when a "declared interface" meant a pair of DESIGN
NODES. Expanding a joint over the pieces actually built changed the unit underneath it: four
connecting rods riding one crankshaft is four pairs, not one, so a V8 produces 1063 where the
plan declared 27. The constant did not move, so the placer was handed 12% of the joints and
told nothing about the rest.

This is the same drift that made the placement feedback bound wrong earlier the same night:
one fact written in two units, where only one of them is what is actually scarce.

WHAT IS ACTUALLY SCARCE IS PROMPT CHARACTERS, and the measurement is not close:

    interfaces      0   prompt   9,224 chars
    interfaces    128   prompt  17,151 chars
    interfaces  1063   prompt  75,121 chars   (~18,780 tokens)

against an OUTPUT budget for the same 190 parts of 65,068 tokens. Every one of the 1063 fits
with room to spare, and the count-based cap was refusing them for a cost that was never paid.

Two bounds now exist because there are genuinely two facts, each in its own unit:
`_MAX_DECLARED_INTERFACES` still bounds the durable RECORD, which is an artifact-size
question, and `_MAX_INTERFACE_PROMPT_CHARACTERS` bounds what is handed to the placer, which
is a prompt-size question. That is not the duplicate-fact bug; it is two different facts that
were previously forced to share one number.

The bound still announces itself when it bites. A cap that does not say so reads as a
discrepancy, and this one only came to light because the run printed the number.
"""

from __future__ import annotations

import make_assembly


def _interfaces(count: int):
    return [
        {
            "name": "rod-journal-bearing",
            "a": f"node-{index % 190:04d}",
            "b": f"node-{(index + 1) % 190:04d}",
            "relationship": "bolted_joint",
        }
        for index in range(count)
    ]


def test_the_engines_joints_are_not_thrown_away():
    """The defect: 1063 measured joints became 128."""

    kept = make_assembly._bounded_interface_pairs(_interfaces(1063))

    assert len(kept) == 1063, len(kept)


def test_a_genuinely_unbounded_list_is_still_bounded():
    """A 10,000-part assembly must not produce an unbounded prompt appendix."""

    kept = make_assembly._bounded_interface_pairs(_interfaces(40_000))

    assert len(kept) < 40_000


def test_the_bound_is_measured_in_characters():
    """The unit is the point. A count cannot express what a prompt actually costs."""

    kept = make_assembly._bounded_interface_pairs(_interfaces(40_000))
    rendered = sum(len(make_assembly._interface_line(item)) for item in kept)

    assert rendered <= make_assembly._MAX_INTERFACE_PROMPT_CHARACTERS


def test_the_first_joints_survive_in_order():
    """Pair order feeds a durable record; reordering makes two runs incomparable."""

    kept = make_assembly._bounded_interface_pairs(_interfaces(40_000))

    assert [item["a"] for item in kept[:3]] == ["node-0000", "node-0001", "node-0002"]


def test_an_empty_list_is_not_an_error():
    """This runs while assembling a verdict; raising would cost the record it protects."""

    assert make_assembly._bounded_interface_pairs([]) == []


def test_the_record_bound_is_a_separate_fact():
    """Two bounds, two units, two consumers. Collapsing them is what caused this."""

    assert (
        make_assembly._MAX_INTERFACE_PROMPT_CHARACTERS
        != make_assembly._MAX_DECLARED_INTERFACES
    )
