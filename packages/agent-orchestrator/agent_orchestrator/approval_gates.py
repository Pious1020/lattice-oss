"""Legacy approval requests and persistent formal approval decisions.

The legacy functions at the end of this module intentionally remain an
in-memory pending-request API.  A pending request cannot be represented by the
canonical :class:`design_state.engineering.ApprovalDecision`, which records an
immutable terminal human decision.  ``ApprovalGateService`` is the explicit
persistent API for those formal records.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Literal, cast

from design_state import (
    ApprovalActorAttestation,
    ApprovalDecision,
    CompetencyAward,
    CompetencyAwardWithdrawal,
    ReleaseState,
    StateStore,
    UniversalProjectState,
    Version,
)
from design_state.engineering import (
    RELEASE_AUTHORIZATION_REQUIRED_GATES,
    RELEASE_AUTHORIZATION_POLICY_ID,
    RELEASE_AUTHORIZATION_POLICY_VERSION,
    RELEASE_AUTHORIZATION_ROLE_BY_GATE,
    ApprovalGate,
    FinalReleaseDecisionContext,
    ReleaseAuthorization,
    ReleaseAuthorizationWithdrawal,
    ReleaseDecisionBinding,
    TechnicalReleaseBinding,
)
from design_state.engineering_program import (
    LifecycleCheckpoint,
    engineering_fingerprint,
)
from design_state.store import (
    StoreHeadChangedError,
    StoreLockedError,
)

DecisionOutcome = Literal["approved", "rejected", "waived"]

# Final release is deliberately explicit.  In particular, a named waiver is
# metadata about a deviation; it never manufactures an approval for any gate.
REQUIRED_RELEASE_GATES = RELEASE_AUTHORIZATION_REQUIRED_GATES
REQUIRED_FINAL_RELEASE_GATES = REQUIRED_RELEASE_GATES

_APPROVAL_GATES: frozenset[str] = frozenset((*REQUIRED_RELEASE_GATES, "waiver_deviation"))
_APPROVAL_STORE_LOCK_TIMEOUT_SECONDS = 30.0
_PUBLICATION_CLOCK_SKEW_SECONDS = 120.0


class ApprovalGateError(ValueError):
    """Base error for formal approval operations."""


class ApprovalActorError(ApprovalGateError):
    """Raised when a non-human actor attempts a formal decision."""


class StaleApprovalDecisionError(ApprovalGateError):
    """Raised when a decision does not match the reviewed generation."""


class ImmutableApprovalDecisionError(ApprovalGateError):
    """Raised when an existing immutable decision would be changed."""


class DuplicateApprovalDecisionError(ApprovalGateError):
    """Raised when an active decision is duplicated without supersession."""


class ApprovalIntegrityError(ApprovalGateError):
    """Raised when persisted decisions violate service invariants."""


class ReleaseAuthorizationReplayError(ApprovalGateError):
    """Raised when an immutable release authorization is replayed."""


@dataclass(frozen=True)
class VerifiedReleaseAuthorityAudit:
    """Verified release authority and the immutable generations that prove it."""

    authorization: ReleaseAuthorization | None
    authorization_generation_id: str | None
    authorization_version: Version | None
    withdrawal: ReleaseAuthorizationWithdrawal | None
    withdrawal_generation_id: str | None
    withdrawal_version: Version | None


def _normalize_sha256(value: str, *, field_name: str = "state_hash") -> str:
    normalized = value.removeprefix("sha256:").lower()
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        raise StaleApprovalDecisionError(f"{field_name} must be a full SHA-256 digest")
    return normalized


def _stable_strings(values: Iterable[str], *, field_name: str) -> list[str]:
    if isinstance(values, str):
        raise ApprovalGateError(f"{field_name} must be a collection of names")
    materialized = list(values)
    if any(not isinstance(value, str) or not value.strip() for value in materialized):
        raise ApprovalGateError(f"{field_name} must contain non-empty strings")
    if any(value != value.strip() for value in materialized):
        raise ApprovalGateError(f"{field_name} names must not contain outer whitespace")
    if len(materialized) != len(set(materialized)):
        raise ApprovalGateError(f"{field_name} must not contain duplicates")
    return sorted(materialized)


def _canonical_bytes(value: object) -> bytes:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", exclude_none=False)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _canonical_hash(value: object) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _verified_publication_time(
    *,
    record_time: str,
    version_time: str,
    record_label: str,
) -> datetime:
    """Bind authored authority time to the store-owned publication clock."""

    try:
        recorded = datetime.fromisoformat(
            record_time.replace("Z", "+00:00")
        )
        published = datetime.fromisoformat(
            version_time.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise ApprovalIntegrityError(
            f"{record_label} has an invalid publication timestamp"
        ) from exc
    if (
        recorded.tzinfo is None
        or recorded.utcoffset() is None
        or published.tzinfo is None
        or published.utcoffset() is None
    ):
        raise ApprovalIntegrityError(
            f"{record_label} publication timestamp lacks a timezone"
        )
    if abs((published - recorded).total_seconds()) > (
        _PUBLICATION_CLOCK_SKEW_SECONDS
    ):
        raise ApprovalIntegrityError(
            f"{record_label} time is not bound to its immutable publication"
        )
    return published


def _same_decision(left: ApprovalDecision, right: ApprovalDecision) -> bool:
    return left.model_dump(mode="json") == right.model_dump(mode="json")


def _decision_identity(decision: ApprovalDecision) -> tuple[str, ...]:
    if decision.gate == "waiver_deviation":
        return (decision.gate, *sorted(decision.covered_checks))
    return (decision.gate,)


class ApprovalGateService:
    """Persist immutable, human-only decisions in a ``StateStore``.

    Every write is checked against an already published generation.  The
    decision binds to that reviewed generation's manifest hash, not to the
    mutable head after the approval record is saved.
    """

    def __init__(
        self,
        state_root: str | Path | StateStore,
        *,
        trusted_actor_keys: Mapping[
            tuple[str, str, str],
            bytes,
        ]
        | None = None,
        revoked_actor_credentials: Iterable[
            tuple[str, str, str]
        ] = (),
        revoked_actor_keys: Iterable[tuple[str, str, str]] = (),
        actor_audience: str | None = None,
        actor_environment_id: str | None = None,
        clock: Callable[[], datetime] | None = None,
        trusted_evaluator_keys: Mapping[
            tuple[str, str],
            bytes,
        ]
        | None = None,
    ):
        if isinstance(state_root, StateStore):
            self.store = state_root
            self.state_root = state_root.root
        else:
            self.state_root = Path(state_root)
            self.store = StateStore(self.state_root)
        registry: dict[tuple[str, str, str], bytes] = {}
        for identity, key in (trusted_actor_keys or {}).items():
            if (
                not isinstance(identity, tuple)
                or len(identity) != 3
                or not all(
                    isinstance(value, str)
                    and value.strip()
                    and value == value.strip()
                    for value in identity
                )
            ):
                raise ValueError(
                    "approval actor trust identities require trimmed root and "
                    "issuer and key IDs"
                )
            if not isinstance(key, bytes) or len(key) != 32:
                raise ValueError(
                    "approval actor trust keys must be exactly 32 bytes"
                )
            registry[identity] = bytes(key)
        self._trusted_actor_keys = MappingProxyType(registry)
        if registry and (
            actor_audience is None
            or actor_environment_id is None
            or not actor_audience.strip()
            or actor_audience != actor_audience.strip()
            or not actor_environment_id.strip()
            or actor_environment_id != actor_environment_id.strip()
        ):
            raise ValueError(
                "approval actor trust requires a trimmed audience and "
                "environment ID"
            )
        self._actor_audience = actor_audience
        self._actor_environment_id = actor_environment_id
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        revoked: set[tuple[str, str, str]] = set()
        for identity in revoked_actor_credentials:
            if (
                not isinstance(identity, tuple)
                or len(identity) != 3
                or not all(
                    isinstance(value, str)
                    and value.strip()
                    and value == value.strip()
                    for value in identity
                )
            ):
                raise ValueError(
                    "revoked approval credentials require trimmed root, "
                    "issuer, and credential IDs"
                )
            revoked.add(identity)
        self._revoked_actor_credentials = frozenset(revoked)
        revoked_keys: set[tuple[str, str, str]] = set()
        for identity in revoked_actor_keys:
            if (
                not isinstance(identity, tuple)
                or len(identity) != 3
                or not all(
                    isinstance(value, str)
                    and value.strip()
                    and value == value.strip()
                    for value in identity
                )
            ):
                raise ValueError(
                    "revoked approval keys require trimmed root, issuer, "
                    "and key IDs"
                )
            revoked_keys.add(identity)
        self._revoked_actor_keys = frozenset(revoked_keys)
        # Import locally to preserve the module direction:
        # engineering_lifecycle imports this service for readiness typing.
        from .engineering_lifecycle import UniversalLifecycleEngine

        self._lifecycle_engine = UniversalLifecycleEngine(
            trusted_evaluator_keys=trusted_evaluator_keys,
        )

    @property
    def lifecycle_trust_policy_hash(self) -> str:
        """Fingerprint the exact host-owned evaluator trust policy."""

        return self._lifecycle_engine.trust_policy_hash

    @property
    def actor_trust_policy_hash(self) -> str:
        """Fingerprint actor trust, rotation, and revocation without raw keys."""

        return _canonical_hash(
            {
                "audience": self._actor_audience,
                "environment_id": self._actor_environment_id,
                "keys": [
                    {
                        "trust_root_id": identity[0],
                        "issuer_id": identity[1],
                        "key_id": identity[2],
                        "verification_key_hash": hashlib.sha256(key).hexdigest(),
                    }
                    for identity, key in sorted(
                        self._trusted_actor_keys.items()
                    )
                ],
                "revoked_keys": sorted(self._revoked_actor_keys),
                "revoked_credentials": sorted(
                    self._revoked_actor_credentials
                ),
            }
        )

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime):
            raise ApprovalIntegrityError(
                "approval service clock returned a non-datetime value"
            )
        if value.tzinfo is None or value.utcoffset() is None:
            raise ApprovalIntegrityError(
                "approval service clock must return a timezone-aware datetime"
            )
        return value.astimezone(timezone.utc)

    def _now_text(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def _fresh_store(self) -> StateStore:
        # StateStore.by_type() is cached per instance.  A fresh reader makes
        # decisions written by another service instance visible immediately.
        return StateStore(self.state_root)

    @contextmanager
    def _publication_lock(self) -> Iterator[None]:
        """Acquire the shared store lock or surface a retryable domain error."""

        try:
            with self.store.lock(
                timeout_seconds=_APPROVAL_STORE_LOCK_TIMEOUT_SECONDS
            ):
                yield
        except StoreLockedError as exc:
            raise StaleApprovalDecisionError(
                "approval state store is busy; retry the operation"
            ) from exc

    @staticmethod
    def _reviewed_state_hash(
        store: StateStore,
        *,
        generation_id: str,
        supplied_state_hash: str,
    ) -> str:
        try:
            entities = store.verify_generation(generation_id)
            manifest = store.generation_manifest(generation_id)
        except (KeyError, ValueError) as exc:
            raise StaleApprovalDecisionError(
                f"generation {generation_id!r} is not a verified immutable generation"
            ) from exc
        if manifest is None:
            raise StaleApprovalDecisionError(
                f"generation {generation_id!r} is not a complete generation"
            )

        manifest_hash = manifest.get("state_hash")
        if not isinstance(manifest_hash, str):
            raise ApprovalIntegrityError(
                f"generation {generation_id!r} has no canonical state hash"
            )
        reviewed_hash = _normalize_sha256(manifest_hash)

        contained_versions = [
            entity
            for entity in entities
            if isinstance(entity, Version) and entity.id == generation_id
        ]
        if len(contained_versions) != 1:
            raise ApprovalIntegrityError(
                f"generation {generation_id!r} does not contain its version record"
            )
        version_hash = _normalize_sha256(contained_versions[0].state_hash)
        if version_hash != reviewed_hash:
            raise ApprovalIntegrityError(
                f"generation {generation_id!r} has inconsistent state hashes"
            )

        supplied_hash = _normalize_sha256(supplied_state_hash)
        if supplied_hash != reviewed_hash:
            raise StaleApprovalDecisionError(
                f"state hash does not match generation {generation_id!r}"
            )
        return reviewed_hash

    @staticmethod
    def _stored_decisions(store: StateStore) -> list[ApprovalDecision]:
        return sorted(
            (
                item
                for item in store.by_type("approval_decision")
                if isinstance(item, ApprovalDecision)
            ),
            key=lambda item: (item.recorded_at, item.id),
        )

    @staticmethod
    def _stored_release_authorizations(
        store: StateStore,
    ) -> list[ReleaseAuthorization]:
        return sorted(
            (
                item
                for item in store.by_type("release_authorization")
                if isinstance(item, ReleaseAuthorization)
            ),
            key=lambda item: (item.authorized_at, item.id),
        )

    @staticmethod
    def _stored_release_withdrawals(
        store: StateStore,
    ) -> list[ReleaseAuthorizationWithdrawal]:
        return sorted(
            (
                item
                for item in store.by_type(
                    "release_authorization_withdrawal"
                )
                if isinstance(item, ReleaseAuthorizationWithdrawal)
            ),
            key=lambda item: (item.effective_at, item.id),
        )

    def _authenticate_actor_decision(
        self,
        decision: ApprovalDecision,
        *,
        required_role: str | None = None,
        required_scopes: Iterable[str] = (),
        effective_at: str | datetime | None = None,
    ) -> ApprovalActorAttestation:
        attestation = decision.actor_attestation
        if attestation is None:
            raise ApprovalActorError(
                f"approval decision {decision.id!r} has no issuer attestation"
            )
        return self._authenticate_actor_attestation(
            attestation,
            record_label=f"approval decision {decision.id!r}",
            required_role=required_role,
            required_scopes=required_scopes,
            effective_at=effective_at,
        )

    def _authenticate_actor_attestation(
        self,
        attestation: ApprovalActorAttestation,
        *,
        record_label: str,
        required_role: str | None = None,
        required_scopes: Iterable[str] = (),
        effective_at: str | datetime | None = None,
    ) -> ApprovalActorAttestation:
        key_identity = (
            attestation.trust_root_id,
            attestation.issuer_id,
            attestation.key_id,
        )
        trust_key = self._trusted_actor_keys.get(key_identity)
        if trust_key is None:
            raise ApprovalActorError(
                f"{record_label} has an untrusted actor issuer"
            )
        if key_identity in self._revoked_actor_keys:
            raise ApprovalActorError(
                f"{record_label} uses a revoked actor verification key"
            )
        if (
            attestation.audience != self._actor_audience
            or attestation.environment_id != self._actor_environment_id
        ):
            raise ApprovalActorError(
                f"{record_label} has the wrong audience or environment"
            )
        if effective_at is None:
            effective_time = self._now()
        elif isinstance(effective_at, datetime):
            effective_time = effective_at
        else:
            try:
                effective_time = datetime.fromisoformat(
                    effective_at.replace("Z", "+00:00")
                )
            except ValueError as exc:
                raise ApprovalActorError(
                    f"{record_label} has an invalid effective time"
                ) from exc
        if (
            effective_time.tzinfo is None
            or effective_time.utcoffset() is None
        ):
            raise ApprovalActorError(
                f"{record_label} effective time lacks a timezone"
            )
        issued_at = datetime.fromisoformat(
            attestation.issued_at.replace("Z", "+00:00")
        )
        expires_at = datetime.fromisoformat(
            attestation.expires_at.replace("Z", "+00:00")
        )
        if not issued_at <= effective_time <= expires_at:
            raise ApprovalActorError(
                f"{record_label} actor attestation is not valid at the "
                "effective time"
            )
        credential_identity = (
            attestation.trust_root_id,
            attestation.issuer_id,
            attestation.credential_id,
        )
        if credential_identity in self._revoked_actor_credentials:
            raise ApprovalActorError(
                f"{record_label} uses a revoked credential"
            )
        expected = hmac.new(
            trust_key,
            _canonical_bytes(attestation.signature_payload()),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(attestation.signature, expected):
            raise ApprovalActorError(
                f"{record_label} has an invalid actor signature"
            )
        if required_role is not None and required_role not in attestation.roles:
            raise ApprovalActorError(
                f"{record_label} lacks required role "
                f"{required_role!r}"
            )
        missing_scopes = set(required_scopes) - set(
            attestation.authorized_scopes
        )
        if missing_scopes:
            raise ApprovalActorError(
                f"{record_label} lacks required scopes "
                f"{sorted(missing_scopes)!r}"
            )
        return attestation

    def _actor_decision_is_authenticated(
        self,
        decision: ApprovalDecision,
    ) -> bool:
        try:
            self._authenticate_actor_decision(decision)
        except ApprovalActorError:
            return False
        return True

    @staticmethod
    def _authentication_event_identity(
        attestation: ApprovalActorAttestation,
    ) -> tuple[str, ...]:
        return (
            attestation.trust_root_id,
            attestation.issuer_id,
            attestation.key_id,
            attestation.audience,
            attestation.environment_id,
            attestation.authentication_event_id,
        )

    def _assert_authentication_event_unused(
        self,
        store: StateStore,
        *,
        attestation: ApprovalActorAttestation,
        record_id: str,
    ) -> None:
        """Reject cross-record replay of one issuer authentication event."""

        authority_types = (
            ApprovalDecision,
            ReleaseAuthorizationWithdrawal,
            CompetencyAward,
            CompetencyAwardWithdrawal,
        )
        records: dict[str, Any] = {}
        stores = [store]
        competency_root = self.state_root / ".competency-authority"
        if competency_root.is_symlink():
            raise ApprovalIntegrityError(
                "competency authority store must not be a symlink"
            )
        if competency_root.exists():
            if not competency_root.is_dir():
                raise ApprovalIntegrityError(
                    "competency authority store is not a safe directory"
                )
            try:
                stores.append(StateStore(competency_root))
            except (OSError, ValueError, StoreLockedError) as exc:
                raise ApprovalIntegrityError(
                    "competency authority store failed replay audit"
                ) from exc
        for authority_store in stores:
            for entity in authority_store.all_entities():
                if isinstance(entity, authority_types):
                    records[entity.id] = entity
            for generation_id in authority_store.generations():
                try:
                    entities = authority_store.verify_generation(
                        generation_id
                    )
                except (KeyError, ValueError) as exc:
                    raise ApprovalIntegrityError(
                        "authority generation failed authentication-event audit"
                    ) from exc
                for entity in entities:
                    if isinstance(entity, authority_types):
                        records.setdefault(entity.id, entity)
        event_identity = self._authentication_event_identity(attestation)
        conflicts = [
            entity.id
            for entity in records.values()
            if entity.id != record_id
            and any(
                self._authentication_event_identity(record_attestation)
                == event_identity
                for record_attestation in (
                    entity.assessor_attestations
                    if isinstance(entity, CompetencyAward)
                    else (entity.actor_attestation,)
                    if entity.actor_attestation is not None
                    else ()
                )
            )
        ]
        if conflicts:
            raise ApprovalActorError(
                "actor authentication event was already consumed by "
                f"{sorted(conflicts)!r}"
            )

    def _assert_record_authentication_events_unique(
        self,
        records: Iterable[
            ApprovalDecision | ReleaseAuthorizationWithdrawal
        ],
    ) -> None:
        """Reject issuer-event reuse inside one authority dependency set."""

        by_event: dict[tuple[str, ...], str] = {}
        for record in records:
            attestation = record.actor_attestation
            if attestation is None:
                continue
            event_identity = self._authentication_event_identity(
                attestation
            )
            prior_id = by_event.get(event_identity)
            if prior_id is not None and prior_id != record.id:
                raise ApprovalIntegrityError(
                    "immutable release authority reuses one authentication "
                    f"event across {sorted((prior_id, record.id))!r}"
                )
            by_event[event_identity] = record.id

    @staticmethod
    def _authorization_baseline(
        authorization: ReleaseAuthorization,
    ) -> tuple[str, str, str, str]:
        return (
            authorization.project_id,
            authorization.revision_id,
            authorization.reviewed_generation_id,
            authorization.verified_state_hash,
        )

    @staticmethod
    def _authorization_id_material(
        *,
        candidate: UniversalProjectState,
        generation_id: str,
        reviewed_hash: str,
        technical_binding: TechnicalReleaseBinding,
        bindings: tuple[ReleaseDecisionBinding, ...],
    ) -> dict[str, Any]:
        return {
            "policy_id": RELEASE_AUTHORIZATION_POLICY_ID,
            "policy_version": RELEASE_AUTHORIZATION_POLICY_VERSION,
            "project_id": candidate.spec.project_id,
            "revision_id": candidate.spec.revision_id,
            "reviewed_generation_id": generation_id,
            "reviewed_generation_state_hash": reviewed_hash,
            "verified_state_id": candidate.id,
            "verified_state_hash": candidate.state_hash,
            "technical_release": technical_binding.model_dump(
                mode="json",
                exclude_none=False,
            ),
            "required_decisions": [
                binding.model_dump(mode="json", exclude_none=False)
                for binding in bindings
            ],
        }

    def _final_release_context_from_active(
        self,
        *,
        candidate: UniversalProjectState,
        generation_id: str,
        reviewed_hash: str,
        technical_binding: TechnicalReleaseBinding,
        active: Iterable[ApprovalDecision],
    ) -> FinalReleaseDecisionContext:
        """Derive the exact package the final human must approve."""

        approved_by_gate = {
            decision.gate: decision
            for decision in active
            if decision.gate != "waiver_deviation"
            and decision.decision == "approved"
            and decision.effective_for(
                generation=generation_id,
                state_hash=reviewed_hash,
            )
        }
        prerequisite_bindings: list[ReleaseDecisionBinding] = []
        for gate in REQUIRED_RELEASE_GATES[:-1]:
            decision = approved_by_gate.get(gate)
            if decision is None:
                raise ApprovalGateError(
                    "final release context requires an active approved "
                    f"{gate!r} decision"
                )
            self._authenticate_actor_decision(
                decision,
                required_role=RELEASE_AUTHORIZATION_ROLE_BY_GATE[gate],
                required_scopes=(
                    f"project:{candidate.spec.project_id}",
                    f"approval-gate:{gate}",
                ),
            )
            prerequisite_bindings.append(
                ReleaseDecisionBinding(
                    gate=gate,
                    decision_id=decision.id,
                    decision_hash=decision.decision_hash,
                )
            )
        return FinalReleaseDecisionContext(
            project_id=candidate.spec.project_id,
            revision_id=candidate.spec.revision_id,
            reviewed_generation_id=generation_id,
            reviewed_generation_state_hash=reviewed_hash,
            verified_state_id=candidate.id,
            verified_state_hash=candidate.state_hash,
            technical_release=technical_binding,
            prerequisite_decisions=tuple(prerequisite_bindings),
        )

    def final_release_decision_context(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> FinalReleaseDecisionContext:
        """Return the non-mutating exact challenge for the final human signer."""

        store = self._fresh_store()
        candidate, reviewed_hash = self._verified_release_candidate(
            store,
            generation_id=generation_id,
            candidate_state=candidate_state,
        )
        technical_binding = self._technical_release_binding(candidate)
        active = self._active_effective_decisions(
            self._stored_decisions(store),
            generation_id=generation_id,
            state_hash=reviewed_hash,
        )
        return self._final_release_context_from_active(
            candidate=candidate,
            generation_id=generation_id,
            reviewed_hash=reviewed_hash,
            technical_binding=technical_binding,
            active=active,
        )

    def _release_bindings_from_active(
        self,
        *,
        candidate: UniversalProjectState,
        generation_id: str,
        reviewed_hash: str,
        technical_binding: TechnicalReleaseBinding,
        active: Iterable[ApprovalDecision],
    ) -> tuple[
        tuple[ReleaseDecisionBinding, ...],
        dict[ApprovalGate, ApprovalActorAttestation],
    ]:
        """Authenticate every gate and the final aggregate signature."""

        active_decisions = tuple(active)
        by_gate = {
            decision.gate: decision
            for decision in active_decisions
            if decision.gate != "waiver_deviation"
        }
        bindings: list[ReleaseDecisionBinding] = []
        authenticated_actors: dict[
            ApprovalGate,
            ApprovalActorAttestation,
        ] = {}
        missing_or_rejected: list[ApprovalGate] = []
        for gate in REQUIRED_RELEASE_GATES:
            decision = by_gate.get(gate)
            if (
                decision is None
                or decision.decision != "approved"
                or not decision.effective_for(
                    generation=generation_id,
                    state_hash=reviewed_hash,
                )
            ):
                missing_or_rejected.append(gate)
                continue
            authenticated_actors[gate] = self._authenticate_actor_decision(
                decision,
                required_role=RELEASE_AUTHORIZATION_ROLE_BY_GATE[gate],
                required_scopes=(
                    f"project:{candidate.spec.project_id}",
                    f"approval-gate:{gate}",
                ),
            )
            bindings.append(
                ReleaseDecisionBinding(
                    gate=gate,
                    decision_id=decision.id,
                    decision_hash=decision.decision_hash,
                )
            )
        if missing_or_rejected:
            raise ApprovalGateError(
                "release authorization is blocked by unapproved human "
                f"gates: {missing_or_rejected!r}"
            )

        expected_final_context = self._final_release_context_from_active(
            candidate=candidate,
            generation_id=generation_id,
            reviewed_hash=reviewed_hash,
            technical_binding=technical_binding,
            active=active_decisions,
        )
        final_decision = by_gate["final_release"]
        if final_decision.final_release_context != expected_final_context:
            raise ApprovalActorError(
                "final release signature is stale for the active prerequisite "
                "decisions or technical baseline"
            )
        final_actor = authenticated_actors["final_release"].subject_id
        prerequisite_actors = {
            attestation.subject_id
            for gate, attestation in authenticated_actors.items()
            if gate != "final_release"
        }
        if final_actor in prerequisite_actors:
            raise ApprovalActorError(
                "final release requires separation of duties from every "
                "prerequisite gate reviewer"
            )
        return tuple(bindings), authenticated_actors

    def release_authorization_preflight(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> dict[str, Any]:
        """Non-mutating candidate-aware proof of release eligibility."""

        store = self._fresh_store()
        candidate, reviewed_hash = self._verified_release_candidate(
            store,
            generation_id=generation_id,
            candidate_state=candidate_state,
        )
        technical_binding = self._technical_release_binding(candidate)
        active = self._active_effective_decisions(
            self._stored_decisions(store),
            generation_id=generation_id,
            state_hash=reviewed_hash,
        )
        bindings, _actors = self._release_bindings_from_active(
            candidate=candidate,
            generation_id=generation_id,
            reviewed_hash=reviewed_hash,
            technical_binding=technical_binding,
            active=active,
        )
        return {
            "project_id": candidate.spec.project_id,
            "revision_id": candidate.spec.revision_id,
            "reviewed_generation_id": generation_id,
            "reviewed_generation_state_hash": reviewed_hash,
            "verified_state_id": candidate.id,
            "verified_state_hash": candidate.state_hash,
            "technical_release": technical_binding.model_dump(
                mode="json",
                exclude_none=False,
            ),
            "required_decisions": [
                binding.model_dump(mode="json", exclude_none=False)
                for binding in bindings
            ],
            "can_authorize_release": True,
        }

    @classmethod
    def _deterministic_authorization_id(
        cls,
        *,
        candidate: UniversalProjectState,
        generation_id: str,
        reviewed_hash: str,
        technical_binding: TechnicalReleaseBinding,
        bindings: tuple[ReleaseDecisionBinding, ...],
    ) -> str:
        digest = _canonical_hash(
            cls._authorization_id_material(
                candidate=candidate,
                generation_id=generation_id,
                reviewed_hash=reviewed_hash,
                technical_binding=technical_binding,
                bindings=bindings,
            )
        )
        return f"rel-{digest[:32]}"

    @staticmethod
    def _immutable_release_authorizations(
        store: StateStore,
    ) -> dict[
        str,
        tuple[ReleaseAuthorization, str, tuple[Any, ...]],
    ]:
        """Load authorizations only from hash-verified immutable generations."""

        found: dict[
            str,
            tuple[ReleaseAuthorization, str, tuple[Any, ...]],
        ] = {}
        for generation_id in store.generations():
            try:
                entities = tuple(store.verify_generation(generation_id))
            except (KeyError, ValueError) as exc:
                raise ApprovalIntegrityError(
                    f"release audit generation {generation_id!r} failed verification"
                ) from exc
            versions = [
                entity
                for entity in entities
                if isinstance(entity, Version)
                and entity.id == generation_id
            ]
            if len(versions) != 1:
                raise ApprovalIntegrityError(
                    f"release audit generation {generation_id!r} has no "
                    "unique version record"
                )
            version = versions[0]
            for authorization in (
                entity
                for entity in entities
                if isinstance(entity, ReleaseAuthorization)
                and entity.id in version.changed_entities
            ):
                if version.parent != authorization.reviewed_generation_id:
                    # A copied record on another branch is not an authority
                    # origin and cannot poison the legitimate baseline.
                    continue
                prior = found.get(authorization.id)
                if prior is None:
                    found[authorization.id] = (
                        authorization,
                        generation_id,
                        entities,
                    )
                    continue
                raise ApprovalIntegrityError(
                    "immutable generations contain multiple origins for "
                    f"release authorization {authorization.id!r}"
                )
        return found

    @staticmethod
    def _immutable_release_withdrawals(
        store: StateStore,
    ) -> dict[
        str,
        tuple[ReleaseAuthorizationWithdrawal, str, Version],
    ]:
        """Load withdrawal origins from hash-verified immutable generations."""

        found: dict[
            str,
            tuple[ReleaseAuthorizationWithdrawal, str, Version],
        ] = {}
        for generation_id in store.generations():
            try:
                entities = tuple(store.verify_generation(generation_id))
            except (KeyError, ValueError) as exc:
                raise ApprovalIntegrityError(
                    f"release audit generation {generation_id!r} failed "
                    "verification"
                ) from exc
            versions = [
                entity
                for entity in entities
                if isinstance(entity, Version)
                and entity.id == generation_id
            ]
            if len(versions) != 1:
                raise ApprovalIntegrityError(
                    f"release audit generation {generation_id!r} has no "
                    "unique version record"
                )
            version = versions[0]
            for withdrawal in (
                entity
                for entity in entities
                if isinstance(entity, ReleaseAuthorizationWithdrawal)
                and entity.id in version.changed_entities
            ):
                prior = found.get(withdrawal.id)
                if prior is None:
                    found[withdrawal.id] = (
                        withdrawal,
                        generation_id,
                        version,
                    )
                    continue
                raise ApprovalIntegrityError(
                    "immutable generations contain multiple origins for "
                    f"release withdrawal {withdrawal.id!r}"
                )
        return found

    @staticmethod
    def _verified_authorization_origin_delta(
        store: StateStore,
        *,
        authorization: ReleaseAuthorization,
        authorization_generation_id: str,
        origin_entities: tuple[Any, ...],
    ) -> tuple[frozenset[str], frozenset[str]]:
        """Verify the authorization origin changed only its exact evidence."""

        try:
            parent_entities = tuple(
                store.verify_generation(
                    authorization.reviewed_generation_id
                )
            )
        except (KeyError, ValueError) as exc:
            raise ApprovalIntegrityError(
                "release authorization parent generation failed verification"
            ) from exc
        parent_by_id = {entity.id: entity for entity in parent_entities}
        origin_by_id = {entity.id: entity for entity in origin_entities}
        deleted_ids = sorted(set(parent_by_id) - set(origin_by_id))
        rewritten_ids = sorted(
            entity_id
            for entity_id in set(parent_by_id) & set(origin_by_id)
            if parent_by_id[entity_id].model_dump(
                mode="json",
                exclude_none=False,
            )
            != origin_by_id[entity_id].model_dump(
                mode="json",
                exclude_none=False,
            )
        )
        if deleted_ids or rewritten_ids:
            raise ApprovalIntegrityError(
                "release authorization origin deleted or rewrote parent "
                f"evidence: deleted={deleted_ids!r}, "
                f"rewritten={rewritten_ids!r}"
            )

        new_ids = set(origin_by_id) - set(parent_by_id)
        if origin_by_id.get(authorization.id) != authorization:
            raise ApprovalIntegrityError(
                "release authorization origin lacks its exact authorization"
            )
        origin_version = origin_by_id.get(
            authorization_generation_id
        )
        if (
            not isinstance(origin_version, Version)
            or origin_version.parent
            != authorization.reviewed_generation_id
        ):
            raise ApprovalIntegrityError(
                "release authorization origin has the wrong parent"
            )
        try:
            reviewed_sequence = int(
                authorization.reviewed_generation_id.rsplit("-", 1)[-1]
            )
            origin_sequence = int(
                authorization_generation_id.rsplit("-", 1)[-1]
            )
        except ValueError as exc:
            raise ApprovalIntegrityError(
                "release authorization origin has a non-canonical version ID"
            ) from exc
        if origin_sequence <= reviewed_sequence:
            raise ApprovalIntegrityError(
                "release authorization origin does not advance generation "
                "chronology"
            )
        intervening_generations: list[str] = []
        for generation_id in store.generations():
            try:
                sequence = int(generation_id.rsplit("-", 1)[-1])
            except ValueError as exc:
                raise ApprovalIntegrityError(
                    "release audit contains a non-canonical generation ID"
                ) from exc
            if reviewed_sequence < sequence < origin_sequence:
                intervening_generations.append(generation_id)
        if intervening_generations:
            raise ApprovalIntegrityError(
                "release authorization origin bypasses compare-and-swap "
                f"chronology: {intervening_generations!r}"
            )
        _verified_publication_time(
            record_time=authorization.authorized_at,
            version_time=origin_version.created_at,
            record_label="release authorization",
        )
        manifest = store.generation_manifest(
            authorization_generation_id
        )
        if (
            manifest is None
            or manifest.get("state_hash")
            != origin_version.state_hash
        ):
            raise ApprovalIntegrityError(
                "release authorization origin has inconsistent state hashes"
            )

        record_ids = new_ids - {authorization_generation_id}
        expected_changed_ids = sorted(record_ids)
        if origin_version.changed_entities != expected_changed_ids:
            raise ApprovalIntegrityError(
                "release authorization origin changed-entity declaration "
                "does not match its exact delta"
            )
        if authorization.id not in record_ids:
            raise ApprovalIntegrityError(
                "release authorization origin does not declare its receipt"
            )
        new_decision_ids: set[str] = set()
        for entity_id in record_ids - {authorization.id}:
            entity = origin_by_id[entity_id]
            if not isinstance(entity, ApprovalDecision) or not entity.effective_for(
                generation=authorization.reviewed_generation_id,
                state_hash=authorization.reviewed_generation_state_hash,
            ):
                raise ApprovalIntegrityError(
                    "release authorization origin contains an unrelated "
                    f"entity {entity_id!r}"
                )
            new_decision_ids.add(entity_id)
        return frozenset(new_decision_ids), frozenset(parent_by_id)

    @staticmethod
    def _verify_withdrawal_origin_delta(
        store: StateStore,
        *,
        withdrawal: ReleaseAuthorizationWithdrawal,
        withdrawal_generation_id: str,
        version: Version,
    ) -> None:
        """Verify a withdrawal origin only appends its exact durable records."""

        if version.parent is None:
            raise ApprovalIntegrityError(
                "release withdrawal origin has no immutable parent"
            )
        try:
            parent_sequence = int(
                version.parent.rsplit("-", 1)[-1]
            )
            origin_sequence = int(
                withdrawal_generation_id.rsplit("-", 1)[-1]
            )
        except ValueError as exc:
            raise ApprovalIntegrityError(
                "release withdrawal origin has a non-canonical version ID"
            ) from exc
        if origin_sequence <= parent_sequence:
            raise ApprovalIntegrityError(
                "release withdrawal origin does not advance generation "
                "chronology"
            )
        intervening_generations: list[str] = []
        for generation_id in store.generations():
            try:
                sequence = int(generation_id.rsplit("-", 1)[-1])
            except ValueError as exc:
                raise ApprovalIntegrityError(
                    "release audit contains a non-canonical generation ID"
                ) from exc
            if parent_sequence < sequence < origin_sequence:
                intervening_generations.append(generation_id)
        if intervening_generations:
            raise ApprovalIntegrityError(
                "release withdrawal origin bypasses compare-and-swap "
                f"chronology: {intervening_generations!r}"
            )
        try:
            parent_entities = tuple(
                store.verify_generation(version.parent)
            )
            origin_entities = tuple(
                store.verify_generation(withdrawal_generation_id)
            )
        except (KeyError, ValueError) as exc:
            raise ApprovalIntegrityError(
                "release withdrawal origin generation failed verification"
            ) from exc
        parent_by_id = {entity.id: entity for entity in parent_entities}
        origin_by_id = {entity.id: entity for entity in origin_entities}
        deleted_ids = sorted(set(parent_by_id) - set(origin_by_id))
        rewritten_ids = sorted(
            entity_id
            for entity_id in set(parent_by_id) & set(origin_by_id)
            if parent_by_id[entity_id].model_dump(
                mode="json",
                exclude_none=False,
            )
            != origin_by_id[entity_id].model_dump(
                mode="json",
                exclude_none=False,
            )
        )
        if deleted_ids or rewritten_ids:
            raise ApprovalIntegrityError(
                "release withdrawal origin deleted or rewrote parent "
                f"evidence: deleted={deleted_ids!r}, "
                f"rewritten={rewritten_ids!r}"
            )
        if origin_by_id.get(withdrawal.id) != withdrawal:
            raise ApprovalIntegrityError(
                "release withdrawal origin lacks its exact withdrawal"
            )
        origin_version = origin_by_id.get(withdrawal_generation_id)
        manifest = store.generation_manifest(withdrawal_generation_id)
        if (
            origin_version != version
            or manifest is None
            or manifest.get("state_hash") != version.state_hash
        ):
            raise ApprovalIntegrityError(
                "release withdrawal origin has inconsistent version state"
            )
        _verified_publication_time(
            record_time=withdrawal.effective_at,
            version_time=version.created_at,
            record_label="release withdrawal",
        )

        new_ids = set(origin_by_id) - set(parent_by_id)
        record_ids = new_ids - {withdrawal_generation_id}
        if version.changed_entities != sorted(record_ids):
            raise ApprovalIntegrityError(
                "release withdrawal origin changed-entity declaration does "
                "not match its exact delta"
            )
        if withdrawal.id not in record_ids:
            raise ApprovalIntegrityError(
                "release withdrawal origin does not declare its record"
            )
        for entity_id in record_ids - {withdrawal.id}:
            if not isinstance(origin_by_id[entity_id], ApprovalDecision):
                raise ApprovalIntegrityError(
                    "release withdrawal origin contains an unrelated entity "
                    f"{entity_id!r}"
                )

    @staticmethod
    def _immutable_lineage_authentication_records(
        store: StateStore,
        *,
        version: Version,
    ) -> tuple[
        ApprovalDecision | ReleaseAuthorizationWithdrawal,
        ...,
    ]:
        """Load stable authentication records only from the origin ancestry."""

        generation_ids = list(version.generation_ancestry)
        if (
            version.parent is not None
            and version.parent not in generation_ids
        ):
            generation_ids.append(version.parent)
        records: dict[
            str,
            ApprovalDecision | ReleaseAuthorizationWithdrawal,
        ] = {}
        for generation_id in generation_ids:
            try:
                entities = store.verify_generation(generation_id)
            except (KeyError, ValueError) as exc:
                raise ApprovalIntegrityError(
                    "release authority ancestry generation failed "
                    f"verification: {generation_id!r}"
                ) from exc
            for entity in entities:
                if not isinstance(
                    entity,
                    (
                        ApprovalDecision,
                        ReleaseAuthorizationWithdrawal,
                    ),
                ):
                    continue
                prior = records.get(entity.id)
                if prior is not None and prior != entity:
                    raise ApprovalIntegrityError(
                        "release authority ancestry rewrites immutable "
                        f"authentication record {entity.id!r}"
                    )
                records[entity.id] = entity
        return tuple(
            records[record_id]
            for record_id in sorted(records)
        )

    @staticmethod
    def _changed_entity_ids_since_generation(
        store: StateStore,
        generation_id: str,
    ) -> list[str]:
        """Describe every mutable-head difference sealed by the next commit."""

        reviewed = {
            entity.id: entity.model_dump(mode="json", exclude_none=False)
            for entity in store.verify_generation(generation_id)
        }
        current = {
            entity.id: entity.model_dump(mode="json", exclude_none=False)
            for entity in store.all_entities()
        }
        return sorted(
            entity_id
            for entity_id in set(reviewed) | set(current)
            if reviewed.get(entity_id) != current.get(entity_id)
        )

    @classmethod
    def _verified_release_candidate(
        cls,
        store: StateStore,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> tuple[UniversalProjectState, str]:
        """Return the exact VERIFIED state contained by one immutable generation."""

        # Re-parse mutable/open-contract input before comparing it with durable
        # bytes.  This catches stale state hashes and shallow post-validation
        # mutation before any authorization record can be written.
        try:
            candidate = UniversalProjectState.model_validate(
                candidate_state.model_dump(mode="json", exclude_none=False)
            )
        except ValueError as exc:
            raise StaleApprovalDecisionError(
                "release candidate state is not a valid immutable baseline"
            ) from exc
        if candidate.spec.release_state is not ReleaseState.VERIFIED:
            raise ApprovalGateError(
                "release authorization requires the exact VERIFIED project baseline"
            )

        manifest = store.generation_manifest(generation_id)
        if manifest is None or not isinstance(manifest.get("state_hash"), str):
            raise StaleApprovalDecisionError(
                f"generation {generation_id!r} is not a complete generation"
            )
        reviewed_hash = cls._reviewed_state_hash(
            store,
            generation_id=generation_id,
            supplied_state_hash=manifest["state_hash"],
        )
        try:
            entities = store.verify_generation(generation_id)
        except (KeyError, ValueError) as exc:
            raise StaleApprovalDecisionError(
                f"generation {generation_id!r} is not a verified immutable generation"
            ) from exc
        matches = [
            entity
            for entity in entities
            if isinstance(entity, UniversalProjectState)
            and entity.id == candidate.id
            and entity.spec.project_id == candidate.spec.project_id
            and entity.spec.revision_id == candidate.spec.revision_id
            and entity.state_hash == candidate.state_hash
        ]
        if len(matches) != 1 or (
            matches[0].model_dump(mode="json", exclude_none=False)
            != candidate.model_dump(mode="json", exclude_none=False)
        ):
            raise StaleApprovalDecisionError(
                "reviewed generation does not contain the exact VERIFIED release baseline"
            )
        return candidate, reviewed_hash

    def _technical_release_binding(
        self,
        candidate: UniversalProjectState,
    ) -> TechnicalReleaseBinding:
        """Derive technical release truth from a host-trusted lifecycle engine."""

        from .engineering_lifecycle import UniversalLifecycleEngine

        if type(self._lifecycle_engine) is not UniversalLifecycleEngine:
            raise ApprovalIntegrityError(
                "release authorization lifecycle verifier is not the "
                "canonical host-owned implementation"
            )
        try:
            checkpoint = UniversalLifecycleEngine.authenticated_production_release_checkpoint(
                self._lifecycle_engine,
                candidate,
            )
        except (TypeError, ValueError) as exc:
            raise ApprovalGateError(
                "release baseline lacks an authenticated completed production "
                "release checkpoint"
            ) from exc
        if not isinstance(checkpoint, LifecycleCheckpoint):
            raise ApprovalIntegrityError(
                "lifecycle verifier returned a non-canonical release checkpoint"
            )
        return TechnicalReleaseBinding(
            kind="production_release_checkpoint",
            record_id=checkpoint.id,
            content_hash=engineering_fingerprint(checkpoint),
            evaluator_trust_policy_hash=(
                self._lifecycle_engine.trust_policy_hash
            ),
        )

    @classmethod
    def _active_effective_decisions(
        cls,
        decisions: Iterable[ApprovalDecision],
        *,
        generation_id: str,
        state_hash: str,
    ) -> list[ApprovalDecision]:
        matching = sorted(
            (
                decision
                for decision in decisions
                if decision.effective_for(
                    generation=generation_id,
                    state_hash=state_hash,
                )
            ),
            key=lambda item: (item.recorded_at, item.id),
        )
        by_id = {decision.id: decision for decision in matching}
        superseded_ids: set[str] = set()
        for decision in matching:
            if decision.supersedes is None:
                continue
            prior = by_id.get(decision.supersedes)
            if prior is None:
                raise ApprovalIntegrityError(
                    f"decision {decision.id!r} supersedes a non-effective decision"
                )
            if _decision_identity(prior) != _decision_identity(decision):
                raise ApprovalIntegrityError(
                    f"decision {decision.id!r} changes identity while superseding"
                )
            if prior.id in superseded_ids:
                raise ApprovalIntegrityError(f"decision {prior.id!r} is superseded more than once")
            superseded_ids.add(prior.id)

        active = [decision for decision in matching if decision.id not in superseded_ids]
        seen_gates: set[str] = set()
        waived_checks: set[str] = set()
        for decision in active:
            if decision.gate == "waiver_deviation":
                overlap = waived_checks & set(decision.covered_checks)
                if overlap:
                    raise ApprovalIntegrityError(
                        f"multiple active waivers cover checks {sorted(overlap)!r}"
                    )
                waived_checks.update(decision.covered_checks)
                continue
            if decision.gate in seen_gates:
                raise ApprovalIntegrityError(
                    f"multiple active decisions exist for gate {decision.gate!r}"
                )
            seen_gates.add(decision.gate)
        return active

    @staticmethod
    def _release_decision_dependency_closure(
        decisions: Iterable[ApprovalDecision],
        bindings: Iterable[ReleaseDecisionBinding],
    ) -> tuple[ApprovalDecision, ...]:
        """Return exactly the bound decisions and immutable supersession chain."""

        by_id = {decision.id: decision for decision in decisions}
        pending = [
            binding.decision_id
            for binding in bindings
        ]
        selected: dict[str, ApprovalDecision] = {}
        while pending:
            decision_id = pending.pop()
            if decision_id in selected:
                continue
            decision = by_id.get(decision_id)
            if decision is None:
                raise ApprovalIntegrityError(
                    "release decision dependency closure is incomplete: "
                    f"{decision_id!r}"
                )
            selected[decision_id] = decision
            if decision.supersedes is not None:
                pending.append(decision.supersedes)
        return tuple(
            sorted(
                selected.values(),
                key=lambda item: (item.recorded_at, item.id),
            )
        )

    def record_decision(
        self,
        approval: ApprovalDecision | Mapping[str, Any] | None = None,
        *,
        generation_id: str,
        state_hash: str,
        decision_id: str | None = None,
        gate: ApprovalGate | None = None,
        decision: DecisionOutcome | None = None,
        actor_id: str | None = None,
        actor_kind: str = "human",
        rationale: str | None = None,
        recorded_at: str | None = None,
        affected_entities: Iterable[str] = (),
        affected_artifact_hashes: Iterable[str] = (),
        covered_checks: Iterable[str] = (),
        supersedes: str | None = None,
    ) -> ApprovalDecision:
        """Record a decision or exact idempotent replay.

        Passing an existing canonical decision is useful at process/API
        boundaries: ``generation_id`` and ``state_hash`` are treated as the
        current reviewed context, so a stale object is rejected before any
        store mutation.  Otherwise the keyword fields build a fresh canonical
        decision bound to that same context.
        """

        if approval is not None:
            builder_values = (
                decision_id,
                gate,
                decision,
                actor_id,
                rationale,
                recorded_at,
                supersedes,
            )
            if any(value is not None for value in builder_values) or any(
                (tuple(affected_entities), tuple(affected_artifact_hashes), tuple(covered_checks))
            ):
                raise ApprovalGateError(
                    "canonical approval input cannot be mixed with decision fields"
                )
            payload = (
                dict(approval)
                if isinstance(approval, Mapping)
                else approval.model_dump(mode="json")
            )
            if payload.get("actor_kind", "human") != "human":
                raise ApprovalActorError("formal approval decisions are human-only")
            canonical = ApprovalDecision.model_validate(payload)
        else:
            if actor_kind != "human":
                raise ApprovalActorError("formal approval decisions are human-only")
            if gate is None or decision is None or actor_id is None or rationale is None:
                raise ApprovalGateError("gate, decision, actor_id, and rationale are required")
            entity_ids = _stable_strings(
                affected_entities,
                field_name="affected_entities",
            )
            artifact_hashes = sorted(
                _normalize_sha256(value, field_name="affected artifact hash")
                for value in _stable_strings(
                    affected_artifact_hashes,
                    field_name="affected_artifact_hashes",
                )
            )
            checks = _stable_strings(covered_checks, field_name="covered_checks")
            # The reviewed hash is filled after the generation is verified
            # under the store lock below.
            canonical = None

        with self._publication_lock():
            store = self._fresh_store()
            reviewed_hash = self._reviewed_state_hash(
                store,
                generation_id=generation_id,
                supplied_state_hash=state_hash,
            )

            if canonical is None:
                canonical = ApprovalDecision(
                    id=decision_id or f"apv-{uuid.uuid4().hex}",
                    gate=gate,
                    decision=decision,
                    generation=generation_id,
                    state_hash=reviewed_hash,
                    affected_entities=entity_ids,
                    affected_artifact_hashes=artifact_hashes,
                    covered_checks=checks,
                    actor_id=actor_id,
                    actor_kind=cast(Literal["human"], actor_kind),
                    rationale=rationale,
                    recorded_at=recorded_at or self._now_text(),
                    supersedes=supersedes,
                )
            elif not canonical.effective_for(
                generation=generation_id,
                state_hash=reviewed_hash,
            ):
                raise StaleApprovalDecisionError(
                    "approval decision is stale for the reviewed generation/state hash"
                )

            # Re-parse even canonical model input.  ApprovalDecision is frozen,
            # but its list fields are shallowly mutable; reparsing catches a
            # stale decision_hash before persistence.
            canonical = ApprovalDecision.model_validate(canonical.model_dump(mode="json"))
            if canonical.gate == "waiver_deviation" and canonical.decision != "waived":
                raise ApprovalGateError(
                    "waiver_deviation records must be explicit named-check waivers"
                )

            if store.exists(canonical.id):
                existing = store.load(canonical.id)
                if isinstance(existing, ApprovalDecision) and _same_decision(existing, canonical):
                    return existing
                raise ImmutableApprovalDecisionError(
                    f"approval decision {canonical.id!r} is immutable"
                )
            if canonical.actor_attestation is not None:
                self._authenticate_actor_decision(canonical)
                self._assert_authentication_event_unused(
                    store,
                    attestation=canonical.actor_attestation,
                    record_id=canonical.id,
                )

            all_decisions = self._stored_decisions(store)
            active = self._active_effective_decisions(
                all_decisions,
                generation_id=generation_id,
                state_hash=reviewed_hash,
            )
            active_by_id = {item.id: item for item in active}

            if (
                canonical.gate == "final_release"
                and canonical.decision == "approved"
            ):
                prerequisite_gates = REQUIRED_RELEASE_GATES[:-1]
                approved_gates = {
                    item.gate
                    for item in active
                    if item.gate != "waiver_deviation" and item.decision == "approved"
                }
                missing = [gate for gate in prerequisite_gates if gate not in approved_gates]
                if missing:
                    raise ApprovalGateError(
                        f"final_release requires prior explicit approvals for {missing!r}"
                    )
                context = canonical.final_release_context
                if canonical.actor_attestation is None:
                    context = None
                else:
                    if context is None:
                        raise ApprovalGateError(
                            "issuer-authenticated final_release approval "
                            "requires the exact signed release context"
                        )
                if context is None:
                    # Legacy unsigned decisions remain readable and useful as
                    # advisory workflow records, but can never authorize.
                    pass
                else:
                    generation_candidates = [
                        entity
                        for entity in store.verify_generation(generation_id)
                        if isinstance(entity, UniversalProjectState)
                        and entity.id == context.verified_state_id
                        and entity.spec.project_id == context.project_id
                        and entity.spec.revision_id == context.revision_id
                        and entity.state_hash == context.verified_state_hash
                    ]
                    if len(generation_candidates) != 1:
                        raise StaleApprovalDecisionError(
                            "final_release context does not identify one exact "
                            "reviewed project state"
                        )
                    candidate, candidate_reviewed_hash = (
                        self._verified_release_candidate(
                            store,
                            generation_id=generation_id,
                            candidate_state=generation_candidates[0],
                        )
                    )
                    technical_binding = self._technical_release_binding(
                        candidate
                    )
                    expected_context = (
                        self._final_release_context_from_active(
                            candidate=candidate,
                            generation_id=generation_id,
                            reviewed_hash=candidate_reviewed_hash,
                            technical_binding=technical_binding,
                            active=active,
                        )
                    )
                    if context != expected_context:
                        raise StaleApprovalDecisionError(
                            "final_release signature does not bind the active "
                            "prerequisite decisions and technical baseline"
                        )
                    self._authenticate_actor_decision(
                        canonical,
                        required_role=RELEASE_AUTHORIZATION_ROLE_BY_GATE[
                            "final_release"
                        ],
                        required_scopes=(
                            f"project:{candidate.spec.project_id}",
                            "approval-gate:final_release",
                        ),
                    )

            if canonical.supersedes is not None:
                prior = active_by_id.get(canonical.supersedes)
                if prior is None:
                    raise ImmutableApprovalDecisionError(
                        "supersedes must name an active decision for this generation"
                    )
                if _decision_identity(prior) != _decision_identity(canonical):
                    raise ImmutableApprovalDecisionError(
                        "a superseding decision must retain the same gate/check identity"
                    )

            if canonical.gate == "waiver_deviation":
                overlaps = [
                    item
                    for item in active
                    if item.gate == "waiver_deviation"
                    and set(item.covered_checks) & set(canonical.covered_checks)
                ]
                allowed_prior = (
                    {canonical.supersedes} if canonical.supersedes is not None else set()
                )
                if {item.id for item in overlaps} != allowed_prior:
                    raise DuplicateApprovalDecisionError(
                        "named checks already have an active waiver"
                    )
            else:
                same_gate = [item for item in active if item.gate == canonical.gate]
                allowed_prior = (
                    {canonical.supersedes} if canonical.supersedes is not None else set()
                )
                if {item.id for item in same_gate} != allowed_prior:
                    raise DuplicateApprovalDecisionError(
                        f"gate {canonical.gate!r} already has an active decision"
                    )

            store.save(canonical)
            return canonical

    def record_waiver(
        self,
        *,
        generation_id: str,
        state_hash: str,
        covered_checks: Iterable[str],
        actor_id: str,
        rationale: str,
        decision_id: str | None = None,
        recorded_at: str | None = None,
        affected_entities: Iterable[str] = (),
        affected_artifact_hashes: Iterable[str] = (),
        supersedes: str | None = None,
    ) -> ApprovalDecision:
        """Persist a named-check waiver without changing any gate result."""

        return self.record_decision(
            generation_id=generation_id,
            state_hash=state_hash,
            decision_id=decision_id,
            gate="waiver_deviation",
            decision="waived",
            actor_id=actor_id,
            rationale=rationale,
            recorded_at=recorded_at,
            affected_entities=affected_entities,
            affected_artifact_hashes=affected_artifact_hashes,
            covered_checks=covered_checks,
            supersedes=supersedes,
        )

    def effective_decisions(
        self,
        *,
        generation_id: str,
        state_hash: str,
        include_superseded: bool = False,
    ) -> list[ApprovalDecision]:
        """Load persisted decisions effective for one reviewed generation."""

        store = self._fresh_store()
        reviewed_hash = self._reviewed_state_hash(
            store,
            generation_id=generation_id,
            supplied_state_hash=state_hash,
        )
        decisions = self._stored_decisions(store)
        if include_superseded:
            return [
                item
                for item in decisions
                if item.effective_for(
                    generation=generation_id,
                    state_hash=reviewed_hash,
                )
            ]
        return self._active_effective_decisions(
            decisions,
            generation_id=generation_id,
            state_hash=reviewed_hash,
        )

    def effective_gate_decision(
        self,
        gate: ApprovalGate,
        *,
        generation_id: str,
        state_hash: str,
    ) -> ApprovalDecision | None:
        """Return the one active approval/rejection for ``gate``."""

        if gate == "waiver_deviation":
            raise ApprovalGateError(
                "waiver_deviation may have multiple records; use effective_waivers()"
            )
        if gate not in _APPROVAL_GATES:
            raise ApprovalGateError(f"unknown approval gate {gate!r}")
        return next(
            (
                item
                for item in self.effective_decisions(
                    generation_id=generation_id,
                    state_hash=state_hash,
                )
                if item.gate == gate
            ),
            None,
        )

    def effective_waivers(
        self,
        *,
        generation_id: str,
        state_hash: str,
        check_name: str | None = None,
    ) -> list[ApprovalDecision]:
        """Return waiver metadata, optionally restricted to one named check."""

        waivers = [
            item
            for item in self.effective_decisions(
                generation_id=generation_id,
                state_hash=state_hash,
            )
            if item.gate == "waiver_deviation"
        ]
        if check_name is not None:
            waivers = [item for item in waivers if check_name in item.covered_checks]
        return waivers

    def release_status(
        self,
        *,
        generation_id: str,
        state_hash: str,
        required_gates: Iterable[ApprovalGate] = (),
    ) -> dict[str, Any]:
        """Evaluate final release without ever converting waivers into passes."""

        extra_gates = _stable_strings(required_gates, field_name="required_gates")
        invalid = [
            gate
            for gate in extra_gates
            if gate not in _APPROVAL_GATES or gate == "waiver_deviation"
        ]
        if invalid:
            raise ApprovalGateError(f"invalid release gates: {invalid!r}")
        gates = list(REQUIRED_RELEASE_GATES)
        gates.extend(gate for gate in extra_gates if gate not in gates)

        store = self._fresh_store()
        reviewed_hash = self._reviewed_state_hash(
            store,
            generation_id=generation_id,
            supplied_state_hash=state_hash,
        )
        active = self._active_effective_decisions(
            self._stored_decisions(store),
            generation_id=generation_id,
            state_hash=reviewed_hash,
        )
        approvals = {item.gate: item for item in active if item.gate != "waiver_deviation"}
        waivers = [item for item in active if item.gate == "waiver_deviation"]

        gate_status: dict[str, dict[str, Any]] = {}
        blocking: list[str] = []
        unauthenticated: list[str] = []
        for gate in gates:
            approval = approvals.get(gate)
            status = approval.decision if approval is not None else "missing"
            satisfied = status == "approved"
            authenticated = bool(
                approval is not None
                and self._actor_decision_is_authenticated(approval)
            )
            if not satisfied:
                blocking.append(gate)
            if not authenticated:
                unauthenticated.append(gate)
            gate_status[gate] = {
                "status": status,
                "satisfied": satisfied,
                "actor_authenticated": authenticated,
                "decision_id": approval.id if approval is not None else None,
                "waiver_ids": [waiver.id for waiver in waivers if gate in waiver.covered_checks],
            }

        all_required_decisions_approved = not blocking
        return {
            "generation_id": generation_id,
            "state_hash": reviewed_hash,
            "required_gates": gates,
            "gates": gate_status,
            "waivers": [
                {
                    "decision_id": waiver.id,
                    "covered_checks": list(waiver.covered_checks),
                    "decision_hash": waiver.decision_hash,
                }
                for waiver in waivers
            ],
            "blocking_gates": blocking,
            "unauthenticated_gates": unauthenticated,
            "all_required_decisions_approved": (
                all_required_decisions_approved
            ),
        }

    def all_required_decisions_approved(
        self,
        *,
        generation_id: str,
        state_hash: str,
        required_gates: Iterable[ApprovalGate] = (),
    ) -> bool:
        """Return advisory decision completeness, never release authority."""

        return bool(
            self.release_status(
                generation_id=generation_id,
                state_hash=state_hash,
                required_gates=required_gates,
            )["all_required_decisions_approved"]
        )

    def _validated_release_withdrawal_origins(
        self,
        store: StateStore,
        *,
        authorization: ReleaseAuthorization,
        authorization_generation_id: str,
    ) -> tuple[
        tuple[ReleaseAuthorizationWithdrawal, str, Version],
        ...,
    ]:
        matches: list[
            tuple[ReleaseAuthorizationWithdrawal, str, Version]
        ] = []
        for withdrawal, withdrawal_generation_id, version in (
            self._immutable_release_withdrawals(store).values()
        ):
            if (
                withdrawal.authorization_id != authorization.id
                or withdrawal.authorization_hash
                != authorization.authorization_hash
            ):
                continue
            if authorization_generation_id not in {
                version.parent,
                *version.generation_ancestry,
            }:
                # A sibling-branch copy cannot revoke this authorization.
                continue
            self._verify_withdrawal_origin_delta(
                store,
                withdrawal=withdrawal,
                withdrawal_generation_id=withdrawal_generation_id,
                version=version,
            )
            if (
                withdrawal.project_id != authorization.project_id
                or withdrawal.revision_id != authorization.revision_id
            ):
                raise ApprovalIntegrityError(
                    "release withdrawal does not match the authorization "
                    "project baseline"
                )
            attestation = withdrawal.actor_attestation
            if attestation is None:
                raise ApprovalIntegrityError(
                    "immutable release withdrawal lacks issuer authentication"
                )
            self._authenticate_actor_attestation(
                attestation,
                record_label=f"release withdrawal {withdrawal.id!r}",
                required_role=RELEASE_AUTHORIZATION_ROLE_BY_GATE[
                    "final_release"
                ],
                required_scopes=(
                    f"project:{authorization.project_id}",
                    f"release-authorization:{authorization.id}",
                    "release-withdrawal",
                ),
                effective_at=version.created_at,
            )
            origin_decisions = tuple(
                entity
                for entity in store.verify_generation(
                    withdrawal_generation_id
                )
                if isinstance(entity, ApprovalDecision)
            )
            self._assert_record_authentication_events_unique(
                (
                    *self._immutable_lineage_authentication_records(
                        store,
                        version=version,
                    ),
                    *origin_decisions,
                    withdrawal,
                )
            )
            matches.append((withdrawal, withdrawal_generation_id, version))
        return tuple(
            sorted(
                matches,
                key=lambda item: (item[0].effective_at, item[0].id),
            )
        )

    def _validated_release_withdrawals(
        self,
        store: StateStore,
        *,
        authorization: ReleaseAuthorization,
        authorization_generation_id: str,
    ) -> tuple[ReleaseAuthorizationWithdrawal, ...]:
        """Return validated withdrawals without their provenance metadata."""

        return tuple(
            withdrawal
            for withdrawal, _, _ in self._validated_release_withdrawal_origins(
                store,
                authorization=authorization,
                authorization_generation_id=authorization_generation_id,
            )
        )

    def verified_release_authority_audit(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> VerifiedReleaseAuthorityAudit:
        """Return verified authority and the exact immutable origin versions."""

        store = self._fresh_store()
        candidate, reviewed_hash = self._verified_release_candidate(
            store,
            generation_id=generation_id,
            candidate_state=candidate_state,
        )
        technical_binding = self._technical_release_binding(candidate)
        baseline = (
            candidate.spec.project_id,
            candidate.spec.revision_id,
            generation_id,
            candidate.state_hash,
        )
        matches = [
            record
            for record in self._immutable_release_authorizations(store).values()
            if self._authorization_baseline(record[0]) == baseline
        ]
        if not matches:
            return VerifiedReleaseAuthorityAudit(
                authorization=None,
                authorization_generation_id=None,
                authorization_version=None,
                withdrawal=None,
                withdrawal_generation_id=None,
                withdrawal_version=None,
            )
        if len(matches) != 1:
            raise ApprovalIntegrityError(
                "immutable audit contains multiple authorizations for the exact "
                "release baseline"
            )
        authorization, authorization_generation_id, entities = matches[0]
        if (
            authorization.reviewed_generation_state_hash != reviewed_hash
            or authorization.verified_state_id != candidate.id
            or authorization.technical_release != technical_binding
        ):
            raise ApprovalIntegrityError(
                "immutable release authorization does not match its exact "
                "technical baseline"
            )
        deterministic_id = self._deterministic_authorization_id(
            candidate=candidate,
            generation_id=generation_id,
            reviewed_hash=reviewed_hash,
            technical_binding=technical_binding,
            bindings=authorization.required_decisions,
        )
        if authorization.id != deterministic_id:
            raise ApprovalIntegrityError(
                "immutable release authorization ID is not the canonical "
                "deterministic receipt ID"
            )
        authorization_versions = [
            entity
            for entity in entities
            if isinstance(entity, Version)
            and entity.id == authorization_generation_id
        ]
        if len(authorization_versions) != 1 or generation_id not in {
            authorization_versions[0].parent,
            *authorization_versions[0].generation_ancestry,
        }:
            raise ApprovalIntegrityError(
                "release authorization generation does not descend from its "
                "reviewed generation"
            )
        (
            origin_new_decision_ids,
            origin_parent_ids,
        ) = self._verified_authorization_origin_delta(
            store,
            authorization=authorization,
            authorization_generation_id=authorization_generation_id,
            origin_entities=entities,
        )
        decision_records = [
            entity
            for entity in entities
            if isinstance(entity, ApprovalDecision)
        ]
        decisions = {
            entity.id: entity
            for entity in decision_records
        }
        active = self._active_effective_decisions(
            decision_records,
            generation_id=generation_id,
            state_hash=reviewed_hash,
        )
        active_release_ids = {
            decision.gate: decision.id
            for decision in active
            if decision.gate in REQUIRED_RELEASE_GATES
        }
        authenticated_actors: dict[
            ApprovalGate,
            ApprovalActorAttestation,
        ] = {}
        for binding in authorization.required_decisions:
            decision = decisions.get(binding.decision_id)
            if (
                decision is None
                or decision.gate != binding.gate
                or decision.decision != "approved"
                or decision.decision_hash != binding.decision_hash
                or not decision.effective_for(
                    generation=generation_id,
                    state_hash=reviewed_hash,
                )
                or active_release_ids.get(binding.gate) != binding.decision_id
            ):
                raise ApprovalIntegrityError(
                    f"release authorization decision {binding.decision_id!r} "
                    "is absent or does not match its immutable binding"
                )
            authenticated_actors[binding.gate] = (
                self._authenticate_actor_decision(
                    decision,
                    required_role=RELEASE_AUTHORIZATION_ROLE_BY_GATE[
                        binding.gate
                    ],
                    required_scopes=(
                        f"project:{candidate.spec.project_id}",
                        f"approval-gate:{binding.gate}",
                    ),
                    effective_at=authorization_versions[0].created_at,
                )
            )
        dependency_closure = self._release_decision_dependency_closure(
            decision_records,
            authorization.required_decisions,
        )
        expected_new_decision_ids = {
            decision.id
            for decision in dependency_closure
            if decision.id not in origin_parent_ids
        }
        if origin_new_decision_ids != expected_new_decision_ids:
            raise ApprovalIntegrityError(
                "release authorization origin decision delta is not the "
                "exact bound dependency closure"
            )
        lineage_authentication_records = (
            self._immutable_lineage_authentication_records(
                store,
                version=authorization_versions[0],
            )
        )
        final_binding = authorization.required_decisions[-1]
        final_decision = decisions.get(final_binding.decision_id)
        expected_final_context = FinalReleaseDecisionContext(
            policy_id=authorization.policy_id,
            policy_version=authorization.policy_version,
            project_id=authorization.project_id,
            revision_id=authorization.revision_id,
            reviewed_generation_id=authorization.reviewed_generation_id,
            reviewed_generation_state_hash=(
                authorization.reviewed_generation_state_hash
            ),
            verified_state_id=authorization.verified_state_id,
            verified_state_hash=authorization.verified_state_hash,
            technical_release=authorization.technical_release,
            prerequisite_decisions=(
                authorization.required_decisions[:-1]
            ),
        )
        if (
            final_decision is None
            or final_decision.final_release_context
            != expected_final_context
        ):
            raise ApprovalIntegrityError(
                "immutable final-release decision does not authenticate the "
                "authorization aggregate"
            )
        final_actor = authenticated_actors["final_release"].subject_id
        if final_actor in {
            attestation.subject_id
            for gate, attestation in authenticated_actors.items()
            if gate != "final_release"
        }:
            raise ApprovalIntegrityError(
                "immutable release authorization violates separation of duties"
            )
        validated_withdrawal_origins = (
            self._validated_release_withdrawal_origins(
                store,
                authorization=authorization,
                authorization_generation_id=authorization_generation_id,
            )
        )
        if len(validated_withdrawal_origins) > 1:
            raise ApprovalIntegrityError(
                "immutable audit contains multiple withdrawals for the exact "
                "release authorization"
            )
        validated_withdrawals = tuple(
            withdrawal
            for withdrawal, _, _ in validated_withdrawal_origins
        )
        self._assert_record_authentication_events_unique(
            (
                *lineage_authentication_records,
                *dependency_closure,
                *validated_withdrawals,
            )
        )
        authorization_version = authorization_versions[0]
        if not validated_withdrawal_origins:
            return VerifiedReleaseAuthorityAudit(
                authorization=authorization,
                authorization_generation_id=authorization_generation_id,
                authorization_version=authorization_version,
                withdrawal=None,
                withdrawal_generation_id=None,
                withdrawal_version=None,
            )
        withdrawal, withdrawal_generation_id, withdrawal_version = (
            validated_withdrawal_origins[0]
        )
        return VerifiedReleaseAuthorityAudit(
            authorization=authorization,
            authorization_generation_id=authorization_generation_id,
            authorization_version=authorization_version,
            withdrawal=withdrawal,
            withdrawal_generation_id=withdrawal_generation_id,
            withdrawal_version=withdrawal_version,
        )

    def verified_release_authorization(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> ReleaseAuthorization | None:
        """Return current authority for one exact verified baseline."""

        audit = self.verified_release_authority_audit(
            generation_id=generation_id,
            candidate_state=candidate_state,
        )
        if audit.authorization is None or audit.withdrawal is not None:
            return None
        return audit.authorization

    def authorize_release(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> ReleaseAuthorization:
        """Persist one non-replayable authorization for an exact VERIFIED state.

        Gate truth comes only from :meth:`release_status`; callers cannot
        supply approval booleans or substitute decision identifiers.  The
        reviewed immutable generation remains untouched.
        """

        with self._publication_lock():
            store = self._fresh_store()
            candidate, reviewed_hash = self._verified_release_candidate(
                store,
                generation_id=generation_id,
                candidate_state=candidate_state,
            )
            technical_binding = self._technical_release_binding(candidate)
            immutable = self._immutable_release_authorizations(store)
            immutable_baseline = [
                record
                for record in immutable.values()
                if self._authorization_baseline(record[0])
                == (
                    candidate.spec.project_id,
                    candidate.spec.revision_id,
                    generation_id,
                    candidate.state_hash,
                )
            ]
            if len(immutable_baseline) > 1:
                raise ApprovalIntegrityError(
                    "immutable audit contains multiple authorizations for the "
                    "exact release baseline"
                )
            if immutable_baseline:
                verified = self.verified_release_authorization(
                    generation_id=generation_id,
                    candidate_state=candidate,
                )
                if verified is None:
                    raise ReleaseAuthorizationReplayError(
                        "release authorization for the exact baseline has "
                        "been immutably withdrawn"
                    )
                return verified

            if not store.exists(candidate.id):
                raise StaleApprovalDecisionError(
                    "mutable head no longer contains the reviewed release baseline"
                )
            current_candidate = store.load(candidate.id)
            if (
                not isinstance(current_candidate, UniversalProjectState)
                or current_candidate.model_dump(mode="json", exclude_none=False)
                != candidate.model_dump(mode="json", exclude_none=False)
            ):
                raise StaleApprovalDecisionError(
                    "mutable head differs from the reviewed release baseline"
                )

            stored_decisions = self._stored_decisions(store)
            active = self._active_effective_decisions(
                stored_decisions,
                generation_id=generation_id,
                state_hash=reviewed_hash,
            )
            bound_decisions, _authenticated_actors = (
                self._release_bindings_from_active(
                    candidate=candidate,
                    generation_id=generation_id,
                    reviewed_hash=reviewed_hash,
                    technical_binding=technical_binding,
                    active=active,
                )
            )
            deterministic_id = self._deterministic_authorization_id(
                candidate=candidate,
                generation_id=generation_id,
                reviewed_hash=reviewed_hash,
                technical_binding=technical_binding,
                bindings=bound_decisions,
            )
            selected_id = deterministic_id
            immutable_id = immutable.get(selected_id)
            if immutable_id is not None:
                raise ReleaseAuthorizationReplayError(
                    f"release authorization {selected_id!r} is already bound "
                    "to another immutable baseline"
                )
            reviewed_entities = tuple(
                store.verify_generation(generation_id)
            )
            if any(
                entity.id == selected_id
                for entity in reviewed_entities
            ):
                raise ReleaseAuthorizationReplayError(
                    "reviewed generation already contains the deterministic "
                    "release authorization ID"
                )

            head_baseline = [
                existing
                for existing in self._stored_release_authorizations(store)
                if self._authorization_baseline(existing)
                == (
                    candidate.spec.project_id,
                    candidate.spec.revision_id,
                    generation_id,
                    candidate.state_hash,
                )
            ]
            if len(head_baseline) > 1:
                raise ApprovalIntegrityError(
                    "mutable head contains multiple pending authorizations for "
                    "the exact release baseline"
                )
            if head_baseline:
                raise ReleaseAuthorizationReplayError(
                    "mutable-head release authorizations are not trusted "
                    "publication candidates"
                )
            canonical = ReleaseAuthorization(
                id=selected_id,
                project_id=candidate.spec.project_id,
                revision_id=candidate.spec.revision_id,
                reviewed_generation_id=generation_id,
                reviewed_generation_state_hash=reviewed_hash,
                verified_state_id=candidate.id,
                verified_state_hash=candidate.state_hash,
                technical_release=technical_binding,
                required_decisions=bound_decisions,
                authorized_at=self._now_text(),
            )
            if store.exists(canonical.id):
                raise ReleaseAuthorizationReplayError(
                    f"release authorization {canonical.id!r} conflicts with "
                    "an existing mutable-head entity"
                )

            reviewed_decisions = self._release_decision_dependency_closure(
                stored_decisions,
                bound_decisions,
            )
            self._assert_record_authentication_events_unique(
                reviewed_decisions
            )
            for decision in reviewed_decisions:
                if decision.actor_attestation is not None:
                    self._assert_authentication_event_unused(
                        store,
                        attestation=decision.actor_attestation,
                        record_id=decision.id,
                    )
            publication_now = datetime.now(timezone.utc)
            _verified_publication_time(
                record_time=canonical.authorized_at,
                version_time=publication_now.isoformat(
                    timespec="seconds"
                ),
                record_label="release authorization candidate",
            )
            publication_deadline = publication_now + timedelta(
                seconds=_PUBLICATION_CLOCK_SKEW_SECONDS
            )
            decisions_by_id = {
                decision.id: decision
                for decision in reviewed_decisions
            }
            for binding in bound_decisions:
                decision = decisions_by_id[binding.decision_id]
                authentication_requirements = {
                    "required_role": RELEASE_AUTHORIZATION_ROLE_BY_GATE[
                        binding.gate
                    ],
                    "required_scopes": (
                        f"project:{candidate.spec.project_id}",
                        f"approval-gate:{binding.gate}",
                    ),
                }
                self._authenticate_actor_decision(
                    decision,
                    **authentication_requirements,
                    effective_at=publication_now,
                )
                self._authenticate_actor_decision(
                    decision,
                    **authentication_requirements,
                    effective_at=publication_deadline,
                )
            parent_by_id = {
                entity.id: entity
                for entity in reviewed_entities
            }
            new_decision_ids = {
                decision.id
                for decision in reviewed_decisions
                if decision.id not in parent_by_id
            }
            rewritten_decision_ids = sorted(
                decision.id
                for decision in reviewed_decisions
                if decision.id in parent_by_id
                and decision.model_dump(
                    mode="json",
                    exclude_none=False,
                )
                != parent_by_id[decision.id].model_dump(
                    mode="json",
                    exclude_none=False,
                )
            )
            if rewritten_decision_ids:
                raise StaleApprovalDecisionError(
                    "mutable head rewrote immutable approval evidence: "
                    f"{rewritten_decision_ids!r}"
                )
            pending_change_ids = set(
                self._changed_entity_ids_since_generation(
                    store,
                    generation_id,
                )
            )
            allowed_pending_ids = {
                *new_decision_ids,
            }
            unexpected_change_ids = sorted(
                pending_change_ids - allowed_pending_ids
            )
            if unexpected_change_ids:
                raise StaleApprovalDecisionError(
                    "mutable head contains unreviewed changes outside the "
                    "exact approval chain: "
                    f"{unexpected_change_ids!r}"
                )
            changed_entities = sorted(
                {
                    canonical.id,
                    *new_decision_ids,
                }
            )
            try:
                authorization_generation = store.commit(
                    "Persist immutable release authorization",
                    changed=changed_entities,
                    author={
                        "kind": "service",
                        "name": "approval-gate-service",
                    },
                    expected_parent=generation_id,
                    staged_entities=[
                        *reviewed_decisions,
                        canonical,
                    ],
                )
            except StoreHeadChangedError as exc:
                raise StaleApprovalDecisionError(
                    "reviewed generation is no longer the immutable store head"
                ) from exc
            published = tuple(
                entity
                for entity in store.verify_generation(
                    authorization_generation.id
                )
                if isinstance(entity, ReleaseAuthorization)
                and entity.id == canonical.id
            )
            if len(published) != 1 or published[0] != canonical:
                raise ApprovalIntegrityError(
                    "release authorization generation did not preserve the "
                    "canonical authorization"
                )
            verified = self.verified_release_authorization(
                generation_id=generation_id,
                candidate_state=candidate,
            )
            if verified is None:
                raise ApprovalIntegrityError(
                    "published release authorization failed immutable audit"
                )
            return verified

    def withdraw_release(
        self,
        withdrawal: ReleaseAuthorizationWithdrawal | Mapping[str, Any],
    ) -> ReleaseAuthorizationWithdrawal:
        """Publish one signed append-only withdrawal or revocation."""

        payload = (
            dict(withdrawal)
            if isinstance(withdrawal, Mapping)
            else withdrawal.model_dump(mode="json", exclude_none=False)
        )
        canonical = ReleaseAuthorizationWithdrawal.model_validate(payload)
        if canonical.actor_attestation is None:
            raise ApprovalActorError(
                "release withdrawal requires issuer authentication"
            )

        with self._publication_lock():
            store = self._fresh_store()
            existing_by_id = self._immutable_release_withdrawals(store).get(
                canonical.id
            )
            if (
                existing_by_id is not None
                and existing_by_id[0] != canonical
            ):
                raise ImmutableApprovalDecisionError(
                    f"release withdrawal {canonical.id!r} is immutable"
                )

            authorizations = self._immutable_release_authorizations(store)
            matching_authorizations = [
                record
                for record in authorizations.values()
                if record[0].id == canonical.authorization_id
            ]
            if len(matching_authorizations) != 1:
                raise ApprovalIntegrityError(
                    "release withdrawal does not identify one immutable "
                    "authorization origin"
                )
            authorization, authorization_generation_id, entities = (
                matching_authorizations[0]
            )
            if (
                canonical.authorization_hash
                != authorization.authorization_hash
                or canonical.project_id != authorization.project_id
                or canonical.revision_id != authorization.revision_id
            ):
                raise ApprovalIntegrityError(
                    "release withdrawal does not bind the exact authorization"
                )
            prior_withdrawals = self._validated_release_withdrawals(
                store,
                authorization=authorization,
                authorization_generation_id=authorization_generation_id,
            )
            if prior_withdrawals:
                exact_replay = next(
                    (
                        withdrawal
                        for withdrawal in prior_withdrawals
                        if withdrawal.id == canonical.id
                        and withdrawal == canonical
                    ),
                    None,
                )
                if exact_replay is not None:
                    return exact_replay
                raise ImmutableApprovalDecisionError(
                    "release authorization already has an immutable withdrawal"
                )
            if existing_by_id is not None:
                raise ImmutableApprovalDecisionError(
                    "release withdrawal ID exists outside the authorization "
                    "generation lineage"
                )
            publication_now = datetime.now(timezone.utc)
            _verified_publication_time(
                record_time=canonical.effective_at,
                version_time=publication_now.isoformat(
                    timespec="seconds"
                ),
                record_label="release withdrawal candidate",
            )
            withdrawal_authentication_requirements = {
                "record_label": (
                    f"release withdrawal {canonical.id!r}"
                ),
                "required_role": RELEASE_AUTHORIZATION_ROLE_BY_GATE[
                    "final_release"
                ],
                "required_scopes": (
                    f"project:{authorization.project_id}",
                    f"release-authorization:{authorization.id}",
                    "release-withdrawal",
                ),
            }
            self._authenticate_actor_attestation(
                canonical.actor_attestation,
                **withdrawal_authentication_requirements,
                effective_at=publication_now,
            )
            self._authenticate_actor_attestation(
                canonical.actor_attestation,
                **withdrawal_authentication_requirements,
                effective_at=publication_now
                + timedelta(
                    seconds=_PUBLICATION_CLOCK_SKEW_SECONDS
                ),
            )
            self._assert_authentication_event_unused(
                store,
                attestation=canonical.actor_attestation,
                record_id=canonical.id,
            )

            candidates = [
                entity
                for entity in entities
                if isinstance(entity, UniversalProjectState)
                and entity.id == authorization.verified_state_id
                and entity.state_hash == authorization.verified_state_hash
            ]
            if len(candidates) != 1:
                raise ApprovalIntegrityError(
                    "release authorization audit generation lacks its exact "
                    "verified project state"
                )
            if (
                self.verified_release_authorization(
                    generation_id=authorization.reviewed_generation_id,
                    candidate_state=candidates[0],
                )
                != authorization
            ):
                raise ApprovalIntegrityError(
                    "release authorization is not currently effective"
                )

            generation_ids = store.generations()
            if not generation_ids:
                raise ApprovalIntegrityError(
                    "release withdrawal store has no immutable generation"
                )
            parent_generation_id = generation_ids[-1]
            parent_entities = store.verify_generation(
                parent_generation_id
            )
            parent_versions = [
                entity
                for entity in parent_entities
                if isinstance(entity, Version)
                and entity.id == parent_generation_id
            ]
            if len(parent_versions) != 1 or (
                authorization_generation_id
                not in {
                    parent_versions[0].id,
                    parent_versions[0].parent,
                    *parent_versions[0].generation_ancestry,
                }
            ):
                raise ApprovalIntegrityError(
                    "release withdrawal head does not descend from the "
                    "authorization generation"
                )

            if store.exists(canonical.id):
                existing = store.load(canonical.id)
                if existing != canonical:
                    raise ImmutableApprovalDecisionError(
                        f"release withdrawal {canonical.id!r} conflicts with "
                        "mutable head"
                    )
            if any(
                entity.id == canonical.id
                for entity in parent_entities
            ):
                raise ImmutableApprovalDecisionError(
                    "withdrawal parent already contains the proposed "
                    "withdrawal ID"
                )
            pending_change_ids = set(
                self._changed_entity_ids_since_generation(
                    store,
                    parent_generation_id,
                )
            )
            parent_by_id = {
                entity.id: entity
                for entity in parent_entities
            }
            pending_decisions = tuple(
                entity
                for entity in store.all_entities()
                if isinstance(entity, ApprovalDecision)
                and entity.id in pending_change_ids
                and entity.id not in parent_by_id
            )
            allowed_pending_ids = {
                *(decision.id for decision in pending_decisions),
                *((canonical.id,) if store.exists(canonical.id) else ()),
            }
            unexpected_change_ids = sorted(
                pending_change_ids - allowed_pending_ids
            )
            if unexpected_change_ids:
                raise StaleApprovalDecisionError(
                    "mutable head contains uncommitted changes outside the "
                    "release withdrawal: "
                    f"{unexpected_change_ids!r}"
                )
            try:
                withdrawal_generation = store.commit(
                    "Persist immutable release withdrawal",
                    changed=sorted(
                        {
                            canonical.id,
                            *(decision.id for decision in pending_decisions),
                        }
                    ),
                    author={
                        "kind": "service",
                        "name": "approval-gate-service",
                    },
                    expected_parent=parent_generation_id,
                    staged_entities=[
                        *pending_decisions,
                        canonical,
                    ],
                )
            except StoreHeadChangedError as exc:
                raise StaleApprovalDecisionError(
                    "release withdrawal parent is no longer the immutable "
                    "store head"
                ) from exc
            published = self._immutable_release_withdrawals(
                StateStore(self.state_root)
            ).get(canonical.id)
            if (
                published is None
                or published[0] != canonical
                or published[1] != withdrawal_generation.id
            ):
                raise ApprovalIntegrityError(
                    "published release withdrawal failed immutable audit"
                )
            if (
                self.verified_release_authorization(
                    generation_id=authorization.reviewed_generation_id,
                    candidate_state=candidates[0],
                )
                is not None
            ):
                raise ApprovalIntegrityError(
                    "published release withdrawal did not revoke authority"
                )
            return canonical


# Shorter alias for call sites that already live in an approval-gate context.
ApprovalService = ApprovalGateService


# ---------------------------------------------------------------------------
# Legacy in-memory pending-request API.  Preserve this behavior because there
# is no canonical persistent ApprovalRequest entity yet.

_approval_requests: dict[str, dict[str, str]] = {}


def submit_for_approval(entity_id: str, approver: str) -> dict:
    request_id = str(uuid.uuid4())
    request = {
        "id": request_id,
        "entity_id": entity_id,
        "approver": approver,
        "status": "pending",
    }
    _approval_requests[request_id] = request
    return request


def get_approval_status(request_id: str) -> str:
    if request_id in _approval_requests:
        return _approval_requests[request_id]["status"]
    raise ValueError("Request not found")


def approve_request(request_id: str) -> dict:
    if request_id in _approval_requests:
        _approval_requests[request_id]["status"] = "approved"
        return _approval_requests[request_id]
    raise ValueError("Request not found")


def reject_request(request_id: str) -> dict:
    if request_id in _approval_requests:
        _approval_requests[request_id]["status"] = "rejected"
        return _approval_requests[request_id]
    raise ValueError("Request not found")
