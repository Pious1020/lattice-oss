"""Immutable, independently authenticated competency awards.

Awards live in a dedicated append-only ``StateStore`` below the project state
root.  The separation keeps authority receipts serializable without changing
the technical project's mutable head, while every award remains bound to one
verified immutable project generation and its exact evidence bytes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator

from design_state import (
    DEFAULT_COMPETENCY_TAXONOMY,
    ApprovalActorAttestation,
    CompetencyAward,
    CompetencyAwardWithdrawal,
    CompetencyEvidenceBinding,
    StateStore,
    UniversalProjectState,
    VerificationResult,
    Version,
)
from design_state.store import (
    StoreHeadChangedError,
    StoreLockedError,
)
from design_state.schema import CURRENT_SCHEMA_VERSION

from .approval_gates import (
    _PUBLICATION_CLOCK_SKEW_SECONDS,
    ApprovalActorError,
    ApprovalGateError,
    ApprovalGateService,
    _verified_publication_time,
)

_AUTHORITY_STORE_NAME = ".competency-authority"
_AUTHORITY_STORE_LOCK_TIMEOUT_SECONDS = 30.0


class CompetencyAwardError(ApprovalGateError):
    """Base error for immutable competency authority."""


class CompetencyAwardIntegrityError(CompetencyAwardError):
    """Persisted award evidence or ancestry violates the policy."""


class StaleCompetencyAwardError(CompetencyAwardError):
    """An award no longer names the exact reviewed project baseline."""


class ImmutableCompetencyAwardError(CompetencyAwardError):
    """An immutable award or withdrawal would be changed."""


class CompetencyAwardReplayError(CompetencyAwardError):
    """An award is duplicated or replayed after withdrawal."""


@dataclass(frozen=True)
class VerifiedCompetencyAwardAudit:
    """One verified award and its exact immutable authority provenance."""

    award: CompetencyAward
    award_generation_id: str
    award_version: Version
    withdrawal: CompetencyAwardWithdrawal | None
    withdrawal_generation_id: str | None
    withdrawal_version: Version | None


def _canonical_hash(value: object) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json", exclude_none=False)
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _record_payload(record: Any) -> dict[str, Any]:
    return record.model_dump(mode="json", exclude_none=False)


def _event_identity(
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


class CompetencyAwardService:
    """Verify and publish project-scoped level-3/4 competency authority."""

    def __init__(
        self,
        project_state_root: str | Path | StateStore,
        *,
        trusted_actor_keys: Mapping[
            tuple[str, str, str],
            bytes,
        ]
        | None = None,
        revoked_actor_credentials: Iterable[tuple[str, str, str]] = (),
        revoked_actor_keys: Iterable[tuple[str, str, str]] = (),
        actor_audience: str | None = None,
        actor_environment_id: str | None = None,
        trusted_rubrics: Mapping[tuple[str, str], str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if isinstance(project_state_root, StateStore):
            self.project_store = project_state_root
            self.project_state_root = project_state_root.root
        else:
            self.project_state_root = Path(project_state_root)
            self.project_store = StateStore(self.project_state_root)
        self.authority_state_root = self.project_state_root / _AUTHORITY_STORE_NAME
        if self.authority_state_root.is_symlink():
            raise CompetencyAwardIntegrityError("competency authority store must not be a symlink")
        self.authority_store = self._fresh_authority_store()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        rubric_registry: dict[tuple[str, str], str] = {}
        for identity, digest in (trusted_rubrics or {}).items():
            if (
                not isinstance(identity, tuple)
                or len(identity) != 2
                or not all(
                    isinstance(value, str) and value.strip() and value == value.strip()
                    for value in identity
                )
            ):
                raise ValueError(
                    "trusted competency rubrics require canonical ID/version identities"
                )
            normalized = digest.removeprefix("sha256:").lower()
            if len(normalized) != 64 or any(
                character not in "0123456789abcdef" for character in normalized
            ):
                raise ValueError("trusted competency rubric hashes must be full SHA-256 digests")
            rubric_registry[identity] = normalized
        self._trusted_rubrics = MappingProxyType(rubric_registry)
        self._actor_verifier = ApprovalGateService(
            self.project_store,
            trusted_actor_keys=trusted_actor_keys,
            revoked_actor_credentials=revoked_actor_credentials,
            revoked_actor_keys=revoked_actor_keys,
            actor_audience=actor_audience,
            actor_environment_id=actor_environment_id,
            clock=self._clock,
        )

    @property
    def actor_trust_policy_hash(self) -> str:
        """Return a secret-free fingerprint of the exact assessor policy."""

        return _canonical_hash(
            {
                "actor_policy_hash": (self._actor_verifier.actor_trust_policy_hash),
                "trusted_rubrics": [
                    {
                        "rubric_id": rubric_id,
                        "rubric_version": rubric_version,
                        "rubric_hash": rubric_hash,
                    }
                    for (
                        rubric_id,
                        rubric_version,
                    ), rubric_hash in sorted(self._trusted_rubrics.items())
                ],
            }
        )

    @contextmanager
    def _publication_lock(self) -> Iterator[None]:
        """Serialize event checks with release-authority publication."""

        try:
            with self.project_store.lock(timeout_seconds=_AUTHORITY_STORE_LOCK_TIMEOUT_SECONDS):
                yield
        except StoreLockedError as exc:
            raise StaleCompetencyAwardError(
                "project authority store is busy; retry the operation"
            ) from exc

    def _assert_trusted_rubric(
        self,
        *,
        rubric_id: str,
        rubric_version: str,
        rubric_hash: str,
    ) -> None:
        expected = self._trusted_rubrics.get((rubric_id, rubric_version))
        if expected is None:
            raise CompetencyAwardError("competency award rubric is not in the host trust registry")
        if expected != rubric_hash.removeprefix("sha256:").lower():
            raise CompetencyAwardError(
                "competency award rubric hash does not match the trusted registry"
            )

    def _fresh_project_store(self) -> StateStore:
        return StateStore(self.project_state_root)

    def _fresh_authority_store(self) -> StateStore:
        if self.authority_state_root.is_symlink():
            raise CompetencyAwardIntegrityError(
                "competency authority store must not be a symlink"
            )
        store = StateStore(self.authority_state_root)
        if self.authority_state_root.is_symlink():
            raise CompetencyAwardIntegrityError(
                "competency authority store changed to a symlink"
            )
        return store

    @staticmethod
    def _project_candidate(
        store: StateStore,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
    ) -> tuple[UniversalProjectState, str]:
        try:
            candidate = UniversalProjectState.model_validate(
                candidate_state.model_dump(
                    mode="json",
                    exclude_none=False,
                )
            )
        except ValueError as exc:
            raise StaleCompetencyAwardError(
                "competency award candidate is not a valid immutable project"
            ) from exc
        if candidate.calculate_state_hash() != candidate.state_hash:
            raise StaleCompetencyAwardError("competency award candidate state hash is stale")
        manifest = store.generation_manifest(generation_id)
        if manifest is None or not isinstance(manifest.get("state_hash"), str):
            raise StaleCompetencyAwardError("competency award reviewed generation is unavailable")
        try:
            entities = store.verify_generation(generation_id)
        except (KeyError, ValueError) as exc:
            raise StaleCompetencyAwardError(
                "competency award reviewed generation failed verification"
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
        if len(matches) != 1 or matches[0] != candidate:
            raise StaleCompetencyAwardError(
                "competency award candidate is not the exact reviewed state"
            )
        return candidate, manifest["state_hash"].removeprefix("sha256:")

    @staticmethod
    def _configuration_snapshot_hash(
        candidate: UniversalProjectState,
        configuration_ids: tuple[str, ...],
    ) -> str:
        program = candidate.engineering_program
        if program is None:
            raise StaleCompetencyAwardError("competency award candidate has no EngineeringProgram")
        configurations = {
            configuration.id: configuration for configuration in program.configurations
        }
        if not configuration_ids or configuration_ids != tuple(sorted(set(configuration_ids))):
            raise StaleCompetencyAwardError(
                "competency award configurations must be non-empty, unique, and sorted"
            )
        if set(configuration_ids) - set(configurations):
            raise StaleCompetencyAwardError("competency award names an unknown configuration")
        return _canonical_hash(
            [
                _record_payload(configurations[configuration_id])
                for configuration_id in configuration_ids
            ]
        )

    @staticmethod
    def evidence_bindings_for(
        candidate: UniversalProjectState,
        *,
        evidence_ids: Iterable[str],
        independent_evidence_ids: Iterable[str],
    ) -> tuple[CompetencyEvidenceBinding, ...]:
        """Derive exact bindings; callers may not supply evidence hashes."""

        requested_input = tuple(evidence_ids)
        independent_input = tuple(independent_evidence_ids)
        requested = tuple(sorted(set(requested_input)))
        independent = frozenset(independent_input)
        if (
            not requested
            or len(requested) != len(requested_input)
            or len(independent) != len(independent_input)
            or not independent <= set(requested)
        ):
            raise StaleCompetencyAwardError(
                "competency evidence IDs must be unique and independence must select bound evidence"
            )
        by_id = {evidence.id: evidence for evidence in candidate.spec.evidence}
        bindings: list[CompetencyEvidenceBinding] = []
        for evidence_id in requested:
            evidence = by_id.get(evidence_id)
            if evidence is None:
                raise StaleCompetencyAwardError(
                    f"competency evidence {evidence_id!r} is unavailable"
                )
            if evidence.result is not VerificationResult.PASS or not candidate.evidence_is_current(
                evidence
            ):
                raise StaleCompetencyAwardError(
                    f"competency evidence {evidence_id!r} is not a current pass"
                )
            if (
                not evidence.output_hashes
                or not evidence.configuration_ids
                or evidence.dependency_fingerprint is None
                or evidence.configuration_fingerprint is None
                or evidence.applicability_fingerprint is None
            ):
                raise StaleCompetencyAwardError(
                    f"competency evidence {evidence_id!r} lacks exact "
                    "configuration/applicability bindings"
                )
            bindings.append(
                CompetencyEvidenceBinding(
                    evidence_id=evidence.id,
                    evidence_hash=_canonical_hash(evidence),
                    output_hashes=tuple(
                        sorted(
                            hash_value.removeprefix("sha256:")
                            for hash_value in evidence.output_hashes
                        )
                    ),
                    configuration_ids=tuple(sorted(evidence.configuration_ids)),
                    dependency_fingerprint=(evidence.dependency_fingerprint),
                    configuration_fingerprint=(evidence.configuration_fingerprint),
                    applicability_fingerprint=(evidence.applicability_fingerprint),
                    independent=evidence.id in independent,
                )
            )
        return tuple(bindings)

    @staticmethod
    def _canonical_assessor_identities(
        *,
        award_subject_id: str,
        level: int,
        assessor_identities: Iterable[Mapping[str, str]],
    ) -> tuple[dict[str, str], ...]:
        """Validate the signer layout before issuing a signing challenge."""

        identity_fields = (
            "credential_id",
            "issuer_id",
            "key_id",
            "organization_id",
            "subject_id",
            "trust_root_id",
        )
        identities: list[dict[str, str]] = []
        for index, identity in enumerate(assessor_identities):
            if index >= 8:
                raise CompetencyAwardError(
                    "competency award supports at most 8 assessor identities"
                )
            if not isinstance(identity, Mapping):
                raise CompetencyAwardError(
                    "competency assessor identity is invalid"
                )
            try:
                canonical = {
                    field_name: identity[field_name]
                    for field_name in identity_fields
                }
            except KeyError as exc:
                raise CompetencyAwardError(
                    "competency assessor identity is incomplete"
                ) from exc
            if any(
                not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
                for value in canonical.values()
            ):
                raise CompetencyAwardError(
                    "competency assessor identity is non-canonical"
                )
            identities.append(canonical)

        required_assessors = 2 if level == 4 else 1
        if not required_assessors <= len(identities) <= 8:
            raise CompetencyAwardError(
                f"competency level {level} requires between "
                f"{required_assessors} and 8 assessor identities"
            )
        assessor_subjects = tuple(
            identity["subject_id"] for identity in identities
        )
        assessor_credentials = tuple(
            (
                identity["trust_root_id"],
                identity["issuer_id"],
                identity["credential_id"],
            )
            for identity in identities
        )
        if award_subject_id in assessor_subjects:
            raise CompetencyAwardError(
                "competency award subject cannot assess their own work"
            )
        if len(assessor_subjects) != len(set(assessor_subjects)):
            raise CompetencyAwardError(
                "competency award assessors must have distinct subjects"
            )
        if len(assessor_credentials) != len(set(assessor_credentials)):
            raise CompetencyAwardError(
                "competency award assessors must have distinct credentials"
            )
        return tuple(
            sorted(
                identities,
                key=lambda identity: (
                    identity["trust_root_id"],
                    identity["issuer_id"],
                    identity["key_id"],
                    identity["subject_id"],
                    identity["credential_id"],
                ),
            )
        )

    def award_signing_payload(
        self,
        *,
        candidate_state: UniversalProjectState,
        generation_id: str,
        subject_id: str,
        competency_id: str,
        level: int,
        configuration_ids: Iterable[str],
        evidence_ids: Iterable[str],
        independent_evidence_ids: Iterable[str],
        rubric_id: str,
        rubric_version: str,
        rubric_hash: str,
        corpus_id: str,
        corpus_version: str,
        review_evidence_ids: Iterable[str] = (),
        method_evidence_ids: Iterable[str] = (),
        planted_defect_evidence_ids: Iterable[str] = (),
        teaching_evidence_ids: Iterable[str] = (),
        limitations: Iterable[str],
        awarded_at: str,
        assessor_identities: Iterable[Mapping[str, str]],
    ) -> dict[str, Any]:
        """Return the exact nonsecret challenge every assessor must sign."""

        if level not in {3, 4}:
            raise CompetencyAwardError("immutable competency awards support only levels 3 and 4")
        store = self._fresh_project_store()
        candidate, reviewed_hash = self._project_candidate(
            store,
            generation_id=generation_id,
            candidate_state=candidate_state,
        )
        program = candidate.engineering_program
        if program is None:
            raise StaleCompetencyAwardError("competency award candidate has no EngineeringProgram")
        known_competencies = {
            definition.id for definition in DEFAULT_COMPETENCY_TAXONOMY.competencies
        }
        if competency_id not in known_competencies:
            raise CompetencyAwardError("competency award names an unknown canonical competency")
        self._assert_trusted_rubric(
            rubric_id=rubric_id,
            rubric_version=rubric_version,
            rubric_hash=rubric_hash,
        )
        canonical_configuration_ids = tuple(sorted(set(configuration_ids)))
        bindings = self.evidence_bindings_for(
            candidate,
            evidence_ids=evidence_ids,
            independent_evidence_ids=independent_evidence_ids,
        )
        corpus_hash = _canonical_hash(
            {
                "corpus_id": corpus_id,
                "corpus_version": corpus_version,
                "evidence_bindings": [_record_payload(binding) for binding in bindings],
            }
        )
        base_payload: dict[str, Any] = {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "policy_id": "lattice.competency-award-policy",
            "policy_version": "1.0.0",
            "taxonomy_id": DEFAULT_COMPETENCY_TAXONOMY.taxonomy_id,
            "taxonomy_version": DEFAULT_COMPETENCY_TAXONOMY.version,
            "subject_id": subject_id,
            "competency_id": competency_id,
            "level": level,
            "project_id": candidate.spec.project_id,
            "revision_id": candidate.spec.revision_id,
            "reviewed_generation_id": generation_id,
            "reviewed_generation_state_hash": reviewed_hash,
            "verified_state_id": candidate.id,
            "verified_state_hash": candidate.state_hash,
            "program_id": program.program_id,
            "program_revision_id": program.revision_id,
            "configuration_ids": canonical_configuration_ids,
            "configuration_snapshot_hash": (
                self._configuration_snapshot_hash(
                    candidate,
                    canonical_configuration_ids,
                )
            ),
            "rubric_id": rubric_id,
            "rubric_version": rubric_version,
            "rubric_hash": rubric_hash.removeprefix("sha256:").lower(),
            "corpus_id": corpus_id,
            "corpus_version": corpus_version,
            "corpus_hash": corpus_hash,
            "evidence_bindings": [_record_payload(binding) for binding in bindings],
            "review_evidence_ids": sorted(set(review_evidence_ids)),
            "method_evidence_ids": sorted(set(method_evidence_ids)),
            "planted_defect_evidence_ids": sorted(set(planted_defect_evidence_ids)),
            "teaching_evidence_ids": sorted(set(teaching_evidence_ids)),
            "limitations": sorted(set(limitations)),
            "awarded_at": awarded_at,
        }
        identities = self._canonical_assessor_identities(
            award_subject_id=subject_id,
            level=level,
            assessor_identities=assessor_identities,
        )
        award_id = CompetencyAward.deterministic_id_from_identities(
            base_payload,
            identities,
        )
        payload = {
            "id": award_id,
            "type": "competency_award",
            **base_payload,
        }
        try:
            CompetencyAward.validate_signing_challenge(
                payload,
                identities,
            )
        except ValueError as exc:
            raise CompetencyAwardError(str(exc)) from exc
        return {
            "award": payload,
            "authentication_payload_hash": _canonical_hash(payload),
            "required_scopes": [
                f"competency-level:{level}",
                f"competency:{competency_id}",
                f"project:{candidate.spec.project_id}",
                *([f"competency-corpus:{corpus_hash}"] if level == 4 else []),
            ],
            "assessor_identities": list(identities),
        }

    @staticmethod
    def _assert_award_matches_candidate(
        award: CompetencyAward,
        *,
        candidate: UniversalProjectState,
        reviewed_hash: str,
    ) -> None:
        program = candidate.engineering_program
        if program is None:
            raise StaleCompetencyAwardError("competency award candidate has no EngineeringProgram")
        expected = (
            candidate.spec.project_id,
            candidate.spec.revision_id,
            candidate.id,
            candidate.state_hash,
            program.program_id,
            program.revision_id,
        )
        actual = (
            award.project_id,
            award.revision_id,
            award.verified_state_id,
            award.verified_state_hash,
            award.program_id,
            award.program_revision_id,
        )
        if actual != expected or (award.reviewed_generation_state_hash != reviewed_hash):
            raise StaleCompetencyAwardError(
                "competency award does not bind the exact project baseline"
            )
        expected_configuration_hash = CompetencyAwardService._configuration_snapshot_hash(
            candidate,
            award.configuration_ids,
        )
        if award.configuration_snapshot_hash != expected_configuration_hash:
            raise StaleCompetencyAwardError("competency award configuration snapshot is stale")
        if {
            configuration_id
            for binding in award.evidence_bindings
            for configuration_id in binding.configuration_ids
        } != set(award.configuration_ids):
            raise StaleCompetencyAwardError(
                "competency award evidence does not match its exact configuration baseline"
            )
        expected_bindings = CompetencyAwardService.evidence_bindings_for(
            candidate,
            evidence_ids=(binding.evidence_id for binding in award.evidence_bindings),
            independent_evidence_ids=(
                binding.evidence_id for binding in award.evidence_bindings if binding.independent
            ),
        )
        if award.evidence_bindings != expected_bindings:
            raise StaleCompetencyAwardError("competency award evidence binding is stale or forged")

    def _authenticate_award(
        self,
        award: CompetencyAward,
        *,
        effective_at: datetime,
    ) -> None:
        self._assert_trusted_rubric(
            rubric_id=award.rubric_id,
            rubric_version=award.rubric_version,
            rubric_hash=award.rubric_hash,
        )
        scopes = (
            f"project:{award.project_id}",
            f"competency:{award.competency_id}",
            f"competency-level:{award.level}",
            *((f"competency-corpus:{award.corpus_hash}",) if award.level == 4 else ()),
        )
        lead_count = 0
        reviewer_count = 0
        for attestation in award.assessor_attestations:
            if award.level == 3:
                role = "competency_assessor_l3"
            elif "competency_assessor_l4" in attestation.roles:
                role = "competency_assessor_l4"
                lead_count += 1
            else:
                role = "competency_independent_reviewer"
                reviewer_count += 1
            self._actor_verifier._authenticate_actor_attestation(
                attestation,
                record_label=f"competency award {award.id!r}",
                required_role=role,
                required_scopes=scopes,
                effective_at=effective_at,
            )
        if award.level == 4 and (lead_count < 1 or reviewer_count < 1):
            raise ApprovalActorError(
                "competency level 4 requires a lead assessor and an independent reviewer"
            )

    @staticmethod
    def _record_attestations(
        record: Any,
    ) -> tuple[ApprovalActorAttestation, ...]:
        if isinstance(record, CompetencyAward):
            return record.assessor_attestations
        if isinstance(record, CompetencyAwardWithdrawal) and record.actor_attestation is not None:
            return (record.actor_attestation,)
        attestation = getattr(record, "actor_attestation", None)
        return (attestation,) if attestation is not None else ()

    def _all_authentication_records(self) -> dict[str, Any]:
        records: dict[str, Any] = {}
        for store in (
            self._fresh_project_store(),
            self._fresh_authority_store(),
        ):
            for entity in store.all_entities():
                if self._record_attestations(entity):
                    records[entity.id] = entity
            for generation_id in store.generations():
                for entity in store.verify_generation(generation_id):
                    if self._record_attestations(entity):
                        records.setdefault(entity.id, entity)
        return records

    def _assert_events_unused(
        self,
        attestations: Iterable[ApprovalActorAttestation],
        *,
        record_id: str,
    ) -> None:
        proposed: set[tuple[str, ...]] = set()
        for attestation in attestations:
            identity = _event_identity(attestation)
            if identity in proposed:
                raise ApprovalActorError("competency authority reuses one authentication event")
            proposed.add(identity)
        conflicts = [
            existing.id
            for existing in self._all_authentication_records().values()
            if existing.id != record_id
            and proposed
            & {_event_identity(attestation) for attestation in self._record_attestations(existing)}
        ]
        if conflicts:
            raise ApprovalActorError(
                f"competency authentication event was already consumed by {sorted(conflicts)!r}"
            )

    @staticmethod
    def _verify_origin_delta(
        store: StateStore,
        *,
        generation_id: str,
        generation_index: int,
        generations: list[str],
        record: CompetencyAward | CompetencyAwardWithdrawal,
        entities: tuple[Any, ...],
    ) -> Version:
        by_id = {entity.id: entity for entity in entities}
        version = by_id.get(generation_id)
        if not isinstance(version, Version):
            raise CompetencyAwardIntegrityError("competency authority origin lacks its Version")
        expected_parent = generations[generation_index - 1] if generation_index > 0 else None
        if version.parent != expected_parent:
            raise CompetencyAwardIntegrityError(
                "competency authority origin is not on the canonical chain"
            )
        parent_by_id: dict[str, Any] = {}
        if expected_parent is not None:
            parent_by_id = {
                entity.id: entity for entity in store.verify_generation(expected_parent)
            }
        deleted = set(parent_by_id) - set(by_id)
        rewritten = {
            entity_id
            for entity_id in set(parent_by_id) & set(by_id)
            if _record_payload(parent_by_id[entity_id]) != _record_payload(by_id[entity_id])
        }
        new_ids = set(by_id) - set(parent_by_id)
        if deleted or rewritten or new_ids != {generation_id, record.id}:
            raise CompetencyAwardIntegrityError(
                "competency authority origin is not an exact append-only record delta"
            )
        if by_id.get(record.id) != record or version.changed_entities != [record.id]:
            raise CompetencyAwardIntegrityError(
                "competency authority origin changed-entity declaration is invalid"
            )
        manifest = store.generation_manifest(generation_id)
        if manifest is None or manifest.get("state_hash") != version.state_hash:
            raise CompetencyAwardIntegrityError(
                "competency authority origin manifest is inconsistent"
            )
        record_time = (
            record.awarded_at if isinstance(record, CompetencyAward) else record.effective_at
        )
        _verified_publication_time(
            record_time=record_time,
            version_time=version.created_at,
            record_label="competency authority record",
        )
        return version

    def _verified_authority_records(
        self,
    ) -> tuple[
        dict[str, tuple[CompetencyAward, str, Version]],
        dict[
            str,
            tuple[CompetencyAwardWithdrawal, str, Version],
        ],
    ]:
        store = self._fresh_authority_store()
        generations = store.generations()
        awards: dict[str, tuple[CompetencyAward, str, Version]] = {}
        withdrawals: dict[
            str,
            tuple[CompetencyAwardWithdrawal, str, Version],
        ] = {}
        seen_events: dict[tuple[str, ...], str] = {}
        for index, generation_id in enumerate(generations):
            try:
                entities = tuple(store.verify_generation(generation_id))
            except (KeyError, ValueError) as exc:
                raise CompetencyAwardIntegrityError(
                    "competency authority generation failed verification"
                ) from exc
            version = next(
                (
                    entity
                    for entity in entities
                    if isinstance(entity, Version) and entity.id == generation_id
                ),
                None,
            )
            if not isinstance(version, Version) or (len(version.changed_entities) != 1):
                raise CompetencyAwardIntegrityError(
                    "competency authority generation has an invalid delta"
                )
            record_id = version.changed_entities[0]
            record = next(
                (
                    entity
                    for entity in entities
                    if entity.id == record_id
                    and isinstance(
                        entity,
                        (
                            CompetencyAward,
                            CompetencyAwardWithdrawal,
                        ),
                    )
                ),
                None,
            )
            if record is None:
                raise CompetencyAwardIntegrityError(
                    "competency authority generation lacks its exact record"
                )
            verified_version = self._verify_origin_delta(
                store,
                generation_id=generation_id,
                generation_index=index,
                generations=generations,
                record=record,
                entities=entities,
            )
            record_events: set[tuple[str, ...]] = set()
            for attestation in self._record_attestations(record):
                event = _event_identity(attestation)
                if event in record_events:
                    raise CompetencyAwardIntegrityError(
                        "competency authority record reuses an authentication event"
                    )
                record_events.add(event)
                prior = seen_events.get(event)
                if prior is not None and prior != record.id:
                    raise CompetencyAwardIntegrityError(
                        "competency authority audit reuses an authentication event"
                    )
                seen_events[event] = record.id
            target = awards if isinstance(record, CompetencyAward) else withdrawals
            if record.id in target:
                raise CompetencyAwardIntegrityError(
                    "competency authority contains a duplicate immutable ID"
                )
            target[record.id] = (
                record,
                generation_id,
                verified_version,
            )

        baselines: dict[tuple[str, ...], str] = {}
        for award, generation_id, version in awards.values():
            try:
                candidate = self._candidate_for_award(award)
                project_store = self._fresh_project_store()
                _candidate, reviewed_hash = self._project_candidate(
                    project_store,
                    generation_id=award.reviewed_generation_id,
                    candidate_state=candidate,
                )
                self._assert_award_matches_candidate(
                    award,
                    candidate=candidate,
                    reviewed_hash=reviewed_hash,
                )
                self._authenticate_award(
                    award,
                    effective_at=datetime.fromisoformat(version.created_at.replace("Z", "+00:00")),
                )
            except (CompetencyAwardError, ApprovalActorError):
                raise
            except (KeyError, ValueError) as exc:
                raise CompetencyAwardIntegrityError(
                    f"competency award {award.id!r} failed immutable audit"
                ) from exc
            baseline = (
                award.project_id,
                award.revision_id,
                award.reviewed_generation_id,
                award.verified_state_hash,
                award.subject_id,
                award.competency_id,
                str(award.level),
            )
            prior = baselines.get(baseline)
            if prior is not None and prior != award.id:
                raise CompetencyAwardIntegrityError(
                    "competency authority contains duplicate awards for one exact level baseline"
                )
            baselines[baseline] = award.id
            if generation_id != version.id:
                raise CompetencyAwardIntegrityError(
                    "competency award origin identity is inconsistent"
                )

        withdrawal_targets: dict[str, str] = {}
        for withdrawal, generation_id, version in withdrawals.values():
            award_record = awards.get(withdrawal.award_id)
            if award_record is None:
                raise CompetencyAwardIntegrityError(
                    "competency authority contains an orphan withdrawal"
                )
            prior = withdrawal_targets.get(withdrawal.award_id)
            if prior is not None and prior != withdrawal.id:
                raise CompetencyAwardIntegrityError(
                    "competency award has multiple immutable withdrawals"
                )
            withdrawal_targets[withdrawal.award_id] = withdrawal.id
            award, award_generation_id, _award_version = award_record
            self._verify_withdrawal(
                withdrawal,
                award=award,
                award_generation_id=award_generation_id,
                version=version,
            )
            if generation_id != version.id:
                raise CompetencyAwardIntegrityError(
                    "competency withdrawal origin identity is inconsistent"
                )

        project_records: dict[str, Any] = {}
        project_store = self._fresh_project_store()
        for entity in project_store.all_entities():
            if self._record_attestations(entity):
                project_records[entity.id] = entity
        for generation_id in project_store.generations():
            try:
                entities = project_store.verify_generation(generation_id)
            except (KeyError, ValueError) as exc:
                raise CompetencyAwardIntegrityError(
                    "project authority generation failed cross-ledger audit"
                ) from exc
            for entity in entities:
                if self._record_attestations(entity):
                    project_records.setdefault(entity.id, entity)
        project_events = {
            _event_identity(attestation): record.id
            for record in project_records.values()
            for attestation in self._record_attestations(record)
        }
        for record, _generation, _version in (
            *awards.values(),
            *withdrawals.values(),
        ):
            for attestation in self._record_attestations(record):
                conflict = project_events.get(_event_identity(attestation))
                if conflict is not None and conflict != record.id:
                    raise CompetencyAwardIntegrityError(
                        "competency authentication event is reused by project "
                        f"authority record {conflict!r}"
                    )
        return awards, withdrawals

    def publish_award(
        self,
        award: CompetencyAward | Mapping[str, Any],
        *,
        candidate_state: UniversalProjectState,
    ) -> CompetencyAward:
        """Publish an issuer-authenticated award or replay it idempotently."""

        with self._publication_lock():
            return self._publish_award_locked(
                award,
                candidate_state=candidate_state,
            )

    def _publish_award_locked(
        self,
        award: CompetencyAward | Mapping[str, Any],
        *,
        candidate_state: UniversalProjectState,
    ) -> CompetencyAward:
        payload = (
            dict(award)
            if isinstance(award, Mapping)
            else award.model_dump(mode="json", exclude_none=False)
        )
        canonical = CompetencyAward.model_validate(payload)
        project_store = self._fresh_project_store()
        candidate, reviewed_hash = self._project_candidate(
            project_store,
            generation_id=canonical.reviewed_generation_id,
            candidate_state=candidate_state,
        )
        self._assert_award_matches_candidate(
            canonical,
            candidate=candidate,
            reviewed_hash=reviewed_hash,
        )
        awards, withdrawals = self._verified_authority_records()
        existing = awards.get(canonical.id)
        if existing is not None:
            if existing[0] != canonical:
                raise ImmutableCompetencyAwardError(
                    f"competency award {canonical.id!r} is immutable"
                )
            if any(
                withdrawal.award_id == canonical.id
                for withdrawal, _generation, _version in withdrawals.values()
            ):
                raise CompetencyAwardReplayError("competency award was immutably withdrawn")
            return existing[0]
        baseline = (
            canonical.project_id,
            canonical.revision_id,
            canonical.reviewed_generation_id,
            canonical.verified_state_hash,
            canonical.subject_id,
            canonical.competency_id,
            canonical.level,
        )
        duplicates = [
            record.id
            for record, _generation, _version in awards.values()
            if (
                record.project_id,
                record.revision_id,
                record.reviewed_generation_id,
                record.verified_state_hash,
                record.subject_id,
                record.competency_id,
                record.level,
            )
            == baseline
        ]
        if duplicates:
            raise CompetencyAwardReplayError(
                f"competency baseline already has an immutable award: {sorted(duplicates)!r}"
            )
        # StateStore owns Version.created_at using the host wall clock. Use
        # that same authority here so an injected actor-policy clock cannot
        # create a committed record that fails its post-publication audit.
        publication_now = datetime.now(timezone.utc)
        _verified_publication_time(
            record_time=canonical.awarded_at,
            version_time=publication_now.isoformat(timespec="seconds"),
            record_label="competency award candidate",
        )
        publication_deadline = publication_now + timedelta(seconds=_PUBLICATION_CLOCK_SKEW_SECONDS)
        self._authenticate_award(
            canonical,
            effective_at=publication_now,
        )
        self._authenticate_award(
            canonical,
            effective_at=publication_deadline,
        )
        self._assert_events_unused(
            canonical.assessor_attestations,
            record_id=canonical.id,
        )
        store = self._fresh_authority_store()
        generations = store.generations()
        parent = generations[-1] if generations else None
        try:
            store.commit(
                "Persist immutable competency award",
                changed=[canonical.id],
                author={
                    "kind": "service",
                    "name": "competency-award-service",
                },
                expected_parent=parent,
                staged_entities=[canonical],
            )
        except (StoreHeadChangedError, StoreLockedError) as exc:
            raise StaleCompetencyAwardError(
                "competency authority head changed; retry the award"
            ) from exc
        verified = self._verified_awards_locked(
            generation_id=canonical.reviewed_generation_id,
            candidate_state=candidate,
            subject_id=canonical.subject_id,
        )
        result = next(
            (record for record in verified if record.id == canonical.id),
            None,
        )
        if result is None:
            raise CompetencyAwardIntegrityError(
                "published competency award failed immutable verification"
            )
        return result

    def _candidate_for_award(
        self,
        award: CompetencyAward,
    ) -> UniversalProjectState:
        store = self._fresh_project_store()
        try:
            entities = store.verify_generation(award.reviewed_generation_id)
        except (KeyError, ValueError) as exc:
            raise CompetencyAwardIntegrityError(
                "competency award reviewed generation failed verification"
            ) from exc
        candidates = [
            entity
            for entity in entities
            if isinstance(entity, UniversalProjectState)
            and entity.id == award.verified_state_id
            and entity.state_hash == award.verified_state_hash
        ]
        if len(candidates) != 1:
            raise CompetencyAwardIntegrityError(
                "competency award reviewed generation lacks its project state"
            )
        return candidates[0]

    def verified_awards(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str | None = None,
    ) -> tuple[CompetencyAward, ...]:
        """Return current awards after revalidating every immutable receipt."""

        with self._publication_lock():
            return self._verified_awards_locked(
                generation_id=generation_id,
                candidate_state=candidate_state,
                subject_id=subject_id,
            )

    def verified_award_audits(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str | None = None,
    ) -> tuple[VerifiedCompetencyAwardAudit, ...]:
        """Return current and withdrawn awards with exact origin versions."""

        with self._publication_lock():
            return self._verified_award_audits_locked(
                generation_id=generation_id,
                candidate_state=candidate_state,
                subject_id=subject_id,
            )

    def _verified_awards_locked(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str | None = None,
    ) -> tuple[CompetencyAward, ...]:
        return tuple(
            audit.award
            for audit in self._verified_award_audits_locked(
                generation_id=generation_id,
                candidate_state=candidate_state,
                subject_id=subject_id,
            )
            if audit.withdrawal is None
        )

    def _verified_award_audits_locked(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str | None = None,
    ) -> tuple[VerifiedCompetencyAwardAudit, ...]:
        project_store = self._fresh_project_store()
        candidate, reviewed_hash = self._project_candidate(
            project_store,
            generation_id=generation_id,
            candidate_state=candidate_state,
        )
        awards, withdrawals = self._verified_authority_records()
        withdrawals_by_award: dict[
            str,
            list[tuple[CompetencyAwardWithdrawal, str, Version]],
        ] = {}
        for withdrawal, withdrawal_generation_id, version in withdrawals.values():
            withdrawals_by_award.setdefault(
                withdrawal.award_id,
                [],
            ).append((withdrawal, withdrawal_generation_id, version))
        audits: list[VerifiedCompetencyAwardAudit] = []
        for award, award_generation_id, version in awards.values():
            if award.reviewed_generation_id != generation_id:
                continue
            if subject_id is not None and award.subject_id != subject_id:
                continue
            self._assert_award_matches_candidate(
                award,
                candidate=candidate,
                reviewed_hash=reviewed_hash,
            )
            self._authenticate_award(
                award,
                effective_at=datetime.fromisoformat(version.created_at.replace("Z", "+00:00")),
            )
            award_withdrawals = withdrawals_by_award.get(award.id, [])
            if len(award_withdrawals) > 1:
                raise CompetencyAwardIntegrityError(
                    "competency award has multiple immutable withdrawals"
                )
            if award_withdrawals:
                (
                    withdrawal,
                    withdrawal_generation_id,
                    withdrawal_version,
                ) = award_withdrawals[0]
                self._verify_withdrawal(
                    withdrawal,
                    award=award,
                    award_generation_id=award_generation_id,
                    version=withdrawal_version,
                )
                audits.append(
                    VerifiedCompetencyAwardAudit(
                        award=award,
                        award_generation_id=award_generation_id,
                        award_version=version,
                        withdrawal=withdrawal,
                        withdrawal_generation_id=withdrawal_generation_id,
                        withdrawal_version=withdrawal_version,
                    )
                )
            else:
                audits.append(
                    VerifiedCompetencyAwardAudit(
                        award=award,
                        award_generation_id=award_generation_id,
                        award_version=version,
                        withdrawal=None,
                        withdrawal_generation_id=None,
                        withdrawal_version=None,
                    )
                )
        orphan_withdrawals = set(withdrawals_by_award) - set(awards)
        if orphan_withdrawals:
            raise CompetencyAwardIntegrityError("competency authority contains orphan withdrawals")
        return tuple(
            sorted(
                audits,
                key=lambda audit: (
                    audit.award.subject_id,
                    audit.award.competency_id,
                    audit.award.level,
                    audit.award.id,
                ),
            )
        )

    def _verify_withdrawal(
        self,
        withdrawal: CompetencyAwardWithdrawal,
        *,
        award: CompetencyAward,
        award_generation_id: str,
        version: Version,
    ) -> None:
        if (
            withdrawal.award_hash != award.award_hash
            or withdrawal.project_id != award.project_id
            or withdrawal.revision_id != award.revision_id
            or withdrawal.subject_id != award.subject_id
            or withdrawal.competency_id != award.competency_id
            or withdrawal.level != award.level
        ):
            raise CompetencyAwardIntegrityError(
                "competency withdrawal does not bind the exact award"
            )
        ancestry = set(version.generation_ancestry)
        if award_generation_id not in ancestry and version.parent != award_generation_id:
            raise CompetencyAwardIntegrityError(
                "competency withdrawal does not descend from the award origin"
            )
        effective_at = datetime.fromisoformat(withdrawal.effective_at.replace("Z", "+00:00"))
        awarded_at = datetime.fromisoformat(award.awarded_at.replace("Z", "+00:00"))
        if effective_at < awarded_at:
            raise CompetencyAwardIntegrityError("competency withdrawal predates the award")
        attestation = withdrawal.actor_attestation
        if attestation is None:
            raise CompetencyAwardIntegrityError("competency withdrawal lacks actor authentication")
        self._actor_verifier._authenticate_actor_attestation(
            attestation,
            record_label=(f"competency award withdrawal {withdrawal.id!r}"),
            required_role="competency_award_withdrawal_authority",
            required_scopes=(
                f"project:{award.project_id}",
                f"competency:{award.competency_id}",
                f"competency-award:{award.id}",
            ),
            effective_at=version.created_at,
        )

    def withdraw_award(
        self,
        withdrawal: CompetencyAwardWithdrawal | Mapping[str, Any],
    ) -> CompetencyAwardWithdrawal:
        """Publish one append-only signed competency-award withdrawal."""

        with self._publication_lock():
            return self._withdraw_award_locked(withdrawal)

    def _withdraw_award_locked(
        self,
        withdrawal: CompetencyAwardWithdrawal | Mapping[str, Any],
    ) -> CompetencyAwardWithdrawal:
        payload = (
            dict(withdrawal)
            if isinstance(withdrawal, Mapping)
            else withdrawal.model_dump(mode="json", exclude_none=False)
        )
        canonical = CompetencyAwardWithdrawal.model_validate(payload)
        attestation = canonical.actor_attestation
        if attestation is None:
            raise ApprovalActorError("competency award withdrawal requires authentication")
        awards, withdrawals = self._verified_authority_records()
        award_record = awards.get(canonical.award_id)
        if award_record is None:
            raise CompetencyAwardIntegrityError(
                "competency award withdrawal names no immutable award"
            )
        award = award_record[0]
        matching = [
            record
            for record, _generation, _version in withdrawals.values()
            if record.award_id == award.id
        ]
        if matching:
            if len(matching) == 1 and matching[0] == canonical:
                return matching[0]
            raise ImmutableCompetencyAwardError(
                "competency award already has an immutable withdrawal"
            )
        # Revalidate the project evidence before accepting a new authority
        # transition. Historical verification remains available afterward.
        candidate = self._candidate_for_award(award)
        store = self._fresh_project_store()
        _candidate, reviewed_hash = self._project_candidate(
            store,
            generation_id=award.reviewed_generation_id,
            candidate_state=candidate,
        )
        self._assert_award_matches_candidate(
            award,
            candidate=candidate,
            reviewed_hash=reviewed_hash,
        )
        # Bind to the same host clock StateStore uses for Version.created_at.
        publication_now = datetime.now(timezone.utc)
        _verified_publication_time(
            record_time=canonical.effective_at,
            version_time=publication_now.isoformat(timespec="seconds"),
            record_label="competency award withdrawal candidate",
        )
        scopes = (
            f"project:{award.project_id}",
            f"competency:{award.competency_id}",
            f"competency-award:{award.id}",
        )
        for effective_at in (
            publication_now,
            publication_now + timedelta(seconds=_PUBLICATION_CLOCK_SKEW_SECONDS),
        ):
            self._actor_verifier._authenticate_actor_attestation(
                attestation,
                record_label=(f"competency award withdrawal {canonical.id!r}"),
                required_role=("competency_award_withdrawal_authority"),
                required_scopes=scopes,
                effective_at=effective_at,
            )
        self._assert_events_unused(
            (attestation,),
            record_id=canonical.id,
        )
        authority_store = self._fresh_authority_store()
        generations = authority_store.generations()
        parent = generations[-1] if generations else None
        try:
            authority_store.commit(
                "Persist immutable competency award withdrawal",
                changed=[canonical.id],
                author={
                    "kind": "service",
                    "name": "competency-award-service",
                },
                expected_parent=parent,
                staged_entities=[canonical],
            )
        except (StoreHeadChangedError, StoreLockedError) as exc:
            raise StaleCompetencyAwardError(
                "competency authority head changed; retry withdrawal"
            ) from exc
        _awards, verified_withdrawals = self._verified_authority_records()
        persisted = verified_withdrawals.get(canonical.id)
        if persisted is None or persisted[0] != canonical:
            raise CompetencyAwardIntegrityError(
                "published competency withdrawal failed immutable audit"
            )
        self._verify_withdrawal(
            persisted[0],
            award=award,
            award_generation_id=award_record[1],
            version=persisted[2],
        )
        return persisted[0]

    def verified_competency_levels(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str,
    ) -> dict[str, int]:
        """Project maximum current levels without one misleading global score."""

        with self._publication_lock():
            return self._verified_competency_levels_locked(
                generation_id=generation_id,
                candidate_state=candidate_state,
                subject_id=subject_id,
            )

    def _verified_competency_levels_locked(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str,
    ) -> dict[str, int]:
        levels: dict[str, int] = {}
        for award in self._verified_awards_locked(
            generation_id=generation_id,
            candidate_state=candidate_state,
            subject_id=subject_id,
        ):
            levels[award.competency_id] = max(
                levels.get(award.competency_id, 0),
                award.level,
            )
        return dict(sorted(levels.items()))

    def verified_competency_gap_count(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str,
    ) -> int:
        """Count task requirements using authority only for levels 3 and 4."""

        with self._publication_lock():
            return self._verified_competency_gap_count_locked(
                generation_id=generation_id,
                candidate_state=candidate_state,
                subject_id=subject_id,
            )

    def _verified_competency_gap_count_locked(
        self,
        *,
        generation_id: str,
        candidate_state: UniversalProjectState,
        subject_id: str,
    ) -> int:
        program = candidate_state.engineering_program
        if program is None:
            raise StaleCompetencyAwardError(
                "competency gap projection requires an EngineeringProgram"
            )
        verified = self._verified_competency_levels_locked(
            generation_id=generation_id,
            candidate_state=candidate_state,
            subject_id=subject_id,
        )
        advisory: dict[str, int] = {}
        for assessment in program.competency_graph.assessments:
            if assessment.subject_id != subject_id:
                continue
            advisory[assessment.competency_id] = max(
                advisory.get(assessment.competency_id, 0),
                min(assessment.level, 2),
            )
        return sum(
            requirement.required_level
            > max(
                advisory.get(requirement.competency_id, 0),
                verified.get(requirement.competency_id, 0),
            )
            for requirement in program.competency_graph.requirements
        )


__all__ = [
    "CompetencyAwardError",
    "CompetencyAwardIntegrityError",
    "CompetencyAwardReplayError",
    "CompetencyAwardService",
    "ImmutableCompetencyAwardError",
    "StaleCompetencyAwardError",
    "VerifiedCompetencyAwardAudit",
]
