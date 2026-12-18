"""Integration coverage for the production universal release authority API."""

from __future__ import annotations

import hashlib
import importlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator import (
    LifecycleCommand,
    LifecycleCriterionEvaluation,
    UniversalLifecycleEngine,
)
from agent_orchestrator.approval_gates import (
    REQUIRED_RELEASE_GATES,
    ApprovalGateService,
)
from api import main
from api import universal_release as release_api
from api.config import RuntimeConfig, SecretValue
from api.jobs import JobStore, JobStoreError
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
    ReleaseAuthorization,
    ReleaseAuthorizationWithdrawal,
    StateStore,
    UniversalEvidenceRecord,
    UniversalProjectState,
    VerificationResult,
    WorkState,
)

CREATED = "2026-07-26T12:00:00Z"
EVALUATOR_ROOT = "api.release-evaluator-root"
EVALUATOR_ISSUER = "api.release-evaluator-issuer"
EVALUATOR_KEY = bytes.fromhex("19" * 32)
ACTOR_ROOT = "api.release-human-root"
ACTOR_ISSUER = "api.release-human-issuer"
ACTOR_KEY_ID = "api-release-human-key-2026-07"
ACTOR_AUDIENCE = "lattice.release-authority"
ACTOR_ENVIRONMENT = "api-release-test"
ACTOR_KEY = bytes.fromhex("2a" * 32)
FORGED_KEY = bytes.fromhex("ff" * 32)


def _canonical_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _engine() -> UniversalLifecycleEngine:
    return UniversalLifecycleEngine(
        trusted_evaluator_keys={
            (EVALUATOR_ROOT, EVALUATOR_ISSUER): EVALUATOR_KEY,
        }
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
        assert output_record_id is not None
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
                    f"evaluation-release-api-{checkpoint.sequence}-{index}"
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
                    "API fixture authority evaluated the exact criterion."
                ),
                summary="The exact stage criterion is satisfied.",
            )
            for index, criterion in enumerate(
                checkpoint.exit_criteria,
                start=1,
            )
        )
        current, _receipt = engine.transition(
            current,
            LifecycleCommand(
                command_id=f"command-release-api-{sequence:02d}",
                expected_revision_id=current.spec.revision_id,
                expected_state_hash=current.state_hash,
                stage=checkpoint.stage,
                actor="api-release-fixture",
                requested_at=f"2026-07-26T12:{sequence:02d}:00Z",
                concise_rationale=(
                    f"Complete authenticated API checkpoint {sequence}."
                ),
                output_record_ids=(output_record_id,),
                evidence_ids=checkpoint.required_evidence_ids,
                criterion_evaluations=evaluations,
            ),
            new_revision_id=f"revision-release-api-{sequence:02d}",
            created_at=f"2026-07-26T12:{sequence:02d}:30Z",
        )
    return current


