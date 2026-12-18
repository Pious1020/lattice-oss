from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

import agent_orchestrator.approval_gates as approval_gates_module
from agent_orchestrator.approval_gates import (
    ApprovalActorError,
    ApprovalGateError,
    ApprovalGateService,
    ApprovalIntegrityError,
    ImmutableApprovalDecisionError,
    REQUIRED_RELEASE_GATES,
    ReleaseAuthorizationReplayError,
    StaleApprovalDecisionError,
)
from agent_orchestrator.engineering_lifecycle import (
    LifecycleCommand,
    LifecycleCriterionEvaluation,
    UniversalLifecycleEngine,
    _canonical_hash,
)
from design_planner import UniversalPlanner
from design_state import (
    ApprovalDecision,
    ArtifactRecord,
    EngineeringClaim,
    EngineeringTruthState,
    EvidenceBinding,
    FactClassification,
    FinalReleaseDecisionContext,
    LifecycleStage,
    ProgramDecision,
    Provenance,
    RELEASE_AUTHORIZATION_ROLE_BY_GATE,
    ReleaseAuthorizationWithdrawal,
    ReleaseDecisionBinding,
    ReleaseState,
    StateStore,
    Transform,
    UniversalEvidenceRecord,
    UniversalProjectState,
    VerificationResult,
    WorkState,
)
from design_state.engineering import ReleaseAuthorization

CREATED = "2026-07-26T12:00:00Z"
EVALUATOR_ROOT = "test.release-lifecycle-root"
EVALUATOR_ISSUER = "test.release-lifecycle-issuer"
EVALUATOR_KEY = bytes.fromhex("19" * 32)
ACTOR_ROOT = "test.release-human-root"
ACTOR_ISSUER = "test.release-human-issuer"
ACTOR_KEY_ID = "test-release-human-key-2026-07"
ACTOR_AUDIENCE = "lattice.release-authority"
ACTOR_ENVIRONMENT = "test-release-environment"
ACTOR_KEY = bytes.fromhex("2a" * 32)
FORGED_KEY = bytes.fromhex("ff" * 32)


def _engine() -> UniversalLifecycleEngine:
    return UniversalLifecycleEngine(
        trusted_evaluator_keys={
            (EVALUATOR_ROOT, EVALUATOR_ISSUER): EVALUATOR_KEY,
        }
    )


def _service(
    state_root: Path,
    *,
    revoked_actor_credentials: tuple[
        tuple[str, str, str],
        ...,
    ] = (),
    clock: Callable[[], datetime] | None = None,
) -> ApprovalGateService:
    return ApprovalGateService(
        state_root,
        trusted_actor_keys={
            (ACTOR_ROOT, ACTOR_ISSUER, ACTOR_KEY_ID): ACTOR_KEY,
        },
        revoked_actor_credentials=revoked_actor_credentials,
        actor_audience=ACTOR_AUDIENCE,
        actor_environment_id=ACTOR_ENVIRONMENT,
        clock=clock or (lambda: datetime.now(timezone.utc)),
        trusted_evaluator_keys={
            (EVALUATOR_ROOT, EVALUATOR_ISSUER): EVALUATOR_KEY,
        },
    )


def _complete_authenticated_checkpoints(
    state: UniversalProjectState,
) -> UniversalProjectState:
    engine = _engine()
    current = state
    for sequence in range(1, 14):
        program = current.engineering_program
        assert program is not None
        checkpoint = program.lifecycle_checkpoints[sequence - 1]
        allowed_outputs = engine.allowed_output_record_ids(
            current,
            checkpoint.stage,
        )
        preferred_output = {
            LifecycleStage.ANALYSIS_AND_SIMULATION: (
                "evidence-release-authorization"
            ),
            LifecycleStage.VERIFICATION: (
                "evidence-binding-release-authorization"
            ),
        }.get(checkpoint.stage)
        output_record_id = (
            preferred_output
            if preferred_output in allowed_outputs
            else allowed_outputs[0]
            if allowed_outputs
            else None
        )
        assert output_record_id is not None, (
            sequence,
            checkpoint.stage,
        )
        records = engine._record_payloads(current)
        output_record_hashes = {
            output_record_id: _canonical_hash(records[output_record_id])
        }
        evidence_record_hashes = {
            evidence_id: _canonical_hash(records[evidence_id])
            for evidence_id in checkpoint.required_evidence_ids
        }
        evaluations = tuple(
            LifecycleCriterionEvaluation.signed(
                trust_key=EVALUATOR_KEY,
                evaluation_id=(
                    f"evaluation-release-authorization-"
                    f"{checkpoint.sequence}-{index}"
                ),
                checkpoint_id=checkpoint.id,
                stage=checkpoint.stage,
                criterion=criterion,
                trust_root_id=EVALUATOR_ROOT,
                issuer_id=EVALUATOR_ISSUER,
                evaluator_id=EVALUATOR_ISSUER,
                evaluator_version="1.0.0",
                status="satisfied",
                parent_revision_id=current.spec.revision_id,
                parent_state_hash=current.state_hash,
                output_record_hashes=output_record_hashes,
                evidence_record_hashes=evidence_record_hashes,
                evaluation_method=(
                    "Fixture authority evaluated the exact criterion against "
                    "the content-bound stage records."
                ),
                summary="The exact stage criterion is satisfied.",
            )
            for index, criterion in enumerate(
                checkpoint.exit_criteria,
                start=1,
            )
        )
        command = LifecycleCommand(
            command_id=f"command-release-authorization-{sequence:02d}",
            expected_revision_id=current.spec.revision_id,
            expected_state_hash=current.state_hash,
            stage=checkpoint.stage,
            actor="test-engineering-agent",
            requested_at=f"2026-07-26T12:{sequence:02d}:00Z",
            concise_rationale=(
                f"Complete authenticated release checkpoint {sequence}."
            ),
            output_record_ids=(output_record_id,),
            evidence_ids=checkpoint.required_evidence_ids,
            criterion_evaluations=evaluations,
        )
        current, _receipt = engine.transition(
            current,
            command,
            new_revision_id=f"revision-release-checkpoint-{sequence:02d}",
            created_at=f"2026-07-26T12:{sequence:02d}:30Z",
        )
    return current


