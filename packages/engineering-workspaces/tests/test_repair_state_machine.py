from __future__ import annotations

from copy import deepcopy

import pytest

from engineering_workspaces.repair import (
    Diagnostic,
    DiagnosticClass,
    RepairBudget,
    RepairCandidate,
    RepairPromptKind,
    RepairStateMachine,
    route_diagnostic,
)

HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64


@pytest.mark.parametrize(
    ("diagnostic", "expected"),
    [
        (DiagnosticClass.SYNTAX_ERROR, RepairPromptKind.COMPILER_SOURCE_POLICY),
        (
            DiagnosticClass.CAD_KERNEL_EXCEPTION,
            RepairPromptKind.CAD_KERNEL_TOPOLOGY,
        ),
        (
            DiagnosticClass.DIMENSIONAL_FAILURE,
            RepairPromptKind.DIMENSIONAL_VERIFICATION,
        ),
        (DiagnosticClass.VISUAL_OMISSION, RepairPromptKind.VISUAL_VERIFICATION),
        (
            DiagnosticClass.STATIC_COLLISION,
            RepairPromptKind.ASSEMBLY_INTERFERENCE,
        ),
        (
            DiagnosticClass.MANUFACTURING_RULE_FAILURE,
            RepairPromptKind.MANUFACTURING_RULE,
        ),
    ],
)
def test_diagnostics_route_to_the_most_specific_prompt(
    diagnostic: DiagnosticClass,
    expected: RepairPromptKind,
) -> None:
    assert route_diagnostic(diagnostic) is expected


def test_every_diagnostic_has_an_explicit_route_or_terminal_disposition() -> None:
    routes = {diagnostic: route_diagnostic(diagnostic) for diagnostic in DiagnosticClass}

    assert set(routes) == set(DiagnosticClass)
    assert routes[DiagnosticClass.CAPABILITY_LIMIT_REACHED] is None
    assert (
        routes[DiagnosticClass.REQUIREMENT_REGRESSION]
        is RepairPromptKind.COMPILER_SOURCE_POLICY
    )
    assert all(
        route is None
        or route.authoring_prompt_kind.value == route.value
        for route in routes.values()
    )


def _budget() -> RepairBudget:
    return RepairBudget(
        max_model_calls=8,
        max_tokens=10_000,
        max_attempts=8,
        per_prompt_attempts={kind: 3 for kind in RepairPromptKind},
    )


def _diagnostic() -> Diagnostic:
    return Diagnostic(
        diagnostic_id="diagnostic-dimension",
        classification=DiagnosticClass.DIMENSIONAL_FAILURE,
        message="one named dimension missed its tolerance",
        responsible_paths=("source/parts/member.py",),
        requirement_ids=("requirement-length",),
    )


def _reserve(
    machine: RepairStateMachine,
    reservation_id: str,
    *,
    token_limit: int,
) -> str:
    reservation = machine.reserve_attempt(
        reservation_id,
        diagnostic=_diagnostic(),
        token_limit=token_limit,
    )
    assert reservation is not None
    return reservation.reservation_id


def test_verified_initial_baseline_retains_reserved_budget_and_checkpoints() -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset(),
        allowed_edit_scope=("source",),
        budget=_budget(),
    )
    reservation = machine.reserve_attempt(
        "reservation-initial",
        RepairPromptKind.INITIAL_IMPLEMENTATION,
        token_limit=500,
    )
    assert reservation is not None
    machine.reconcile_attempt(
        reservation.reservation_id,
        tokens_used=320,
    )

    machine.accept_verified_baseline(
        revision_hash=HASH_B,
        passing_requirement_ids=frozenset({"requirement-generated"}),
    )
    restored = RepairStateMachine.from_checkpoint_payload(
        machine.to_checkpoint_payload()
    )

    assert restored.accepted_revision_hash == HASH_B
    assert restored.passing_requirement_ids == frozenset({"requirement-generated"})
    assert restored.budget.model_calls_used == 1
    assert restored.budget.tokens_used == 320
    with pytest.raises(ValueError, match="already advanced"):
        restored.accept_verified_baseline(
            revision_hash=HASH_C,
            passing_requirement_ids=frozenset({"requirement-generated"}),
        )


