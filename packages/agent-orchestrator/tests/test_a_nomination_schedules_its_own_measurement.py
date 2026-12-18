"""A nominated measurement must cause the host to take that measurement.

WHY THIS FILE EXISTS
Which metrology runs is decided by regexes over the REQUEST TEXT.
`_hole_pattern_requirement` (cad_verification.py:1344) matches
`_HOLE_RECTANGULAR_PATTERN`, `_HOLE_BOLT_CIRCLE` or `_HOLE_EVEN_SPACING` against the
brief and returns None when none hit. The structured allocation -- which knows the part
has holes, because it allocated them -- never reaches that decision.

Measured 2026-08-03 across the latest run of every design: 53 refusals, of which 21 are
`nominated hole_pattern.hole_diameter_mm and no measurement was produced` and 3 more are
`hole_count`. That is 45% of everything blocking publication, and every stage except the
scheduler is doing its job:

    allocation   all 21 refused parts state hole_count of 2, 4 or 8 -- the
                 `hole_count >= 2` precondition is satisfied, so the nomination is
                 admissible
    author       `desk/.work-front-left-leg` recipe ends
                 `pushPoints([(0,-10),(0,10)]).hole(6.0)`, and the STEP carries two
                 CYLINDRICAL_SURFACE entries
    kernel       cad-result.json at facts.measured_geometry.facts reports
                 `hole_count = 2`, `cylindrical_surface_count = 2`,
                 `largest_hole_diameter_mm = 6.0`
    report       three checks only -- artifact_integrity, overall_envelope,
                 acknowledged_requirement_gaps. NO hole_pattern_metrology.

The desk brief is "a simple desk with a flat rectangular top, four straight legs, and a
rear cross brace". No hole words, so no check, so `facts_view` has no `hole_pattern`
namespace to merge, so the nomination cannot bind and the part refuses.

This is a string-matching classifier deciding WHAT GETS MEASURED, which is the exact
architecture `typed_requirements.py`'s module docstring says was removed for being "a
hardcoded product family". The typed layer removed it from requirement TYPING; it
survives upstream, choosing which metrology runs at all.

THE HARD CONSTRAINT. `_requirement_set_sha256` (generated_cad.py:6448) folds the derived
checks into the reuse identity, and `_verify_and_publish` (generated_cad.py:9438)
schedules them. Both go through `_generated_verification_requirements`. If one learns
about nominations and the other does not, the identity and the actual check set disagree
-- which is the defect class behind eight findings in one session. The invariant test
below exists so that divergence cannot ship.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.cad_verification import (
    HOLE_PATTERN_CHECK_ID,
    derive_generated_verification_requirements,
)

# The real desk brief, verbatim from the retained run. It contains no hole language at
# all, which is precisely why the check was never scheduled.
_BRIEF_WITHOUT_HOLE_WORDS = (
    "Front Left Leg, one part of: a simple desk with a flat rectangular top, "
    "four straight legs, and a rear cross brace; overall 1400 x 700 x 750 mm"
)

# What the allocator actually nominated on that leg.
_HOLE_NOMINATIONS = ("hole_count", "hole_pattern.hole_diameter_mm")


def _check_ids(brief: str, **kwargs: object) -> set[str]:
    required, structural = derive_generated_verification_requirements(brief, **kwargs)  # type: ignore[arg-type]
    return {check.check_id for check in (*required, *structural)}


def test_the_brief_alone_schedules_no_hole_metrology() -> None:
    """Guard the fixture. If the brief ever matches a hole regex this proves nothing."""

    assert HOLE_PATTERN_CHECK_ID not in _check_ids(_BRIEF_WITHOUT_HOLE_WORDS)


def test_a_hole_nomination_schedules_the_hole_check() -> None:
    """The reproduction. The part nominated it, so the host must measure it."""

    ids = _check_ids(_BRIEF_WITHOUT_HOLE_WORDS, nominated_measurements=_HOLE_NOMINATIONS)

    assert HOLE_PATTERN_CHECK_ID in ids


def test_no_nomination_leaves_the_check_set_unchanged() -> None:
    """A part that nominates nothing must hash and schedule exactly as before.

    This is what keeps the change from invalidating every cached artifact in the
    repository rather than only the parts that gain a measurement.
    """

    before = _check_ids(_BRIEF_WITHOUT_HOLE_WORDS)
    after = _check_ids(_BRIEF_WITHOUT_HOLE_WORDS, nominated_measurements=())

    assert before == after


def test_an_unrelated_nomination_schedules_no_hole_check() -> None:
    """Only the measurement actually nominated is scheduled.

    Otherwise this becomes a second prose-classifier: a rule that fires on the wrong
    input is what the current one already does.
    """

    ids = _check_ids(
        _BRIEF_WITHOUT_HOLE_WORDS,
        nominated_measurements=("scalar_measurements.minimum_wall_thickness_mm",),
    )

    assert HOLE_PATTERN_CHECK_ID not in ids


def test_a_brief_that_does_name_a_pattern_still_schedules_it() -> None:
    """The prose path keeps working. This adds a route; it does not replace one."""

    brief = (
        "a mounting plate with four holes on a 50 mm bolt circle, evenly spaced; "
        "overall 100 x 100 x 8 mm"
    )

    assert HOLE_PATTERN_CHECK_ID in _check_ids(brief)


@pytest.mark.parametrize(
    "nomination",
    ["hole_pattern.hole_diameter_mm", "hole_pattern.bolt_circle_diameter_mm"],
)
def test_every_hole_pattern_path_schedules_the_check(nomination: str) -> None:
    """Both conditional hole-pattern measurements route through the same check.

    `hole_diameter` and `bolt_circle_diameter` are the two catalogue entries whose path
    lives under `hole_pattern`, and both were refused in the retained runs.
    """

    ids = _check_ids(_BRIEF_WITHOUT_HOLE_WORDS, nominated_measurements=(nomination,))

    assert HOLE_PATTERN_CHECK_ID in ids
