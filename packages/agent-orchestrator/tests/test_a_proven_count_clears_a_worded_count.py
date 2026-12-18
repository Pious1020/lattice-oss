"""Proving a count must clear that count whether the brief spelled it or wrote a numeral.

Measured 2026-08-05 on the capability run for this brief:

    a hex key holder: a rectangular block with six through holes in a row along its
    length, overall 90 x 25 x 12 mm, machined from 6061-T6 aluminium

The part built correctly, vision passed on iteration 1 of 4, the kernel measured
`hole_count = 6`, and the planner's second requirement nominated exactly
`hole_count equals 6.0` at path `hole_count`. The retained artifact nonetheless carried this
limitation:

    "artifact-only verification measured the overall envelope or generic integrity, but did
     not measure every stated pitch, bore, feature count, fastener size, or other
     quantitative constraint"

with `coverage_classes: ['worded-quantity']` sitting beside `measured_facts.hole_count: 6` in
the same file. The feature count WAS measured. `CLAUDE.md` names this the worst kind of
defect: "A message that describes a state which is not the state is worse than no message --
it sends every reader hunting a bug that does not exist."

WHERE THE GAP IS
----------------
The discharge machinery already exists and is already careful. `_publication_checks` folds
proven nominations back into the coverage and recomputes, under a comment that states the
granularity rule this file must not break:

    A proven nomination clears only its exact number in nearby semantic context. It must not
    clear a whole class: proving one of two bores does not prove the other.

Measured directly against the real classifier, the same proven fact behaves differently
depending only on how the brief spelled the number:

    numeral '6'    before ('feature-or-body-count',)  after proving hole_count=6 -> ()
    worded 'six'   before ('worded-quantity',)        after proving hole_count=6 -> ('worded-quantity',)

So the discharge matches numerals only, and a worded quantity is undischargeable no matter
what the kernel measured. Every brief that says "six holes" rather than "6 holes" carries a
permanent false limitation.

This is not a semantics change. The host is not deciding what the requirement means; the
model nominated the measurement, the kernel measured it, and the comparison passed. The only
question is whether the coverage bookkeeping recognises the same number written as a word.
The word-to-number mapping used is `_HOLE_COUNT_WORDS`, which already exists at
`cad_verification.py:833`; there are five copies of that table in the tree already and this
adds no sixth.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator.generated_cad import _QuantitativeClaimCoverage

_WORDED = (
    "a hex key holder: a rectangular block with six through holes in a row along its "
    "length, overall 90 x 25 x 12 mm, machined from 6061-T6 aluminium"
)
_NUMERAL = _WORDED.replace(" six ", " 6 ")
_WORDING = "Six through holes arranged in a single row along the block length."


def _after_proving(brief: str, *, value: float, wording: str = _WORDING):
    """Drive the real coverage object the way `_publication_checks` drives it."""

    coverage = _QuantitativeClaimCoverage.from_report(brief, None)
    before = coverage.unverified_requirements(brief)
    fact = (
        coverage._semantic_tokens(wording, "hole_count", "feature_count", "hole_count"),
        coverage._numeric_values(value),
        None,
    )
    proven = replace(coverage, proven_measurement_facts=(fact,))
    return before, proven.unverified_requirements(brief)


def test_a_numeral_count_is_cleared_by_proving_it() -> None:
    """The path that already works. If this breaks, the discharge itself has regressed."""

    before, after = _after_proving(_NUMERAL, value=6.0)
    assert before, "the numeral brief must start with an unproven quantity to be a control"
    assert after == (), f"proving hole_count=6 left {after!r} on a numeral brief"


def test_a_worded_count_is_cleared_by_proving_it() -> None:
    """The defect. Identical geometry, identical proof, only the spelling differs."""

    before, after = _after_proving(_WORDED, value=6.0)
    assert before == ("worded-quantity",), (
        f"expected the worded brief to start with a worded-quantity obligation, got {before!r}"
    )
    assert after == (), (
        "the kernel measured hole_count=6 and the nominated comparison passed, yet the "
        f"coverage still reports {after!r}. the part carries a limitation saying no feature "
        "count was measured while the measured count sits in the same artifact"
    )


# Both halves independently raise an obligation, measured against the real classifier:
# "a plate with six through holes" and "a plate with four through holes" each return
# ('worded-quantity',). An earlier version of this guard paired the six with "four
# counterbores", which returns () on its own, so the assertion could not have failed for the
# reason it claimed.
_TWO_COUNTS = (
    "a plate with six through holes on one face and four through holes on the other, "
    "milled from mild steel"
)


def test_worded_and_numeral_spellings_are_treated_identically() -> None:
    """THE INVARIANT THIS CHANGE OWNS, and it matters more than the two above.

    Whatever the coverage bookkeeping does with a proven count, it must do the same thing
    whether the brief spelled the number or wrote a numeral. Spelling is not an engineering
    fact and must never change a verdict. This is the property that would break if the word
    spans were matched more or less aggressively than the digit spans.
    """

    numeral = _TWO_COUNTS.replace(" six ", " 6 ").replace(" four ", " 4 ")
    _wb, worded_after = _after_proving(_TWO_COUNTS, value=6.0)
    _nb, numeral_after = _after_proving(numeral, value=6.0)

    assert worded_after == numeral_after, (
        "proving the same count produced different coverage depending only on how the brief "
        f"spelled the number: worded {worded_after!r} versus numeral {numeral_after!r}"
    )


@pytest.mark.xfail(
    reason=(
        "PRE-EXISTING over-clear, not introduced by the worded-number change and deliberately "
        "not fixed inside it. Proving one count clears a second, different count of the same "
        "feature. Measured on this brief: proving hole_count=6 returns () for BOTH the worded "
        "and the numeral spelling, so the four holes nobody measured read as covered. The "
        "cause is the end-of-loop masking in _masked_brief, which blanks every word of the "
        "brief that appears in the fact's semantic token set -- here 'through' and 'holes' -- "
        "so the second claim loses the noun that made it a quantity. That masking predates "
        "this change and is load-bearing elsewhere, so it is Chesterton's fence until someone "
        "reads why it is there. generated_cad.py states the rule it breaks: 'A proven "
        "nomination clears only its exact number in nearby semantic context. It must not clear "
        "a whole class: proving one of two bores does not prove the other.'"
    ),
    strict=True,
)
def test_proving_one_count_does_not_clear_a_different_one() -> None:
    """The rule the source states and the code does not yet keep. Strict xfail: when someone
    fixes the masking this test starts passing and the suite fails until the marker goes."""

    _before, after = _after_proving(_TWO_COUNTS, value=6.0)
    assert after, (
        "proving the count of six holes cleared the whole class, so the four holes nobody "
        "measured are now silently treated as covered"
    )


def test_proving_a_count_the_brief_never_stated_clears_nothing() -> None:
    """A proven number must clear a stated claim, never invent coverage for an absent one."""

    _before, after = _after_proving(_WORDED, value=9.0)
    assert after == ("worded-quantity",), (
        "proving hole_count=9 cleared the brief's stated six, so the discharge is matching "
        f"the class rather than the number; got {after!r}"
    )
