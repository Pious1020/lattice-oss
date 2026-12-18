"""A rejected allocation must be told every reason it was rejected.

WHY THIS FILE EXISTS
`allocate_dimensions` retries twice, appending the rejection to the prompt as
"REJECTED -- fix exactly this: {last_error}". `last_error` was `str(exc)[:400]`.

Pydantic's default rendering inlines the offending `input_value` for every error, so the
first entry alone can exceed the whole budget. Measured against the real model with a
payload producing 40 errors: the default rendering is 8836 characters and the first 400
contain ZERO complete error entries. The model is told to fix exactly what it cannot see.

That is not hypothetical. Measured on `bench-65-20260802-164918`, two designs died this
way and took 28 parts with them:

    gearbox  10 validation errors, 0 of 19 parts authored, $0 authoring spend
    pump     14 validation errors, 0 of  9 parts authored, $0 authoring spend

The retained child output shows the truncation mid-word -- the second error reads
`Value error, feature 'inner_r` and stops. The first error was actionable and specific:

    feature 'bore_diameter' nominates hole_diameter, which needs hole_count >= 2,
    but hole_count is stated as 1

A model that fixes the one error it was shown still fails on the nine it was not, and
the whole design is refused with "refusing to author without dimensions".

Rendering `exc.errors()` as `location: message` drops the input dumps and fits the same
40 errors in 998 characters, with 16 entries visible inside the old 400-character budget.

This is a feedback-channel defect, not a model-quality one. Nothing here teaches the
allocator what a gearbox is.
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from design_planner.dimensional_allocation import (
    DimensionalAllocation,
    _rejection_detail,
)


def _payload_with_many_errors() -> str:
    """Ten parts, each missing every required field. Real errors, not hand-written text."""

    return json.dumps({"parts": [{"part_key": f"part-{index}"} for index in range(10)]})


def _validation_error() -> ValidationError:
    try:
        DimensionalAllocation.model_validate_json(_payload_with_many_errors())
    except ValidationError as exc:
        return exc
    raise AssertionError("the fixture payload must fail validation")


def test_the_fixture_produces_more_errors_than_the_old_budget_could_carry() -> None:
    """Guard the fixture. If it stops producing many errors, the tests below prove nothing."""

    exc = _validation_error()
    assert len(exc.errors()) >= 20, len(exc.errors())
    assert len(str(exc)) > 2000, len(str(exc))


def test_every_rejected_location_survives_into_the_retry() -> None:
    """The reproduction: every failing part must be named in the feedback.

    The old rendering could not satisfy this at any realistic budget, because a single
    entry carried the whole rejected input alongside its message.
    """

    exc = _validation_error()
    detail = _rejection_detail(exc)

    locations = {str(error["loc"][1]) for error in exc.errors() if len(error["loc"]) > 1}
    missing = sorted(location for location in locations if location not in detail)
    assert not missing, missing


def test_the_detail_stays_small_enough_to_send() -> None:
    """Completeness must not be bought with an unbounded prompt.

    The point is to spend the budget on messages rather than on dumps of the input the
    model just sent itself.
    """

    exc = _validation_error()
    detail = _rejection_detail(exc)

    assert len(detail) < len(str(exc)) / 2, (len(detail), len(str(exc)))
    assert "input_value" not in detail


def test_the_message_of_each_error_is_carried_not_just_its_location() -> None:
    """A location without its reason is not actionable.

    The gearbox failure turned on a specific sentence -- hole_diameter needs
    `hole_count >= 2` -- and naming `parts.4` without it would leave the model guessing.
    """

    exc = _validation_error()
    detail = _rejection_detail(exc)

    messages = {error["msg"] for error in exc.errors()}
    assert any(message in detail for message in messages), detail[:200]


def test_a_non_validation_rejection_still_reports_something() -> None:
    """`allocate_dimensions` also rejects on coverage, with a plain string.

    That path must keep working, so the helper has to accept an ordinary exception too
    rather than assuming pydantic's shape.
    """

    detail = _rejection_detail(ValueError("allocation must cover every part exactly once"))

    assert "cover every part exactly once" in detail


@pytest.mark.parametrize("errors", [1, 3])
def test_a_small_rejection_is_not_padded(errors: int) -> None:
    """A short rejection must stay short; this is not a formatting layer."""

    payload = json.dumps({"parts": [{"part_key": f"part-{i}"} for i in range(errors)]})
    try:
        DimensionalAllocation.model_validate_json(payload)
    except ValidationError as exc:
        detail = _rejection_detail(exc)
    else:  # pragma: no cover - the payload is invalid by construction
        raise AssertionError("the payload must fail validation")

    assert len(detail) < 2000, len(detail)
