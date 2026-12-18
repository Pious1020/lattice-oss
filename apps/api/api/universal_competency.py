"""HTTP boundary for immutable, independently verified competency awards."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Annotated, Any, Literal, Protocol

from agent_orchestrator import (
    CompetencyAwardError,
    CompetencyAwardIntegrityError,
    CompetencyAwardReplayError,
    CompetencyAwardService,
    ImmutableCompetencyAwardError,
    StaleCompetencyAwardError,
    VerifiedCompetencyAwardAudit,
)
from agent_orchestrator.approval_gates import ApprovalActorError
from design_state import (
    CompetencyAward,
    CompetencyAwardWithdrawal,
    StateStore,
    UniversalProjectState,
    Version,
)
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from api.jobs import JobStore, JobStoreError

MAX_UNIVERSAL_COMPETENCY_REQUEST_BYTES = 256 * 1024
_ACTOR_TRUST_ENV = "LATTICE_COMPETENCY_ACTOR_TRUST_JSON"
_RUBRIC_TRUST_ENV = "LATTICE_COMPETENCY_RUBRIC_TRUST_JSON"
_TRUST_VERSION = "1.0.0"
_MAX_TRUST_BYTES = 64 * 1024
_MAX_ACTOR_KEYS = 128
_MAX_RUBRICS = 128
_MAX_REVOCATIONS = 512
_MAX_IDENTITY_BYTES = 256
_MAX_REQUEST_ITEMS = 256
_MAX_DISCOVERED_SUBJECTS = 256
_PROJECTION_RETRIES = 8
_PROJECTION_VERSION = 1


class _RestorePinnedUniversal(Protocol):
    def __call__(
        self,
        run: dict[str, Any],
    ) -> tuple[str, UniversalProjectState]: ...


@dataclass(frozen=True)
class CompetencyActorTrustRegistry:
    audience: str | None
    environment_id: str | None
    keys: Mapping[tuple[str, str, str], bytes]
    revoked_credentials: frozenset[tuple[str, str, str]]
    revoked_keys: frozenset[tuple[str, str, str]]


@dataclass(frozen=True)
class CompetencyRubricTrustRegistry:
    rubrics: Mapping[tuple[str, str], str]


def _reload_instance_fields(
    value: object,
    *,
    class_name: str,
    fields: frozenset[str],
) -> dict[str, Any] | None:
    value_type = type(value)
    if (
        value_type.__module__ != __name__
        or value_type.__qualname__ != class_name
        or not hasattr(value, "__dict__")
    ):
        return None
    attributes = vars(value)
    if set(attributes) != fields:
        return None
    return {
        field_name: attributes[field_name]
        for field_name in sorted(fields)
    }


_existing_actor_trust = globals().get("_UNIVERSAL_COMPETENCY_ACTOR_TRUST")
_reloaded_actor_trust = _reload_instance_fields(
    _existing_actor_trust,
    class_name="CompetencyActorTrustRegistry",
    fields=frozenset(
        {
            "audience",
            "environment_id",
            "keys",
            "revoked_credentials",
            "revoked_keys",
        }
    ),
)
_UNIVERSAL_COMPETENCY_ACTOR_TRUST: (
    CompetencyActorTrustRegistry | Mapping[str, Any] | None
) = (
    _existing_actor_trust
    if isinstance(
        _existing_actor_trust,
        (CompetencyActorTrustRegistry, Mapping),
    )
    else _reloaded_actor_trust
    if _reloaded_actor_trust is not None
    else None
)
_existing_rubric_trust = globals().get(
    "_UNIVERSAL_COMPETENCY_RUBRIC_TRUST"
)
_reloaded_rubric_trust = _reload_instance_fields(
    _existing_rubric_trust,
    class_name="CompetencyRubricTrustRegistry",
    fields=frozenset({"rubrics"}),
)
_UNIVERSAL_COMPETENCY_RUBRIC_TRUST: (
    CompetencyRubricTrustRegistry | Mapping[Any, Any] | None
) = (
    _existing_rubric_trust
    if isinstance(
        _existing_rubric_trust,
        (CompetencyRubricTrustRegistry, Mapping),
    )
    else (
        _reloaded_rubric_trust["rubrics"]
        if _reloaded_rubric_trust is not None
        else None
    )
)


class ExpectedCompetencyBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_generation: str = Field(pattern=r"^ver-[0-9]{4,}$")
    expected_revision_id: str = Field(min_length=1, max_length=256)
    expected_state_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class AssessorIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trust_root_id: str = Field(min_length=1, max_length=256)
    issuer_id: str = Field(min_length=1, max_length=256)
    key_id: str = Field(min_length=1, max_length=256)
    subject_id: str = Field(min_length=1, max_length=256)
    organization_id: str = Field(min_length=1, max_length=256)
    credential_id: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def canonical_identity(self) -> AssessorIdentity:
        if any(
            value != value.strip() or "\x00" in value
            for value in (
                self.trust_root_id,
                self.issuer_id,
                self.key_id,
                self.subject_id,
                self.organization_id,
                self.credential_id,
            )
        ):
            raise ValueError("assessor identity must be canonical")
        return self


class CompetencyPreflightRequest(ExpectedCompetencyBaseline):
    subject_id: str = Field(min_length=1, max_length=256)
    competency_id: str = Field(min_length=1, max_length=256)
    level: Literal[3, 4]
    configuration_ids: tuple[str, ...] = Field(min_length=1)
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    independent_evidence_ids: tuple[str, ...] = Field(min_length=1)
    rubric_id: str = Field(min_length=1, max_length=256)
    rubric_version: str = Field(min_length=1, max_length=128)
    rubric_hash: str = Field(pattern=r"^(?:sha256:)?[0-9a-f]{64}$")
    corpus_id: str = Field(min_length=1, max_length=256)
    corpus_version: str = Field(min_length=1, max_length=128)
    review_evidence_ids: tuple[str, ...] = ()
    method_evidence_ids: tuple[str, ...] = ()
    planted_defect_evidence_ids: tuple[str, ...] = ()
    teaching_evidence_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = Field(min_length=1)
    awarded_at: str = Field(min_length=1, max_length=128)
    assessor_identities: tuple[AssessorIdentity, ...] = Field(
        min_length=1,
        max_length=8,
    )

    @model_validator(mode="after")
    def bounded_canonical_request(self) -> CompetencyPreflightRequest:
        scalar_values = (
            self.subject_id,
            self.competency_id,
            self.rubric_id,
            self.rubric_version,
            self.corpus_id,
            self.corpus_version,
            self.awarded_at,
        )
        if any(
            value != value.strip() or "\x00" in value
            for value in scalar_values
        ):
            raise ValueError("competency preflight identity must be canonical")
        collections = (
            self.configuration_ids,
            self.evidence_ids,
            self.independent_evidence_ids,
            self.review_evidence_ids,
            self.method_evidence_ids,
            self.planted_defect_evidence_ids,
            self.teaching_evidence_ids,
            self.limitations,
        )
        if any(len(values) > _MAX_REQUEST_ITEMS for values in collections):
            raise ValueError("competency preflight collection is too large")
        if any(
            any(
                not value
                or value != value.strip()
                or "\x00" in value
                or len(value.encode("utf-8")) > 1024
                for value in values
            )
            for values in collections
        ):
            raise ValueError("competency preflight collection is invalid")
        return self


class PublishCompetencyAwardRequest(ExpectedCompetencyBaseline):
    award: CompetencyAward


class WithdrawCompetencyAwardRequest(ExpectedCompetencyBaseline):
    withdrawal: CompetencyAwardWithdrawal


class CompetencyBaselineResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    state_id: str
    generation: str
    revision_id: str
    state_hash: str
    reviewed_generation_state_hash: str


class CompetencyAuthorityOriginResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generation: str
    parent_generation: str | None
    state_hash: str
    changed_entity_ids: tuple[str, ...]
    created_at: str


class ActiveCompetencyAwardResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    award: CompetencyAward
    immutable_origin: CompetencyAuthorityOriginResponse


class CompetencyAwardHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    award: CompetencyAward
    award_origin: CompetencyAuthorityOriginResponse
    withdrawal: CompetencyAwardWithdrawal | None
    withdrawal_origin: CompetencyAuthorityOriginResponse | None
    active: bool


class AdvisoryCompetencyStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assessment_levels: dict[str, int]
    gap_count: int
    authority: Literal["advisory_engineering_program"]


class VerifiedCompetencyStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    levels: dict[str, int]
    gap_count: int
    active_awards: tuple[ActiveCompetencyAwardResponse, ...]
    award_history: tuple[CompetencyAwardHistoryResponse, ...]
    authority: Literal["CompetencyAwardService"]
    trust_policy_hash: str


class CompetencyProjectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_id: str | None
    advisory_gap_count: int
    verified_gap_count: int
    authority_generation: str | None
    authority_state_hash: str | None
    in_sync: bool


class CompetencySubjectStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_id: str
    advisory: AdvisoryCompetencyStatusResponse
    verified: VerifiedCompetencyStatusResponse
    projection: CompetencyProjectionResponse


class CompetencyStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_version: Literal[1]
    run_id: str
    baseline: CompetencyBaselineResponse
    requested_subject_id: str | None
    available_subject_ids: tuple[str, ...]
    subjects_truncated: bool
    subjects: tuple[CompetencySubjectStatusResponse, ...]


class CompetencyPreflightResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_version: Literal[1]
    run_id: str
    baseline: CompetencyBaselineResponse
    award: dict[str, Any]
    authentication_payload_hash: str
    required_scopes: tuple[str, ...]
    assessor_identities: tuple[AssessorIdentity, ...]
    trust_policy_hash: str


class CompetencyAwardMutationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_version: Literal[1]
    run_id: str
    baseline: CompetencyBaselineResponse
    award: CompetencyAward
    immutable_origin: CompetencyAuthorityOriginResponse
    idempotent_replay: bool
    projection: CompetencyProjectionResponse


class CompetencyWithdrawalMutationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_version: Literal[1]
    run_id: str
    baseline: CompetencyBaselineResponse
    withdrawal: CompetencyAwardWithdrawal
    immutable_origin: CompetencyAuthorityOriginResponse
    idempotent_replay: bool
    projection: CompetencyProjectionResponse


@dataclass(frozen=True)
class _CompetencySnapshot:
    audits: tuple[VerifiedCompetencyAwardAudit, ...]
    active: tuple[VerifiedCompetencyAwardAudit, ...]
    advisory_levels: Mapping[str, int]
    advisory_gap_count: int
    verified_levels: Mapping[str, int]
    verified_gap_count: int
    authority_generation: str | None
    authority_state_hash: str | None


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


def _identity_tuple(
    value: object,
    *,
    size: int,
    label: str,
) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or len(value) != size:
        raise ValueError(f"{label} is invalid")
    return tuple(
        _bounded_identity(item, label=label)
        for item in value
    )


def _normalize_actor_trust(
    raw: CompetencyActorTrustRegistry | Mapping[str, Any] | None,
) -> CompetencyActorTrustRegistry:
    if raw is None:
        return CompetencyActorTrustRegistry(
            audience=None,
            environment_id=None,
            keys={},
            revoked_credentials=frozenset(),
            revoked_keys=frozenset(),
        )
    values: Mapping[str, Any] = (
        {
            "audience": raw.audience,
            "environment_id": raw.environment_id,
            "keys": raw.keys,
            "revoked_credentials": raw.revoked_credentials,
            "revoked_keys": raw.revoked_keys,
        }
        if isinstance(raw, CompetencyActorTrustRegistry)
        else raw
    )
    if set(values) != {
        "audience",
        "environment_id",
        "keys",
        "revoked_credentials",
        "revoked_keys",
    }:
        raise ValueError("competency actor trust has invalid fields")
    raw_keys = values["keys"]
    if not isinstance(raw_keys, Mapping) or len(raw_keys) > _MAX_ACTOR_KEYS:
        raise ValueError("competency actor trust has invalid keys")
    keys: dict[tuple[str, str, str], bytes] = {}
    for identity_value, key in raw_keys.items():
        identity = _identity_tuple(
            identity_value,
            size=3,
            label="competency actor key identity",
        )
        if (
            identity in keys
            or not isinstance(key, bytes)
            or len(key) != 32
        ):
            raise ValueError("competency actor trust key is invalid")
        keys[identity] = bytes(key)

    def revocations(
        field_name: str,
    ) -> frozenset[tuple[str, str, str]]:
        raw_records = values[field_name]
        if (
            not isinstance(raw_records, (tuple, list, set, frozenset))
            or len(raw_records) > _MAX_REVOCATIONS
        ):
            raise ValueError("competency actor revocations are invalid")
        records = [
            _identity_tuple(
                record,
                size=3,
                label="competency actor revocation",
            )
            for record in raw_records
        ]
        if len(records) != len(set(records)):
            raise ValueError("competency actor revocations have duplicates")
        return frozenset(records)

    audience = values["audience"]
    environment_id = values["environment_id"]
    if keys:
        audience = _bounded_identity(
            audience,
            label="competency actor audience",
        )
        environment_id = _bounded_identity(
            environment_id,
            label="competency actor environment",
        )
    elif audience is not None or environment_id is not None:
        raise ValueError(
            "competency actor audience and environment require keys"
        )
    return CompetencyActorTrustRegistry(
        audience=audience,
        environment_id=environment_id,
        keys=keys,
        revoked_credentials=revocations("revoked_credentials"),
        revoked_keys=revocations("revoked_keys"),
    )


def _decode_actor_environment(raw: str) -> CompetencyActorTrustRegistry:
    payload = raw.encode("utf-8")
    if not payload or len(payload) > _MAX_TRUST_BYTES:
        raise ValueError("competency actor trust exceeds its byte limit")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("competency actor trust is invalid JSON") from exc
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
        or value.get("version") != _TRUST_VERSION
        or not isinstance(value.get("keys"), list)
    ):
        raise ValueError("competency actor trust contract is invalid")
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
            raise ValueError("competency actor trust key record is invalid")
        identity = _identity_tuple(
            (
                record.get("trust_root_id"),
                record.get("issuer_id"),
                record.get("key_id"),
            ),
            size=3,
            label="competency actor key identity",
        )
        key_hex = record.get("key_hex")
        if (
            identity in keys
            or not isinstance(key_hex, str)
            or len(key_hex) != 64
            or any(character not in "0123456789abcdef" for character in key_hex)
        ):
            raise ValueError("competency actor trust key record is invalid")
        keys[identity] = bytes.fromhex(key_hex)

    def decode_revocations(field_name: str) -> list[tuple[str, ...]]:
        records = value[field_name]
        if not isinstance(records, list):
            raise ValueError("competency actor revocations are invalid")
        return [
            _identity_tuple(
                record,
                size=3,
                label="competency actor revocation",
            )
            for record in records
        ]

    return _normalize_actor_trust(
        {
            "audience": value["audience"],
            "environment_id": value["environment_id"],
            "keys": keys,
            "revoked_credentials": decode_revocations(
                "revoked_credentials"
            ),
            "revoked_keys": decode_revocations("revoked_keys"),
        }
    )


def _normalize_rubric_trust(
    raw: CompetencyRubricTrustRegistry | Mapping[Any, Any] | None,
) -> CompetencyRubricTrustRegistry:
    raw_rubrics: Mapping[Any, Any]
    if raw is None:
        raw_rubrics = {}
    elif isinstance(raw, CompetencyRubricTrustRegistry):
        raw_rubrics = raw.rubrics
    else:
        raw_rubrics = raw
    if (
        not isinstance(raw_rubrics, Mapping)
        or len(raw_rubrics) > _MAX_RUBRICS
    ):
        raise ValueError("competency rubric trust is invalid")
    rubrics: dict[tuple[str, str], str] = {}
    for identity_value, digest in raw_rubrics.items():
        identity = _identity_tuple(
            identity_value,
            size=2,
            label="competency rubric identity",
        )
        normalized = (
            digest.removeprefix("sha256:").lower()
            if isinstance(digest, str)
            else ""
        )
        if (
            identity in rubrics
            or len(normalized) != 64
            or any(character not in "0123456789abcdef" for character in normalized)
        ):
            raise ValueError("competency rubric trust record is invalid")
        rubrics[identity] = normalized
    return CompetencyRubricTrustRegistry(rubrics=rubrics)


def _decode_rubric_environment(raw: str) -> CompetencyRubricTrustRegistry:
    payload = raw.encode("utf-8")
    if not payload or len(payload) > _MAX_TRUST_BYTES:
        raise ValueError("competency rubric trust exceeds its byte limit")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("competency rubric trust is invalid JSON") from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"rubrics", "version"}
        or value.get("version") != _TRUST_VERSION
        or not isinstance(value.get("rubrics"), list)
    ):
        raise ValueError("competency rubric trust contract is invalid")
    rubrics: dict[tuple[str, str], str] = {}
    for record in value["rubrics"]:
        if (
            not isinstance(record, dict)
            or set(record)
            != {"rubric_hash", "rubric_id", "rubric_version"}
        ):
            raise ValueError("competency rubric trust record is invalid")
        identity = _identity_tuple(
            (
                record.get("rubric_id"),
                record.get("rubric_version"),
            ),
            size=2,
            label="competency rubric identity",
        )
        if identity in rubrics:
            raise ValueError("competency rubric trust has duplicate records")
        rubrics[identity] = record.get("rubric_hash")
    return _normalize_rubric_trust(rubrics)


def _actor_fingerprint(registry: CompetencyActorTrustRegistry) -> bytes:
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


def _rubric_fingerprint(registry: CompetencyRubricTrustRegistry) -> bytes:
    return json.dumps(
        [
            [*identity, digest]
            for identity, digest in sorted(registry.rubrics.items())
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def configured_competency_trust() -> tuple[
    CompetencyActorTrustRegistry,
    CompetencyRubricTrustRegistry,
]:
    injected_actor = _normalize_actor_trust(
        _UNIVERSAL_COMPETENCY_ACTOR_TRUST
    )
    raw_actor = os.environ.get(_ACTOR_TRUST_ENV)
    environment_actor = (
        _decode_actor_environment(raw_actor)
        if raw_actor is not None
        else _normalize_actor_trust(None)
    )
    injected_actor_configured = bool(
        injected_actor.keys
        or injected_actor.revoked_credentials
        or injected_actor.revoked_keys
    )
    environment_actor_configured = bool(
        environment_actor.keys
        or environment_actor.revoked_credentials
        or environment_actor.revoked_keys
    )
    if (
        injected_actor_configured
        and environment_actor_configured
        and not hmac.compare_digest(
            _actor_fingerprint(injected_actor),
            _actor_fingerprint(environment_actor),
        )
    ):
        raise ValueError(
            "injected and environment competency actor trust conflict"
        )
    actor = (
        injected_actor
        if injected_actor_configured
        else environment_actor
    )

    injected_rubric = _normalize_rubric_trust(
        _UNIVERSAL_COMPETENCY_RUBRIC_TRUST
    )
    raw_rubric = os.environ.get(_RUBRIC_TRUST_ENV)
    environment_rubric = (
        _decode_rubric_environment(raw_rubric)
        if raw_rubric is not None
        else _normalize_rubric_trust(None)
    )
    if (
        injected_rubric.rubrics
        and environment_rubric.rubrics
        and not hmac.compare_digest(
            _rubric_fingerprint(injected_rubric),
            _rubric_fingerprint(environment_rubric),
        )
    ):
        raise ValueError(
            "injected and environment competency rubric trust conflict"
        )
    rubric = (
        injected_rubric
        if injected_rubric.rubrics
        else environment_rubric
    )
    return actor, rubric


def _safe_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ApprovalActorError):
        return HTTPException(
            403,
            {
                "code": "competency_actor_rejected",
                "message": "competency authority authentication was rejected",
            },
        )
    if isinstance(
        exc,
        (
            StaleCompetencyAwardError,
            ImmutableCompetencyAwardError,
            CompetencyAwardReplayError,
        ),
    ):
        return HTTPException(
            409,
            {
                "code": "competency_conflict",
                "message": "competency authority conflicts with canonical state",
            },
        )
    if isinstance(exc, CompetencyAwardIntegrityError):
        return HTTPException(
            409,
            {
                "code": "competency_audit_invalid",
                "message": "competency authority audit failed closed",
            },
        )
    if isinstance(exc, CompetencyAwardError):
        return HTTPException(
            409,
            {
                "code": "competency_blocked",
                "message": "competency award prerequisites are not satisfied",
            },
        )
    if isinstance(exc, (JobStoreError, OSError)):
        return HTTPException(
            503,
            {
                "code": "competency_storage_unavailable",
                "message": "competency authority projection is unavailable",
            },
        )
    return HTTPException(
        503,
        {
            "code": "competency_trust_unavailable",
            "message": "competency authority trust is unavailable",
        },
    )


def _normalized_hash(value: str, *, label: str) -> str:
    normalized = value.removeprefix("sha256:").lower()
    if (
        len(normalized) != 64
        or any(character not in "0123456789abcdef" for character in normalized)
    ):
        raise CompetencyAwardIntegrityError(f"{label} is non-canonical")
    return normalized


def _origin(
    generation_id: str,
    version: Version,
    *,
    expected_entity_id: str,
) -> CompetencyAuthorityOriginResponse:
    if (
        not generation_id
        or tuple(version.changed_entities) != (expected_entity_id,)
    ):
        raise CompetencyAwardIntegrityError(
            "competency authority origin is incomplete"
        )
    return CompetencyAuthorityOriginResponse(
        generation=generation_id,
        parent_generation=version.parent,
        state_hash=_normalized_hash(
            version.state_hash,
            label="competency authority origin hash",
        ),
        changed_entity_ids=tuple(version.changed_entities),
        created_at=version.created_at,
    )


def _generation_sequence(generation_id: str) -> int:
    try:
        return int(generation_id.rsplit("-", 1)[-1])
    except ValueError as exc:
        raise CompetencyAwardIntegrityError(
            "competency authority generation is non-canonical"
        ) from exc


def create_universal_competency_router(
    *,
    require_finished_run: Callable[[str], dict[str, Any]],
    restore_pinned_universal: _RestorePinnedUniversal,
    job_store: Callable[[], JobStore],
    mutation_guard: RLock,
) -> APIRouter:
    router = APIRouter()

    def load_context(
        run_id: str,
        expected: ExpectedCompetencyBaseline | None = None,
    ) -> tuple[
        dict[str, Any],
        StateStore,
        UniversalProjectState,
        CompetencyBaselineResponse,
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
            raise HTTPException(
                409,
                "universal competency state is unavailable",
            )
        store = StateStore(Path(run_dir) / "state")
        manifest = store.generation_manifest(generation)
        reviewed_hash = (
            manifest.get("state_hash")
            if isinstance(manifest, dict)
            else None
        )
        if isinstance(reviewed_hash, str):
            reviewed_hash = reviewed_hash.removeprefix("sha256:").lower()
        if (
            not isinstance(reviewed_hash, str)
            or len(reviewed_hash) != 64
            or any(character not in "0123456789abcdef" for character in reviewed_hash)
        ):
            raise HTTPException(
                409,
                "universal competency generation manifest is invalid",
            )
        baseline = CompetencyBaselineResponse(
            project_id=candidate.spec.project_id,
            state_id=candidate.id,
            generation=generation,
            revision_id=candidate.spec.revision_id,
            state_hash=candidate.state_hash,
            reviewed_generation_state_hash=reviewed_hash,
        )
        if expected is not None and (
            expected.expected_generation != baseline.generation
            or expected.expected_revision_id != baseline.revision_id
            or expected.expected_state_hash != baseline.state_hash
        ):
            raise HTTPException(
                409,
                {
                    "code": "stale_competency_baseline",
                    "message": (
                        "competency request does not bind the current "
                        "generation, revision, and state hash"
                    ),
                },
            )
        return run, store, candidate, baseline

    def service_for(store: StateStore) -> tuple[
        CompetencyAwardService,
        CompetencyActorTrustRegistry,
    ]:
        actor, rubric = configured_competency_trust()
        if not actor.keys or not rubric.rubrics:
            raise ValueError("competency authority trust is incomplete")
        return (
            CompetencyAwardService(
                store,
                trusted_actor_keys=actor.keys,
                revoked_actor_credentials=actor.revoked_credentials,
                revoked_actor_keys=actor.revoked_keys,
                actor_audience=actor.audience,
                actor_environment_id=actor.environment_id,
                trusted_rubrics=rubric.rubrics,
            ),
            actor,
        )

    def snapshot_from_audits(
        audits: tuple[VerifiedCompetencyAwardAudit, ...],
        *,
        candidate: UniversalProjectState,
        subject_id: str,
    ) -> _CompetencySnapshot:
        if any(audit.award.subject_id != subject_id for audit in audits):
            raise CompetencyAwardIntegrityError(
                "competency subject projection contains another subject"
            )
        active = tuple(
            audit for audit in audits if audit.withdrawal is None
        )
        program = candidate.engineering_program
        if program is None:
            raise StaleCompetencyAwardError(
                "competency projection requires an EngineeringProgram"
            )
        advisory_levels: dict[str, int] = {}
        for assessment in program.competency_graph.assessments:
            if assessment.subject_id == subject_id:
                advisory_levels[assessment.competency_id] = max(
                    advisory_levels.get(assessment.competency_id, 0),
                    assessment.level,
                )
        verified_levels: dict[str, int] = {}
        for audit in active:
            verified_levels[audit.award.competency_id] = max(
                verified_levels.get(audit.award.competency_id, 0),
                audit.award.level,
            )
        advisory_gap_count = sum(
            requirement.required_level
            > advisory_levels.get(requirement.competency_id, 0)
            for requirement in program.competency_graph.requirements
        )
        verified_gap_count = sum(
            requirement.required_level
            > max(
                min(advisory_levels.get(requirement.competency_id, 0), 2),
                verified_levels.get(requirement.competency_id, 0),
            )
            for requirement in program.competency_graph.requirements
        )
        effective_origins: list[tuple[str, Version]] = []
        for audit in audits:
            if audit.withdrawal is None:
                effective_origins.append(
                    (audit.award_generation_id, audit.award_version)
                )
                continue
            if (
                audit.withdrawal_generation_id is None
                or audit.withdrawal_version is None
            ):
                raise CompetencyAwardIntegrityError(
                    "competency withdrawal provenance is incomplete"
                )
            effective_origins.append(
                (
                    audit.withdrawal_generation_id,
                    audit.withdrawal_version,
                )
            )
        authority_origin = (
            max(
                effective_origins,
                key=lambda origin: _generation_sequence(origin[0]),
            )
            if effective_origins
            else None
        )
        return _CompetencySnapshot(
            audits=audits,
            active=active,
            advisory_levels=dict(sorted(advisory_levels.items())),
            advisory_gap_count=advisory_gap_count,
            verified_levels=dict(sorted(verified_levels.items())),
            verified_gap_count=verified_gap_count,
            authority_generation=(
                authority_origin[0]
                if authority_origin is not None
                else None
            ),
            authority_state_hash=(
                _normalized_hash(
                    authority_origin[1].state_hash,
                    label="competency projection authority hash",
                )
                if authority_origin is not None
                else None
            ),
        )

    def snapshot_for(
        service: CompetencyAwardService,
        *,
        baseline: CompetencyBaselineResponse,
        candidate: UniversalProjectState,
        subject_id: str,
    ) -> _CompetencySnapshot:
        return snapshot_from_audits(
            service.verified_award_audits(
                generation_id=baseline.generation,
                candidate_state=candidate,
                subject_id=subject_id,
            ),
            candidate=candidate,
            subject_id=subject_id,
        )

    def projection_fields(
        *,
        subject_id: str,
        snapshot: _CompetencySnapshot,
    ) -> dict[str, Any]:
        return {
            "universal_competency_projection_version": (
                _PROJECTION_VERSION
            ),
            "universal_competency_subject_id": subject_id,
            "universal_advisory_competency_gap_count": (
                snapshot.advisory_gap_count
            ),
            "universal_verified_competency_gap_count": (
                snapshot.verified_gap_count
            ),
            "universal_competency_gap_count": (
                snapshot.verified_gap_count
            ),
            "universal_competency_projection_authority_generation": (
                snapshot.authority_generation
            ),
            "universal_competency_projection_authority_state_hash": (
                snapshot.authority_state_hash
            ),
        }

    def reconcile_projection(
        run_id: str,
        *,
        baseline: CompetencyBaselineResponse,
        candidate: UniversalProjectState,
        subject_id: str,
        service: CompetencyAwardService,
    ) -> tuple[dict[str, Any], _CompetencySnapshot]:
        baseline_fields = {
            "universal_generation": baseline.generation,
            "universal_revision_id": baseline.revision_id,
            "universal_state_hash": baseline.state_hash,
        }
        marker_fields = (
            "universal_competency_projection_version",
            "universal_competency_subject_id",
            "universal_competency_projection_authority_generation",
            "universal_competency_projection_authority_state_hash",
        )
        for _attempt in range(_PROJECTION_RETRIES):
            current = job_store().get(run_id)
            if current is None:
                raise JobStoreError("competency projection run disappeared")
            if any(
                current.get(field_name) != expected_value
                for field_name, expected_value in baseline_fields.items()
            ):
                raise StaleCompetencyAwardError(
                    "competency projection baseline changed"
                )
            snapshot = snapshot_for(
                service,
                baseline=baseline,
                candidate=candidate,
                subject_id=subject_id,
            )
            fields = projection_fields(
                subject_id=subject_id,
                snapshot=snapshot,
            )
            if not job_store().admin_update_if(
                run_id,
                reason="reconcile verified competency projection",
                expected={
                    **baseline_fields,
                    **{
                        field_name: current.get(field_name)
                        for field_name in marker_fields
                    },
                },
                **fields,
            ):
                continue
            stable = snapshot_for(
                service,
                baseline=baseline,
                candidate=candidate,
                subject_id=subject_id,
            )
            stable_fields = projection_fields(
                subject_id=subject_id,
                snapshot=stable,
            )
            if fields != stable_fields:
                continue
            published = job_store().get(run_id)
            if published is not None and all(
                published.get(field_name) == expected_value
                for field_name, expected_value in stable_fields.items()
            ):
                return published, stable
        raise JobStoreError(
            "competency projection did not converge to immutable authority"
        )

    def projection_response(
        run: dict[str, Any],
        *,
        subject_id: str,
        snapshot: _CompetencySnapshot,
    ) -> CompetencyProjectionResponse:
        expected = projection_fields(
            subject_id=subject_id,
            snapshot=snapshot,
        )
        in_sync = all(
            run.get(field_name) == value
            for field_name, value in expected.items()
        )
        same_subject = (
            run.get("universal_competency_subject_id") == subject_id
        )

        def projected_count(field_name: str, fallback: int) -> int:
            value = run.get(field_name)
            if (
                same_subject
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value >= 0
            ):
                return value
            return fallback

        def projected_text(
            field_name: str,
            fallback: str | None,
        ) -> str | None:
            value = run.get(field_name)
            if same_subject and isinstance(value, str):
                return value
            return fallback

        projected_authority_hash = projected_text(
            "universal_competency_projection_authority_state_hash",
            snapshot.authority_state_hash,
        )
        if projected_authority_hash is not None:
            try:
                projected_authority_hash = _normalized_hash(
                    projected_authority_hash,
                    label="persisted competency projection hash",
                )
            except CompetencyAwardIntegrityError:
                projected_authority_hash = snapshot.authority_state_hash

        return CompetencyProjectionResponse(
            subject_id=subject_id,
            advisory_gap_count=projected_count(
                "universal_advisory_competency_gap_count",
                snapshot.advisory_gap_count,
            ),
            verified_gap_count=projected_count(
                "universal_verified_competency_gap_count",
                snapshot.verified_gap_count,
            ),
            authority_generation=projected_text(
                "universal_competency_projection_authority_generation",
                snapshot.authority_generation,
            ),
            authority_state_hash=projected_authority_hash,
            in_sync=in_sync,
        )

    def active_awards(
        snapshot: _CompetencySnapshot,
    ) -> tuple[ActiveCompetencyAwardResponse, ...]:
        return tuple(
            ActiveCompetencyAwardResponse(
                award=audit.award,
                immutable_origin=_origin(
                    audit.award_generation_id,
                    audit.award_version,
                    expected_entity_id=audit.award.id,
                ),
            )
            for audit in snapshot.active
        )

    def award_history(
        snapshot: _CompetencySnapshot,
    ) -> tuple[CompetencyAwardHistoryResponse, ...]:
        history: list[CompetencyAwardHistoryResponse] = []
        for audit in snapshot.audits:
            withdrawal_origin: CompetencyAuthorityOriginResponse | None = None
            if audit.withdrawal is not None:
                if (
                    audit.withdrawal_generation_id is None
                    or audit.withdrawal_version is None
                ):
                    raise CompetencyAwardIntegrityError(
                        "competency withdrawal provenance is incomplete"
                    )
                withdrawal_origin = _origin(
                    audit.withdrawal_generation_id,
                    audit.withdrawal_version,
                    expected_entity_id=audit.withdrawal.id,
                )
            history.append(
                CompetencyAwardHistoryResponse(
                    award=audit.award,
                    award_origin=_origin(
                        audit.award_generation_id,
                        audit.award_version,
                        expected_entity_id=audit.award.id,
                    ),
                    withdrawal=audit.withdrawal,
                    withdrawal_origin=withdrawal_origin,
                    active=audit.withdrawal is None,
                )
            )
        return tuple(history)

    def validated_subject(subject_id: str) -> str:
        return _bounded_identity(
            subject_id,
            label="competency subject",
        )

    def subject_response(
        run: dict[str, Any],
        *,
        subject_id: str,
        snapshot: _CompetencySnapshot,
        service: CompetencyAwardService,
    ) -> CompetencySubjectStatusResponse:
        return CompetencySubjectStatusResponse(
            subject_id=subject_id,
            advisory=AdvisoryCompetencyStatusResponse(
                assessment_levels=snapshot.advisory_levels,
                gap_count=snapshot.advisory_gap_count,
                authority="advisory_engineering_program",
            ),
            verified=VerifiedCompetencyStatusResponse(
                levels=snapshot.verified_levels,
                gap_count=snapshot.verified_gap_count,
                active_awards=active_awards(snapshot),
                award_history=award_history(snapshot),
                authority="CompetencyAwardService",
                trust_policy_hash=service.actor_trust_policy_hash,
            ),
            projection=projection_response(
                run,
                subject_id=subject_id,
                snapshot=snapshot,
            ),
        )

    @router.get(
        "/runs/{run_id}/universal/competency/status",
        response_model=CompetencyStatusResponse,
    )
    def competency_status(
        run_id: str,
        subject_id: Annotated[
            str | None,
            Query(min_length=1, max_length=256),
        ] = None,
    ) -> CompetencyStatusResponse:
        with mutation_guard:
            try:
                _run, store, candidate, baseline = load_context(run_id)
                service, _actor = service_for(store)
                if subject_id is not None:
                    subject = validated_subject(subject_id)
                    run, snapshot = reconcile_projection(
                        run_id,
                        baseline=baseline,
                        candidate=candidate,
                        subject_id=subject,
                        service=service,
                    )
                    return CompetencyStatusResponse(
                        projection_version=_PROJECTION_VERSION,
                        run_id=run_id,
                        baseline=baseline,
                        requested_subject_id=subject,
                        available_subject_ids=(
                            (subject,) if snapshot.audits else ()
                        ),
                        subjects_truncated=False,
                        subjects=(
                            subject_response(
                                run,
                                subject_id=subject,
                                snapshot=snapshot,
                                service=service,
                            ),
                        ),
                    )

                audits = service.verified_award_audits(
                    generation_id=baseline.generation,
                    candidate_state=candidate,
                    subject_id=None,
                )
                discovered_subject_ids = tuple(
                    sorted(
                        {
                            audit.award.subject_id
                            for audit in audits
                        }
                    )
                )
                available_subject_ids = discovered_subject_ids[
                    :_MAX_DISCOVERED_SUBJECTS
                ]
                run = job_store().get(run_id)
                if run is None:
                    raise JobStoreError(
                        "competency status run disappeared"
                    )
                subjects = tuple(
                    subject_response(
                        run,
                        subject_id=subject,
                        snapshot=snapshot_from_audits(
                            tuple(
                                audit
                                for audit in audits
                                if audit.award.subject_id == subject
                            ),
                            candidate=candidate,
                            subject_id=subject,
                        ),
                        service=service,
                    )
                    for subject in available_subject_ids
                )
                return CompetencyStatusResponse(
                    projection_version=_PROJECTION_VERSION,
                    run_id=run_id,
                    baseline=baseline,
                    requested_subject_id=None,
                    available_subject_ids=available_subject_ids,
                    subjects_truncated=(
                        len(discovered_subject_ids)
                        > _MAX_DISCOVERED_SUBJECTS
                    ),
                    subjects=subjects,
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_error(exc) from exc

    @router.post(
        "/runs/{run_id}/universal/competency/preflight",
        response_model=CompetencyPreflightResponse,
    )
    def competency_preflight(
        run_id: str,
        body: CompetencyPreflightRequest,
    ) -> CompetencyPreflightResponse:
        with mutation_guard:
            try:
                _run, store, candidate, baseline = load_context(
                    run_id,
                    body,
                )
                service, actor = service_for(store)
                identities = tuple(
                    identity.model_dump()
                    for identity in body.assessor_identities
                )
                for identity in body.assessor_identities:
                    key_identity = (
                        identity.trust_root_id,
                        identity.issuer_id,
                        identity.key_id,
                    )
                    credential_identity = (
                        identity.trust_root_id,
                        identity.issuer_id,
                        identity.credential_id,
                    )
                    if (
                        key_identity not in actor.keys
                        or key_identity in actor.revoked_keys
                        or credential_identity
                        in actor.revoked_credentials
                    ):
                        raise ApprovalActorError(
                            "competency assessor identity is not trusted"
                        )
                challenge = service.award_signing_payload(
                    candidate_state=candidate,
                    generation_id=baseline.generation,
                    subject_id=body.subject_id,
                    competency_id=body.competency_id,
                    level=body.level,
                    configuration_ids=body.configuration_ids,
                    evidence_ids=body.evidence_ids,
                    independent_evidence_ids=(
                        body.independent_evidence_ids
                    ),
                    rubric_id=body.rubric_id,
                    rubric_version=body.rubric_version,
                    rubric_hash=body.rubric_hash,
                    corpus_id=body.corpus_id,
                    corpus_version=body.corpus_version,
                    review_evidence_ids=body.review_evidence_ids,
                    method_evidence_ids=body.method_evidence_ids,
                    planted_defect_evidence_ids=(
                        body.planted_defect_evidence_ids
                    ),
                    teaching_evidence_ids=body.teaching_evidence_ids,
                    limitations=body.limitations,
                    awarded_at=body.awarded_at,
                    assessor_identities=identities,
                )
                return CompetencyPreflightResponse(
                    projection_version=_PROJECTION_VERSION,
                    run_id=run_id,
                    baseline=baseline,
                    award=challenge["award"],
                    authentication_payload_hash=challenge[
                        "authentication_payload_hash"
                    ],
                    required_scopes=tuple(
                        challenge["required_scopes"]
                    ),
                    assessor_identities=tuple(
                        AssessorIdentity.model_validate(identity)
                        for identity in challenge[
                            "assessor_identities"
                        ]
                    ),
                    trust_policy_hash=service.actor_trust_policy_hash,
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_error(exc) from exc

    @router.post(
        "/runs/{run_id}/universal/competency/award",
        response_model=CompetencyAwardMutationResponse,
    )
    def publish_competency_award(
        run_id: str,
        body: PublishCompetencyAwardRequest,
    ) -> CompetencyAwardMutationResponse:
        with mutation_guard:
            try:
                _run, store, candidate, baseline = load_context(
                    run_id,
                    body,
                )
                service, _actor = service_for(store)
                generations_before = frozenset(
                    service.authority_store.generations()
                )
                award = service.publish_award(
                    body.award,
                    candidate_state=candidate,
                )
                run, snapshot = reconcile_projection(
                    run_id,
                    baseline=baseline,
                    candidate=candidate,
                    subject_id=award.subject_id,
                    service=service,
                )
                audit = next(
                    (
                        record
                        for record in snapshot.audits
                        if record.award.id == award.id
                    ),
                    None,
                )
                if audit is None or audit.award != award:
                    raise CompetencyAwardIntegrityError(
                        "published competency award lacks exact provenance"
                    )
                return CompetencyAwardMutationResponse(
                    projection_version=_PROJECTION_VERSION,
                    run_id=run_id,
                    baseline=baseline,
                    award=award,
                    immutable_origin=_origin(
                        audit.award_generation_id,
                        audit.award_version,
                        expected_entity_id=audit.award.id,
                    ),
                    idempotent_replay=(
                        audit.award_generation_id
                        in generations_before
                    ),
                    projection=projection_response(
                        run,
                        subject_id=award.subject_id,
                        snapshot=snapshot,
                    ),
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_error(exc) from exc

    @router.post(
        "/runs/{run_id}/universal/competency/withdraw",
        response_model=CompetencyWithdrawalMutationResponse,
    )
    def withdraw_competency_award(
        run_id: str,
        body: WithdrawCompetencyAwardRequest,
    ) -> CompetencyWithdrawalMutationResponse:
        with mutation_guard:
            try:
                _run, store, candidate, baseline = load_context(
                    run_id,
                    body,
                )
                service, _actor = service_for(store)
                before = service.verified_award_audits(
                    generation_id=baseline.generation,
                    candidate_state=candidate,
                    subject_id=body.withdrawal.subject_id,
                )
                target = next(
                    (
                        audit
                        for audit in before
                        if audit.award.id
                        == body.withdrawal.award_id
                    ),
                    None,
                )
                if target is None:
                    raise StaleCompetencyAwardError(
                        "withdrawal does not bind the current project baseline"
                    )
                generations_before = frozenset(
                    service.authority_store.generations()
                )
                withdrawal = service.withdraw_award(body.withdrawal)
                run, snapshot = reconcile_projection(
                    run_id,
                    baseline=baseline,
                    candidate=candidate,
                    subject_id=withdrawal.subject_id,
                    service=service,
                )
                audit = next(
                    (
                        record
                        for record in snapshot.audits
                        if record.withdrawal is not None
                        and record.withdrawal.id == withdrawal.id
                    ),
                    None,
                )
                if (
                    audit is None
                    or audit.withdrawal != withdrawal
                    or audit.withdrawal_version is None
                    or audit.withdrawal_generation_id is None
                ):
                    raise CompetencyAwardIntegrityError(
                        "competency withdrawal lacks exact provenance"
                    )
                return CompetencyWithdrawalMutationResponse(
                    projection_version=_PROJECTION_VERSION,
                    run_id=run_id,
                    baseline=baseline,
                    withdrawal=withdrawal,
                    immutable_origin=_origin(
                        audit.withdrawal_generation_id,
                        audit.withdrawal_version,
                        expected_entity_id=withdrawal.id,
                    ),
                    idempotent_replay=(
                        audit.withdrawal_generation_id
                        in generations_before
                    ),
                    projection=projection_response(
                        run,
                        subject_id=withdrawal.subject_id,
                        snapshot=snapshot,
                    ),
                )
            except HTTPException:
                raise
            except Exception as exc:
                raise _safe_error(exc) from exc

    return router
