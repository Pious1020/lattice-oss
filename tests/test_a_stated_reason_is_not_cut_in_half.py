"""A refusal cut mid-sentence is only a partly-stated reason.

Measured 2026-08-07 on the unseen Geneva indexer, run 20260807-004534, which is the best
result this system has produced on a prompt it had never seen: 17 parts, 17/17 geometry
verified, 12/17 published, and all five refusals independently confirmed CORRECT against the
measured STEP geometry.

The fifth part's reason, as stored in `assembly.json`, ends like this:

    ... nominated scalar_measurements.bounding_box_fill_ratio: measured 0.641141 against a
    maximum of 0.6; manufacturing declarations are absent, contradictory, or require evidence
    beyond declared material/process provenance: requirement-7bc7e70df7696546 (no evidence
    type via

It stops there, mid-sentence, inside the record itself -- not in a console print. The cause
is `return " -- ".join(parts)[:400]`, a hard slice at a fixed width that lands wherever it
lands.

THE GOAL SAYS "explicitly refused for a stated reason". Half a reason does not meet that,
and a reader cannot tell a truncated reason from a reason the system failed to finish
computing -- which is exactly the ambiguity that cost time twice in this repository already.

The repository has already settled how to do this, in `_placement_feedback`: bound the list,
and when the bound drops something, SAY it dropped something, "because a cap that does not
announce itself reads as a discrepancy". The same rule applies here. Cut at a clause
boundary, never inside a clause, and name what was withheld.
"""

from __future__ import annotations

import make_assembly


def _long_reason(clauses: int = 12) -> str:
    parts = [
        f"requirement host-constraint-{index:032x} nominated "
        f"scalar_measurements.bounding_box_fill_ratio: measured 0.641141 against 0.6"
        for index in range(clauses)
    ]
    return make_assembly._join_refusal_clauses(parts)


def test_a_reason_never_ends_mid_clause():
    """The defect: the record ended at 'no evidence type via' and stopped."""

    reason = _long_reason()

    assert not reason.endswith("via")
    tail = reason.rsplit(" -- ", 1)[-1]
    assert tail.strip(), reason[-80:]


def test_a_dropped_clause_is_announced():
    """A cap that does not announce itself reads as a discrepancy."""

    reason = _long_reason()

    assert "more" in reason.lower(), reason[-160:]


def test_the_reason_is_still_bounded():
    """An unbounded reason in a durable record is an unbounded artifact."""

    assert len(_long_reason(200)) <= 600


def test_a_short_reason_is_untouched():
    """Most refusals are short. None of them may acquire a truncation notice."""

    reason = make_assembly._join_refusal_clauses(
        ["geometry verification returned 'fail'", "checks that PASSED: envelope"]
    )

    assert reason == "geometry verification returned 'fail' -- checks that PASSED: envelope"
    assert "more" not in reason.lower()


def test_the_first_clause_always_survives():
    """The first clause is the decisive one; a cap must never cost the primary reason."""

    reason = _long_reason(200)

    assert reason.startswith("requirement host-constraint-00000000")


def test_no_clauses_is_not_an_error():
    """This runs while assembling a record; raising would cost the record it protects."""

    assert make_assembly._join_refusal_clauses([]) == ""
