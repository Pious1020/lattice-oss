from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest
from pydantic import ValidationError

from agent_orchestrator.approval_gates import (
    ApprovalActorError,
    ApprovalGateService,
)
from agent_orchestrator.competency_awards import (
    CompetencyAwardError,
    CompetencyAwardReplayError,
    CompetencyAwardService,
    StaleCompetencyAwardError,
)
from agent_orchestrator.engineering_lifecycle import (
    UniversalLifecycleEngine,
)
from design_planner import UniversalPlanner
from design_state import (
    ApprovalActorAttestation,
    ApprovalDecision,
    CompetencyAssessment,
    CompetencyAward,
    CompetencyAwardWithdrawal,
    FactClassification,
    Provenance,
    StateStore,
    UniversalEvidenceRecord,
    UniversalProjectState,
    VerificationResult,
)

ROOT_ID = "test.competency-root"
ISSUER_ID = "test.competency-issuer"
AUDIENCE = "lattice.competency-authority"
ENVIRONMENT_ID = "test-competency-environment"
RUBRIC_ID = "lattice.mechanical-competency-rubric"
RUBRIC_VERSION = "1.0.0"
RUBRIC_HASH = "a" * 64
SUBJECT_ID = "engineer-candidate"

SIGNERS = (
    {
        "trust_root_id": ROOT_ID,
        "issuer_id": ISSUER_ID,
        "key_id": "assessor-key-a",
        "subject_id": "assessor-alice",
        "organization_id": "independent-lab-a",
        "credential_id": "credential-assessor-a",
        "trust_key": bytes.fromhex("11" * 32),
        "role": "competency_assessor_l4",
    },
    {
        "trust_root_id": ROOT_ID,
        "issuer_id": ISSUER_ID,
        "key_id": "reviewer-key-b",
        "subject_id": "reviewer-bob",
        "organization_id": "independent-lab-b",
        "credential_id": "credential-reviewer-b",
        "trust_key": bytes.fromhex("22" * 32),
        "role": "competency_independent_reviewer",
    },
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _candidate(
    *,
    advisory_level: int | None = None,
) -> UniversalProjectState:
    created_at = _now().isoformat()
    state = UniversalPlanner().plan(
        "Create a serviceable mechanical bracket for a 2 kN load.",
        use_model=False,
        created_at=created_at,
    )
    program = state.engineering_program
    assert program is not None
    configuration = program.configurations[0]
    digest_characters = "123456789abcdef"
    evidence = tuple(
        UniversalEvidenceRecord(
            id=f"competency-evidence-{index}",
            evidence_type="independent_competency_evaluation",
            producer=f"independent-assessment-lab-{index}",
            tool_id="test.competency-evaluator",
            tool_version="1.0.0",
            input_hashes=[digest_characters[index - 1] * 64],
            output_hashes=[digest_characters[index + 3] * 64],
            method=f"Independent competency evaluation method {index}.",
            created_at=created_at,
            configuration_ids=[configuration.id],
            dependency_fingerprint=digest_characters[index + 4] * 64,
            configuration_fingerprint=digest_characters[index + 5] * 64,
            applicability_fingerprint=digest_characters[index + 6] * 64,
            revision_id=state.spec.revision_id,
            result=VerificationResult.PASS,
            provenance=Provenance(
                classification=FactClassification.VERIFIED_RESULT,
                actor=f"independent-evaluator-{index}",
                created_at=created_at,
            ),
        )
        for index in range(1, 5)
    )
    competency_graph = program.competency_graph
    requirement = competency_graph.requirements[0].model_copy(
        update={"required_level": 3, "gap": 0 if advisory_level else 3}
    )
    requirements = (
        requirement,
        *(
            record.model_copy(update={"required_level": 2, "gap": 0})
            for record in competency_graph.requirements[1:]
        ),
    )
    assessments = ()
    if advisory_level is not None:
        assessments = (
            CompetencyAssessment(
                id="competency-assessment-advisory",
                subject_id=SUBJECT_ID,
                competency_id=requirement.competency_id,
                level=advisory_level,
                evidence_ids=(evidence[0].id,),
                independent_evidence_ids=((evidence[0].id,) if advisory_level >= 3 else ()),
                assessed_at=created_at,
                assessor="unauthenticated-self-report",
                limitations=("This open record is advisory and grants no authority.",),
            ),
            *(
                CompetencyAssessment(
                    id=f"competency-assessment-advisory-{index}",
                    subject_id=SUBJECT_ID,
                    competency_id=other_requirement.competency_id,
                    level=2,
                    assessed_at=created_at,
                    assessor="unauthenticated-self-report",
                    limitations=("This routine-level assessment is advisory.",),
                )
                for index, other_requirement in enumerate(
                    requirements[1:],
                    start=2,
                )
            ),
        )
    narrowed_graph = competency_graph.model_copy(
        update={
            "requirements": requirements,
            "assessments": assessments,
        }
    )
    revised_program = program.model_copy(update={"competency_graph": narrowed_graph})
    revised_spec = state.spec.model_copy(update={"evidence": list(evidence)})
    return UniversalProjectState.seal(
        id=state.id,
        spec=revised_spec,
        graph=state.graph,
        engineering_program=revised_program,
        revision_history=state.revision_history,
    )


def _publish_candidate(
    root: Path,
    candidate: UniversalProjectState,
):
    store = StateStore(root)
    store.save(candidate)
    return store.commit(
        "Publish competency candidate",
        changed=[candidate.id],
    )


def _trusted_keys() -> dict[tuple[str, str, str], bytes]:
    return {
        (
            signer["trust_root_id"],
            signer["issuer_id"],
            signer["key_id"],
        ): signer["trust_key"]
        for signer in SIGNERS
    }


def _service(
    root: Path,
    *,
    clock: datetime,
    trusted_keys: Mapping[tuple[str, str, str], bytes] | None = None,
    revoked_actor_credentials: tuple[tuple[str, str, str], ...] = (),
    trusted_rubrics: Mapping[tuple[str, str], str] | None = None,
) -> CompetencyAwardService:
    return CompetencyAwardService(
        root,
        trusted_actor_keys=trusted_keys or _trusted_keys(),
        revoked_actor_credentials=revoked_actor_credentials,
        actor_audience=AUDIENCE,
        actor_environment_id=ENVIRONMENT_ID,
        trusted_rubrics=trusted_rubrics or {(RUBRIC_ID, RUBRIC_VERSION): RUBRIC_HASH},
        clock=lambda: clock,
    )


def _identity(signer: Mapping[str, Any]) -> dict[str, str]:
    return {
        key: signer[key]
        for key in (
            "trust_root_id",
            "issuer_id",
            "key_id",
            "subject_id",
            "organization_id",
            "credential_id",
        )
    }


def _award(
    service: CompetencyAwardService,
    candidate: UniversalProjectState,
    generation_id: str,
    *,
    now: datetime,
    level: int = 3,
    signers: tuple[Mapping[str, Any], ...] | None = None,
    trust_key_overrides: Mapping[str, bytes] | None = None,
    event_id: str | None = None,
    challenge_overrides: Mapping[str, Any] | None = None,
) -> CompetencyAward:
    selected_signers = signers or SIGNERS[: 2 if level == 4 else 1]
    evidence_ids = tuple(
        f"competency-evidence-{index}" for index in range(1, 5 if level == 4 else 2)
    )
    kwargs: dict[str, Any] = {}
    if level == 4:
        kwargs = {
            "review_evidence_ids": (evidence_ids[0],),
            "method_evidence_ids": (evidence_ids[1],),
            "planted_defect_evidence_ids": (evidence_ids[2],),
            "teaching_evidence_ids": (evidence_ids[3],),
        }
    program = candidate.engineering_program
    assert program is not None
    competency_id = program.competency_graph.requirements[0].competency_id
    challenge_kwargs: dict[str, Any] = {
        "candidate_state": candidate,
        "generation_id": generation_id,
        "subject_id": SUBJECT_ID,
        "competency_id": competency_id,
        "level": level,
        "configuration_ids": (program.configurations[0].id,),
        "evidence_ids": evidence_ids,
        "independent_evidence_ids": evidence_ids[
            : 2 if level == 4 else 1
        ],
        "rubric_id": RUBRIC_ID,
        "rubric_version": RUBRIC_VERSION,
        "rubric_hash": RUBRIC_HASH,
        "corpus_id": f"competency-corpus-level-{level}",
        "corpus_version": "1.0.0",
        "limitations": (
            "Valid only for this exact project, configuration, and corpus.",
        ),
        "awarded_at": now.isoformat(),
        "assessor_identities": tuple(
            _identity(signer) for signer in selected_signers
        ),
        **kwargs,
    }
    challenge_kwargs.update(challenge_overrides or {})
    challenge = service.award_signing_payload(**challenge_kwargs)
    by_key_id = {signer["key_id"]: signer for signer in selected_signers}
    attestations = []
    for index, identity in enumerate(
        challenge["assessor_identities"],
        start=1,
    ):
        signer = by_key_id[identity["key_id"]]
        trust_key = (trust_key_overrides or {}).get(identity["key_id"], signer["trust_key"])
        role = "competency_assessor_l3" if level == 3 else signer["role"]
        attestations.append(
            ApprovalActorAttestation.signed(
                trust_key=trust_key,
                trust_root_id=identity["trust_root_id"],
                issuer_id=identity["issuer_id"],
                key_id=identity["key_id"],
                audience=AUDIENCE,
                environment_id=ENVIRONMENT_ID,
                subject_id=identity["subject_id"],
                organization_id=identity["organization_id"],
                credential_id=identity["credential_id"],
                roles=(role,),
                authorized_scopes=tuple(challenge["required_scopes"]),
                authentication_method="hardware_key",
                authentication_event_id=(
                    event_id or f"competency-authentication-event-{level}-{index}"
                ),
                issued_at=(now - timedelta(minutes=5)).isoformat(),
                expires_at=(now + timedelta(hours=1)).isoformat(),
                decision_payload_hash=challenge["authentication_payload_hash"],
            )
        )
    return CompetencyAward(
        **challenge["award"],
        assessor_attestations=tuple(attestations),
    )


def _withdrawal(
    award: CompetencyAward,
    *,
    now: datetime,
) -> CompetencyAwardWithdrawal:
    signer = SIGNERS[0]
    return CompetencyAwardWithdrawal.signed(
        trust_key=signer["trust_key"],
        trust_root_id=signer["trust_root_id"],
        issuer_id=signer["issuer_id"],
        key_id=signer["key_id"],
        audience=AUDIENCE,
        environment_id=ENVIRONMENT_ID,
        organization_id=signer["organization_id"],
        credential_id="credential-withdrawal-authority",
        roles=("competency_award_withdrawal_authority",),
        authorized_scopes=(
            f"competency-award:{award.id}",
            f"competency:{award.competency_id}",
            f"project:{award.project_id}",
        ),
        authentication_method="hardware_key",
        authentication_event_id="competency-withdrawal-event",
        issued_at=(now - timedelta(minutes=5)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
        id="cwd-competency-award",
        award_id=award.id,
        award_hash=award.award_hash,
        project_id=award.project_id,
        revision_id=award.revision_id,
        subject_id=award.subject_id,
        competency_id=award.competency_id,
        level=award.level,
        actor_id=signer["subject_id"],
        reason="Independent authority withdrew this bounded award.",
        effective_at=now.isoformat(),
    )


def test_level_three_award_is_verified_after_restart_and_closes_only_its_gap(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate(advisory_level=4)
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)

    before = UniversalLifecycleEngine().readiness(candidate)
    assert before.advisory_competency_gap_count == 0
    assert before.verified_competency_gap_count == 1
    assert before.competency_gap_count == 1
    assert not before.competency_authority_verified

    award = _award(
        service,
        candidate,
        generation.id,
        now=now,
    )
    assert (
        service.publish_award(
            award,
            candidate_state=candidate,
        )
        == award
    )
    restarted = _service(root, clock=now)
    assert restarted.verified_competency_levels(
        generation_id=generation.id,
        candidate_state=candidate,
        subject_id=SUBJECT_ID,
    ) == {award.competency_id: 3}
    readiness = UniversalLifecycleEngine().readiness(
        candidate,
        competency_service=restarted,
        competency_generation_id=generation.id,
        competency_subject_id=SUBJECT_ID,
    )
    assert readiness.advisory_competency_gap_count == 0
    assert readiness.verified_competency_gap_count == 0
    assert readiness.competency_gap_count == 0
    assert readiness.competency_authority_verified


def test_level_four_requires_distinct_signers_and_evidence_categories(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)

    award = _award(
        service,
        candidate,
        generation.id,
        now=now,
        level=4,
    )
    assert (
        service.publish_award(
            award,
            candidate_state=candidate,
        ).level
        == 4
    )

    payload = award.model_dump(mode="json", exclude_none=False)
    payload["method_evidence_ids"] = payload["review_evidence_ids"]
    payload["award_hash"] = ""
    with pytest.raises(
        ValidationError,
        match="evidence categories must be disjoint",
    ):
        CompetencyAward.model_validate(payload)


def test_signing_preflight_rejects_impossible_assessor_layouts(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)
    impossible_layouts = (
        (
            (SIGNERS[0],),
            "requires between 2 and 8 assessor identities",
        ),
        (
            (
                {**SIGNERS[0], "subject_id": SUBJECT_ID},
                SIGNERS[1],
            ),
            "subject cannot assess their own work",
        ),
        (
            (
                SIGNERS[0],
                {
                    **SIGNERS[1],
                    "subject_id": SIGNERS[0]["subject_id"],
                },
            ),
            "assessors must have distinct subjects",
        ),
        (
            (
                SIGNERS[0],
                {
                    **SIGNERS[1],
                    "credential_id": SIGNERS[0]["credential_id"],
                },
            ),
            "assessors must have distinct credentials",
        ),
    )
    for signers, message in impossible_layouts:
        with pytest.raises(CompetencyAwardError, match=message):
            _award(
                service,
                candidate,
                generation.id,
                now=now,
                level=4,
                signers=signers,
            )


def test_signing_preflight_rejects_unsigned_award_invariant_failures(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)
    impossible_challenges = (
        (
            4,
            {"teaching_evidence_ids": ()},
            "level 4 requires review, method, planted-defect, and teaching",
        ),
        (
            4,
            {
                "method_evidence_ids": (
                    "competency-evidence-1",
                )
            },
            "level 4 evidence categories must be disjoint",
        ),
        (
            3,
            {
                "review_evidence_ids": (
                    "competency-evidence-1",
                )
            },
            "level 3 cannot claim level 4 evidence categories",
        ),
        (
            4,
            {
                "independent_evidence_ids": (
                    "competency-evidence-1",
                )
            },
            "level 4 requires independent evidence",
        ),
        (
            3,
            {"limitations": ()},
            "limitations must be non-empty",
        ),
        (
            3,
            {"awarded_at": "not-a-timestamp"},
            "awarded_at must be ISO-8601",
        ),
    )
    for level, overrides, message in impossible_challenges:
        with pytest.raises(CompetencyAwardError, match=message):
            _award(
                service,
                candidate,
                generation.id,
                now=now,
                level=level,
                challenge_overrides=overrides,
            )


def test_unknown_or_mismatched_rubric_fails_closed(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(
        root,
        clock=now,
        trusted_rubrics={("different-rubric", "1.0.0"): "b" * 64},
    )

    with pytest.raises(
        CompetencyAwardError,
        match="rubric is not in the host trust registry",
    ):
        _award(
            service,
            candidate,
            generation.id,
            now=now,
        )


def test_forged_existing_award_never_becomes_idempotent_success(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)
    forged = _award(
        service,
        candidate,
        generation.id,
        now=now,
        trust_key_overrides={
            SIGNERS[0]["key_id"]: bytes.fromhex("ff" * 32),
        },
    )
    authority_store = StateStore(root / ".competency-authority")
    authority_store.commit(
        "Inject forged competency award fixture",
        changed=[forged.id],
        expected_parent=None,
        staged_entities=[forged],
    )

    with pytest.raises(
        ApprovalActorError,
        match="invalid actor signature",
    ):
        service.publish_award(
            forged,
            candidate_state=candidate,
        )


def test_evidence_and_configuration_tampering_is_rejected(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)
    award = _award(
        service,
        candidate,
        generation.id,
        now=now,
    )

    payload = award.model_dump(mode="json", exclude_none=False)
    payload["evidence_bindings"][0]["output_hashes"] = ["f" * 64]
    payload["award_hash"] = ""
    payload["assessor_attestations"][0]["decision_payload_hash"] = "f" * 64
    with pytest.raises(ValidationError):
        CompetencyAward.model_validate(payload)

    stale_candidate = candidate.model_copy(
        update={
            "state_hash": "f" * 64,
        }
    )
    with pytest.raises(
        StaleCompetencyAwardError,
        match="candidate",
    ):
        service.publish_award(
            award,
            candidate_state=stale_candidate,
        )


def test_withdrawal_is_append_only_verified_and_non_replayable(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)
    award = service.publish_award(
        _award(
            service,
            candidate,
            generation.id,
            now=now,
        ),
        candidate_state=candidate,
    )
    withdrawal = _withdrawal(award, now=now)
    active_audits = service.verified_award_audits(
        generation_id=generation.id,
        candidate_state=candidate,
        subject_id=SUBJECT_ID,
    )
    assert len(active_audits) == 1
    active_audit = active_audits[0]
    assert active_audit.award == award
    assert active_audit.award_generation_id == active_audit.award_version.id
    assert active_audit.award_version.parent is None
    assert active_audit.withdrawal is None
    award_manifest = service.authority_store.generation_manifest(
        active_audit.award_generation_id
    )
    assert award_manifest is not None
    assert award_manifest["state_hash"] == active_audit.award_version.state_hash

    assert service.withdraw_award(withdrawal) == withdrawal
    assert service.withdraw_award(withdrawal) == withdrawal
    withdrawn_audits = service.verified_award_audits(
        generation_id=generation.id,
        candidate_state=candidate,
        subject_id=SUBJECT_ID,
    )
    assert len(withdrawn_audits) == 1
    withdrawn_audit = withdrawn_audits[0]
    assert withdrawn_audit.award == award
    assert withdrawn_audit.withdrawal == withdrawal
    assert withdrawn_audit.withdrawal_version is not None
    assert (
        withdrawn_audit.withdrawal_generation_id
        == withdrawn_audit.withdrawal_version.id
    )
    assert (
        withdrawn_audit.withdrawal_version.parent
        == withdrawn_audit.award_generation_id
    )
    withdrawal_manifest = service.authority_store.generation_manifest(
        withdrawn_audit.withdrawal_generation_id
    )
    assert withdrawal_manifest is not None
    assert (
        withdrawal_manifest["state_hash"]
        == withdrawn_audit.withdrawal_version.state_hash
    )
    assert (
        service.verified_awards(
            generation_id=generation.id,
            candidate_state=candidate,
            subject_id=SUBJECT_ID,
        )
        == ()
    )
    with pytest.raises(
        CompetencyAwardReplayError,
        match="immutably withdrawn",
    ):
        service.publish_award(
            award,
            candidate_state=candidate,
        )


def test_release_authority_cannot_reuse_award_authentication_event(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    competency = _service(root, clock=now)
    award = competency.publish_award(
        _award(
            competency,
            candidate,
            generation.id,
            now=now,
            event_id="shared-authority-event",
        ),
        candidate_state=candidate,
    )
    signer = SIGNERS[0]
    decision = ApprovalDecision.signed(
        trust_key=signer["trust_key"],
        trust_root_id=signer["trust_root_id"],
        issuer_id=signer["issuer_id"],
        key_id=signer["key_id"],
        audience=AUDIENCE,
        environment_id=ENVIRONMENT_ID,
        organization_id=signer["organization_id"],
        credential_id=signer["credential_id"],
        roles=("design_authority",),
        authorized_scopes=(
            f"project:{candidate.spec.project_id}",
            "approval-gate:design_review",
        ),
        authentication_method="hardware_key",
        authentication_event_id=(award.assessor_attestations[0].authentication_event_id),
        issued_at=(now - timedelta(minutes=5)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
        id="apv-replayed-competency-event",
        gate="design_review",
        decision="approved",
        generation=generation.id,
        state_hash=generation.state_hash,
        actor_id=signer["subject_id"],
        rationale="This event must not be reusable.",
        recorded_at=now.isoformat(),
    )
    release = ApprovalGateService(
        root,
        trusted_actor_keys=_trusted_keys(),
        actor_audience=AUDIENCE,
        actor_environment_id=ENVIRONMENT_ID,
        clock=lambda: now,
    )

    with pytest.raises(
        ApprovalActorError,
        match="already consumed",
    ):
        release.record_decision(
            decision,
            generation_id=generation.id,
            state_hash=generation.state_hash,
        )


def test_competency_authority_cannot_reuse_release_authentication_event(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    signer = SIGNERS[0]
    release = ApprovalGateService(
        root,
        trusted_actor_keys=_trusted_keys(),
        actor_audience=AUDIENCE,
        actor_environment_id=ENVIRONMENT_ID,
        clock=lambda: now,
    )
    decision = ApprovalDecision.signed(
        trust_key=signer["trust_key"],
        trust_root_id=signer["trust_root_id"],
        issuer_id=signer["issuer_id"],
        key_id=signer["key_id"],
        audience=AUDIENCE,
        environment_id=ENVIRONMENT_ID,
        organization_id=signer["organization_id"],
        credential_id=signer["credential_id"],
        roles=("design_authority",),
        authorized_scopes=(
            f"project:{candidate.spec.project_id}",
            "approval-gate:design_review",
        ),
        authentication_method="hardware_key",
        authentication_event_id="release-event-before-award",
        issued_at=(now - timedelta(minutes=5)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
        id="apv-event-before-competency",
        gate="design_review",
        decision="approved",
        generation=generation.id,
        state_hash=generation.state_hash,
        actor_id=signer["subject_id"],
        rationale="Persist an event before the award attempt.",
        recorded_at=now.isoformat(),
    )
    release.record_decision(
        decision,
        generation_id=generation.id,
        state_hash=generation.state_hash,
    )
    competency = _service(root, clock=now)
    award = _award(
        competency,
        candidate,
        generation.id,
        now=now,
        event_id="release-event-before-award",
    )

    with pytest.raises(
        ApprovalActorError,
        match="already consumed",
    ):
        competency.publish_award(
            award,
            candidate_state=candidate,
        )


def test_revoked_credential_invalidates_existing_award_projection(
    tmp_path: Path,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    service = _service(root, clock=now)
    award = service.publish_award(
        _award(
            service,
            candidate,
            generation.id,
            now=now,
        ),
        candidate_state=candidate,
    )
    attestation = award.assessor_attestations[0]
    revoked = _service(
        root,
        clock=now,
        revoked_actor_credentials=(
            (
                attestation.trust_root_id,
                attestation.issuer_id,
                attestation.credential_id,
            ),
        ),
    )

    with pytest.raises(
        ApprovalActorError,
        match="revoked credential",
    ):
        revoked.verified_awards(
            generation_id=generation.id,
            candidate_state=candidate,
            subject_id=SUBJECT_ID,
        )


def test_verified_read_and_withdrawal_are_linearized_by_shared_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = _now()
    root = tmp_path / "state"
    candidate = _candidate()
    generation = _publish_candidate(root, candidate)
    publisher = _service(root, clock=now)
    award = publisher.publish_award(
        _award(
            publisher,
            candidate,
            generation.id,
            now=now,
        ),
        candidate_state=candidate,
    )
    withdrawal = _withdrawal(award, now=now)
    reader = _service(root, clock=now)
    writer = _service(root, clock=now)
    reader_entered = Event()
    release_reader = Event()
    withdrawal_started = Event()
    withdrawal_finished = Event()
    reader_result: list[tuple[CompetencyAward, ...]] = []
    thread_errors: list[BaseException] = []
    original_audit = reader._verified_authority_records

    def blocking_audit():
        reader_entered.set()
        if not release_reader.wait(timeout=5):
            raise AssertionError("reader release timed out")
        return original_audit()

    monkeypatch.setattr(
        reader,
        "_verified_authority_records",
        blocking_audit,
    )

    def read_awards() -> None:
        try:
            reader_result.append(
                reader.verified_awards(
                    generation_id=generation.id,
                    candidate_state=candidate,
                    subject_id=SUBJECT_ID,
                )
            )
        except BaseException as exc:
            thread_errors.append(exc)

    def withdraw() -> None:
        withdrawal_started.set()
        try:
            writer.withdraw_award(withdrawal)
        except BaseException as exc:
            thread_errors.append(exc)
        finally:
            withdrawal_finished.set()

    read_thread = Thread(target=read_awards)
    write_thread = Thread(target=withdraw)
    read_thread.start()
    assert reader_entered.wait(timeout=5)
    write_thread.start()
    assert withdrawal_started.wait(timeout=5)
    assert not withdrawal_finished.wait(timeout=0.2)
    release_reader.set()
    read_thread.join(timeout=5)
    write_thread.join(timeout=5)

    assert not read_thread.is_alive()
    assert not write_thread.is_alive()
    assert thread_errors == []
    assert reader_result == [(award,)]
    assert writer.verified_awards(
        generation_id=generation.id,
        candidate_state=candidate,
        subject_id=SUBJECT_ID,
    ) == ()
