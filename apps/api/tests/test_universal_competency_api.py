"""Integration coverage for verified competency authority over HTTP."""

from __future__ import annotations

import importlib
import json
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator import CompetencyAwardService
from api import main
from api import universal_competency as competency_api
from api.config import RuntimeConfig, SecretValue
from api.jobs import JobStore, JobStoreError
from design_planner import UniversalPlanner
from design_state import (
    ApprovalActorAttestation,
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

ROOT_ID = "api.competency-root"
ISSUER_ID = "api.competency-issuer"
AUDIENCE = "lattice.competency-authority"
ENVIRONMENT_ID = "api-competency-environment"
RUBRIC_ID = "lattice.mechanical-competency-rubric"
RUBRIC_VERSION = "1.0.0"
RUBRIC_HASH = "a" * 64
SUBJECT_ID = "engineer-candidate"
SECOND_SUBJECT_ID = "raw-advisory-only-candidate"
FORGED_KEY = bytes.fromhex("ff" * 32)

SIGNERS: tuple[dict[str, Any], ...] = (
    {
        "trust_root_id": ROOT_ID,
        "issuer_id": ISSUER_ID,
        "key_id": "assessor-key-a",
        "subject_id": "assessor-alice",
        "organization_id": "independent-lab-a",
        "credential_id": "credential-assessor-a",
        "trust_key": bytes.fromhex("7a" * 32),
        "role": "competency_assessor_l4",
    },
    {
        "trust_root_id": ROOT_ID,
        "issuer_id": ISSUER_ID,
        "key_id": "reviewer-key-b",
        "subject_id": "reviewer-bob",
        "organization_id": "independent-lab-b",
        "credential_id": "credential-reviewer-b",
        "trust_key": bytes.fromhex("8b" * 32),
        "role": "competency_independent_reviewer",
    },
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _trusted_keys() -> dict[tuple[str, str, str], bytes]:
    return {
        (
            signer["trust_root_id"],
            signer["issuer_id"],
            signer["key_id"],
        ): signer["trust_key"]
        for signer in SIGNERS
    }


def _actor_trust(
    *,
    revoked_credentials: frozenset[
        tuple[str, str, str]
    ] = frozenset(),
    revoked_keys: frozenset[tuple[str, str, str]] = frozenset(),
) -> competency_api.CompetencyActorTrustRegistry:
    return competency_api.CompetencyActorTrustRegistry(
        audience=AUDIENCE,
        environment_id=ENVIRONMENT_ID,
        keys=_trusted_keys(),
        revoked_credentials=revoked_credentials,
        revoked_keys=revoked_keys,
    )


def _rubric_trust(
    *,
    digest: str = RUBRIC_HASH,
) -> competency_api.CompetencyRubricTrustRegistry:
    return competency_api.CompetencyRubricTrustRegistry(
        rubrics={(RUBRIC_ID, RUBRIC_VERSION): digest}
    )


def _candidate(
    *,
    advisory_level: int | None = None,
    include_other_subject: bool = False,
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
            id=f"competency-api-evidence-{index}",
            evidence_type="independent_competency_evaluation",
            producer=f"independent-assessment-lab-{index}",
            tool_id="test.competency-api-evaluator",
            tool_version="1.0.0",
            input_hashes=[digest_characters[index - 1] * 64],
            output_hashes=[digest_characters[index + 3] * 64],
            method=f"Independent competency API evaluation {index}.",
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
    graph = program.competency_graph
    first_requirement = graph.requirements[0].model_copy(
        update={
            "required_level": 3,
            "gap": 0 if advisory_level is not None else 3,
        }
    )
    requirements = (
        first_requirement,
        *(
            requirement.model_copy(
                update={"required_level": 2, "gap": 0}
            )
            for requirement in graph.requirements[1:]
        ),
    )
    assessments: list[CompetencyAssessment] = []
    if advisory_level is not None:
        assessments.append(
            CompetencyAssessment(
                id="competency-api-assessment-advisory",
                subject_id=SUBJECT_ID,
                competency_id=first_requirement.competency_id,
                level=advisory_level,
                evidence_ids=(evidence[0].id,),
                independent_evidence_ids=(
                    (evidence[0].id,) if advisory_level >= 3 else ()
                ),
                assessed_at=created_at,
                assessor="unauthenticated-self-report",
                limitations=(
                    "This open assessment is advisory and grants no authority.",
                ),
            )
        )
        assessments.extend(
            CompetencyAssessment(
                id=f"competency-api-assessment-advisory-{index}",
                subject_id=SUBJECT_ID,
                competency_id=requirement.competency_id,
                level=2,
                assessed_at=created_at,
                assessor="unauthenticated-self-report",
                limitations=("This routine assessment is advisory.",),
            )
            for index, requirement in enumerate(
                requirements[1:],
                start=2,
            )
        )
    if include_other_subject:
        assessments.append(
            CompetencyAssessment(
                id="competency-api-assessment-other-subject",
                subject_id=SECOND_SUBJECT_ID,
                competency_id=first_requirement.competency_id,
                level=4,
                evidence_ids=(evidence[0].id,),
                independent_evidence_ids=(evidence[0].id,),
                assessed_at=created_at,
                assessor="unauthenticated-self-report",
                limitations=(
                    "This second subject must never enter verified discovery.",
                ),
            )
        )
    revised_program = program.model_copy(
        update={
            "competency_graph": graph.model_copy(
                update={
                    "requirements": requirements,
                    "assessments": tuple(assessments),
                }
            )
        }
    )
    return UniversalProjectState.seal(
        id=state.id,
        spec=state.spec.model_copy(update={"evidence": list(evidence)}),
        graph=state.graph,
        engineering_program=revised_program,
        revision_history=state.revision_history,
    )


def _seed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    candidate: UniversalProjectState,
) -> tuple[JobStore, str, Path, dict[str, str]]:
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
        _actor_trust(),
    )
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_RUBRIC_TRUST",
        _rubric_trust(),
    )
    monkeypatch.delenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        raising=False,
    )
    monkeypatch.delenv(
        "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON",
        raising=False,
    )
    run_id = "universal-competency-api-fixture"
    run_root = store.path.parent / f"api-{run_id}"
    state_store = StateStore(run_root / "state")
    fields = main._commit_universal_generation(
        state_store,
        candidate,
        message="Publish competency API fixture",
    )
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "provider_free_competency_fixture",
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
        store,
        run_id,
        run_root,
        {
            "generation": fields["universal_generation"],
            "revision_id": fields["universal_revision_id"],
            "state_hash": fields["universal_state_hash"],
        },
    )