@pytest.fixture(scope="module")
def verified_candidate() -> UniversalProjectState:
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
        producer="release-api-fixture",
        tool_id="test.requirement-check",
        tool_version="1.0.0",
        input_hashes=["1" * 64],
        output_hashes=["2" * 64],
        method="Independent deterministic API fixture check.",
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
    release_program = program.model_copy(
        update={
            "claim_evidence_graph": (
                program.claim_evidence_graph.model_copy(
                    update={
                        "claims": (claim,),
                        "evidence_bindings": (binding,),
                    }
                )
            ),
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
                if task.id == criterion.verification_task_id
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


def _trust(
    *,
    revoked_keys: frozenset[tuple[str, str, str]] = frozenset(),
) -> release_api.ActorTrustRegistry:
    return release_api.ActorTrustRegistry(
        audience=ACTOR_AUDIENCE,
        environment_id=ACTOR_ENVIRONMENT,
        keys={(ACTOR_ROOT, ACTOR_ISSUER, ACTOR_KEY_ID): ACTOR_KEY},
        revoked_credentials=frozenset(),
        revoked_keys=revoked_keys,
    )


def _seed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    candidate: UniversalProjectState,
    *,
    trust: release_api.ActorTrustRegistry | None = None,
) -> tuple[JobStore, str, Path, dict[str, str]]:
    job_store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", job_store)
    monkeypatch.setattr(
        main,
        "_UNIVERSAL_LIFECYCLE_EVALUATOR_KEYS",
        {(EVALUATOR_ROOT, EVALUATOR_ISSUER): EVALUATOR_KEY},
    )
    monkeypatch.setattr(
        release_api,
        "_UNIVERSAL_RELEASE_ACTOR_TRUST",
        trust,
    )
    monkeypatch.delenv("LATTICE_RELEASE_ACTOR_TRUST_JSON", raising=False)
    run_id = "universal-release-api-fixture"
    run_root = job_store.path.parent / f"api-{run_id}"
    state_store = StateStore(run_root / "state")
    fields = main._commit_universal_generation(
        state_store,
        candidate,
        message="Publish verified API release fixture",
        trusted_evaluator_keys={
            (EVALUATOR_ROOT, EVALUATOR_ISSUER): EVALUATOR_KEY,
        },
    )
    job_store.put(
        run_id,
        {
            "id": run_id,
            "example": "provider_free_release_fixture",
            "status": "finished",
            "intake_kind": "brief",
            "run_dir": str(run_root),
            **fields,
        },
    )
    manifest = state_store.generation_manifest(
        fields["universal_generation"]
    )
    assert manifest is not None
    return (
        job_store,
        run_id,
        run_root,
        {
            "generation": fields["universal_generation"],
            "revision_id": fields["universal_revision_id"],
            "state_hash": fields["universal_state_hash"],
            "reviewed_state_hash": manifest["state_hash"],
        },
    )


def _baseline(context: dict[str, str]) -> dict[str, str]:
    return {
        "expected_generation": context["generation"],
        "expected_revision_id": context["revision_id"],
        "expected_state_hash": context["state_hash"],
    }


def _times() -> tuple[str, str, str]:
    now = datetime.now(timezone.utc)
    return (
        (now - timedelta(minutes=1)).isoformat(timespec="seconds"),
        now.isoformat(timespec="seconds"),
        (now + timedelta(days=1)).isoformat(timespec="seconds"),
    )


def _signed_gate(
    candidate: UniversalProjectState,
    context: dict[str, str],
    *,
    gate: str,
    index: int,
    final_context: FinalReleaseDecisionContext | None = None,
    trust_key: bytes = ACTOR_KEY,
    roles: tuple[str, ...] | None = None,
    audience: str = ACTOR_AUDIENCE,
) -> ApprovalDecision:
    issued_at, recorded_at, expires_at = _times()
    return ApprovalDecision.signed(
        trust_key=trust_key,
        trust_root_id=ACTOR_ROOT,
        issuer_id=ACTOR_ISSUER,
        key_id=ACTOR_KEY_ID,
        audience=audience,
        environment_id=ACTOR_ENVIRONMENT,
        organization_id="api-release-test-organization",
        credential_id=f"api-release-credential-{index}",
        roles=roles
        or (RELEASE_AUTHORIZATION_ROLE_BY_GATE[gate],),
        authorized_scopes=(
            f"approval-gate:{gate}",
            f"project:{candidate.spec.project_id}",
        ),
        authentication_method="webauthn",
        authentication_event_id=f"api-release-event-{index}",
        issued_at=issued_at,
        expires_at=expires_at,
        id=f"apv-api-release-{index}",
        gate=gate,
        decision="approved",
        generation=context["generation"],
        state_hash=context["reviewed_state_hash"],
        actor_id=f"api-human-reviewer-{index}",
        rationale=f"Issuer-authenticated approval for {gate}.",
        recorded_at=recorded_at,
        final_release_context=final_context,
    )


def _post_decision(
    client: TestClient,
    run_id: str,
    context: dict[str, str],
    decision: ApprovalDecision,
):
    return client.post(
        f"/runs/{run_id}/universal/release/decision",
        json={
            **_baseline(context),
            "decision": decision.model_dump(mode="json"),
        },
    )


def _approve_prerequisites(
    client: TestClient,
    run_id: str,
    candidate: UniversalProjectState,
    context: dict[str, str],
) -> None:
    for index, gate in enumerate(REQUIRED_RELEASE_GATES[:-1]):
        response = _post_decision(
            client,
            run_id,
            context,
            _signed_gate(
                candidate,
                context,
                gate=gate,
                index=index,
            ),
        )
        assert response.status_code == 200, response.text


def _approve_all(
    client: TestClient,
    run_id: str,
    candidate: UniversalProjectState,
    context: dict[str, str],
) -> None:
    _approve_prerequisites(client, run_id, candidate, context)
    signing_context = client.get(
        f"/runs/{run_id}/universal/release/final-signing-context"
    )
    assert signing_context.status_code == 200, signing_context.text
    final_context = FinalReleaseDecisionContext.model_validate(
        signing_context.json()["signing_context"]
    )
    response = _post_decision(
        client,
        run_id,
        context,
        _signed_gate(
            candidate,
            context,
            gate="final_release",
            index=len(REQUIRED_RELEASE_GATES) - 1,
            final_context=final_context,
        ),
    )
    assert response.status_code == 200, response.text


def _signed_withdrawal(
    authorization: dict,
    candidate: UniversalProjectState,
) -> ReleaseAuthorizationWithdrawal:
    issued_at, effective_at, expires_at = _times()
    return ReleaseAuthorizationWithdrawal.signed(
        trust_key=ACTOR_KEY,
        trust_root_id=ACTOR_ROOT,
        issuer_id=ACTOR_ISSUER,
        key_id=ACTOR_KEY_ID,
        audience=ACTOR_AUDIENCE,
        environment_id=ACTOR_ENVIRONMENT,
        organization_id="api-release-test-organization",
        credential_id="api-release-withdrawal-credential",
        roles=(RELEASE_AUTHORIZATION_ROLE_BY_GATE["final_release"],),
        authorized_scopes=(
            f"project:{candidate.spec.project_id}",
            f"release-authorization:{authorization['id']}",
            "release-withdrawal",
        ),
        authentication_method="hardware_key",
        authentication_event_id="api-release-withdrawal-event",
        issued_at=issued_at,
        expires_at=expires_at,
        id="rwd-api-release-authorization",
        kind="human_withdrawal",
        authorization_id=authorization["id"],
        authorization_hash=authorization["authorization_hash"],
        project_id=candidate.spec.project_id,
        revision_id=candidate.spec.revision_id,
        actor_id="api-human-release-authority",
        reason="The release authority deliberately withdrew this baseline.",
        effective_at=effective_at,
    )


def test_release_authority_end_to_end_restart_replay_and_withdrawal(
    tmp_path,
    monkeypatch,
    verified_candidate,
) -> None:
    store, run_id, run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=_trust(),
    )
    with TestClient(main.app) as client:
        status = client.get(
            f"/runs/{run_id}/universal/release/status"
        )
        assert status.status_code == 200, status.text
        assert status.json()["authority_status"] == "reviewing"
        assert status.json()["projection"]["status"] == "reviewing"
        assert status.json()["projection"]["in_sync"] is True
        assert status.json()["authorization"] is None
        assert status.json()["authorization_origin"] is None
        assert status.json()["withdrawal_origin"] is None
        blocked = client.get(
            f"/runs/{run_id}/universal/release/final-signing-context"
        )
        assert blocked.status_code == 409

        _approve_all(
            client,
            run_id,
            verified_candidate,
            context,
        )
        preflight = client.get(
            f"/runs/{run_id}/universal/release/preflight"
        )
        assert preflight.status_code == 200, preflight.text
        assert preflight.json()["can_authorize_release"] is True
        assert "decision_ids" not in preflight.json()

        authorized = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            json=_baseline(context),
        )
        assert authorized.status_code == 200, authorized.text
        authorized_body = authorized.json()
        assert authorized_body["idempotent_replay"] is False
        assert (
            authorized_body["immutable_audit_generation"][
                "parent_generation"
            ]
            == context["generation"]
        )
        assert len(
            authorized_body["immutable_audit_generation"]["state_hash"]
        ) == 64
        assert authorized_body["immutable_audit_generation"]["created_at"]
        authorization = authorized_body["authorization"]

        replay = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            json=_baseline(context),
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotent_replay"] is True
        assert replay.json()["authorization"] == authorization

        withdrawal = _signed_withdrawal(
            authorization,
            verified_candidate,
        )
        withdrawn = client.post(
            f"/runs/{run_id}/universal/release/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal.model_dump(mode="json"),
            },
        )
        assert withdrawn.status_code == 200, withdrawn.text
        assert withdrawn.json()["idempotent_replay"] is False
        withdrawal_replay = client.post(
            f"/runs/{run_id}/universal/release/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal.model_dump(mode="json"),
            },
        )
        assert withdrawal_replay.status_code == 200
        assert withdrawal_replay.json()["idempotent_replay"] is True

    original_projection = store.get(run_id)
    assert original_projection is not None
    assert original_projection["universal_generation"] == context["generation"]
    assert original_projection["universal_revision_id"] == context["revision_id"]
    assert original_projection["universal_state_hash"] == context["state_hash"]
    assert original_projection["universal_release_status"] == "withdrawn"
    assert ACTOR_KEY.hex() not in store.path.read_text(encoding="utf-8")
    assert all(
        ACTOR_KEY.hex() not in path.read_text(encoding="utf-8")
        for path in run_root.rglob("*.json")
    )

    monkeypatch.setattr(
        release_api,
        "_UNIVERSAL_RELEASE_ACTOR_TRUST",
        None,
    )
    monkeypatch.setenv(
        "LATTICE_RELEASE_ACTOR_TRUST_JSON",
        json.dumps(
            {
                "version": "1.0.0",
                "audience": ACTOR_AUDIENCE,
                "environment_id": ACTOR_ENVIRONMENT,
                "keys": [
                    {
                        "trust_root_id": ACTOR_ROOT,
                        "issuer_id": ACTOR_ISSUER,
                        "key_id": ACTOR_KEY_ID,
                        "key_hex": ACTOR_KEY.hex(),
                    }
                ],
                "revoked_credentials": [],
                "revoked_keys": [],
            }
        ),
    )
    restarted = JobStore(store.path)
    monkeypatch.setattr(main, "STORE", restarted)
    with TestClient(main.app) as client:
        status = client.get(
            f"/runs/{run_id}/universal/release/status"
        )
        assert status.status_code == 200, status.text
        assert status.json()["authority_status"] == "withdrawn"
        assert status.json()["projection"]["status"] == "withdrawn"
        assert status.json()["projection"]["in_sync"] is True
        assert status.json()["authorization"] is None
        assert status.json()["authorization_origin"] == (
            authorized_body["immutable_audit_generation"]
        )
        assert status.json()["withdrawal_origin"] == (
            withdrawn.json()["immutable_audit_generation"]
        )
        assert (
            status.json()["withdrawal_origin"]["parent_generation"]
            == status.json()["authorization_origin"]["generation"]
        )
        replay = client.post(
            f"/runs/{run_id}/universal/release/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal.model_dump(mode="json"),
            },
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotent_replay"] is True