def _verified_candidate() -> UniversalProjectState:
    state = UniversalPlanner().plan(
        "Create a serviceable mechanical system for a 2 kN weather-exposed duty.",
        use_model=False,
        created_at=CREATED,
    )
    program = state.engineering_program
    assert program is not None
    requirement = state.spec.requirements[0]
    evidence = UniversalEvidenceRecord(
        id="evidence-release-authorization",
        evidence_type="deterministic_requirement_check",
        producer="release-authorization-fixture",
        tool_id="test.requirement-check",
        tool_version="1.0.0",
        input_hashes=["1" * 64],
        output_hashes=["2" * 64],
        method="Independent deterministic fixture check.",
        created_at=CREATED,
        requirement_ids=[requirement.id],
        configuration_ids=[program.configurations[0].id],
        dependency_fingerprint="d" * 64,
        configuration_fingerprint="e" * 64,
        applicability_fingerprint="f" * 64,
        revision_id=state.spec.revision_id,
        result=VerificationResult.PASS,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-verifier",
            created_at=CREATED,
            input_hashes=["1" * 64],
        ),
    )
    artifact = ArtifactRecord(
        id="artifact-release-authorization",
        artifact_type="fixture_design",
        graph_node_ids=[state.graph.nodes[0].id],
        revision_id=state.spec.revision_id,
        path_or_identity="fixture://release-design",
        media_type="application/vnd.lattice.fixture",
        content_hash="7" * 64,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-design-authority",
            created_at=CREATED,
        ),
    )
    prototype_artifact = ArtifactRecord(
        id="artifact-prototype-release-authorization",
        artifact_type="fixture_prototype",
        graph_node_ids=[state.graph.nodes[0].id],
        revision_id=state.spec.revision_id,
        path_or_identity="fixture://release-prototype",
        media_type="application/vnd.lattice.fixture",
        content_hash="8" * 64,
        provenance=Provenance(
            classification=FactClassification.VERIFIED_RESULT,
            actor="test-prototype-authority",
            created_at=CREATED,
        ),
    )
    binding = EvidenceBinding(
        id="evidence-binding-release-authorization",
        evidence_id=evidence.id,
        claim_id="claim-release-authorization",
        evidence_class="deterministic",
        revision_id=program.revision_id,
        dependency_fingerprint="3" * 64,
        configuration_fingerprint=program.configurations[0].fingerprint,
        applicability_fingerprint="4" * 64,
        validity="current",
    )
    claim = EngineeringClaim(
        id="claim-release-authorization",
        statement="The mandatory fixture requirement passes.",
        status="passed",
        truth_state=EngineeringTruthState.DETERMINISTIC,
        requirement_ids=(requirement.id,),
        evidence_binding_ids=(binding.id,),
        mandatory=True,
    )
    decision = ProgramDecision(
        id="decision-release-authorization",
        question="Which release concept is selected?",
        outcome="Use the deterministic fixture concept.",
        rationale="The fixture concept satisfies the bounded test mission.",
        owner="test-design-authority",
        status="approved",
    )
    claim_graph = program.claim_evidence_graph.model_copy(
        update={"claims": (claim,), "evidence_bindings": (binding,)}
    )
    release_program = program.model_copy(
        update={
            "claim_evidence_graph": claim_graph,
            "release_boundaries": tuple(
                boundary.model_copy(
                    update={
                        "status": "release_ready",
                        "claim_ids": (claim.id,),
                    }
                )
                for boundary in program.release_boundaries
            ),
            "decisions": (decision,),
        }
    )
    criterion = state.spec.verification_criteria[0]
    verification_task_id = criterion.verification_task_id
    release_spec = state.spec.model_copy(
        update={
            "evidence": [evidence],
            "artifacts": [artifact, prototype_artifact],
            "requirements": [
                requirement.model_copy(update={"evidence_ids": [evidence.id]}),
                *state.spec.requirements[1:],
            ],
            "verification_criteria": [
                item.model_copy(
                    update={
                        "evidence_ids": [evidence.id],
                        "result": VerificationResult.PASS,
                    }
                )
                if item.id == criterion.id
                else item
                for item in state.spec.verification_criteria
            ],
            "tasks": [
                task.model_copy(
                    update={
                        "status": WorkState.COMPLETED,
                        "result": VerificationResult.PASS,
                        "evidence_ids": [evidence.id],
                    }
                )
                if task.id == verification_task_id
                else task
                for task in state.spec.tasks
            ],
        }
    )
    candidate = UniversalProjectState.seal(
        id=state.id,
        spec=release_spec,
        graph=state.graph,
        engineering_program=release_program,
        revision_history=state.revision_history,
    )
    verified = _complete_authenticated_checkpoints(candidate)
    assert _engine().authenticated_production_release_checkpoint(verified)
    return verified


def _publish(
    store: StateStore,
    candidate: UniversalProjectState,
    *,
    message: str,
):
    store.save(candidate)
    return store.commit(message, changed=[candidate.id])


def _signed_gate(
    generation,
    *,
    project_id: str,
    gate: str,
    index: int,
    trust_key: bytes = ACTOR_KEY,
    actor_id: str | None = None,
    roles: tuple[str, ...] | None = None,
    authorized_scopes: tuple[str, ...] | None = None,
    final_release_context: FinalReleaseDecisionContext | None = None,
    supersedes: str | None = None,
    key_id: str = ACTOR_KEY_ID,
    audience: str = ACTOR_AUDIENCE,
    environment_id: str = ACTOR_ENVIRONMENT,
    authentication_event_id: str | None = None,
    recorded_at: str | None = None,
) -> ApprovalDecision:
    recorded_at = recorded_at or f"2026-07-26T13:0{index}:00Z"
    return ApprovalDecision.signed(
        trust_key=trust_key,
        trust_root_id=ACTOR_ROOT,
        issuer_id=ACTOR_ISSUER,
        key_id=key_id,
        audience=audience,
        environment_id=environment_id,
        organization_id="test-release-organization",
        credential_id=f"credential-release-reviewer-{index}",
        roles=roles or (RELEASE_AUTHORIZATION_ROLE_BY_GATE[gate],),
        authorized_scopes=authorized_scopes
        or (
            f"approval-gate:{gate}",
            f"project:{project_id}",
        ),
        authentication_method="webauthn",
        authentication_event_id=(
            authentication_event_id or f"authentication-event-{index}"
        ),
        issued_at=recorded_at,
        expires_at="2027-07-26T14:00:00Z",
        id=f"apv-release-{index}",
        gate=gate,
        decision="approved",
        generation=generation.id,
        state_hash=generation.state_hash,
        actor_id=actor_id or f"human-reviewer-{index}",
        rationale=f"Human approval for {gate}.",
        recorded_at=recorded_at,
        final_release_context=final_release_context,
        supersedes=supersedes,
    )