def test_minimal_passing_patch_advances_the_accepted_revision() -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset(
            {"requirement-clearance", "requirement-interface"}
        ),
        allowed_edit_scope=("source/parts/member.py",),
        budget=_budget(),
    )
    candidate = RepairCandidate(
        candidate_id="candidate-repair-one",
        base_revision_hash=HASH_A,
        candidate_revision_hash=HASH_B,
        changed_paths=("source/parts/member.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset(
            {
                "requirement-clearance",
                "requirement-interface",
                "requirement-length",
            }
        ),
        failed_requirement_ids=frozenset(),
        unverified_requirement_ids=frozenset(),
        execution_passed=True,
        tokens_used=400,
    )

    reservation_id = _reserve(
        machine,
        "reservation-repair-one",
        token_limit=400,
    )
    decision = machine.evaluate(
        candidate,
        diagnostic=_diagnostic(),
        reservation_id=reservation_id,
    )

    assert decision.accepted is True
    assert machine.accepted_revision_hash == HASH_B
    assert machine.candidates == [(candidate, decision)]


def test_regressing_invariant_is_rejected_and_failed_candidate_is_retained() -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset(
            {"requirement-clearance", "requirement-interface"}
        ),
        allowed_edit_scope=("source/parts/member.py",),
        budget=_budget(),
    )
    candidate = RepairCandidate(
        candidate_id="candidate-regression",
        base_revision_hash=HASH_A,
        candidate_revision_hash=HASH_B,
        changed_paths=("source/parts/member.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset(
            {"requirement-interface", "requirement-length"}
        ),
        failed_requirement_ids=frozenset({"requirement-clearance"}),
        unverified_requirement_ids=frozenset(),
        execution_passed=True,
        tokens_used=400,
    )

    reservation_id = _reserve(
        machine,
        "reservation-regression",
        token_limit=400,
    )
    decision = machine.evaluate(
        candidate,
        diagnostic=_diagnostic(),
        reservation_id=reservation_id,
    )

    assert decision.accepted is False
    assert decision.regressed_requirement_ids == ("requirement-clearance",)
    assert machine.accepted_revision_hash == HASH_A
    assert machine.candidates[-1][0] is candidate


def test_stale_or_overbroad_patch_is_rejected_without_promotion() -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset({"requirement-interface"}),
        allowed_edit_scope=("source/parts/member.py",),
        budget=_budget(),
    )
    candidate = RepairCandidate(
        candidate_id="candidate-overbroad",
        base_revision_hash=HASH_C,
        candidate_revision_hash=HASH_B,
        changed_paths=("source/assemblies/unrelated.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset(
            {"requirement-interface", "requirement-length"}
        ),
        failed_requirement_ids=frozenset(),
        unverified_requirement_ids=frozenset(),
        execution_passed=True,
        tokens_used=200,
    )

    reservation_id = _reserve(
        machine,
        "reservation-overbroad",
        token_limit=200,
    )
    decision = machine.evaluate(
        candidate,
        diagnostic=_diagnostic(),
        reservation_id=reservation_id,
    )

    assert decision.accepted is False
    assert "stale-base-revision" in decision.reasons
    assert "edit-outside-scope:source/assemblies/unrelated.py" in decision.reasons


