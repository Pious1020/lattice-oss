"""Attach the reason where it is READ, not where it is MATCHED.

Measured 2026-08-06, twice, in one hour.

FIRST: across two V8 runs, every line that blocked a part whose geometry had verified:

    feature:whole_artifact:fail (The rendered artifact is a continuous, unbroken ring
                                 lacking the required split gap.)
    check:hole_pattern_metrology:not_attempted    x3

`not_attempted` is the one status that satisfies the goal in NEITHER direction -- the
measurement did not run, so the claim is neither proven against measured geometry nor
refused for a stated reason. The reason exists: `verification_adapters` builds that result
with `"actual": {"reason": str(exc)}` and `"message": str(exc)` from a
`_MeasurementUnavailable`, and none of it reached the reader.

SECOND: I attached it inside `_verification_failure_details` and had to revert within the
hour, because those strings are IDENTIFIERS. Two comparisons key off them exactly:

    details = [detail for detail in details if detail != generic]          # equality
    ... for detail in _verification_failure_details(report)
        if detail not in coverage_gaps                                     # set membership

A suffixed detail stops matching both, so it survives filters built to remove it. Measured
cost: `test_unattempted_material_claim_publishes_preliminary` went from publishing to
raising. A part that used to publish now refused, to gain a diagnostic.

SO THE REASON GOES ON AFTER BOTH FILTERS, at the point the human-readable message is
assembled and nothing downstream compares it. Same information, no identifier touched.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_orchestrator.generated_cad import explain_blocking_failures


@dataclass
class _Check:
    check_id: str
    status: str
    actual: dict[str, Any] = field(default_factory=dict)
    message: str = ""


@dataclass
class _Report:
    measured_checks: tuple[_Check, ...] = ()


UNAVAILABLE = "hole pattern metrology requires exactly one imported solid"


def _report() -> _Report:
    return _Report(
        measured_checks=(
            _Check(
                check_id="hole_pattern_metrology",
                status="not_attempted",
                actual={"reason": UNAVAILABLE},
                message=UNAVAILABLE,
            ),
        )
    )


def test_the_message_carries_the_reason():
    """The defect: three of four blocking lines said only that they refused."""

    explained = explain_blocking_failures(
        ("check:hole_pattern_metrology:not_attempted",), _report()
    )

    assert any(UNAVAILABLE in item for item in explained), explained


def test_the_identifier_still_leads_the_line():
    """Runs stay greppable by check id; the reason is added, never substituted."""

    explained = explain_blocking_failures(
        ("check:hole_pattern_metrology:not_attempted",), _report()
    )

    assert explained[0].startswith("check:hole_pattern_metrology:not_attempted")


def test_a_detail_with_no_reason_is_returned_untouched():
    """Silence stays silence rather than becoming empty brackets."""

    explained = explain_blocking_failures(
        ("check:artifact_integrity:fail",),
        _Report(measured_checks=(_Check(check_id="artifact_integrity", status="fail"),)),
    )

    assert explained == ("check:artifact_integrity:fail",)


def test_a_feature_detail_is_left_alone():
    """The vision half already carries its note from the details builder."""

    detail = "feature:whole_artifact:fail (a continuous, unbroken ring)"

    assert explain_blocking_failures((detail,), _report()) == (detail,)


def test_a_long_reason_is_bounded():
    """This lands in one exception message and one console line."""

    report = _Report(
        measured_checks=(
            _Check(
                check_id="hole_pattern_metrology",
                status="not_attempted",
                message="x" * 4_000,
            ),
        )
    )

    explained = explain_blocking_failures(
        ("check:hole_pattern_metrology:not_attempted",), report
    )

    assert all(len(item) < 400 for item in explained), [len(i) for i in explained]


def test_the_input_order_is_preserved():
    """The message is read top to bottom; reordering it would hide the first cause."""

    details = (
        "check:hole_pattern_metrology:not_attempted",
        "feature:whole_artifact:fail",
        "check:artifact_integrity:fail",
    )

    explained = explain_blocking_failures(details, _report())

    assert [item.split(" (")[0] for item in explained] == list(details)