def _approve_all(
    service: ApprovalGateService,
    generation,
    candidate: UniversalProjectState,
    *,
    recorded_at: str | None = None,
):
    decisions = []
    for index, gate in enumerate(REQUIRED_RELEASE_GATES[:-1]):
        approval = _signed_gate(
            generation,
            project_id=candidate.spec.project_id,
            gate=gate,
            index=index,
            recorded_at=recorded_at,
        )
        decisions.append(
            service.record_decision(
                approval,
                generation_id=generation.id,
                state_hash=generation.state_hash,
            )
        )
    final_gate = REQUIRED_RELEASE_GATES[-1]
    final_context = service.final_release_decision_context(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    final_approval = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate=final_gate,
        index=len(REQUIRED_RELEASE_GATES) - 1,
        final_release_context=final_context,
        recorded_at=recorded_at,
    )
    decisions.append(
        service.record_decision(
            final_approval,
            generation_id=generation.id,
            state_hash=generation.state_hash,
        )
    )
    return tuple(decisions)


def _signed_withdrawal(
    authorization: ReleaseAuthorization,
    candidate: UniversalProjectState,
    *,
    withdrawal_id: str = "rwd-release-authorization",
    authentication_event_id: str = "authentication-event-withdrawal",
    effective_at: str | None = None,
    issued_at: str = "2026-07-26T13:10:00Z",
) -> ReleaseAuthorizationWithdrawal:
    effective_at = effective_at or datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    return ReleaseAuthorizationWithdrawal.signed(
        trust_key=ACTOR_KEY,
        trust_root_id=ACTOR_ROOT,
        issuer_id=ACTOR_ISSUER,
        key_id=ACTOR_KEY_ID,
        audience=ACTOR_AUDIENCE,
        environment_id=ACTOR_ENVIRONMENT,
        organization_id="test-release-organization",
        credential_id="credential-release-withdrawal",
        roles=("release_authority",),
        authorized_scopes=(
            f"project:{candidate.spec.project_id}",
            f"release-authorization:{authorization.id}",
            "release-withdrawal",
        ),
        authentication_method="hardware_key",
        authentication_event_id=authentication_event_id,
        issued_at=issued_at,
        expires_at="2027-07-26T14:00:00Z",
        id=withdrawal_id,
        kind="human_withdrawal",
        authorization_id=authorization.id,
        authorization_hash=authorization.authorization_hash,
        project_id=authorization.project_id,
        revision_id=authorization.revision_id,
        actor_id="human-withdrawal-authority",
        reason="The final release authority withdrew the package.",
        effective_at=effective_at,
    )


