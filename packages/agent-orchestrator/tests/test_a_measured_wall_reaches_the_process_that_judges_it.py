"""The wall is measured, and the assertion that judges it says none was supplied.

Corpus audit over 463 retained `part_ir.json` files, then verified by hand on
`asm-20260805/a-two-plate-stack-a-base-20260805-143802/base-plate/part_ir.json`:

    measured_facts.scalar_measurements.minimum_wall_thickness_mm   10.0

    assertion process_minimum_wall
        status                 not_attempted
        observed_min_wall_mm   null
        message  "No measured minimum wall was supplied for process evaluation."
        method_class           measured_wall_against_declared_process_baseline

The measurement is finite and sits in the same artifact as the assertion that claims none
exists. **678 assertions across 102 runs and 370 part IRs.** A message describing a state
which is not the state is the failure mode CLAUDE.md names, and this is the largest
instance of it in the corpus.

THE EVALUATOR IS NOT AT FAULT
-----------------------------
`manufacturing.py:509-511` is correct: handed `None`, it reports `not_attempted` and says
so honestly. The defect is that nothing ever hands it anything. `observed_min_wall_mm` is a
keyword parameter at `manufacturing.py:375` and EVERY reference to it lives inside that one
function. The single production caller, `generated_cad.py:3782`, passes
`declaration_context`, `declared_by`, `derived_process` and `declared_material`, and omits
the wall.

A complete, tested evaluator with no supplier -- this repo's named failure mode, here
producing a false "not attempted" at scale rather than unused machinery sitting idle.

IT IS AN ORDERING PROBLEM, NOT A MISSING ARGUMENT
-------------------------------------------------
The evidence document is built at `generated_cad.py:9623` with
`declaration_context=request.brief`, BEFORE the part has been executed and measured. At
that point the wall genuinely does not exist, so threading a parameter into
`_declared_manufacturing_evidence_document` alone would hand it `None` just the same. That
is why this is pinned at the publication seam, where `candidate.measured_facts` is already
in scope and already read at `:10093`.

WHAT THIS DOES NOT DO
---------------------
It does not invent a measurement. When wall metrology did not complete, the scalar is
ABSENT from the artifact rather than zero: `step_measurements.py:2818-2826` nulls a value
that exceeds the smallest bounding-box extent, and `:967-970` never serializes `None`. So a
missing key still yields `not_attempted`, which is the honest answer. This change supplies
evidence where evidence exists and changes nothing where it does not.
"""

from __future__ import annotations

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator import generated_cad  # noqa: E402
from agent_orchestrator.manufacturing import (  # noqa: E402
    evaluate_declared_manufacturing_evidence,
)

_BRIEF = "a base plate 80 x 60 x 10 mm, milled from 6061-T6 aluminium"


class _Requirement:
    """Mirrors the shape `_declared_manufacturing_report` reads off a RequirementRecord."""

    def __init__(self, wording: str, requirement_id: str) -> None:
        self.original_wording = wording
        self.id = requirement_id
        self.declared = None
        self.declared_kind = None
        self.mandatory = True


def _wall_assertion(report: dict) -> dict:
    return next(
        assertion
        for assertion in report["assertions"]
        if assertion["assertion_id"] == "process_minimum_wall"
    )


def test_the_evaluator_already_judges_a_wall_when_it_is_given_one() -> None:
    """GROUNDING. Establishes the evaluator is sound before blaming anything else.

    If this failed, the defect would be in the evaluation rather than the supply, and the
    fix below would be aimed at the wrong place.
    """

    report = evaluate_declared_manufacturing_evidence(
        _BRIEF,
        declared_by="requirement:test",
        derived_process=generated_cad.infer_manufacturing_process(_BRIEF).process,
        observed_min_wall_mm=10.0,
    ).to_dict()
    assertion = _wall_assertion(report)
    assert assertion["status"] != "not_attempted", assertion["message"]
    assert assertion["details"]["observed_min_wall_mm"] == 10.0


