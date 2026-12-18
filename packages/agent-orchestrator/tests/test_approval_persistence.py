from __future__ import annotations

from collections.abc import Iterable

import pytest
from design_state import ApprovalDecision, StateStore, Transform

from agent_orchestrator.approval_gates import (
    ApprovalActorError,
    ApprovalGateError,
    ApprovalGateService,
    DuplicateApprovalDecisionError,
    ImmutableApprovalDecisionError,
    REQUIRED_RELEASE_GATES,
    StaleApprovalDecisionError,
)


def _publish_reviewed_generation(
    store: StateStore,
    *,
    x_mm: float,
    message: str,
):
    store.save(Transform(id="xf-reviewed", translation_mm=(x_mm, 0.0, 0.0)))
    return store.commit(message, changed=["xf-reviewed"])


def _record(
    service: ApprovalGateService,
    version,
    *,
    decision_id: str,
    gate: str,
    decision: str = "approved",
    supersedes: str | None = None,
):
    return service.record_decision(
        generation_id=version.id,
        state_hash=version.state_hash,
        decision_id=decision_id,
        gate=gate,
        decision=decision,
        actor_id="reviewer-one",
        rationale=f"Human review for {gate}.",
        recorded_at="2026-07-15T20:00:00Z",
        affected_entities=["xf-reviewed"],
        supersedes=supersedes,
    )


def _approve_gates(
    service: ApprovalGateService,
    version,
    gates: Iterable[str],
) -> None:
    for index, gate in enumerate(gates):
        _record(
            service,
            version,
            decision_id=f"apv-gate-{index}",
            gate=gate,
        )


def test_decision_persists_across_service_restart_and_uses_canonical_hash(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    reviewed = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish reviewed design",
    )

    decision = _record(
        ApprovalGateService(state_root),
        reviewed,
        decision_id="apv-persistent-design",
        gate="design_review",
    )

    restarted = ApprovalGateService(state_root)
    loaded = restarted.effective_gate_decision(
        "design_review",
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )
    assert loaded == decision
    assert loaded is not decision
    assert loaded.actor_kind == "human"
    assert loaded.decision_hash == decision.decision_hash
    assert len(loaded.decision_hash) == 64
    assert StateStore(state_root).load(decision.id) == decision


def test_model_actor_is_rejected_without_persisting_a_decision(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    reviewed = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish reviewed design",
    )
    service = ApprovalGateService(state_root)

    with pytest.raises(ApprovalActorError, match="human-only"):
        service.record_decision(
            generation_id=reviewed.id,
            state_hash=reviewed.state_hash,
            decision_id="apv-model-attempt",
            gate="design_review",
            decision="approved",
            actor_id="model-router",
            actor_kind="model",
            rationale="The model selected approve.",
        )

    assert StateStore(state_root).by_type("approval_decision") == []


def test_wrong_hash_and_stale_decision_object_are_rejected(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    first = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish first design",
    )
    service = ApprovalGateService(state_root)

    with pytest.raises(StaleApprovalDecisionError, match="state hash does not match"):
        service.record_decision(
            generation_id=first.id,
            state_hash="f" * 64,
            decision_id="apv-wrong-hash",
            gate="design_review",
            decision="approved",
            actor_id="reviewer-one",
            rationale="Reviewed the wrong snapshot.",
        )

    stale = ApprovalDecision(
        id="apv-stale-object",
        gate="design_review",
        decision="approved",
        generation=first.id,
        state_hash=first.state_hash,
        actor_id="reviewer-one",
        rationale="Reviewed the first generation.",
        recorded_at="2026-07-15T20:00:00Z",
    )
    second = _publish_reviewed_generation(
        store,
        x_mm=2.0,
        message="Publish changed design",
    )

    with pytest.raises(StaleApprovalDecisionError, match="stale"):
        service.record_decision(
            stale,
            generation_id=second.id,
            state_hash=second.state_hash,
        )
    assert (
        service.effective_decisions(
            generation_id=second.id,
            state_hash=second.state_hash,
        )
        == []
    )


def test_new_generation_invalidates_prior_effective_decisions(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    first = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish first design",
    )
    service = ApprovalGateService(state_root)
    old = _record(
        service,
        first,
        decision_id="apv-first-generation",
        gate="design_review",
    )

    second = _publish_reviewed_generation(
        store,
        x_mm=2.0,
        message="Publish changed design",
    )

    assert (
        service.effective_decisions(
            generation_id=second.id,
            state_hash=second.state_hash,
        )
        == []
    )
    assert service.effective_decisions(
        generation_id=first.id,
        state_hash=first.state_hash,
    ) == [old]


