"""The scheduler must schedule the nominations the canonical state carries.

`HANDOFF.md` has recorded this line as unpinned since 2026-08-04: mutating

    nominated_measurements = self._nominated_measurements_for_state(canonical_state)

to `()` in `_verify_and_publish` left the whole suite byte-identical. Re-confirmed on
2026-08-05, this time against the two tests that look like they should catch it --
`test_a_nomination_schedules_its_own_measurement` and
`test_both_derivations_see_the_same_nominations` both still pass, seven each.

The reason is structural: **both exercise the HELPER, not the CALL SITE.**
`_nominated_measurements_for_state` and `_generated_verification_requirements` are called
directly by those tests, so replacing the scheduler's use of them is invisible.

Why the line matters. Two sites derive the check set from the same pair of calls:

    _identity_checks       folds the checks into the artifact REUSE IDENTITY
    _verify_and_publish    SCHEDULES the checks that actually run

and the scheduler's own comment states the invariant: *"the reuse identity and the scheduled
check set cannot describe different measurements."* Break this line and the identity still
carries the nominations while the run measures without them -- an artifact that hashes as one
thing and was measured as another, which is the defect class behind eight findings in one
session.

This drives the real executor and spies on the consumer, so it fails when the wiring between
them is cut rather than when either end is edited. The canonical state is replaced with one
carrying a known nomination, because reaching a nomination through the live planner would
need a model call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_orchestrator import generated_cad as generated_cad_module
from agent_orchestrator.generated_cad import GeneratedCadExecutor
from test_generated_cad_replay_cache import _execute, _executor, _GovernedRouter

_NOMINATION = "hole_pattern.hole_diameter_mm"


class _Spy:
    """Records what the scheduler passed, without changing what it returns."""

    def __init__(self, real) -> None:
        self._real = real
        self.seen: list[tuple[str, ...]] = []

    def __call__(self, brief: str, *, nominated_measurements=()) -> Any:
        self.seen.append(tuple(nominated_measurements))
        return self._real(brief, nominated_measurements=nominated_measurements)


def _state_with_a_nomination(real_state):
    """The canonical state, with one mandatory record nominating a hole measurement."""

    records = list(real_state.spec.requirements)
    assert records, "the fixture state carries no requirements to nominate against"
    nominated = records[0].model_copy(
        update={
            "mandatory": True,
            "acceptance_threshold": {
                "kind": "feature_dimension",
                "measurement": "hole_diameter",
                "path": _NOMINATION,
                "unit": "mm",
                "value": 9.0,
                "comparison": "equals",
            },
        }
    )
    spec = real_state.spec.model_copy(update={"requirements": [nominated, *records[1:]]})
    return real_state.model_copy(update={"spec": spec})


@pytest.fixture()
def _spy(monkeypatch: pytest.MonkeyPatch) -> _Spy:
    spy = _Spy(generated_cad_module._generated_verification_requirements)
    monkeypatch.setattr(
        generated_cad_module, "_generated_verification_requirements", spy
    )
    # A classmethod, so the patch takes (cls, request, design_state).
    real = GeneratedCadExecutor._validated_canonical_state.__func__

    def _patched(cls, request, design_state):
        return _state_with_a_nomination(real(cls, request, design_state))

    monkeypatch.setattr(
        GeneratedCadExecutor, "_validated_canonical_state", classmethod(_patched)
    )
    return spy


def test_the_scheduler_receives_the_states_nominations(
    tmp_path: Path, _spy: _Spy
) -> None:
    router = _GovernedRouter(tmp_path / "audit.jsonl")
    executor, _factory, _kwargs = _executor(tmp_path, router)
    failure: Exception | None = None
    try:
        _execute(executor, generation="gen-pin", execution_id="plan-pin")
    except Exception as exc:  # noqa: BLE001 - the refusal itself is not the assertion
        failure = exc

    assert _spy.seen, (
        "the check derivation was never reached; the harness did not run. "
        f"the run ended with {type(failure).__name__ if failure else 'no error'}: "
        f"{str(failure)[:300]}"
    )
    # EVERY derivation must see them, not merely one. Measured: the run derives the check
    # set twice -- once for the reuse identity and once for the scheduler -- and an `any`
    # assertion is satisfied by the identity call alone, so it passes with the scheduler
    # cut. That is exactly the shape this file exists to catch, and the first version of
    # this assertion had it.
    assert all(_NOMINATION in seen for seen in _spy.seen), (
        "a derivation ran without the nominations the canonical state carries, so the "
        "reuse identity and the scheduled check set describe different measurements; "
        f"the calls were {_spy.seen!r}"
    )
    assert len(_spy.seen) >= 2, (
        "expected both the identity and the scheduler derivations; only "
        f"{len(_spy.seen)} ran, so this no longer covers the scheduler"
    )