def test_authorization_is_an_immutable_generation_with_exact_dependencies(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish verified baseline")
    service = _service(state_root)
    decisions = _approve_all(service, generation, candidate)
    reviewed_before = [
        entity.model_dump(mode="json", exclude_none=False)
        for entity in store.verify_generation(generation.id)
    ]

    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )

    assert authorization.id.startswith("rel-")
    assert len(authorization.id) == len("rel-") + 32
    assert authorization.technical_release.kind == (
        "production_release_checkpoint"
    )
    assert tuple(
        binding.decision_id for binding in authorization.required_decisions
    ) == tuple(decision.id for decision in decisions)
    assert [
        entity.model_dump(mode="json", exclude_none=False)
        for entity in store.verify_generation(generation.id)
    ] == reviewed_before

    authorization_generation_id = store.generations()[-1]
    assert authorization_generation_id != generation.id
    immutable_entities = store.verify_generation(authorization_generation_id)
    immutable_by_id = {entity.id: entity for entity in immutable_entities}
    assert immutable_by_id[authorization.id] == authorization
    assert set(authorization.depends_on()).issubset(immutable_by_id)
    authorization_version = immutable_by_id[authorization_generation_id]
    assert authorization_version.parent == generation.id
    assert set(authorization_version.changed_entities) == {
        authorization.id,
        *(decision.id for decision in decisions),
    }

    restarted = _service(state_root)
    audit = restarted.verified_release_authority_audit(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    assert audit.authorization == authorization
    assert audit.authorization_generation_id == authorization_generation_id
    assert audit.authorization_version == authorization_version
    assert audit.withdrawal is None
    assert audit.withdrawal_generation_id is None
    assert audit.withdrawal_version is None
    assert (
        restarted.verified_release_authorization(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        == authorization
    )


@pytest.mark.parametrize(
    ("case", "message"),
    (
        ("random_id", "canonical deterministic receipt ID"),
        ("extra_entity", "unrelated entity"),
        ("reused_event", "reuses one authentication event"),
        ("backdated_time", "not bound to its immutable publication"),
        ("cas_bypass", "bypasses compare-and-swap chronology"),
        ("wrong_changed_entities", "changed-entity declaration"),
        ("wrong_parent", ""),
    ),
)
def test_forged_authorization_origins_fail_closed(
    tmp_path: Path,
    case: str,
    message: str,
) -> None:
    state_root = tmp_path / case
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message=f"Publish {case} baseline",
    )
    service = _service(state_root)
    decisions = _approve_all(service, generation, candidate)
    technical_binding = service._technical_release_binding(candidate)
    if case == "reused_event":
        replayed_manufacturing = _signed_gate(
            generation,
            project_id=candidate.spec.project_id,
            gate="manufacturing_review",
            index=1,
            authentication_event_id=(
                decisions[0].actor_attestation.authentication_event_id
                if decisions[0].actor_attestation is not None
                else ""
            ),
        )
        prerequisites = (
            decisions[0],
            replayed_manufacturing,
            *decisions[2:-1],
        )
        final_context = service._final_release_context_from_active(
            candidate=candidate,
            generation_id=generation.id,
            reviewed_hash=generation.state_hash.removeprefix("sha256:"),
            technical_binding=technical_binding,
            active=prerequisites,
        )
        decisions = (
            *prerequisites,
            _signed_gate(
                generation,
                project_id=candidate.spec.project_id,
                gate="final_release",
                index=len(REQUIRED_RELEASE_GATES) - 1,
                final_release_context=final_context,
            ),
        )
    bindings = tuple(
        ReleaseDecisionBinding(
            gate=decision.gate,
            decision_id=decision.id,
            decision_hash=decision.decision_hash,
        )
        for decision in decisions
    )
    canonical_id = service._deterministic_authorization_id(
        candidate=candidate,
        generation_id=generation.id,
        reviewed_hash=generation.state_hash.removeprefix("sha256:"),
        technical_binding=technical_binding,
        bindings=bindings,
    )
    authorization = ReleaseAuthorization(
        id=(
            "rel-forged-random-receipt"
            if case == "random_id"
            else canonical_id
        ),
        project_id=candidate.spec.project_id,
        revision_id=candidate.spec.revision_id,
        reviewed_generation_id=generation.id,
        reviewed_generation_state_hash=generation.state_hash,
        verified_state_id=candidate.id,
        verified_state_hash=candidate.state_hash,
        technical_release=technical_binding,
        required_decisions=bindings,
        authorized_at=(
            "2026-07-26T13:10:00Z"
            if case == "backdated_time"
            else datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            )
        ),
    )
    if case == "reused_event":
        store.save_many(list(decisions))
        with pytest.raises(
            ApprovalIntegrityError,
            match="reuses one authentication event",
        ):
            service.authorize_release(
                generation_id=generation.id,
                candidate_state=candidate,
            )
        assert store.generations() == [generation.id]
    staged_entities = [*decisions, authorization]
    if case == "extra_entity":
        staged_entities.append(
            Transform(
                id="xf-unrelated-authorization-origin",
                translation_mm=(9.0, 0.0, 0.0),
            )
        )
    if case == "cas_bypass":
        store.commit(
            "Publish competing generation before forged authorization",
            changed=["xf-competing-before-authorization"],
            expected_parent=generation.id,
            staged_entities=[
                Transform(
                    id="xf-competing-before-authorization",
                    translation_mm=(4.0, 0.0, 0.0),
                )
            ],
        )
        store.restore_head(generation.id)
    if case == "wrong_parent":
        parent = store.commit(
            "Publish forged authorization parent",
            changed=["xf-forged-authorization-parent"],
            expected_parent=generation.id,
            staged_entities=[
                Transform(
                    id="xf-forged-authorization-parent",
                    translation_mm=(2.0, 0.0, 0.0),
                )
            ],
        )
    else:
        parent = generation
    changed_entities = sorted(entity.id for entity in staged_entities)
    if case == "wrong_changed_entities":
        changed_entities = [authorization.id]
    store.commit(
        "Publish forged authorization origin",
        changed=changed_entities,
        expected_parent=parent.id,
        staged_entities=staged_entities,
    )

    if case == "wrong_parent":
        audit = service.verified_release_authority_audit(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        assert audit.authorization is None
        return
    with pytest.raises(ApprovalIntegrityError, match=message):
        service.verified_release_authority_audit(
            generation_id=generation.id,
            candidate_state=candidate,
        )


def test_authentication_event_cannot_replay_from_reviewed_lineage(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    first = _publish(
        store,
        candidate,
        message="Publish historical-event baseline",
    )
    service = _service(state_root)
    reused_event_id = "authentication-event-history-reuse"
    historical = _signed_gate(
        first,
        project_id=candidate.spec.project_id,
        gate="design_review",
        index=8,
        authentication_event_id=reused_event_id,
    )
    service.record_decision(
        historical,
        generation_id=first.id,
        state_hash=first.state_hash,
    )
    reviewed = _publish(
        store,
        candidate,
        message="Publish reviewed lineage with historical decision",
    )

    prerequisites = tuple(
        _signed_gate(
            reviewed,
            project_id=candidate.spec.project_id,
            gate=gate,
            index=index,
            authentication_event_id=(
                reused_event_id
                if index == 0
                else f"authentication-event-current-{index}"
            ),
        )
        for index, gate in enumerate(REQUIRED_RELEASE_GATES[:-1])
    )
    technical_binding = service._technical_release_binding(candidate)
    final_context = service._final_release_context_from_active(
        candidate=candidate,
        generation_id=reviewed.id,
        reviewed_hash=reviewed.state_hash.removeprefix("sha256:"),
        technical_binding=technical_binding,
        active=prerequisites,
    )
    decisions = (
        *prerequisites,
        _signed_gate(
            reviewed,
            project_id=candidate.spec.project_id,
            gate="final_release",
            index=len(REQUIRED_RELEASE_GATES) - 1,
            authentication_event_id="authentication-event-current-final",
            final_release_context=final_context,
        ),
    )
    store.save_many(list(decisions))

    with pytest.raises(
        ApprovalActorError,
        match="authentication event was already consumed",
    ):
        service.authorize_release(
            generation_id=reviewed.id,
            candidate_state=candidate,
        )
    assert store.generations() == [first.id, reviewed.id]

    bindings = tuple(
        ReleaseDecisionBinding(
            gate=decision.gate,
            decision_id=decision.id,
            decision_hash=decision.decision_hash,
        )
        for decision in decisions
    )
    authorization = ReleaseAuthorization(
        id=service._deterministic_authorization_id(
            candidate=candidate,
            generation_id=reviewed.id,
            reviewed_hash=reviewed.state_hash.removeprefix("sha256:"),
            technical_binding=technical_binding,
            bindings=bindings,
        ),
        project_id=candidate.spec.project_id,
        revision_id=candidate.spec.revision_id,
        reviewed_generation_id=reviewed.id,
        reviewed_generation_state_hash=reviewed.state_hash,
        verified_state_id=candidate.id,
        verified_state_hash=candidate.state_hash,
        technical_release=technical_binding,
        required_decisions=bindings,
        authorized_at=datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
    )
    store.commit(
        "Publish forged historical-event authorization",
        changed=sorted(
            (authorization.id, *(decision.id for decision in decisions))
        ),
        expected_parent=reviewed.id,
        staged_entities=[*decisions, authorization],
    )
    with pytest.raises(
        ApprovalIntegrityError,
        match="reuses one authentication event",
    ):
        service.verified_release_authorization(
            generation_id=reviewed.id,
            candidate_state=candidate,
        )


def test_final_signature_is_invalidated_by_prerequisite_supersession(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish aggregate-signature baseline",
    )
    service = _service(state_root)
    original = _approve_all(service, generation, candidate)
    final_context = original[-1].final_release_context
    assert final_context is not None
    assert tuple(
        binding.decision_id
        for binding in final_context.prerequisite_decisions
    ) == tuple(decision.id for decision in original[:-1])

    replacement_design = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate="design_review",
        index=5,
        supersedes=original[0].id,
    )
    service.record_decision(
        replacement_design,
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )
    with pytest.raises(ApprovalActorError, match="signature is stale"):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )

    replacement_context = service.final_release_decision_context(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    replacement_final = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate="final_release",
        index=6,
        final_release_context=replacement_context,
        supersedes=original[-1].id,
    )
    service.record_decision(
        replacement_final,
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    assert authorization.required_decisions[0].decision_id == (
        replacement_design.id
    )
    assert authorization.required_decisions[-1].decision_id == (
        replacement_final.id
    )


def test_unbound_waiver_cannot_poison_authorization_origin(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish unbound-waiver baseline",
    )
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    waiver = service.record_waiver(
        generation_id=generation.id,
        state_hash=generation.state_hash,
        covered_checks=("cosmetic-documentation",),
        actor_id="human-waiver-reviewer",
        rationale="Document an unrelated non-release deviation.",
        decision_id="apv-unbound-release-waiver",
        recorded_at="2026-07-26T13:09:00Z",
    )

    with pytest.raises(
        StaleApprovalDecisionError,
        match="outside the exact approval chain",
    ):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
    reopened = StateStore(state_root)
    assert reopened.load(waiver.id) == waiver
    assert reopened.generations() == [generation.id]
    assert reopened.by_type("release_authorization") == []


def test_authorization_roundtrip_policy_hash_and_timestamp_are_strict(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish deterministic baseline")
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    stale_clock_service = _service(
        state_root,
        clock=lambda: datetime.fromisoformat(
            "2026-07-26T13:10:00+00:00"
        ),
    )
    with pytest.raises(
        ApprovalIntegrityError,
        match="not bound to its immutable publication",
    ):
        stale_clock_service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
    assert StateStore(state_root).generations() == [generation.id]
    assert StateStore(state_root).by_type("release_authorization") == []

    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )

    decoded = ReleaseAuthorization.model_validate_json(
        authorization.model_dump_json()
    )
    assert decoded == authorization
    tampered = authorization.model_dump(mode="json")
    tampered["revision_id"] = "revision-tampered"
    with pytest.raises(ValidationError, match="authorization hash"):
        ReleaseAuthorization.model_validate(tampered)
    unsupported_policy = authorization.model_dump(mode="json")
    unsupported_policy["policy_version"] = "2.0.0"
    unsupported_policy["authorization_hash"] = ""
    with pytest.raises(ValidationError, match="policy_version"):
        ReleaseAuthorization.model_validate(unsupported_policy)
    naive_time = authorization.model_dump(mode="json")
    naive_time["authorized_at"] = "2026-07-26T13:10:00"
    naive_time["authorization_hash"] = ""
    with pytest.raises(ValidationError, match="timezone"):
        ReleaseAuthorization.model_validate(naive_time)


def test_future_dated_actor_cannot_poison_authorization_origin(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish future-actor baseline",
    )
    future_time = datetime.now(timezone.utc) + timedelta(seconds=60)
    future_text = future_time.isoformat(timespec="seconds")
    future_clock_service = _service(
        state_root,
        clock=lambda: future_time,
    )
    _approve_all(
        future_clock_service,
        generation,
        candidate,
        recorded_at=future_text,
    )

    with pytest.raises(
        ApprovalActorError,
        match="not valid at the effective time",
    ):
        future_clock_service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
    assert StateStore(state_root).generations() == [generation.id]
    assert StateStore(state_root).by_type("release_authorization") == []


def test_unsigned_and_caller_forged_human_identity_cannot_authorize(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "unsigned"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish unsigned baseline")
    service = _service(state_root)
    for index, gate in enumerate(REQUIRED_RELEASE_GATES):
        service.record_decision(
            generation_id=generation.id,
            state_hash=generation.state_hash,
            decision_id=f"apv-unsigned-{index}",
            gate=gate,
            decision="approved",
            actor_id=f"caller-claimed-human-{index}",
            actor_kind="human",
            rationale="The caller asserted a human identity without an issuer.",
            recorded_at=f"2026-07-26T13:1{index}:00Z",
        )

    status = service.release_status(
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )
    assert status["all_required_decisions_approved"]
    assert status["unauthenticated_gates"] == list(REQUIRED_RELEASE_GATES)
    assert "can_release" not in status
    assert "can_authorize_release" not in status
    with pytest.raises(
        ApprovalActorError,
        match="no issuer attestation",
    ):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )

    forged_root = tmp_path / "forged"
    forged_store = StateStore(forged_root)
    forged_generation = _publish(
        forged_store,
        candidate,
        message="Publish forged-actor baseline",
    )
    forged_service = _service(forged_root)
    forged = _signed_gate(
        forged_generation,
        project_id=candidate.spec.project_id,
        gate=REQUIRED_RELEASE_GATES[0],
        index=0,
        trust_key=FORGED_KEY,
    )
    with pytest.raises(ApprovalActorError, match="invalid actor signature"):
        forged_service.record_decision(
            forged,
            generation_id=forged_generation.id,
            state_hash=forged_generation.state_hash,
        )


def test_actor_trust_is_audience_bound_rotatable_and_nonreplayable(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish actor trust baseline",
    )
    service = _service(state_root)
    wrong_audience = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate="design_review",
        index=0,
        audience="another-deployment-audience",
    )
    with pytest.raises(
        ApprovalActorError,
        match="wrong audience or environment",
    ):
        service.record_decision(
            wrong_audience,
            generation_id=generation.id,
            state_hash=generation.state_hash,
        )

    design = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate="design_review",
        index=0,
        authentication_event_id="authentication-event-one-use",
    )
    service.record_decision(
        design,
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )
    replayed_event = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate="manufacturing_review",
        index=1,
        authentication_event_id="authentication-event-one-use",
    )
    with pytest.raises(ApprovalActorError, match="already consumed"):
        service.record_decision(
            replayed_event,
            generation_id=generation.id,
            state_hash=generation.state_hash,
        )

    rotated_key_id = "test-release-human-key-2026-08"
    rotated_key = bytes.fromhex("4c" * 32)
    registry_forward = {
        (ACTOR_ROOT, ACTOR_ISSUER, ACTOR_KEY_ID): ACTOR_KEY,
        (ACTOR_ROOT, ACTOR_ISSUER, rotated_key_id): rotated_key,
    }
    registry_reverse = dict(reversed(tuple(registry_forward.items())))
    rotation_root = tmp_path / "rotation-forward"
    rotation_store = StateStore(rotation_root)
    rotation_generation = _publish(
        rotation_store,
        candidate,
        message="Publish rotated-key baseline",
    )
    service_forward = ApprovalGateService(
        rotation_root,
        trusted_actor_keys=registry_forward,
        actor_audience=ACTOR_AUDIENCE,
        actor_environment_id=ACTOR_ENVIRONMENT,
        clock=lambda: datetime.fromisoformat(
            "2026-07-26T13:10:00+00:00"
        ),
    )
    service_reverse = ApprovalGateService(
        tmp_path / "rotation-reverse",
        trusted_actor_keys=registry_reverse,
        actor_audience=ACTOR_AUDIENCE,
        actor_environment_id=ACTOR_ENVIRONMENT,
    )
    assert (
        service_forward.actor_trust_policy_hash
        == service_reverse.actor_trust_policy_hash
    )
    rotated_decision = _signed_gate(
        rotation_generation,
        project_id=candidate.spec.project_id,
        gate="design_review",
        index=0,
        trust_key=rotated_key,
        key_id=rotated_key_id,
    )
    assert (
        service_forward.record_decision(
            rotated_decision,
            generation_id=rotation_generation.id,
            state_hash=rotation_generation.state_hash,
        )
        == rotated_decision
    )