def _baseline(context: Mapping[str, str]) -> dict[str, str]:
    return {
        "expected_generation": context["generation"],
        "expected_revision_id": context["revision_id"],
        "expected_state_hash": context["state_hash"],
    }


def _identity(signer: Mapping[str, Any]) -> dict[str, str]:
    return {
        field_name: signer[field_name]
        for field_name in (
            "trust_root_id",
            "issuer_id",
            "key_id",
            "subject_id",
            "organization_id",
            "credential_id",
        )
    }


def _preflight_payload(
    candidate: UniversalProjectState,
    context: Mapping[str, str],
    *,
    level: int,
) -> dict[str, Any]:
    program = candidate.engineering_program
    assert program is not None
    evidence_ids = tuple(
        f"competency-api-evidence-{index}"
        for index in range(1, 5 if level == 4 else 2)
    )
    payload: dict[str, Any] = {
        **_baseline(context),
        "subject_id": SUBJECT_ID,
        "competency_id": (
            program.competency_graph.requirements[0].competency_id
        ),
        "level": level,
        "configuration_ids": [program.configurations[0].id],
        "evidence_ids": list(evidence_ids),
        "independent_evidence_ids": list(
            evidence_ids[: 2 if level == 4 else 1]
        ),
        "rubric_id": RUBRIC_ID,
        "rubric_version": RUBRIC_VERSION,
        "rubric_hash": RUBRIC_HASH,
        "corpus_id": f"competency-api-corpus-level-{level}",
        "corpus_version": "1.0.0",
        "limitations": [
            "Valid only for this exact project, configuration, and corpus."
        ],
        "awarded_at": _now().isoformat(),
        "assessor_identities": [
            _identity(signer)
            for signer in SIGNERS[: 2 if level == 4 else 1]
        ],
    }
    if level == 4:
        payload.update(
            {
                "review_evidence_ids": [evidence_ids[0]],
                "method_evidence_ids": [evidence_ids[1]],
                "planted_defect_evidence_ids": [evidence_ids[2]],
                "teaching_evidence_ids": [evidence_ids[3]],
            }
        )
    return payload


