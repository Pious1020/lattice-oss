"""The measured envelope must be read from where the verifier actually writes it.

WHY THIS EXISTS
`_measured_bbox` searched the top level of the `overall_envelope` check for four key
names no producer ever writes there, so it returned None every single time. The
verifier reports the envelope one level down, under `actual`. A part whose envelope
was measured AND passed recorded `measured_bbox_mm: None`, while `passed_checks` on
that same part listed "overall_envelope" -- the two facts disagreed, which is how the
defect was visible at all.

That number is load-bearing. A part with no `bbox_mm` (or no `bbox_min_mm`, which
the refusal path never set at all) is skipped when poses are built, so it can never
take part in an interference measurement it is perfectly able to support. Refused
parts are exactly the ones worth checking for collisions.

The fixtures below are COPIED from real retained artifacts, not hand-built. Every
test in the bench's payload suite used to construct the dict it was supposed to be
producing, and so proved only that the test author and the code agreed.
"""

from __future__ import annotations

import make_assembly

# Copied verbatim from the `overall_envelope` check of a real production artifact
# (bench-e2-20260802-061236, intermediate-shaft). The same shape was confirmed on a
# refused quadcopter part, so it is the verifier's shape and not one part's quirk.
_REAL_CHECK = {
    "actual": {
        "bounds_mm": {"max": [200.0, 12.5, 12.5], "min": [0.0, -12.5, -12.5]},
        "size_mm": [200.0, 25.0, 25.0],
        "solid_count": 1,
        "x_mm": 200.0,
        "y_mm": 25.0,
        "z_mm": 25.0,
    },
    "check_id": "overall_envelope",
    "expected": {"size_mm": [200.0, 25.0, 25.0], "tolerance_mm": 0.1},
    "failure_location_mm": None,
    "message": "overall envelope measured from the solid bounding box",
    "method": "opencascade_independent_step_bounding_box",
    "status": "pass",
    "tool_id": "overall_envelope",
}


def test_the_envelope_is_read_from_the_nested_measurement():
    """The size the verifier wrote under `actual` must come back out."""

    report = {"measured_checks": [_REAL_CHECK]}

    assert make_assembly._measured_bbox(report) == (200.0, 25.0, 25.0)


def test_the_measured_size_wins_over_the_requested_size():
    """`expected.size_mm` sits in the same check and must never be returned.

    This is the live hazard in reading this structure: one key name, two meanings.
    `expected` is the envelope that was asked for, `actual` is the one the kernel
    measured. Returning `expected` would report every part as exactly the size it was
    supposed to be, whatever geometry actually came out -- a false green of the same
    shape as the `interferes` key that was read but never written.

    Fixture copied from a real check whose measured Z overshot the requested 20.0 by
    2e-14. Tiny, real, and enough to tell the two apart exactly.
    """

    check = dict(_REAL_CHECK)
    check["actual"] = {
        "bounds_mm": {"max": [100.0, 10.0, 10.00000000000001], "min": [-100.0, -10.0, -10.00000000000001]},
        "size_mm": [200.0, 20.0, 20.00000000000002],
        "solid_count": 1,
    }
    check["expected"] = {"size_mm": [200.0, 20.0, 20.0], "tolerance_mm": 0.1}

    assert make_assembly._measured_bbox({"measured_checks": [check]}) == (
        200.0,
        20.0,
        20.00000000000002,
    )


def test_the_minimum_corner_is_read_from_the_measured_bounds():
    """A pose needs the corner, not only the size, or the datum cannot be resolved."""

    report = {"measured_checks": [_REAL_CHECK]}

    assert make_assembly._measured_bbox_min(report) == (0.0, -12.5, -12.5)


def test_a_report_without_measured_bounds_yields_no_corner():
    """Absent measurement stays absent -- no guessed origin.

    The pose resolver skips a part with no corner precisely so that nothing is ever
    placed on an assumed datum. Inventing (0, 0, 0) here would silently defeat that.
    """

    report = {
        "measured_checks": [
            {"check_id": "overall_envelope", "bbox_size_mm": [10.0, 20.0, 30.0]}
        ]
    }

    assert make_assembly._measured_bbox_min(report) is None