def test_status_repairs_full_projection_after_authority_write_failures(
    tmp_path,
    monkeypatch,
    verified_candidate,
) -> None:
    store, run_id, run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=_trust(),
    )
    with TestClient(main.app) as client:
        _approve_all(
            client,
            run_id,
            verified_candidate,
            context,
        )
        original_admin_update_if = store.admin_update_if
        failed = False

        def fail_release_projection(
            key: str,
            *,
            reason: str,
            expected,
            **kwargs,
        ) -> bool:
            nonlocal failed
            if (
                not failed
                and "release authority projection" in reason
                and "universal_release_status" in kwargs
            ):
                failed = True
                raise JobStoreError("injected projection failure")
            return original_admin_update_if(
                key,
                reason=reason,
                expected=expected,
                **kwargs,
            )

        monkeypatch.setattr(
            store,
            "admin_update_if",
            fail_release_projection,
        )
        first = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            json=_baseline(context),
        )
        assert first.status_code == 503
        assert "universal_release_status" not in store.get(run_id)

        state_store = StateStore(run_root / "state")
        authorizations = [
            entity
            for generation_id in state_store.generations()
            for entity in state_store.verify_generation(generation_id)
            if isinstance(entity, ReleaseAuthorization)
        ]
        assert len({item.id for item in authorizations}) == 1
        authorization = authorizations[-1]
        withdrawal = _signed_withdrawal(
            authorization.model_dump(mode="json"),
            verified_candidate,
        )
        failed_withdrawal_projection = False

        def fail_withdrawal_projection(
            key: str,
            *,
            reason: str,
            expected,
            **kwargs,
        ) -> bool:
            nonlocal failed_withdrawal_projection
            if (
                not failed_withdrawal_projection
                and "release authority projection" in reason
                and "universal_release_withdrawal_id" in kwargs
            ):
                failed_withdrawal_projection = True
                raise JobStoreError("injected withdrawal projection failure")
            return original_admin_update_if(
                key,
                reason=reason,
                expected=expected,
                **kwargs,
            )

        monkeypatch.setattr(
            store,
            "admin_update_if",
            fail_withdrawal_projection,
        )
        failed_withdrawal = client.post(
            f"/runs/{run_id}/universal/release/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal.model_dump(mode="json"),
            },
        )
        assert failed_withdrawal.status_code == 503
        assert "universal_release_status" not in store.get(run_id)

        repaired_projection = client.get(
            f"/runs/{run_id}/universal/release/status"
        )
        assert (
            repaired_projection.status_code == 200
        ), repaired_projection.text
        repaired = repaired_projection.json()
        assert repaired["authority_status"] == "withdrawn"
        assert repaired["projection"]["status"] == "withdrawn"
        assert repaired["projection"]["in_sync"] is True
        assert repaired["projection"]["authorization_id"] == authorization.id
        assert repaired["projection"]["authorization_hash"] == (
            authorization.authorization_hash
        )
        assert repaired["projection"]["withdrawal_id"] == withdrawal.id
        assert repaired["projection"]["withdrawal_hash"] == (
            withdrawal.withdrawal_hash
        )