def _signed_award(
    preflight: Mapping[str, Any],
    *,
    level: int,
) -> CompetencyAward:
    now = _now()
    selected = {
        signer["key_id"]: signer
        for signer in SIGNERS[: 2 if level == 4 else 1]
    }
    attestations = []
    for index, identity in enumerate(
        preflight["assessor_identities"],
        start=1,
    ):
        signer = selected[identity["key_id"]]
        role = (
            "competency_assessor_l3"
            if level == 3
            else signer["role"]
        )
        attestations.append(
            ApprovalActorAttestation.signed(
                trust_key=signer["trust_key"],
                trust_root_id=identity["trust_root_id"],
                issuer_id=identity["issuer_id"],
                key_id=identity["key_id"],
                audience=AUDIENCE,
                environment_id=ENVIRONMENT_ID,
                subject_id=identity["subject_id"],
                organization_id=identity["organization_id"],
                credential_id=identity["credential_id"],
                roles=(role,),
                authorized_scopes=tuple(
                    preflight["required_scopes"]
                ),
                authentication_method="hardware_key",
                authentication_event_id=(
                    f"competency-api-authentication-{level}-{index}"
                ),
                issued_at=(now - timedelta(minutes=5)).isoformat(),
                expires_at=(now + timedelta(hours=1)).isoformat(),
                decision_payload_hash=preflight[
                    "authentication_payload_hash"
                ],
            )
        )
    return CompetencyAward(
        **preflight["award"],
        assessor_attestations=tuple(attestations),
    )


