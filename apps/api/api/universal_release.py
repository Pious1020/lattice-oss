"""Production HTTP boundary for universal-project release authority.

The API accepts issuer-authenticated human receipts but never creates or signs
human authority.  ``ApprovalGateService`` remains the sole release authority;
the job index is only a recoverable public projection over its canonical
StateStore records.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Literal, Protocol

from agent_orchestrator.approval_gates import (
    ApprovalActorError,
    ApprovalGateError,
    ApprovalGateService,
    ApprovalIntegrityError,
    DuplicateApprovalDecisionError,
    ImmutableApprovalDecisionError,
    ReleaseAuthorizationReplayError,
    StaleApprovalDecisionError,
    VerifiedReleaseAuthorityAudit,
)
from design_state import (
    ApprovalDecision,
    FinalReleaseDecisionContext,
    ReleaseAuthorization,
    ReleaseAuthorizationWithdrawal,
    ReleaseDecisionBinding,
    StateStore,
    TechnicalReleaseBinding,
    UniversalProjectState,
    Version,
)
from design_state.engineering import RELEASE_AUTHORIZATION_ROLE_BY_GATE
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from api.jobs import JobStore, JobStoreError

MAX_UNIVERSAL_RELEASE_REQUEST_BYTES = 256 * 1024
_ACTOR_TRUST_ENV = "LATTICE_RELEASE_ACTOR_TRUST_JSON"
_ACTOR_TRUST_VERSION = "1.0.0"
_MAX_ACTOR_TRUST_BYTES = 64 * 1024
_MAX_ACTOR_KEYS = 128
_MAX_REVOCATIONS = 512
_MAX_IDENTITY_BYTES = 256


class _RestorePinnedUniversal(Protocol):
    def __call__(
        self,
        run: dict[str, Any],
    ) -> tuple[str, UniversalProjectState]: ...


class _EvaluatorTrustResolver(Protocol):
    def __call__(
        self,
        run_id: str,
        run: dict[str, Any],
        state_root: Path,
    ) -> Mapping[tuple[str, str], bytes]: ...


@dataclass(frozen=True)
class ActorTrustRegistry:
    """Bounded server-owned trust used to verify submitted issuer receipts."""

    audience: str | None
    environment_id: str | None
    keys: Mapping[tuple[str, str, str], bytes]
    revoked_credentials: frozenset[tuple[str, str, str]]
    revoked_keys: frozenset[tuple[str, str, str]]


# Tests and a process supervisor may inject trust directly before serving.  A
# module reload preserves that explicit process-owned registry.
_existing_actor_trust = globals().get("_UNIVERSAL_RELEASE_ACTOR_TRUST")
_UNIVERSAL_RELEASE_ACTOR_TRUST: ActorTrustRegistry | Mapping[str, Any] | None = (
    _existing_actor_trust
    if isinstance(_existing_actor_trust, Mapping)
    else {
        field_name: getattr(_existing_actor_trust, field_name)
        for field_name in (
            "audience",
            "environment_id",
            "keys",
            "revoked_credentials",
            "revoked_keys",
        )
    }
    if (
        _existing_actor_trust is not None
        and _existing_actor_trust.__class__.__module__ == __name__
        and _existing_actor_trust.__class__.__qualname__
        == "ActorTrustRegistry"
        and all(
            hasattr(_existing_actor_trust, field_name)
            for field_name in (
                "audience",
                "environment_id",
                "keys",
                "revoked_credentials",
                "revoked_keys",
            )
        )
    )
    else None
)


class ExpectedReleaseBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_generation: str = Field(pattern=r"^ver-[0-9]{4,}$")
    expected_revision_id: str = Field(min_length=1, max_length=256)
    expected_state_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApprovalDecisionRequest(ExpectedReleaseBaseline):
    decision: ApprovalDecision


class AuthorizeReleaseRequest(ExpectedReleaseBaseline):
    pass


class WithdrawReleaseRequest(ExpectedReleaseBaseline):
    withdrawal: ReleaseAuthorizationWithdrawal


class ReleaseBaselineResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    state_id: str
    generation: str
    revision_id: str
    state_hash: str
    reviewed_generation_state_hash: str


class AuditGenerationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generation: str
    parent_generation: str | None
    state_hash: str
    created_at: str


class ReleaseProjectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["reviewing", "authorized", "withdrawn"]
    authorization_id: str | None = None
    authorization_hash: str | None = None
    authorization_generation: str | None = None
    withdrawal_id: str | None = None
    withdrawal_hash: str | None = None
    withdrawal_generation: str | None = None
    in_sync: bool


class ReleaseGateStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["approved", "rejected", "missing"]
    satisfied: bool
    actor_authenticated: bool
    decision_id: str | None
    waiver_ids: tuple[str, ...]


class ReleaseWaiverStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str
    covered_checks: tuple[str, ...]
    decision_hash: str


class ReleaseDecisionStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generation_id: str
    state_hash: str
    required_gates: tuple[str, ...]
    gates: dict[str, ReleaseGateStatusResponse]
    waivers: tuple[ReleaseWaiverStatusResponse, ...]
    blocking_gates: tuple[str, ...]
    unauthenticated_gates: tuple[str, ...]
    all_required_decisions_approved: bool


class ReleaseStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline: ReleaseBaselineResponse
    decision_status: ReleaseDecisionStatusResponse
    authority_status: Literal["reviewing", "authorized", "withdrawn"]
    authorization: ReleaseAuthorization | None
    authorization_origin: AuditGenerationResponse | None
    withdrawal_origin: AuditGenerationResponse | None
    projection: ReleaseProjectionResponse


class ReleaseReviewResponse(ReleaseStatusResponse):
    decisions: tuple[ApprovalDecision, ...]


class FinalSigningContextResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline: ReleaseBaselineResponse
    signing_context: FinalReleaseDecisionContext


class ReleasePreflightResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    revision_id: str
    reviewed_generation_id: str
    reviewed_generation_state_hash: str
    verified_state_id: str
    verified_state_hash: str
    technical_release: TechnicalReleaseBinding
    required_decisions: tuple[ReleaseDecisionBinding, ...]
    can_authorize_release: Literal[True]


class ApprovalDecisionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline: ReleaseBaselineResponse
    decision: ApprovalDecision
    immutable_audit_generation: None = None
    durability: Literal["pending_immutable_authorization"]
    idempotent_replay: bool


class AuthorizationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline: ReleaseBaselineResponse
    authorization: ReleaseAuthorization
    immutable_audit_generation: AuditGenerationResponse
    idempotent_replay: bool


class WithdrawalResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline: ReleaseBaselineResponse
    withdrawal: ReleaseAuthorizationWithdrawal
    immutable_audit_generation: AuditGenerationResponse
    idempotent_replay: bool


def _bounded_identity(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or value != value.strip()
        or "\x00" in value
        or len(value.encode("utf-8")) > _MAX_IDENTITY_BYTES
    ):
        raise ValueError(f"{label} is invalid")
    return value


def _bounded_identity_tuple(
    value: object,
    *,
    label: str,
) -> tuple[str, str, str]:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError(f"{label} must contain three identity fields")
    return (
        _bounded_identity(value[0], label=label),
        _bounded_identity(value[1], label=label),
        _bounded_identity(value[2], label=label),
    )


def _normalize_actor_trust(
    raw: ActorTrustRegistry | Mapping[str, Any] | None,
) -> ActorTrustRegistry:
    if raw is None:
        return ActorTrustRegistry(
            audience=None,
            environment_id=None,
            keys={},
            revoked_credentials=frozenset(),
            revoked_keys=frozenset(),
        )
    if isinstance(raw, ActorTrustRegistry):
        raw_values: Mapping[str, Any] = {
            "audience": raw.audience,
            "environment_id": raw.environment_id,
            "keys": raw.keys,
            "revoked_credentials": raw.revoked_credentials,
            "revoked_keys": raw.revoked_keys,
        }
    else:
        raw_values = raw
    if set(raw_values) != {
        "audience",
        "environment_id",
        "keys",
        "revoked_credentials",
        "revoked_keys",
    }:
        raise ValueError("release actor trust registry has invalid fields")

    raw_keys = raw_values["keys"]
    if not isinstance(raw_keys, Mapping) or len(raw_keys) > _MAX_ACTOR_KEYS:
        raise ValueError("release actor trust registry has invalid keys")
    keys: dict[tuple[str, str, str], bytes] = {}
    for raw_identity, raw_key in raw_keys.items():
        identity = _bounded_identity_tuple(
            raw_identity,
            label="release actor key identity",
        )
        if identity in keys:
            raise ValueError("release actor trust registry has duplicate keys")
        if not isinstance(raw_key, bytes) or len(raw_key) != 32:
            raise ValueError("release actor trust keys must be exactly 32 bytes")
        keys[identity] = bytes(raw_key)

    def normalize_revocations(
        value: object,
        *,
        label: str,
    ) -> frozenset[tuple[str, str, str]]:
        if (
            not isinstance(value, (tuple, list, set, frozenset))
            or len(value) > _MAX_REVOCATIONS
        ):
            raise ValueError(f"{label} is invalid")
        normalized = [
            _bounded_identity_tuple(item, label=label)
            for item in value
        ]
        if len(normalized) != len(set(normalized)):
            raise ValueError(f"{label} has duplicates")
        return frozenset(normalized)

    audience = raw_values["audience"]
    environment_id = raw_values["environment_id"]
    if keys:
        audience = _bounded_identity(
            audience,
            label="release actor trust audience",
        )
        environment_id = _bounded_identity(
            environment_id,
            label="release actor trust environment",
        )
    elif audience is not None or environment_id is not None:
        raise ValueError(
            "release actor trust audience and environment require configured keys"
        )
    return ActorTrustRegistry(
        audience=audience,
        environment_id=environment_id,
        keys=keys,
        revoked_credentials=normalize_revocations(
            raw_values["revoked_credentials"],
            label="release actor credential revocations",
        ),
        revoked_keys=normalize_revocations(
            raw_values["revoked_keys"],
            label="release actor key revocations",
        ),
    )


def _decode_actor_trust_environment(raw: str) -> ActorTrustRegistry:
    payload = raw.encode("utf-8")
    if not payload or len(payload) > _MAX_ACTOR_TRUST_BYTES:
        raise ValueError("release actor trust environment exceeds its byte limit")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("release actor trust environment is invalid JSON") from exc
    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "audience",
            "environment_id",
            "keys",
            "revoked_credentials",
            "revoked_keys",
            "version",
        }
        or value.get("version") != _ACTOR_TRUST_VERSION
        or not isinstance(value.get("keys"), list)
    ):
        raise ValueError("release actor trust environment has an invalid contract")

    keys: dict[tuple[str, str, str], bytes] = {}
    for record in value["keys"]:
        if (
            not isinstance(record, dict)
            or set(record)
            != {
                "issuer_id",
                "key_hex",
                "key_id",
                "trust_root_id",
            }
        ):
            raise ValueError("release actor trust key record is invalid")
        identity = _bounded_identity_tuple(
            (
                record.get("trust_root_id"),
                record.get("issuer_id"),
                record.get("key_id"),
            ),
            label="release actor key identity",
        )
        key_hex = record.get("key_hex")
        if (
            not isinstance(key_hex, str)
            or len(key_hex) != 64
            or any(character not in "0123456789abcdef" for character in key_hex)
            or identity in keys
        ):
            raise ValueError("release actor trust key record is invalid")
        keys[identity] = bytes.fromhex(key_hex)

    def environment_revocations(
        field_name: str,
    ) -> list[tuple[str, str, str]]:
        records = value[field_name]
        if not isinstance(records, list):
            raise ValueError("release actor trust revocations are invalid")
        return [
            _bounded_identity_tuple(
                record,
                label=f"release actor {field_name}",
            )
            for record in records
        ]

    return _normalize_actor_trust(
        {
            "audience": value["audience"],
            "environment_id": value["environment_id"],
            "keys": keys,
            "revoked_credentials": environment_revocations(
                "revoked_credentials"
            ),
            "revoked_keys": environment_revocations("revoked_keys"),
        }
    )


def _actor_trust_fingerprint(registry: ActorTrustRegistry) -> bytes:
    return json.dumps(
        {
            "audience": registry.audience,
            "environment_id": registry.environment_id,
            "keys": [
                [*identity, hashlib.sha256(key).hexdigest()]
                for identity, key in sorted(registry.keys.items())
            ],
            "revoked_credentials": [
                list(identity)
                for identity in sorted(registry.revoked_credentials)
            ],
            "revoked_keys": [
                list(identity)
                for identity in sorted(registry.revoked_keys)
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def configured_actor_trust() -> ActorTrustRegistry:
    """Resolve one non-conflicting in-process or environment registry."""

    import os

    injected = _normalize_actor_trust(_UNIVERSAL_RELEASE_ACTOR_TRUST)
    raw_environment = os.environ.get(_ACTOR_TRUST_ENV)
    environment = (
        _decode_actor_trust_environment(raw_environment)
        if raw_environment is not None
        else _normalize_actor_trust(None)
    )
    injected_configured = bool(
        injected.keys
        or injected.revoked_credentials
        or injected.revoked_keys
    )
    environment_configured = bool(
        environment.keys
        or environment.revoked_credentials
        or environment.revoked_keys
    )
    if (
        injected_configured
        and environment_configured
        and not hmac.compare_digest(
            _actor_trust_fingerprint(injected),
            _actor_trust_fingerprint(environment),
        )
    ):
        raise ValueError(
            "in-process and environment release actor trust registries conflict"
        )
    return injected if injected_configured else environment


def _safe_release_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ApprovalActorError):
        return HTTPException(
            403,
            {
                "code": "release_actor_rejected",
                "message": "issuer-authenticated release authority was rejected",
            },
        )
    if isinstance(
        exc,
        (
            StaleApprovalDecisionError,
            ImmutableApprovalDecisionError,
            DuplicateApprovalDecisionError,
            ReleaseAuthorizationReplayError,
        ),
    ):
        return HTTPException(
            409,
            {
                "code": "release_conflict",
                "message": "release authority conflicts with canonical state",
            },
        )
    if isinstance(exc, ApprovalIntegrityError):
        return HTTPException(
            409,
            {
                "code": "release_audit_invalid",
                "message": "release authority audit failed closed",
            },
        )
    if isinstance(exc, ApprovalGateError):
        return HTTPException(
            409,
            {
                "code": "release_blocked",
                "message": "release authority prerequisites are not satisfied",
            },
        )
    if isinstance(exc, (JobStoreError, OSError)):
        return HTTPException(
            503,
            {
                "code": "release_storage_unavailable",
                "message": "release authority could not be durably projected",
            },
        )
    return HTTPException(
        503,
        {
            "code": "release_trust_unavailable",
            "message": "release authority trust configuration is unavailable",
        },
    )


def _audit_generation(version: Version | None) -> AuditGenerationResponse | None:
    if version is None:
        return None
    return AuditGenerationResponse(
        generation=version.id,
        parent_generation=version.parent,
        state_hash=version.state_hash.removeprefix("sha256:").lower(),
        created_at=version.created_at,
    )


def create_universal_release_router(
    *,
    require_finished_run: Callable[[str], dict[str, Any]],
    restore_pinned_universal: _RestorePinnedUniversal,
    job_store: Callable[[], JobStore],
    evaluator_trust: _EvaluatorTrustResolver,
    mutation_guard: RLock,
) -> APIRouter:
    """Build routes while keeping the API module's runtime dependencies live."""

    router = APIRouter()

    def load_context(
        run_id: str,
        expected: ExpectedReleaseBaseline | None = None,
    ) -> tuple[
        dict[str, Any],
        StateStore,
        UniversalProjectState,
        ReleaseBaselineResponse,
    ]:
        run = require_finished_run(run_id)
        generation, candidate = restore_pinned_universal(run)
        run_dir = run.get("run_dir")
        if (
            not isinstance(run_dir, str)
            or not run_dir
            or "\x00" in run_dir
            or not Path(run_dir).is_absolute()
        ):
            raise HTTPException(409, "universal release state is unavailable")
        store = StateStore(Path(run_dir) / "state")
        manifest = store.generation_manifest(generation)
        generation_state_hash = (
            manifest.get("state_hash")
            if isinstance(manifest, dict)
            else None
        )
        if isinstance(generation_state_hash, str):
            generation_state_hash = generation_state_hash.removeprefix(
                "sha256:"
            ).lower()
        if (
            not isinstance(generation_state_hash, str)
            or len(generation_state_hash) != 64
            or any(
                character not in "0123456789abcdef"
                for character in generation_state_hash
            )
        ):
            raise HTTPException(
                409,
                "universal release generation manifest is invalid",
            )
        baseline = ReleaseBaselineResponse(
            project_id=candidate.spec.project_id,
            state_id=candidate.id,
            generation=generation,
            revision_id=candidate.spec.revision_id,
            state_hash=candidate.state_hash,
            reviewed_generation_state_hash=generation_state_hash,
        )
        if expected is not None and (
            expected.expected_generation != baseline.generation
            or expected.expected_revision_id != baseline.revision_id
            or expected.expected_state_hash != baseline.state_hash
        ):
            raise HTTPException(
                409,
                {
                    "code": "stale_release_baseline",
                    "message": (
                        "release request does not bind the current pinned "
                        "generation, revision, and state hash"
                    ),
                },
            )
        return (
            run,
            store,
            candidate,
            baseline,
        )

    def service_for(
        run_id: str,
        run: dict[str, Any],
        store: StateStore,
        *,
        require_actor_trust: bool,
    ) -> ApprovalGateService:
        trust = configured_actor_trust()
        if require_actor_trust and not trust.keys:
            raise ValueError("release actor trust is not configured")
        evaluator_keys = evaluator_trust(
            run_id,
            run,
            store.root,
        )
        return ApprovalGateService(
            store,
            trusted_actor_keys=trust.keys,
            revoked_actor_credentials=trust.revoked_credentials,
            revoked_actor_keys=trust.revoked_keys,
            actor_audience=trust.audience,
            actor_environment_id=trust.environment_id,
            trusted_evaluator_keys=evaluator_keys,
        )

    def projection(
        run: dict[str, Any],
        *,
        authority_status: Literal["reviewing", "authorized", "withdrawn"],
        authorization: ReleaseAuthorization | None,
        authorization_audit: AuditGenerationResponse | None,
        withdrawal: ReleaseAuthorizationWithdrawal | None,
        withdrawal_audit: AuditGenerationResponse | None,
    ) -> ReleaseProjectionResponse:
        def optional_text(field_name: str) -> str | None:
            value = run.get(field_name)
            return value if isinstance(value, str) else None

        raw_status = run.get("universal_release_status")
        status: Literal["reviewing", "authorized", "withdrawn"] = (
            raw_status
            if raw_status in {"reviewing", "authorized", "withdrawn"}
            else "reviewing"
        )
        authorization_id = optional_text(
            "universal_release_authorization_id"
        )
        authorization_hash = optional_text(
            "universal_release_authorization_hash"
        )
        authorization_generation = optional_text(
            "universal_release_audit_generation"
        )
        withdrawal_id = optional_text("universal_release_withdrawal_id")
        withdrawal_hash = optional_text("universal_release_withdrawal_hash")
        withdrawal_generation = optional_text(
            "universal_release_withdrawal_generation"
        )
        expected_authorization = (
            (
                authorization.id,
                authorization.authorization_hash,
                authorization_audit.generation,
            )
            if authorization is not None
            and authorization_audit is not None
            else (None, None, None)
        )
        expected_withdrawal = (
            (
                withdrawal.id,
                withdrawal.withdrawal_hash,
                withdrawal_audit.generation,
            )
            if withdrawal is not None and withdrawal_audit is not None
            else (None, None, None)
        )
        in_sync = (
            status == authority_status
            and (
                authorization_id,
                authorization_hash,
                authorization_generation,
            )
            == expected_authorization
            and (
                withdrawal_id,
                withdrawal_hash,
                withdrawal_generation,
            )
            == expected_withdrawal
        )
        return ReleaseProjectionResponse(
            status=status,
            authorization_id=authorization_id,
            authorization_hash=authorization_hash,
            authorization_generation=authorization_generation,
            withdrawal_id=withdrawal_id,
            withdrawal_hash=withdrawal_hash,
            withdrawal_generation=withdrawal_generation,
            in_sync=in_sync,
        )

    def canonical_projection_fields(
        audit: VerifiedReleaseAuthorityAudit,
        *,
        baseline: ReleaseBaselineResponse,
    ) -> dict[str, Any]:
        authorization_audit = _audit_generation(
            audit.authorization_version
        )
        withdrawal_audit = _audit_generation(audit.withdrawal_version)
        if audit.authorization is None:
            if any(
                value is not None
                for value in (
                    audit.authorization_generation_id,
                    audit.authorization_version,
                    audit.withdrawal,
                    audit.withdrawal_generation_id,
                    audit.withdrawal_version,
                )
            ):
                raise ApprovalIntegrityError(
                    "release authority audit has inconsistent empty provenance"
                )
            status: Literal["reviewing", "authorized", "withdrawn"] = (
                "reviewing"
            )
            authority_generation = baseline.generation
        else:
            if (
                authorization_audit is None
                or audit.authorization_generation_id
                != authorization_audit.generation
            ):
                raise ApprovalIntegrityError(
                    "release authorization lacks exact origin provenance"
                )
            if audit.withdrawal is None:
                if (
                    audit.withdrawal_generation_id is not None
                    or audit.withdrawal_version is not None
                ):
                    raise ApprovalIntegrityError(
                        "release authority audit has inconsistent withdrawal "
                        "provenance"
                    )
                status = "authorized"
                authority_generation = authorization_audit.generation
            else:
                if (
                    withdrawal_audit is None
                    or audit.withdrawal_generation_id
                    != withdrawal_audit.generation
                ):
                    raise ApprovalIntegrityError(
                        "release withdrawal lacks exact origin provenance"
                    )
                status = "withdrawn"
                authority_generation = withdrawal_audit.generation
        authorization = audit.authorization
        withdrawal = audit.withdrawal
        return {
            "universal_release_status": status,
            "universal_release_authorization_id": (
                authorization.id if authorization is not None else None
            ),
            "universal_release_authorization_hash": (
                authorization.authorization_hash
                if authorization is not None
                else None
            ),
            "universal_release_audit_generation": (
                authorization_audit.generation
                if authorization_audit is not None
                else None
            ),
            "universal_release_withdrawal_id": (
                withdrawal.id if withdrawal is not None else None
            ),
            "universal_release_withdrawal_hash": (
                withdrawal.withdrawal_hash
                if withdrawal is not None
                else None
            ),
            "universal_release_withdrawal_generation": (
                withdrawal_audit.generation
                if withdrawal_audit is not None
                else None
            ),
            "universal_release_projection_authority_generation": (
                authority_generation
            ),
        }

    def reconcile_release_projection(
        run_id: str,
        *,
        baseline: ReleaseBaselineResponse,
        service: ApprovalGateService,
        candidate: UniversalProjectState,
    ) -> tuple[dict[str, Any], VerifiedReleaseAuthorityAudit]:
        baseline_fields = {
            "universal_generation": baseline.generation,
            "universal_revision_id": baseline.revision_id,
            "universal_state_hash": baseline.state_hash,
        }
        marker = "universal_release_projection_authority_generation"
        for _attempt in range(8):
            current = job_store().get(run_id)
            if current is None:
                raise JobStoreError("release projection run disappeared")
            if any(
                current.get(field_name) != expected_value
                for field_name, expected_value in baseline_fields.items()
            ):
                raise StaleApprovalDecisionError(
                    "release projection baseline changed before publication"
                )
            audit = service.verified_release_authority_audit(
                generation_id=baseline.generation,
                candidate_state=candidate,
            )
            fields = canonical_projection_fields(
                audit,
                baseline=baseline,
            )
            if not job_store().admin_update_if(
                run_id,
                reason="reconcile canonical release authority projection",
                expected={
                    **baseline_fields,
                    marker: current.get(marker),
                },
                **fields,
            ):
                continue
            stable_audit = service.verified_release_authority_audit(
                generation_id=baseline.generation,
                candidate_state=candidate,
            )
            stable_fields = canonical_projection_fields(
                stable_audit,
                baseline=baseline,
            )
            if stable_fields[marker] != fields[marker]:
                continue
            published = job_store().get(run_id)
            if published is not None and all(
                published.get(field_name) == expected_value
                for field_name, expected_value in stable_fields.items()
            ):
                return published, stable_audit
        raise JobStoreError(
            "release projection did not converge to immutable authority"
        )

    def publish_decision_projection(
        run_id: str,
        *,
        baseline: ReleaseBaselineResponse,
        fields: dict[str, Any],
    ) -> None:
        if not job_store().admin_update_if(
            run_id,
            reason="publish advisory release decision projection",
            expected={
                "universal_generation": baseline.generation,
                "universal_revision_id": baseline.revision_id,
                "universal_state_hash": baseline.state_hash,
            },
            **fields,
        ):
            raise StaleApprovalDecisionError(
                "release decision projection baseline changed before publication"
            )

    def status_response(
        run_id: str,
        *,
        include_decisions: bool,
    ) -> ReleaseStatusResponse | ReleaseReviewResponse:
        try:
            run, store, candidate, baseline = load_context(run_id)
            service = service_for(
                run_id,
                run,
                store,
                require_actor_trust=False,
            )
            decision_status = service.release_status(
                generation_id=baseline.generation,
                state_hash=baseline.reviewed_generation_state_hash,
            )
            run, audit = reconcile_release_projection(
                run_id,
                baseline=baseline,
                service=service,
                candidate=candidate,
            )
            authorization_audit = _audit_generation(
                audit.authorization_version
            )
            withdrawal_audit = _audit_generation(
                audit.withdrawal_version
            )
            authority_status: Literal[
                "reviewing",
                "authorized",
                "withdrawn",
            ] = (
                "withdrawn"
                if audit.withdrawal is not None
                else "authorized"
                if audit.authorization is not None
                else "reviewing"
            )
            authorization = (
                audit.authorization
                if audit.withdrawal is None
                else None
            )
            if (
                authority_status == "authorized"
                and authorization is None
            ) or (
                authority_status == "withdrawn"
                and (
                    audit.authorization is None
                    or audit.withdrawal is None
                )
            ):
                raise ApprovalIntegrityError(
                    "release audit status is internally inconsistent"
                )
            common = {
                "baseline": baseline,
                "decision_status": decision_status,
                "authority_status": authority_status,
                "authorization": authorization,
                "authorization_origin": authorization_audit,
                "withdrawal_origin": withdrawal_audit,
                "projection": projection(
                    run,
                    authority_status=authority_status,
                    authorization=audit.authorization,
                    authorization_audit=authorization_audit,
                    withdrawal=audit.withdrawal,
                    withdrawal_audit=withdrawal_audit,
                ),
            }
            if include_decisions:
                return ReleaseReviewResponse(
                    **common,
                    decisions=tuple(
                        service.effective_decisions(
                            generation_id=baseline.generation,
                            state_hash=(
                                baseline.reviewed_generation_state_hash
                            ),
                            include_superseded=True,
                        )
                    ),
                )
            return ReleaseStatusResponse(**common)
        except HTTPException:
            raise
        except Exception as exc:
            raise _safe_release_error(exc) from exc

    @router.get(
        "/runs/{run_id}/universal/release/status",
        response_model=ReleaseStatusResponse,
    )
    def release_status(run_id: str) -> ReleaseStatusResponse:
        response = status_response(run_id, include_decisions=False)
        assert isinstance(response, ReleaseStatusResponse)
        return response

    @router.get(
        "/runs/{run_id}/universal/release/review",
        response_model=ReleaseReviewResponse,
    )
    def release_review(run_id: str) -> ReleaseReviewResponse:
        response = status_response(run_id, include_decisions=True)
        assert isinstance(response, ReleaseReviewResponse)
        return response

    @router.get(
        "/runs/{run_id}/universal/release/final-signing-context",
        response_model=FinalSigningContextResponse,
    )
    def final_signing_context(run_id: str) -> FinalSigningContextResponse:
        try:
            run, store, candidate, baseline = load_context(run_id)
            context = service_for(
                run_id,
                run,
                store,
                require_actor_trust=True,
            ).final_release_decision_context(
                generation_id=baseline.generation,
                candidate_state=candidate,
            )
            return FinalSigningContextResponse(
                baseline=baseline,
                signing_context=context,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _safe_release_error(exc) from exc

    @router.get(
        "/runs/{run_id}/universal/release/preflight",
        response_model=ReleasePreflightResponse,
    )
    def release_preflight(run_id: str) -> ReleasePreflightResponse:
        try:
            run, store, candidate, baseline = load_context(run_id)
            result = service_for(
                run_id,
                run,
                store,
                require_actor_trust=True,
            ).release_authorization_preflight(
                generation_id=baseline.generation,
                candidate_state=candidate,
            )
            return ReleasePreflightResponse.model_validate(result)
        except HTTPException:
            raise
        except Exception as exc:
            raise _safe_release_error(exc) from exc

    @router.post(
        "/runs/{run_id}/universal/release/decision",
        response_model=ApprovalDecisionResponse,
    )
    def submit_approval_decision(
        run_id: str,
        body: ApprovalDecisionRequest,
    ) -> ApprovalDecisionResponse:
        with mutation_guard:
            try:
                run, store, candidate, baseline = load_context(run_id, body)
                receipt = body.decision
                if receipt.actor_attestation is None:
                    raise ApprovalActorError(
                        "release decisions require issuer authentication"
                    )
                required_role = RELEASE_AUTHORIZATION_ROLE_BY_GATE.get(
                    receipt.gate
                )
                if required_role is None:
                    raise ApprovalGateError(
                        "release authority accepts only required release gates"
                    )
                required_scopes = {
                    f"project:{candidate.spec.project_id}",
                    f"approval-gate:{receipt.gate}",
                }
                if (
                    required_role not in receipt.actor_attestation.roles
                    or not required_scopes.issubset(
                        receipt.actor_attestation.authorized_scopes
                    )
                ):
                    raise ApprovalActorError(
                        "release decision has the wrong authority role or scope"
                    )
                preexisting = (
                    store.load(receipt.id)
                    if store.exists(receipt.id)
                    else None
                )
                service = service_for(
                    run_id,
                    run,
                    store,
                    require_actor_trust=True,
                )
                recorded = service.record_decision(
                    receipt,
                    generation_id=baseline.generation,
                    state_hash=baseline.reviewed_generation_state_hash,
                )
                publish_decision_projection(
                    run_id,
                    baseline=baseline,
                    fields={
                        "universal_release_last_decision_id": recorded.id,
                        "universal_release_last_decision_hash": (
                            recorded.decision_hash
                        ),
                        "universal_release_last_decision_gate": recorded.gate,
                    },
                )
                return ApprovalDecisionResponse(
                    baseline=baseline,
                    decision=recorded,
                    durability="pending_immutable_authorization",
                    idempotent_replay=preexisting == recorded,
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_release_error(exc) from exc

    @router.post(
        "/runs/{run_id}/universal/release/authorize",
        response_model=AuthorizationResponse,
    )
    def authorize_release(
        run_id: str,
        body: AuthorizeReleaseRequest,
    ) -> AuthorizationResponse:
        with mutation_guard:
            try:
                run, store, candidate, baseline = load_context(run_id, body)
                generations_before = frozenset(store.generations())
                service = service_for(
                    run_id,
                    run,
                    store,
                    require_actor_trust=True,
                )
                authorization = service.authorize_release(
                    generation_id=baseline.generation,
                    candidate_state=candidate,
                )
                _published, authority_audit = (
                    reconcile_release_projection(
                        run_id,
                        baseline=baseline,
                        service=service,
                        candidate=candidate,
                    )
                )
                audit = _audit_generation(
                    authority_audit.authorization_version
                )
                if (
                    authority_audit.authorization != authorization
                    or audit is None
                ):
                    raise ApprovalIntegrityError(
                        "authorized release lacks its exact immutable audit"
                    )
                return AuthorizationResponse(
                    baseline=baseline,
                    authorization=authorization,
                    immutable_audit_generation=audit,
                    idempotent_replay=audit.generation in generations_before,
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_release_error(exc) from exc

    @router.post(
        "/runs/{run_id}/universal/release/withdraw",
        response_model=WithdrawalResponse,
    )
    def withdraw_release(
        run_id: str,
        body: WithdrawReleaseRequest,
    ) -> WithdrawalResponse:
        with mutation_guard:
            try:
                run, store, candidate, baseline = load_context(run_id, body)
                if body.withdrawal.actor_attestation is None:
                    raise ApprovalActorError(
                        "release withdrawal requires issuer authentication"
                    )
                generations_before = frozenset(store.generations())
                service = service_for(
                    run_id,
                    run,
                    store,
                    require_actor_trust=True,
                )
                withdrawal = service.withdraw_release(body.withdrawal)
                _published, authority_audit = (
                    reconcile_release_projection(
                        run_id,
                        baseline=baseline,
                        service=service,
                        candidate=candidate,
                    )
                )
                audit = _audit_generation(
                    authority_audit.withdrawal_version
                )
                if (
                    authority_audit.withdrawal != withdrawal
                    or audit is None
                ):
                    raise ApprovalIntegrityError(
                        "release withdrawal lacks its exact immutable audit"
                    )
                return WithdrawalResponse(
                    baseline=baseline,
                    withdrawal=withdrawal,
                    immutable_audit_generation=audit,
                    idempotent_replay=audit.generation in generations_before,
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_release_error(exc) from exc

    return router