def test_budget_exhaustion_returns_truthful_capability_limit() -> None:
    budget = _budget()
    budget.max_model_calls = 0
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset({"requirement-interface"}),
        allowed_edit_scope=("source/parts/member.py",),
        budget=budget,
    )
    candidate = RepairCandidate(
        candidate_id="candidate-budget",
        base_revision_hash=HASH_A,
        candidate_revision_hash=HASH_B,
        changed_paths=("source/parts/member.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset(
            {"requirement-interface", "requirement-length"}
        ),
        failed_requirement_ids=frozenset(),
        unverified_requirement_ids=frozenset(),
        execution_passed=True,
        tokens_used=100,
    )

    decision = machine.evaluate(candidate, diagnostic=_diagnostic())
    limit = machine.capability_limit(
        failed_requirement_ids={"requirement-length"},
        unverified_requirement_ids={"requirement-analysis"},
        blocking_diagnostic_ids=("diagnostic-dimension",),
        safe_partial_artifacts=True,
    )

    assert decision.accepted is False
    assert decision.reasons == ("repair-budget-exhausted",)
    assert limit.last_accepted_revision == HASH_A
    assert limit.best_failed_candidate == "candidate-budget"
    assert limit.safe_partial_artifacts is True


def test_repair_checkpoint_preserves_exhausted_budget_and_failed_lineage() -> None:
    budget = _budget()
    budget.max_model_calls = 1
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset({"requirement-interface"}),
        allowed_edit_scope=("source/parts/member.py",),
        budget=budget,
    )
    candidate = RepairCandidate(
        candidate_id="candidate-before-restart",
        base_revision_hash=HASH_A,
        candidate_revision_hash=HASH_B,
        changed_paths=("source/parts/member.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset({"requirement-interface"}),
        failed_requirement_ids=frozenset({"requirement-length"}),
        unverified_requirement_ids=frozenset(),
        execution_passed=False,
        tokens_used=100,
        failure_classification=DiagnosticClass.DIMENSIONAL_FAILURE,
    )
    reservation_id = _reserve(
        machine,
        "reservation-before-restart",
        token_limit=100,
    )
    first = machine.evaluate(
        candidate,
        diagnostic=_diagnostic(),
        reservation_id=reservation_id,
    )

    restored = RepairStateMachine.from_checkpoint_payload(
        machine.to_checkpoint_payload()
    )
    after_restart = RepairCandidate(
        candidate_id="candidate-after-restart",
        base_revision_hash=HASH_A,
        candidate_revision_hash=HASH_C,
        changed_paths=("source/parts/member.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset(
            {"requirement-interface", "requirement-length"}
        ),
        failed_requirement_ids=frozenset(),
        unverified_requirement_ids=frozenset(),
        execution_passed=True,
        tokens_used=100,
    )
    second = restored.evaluate(after_restart, diagnostic=_diagnostic())

    assert first.accepted is False
    assert restored.candidates[0][0] == candidate
    assert second.accepted is False
    assert "repair-budget-exhausted" in second.reasons


def test_outstanding_attempt_reservation_survives_restart_and_stays_charged() -> None:
    budget = _budget()
    budget.max_model_calls = 1
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset({"requirement-interface"}),
        allowed_edit_scope=("source/parts/member.py",),
        budget=budget,
    )

    reservation = machine.reserve_attempt(
        "reservation-provider-call",
        diagnostic=_diagnostic(),
        token_limit=500,
    )
    assert reservation is not None
    assert reservation.outstanding
    assert reservation.usage_tainted
    assert reservation.tokens_used is None
    assert budget.model_calls_used == 1
    assert budget.attempts_used == 1
    assert budget.tokens_reserved == 500

    restored = RepairStateMachine.from_checkpoint_payload(
        machine.to_checkpoint_payload()
    )

    assert restored.outstanding_reservations == (reservation,)
    assert (
        restored.reserve_attempt(
            "reservation-after-crash",
            diagnostic=_diagnostic(),
            token_limit=100,
        )
        is None
    )
    completed = restored.complete_attempt(
        reservation.reservation_id,
        tokens_used=120,
    )
    assert completed.completed
    assert not completed.usage_tainted
    assert restored.budget.tokens_reserved == 0
    assert restored.budget.tokens_used == 120