def _preflight_and_sign(
    client: TestClient,
    run_id: str,
    candidate: UniversalProjectState,
    context: Mapping[str, str],
    *,
    level: int,
) -> tuple[dict[str, Any], CompetencyAward]:
    response = client.post(
        f"/runs/{run_id}/universal/competency/preflight",
        json=_preflight_payload(candidate, context, level=level),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["projection_version"] == 1
    assert body["run_id"] == run_id
    assert "trust_key" not in json.dumps(body)
    return body, _signed_award(body, level=level)


def _signed_withdrawal(
    award: CompetencyAward,
) -> CompetencyAwardWithdrawal:
    now = _now()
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
        authentication_event_id="competency-api-withdrawal-event",
        issued_at=(now - timedelta(minutes=5)).isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
        id="cwd-competency-api-award",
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


def _status(
    client: TestClient,
    run_id: str,
    *,
    subject_id: str = SUBJECT_ID,
) -> dict[str, Any]:
    response = client.get(
        f"/runs/{run_id}/universal/competency/status",
        params={"subject_id": subject_id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["projection_version"] == 1
    assert body["run_id"] == run_id
    assert body["requested_subject_id"] == subject_id
    assert len(body["subjects"]) == 1
    assert body["subjects"][0]["subject_id"] == subject_id
    return body["subjects"][0]


def test_level_three_restart_discovery_withdrawal_and_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _candidate(
        advisory_level=4,
        include_other_subject=True,
    )
    store, run_id, run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        candidate,
    )
    with TestClient(main.app) as client:
        before = _status(client, run_id)
        assert before["advisory"]["assessment_levels"][
            candidate.engineering_program.competency_graph.requirements[
                0
            ].competency_id
        ] == 4
        assert before["advisory"]["gap_count"] == 0
        assert before["verified"]["levels"] == {}
        assert before["verified"]["gap_count"] == 1
        assert before["verified"]["award_history"] == []
        assert before["projection"]["in_sync"] is True

        discovery = client.get(
            f"/runs/{run_id}/universal/competency/status"
        )
        assert discovery.status_code == 200, discovery.text
        assert discovery.json()["available_subject_ids"] == []
        assert discovery.json()["subjects"] == []
        assert SECOND_SUBJECT_ID not in discovery.text

        _preflight, award = _preflight_and_sign(
            client,
            run_id,
            candidate,
            context,
            level=3,
        )
        published = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "award": award.model_dump(mode="json"),
            },
        )
        assert published.status_code == 200, published.text
        published_body = published.json()
        assert published_body["projection_version"] == 1
        assert published_body["run_id"] == run_id
        assert published_body["idempotent_replay"] is False
        assert len(published_body["immutable_origin"]["state_hash"]) == 64
        assert not published_body["immutable_origin"]["state_hash"].startswith(
            "sha256:"
        )
        assert published_body["projection"]["verified_gap_count"] == 0
        assert len(published_body["projection"]["authority_state_hash"]) == 64

        replay = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "award": award.model_dump(mode="json"),
            },
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotent_replay"] is True
        assert replay.json()["award"] == published_body["award"]

        discovered = client.get(
            f"/runs/{run_id}/universal/competency/status"
        )
        assert discovered.status_code == 200, discovered.text
        assert discovered.json()["available_subject_ids"] == [SUBJECT_ID]
        assert [
            item["subject_id"] for item in discovered.json()["subjects"]
        ] == [SUBJECT_ID]
        assert SECOND_SUBJECT_ID not in discovered.text

    projection = store.get(run_id)
    assert projection is not None
    assert projection["universal_generation"] == context["generation"]
    assert projection["universal_competency_subject_id"] == SUBJECT_ID
    assert projection["universal_advisory_competency_gap_count"] == 0
    assert projection["universal_verified_competency_gap_count"] == 0
    assert projection["universal_competency_gap_count"] == 0
    assert all(
        signer["trust_key"].hex()
        not in path.read_text(encoding="utf-8")
        for path in run_root.rglob("*.json")
        for signer in SIGNERS
    )

    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
        None,
    )
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_RUBRIC_TRUST",
        None,
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(_actor_environment()),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON",
        json.dumps(_rubric_environment()),
    )
    monkeypatch.setattr(main, "STORE", JobStore(store.path))
    withdrawal = _signed_withdrawal(award)
    with TestClient(main.app) as client:
        restarted = _status(client, run_id)
        assert restarted["verified"]["levels"] == {
            award.competency_id: 3
        }
        assert len(restarted["verified"]["active_awards"]) == 1

        withdrawn = client.post(
            f"/runs/{run_id}/universal/competency/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal.model_dump(mode="json"),
            },
        )
        assert withdrawn.status_code == 200, withdrawn.text
        assert withdrawn.json()["idempotent_replay"] is False
        assert len(withdrawn.json()["immutable_origin"]["state_hash"]) == 64
        replay = client.post(
            f"/runs/{run_id}/universal/competency/withdraw",
            json={
                **_baseline(context),
                "withdrawal": withdrawal.model_dump(mode="json"),
            },
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["idempotent_replay"] is True

        after = _status(client, run_id)
        assert after["verified"]["levels"] == {}
        assert after["verified"]["gap_count"] == 1
        assert after["verified"]["active_awards"] == []
        history = after["verified"]["award_history"]
        assert len(history) == 1
        assert history[0]["active"] is False
        assert history[0]["award"]["id"] == award.id
        assert history[0]["withdrawal"]["id"] == withdrawal.id
        assert (
            history[0]["withdrawal_origin"]["changed_entity_ids"]
            == [withdrawal.id]
        )
        assert len(history[0]["withdrawal_origin"]["state_hash"]) == 64

        discovered = client.get(
            f"/runs/{run_id}/universal/competency/status"
        )
        assert discovered.status_code == 200, discovered.text
        assert discovered.json()["available_subject_ids"] == [SUBJECT_ID]


def test_level_four_award_uses_two_independent_signed_assessors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _candidate(advisory_level=2)
    _store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        candidate,
    )
    with TestClient(main.app) as client:
        preflight, award = _preflight_and_sign(
            client,
            run_id,
            candidate,
            context,
            level=4,
        )
        assert len(preflight["assessor_identities"]) == 2
        response = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "award": award.model_dump(mode="json"),
            },
        )
        assert response.status_code == 200, response.text
        status = _status(client, run_id)
        assert status["verified"]["levels"] == {
            award.competency_id: 4
        }
        assert status["verified"]["gap_count"] == 0
        assert len(status["verified"]["active_awards"]) == 1
        assert len(status["verified"]["award_history"]) == 1


