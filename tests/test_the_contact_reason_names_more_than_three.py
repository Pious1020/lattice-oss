"""101 declared joints failed to close. The record names three of them, and cuts the fourth.

Measured 2026-08-07 on the V8 run 20260807-025423. Joining `pair_gaps_mm` against
`planned_interface_pairs`, normalised for the `cmp-` prefix and for pair order:

    109 pairs measured as separated
    101 of them are DECLARED interfaces
    minimum gap 40.0 mm, median 220.0 mm, maximum 479.1 mm, none under 5 mm

The verdict that reports this is stored at exactly 300 characters and ends mid-token:

    "a declared interface measured as separated, so the mate was not shown to happen and no
     intended gap is stated to judge it by: cmp-connecting-rod-2-cmp-connecting-rod-bearing-
     shell-2, cmp-connecting-rod-2-cmp-node-5d5949e4e73d4e8f-01, cmp-connecting-rod-3-cmp-
     connecting-rod-bearing-shell-2, cmp-conne"

Three pair names survive out of 101, and the fourth is cut in half. The cause is
`", ".join(separated)` followed by a `[:300]` slice that lands wherever it lands.

THIS IS THE SAME DEFECT AS `_refusal_reason`, ONE FIELD OVER, and the argument against it is
already written down there: the goal says a claim is either proven or "explicitly refused for
a stated reason", and a reason cut mid-word states less than it knows. A reader cannot tell a
truncated list from a list the system only found three entries for -- and here the difference
is 3 against 101.

The repository's own rule for this, from `_placement_feedback`: a cap that does not announce
itself reads as a discrepancy. So the list is bounded at whole names and says how many it
withheld.
"""

from __future__ import annotations

import make_assembly


def _names(count: int) -> list[str]:
    return [
        f"cmp-connecting-rod-{index}-cmp-connecting-rod-bearing-shell-{index}"
        for index in range(count)
    ]


def test_more_than_three_pairs_are_named():
    """The defect: 101 separated joints, three of them named."""

    text = make_assembly._join_named_pairs(_names(101))

    assert text.count("cmp-connecting-rod-") > 3 * 2, text[-120:]


def test_no_name_is_cut_in_half():
    """A half-written pair id matches nothing and points a reader nowhere."""

    text = make_assembly._join_named_pairs(_names(101))
    shown = text.split(", and ")[0]

    assert all(part.startswith("cmp-") for part in shown.split(", "))


def test_the_withheld_count_is_stated():
    """A cap that does not announce itself reads as a discrepancy."""

    text = make_assembly._join_named_pairs(_names(101))

    assert "more" in text.lower(), text[-120:]


def test_it_is_still_bounded():
    """A durable artifact must not grow without limit; 101 pairs is not the ceiling."""

    text = make_assembly._join_named_pairs(_names(5000))

    assert len(text) <= 1200


def test_a_short_list_is_untouched():
    """Most runs name a handful. None of them may acquire a truncation notice."""

    text = make_assembly._join_named_pairs(["cmp-a-cmp-b", "cmp-c-cmp-d"])

    assert text == "cmp-a-cmp-b, cmp-c-cmp-d"
    assert "more" not in text.lower()


def test_no_pairs_is_not_an_error():
    """This runs while a verdict is being assembled; raising would cost the record."""

    assert make_assembly._join_named_pairs([]) == ""


def test_the_contact_verdict_actually_uses_it():
    """A helper the verdict does not call fixes nothing.

    Written because the first five tests here all passed with the CALLER reverted to
    `", ".join(separated)[:300]` -- they exercised the helper and said nothing about the
    field that carries the defect. This repository's second-most-found bug is a measurement
    that runs and nobody reads.
    """

    import inspect

    source = inspect.getsource(make_assembly)
    marker = '"interface_contact_verification_reason": ('
    assert marker in source

    for start in range(len(source)):
        start = source.find(marker, start)
        if start == -1:
            break
        block = source[start : start + 700]
        if "measured as separated" in block:
            assert "_join_named_pairs" in block, block[:400]
            assert "[:300]" not in block, block[:400]
            return
        start += 1
    raise AssertionError("the separated-interface verdict was not found")