def test_late_authorization_projection_cannot_overwrite_concurrent_withdrawal(
    tmp_path,
    monkeypatch,
    verified_candidate,
) -> None:
    store, run_id, run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=_trust(),
    )
    original_admin_update_if = store.admin_update_if
    concurrent_withdrawals: list[ReleaseAuthorizationWithdrawal] = []

    def publish_concurrent_withdrawal_before_stale_cas(
        key: str,
        *,
        reason: str,
        expected,
        **kwargs,
    ) -> bool:
        if (
            not concurrent_withdrawals
            and "release authority projection" in reason
            and kwargs.get("universal_release_status") == "authorized"
        ):
            authority = ApprovalGateService(
                StateStore(run_root / "state"),
                trusted_actor_keys=_trust().keys,
                actor_audience=ACTOR_AUDIENCE,
                actor_environment_id=ACTOR_ENVIRONMENT,
                trusted_evaluator_keys={
                    (EVALUATOR_ROOT, EVALUATOR_ISSUER): EVALUATOR_KEY,
                },
            )
            current_audit = authority.verified_release_authority_audit(
                generation_id=context["generation"],
                candidate_state=verified_candidate,
            )
            assert current_audit.authorization is not None
            withdrawal = _signed_withdrawal(
                current_audit.authorization.model_dump(mode="json"),
                verified_candidate,
            )
            authority.withdraw_release(withdrawal)
            concurrent_withdrawals.append(withdrawal)
            withdrawn_audit = authority.verified_release_authority_audit(
                generation_id=context["generation"],
                candidate_state=verified_candidate,
            )
            assert withdrawn_audit.authorization is not None
            assert withdrawn_audit.authorization_version is not None
            assert withdrawn_audit.withdrawal is not None
            assert withdrawn_audit.withdrawal_version is not None
            assert original_admin_update_if(
                key,
                reason="concurrent writer publishes newer withdrawal",
                expected=expected,
                universal_release_status="withdrawn",
                universal_release_authorization_id=(
                    withdrawn_audit.authorization.id
                ),
                universal_release_authorization_hash=(
                    withdrawn_audit.authorization.authorization_hash
                ),
                universal_release_audit_generation=(
                    withdrawn_audit.authorization_version.id
                ),
                universal_release_withdrawal_id=(
                    withdrawn_audit.withdrawal.id
                ),
                universal_release_withdrawal_hash=(
                    withdrawn_audit.withdrawal.withdrawal_hash
                ),
                universal_release_withdrawal_generation=(
                    withdrawn_audit.withdrawal_version.id
                ),
                universal_release_projection_authority_generation=(
                    withdrawn_audit.withdrawal_version.id
                ),
            )
            return False
        return original_admin_update_if(
            key,
            reason=reason,
            expected=expected,
            **kwargs,
        )

    monkeypatch.setattr(
        store,
        "admin_update_if",
        publish_concurrent_withdrawal_before_stale_cas,
    )
    with TestClient(main.app) as client:
        _approve_all(
            client,
            run_id,
            verified_candidate,
            context,
        )
        authorized = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            json=_baseline(context),
        )
        assert authorized.status_code == 200, authorized.text
        status = client.get(
            f"/runs/{run_id}/universal/release/status"
        )
    assert status.status_code == 200, status.text
    assert len(concurrent_withdrawals) == 1
    assert status.json()["authority_status"] == "withdrawn"
    assert status.json()["projection"]["status"] == "withdrawn"
    assert status.json()["projection"]["in_sync"] is True
    projected = store.get(run_id)
    assert projected is not None
    assert projected["universal_release_authorization_id"] == (
        authorized.json()["authorization"]["id"]
    )
    assert projected["universal_release_withdrawal_id"] == (
        concurrent_withdrawals[0].id
    )
    assert projected[
        "universal_release_projection_authority_generation"
    ] == projected["universal_release_withdrawal_generation"]