@pytest.mark.parametrize(
    ("roles", "scopes", "message"),
    (
        (
            ("observer",),
            None,
            "lacks required role",
        ),
        (
            None,
            ("approval-gate:design_review",),
            "lacks required scopes",
        ),
    ),
)
def test_release_policy_enforces_issuer_roles_and_project_scope(
    tmp_path: Path,
    roles: tuple[str, ...] | None,
    scopes: tuple[str, ...] | None,
    message: str,
) -> None:
    state_root = tmp_path / message.replace(" ", "-")
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish scoped baseline")
    service = _service(state_root)
    for index, gate in enumerate(REQUIRED_RELEASE_GATES[:-1]):
        approval = _signed_gate(
            generation,
            project_id=candidate.spec.project_id,
            gate=gate,
            index=index,
            roles=roles if gate == "design_review" else None,
            authorized_scopes=(
                scopes if gate == "design_review" else None
            ),
        )
        service.record_decision(
            approval,
            generation_id=generation.id,
            state_hash=generation.state_hash,
        )

    with pytest.raises(ApprovalActorError, match=message):
        service.final_release_decision_context(
            generation_id=generation.id,
            candidate_state=candidate,
        )


def test_release_policy_enforces_separation_of_duties(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish duties baseline")
    service = _service(state_root)
    for index, gate in enumerate(REQUIRED_RELEASE_GATES[:-1]):
        approval = _signed_gate(
            generation,
            project_id=candidate.spec.project_id,
            gate=gate,
            index=index,
            actor_id="human-same-reviewer",
        )
        service.record_decision(
            approval,
            generation_id=generation.id,
            state_hash=generation.state_hash,
        )
    final_context = service.final_release_decision_context(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    final_gate = REQUIRED_RELEASE_GATES[-1]
    service.record_decision(
        _signed_gate(
            generation,
            project_id=candidate.spec.project_id,
            gate=final_gate,
            index=len(REQUIRED_RELEASE_GATES) - 1,
            actor_id="human-same-reviewer",
            final_release_context=final_context,
        ),
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )

    with pytest.raises(ApprovalActorError, match="separation of duties"):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )


def test_revoked_credential_withdraws_effective_release_authority(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish revocation baseline")
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    assert authorization

    revoked = _service(
        state_root,
        revoked_actor_credentials=(
            (
                ACTOR_ROOT,
                ACTOR_ISSUER,
                "credential-release-reviewer-4",
            ),
        ),
    )
    with pytest.raises(ApprovalActorError, match="revoked credential"):
        revoked.verified_release_authorization(
            generation_id=generation.id,
            candidate_state=candidate,
        )


def test_signed_withdrawal_is_immutable_and_survives_restart(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish withdrawal baseline",
    )
    service = _service(state_root)
    decisions = _approve_all(service, generation, candidate)
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    authorization_generation_id = StateStore(state_root).generations()[-1]
    post_authorization_decision = _signed_gate(
        generation,
        project_id=candidate.spec.project_id,
        gate="design_review",
        index=6,
        supersedes=decisions[0].id,
    )
    service.record_decision(
        post_authorization_decision,
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )
    future_time = datetime.now(timezone.utc) + timedelta(seconds=60)
    future_text = future_time.isoformat(timespec="seconds")
    future_withdrawal = _signed_withdrawal(
        authorization,
        candidate,
        withdrawal_id="rwd-future-actor-time",
        authentication_event_id="authentication-event-future-withdrawal",
        effective_at=future_text,
        issued_at=future_text,
    )
    with pytest.raises(
        ApprovalActorError,
        match="not valid at the effective time",
    ):
        service.withdraw_release(future_withdrawal)
    assert (
        StateStore(state_root).generations()[-1]
        == authorization_generation_id
    )
    assert not StateStore(state_root).exists(future_withdrawal.id)

    stale_withdrawal = _signed_withdrawal(
        authorization,
        candidate,
        withdrawal_id="rwd-stale-publication-time",
        authentication_event_id="authentication-event-stale-withdrawal",
        effective_at="2026-07-26T13:10:00Z",
    )
    with pytest.raises(
        ApprovalIntegrityError,
        match="not bound to its immutable publication",
    ):
        service.withdraw_release(stale_withdrawal)
    assert (
        StateStore(state_root).generations()[-1]
        == authorization_generation_id
    )
    assert not StateStore(state_root).exists(stale_withdrawal.id)

    withdrawal = _signed_withdrawal(
        authorization,
        candidate,
    )

    persisted = service.withdraw_release(withdrawal)

    assert persisted == withdrawal
    withdrawal_generation_id = StateStore(state_root).generations()[-1]
    withdrawal_entities = {
        entity.id: entity
        for entity in StateStore(state_root).verify_generation(
            withdrawal_generation_id
        )
    }
    withdrawal_version = withdrawal_entities[withdrawal_generation_id]
    assert withdrawal_version.parent == authorization_generation_id
    assert set(withdrawal_version.changed_entities) == {
        post_authorization_decision.id,
        withdrawal.id,
    }
    assert (
        withdrawal_entities[post_authorization_decision.id]
        == post_authorization_decision
    )
    assert withdrawal_entities[withdrawal.id] == withdrawal
    assert service.withdraw_release(withdrawal) == withdrawal
    with pytest.raises(
        ReleaseAuthorizationReplayError,
        match="immutably withdrawn",
    ):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
    restarted = _service(state_root)
    audit = restarted.verified_release_authority_audit(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    assert audit.authorization == authorization
    assert audit.authorization_generation_id == authorization_generation_id
    assert audit.authorization_version.id == authorization_generation_id
    assert audit.withdrawal == withdrawal
    assert audit.withdrawal_generation_id == withdrawal_generation_id
    assert audit.withdrawal_version == withdrawal_version
    assert (
        restarted.verified_release_authorization(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        is None
    )
    readiness = _engine().readiness(
        candidate,
        approval_service=restarted,
        approval_generation_id=generation.id,
    )
    assert not readiness.external_release_authorized
    assert not readiness.can_release


def test_sibling_withdrawal_copy_is_not_an_idempotent_revocation(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish sibling-withdrawal baseline",
    )
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    withdrawal = _signed_withdrawal(
        authorization,
        candidate,
        withdrawal_id="rwd-sibling-withdrawal-copy",
        authentication_event_id="authentication-event-sibling-withdrawal",
    )

    store.restore_head(generation.id)
    sibling = store.commit(
        "Publish sibling withdrawal copy",
        changed=[withdrawal.id],
        expected_parent=generation.id,
        staged_entities=[withdrawal],
    )
    assert sibling.parent == generation.id

    with pytest.raises(
        ImmutableApprovalDecisionError,
        match="outside the authorization generation lineage",
    ):
        service.withdraw_release(withdrawal)
    assert (
        service.verified_release_authorization(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        == authorization
    )


@pytest.mark.parametrize(
    ("case", "message"),
    (
        ("extra_entity", "unrelated entity"),
        ("reused_event", "reuses one authentication event"),
        ("cas_bypass", "bypasses compare-and-swap chronology"),
    ),
)
def test_forged_withdrawal_origins_fail_closed(
    tmp_path: Path,
    case: str,
    message: str,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish forged-withdrawal baseline",
    )
    service = _service(state_root)
    decisions = _approve_all(service, generation, candidate)
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    authorization_generation_id = store.generations()[-1]
    reused_event_id = "authentication-event-forged-withdrawal"
    withdrawal = _signed_withdrawal(
        authorization,
        candidate,
        withdrawal_id="rwd-forged-origin",
        authentication_event_id=reused_event_id,
    )
    staged_entities: list[
        ReleaseAuthorizationWithdrawal | ApprovalDecision | Transform
    ] = [withdrawal]
    if case == "extra_entity":
        staged_entities.append(
            Transform(
                id="xf-unrelated-withdrawal-origin",
                translation_mm=(7.0, 0.0, 0.0),
            )
        )
    else:
        if case == "reused_event":
            staged_entities.append(
                _signed_gate(
                    generation,
                    project_id=candidate.spec.project_id,
                    gate="design_review",
                    index=6,
                    supersedes=decisions[0].id,
                    authentication_event_id=reused_event_id,
                )
            )
    if case == "cas_bypass":
        store.commit(
            "Publish competing generation before forged withdrawal",
            changed=["xf-competing-before-withdrawal"],
            expected_parent=authorization_generation_id,
            staged_entities=[
                Transform(
                    id="xf-competing-before-withdrawal",
                    translation_mm=(6.0, 0.0, 0.0),
                )
            ],
        )
        store.restore_head(authorization_generation_id)
    store.commit(
        "Publish forged withdrawal origin",
        changed=sorted(entity.id for entity in staged_entities),
        expected_parent=authorization_generation_id,
        staged_entities=staged_entities,
    )

    with pytest.raises(ApprovalIntegrityError, match=message):
        service.verified_release_authorization(
            generation_id=generation.id,
            candidate_state=candidate,
        )


def test_caller_cannot_substitute_detached_or_forged_technical_evidence(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish technical baseline")
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    assert candidate.engineering_program is not None
    checkpoint = candidate.engineering_program.lifecycle_checkpoints[12]

    with pytest.raises(TypeError, match="technical_release_checkpoint"):
        service.authorize_release(  # type: ignore[call-arg]
            generation_id=generation.id,
            candidate_state=candidate,
            technical_release_checkpoint=checkpoint,
        )

    checkpoint_payload = checkpoint.model_dump(
        mode="json",
        exclude_none=False,
    )
    tags = dict(checkpoint_payload["completion_authentication_tags"])
    tags[next(iter(tags))] = "0" * 64
    checkpoint_payload["completion_authentication_tags"] = tags
    forged_checkpoint = checkpoint.__class__.model_validate(checkpoint_payload)
    forged_program = candidate.engineering_program.model_copy(
        update={
            "lifecycle_checkpoints": (
                *candidate.engineering_program.lifecycle_checkpoints[:12],
                forged_checkpoint,
                *candidate.engineering_program.lifecycle_checkpoints[13:],
            )
        }
    )
    forged = UniversalProjectState.seal(
        id=candidate.id,
        spec=candidate.spec,
        graph=candidate.graph,
        engineering_program=forged_program,
        revision_history=candidate.revision_history,
    )
    with pytest.raises(ValueError, match="authenticated completion"):
        _engine().authenticated_production_release_checkpoint(forged)


def test_release_verifier_is_host_constructed_and_readiness_trust_matches(
    tmp_path: Path,
) -> None:
    class FakeLifecycleVerifier:
        pass

    with pytest.raises(TypeError, match="lifecycle_engine"):
        ApprovalGateService(  # type: ignore[call-arg]
            tmp_path / "constructor-injection",
            lifecycle_engine=FakeLifecycleVerifier(),
        )

    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(
        store,
        candidate,
        message="Publish verifier-pinning baseline",
    )
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    assert authorization

    service._lifecycle_engine = FakeLifecycleVerifier()  # type: ignore[assignment]
    with pytest.raises(ApprovalIntegrityError, match="canonical host-owned"):
        service.release_authorization_preflight(
            generation_id=generation.id,
            candidate_state=candidate,
        )

    restarted = _service(state_root)
    mismatched_engine = UniversalLifecycleEngine(
        trusted_evaluator_keys={
            ("other-root", "other-issuer"): bytes.fromhex("3b" * 32),
        }
    )
    readiness = mismatched_engine.readiness(
        candidate,
        approval_service=restarted,
        approval_generation_id=generation.id,
    )
    assert not readiness.external_release_authorized
    assert not readiness.can_release
    assert (
        "release authorization evaluator trust policy does not match "
        "readiness policy"
    ) in readiness.blockers


def test_wrong_generation_state_and_nonverified_candidate_are_rejected(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish reviewed baseline")
    service = _service(state_root)
    _approve_all(service, generation, candidate)

    with pytest.raises(StaleApprovalDecisionError, match="complete generation"):
        service.authorize_release(
            generation_id="ver-not-published",
            candidate_state=candidate,
        )
    wrong_hash = candidate.model_copy(update={"state_hash": "f" * 64})
    with pytest.raises(StaleApprovalDecisionError, match="valid immutable baseline"):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=wrong_hash,
        )
    proposed = UniversalProjectState.seal(
        id=candidate.id,
        spec=candidate.spec.model_copy(
            update={"release_state": ReleaseState.PROPOSED}
        ),
        graph=candidate.graph,
        engineering_program=candidate.engineering_program,
        revision_history=candidate.revision_history,
    )
    with pytest.raises(ApprovalGateError, match="exact VERIFIED"):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=proposed,
        )


def test_replay_audit_survives_mutable_head_restore_and_drives_readiness(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish replay baseline")
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    authorization = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )

    store.restore_head(generation.id)
    restarted = _service(state_root)
    assert (
        restarted.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        == authorization
    )
    with pytest.raises(TypeError, match="authorization_id"):
        restarted.authorize_release(  # type: ignore[call-arg]
            generation_id=generation.id,
            candidate_state=candidate,
            authorization_id="rel-different-explicit-id",
        )
    readiness = _engine().readiness(
        candidate,
        approval_service=restarted,
        approval_generation_id=generation.id,
    )
    assert readiness.external_release_authorized
    assert readiness.can_release
    assert readiness.completed_stage_count == 13
    assert readiness.active_stage is LifecycleStage.OPERATION_AND_SUSTAINMENT

    changed_candidate = UniversalProjectState.seal(
        id=candidate.id,
        spec=candidate.spec.model_copy(
            update={"release_state": ReleaseState.PROPOSED}
        ),
        graph=candidate.graph,
        engineering_program=candidate.engineering_program,
        revision_history=candidate.revision_history,
    )
    _publish(
        store,
        changed_candidate,
        message="Advance mutable project after authorization",
    )
    assert (
        restarted.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        == authorization
    )


def test_interrupted_authorization_publish_recovers_idempotently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish crash baseline")
    service = _service(state_root)
    decisions = _approve_all(service, generation, candidate)
    original_publish = (
        StateStore._publish_generation_from_source_locked
    )
    fail_once = True

    def interrupted_publish(self, version, source_bytes):
        nonlocal fail_once
        if (
            fail_once
            and version.message
            == "Persist immutable release authorization"
        ):
            fail_once = False
            raise RuntimeError(
                "simulated interruption before generation publication"
            )
        return original_publish(self, version, source_bytes)

    monkeypatch.setattr(
        StateStore,
        "_publish_generation_from_source_locked",
        interrupted_publish,
    )
    with pytest.raises(RuntimeError, match="generation publication"):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
    reopened = StateStore(state_root)
    assert reopened.by_type("release_authorization") == []
    assert {
        decision.id: reopened.load(decision.id)
        for decision in decisions
    } == {
        decision.id: decision
        for decision in decisions
    }

    monkeypatch.setattr(
        StateStore,
        "_publish_generation_from_source_locked",
        original_publish,
    )
    original_replace = StateStore._replace_head_bytes
    fail_head_swap_once = True

    def interrupted_head_swap(self, source_bytes):
        nonlocal fail_head_swap_once
        if fail_head_swap_once:
            fail_head_swap_once = False
            raise RuntimeError(
                "simulated interruption after generation publication"
            )
        return original_replace(self, source_bytes)

    monkeypatch.setattr(
        StateStore,
        "_replace_head_bytes",
        interrupted_head_swap,
    )
    with pytest.raises(
        RuntimeError,
        match="after generation publication",
    ):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )
    rolled_forward = StateStore(state_root)
    assert rolled_forward.by_type("release_authorization")

    monkeypatch.setattr(
        StateStore,
        "_replace_head_bytes",
        original_replace,
    )
    recovered = service.authorize_release(
        generation_id=generation.id,
        candidate_state=candidate,
    )
    assert recovered.id.startswith("rel-")
    assert (
        service.verified_release_authorization(
            generation_id=generation.id,
            candidate_state=candidate,
        )
        == recovered
    )


def test_authorization_cas_loser_leaks_no_release_candidate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    store = StateStore(state_root)
    candidate = _verified_candidate()
    generation = _publish(store, candidate, message="Publish CAS baseline")
    service = _service(state_root)
    _approve_all(service, generation, candidate)
    original_commit = StateStore.commit
    raced = False

    def racing_commit(self, *args, **kwargs):
        nonlocal raced
        if (
            not raced
            and args
            and args[0] == "Persist immutable release authorization"
        ):
            raced = True
            original_commit(
                self,
                "Publish competing immutable generation",
                changed=["xf-release-race-winner"],
                expected_parent=generation.id,
                staged_entities=[
                    Transform(
                        id="xf-release-race-winner",
                        translation_mm=(1.0, 0.0, 0.0),
                    )
                ],
            )
        return original_commit(self, *args, **kwargs)

    monkeypatch.setattr(StateStore, "commit", racing_commit)
    with pytest.raises(
        StaleApprovalDecisionError,
        match="no longer the immutable store head",
    ):
        service.authorize_release(
            generation_id=generation.id,
            candidate_state=candidate,
        )

    reopened = StateStore(state_root)
    assert reopened.exists("xf-release-race-winner")
    assert reopened.by_type("release_authorization") == []
    assert all(
        not any(
            isinstance(entity, ReleaseAuthorization)
            for entity in reopened.verify_generation(generation_id)
        )
        for generation_id in reopened.generations()
    )


def test_release_publication_lock_contention_is_a_retryable_domain_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    service = _service(state_root)
    holder_ready = threading.Event()
    release_holder = threading.Event()
    holder_errors: list[BaseException] = []

    def hold_store_lock() -> None:
        try:
            with StateStore(state_root).lock(timeout_seconds=1.0):
                holder_ready.set()
                release_holder.wait(timeout=5.0)
        except BaseException as exc:  # pragma: no cover - assertion below
            holder_errors.append(exc)
            holder_ready.set()

    holder = threading.Thread(target=hold_store_lock)
    holder.start()
    assert holder_ready.wait(timeout=2.0)
    monkeypatch.setattr(
        approval_gates_module,
        "_APPROVAL_STORE_LOCK_TIMEOUT_SECONDS",
        0.05,
    )
    try:
        with pytest.raises(
            StaleApprovalDecisionError,
            match="store is busy; retry",
        ):
            service.authorize_release(
                generation_id="ver-lock-contention",
                candidate_state=object(),  # type: ignore[arg-type]
            )
    finally:
        release_holder.set()
        holder.join(timeout=2.0)

    assert not holder.is_alive()
    assert holder_errors == []


def test_signed_decision_constructor_rejects_reserved_envelope_fields() -> None:
    with pytest.raises(ValueError, match="actor_attestation"):
        ApprovalDecision.signed(
            trust_key=ACTOR_KEY,
            trust_root_id=ACTOR_ROOT,
            issuer_id=ACTOR_ISSUER,
            key_id=ACTOR_KEY_ID,
            audience=ACTOR_AUDIENCE,
            environment_id=ACTOR_ENVIRONMENT,
            organization_id="test-release-organization",
            credential_id="credential-reserved-field",
            roles=("design_authority",),
            authorized_scopes=(
                "approval-gate:design_review",
                "project:project-reserved-field",
            ),
            authentication_method="webauthn",
            authentication_event_id="authentication-event-reserved-field",
            issued_at=CREATED,
            expires_at="2026-07-26T14:00:00Z",
            id="apv-reserved-field",
            gate="design_review",
            decision="approved",
            generation="ver-0000",
            state_hash="1" * 64,
            actor_id="human-reviewer",
            rationale="Reserved envelope fields cannot be caller supplied.",
            recorded_at=CREATED,
            actor_attestation=None,
        )