def test_attempt_reservation_idempotency_does_not_double_charge_budget() -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset(),
        allowed_edit_scope=("source/parts/member.py",),
        budget=_budget(),
    )

    first = machine.reserve_attempt(
        "reservation-stable",
        diagnostic=_diagnostic(),
        token_limit=250,
    )
    second = machine.reserve_attempt(
        "reservation-stable",
        diagnostic=_diagnostic(),
        token_limit=250,
    )

    assert first is not None
    assert second == first
    assert machine.budget.model_calls_used == 1
    assert machine.budget.attempts_used == 1
    assert machine.budget.tokens_reserved == 250
    with pytest.raises(ValueError, match="token limit changed"):
        machine.reserve_attempt(
            "reservation-stable",
            diagnostic=_diagnostic(),
            token_limit=251,
        )


@pytest.mark.parametrize("reported_tokens", [None, 401])
def test_indeterminate_or_out_of_bound_usage_consumes_full_reservation(
    reported_tokens: int | None,
) -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset(),
        allowed_edit_scope=("source/parts/member.py",),
        budget=_budget(),
    )
    reservation_id = _reserve(
        machine,
        "reservation-tainted",
        token_limit=400,
    )

    completed = machine.reconcile_attempt(
        reservation_id,
        tokens_used=reported_tokens,
    )

    assert completed.completed
    assert completed.usage_tainted
    assert completed.tokens_used is None
    assert machine.budget.tokens_reserved == 0
    assert machine.budget.tokens_used == 400
    restored = RepairStateMachine.from_checkpoint_payload(
        machine.to_checkpoint_payload()
    )
    assert restored.attempt_reservations == (completed,)
    with pytest.raises(ValueError, match="cannot be reconciled"):
        restored.complete_attempt(reservation_id, tokens_used=100)


def test_repair_checkpoint_restore_rejects_reservation_and_lineage_tampering() -> None:
    machine = RepairStateMachine(
        accepted_revision_hash=HASH_A,
        passing_requirement_ids=frozenset({"requirement-interface"}),
        allowed_edit_scope=("source/parts/member.py",),
        budget=_budget(),
    )
    reservation_id = _reserve(
        machine,
        "reservation-checkpoint",
        token_limit=100,
    )
    candidate = RepairCandidate(
        candidate_id="candidate-checkpoint",
        base_revision_hash=HASH_A,
        candidate_revision_hash=HASH_B,
        changed_paths=("source/parts/member.py",),
        target_diagnostic_ids=("diagnostic-dimension",),
        passed_requirement_ids=frozenset(
            {"requirement-interface", "requirement-length"}
        ),
        failed_requirement_ids=frozenset(),
        unverified_requirement_ids=frozenset(),
        execution_passed=True,
        tokens_used=100,
    )
    assert machine.evaluate(
        candidate,
        diagnostic=_diagnostic(),
        reservation_id=reservation_id,
    ).accepted
    payload = machine.to_checkpoint_payload()

    wrong_counter = deepcopy(payload)
    wrong_counter["budget"]["model_calls_used"] = 0  # type: ignore[index]
    with pytest.raises(ValueError):
        RepairStateMachine.from_checkpoint_payload(wrong_counter)

    wrong_binding = deepcopy(payload)
    wrong_binding["attempt_reservations"][0]["candidate_id"] = (  # type: ignore[index]
        "candidate-other"
    )
    with pytest.raises(ValueError, match="reservation binding is invalid"):
        RepairStateMachine.from_checkpoint_payload(wrong_binding)

    wrong_lineage = deepcopy(payload)
    wrong_lineage["accepted_revision_hash"] = HASH_C
    with pytest.raises(ValueError, match="accepted lineage"):
        RepairStateMachine.from_checkpoint_payload(wrong_lineage)

    wrong_shape = deepcopy(payload)
    wrong_shape["candidates"][0]["candidate"]["changed_paths"] = (  # type: ignore[index]
        "source/parts/member.py",
    )
    with pytest.raises(ValueError, match="must be an array"):
        RepairStateMachine.from_checkpoint_payload(wrong_shape)