def test_exact_replay_is_idempotent_and_decision_ids_are_immutable(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    reviewed = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish reviewed design",
    )
    service = ApprovalGateService(state_root)
    first = _record(
        service,
        reviewed,
        decision_id="apv-immutable-design",
        gate="design_review",
    )

    replay = service.record_decision(
        first,
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )
    assert replay == first
    assert len(StateStore(state_root).by_type("approval_decision")) == 1

    conflicting_payload = first.model_dump(mode="json")
    conflicting_payload["rationale"] = "Attempted rewrite."
    conflicting_payload["decision_hash"] = ""
    conflicting = ApprovalDecision.model_validate(conflicting_payload)
    with pytest.raises(ImmutableApprovalDecisionError, match="immutable"):
        service.record_decision(
            conflicting,
            generation_id=reviewed.id,
            state_hash=reviewed.state_hash,
        )

    assert StateStore(state_root).load(first.id) == first


def test_duplicate_gate_requires_explicit_immutable_supersession(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    reviewed = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish reviewed design",
    )
    service = ApprovalGateService(state_root)
    first = _record(
        service,
        reviewed,
        decision_id="apv-design-approved",
        gate="design_review",
    )

    with pytest.raises(DuplicateApprovalDecisionError, match="already has"):
        _record(
            service,
            reviewed,
            decision_id="apv-design-duplicate",
            gate="design_review",
        )

    replacement = _record(
        service,
        reviewed,
        decision_id="apv-design-rejected",
        gate="design_review",
        decision="rejected",
        supersedes=first.id,
    )
    assert (
        service.effective_gate_decision(
            "design_review",
            generation_id=reviewed.id,
            state_hash=reviewed.state_hash,
        )
        == replacement
    )
    assert service.effective_decisions(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
        include_superseded=True,
    ) == [first, replacement]


def test_named_waiver_is_metadata_and_does_not_synthesize_gate_approval(tmp_path):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    reviewed = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish reviewed design",
    )
    service = ApprovalGateService(state_root)
    rejection = _record(
        service,
        reviewed,
        decision_id="apv-manufacturing-rejected",
        gate="manufacturing_review",
        decision="rejected",
    )
    waiver = service.record_waiver(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
        decision_id="apv-manufacturing-waiver",
        covered_checks=["cosmetic-finish", "manufacturing_review"],
        actor_id="reviewer-two",
        rationale="Accept the documented cosmetic deviation only.",
        recorded_at="2026-07-15T20:01:00Z",
    )

    assert (
        service.effective_gate_decision(
            "manufacturing_review",
            generation_id=reviewed.id,
            state_hash=reviewed.state_hash,
        )
        == rejection
    )
    assert service.effective_waivers(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
        check_name="cosmetic-finish",
    ) == [waiver]
    status = service.release_status(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )
    assert status["gates"]["manufacturing_review"] == {
        "status": "rejected",
        "satisfied": False,
        "actor_authenticated": False,
        "decision_id": rejection.id,
        "waiver_ids": [waiver.id],
    }
    assert not status["all_required_decisions_approved"]

    with pytest.raises(DuplicateApprovalDecisionError, match="active waiver"):
        service.record_waiver(
            generation_id=reviewed.id,
            state_hash=reviewed.state_hash,
            decision_id="apv-overlapping-waiver",
            covered_checks=["cosmetic-finish"],
            actor_id="reviewer-two",
            rationale="Duplicate coverage is not an independent decision.",
        )


def test_final_release_requires_every_explicit_gate_and_physical_is_nonwaivable(
    tmp_path,
):
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    reviewed = _publish_reviewed_generation(
        store,
        x_mm=1.0,
        message="Publish reviewed design",
    )
    service = ApprovalGateService(state_root)
    with pytest.raises(ApprovalGateError, match="prior explicit approvals"):
        _record(
            service,
            reviewed,
            decision_id="apv-premature-final",
            gate="final_release",
        )
    _approve_gates(
        service,
        reviewed,
        ("design_review", "manufacturing_review", "supplier_release"),
    )
    physical_waiver = service.record_waiver(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
        decision_id="apv-physical-waiver",
        covered_checks=["physical_validation"],
        actor_id="reviewer-two",
        rationale="Document why testing was requested later.",
    )

    status = service.release_status(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )
    assert status["required_gates"] == list(REQUIRED_RELEASE_GATES)
    assert status["gates"]["physical_validation"] == {
        "status": "missing",
        "satisfied": False,
        "actor_authenticated": False,
        "decision_id": None,
        "waiver_ids": [physical_waiver.id],
    }
    assert status["blocking_gates"] == ["physical_validation", "final_release"]
    assert not service.all_required_decisions_approved(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )

    _record(
        service,
        reviewed,
        decision_id="apv-physical-approved",
        gate="physical_validation",
    )
    assert service.release_status(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )["blocking_gates"] == ["final_release"]

    _record(
        service,
        reviewed,
        decision_id="apv-final-approved",
        gate="final_release",
    )
    assert service.all_required_decisions_approved(
        generation_id=reviewed.id,
        state_hash=reviewed.state_hash,
    )