def test_preflight_rejects_challenges_that_cannot_be_published(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _candidate()
    _store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        candidate,
    )
    impossible_payloads: list[dict[str, Any]] = []

    one_assessor = _preflight_payload(
        candidate,
        context,
        level=4,
    )
    one_assessor["assessor_identities"] = one_assessor[
        "assessor_identities"
    ][:1]
    impossible_payloads.append(one_assessor)

    self_assessment = _preflight_payload(
        candidate,
        context,
        level=4,
    )
    self_assessment["assessor_identities"][0]["subject_id"] = SUBJECT_ID
    impossible_payloads.append(self_assessment)

    duplicate_subject = _preflight_payload(
        candidate,
        context,
        level=4,
    )
    duplicate_subject["assessor_identities"][1]["subject_id"] = (
        duplicate_subject["assessor_identities"][0]["subject_id"]
    )
    impossible_payloads.append(duplicate_subject)

    duplicate_credential = _preflight_payload(
        candidate,
        context,
        level=4,
    )
    duplicate_credential["assessor_identities"][1]["credential_id"] = (
        duplicate_credential["assessor_identities"][0]["credential_id"]
    )
    impossible_payloads.append(duplicate_credential)

    missing_teaching = _preflight_payload(
        candidate,
        context,
        level=4,
    )
    missing_teaching["teaching_evidence_ids"] = []
    impossible_payloads.append(missing_teaching)

    overlapping_categories = _preflight_payload(
        candidate,
        context,
        level=4,
    )
    overlapping_categories["method_evidence_ids"] = (
        overlapping_categories["review_evidence_ids"]
    )
    impossible_payloads.append(overlapping_categories)

    level_three_claim = _preflight_payload(
        candidate,
        context,
        level=3,
    )
    level_three_claim["review_evidence_ids"] = [
        level_three_claim["evidence_ids"][0]
    ]
    impossible_payloads.append(level_three_claim)

    malformed_time = _preflight_payload(
        candidate,
        context,
        level=3,
    )
    malformed_time["awarded_at"] = "not-a-timestamp"
    impossible_payloads.append(malformed_time)

    with TestClient(main.app) as client:
        for payload in impossible_payloads:
            response = client.post(
                f"/runs/{run_id}/universal/competency/preflight",
                json=payload,
            )
            assert response.status_code == 409, response.text
            assert response.json()["detail"]["code"] == (
                "competency_blocked"
            )