@pytest.mark.parametrize(
    ("case", "expected_status"),
    [
        ("unsigned", 403),
        ("wrong_role", 403),
        ("tampered_signature", 403),
        ("wrong_state", 409),
        ("no_trust", 503),
        ("revoked_key", 403),
    ],
)
def test_release_decision_rejects_untrusted_or_stale_receipts(
    tmp_path,
    monkeypatch,
    verified_candidate,
    case,
    expected_status,
) -> None:
    trust = (
        None
        if case == "no_trust"
        else _trust(
            revoked_keys=(
                frozenset({(ACTOR_ROOT, ACTOR_ISSUER, ACTOR_KEY_ID)})
                if case == "revoked_key"
                else frozenset()
            )
        )
    )
    store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=trust,
    )
    decision = _signed_gate(
        verified_candidate,
        context,
        gate="design_review",
        index=0,
        roles=("release_authority",) if case == "wrong_role" else None,
    )
    payload = decision.model_dump(mode="json")
    if case == "unsigned":
        payload["actor_attestation"] = None
        payload["decision_hash"] = ""
    elif case == "tampered_signature":
        payload["actor_attestation"]["signature"] = "f" * 64
        payload["decision_hash"] = ""
    elif case == "wrong_state":
        payload = _signed_gate(
            verified_candidate,
            {**context, "reviewed_state_hash": "0" * 64},
            gate="design_review",
            index=0,
        ).model_dump(mode="json")

    with TestClient(main.app) as client:
        response = client.post(
            f"/runs/{run_id}/universal/release/decision",
            json={
                **_baseline(context),
                "decision": payload,
            },
        )
    assert response.status_code == expected_status, response.text
    assert not StateStore(
        Path(store.get(run_id)["run_dir"]) / "state"
    ).exists(decision.id)
    assert store.get(run_id)["universal_generation"] == context["generation"]


