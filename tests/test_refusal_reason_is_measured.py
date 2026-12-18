"""A refusal must say what actually happened, not a fixed sentence.

WHY THIS FILE EXISTS
`make_assembly` used to write one string -- "executor returned without a measured
solid" -- whenever a part did not publish and no other detail had been set. It was a
default, never a measurement.

Measured on the retained run `looper-output/loop-workspace/bench-B.json` (2026-08-01):
of 24 refusals, **17 carry that string** and 7 carry a specific cause -- a planning
capability limit, a deterministic generation check, a visual verification failure.
Among the 17, the six desk parts have, in their own `part_ir.json`, `solid_count=1`,
`verification_report.status="pass"`, `missing_or_failed=[]` and `verdict="PASS"`. The
geometry was built, measured and found correct; the publication gate downgraded it to
PRELIMINARY over a coverage class, and that reason was computed inside the executor
and discarded.

An earlier revision of this docstring said all 24, corrected 2026-08-02 by adversarial
review. The 7 specific refusals were always reported truthfully; only the defaulted
majority was not.

A refusal column reporting a fabricated cause is worse than one reporting nothing: it
sends every reader hunting a geometry bug that does not exist. Two sessions were spent
doing exactly that.

Every test here asserts BOTH directions -- the true reason appears AND the fabricated
one does not -- because a gate that cannot fail verifies nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from make_assembly import PartOutcome, _refusal_reason, _string_list  # noqa: E402

_FABRICATED = "executor returned without a measured solid"


def _outcome(**overrides: object) -> PartOutcome:
    fields: dict[str, object] = {
        "key": "part-1",
        "name": "Desktop Panel",
        "brief": "rectangular plate flat faces; overall 1400 x 700 x 25 mm.",
    }
    fields.update(overrides)
    return PartOutcome(**fields)  # type: ignore[arg-type]


def test_the_fixed_string_survives_only_for_the_state_it_describes() -> None:
    """It was always true for exactly one case. Keep it there and nowhere else."""

    reason = _refusal_reason(_outcome(solid_count=None))
    assert reason == _FABRICATED

    reason = _refusal_reason(_outcome(solid_count=0))
    assert reason == _FABRICATED


def test_a_measured_solid_that_verified_and_did_not_publish_says_so() -> None:
    """The state of every RETAINED part measured by this system.

    This is the case the fixed string described wrongly 17 times out of 24.
    """

    reason = _refusal_reason(
        _outcome(
            solid_count=1,
            verification_status="pass",
            publication_status="preliminary",
            coverage_classes=["unit-bearing-scalar"],
            publication_limitations=[
                "artifact-only verification measured the overall envelope or generic "
                "integrity, but did not measure every stated pitch, bore, feature "
                "count, fastener size, or other quantitative constraint"
            ],
        )
    )

    # The refusing direction: the fabricated cause must be gone.
    assert _FABRICATED not in reason
    # The informing direction: each fact a reader needs to act must be present.
    assert "preliminary" in reason
    assert "unit-bearing-scalar" in reason
    assert "solid_count=1" in reason
    assert "did not measure every stated" in reason


def test_a_failed_verification_is_reported_as_a_verification_failure() -> None:
    """Distinct from a coverage downgrade, and must not be confused with it."""

    reason = _refusal_reason(
        _outcome(
            solid_count=1,
            verification_status="fail",
            publication_status="preliminary",
        )
    )

    assert _FABRICATED not in reason
    assert "verification returned 'fail'" in reason


def test_a_manifest_without_the_new_keys_still_produces_a_usable_reason() -> None:
    """An artifact predating these keys must degrade, never crash or lie."""

    reason = _refusal_reason(
        _outcome(
            solid_count=1,
            verification_status="pass",
            publication_status="preliminary",
        )
    )

    assert _FABRICATED not in reason
    assert "preliminary" in reason


def test_a_reason_stored_as_one_string_is_not_split_into_letters() -> None:
    """`str` is iterable, and treating it as a list of reasons reads as ~100 of them."""

    assert _string_list("one whole reason") == ["one whole reason"]
    assert _string_list(["a", "b"]) == ["a", "b"]
    assert _string_list(None) == []
    assert _string_list(7) == []
    assert _string_list("") == []


def test_a_failed_verification_never_lists_passing_checks_as_the_failure() -> None:
    """The colon must not turn successes into the reported cause.

    Found by adversarial review 2026-08-02. The first version appended
    `passed_checks` directly after "returned 'fail':", so a real outcome rendered as

        geometry verification returned 'fail': artifact_integrity; overall_envelope

    naming two checks that PASSED as though they were the failure, while the gate's
    own limitation -- the actual cause -- was dropped entirely. That is this
    function's own defect reappearing one layer in: a message describing a state
    which is not the state.
    """

    reason = _refusal_reason(
        _outcome(
            solid_count=1,
            verification_status="fail",
            passed_checks=["artifact_integrity", "overall_envelope"],
            publication_limitations=["material:steel was not attempted"],
            coverage_classes=["unit-bearing-scalar"],
        )
    )

    assert _FABRICATED not in reason
    assert "returned 'fail'" in reason
    # Passing checks may appear, but only labelled as what they are.
    assert "checks that PASSED" in reason
    assert "fail': artifact_integrity" not in reason
    # The real cause must survive rather than being discarded on this branch.
    assert "material:steel was not attempted" in reason
    assert "unit-bearing-scalar" in reason