def test_projection_failure_is_repaired_from_exact_authority_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _candidate(advisory_level=4)
    store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        candidate,
    )
    with TestClient(main.app) as client:
        _preflight, award = _preflight_and_sign(
            client,
            run_id,
            candidate,
            context,
            level=3,
        )
        original = store.admin_update_if
        failed = False

        def fail_projection(
            key: str,
            *,
            reason: str,
            expected: Mapping[str, Any],
            **kwargs: Any,
        ) -> bool:
            nonlocal failed
            if (
                not failed
                and "verified competency projection" in reason
            ):
                failed = True
                raise JobStoreError("injected projection failure")
            return original(
                key,
                reason=reason,
                expected=expected,
                **kwargs,
            )

        monkeypatch.setattr(store, "admin_update_if", fail_projection)
        response = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "award": award.model_dump(mode="json"),
            },
        )
        assert response.status_code == 503, response.text
        assert failed

        monkeypatch.setattr(store, "admin_update_if", original)
        repaired = _status(client, run_id)
        assert repaired["verified"]["levels"] == {
            award.competency_id: 3
        }
        assert repaired["projection"]["in_sync"] is True
        assert repaired["projection"]["verified_gap_count"] == 0
        store.admin_update(
            run_id,
            reason="inject stale competency projection",
            universal_competency_subject_id=SUBJECT_ID,
            universal_advisory_competency_gap_count=99,
            universal_verified_competency_gap_count=99,
            universal_competency_gap_count=99,
            universal_competency_projection_authority_generation=None,
            universal_competency_projection_authority_state_hash=None,
        )
        repaired_again = _status(client, run_id)
        assert repaired_again["projection"]["in_sync"] is True
        assert repaired_again["projection"]["advisory_gap_count"] == 0
        assert repaired_again["projection"]["verified_gap_count"] == 0
        assert (
            repaired_again["projection"]["authority_generation"]
            == repaired["projection"]["authority_generation"]
        )
        assert (
            repaired_again["projection"]["authority_state_hash"]
            == repaired["projection"]["authority_state_hash"]
        )
        assert len(
            repaired_again["projection"]["authority_state_hash"]
        ) == 64
        persisted = store.get(run_id)
        assert persisted is not None
        assert persisted["universal_competency_gap_count"] == 0
        assert (
            persisted[
                "universal_competency_projection_authority_generation"
            ]
            == repaired_again["projection"]["authority_generation"]
        )
        assert (
            persisted[
                "universal_competency_projection_authority_state_hash"
            ]
            == repaired_again["projection"]["authority_state_hash"]
        )


def test_stale_award_projection_cannot_overwrite_concurrent_withdrawal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _candidate(advisory_level=4)
    store, run_id, run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        candidate,
    )
    original_admin_update_if = store.admin_update_if
    concurrent_withdrawals: list[CompetencyAwardWithdrawal] = []

    with TestClient(main.app) as client:
        _preflight, award = _preflight_and_sign(
            client,
            run_id,
            candidate,
            context,
            level=3,
        )

        def withdraw_before_stale_projection_cas(
            key: str,
            *,
            reason: str,
            expected: Mapping[str, Any],
            **kwargs: Any,
        ) -> bool:
            if (
                not concurrent_withdrawals
                and "verified competency projection" in reason
                and kwargs.get(
                    "universal_verified_competency_gap_count"
                )
                == 0
            ):
                authority = CompetencyAwardService(
                    StateStore(run_root / "state"),
                    trusted_actor_keys=_actor_trust().keys,
                    actor_audience=AUDIENCE,
                    actor_environment_id=ENVIRONMENT_ID,
                    trusted_rubrics=_rubric_trust().rubrics,
                )
                current = authority.verified_award_audits(
                    generation_id=context["generation"],
                    candidate_state=candidate,
                    subject_id=SUBJECT_ID,
                )
                assert len(current) == 1
                assert current[0].withdrawal is None
                withdrawal = _signed_withdrawal(current[0].award)
                authority.withdraw_award(withdrawal)
                concurrent_withdrawals.append(withdrawal)
                withdrawn = authority.verified_award_audits(
                    generation_id=context["generation"],
                    candidate_state=candidate,
                    subject_id=SUBJECT_ID,
                )
                assert len(withdrawn) == 1
                audit = withdrawn[0]
                assert audit.withdrawal == withdrawal
                assert audit.withdrawal_generation_id is not None
                assert audit.withdrawal_version is not None
                assert original_admin_update_if(
                    key,
                    reason=(
                        "concurrent writer publishes newer competency "
                        "withdrawal"
                    ),
                    expected=expected,
                    universal_competency_projection_version=1,
                    universal_competency_subject_id=SUBJECT_ID,
                    universal_advisory_competency_gap_count=0,
                    universal_verified_competency_gap_count=1,
                    universal_competency_gap_count=1,
                    universal_competency_projection_authority_generation=(
                        audit.withdrawal_generation_id
                    ),
                    universal_competency_projection_authority_state_hash=(
                        audit.withdrawal_version.state_hash.removeprefix(
                            "sha256:"
                        ).lower()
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
            withdraw_before_stale_projection_cas,
        )
        published = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "award": award.model_dump(mode="json"),
            },
        )
        assert published.status_code == 200, published.text
        assert published.json()["projection"]["verified_gap_count"] == 1
        assert published.json()["projection"]["in_sync"] is True
        status = _status(client, run_id)

    assert len(concurrent_withdrawals) == 1
    assert status["verified"]["levels"] == {}
    assert status["verified"]["active_awards"] == []
    assert status["verified"]["award_history"][0]["active"] is False
    assert (
        status["verified"]["award_history"][0]["withdrawal"]["id"]
        == concurrent_withdrawals[0].id
    )
    assert status["projection"]["verified_gap_count"] == 1
    assert status["projection"]["in_sync"] is True
    projected = store.get(run_id)
    assert projected is not None
    assert projected["universal_competency_gap_count"] == 1
    assert (
        projected[
            "universal_competency_projection_authority_generation"
        ]
        == status["projection"]["authority_generation"]
    )


