"""The reason a part did not publish is cut mid-word, and it is still happening.

Measured 2026-08-07 across every retained run, counting part `detail` strings whose length is
EXACTLY 300 or 400 -- the signature of a hard slice landing wherever it lands:

    run            details  capped
    0807-014607         77      17
    0807-025423         47       9
    0807-042950          4       2
    0807-050640          9       6
    0807-060348          5       2
    0807-062552          8       4
    0807-065430          3       3
    0807-071022          1       1

Every one of those runs is AFTER `8774b69d9` at 08-07 01:45, which fixed
`_refusal_reason` with `_join_refusal_clauses`. That fix was real -- the contact verdict it
also covered shows 6 capped instances before `a9cd72c66` and zero after -- but it did not
reach this field, and `065430` capping 3 of 3 hours later says so plainly.

The live site is a second join-then-slice, `make_assembly.py:3212`:

    outcome.detail = " | ".join(
        line.strip() for line in str(exc).splitlines() if line.strip()
    )[:400]

Real tails from run 014607, at exactly 400 characters:

    "... e, treatment:forged:not_verifiable, material:steel:not_verif"
    "... able:material:not_verifiable, not_verifiable:case:not_verifi"

This is the most consequential stated reason in the system. `_refusal_reason` explains a
publication downgrade; THIS carries the executor's own account of why a part failed outright,
and it is what a reader opens first. The goal's contract is that a claim is proven or
"explicitly refused for a stated reason", and half a sentence is less than the system knew.

Bounded in whole lines, announcing what it withheld, exactly as the other two joiners in this
file already do. Three joiners now share that discipline and each states its own bound once;
the repeated code is cheap and the bound is the fact that must not be duplicated.
"""

from __future__ import annotations

import make_assembly


def _lines(count: int) -> list[str]:
    return [
        f"requirement-{index:04d}: semantic property claims are not_verifiable from "
        f"rendered geometry, treatment:forged:not_verifiable"
        for index in range(count)
    ]


def test_a_long_executor_reason_is_not_cut_mid_word():
    """The defect: 400 characters exactly, ending inside 'not_verifiable'."""

    text = make_assembly._join_detail_lines(_lines(30))
    shown = text.split(", and ")[0]

    assert all(part.startswith("requirement-") for part in shown.split(" | "))


def test_it_says_how_many_lines_it_withheld():
    """A cap that does not announce itself reads as a discrepancy."""

    text = make_assembly._join_detail_lines(_lines(30))

    assert "more" in text.lower(), text[-100:]


def test_the_first_line_always_survives():
    """The first line is the executor's primary complaint and must never be dropped."""

    text = make_assembly._join_detail_lines(_lines(500))

    assert text.startswith("requirement-0000")


def test_it_is_still_bounded():
    """A durable record must not grow without limit."""

    assert len(make_assembly._join_detail_lines(_lines(5000))) <= 900


def test_a_short_reason_is_untouched():
    """Most refusals are one or two lines and none may acquire a truncation notice."""

    text = make_assembly._join_detail_lines(["geometry check failed", "wall too thin"])

    assert text == "geometry check failed | wall too thin"
    assert "more" not in text.lower()


def test_no_lines_is_not_an_error():
    """This runs on the refusal path, where raising would lose a measured part."""

    assert make_assembly._join_detail_lines([]) == ""


def test_the_executor_path_actually_uses_it():
    """A joiner the executor does not call fixes nothing.

    Written because the analogous helper for `_refusal_reason` passed six tests while its
    caller still held the old slice, and only a call-site test caught it.
    """

    import inspect

    source = inspect.getsource(make_assembly)
    marker = "outcome.detail = "
    start = source.index(marker)
    block = source[start : start + 300]

    assert "_join_detail_lines" in block, block[:200]
    assert "[:400]" not in block, block[:200]