def test_a_measured_wall_reaches_the_assertion_that_judges_it() -> None:
    """THE DEFECT. Measured: this reports not_attempted today, for 678 assertions."""

    record = _Requirement("the plate is milled from 6061-T6 aluminium", "requirement-wall")
    report = generated_cad._declared_manufacturing_report(
        record,
        declaration_context=_BRIEF,
        observed_min_wall_mm=10.0,
    )
    assertion = _wall_assertion(report)
    assert assertion["status"] != "not_attempted", (
        "a finite measured minimum wall was supplied and the assertion still reports that "
        f"none was: {assertion['message']!r}"
    )
    assert assertion["details"]["observed_min_wall_mm"] == 10.0


def test_an_absent_measurement_still_refuses_honestly() -> None:
    """NARROWNESS, and the more important half.

    Wall metrology that did not complete leaves the scalar ABSENT, not zero. The honest
    answer there is still `not_attempted`. A fix that manufactured a number to avoid the
    refusal would be strictly worse than the defect it replaced.
    """

    record = _Requirement("the plate is milled from 6061-T6 aluminium", "requirement-wall")
    report = generated_cad._declared_manufacturing_report(
        record,
        declaration_context=_BRIEF,
        observed_min_wall_mm=None,
    )
    assertion = _wall_assertion(report)
    assert assertion["status"] == "not_attempted"
    assert assertion["details"]["observed_min_wall_mm"] is None


def test_the_publication_seam_supplies_the_wall_it_measured() -> None:
    """CHECK THE CALLER, and check it for real.

    This assertion was first written against the SIGNATURE of the seam. Mutating the
    production call site away left all four tests green, which is precisely the defect
    under repair: a parameter that exists and nothing passes. A test that cannot fail
    verifies nothing.

    So this reads the publication body itself. Brittle to renaming, and that is the
    accepted cost -- this repo's demonstrated failure mode is complete machinery with no
    live caller, and the only thing that catches an unwired seam is looking at the seam.
    """

    import inspect

    body = inspect.getsource(generated_cad.GeneratedCadExecutor._publication_checks)
    assert "observed_min_wall_mm=" in body, (
        "the publication checks hold candidate.measured_facts but no longer pass a "
        "measured wall to the requirement verification, so the evaluator is once again "
        "a complete implementation with no supplier"
    )
    assert "_measured_minimum_wall_mm(" in body, (
        "the wall is passed but not read from the measured facts"
    )

    for function in (
        generated_cad._generated_requirement_verification,
        generated_cad._declared_manufacturing_report,
    ):
        assert "observed_min_wall_mm" in inspect.signature(function).parameters, function


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"scalar_measurements": {"minimum_wall_thickness_mm": 10.0}}, 10.0),
        ({"scalar_measurements": {"minimum_wall_thickness_mm": 3}}, 3.0),
        # Absent because metrology did not complete, or because the guard at
        # step_measurements.py:2818-2826 nulled an impossible thickness.
        ({"scalar_measurements": {}}, None),
        ({}, None),
        (None, None),
        # A wall cannot be negative and must never become a fabricated obligation.
        ({"scalar_measurements": {"minimum_wall_thickness_mm": -1.0}}, None),
        ({"scalar_measurements": {"minimum_wall_thickness_mm": float("inf")}}, None),
        ({"scalar_measurements": {"minimum_wall_thickness_mm": True}}, None),
        ({"scalar_measurements": {"minimum_wall_thickness_mm": "10.0"}}, None),
    ],
)
def test_absence_is_preserved_rather_than_turned_into_a_number(facts, expected) -> None:
    """The reader must refuse rather than invent. A fabricated wall would bind a
    manufacturability verdict to evidence that does not exist."""

    assert generated_cad._measured_minimum_wall_mm(facts) == expected