def test_release_mutations_reject_stale_baseline_and_oversized_body(
    tmp_path,
    monkeypatch,
    verified_candidate,
) -> None:
    store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=_trust(),
    )
    with TestClient(main.app) as client:
        for stale in (
            {
                **_baseline(context),
                "expected_generation": "ver-9999",
            },
            {
                **_baseline(context),
                "expected_revision_id": "revision-stale",
            },
            {
                **_baseline(context),
                "expected_state_hash": "0" * 64,
            },
        ):
            response = client.post(
                f"/runs/{run_id}/universal/release/authorize",
                json=stale,
            )
            assert response.status_code == 409
        caller_selected_authority = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            json={
                **_baseline(context),
                "all_approvals_passed": True,
                "decision_ids": ["apv-caller-selected"],
            },
        )
        assert caller_selected_authority.status_code == 422
        oversized = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            content=b"x" * (
                release_api.MAX_UNIVERSAL_RELEASE_REQUEST_BYTES + 1
            ),
            headers={"Content-Type": "application/json"},
        )
        assert oversized.status_code == 413
    assert StateStore(
        Path(store.get(run_id)["run_dir"]) / "state"
    ).generations() == [context["generation"]]


def test_withdrawal_rejects_tampering_without_changing_technical_pointer(
    tmp_path,
    monkeypatch,
    verified_candidate,
) -> None:
    store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=_trust(),
    )
    with TestClient(main.app) as client:
        _approve_all(
            client,
            run_id,
            verified_candidate,
            context,
        )
        authorization = client.post(
            f"/runs/{run_id}/universal/release/authorize",
            json=_baseline(context),
        ).json()["authorization"]
        withdrawal = _signed_withdrawal(
            authorization,
            verified_candidate,
        ).model_dump(mode="json")
        withdrawal["actor_attestation"]["signature"] = "f" * 64
        withdrawal["withdrawal_hash"] = ""
        rejected = client.post(
            f"/runs/{run_id}/universal/release/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal,
            },
        )
        assert rejected.status_code == 403, rejected.text
        assert (
            client.get(
                f"/runs/{run_id}/universal/release/status"
            ).json()["authorization"]["id"]
            == authorization["id"]
        )
    assert store.get(run_id)["universal_generation"] == context["generation"]