def test_stale_body_bounds_auth_revocation_and_route_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _candidate()
    store, run_id, _run_root, context = _seed_run(
        tmp_path,
        monkeypatch,
        candidate,
    )
    def route_paths(router: Any) -> set[str]:
        paths: set[str] = set()
        for route in router.routes:
            path = getattr(route, "path", None)
            if isinstance(path, str):
                paths.add(path)
            nested = getattr(route, "router", None)
            if nested is None:
                nested = getattr(route, "original_router", None)
            if nested is not None:
                paths.update(route_paths(nested))
        return paths

    paths = route_paths(main.app)
    assert (
        "/runs/{run_id}/universal/competency/status" in paths
    )
    assert (
        "/runs/{run_id}/universal/competency/preflight" in paths
    )
    assert "/runs/{run_id}/universal/competency/award" in paths
    assert "/runs/{run_id}/universal/competency/withdraw" in paths

    with TestClient(main.app) as client:
        for field_name, stale_value in (
            ("expected_generation", "ver-9999"),
            ("expected_revision_id", "revision-stale"),
            ("expected_state_hash", "0" * 64),
        ):
            payload = _preflight_payload(
                candidate,
                context,
                level=3,
            )
            payload[field_name] = stale_value
            response = client.post(
                f"/runs/{run_id}/universal/competency/preflight",
                json=payload,
            )
            assert response.status_code == 409, response.text
        oversized = client.post(
            f"/runs/{run_id}/universal/competency/preflight",
            content=b"x"
            * (
                competency_api.MAX_UNIVERSAL_COMPETENCY_REQUEST_BYTES
                + 1
            ),
            headers={"Content-Type": "application/json"},
        )
        assert oversized.status_code == 413

        _preflight, award = _preflight_and_sign(
            client,
            run_id,
            candidate,
            context,
            level=3,
        )
        stale_award = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "expected_generation": "ver-9999",
                "award": award.model_dump(mode="json"),
            },
        )
        assert stale_award.status_code == 409, stale_award.text
        published = client.post(
            f"/runs/{run_id}/universal/competency/award",
            json={
                **_baseline(context),
                "award": award.model_dump(mode="json"),
            },
        )
        assert published.status_code == 200, published.text

        revoked_identity = (
            SIGNERS[0]["trust_root_id"],
            SIGNERS[0]["issuer_id"],
            SIGNERS[0]["key_id"],
        )
        monkeypatch.setattr(
            competency_api,
            "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
            _actor_trust(revoked_keys=frozenset({revoked_identity})),
        )
        rejected = client.get(
            f"/runs/{run_id}/universal/competency/status",
            params={"subject_id": SUBJECT_ID},
        )
        assert rejected.status_code == 403, rejected.text
    persisted = store.get(run_id)
    assert persisted is not None
    assert persisted["universal_generation"] == context["generation"]

    token = (
        "0123456789abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ._~-"
    )
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
        _actor_trust(),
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
            f"/runs/{run_id}/universal/competency/status",
            params={"subject_id": SUBJECT_ID},
        )
        accepted = client.get(
            f"/runs/{run_id}/universal/competency/status",
            params={"subject_id": SUBJECT_ID},
            headers={"Authorization": f"Bearer {token}"},
        )
    assert rejected.status_code == 401
    assert accepted.status_code == 200, accepted.text