def test_global_bearer_auth_still_guards_release_routes(
    tmp_path,
    monkeypatch,
    verified_candidate,
) -> None:
    _store, run_id, _run_root, _context = _seed_run(
        tmp_path,
        monkeypatch,
        verified_candidate,
        trust=_trust(),
    )
    token = (
        "0123456789abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ._~-"
    )
    monkeypatch.setattr(
        main,
        "RUNTIME_CONFIG",
        RuntimeConfig(
            bind_host="0.0.0.0",
            bearer_token=SecretValue(token),
        ),
    )
    with TestClient(main.app) as client:
        rejected = client.get(
            f"/runs/{run_id}/universal/release/status"
        )
        accepted = client.get(
            f"/runs/{run_id}/universal/release/status",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert rejected.status_code == 401
    assert accepted.status_code == 200, accepted.text


def test_actor_trust_environment_is_bounded_and_conflicts_fail_closed(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        release_api,
        "_UNIVERSAL_RELEASE_ACTOR_TRUST",
        None,
    )
    monkeypatch.setenv(
        "LATTICE_RELEASE_ACTOR_TRUST_JSON",
        "x" * (64 * 1024 + 1),
    )
    with pytest.raises(ValueError, match="byte limit"):
        release_api.configured_actor_trust()

    monkeypatch.setattr(
        release_api,
        "_UNIVERSAL_RELEASE_ACTOR_TRUST",
        _trust(),
    )
    monkeypatch.setenv(
        "LATTICE_RELEASE_ACTOR_TRUST_JSON",
        json.dumps(
            {
                "version": "1.0.0",
                "audience": ACTOR_AUDIENCE,
                "environment_id": ACTOR_ENVIRONMENT,
                "keys": [
                    {
                        "trust_root_id": ACTOR_ROOT,
                        "issuer_id": ACTOR_ISSUER,
                        "key_id": ACTOR_KEY_ID,
                        "key_hex": FORGED_KEY.hex(),
                    }
                ],
                "revoked_credentials": [],
                "revoked_keys": [],
            }
        ),
    )
    with pytest.raises(ValueError, match="conflict"):
        release_api.configured_actor_trust()

    monkeypatch.setenv(
        "LATTICE_RELEASE_ACTOR_TRUST_JSON",
        json.dumps(
            {
                "version": "1.0.0",
                "audience": None,
                "environment_id": None,
                "keys": [],
                "revoked_credentials": [
                    [ACTOR_ROOT, ACTOR_ISSUER, ACTOR_KEY_ID]
                ],
                "revoked_keys": [],
            }
        ),
    )
    with pytest.raises(ValueError, match="conflict"):
        release_api.configured_actor_trust()

    monkeypatch.setenv(
        "LATTICE_RELEASE_ACTOR_TRUST_JSON",
        json.dumps(
            {
                "version": "1.0.0",
                "audience": ACTOR_AUDIENCE,
                "environment_id": ACTOR_ENVIRONMENT,
                "keys": [
                    {
                        "trust_root_id": ACTOR_ROOT,
                        "issuer_id": ACTOR_ISSUER,
                        "key_id": ACTOR_KEY_ID,
                        "key_hex": ACTOR_KEY.hex(),
                    }
                ],
                "revoked_credentials": [],
                "revoked_keys": [],
            }
        ),
    )
    assert release_api.configured_actor_trust() == _trust()


def test_injected_actor_trust_survives_reload_and_conflicts_fail_closed(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        release_api,
        "_UNIVERSAL_RELEASE_ACTOR_TRUST",
        _trust(),
    )
    monkeypatch.setenv(
        "LATTICE_RELEASE_ACTOR_TRUST_JSON",
        json.dumps(
            {
                "version": "1.0.0",
                "audience": ACTOR_AUDIENCE,
                "environment_id": ACTOR_ENVIRONMENT,
                "keys": [
                    {
                        "trust_root_id": ACTOR_ROOT,
                        "issuer_id": ACTOR_ISSUER,
                        "key_id": ACTOR_KEY_ID,
                        "key_hex": FORGED_KEY.hex(),
                    }
                ],
                "revoked_credentials": [],
                "revoked_keys": [],
            }
        ),
    )

    reloaded = importlib.reload(release_api)
    try:
        assert reloaded._UNIVERSAL_RELEASE_ACTOR_TRUST is not None
        with pytest.raises(ValueError, match="conflict"):
            reloaded.configured_actor_trust()
    finally:
        reloaded._UNIVERSAL_RELEASE_ACTOR_TRUST = None
        monkeypatch.delenv(
            "LATTICE_RELEASE_ACTOR_TRUST_JSON",
            raising=False,
        )
        importlib.reload(reloaded)