def _actor_environment(
    *,
    key: bytes | None = None,
    revoked_credentials: list[list[str]] | None = None,
) -> dict[str, Any]:
    selected_key = SIGNERS[0]["trust_key"] if key is None else key
    return {
        "version": "1.0.0",
        "audience": AUDIENCE,
        "environment_id": ENVIRONMENT_ID,
        "keys": [
            {
                "trust_root_id": signer["trust_root_id"],
                "issuer_id": signer["issuer_id"],
                "key_id": signer["key_id"],
                "key_hex": (
                    selected_key.hex()
                    if index == 0
                    else signer["trust_key"].hex()
                ),
            }
            for index, signer in enumerate(SIGNERS)
        ],
        "revoked_credentials": revoked_credentials or [],
        "revoked_keys": [],
    }


def _rubric_environment(
    *,
    digest: str = RUBRIC_HASH,
) -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "rubrics": [
            {
                "rubric_id": RUBRIC_ID,
                "rubric_version": RUBRIC_VERSION,
                "rubric_hash": digest,
            }
        ],
    }


def test_trust_environments_are_bounded_and_conflicts_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
        None,
    )
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_RUBRIC_TRUST",
        None,
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        "x" * (64 * 1024 + 1),
    )
    with pytest.raises(ValueError, match="byte limit"):
        competency_api.configured_competency_trust()

    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(_actor_environment()),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON",
        "x" * (64 * 1024 + 1),
    )
    with pytest.raises(ValueError, match="byte limit"):
        competency_api.configured_competency_trust()

    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
        _actor_trust(),
    )
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_RUBRIC_TRUST",
        _rubric_trust(),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(_actor_environment(key=FORGED_KEY)),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON",
        json.dumps(_rubric_environment()),
    )
    with pytest.raises(ValueError, match="actor trust conflict"):
        competency_api.configured_competency_trust()

    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(
            {
                "version": "1.0.0",
                "audience": None,
                "environment_id": None,
                "keys": [],
                "revoked_credentials": [
                    [ROOT_ID, ISSUER_ID, "revoked-only-credential"]
                ],
                "revoked_keys": [],
            }
        ),
    )
    with pytest.raises(ValueError, match="actor trust conflict"):
        competency_api.configured_competency_trust()

    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(_actor_environment()),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON",
        json.dumps(_rubric_environment(digest="b" * 64)),
    )
    with pytest.raises(ValueError, match="rubric trust conflict"):
        competency_api.configured_competency_trust()


def test_reload_preserves_actor_and_rubric_trust_for_conflict_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_ACTOR_TRUST",
        _actor_trust(),
    )
    monkeypatch.setattr(
        competency_api,
        "_UNIVERSAL_COMPETENCY_RUBRIC_TRUST",
        _rubric_trust(),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(_actor_environment(key=FORGED_KEY)),
    )
    monkeypatch.setenv(
        "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON",
        json.dumps(_rubric_environment(digest="b" * 64)),
    )
    reloaded = importlib.reload(competency_api)
    assert isinstance(
        reloaded._UNIVERSAL_COMPETENCY_ACTOR_TRUST,
        Mapping,
    )
    assert isinstance(
        reloaded._UNIVERSAL_COMPETENCY_RUBRIC_TRUST,
        Mapping,
    )
    with pytest.raises(ValueError, match="actor trust conflict"):
        reloaded.configured_competency_trust()

    monkeypatch.setenv(
        "LATTICE_COMPETENCY_ACTOR_TRUST_JSON",
        json.dumps(_actor_environment()),
    )
    with pytest.raises(ValueError, match="rubric trust conflict"):
        reloaded.configured_competency_trust()
