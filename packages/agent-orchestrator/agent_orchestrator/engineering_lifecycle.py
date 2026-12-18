"""Explicit, resumable execution of the canonical engineering lifecycle.

The lifecycle engine changes only durable engineering records. It does not
pretend to run a solver, authenticate a physical test, or grant release
authority. Those actions arrive as hash-bound evidence from their governed
services; this engine decides whether a checkpoint can advance and commits a
new immutable project revision.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Self

from design_state import (
    AlternativeRecord,
    ArtifactRecord,
    DesignEdge,
    DesignGraph,
    DesignNode,
    EngineeringNotebook,
    EngineeringProgram,
    EngineeringTaskRecord,
    EvidenceApplicabilityTarget,
    EvidenceBinding,
    LifecycleCheckpoint,
    LifecycleStage,
    NotebookEntry,
    ReleaseState,
    StateStore,
    UniversalDesignSpec,
    UniversalEvidenceRecord,
    UniversalProjectState,
    WorkflowStageRecord,
    content_sha256,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .approval_gates import ApprovalGateService

LIFECYCLE_EXECUTION_CONTRACT_ID = "lattice.engineering-lifecycle-transition"
LIFECYCLE_EXECUTION_CONTRACT_VERSION = "1.0.0"
LIFECYCLE_CRITERION_EVALUATION_CONTRACT_ID = (
    "lattice.engineering-lifecycle-criterion-evaluation"
)
LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION = "3.0.0"
LIFECYCLE_CHECKPOINT_AUTHENTICATION_CONTRACT_ID = (
    "lattice.engineering-lifecycle-checkpoint-authentication"
)
LIFECYCLE_CHECKPOINT_AUTHENTICATION_LEGACY_VERSION = "1.0.0"
LIFECYCLE_CHECKPOINT_AUTHENTICATION_CONTRACT_VERSION = "2.0.0"
LIFECYCLE_RECORD_FINGERPRINT_CONTRACT_ID = (
    "lattice.engineering-lifecycle-record-fingerprint"
)
LIFECYCLE_RECORD_FINGERPRINT_CONTRACT_VERSION = "1.0.0"
LIFECYCLE_EVALUATOR_TRUST_POLICY_ID = (
    "lattice.engineering-lifecycle-evaluator-trust"
)
LIFECYCLE_EVALUATOR_TRUST_POLICY_VERSION = "1.0.0"


def _canonical_bytes(value: object) -> bytes:
    if isinstance(value, BaseModel):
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


def _criterion_signature(key: bytes, payload: object) -> str:
    return hmac.new(key, _canonical_bytes(payload), hashlib.sha256).hexdigest()


class LifecycleDisposition(StrEnum):
    """The five truthful outcomes permitted by the universal mission."""

    COMPLETED = "completed_with_requirement_bound_evidence"
    ACQUIRE_CAPABILITY = "acquire_and_validate_missing_capability"
    CLARIFICATION_REQUIRED = "minimum_blocking_clarification_required"
    PARTIAL = "partial_with_named_unsupported_work"
    REFUSED = "refused_unsafe_impossible_unauthorized_or_unethical"


class LifecycleCriterionEvaluation(BaseModel):
    """Versioned evaluator assertion bound to one criterion and its inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_id: str = LIFECYCLE_CRITERION_EVALUATION_CONTRACT_ID
    contract_version: str = LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION
    evaluation_id: str
    checkpoint_id: str
    stage: LifecycleStage
    criterion: str
    criterion_hash: str = ""
    trust_root_id: str
    issuer_id: str
    evaluator_id: str
    evaluator_version: str
    status: str
    parent_revision_id: str
    parent_state_hash: str
    output_record_hashes: dict[str, str] = Field(default_factory=dict)
    evidence_record_hashes: dict[str, str] = Field(default_factory=dict)
    prior_unresolved_unsupported_obligations: tuple[str, ...] = ()
    unsupported_obligation_resolutions: dict[str, tuple[str, ...]] = Field(
        default_factory=dict
    )
    evaluation_method: str
    summary: str
    signature: str
    evaluation_hash: str = ""

    @classmethod
    def signed(
        cls,
        *,
        trust_key: bytes,
        evaluation_id: str,
        checkpoint_id: str,
        stage: LifecycleStage,
        criterion: str,
        trust_root_id: str,
        issuer_id: str,
        evaluator_id: str,
        evaluator_version: str,
        status: str,
        parent_revision_id: str,
        parent_state_hash: str,
        output_record_hashes: dict[str, str] | None = None,
        evidence_record_hashes: dict[str, str] | None = None,
        prior_unresolved_unsupported_obligations: tuple[str, ...] = (),
        unsupported_obligation_resolutions: dict[
            str,
            tuple[str, ...],
        ] | None = None,
        evaluation_method: str,
        summary: str,
    ) -> Self:
        """Create a structurally valid HMAC-SHA256 evaluation envelope."""

        if not isinstance(trust_key, bytes) or len(trust_key) != 32:
            raise ValueError("lifecycle evaluator trust keys must be exactly 32 bytes")
        criterion_hash = _canonical_hash(
            {
                "checkpoint_id": checkpoint_id,
                "stage": stage.value,
                "criterion": criterion,
            }
        )
        payload = {
            "contract_id": LIFECYCLE_CRITERION_EVALUATION_CONTRACT_ID,
            "contract_version": LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION,
            "evaluation_id": evaluation_id,
            "checkpoint_id": checkpoint_id,
            "stage": stage.value,
            "criterion": criterion,
            "criterion_hash": criterion_hash,
            "trust_root_id": trust_root_id,
            "issuer_id": issuer_id,
            "evaluator_id": evaluator_id,
            "evaluator_version": evaluator_version,
            "status": status,
            "parent_revision_id": parent_revision_id,
            "parent_state_hash": parent_state_hash,
            "output_record_hashes": output_record_hashes or {},
            "evidence_record_hashes": evidence_record_hashes or {},
            "prior_unresolved_unsupported_obligations": (
                prior_unresolved_unsupported_obligations
            ),
            "unsupported_obligation_resolutions": (
                unsupported_obligation_resolutions or {}
            ),
            "evaluation_method": evaluation_method,
            "summary": summary,
        }
        return cls.model_validate(
            {
                **payload,
                "signature": _criterion_signature(trust_key, payload),
            }
        )

    def signature_payload(self) -> dict[str, Any]:
        """Return the exact canonical payload authenticated by ``signature``."""

        return self.model_dump(
            mode="json",
            exclude={"signature", "evaluation_hash"},
            exclude_none=False,
        )

    @model_validator(mode="after")
    def _evaluation_binding(self) -> Self:
        if self.contract_id != LIFECYCLE_CRITERION_EVALUATION_CONTRACT_ID:
            raise ValueError("lifecycle criterion evaluation contract ID is incompatible")
        if self.contract_version != LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION:
            raise ValueError(
                "lifecycle criterion evaluation contract version is incompatible"
            )
        required_text = (
            self.evaluation_id,
            self.checkpoint_id,
            self.criterion,
            self.trust_root_id,
            self.issuer_id,
            self.evaluator_id,
            self.evaluator_version,
            self.parent_revision_id,
            self.parent_state_hash,
            self.evaluation_method,
            self.summary,
        )
        if any(not value.strip() for value in required_text):
            raise ValueError("lifecycle criterion evaluation text must not be blank")
        if self.status not in {"satisfied", "not_satisfied"}:
            raise ValueError("lifecycle criterion evaluation status is unsupported")
        expected_criterion_hash = _canonical_hash(
            {
                "checkpoint_id": self.checkpoint_id,
                "stage": self.stage.value,
                "criterion": self.criterion,
            }
        )
        if self.criterion_hash and self.criterion_hash != expected_criterion_hash:
            raise ValueError("lifecycle criterion evaluation criterion hash is stale")
        object.__setattr__(self, "criterion_hash", expected_criterion_hash)
        if (
            self.status == "satisfied"
            and not self.output_record_hashes
            and not self.evidence_record_hashes
        ):
            raise ValueError(
                "satisfied lifecycle criterion evaluation requires bound evidence"
            )
        if len(self.prior_unresolved_unsupported_obligations) > 128 or len(
            set(self.prior_unresolved_unsupported_obligations)
        ) != len(self.prior_unresolved_unsupported_obligations):
            raise ValueError(
                "lifecycle criterion evaluation obligations are invalid"
            )
        if any(
            not obligation.strip()
            for obligation in self.prior_unresolved_unsupported_obligations
        ):
            raise ValueError(
                "lifecycle criterion evaluation obligations must not be blank"
            )
        if (
            len(self.unsupported_obligation_resolutions) > 128
            or set(self.unsupported_obligation_resolutions)
            - set(self.prior_unresolved_unsupported_obligations)
        ):
            raise ValueError(
                "lifecycle criterion evaluation resolutions must match prior obligations"
            )
        if any(
            not record_ids
            or len(record_ids) > 128
            or len(set(record_ids)) != len(record_ids)
            or any(not record_id.strip() for record_id in record_ids)
            for record_ids in self.unsupported_obligation_resolutions.values()
        ):
            raise ValueError(
                "lifecycle criterion evaluation resolution records are invalid"
            )
        if (
            len(self.signature) != 64
            or any(character not in "0123456789abcdef" for character in self.signature)
        ):
            raise ValueError(
                "lifecycle criterion evaluation signature must be lowercase SHA-256 hex"
            )
        expected_evaluation_hash = _canonical_hash(
            self.model_dump(mode="json", exclude={"evaluation_hash"})
        )
        if (
            self.evaluation_hash
            and self.evaluation_hash != expected_evaluation_hash
        ):
            raise ValueError("lifecycle criterion evaluation hash is stale")
        object.__setattr__(self, "evaluation_hash", expected_evaluation_hash)
        return self


class LifecycleCommand(BaseModel):
    """Bounded engineering record used to attempt one active checkpoint."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    command_id: str
    expected_revision_id: str
    expected_state_hash: str
    stage: LifecycleStage
    actor: str
    requested_at: str
    concise_rationale: str
    output_record_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    equations: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    blocking_questions: tuple[str, ...] = ()
    missing_capability_ids: tuple[str, ...] = ()
    unsupported_obligations: tuple[str, ...] = ()
    unsupported_obligation_resolutions: dict[str, tuple[str, ...]] = Field(
        default_factory=dict
    )
    specialist_or_authority_needs: tuple[str, ...] = ()
    refusal_reason: str | None = None
    allow_partial_progress: bool = True
    resource_usage: dict[str, float | int | str] = Field(default_factory=dict)
    criterion_evaluations: tuple[LifecycleCriterionEvaluation, ...] = ()

    @field_validator(
        "command_id",
        "expected_revision_id",
        "expected_state_hash",
        "actor",
        "requested_at",
        "concise_rationale",
    )
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("lifecycle command text fields must not be blank")
        return value

    @model_validator(mode="after")
    def _bounded_record(self) -> Self:
        if len(self.concise_rationale) > 4_096:
            raise ValueError("concise lifecycle rationale exceeds 4096 characters")
        collections = (
            self.output_record_ids,
            self.evidence_ids,
            self.equations,
            self.assumptions,
            self.alternatives,
            self.blocking_questions,
            self.missing_capability_ids,
            self.unsupported_obligations,
            self.specialist_or_authority_needs,
        )
        if any(len(values) > 128 for values in collections):
            raise ValueError("lifecycle command collection exceeds 128 records")
        if len(self.criterion_evaluations) > 128:
            raise ValueError(
                "lifecycle command criterion evaluations exceed 128 records"
            )
        if len(self.unsupported_obligation_resolutions) > 128:
            raise ValueError(
                "lifecycle command obligation resolutions exceed 128 records"
            )
        for obligation, record_ids in self.unsupported_obligation_resolutions.items():
            if not obligation.strip():
                raise ValueError("lifecycle obligation resolution must name an obligation")
            if not record_ids or len(record_ids) > 128:
                raise ValueError(
                    "lifecycle obligation resolution requires 1 to 128 records"
                )
            if len(set(record_ids)) != len(record_ids) or any(
                not record_id.strip() for record_id in record_ids
            ):
                raise ValueError(
                    "lifecycle obligation resolution record IDs must be unique and nonblank"
                )
        return self


class LifecycleCriterionResult(BaseModel):
    """Authenticated, parent-bound evaluation of one checkpoint exit criterion."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str
    evaluation_contract_id: str
    evaluation_contract_version: str
    checkpoint_id: str
    stage: LifecycleStage
    criterion: str
    criterion_hash: str
    trust_root_id: str | None
    issuer_id: str | None
    evaluator_id: str
    evaluator_version: str
    status: str
    parent_revision_id: str
    parent_state_hash: str
    output_record_hashes: dict[str, str]
    evidence_record_hashes: dict[str, str]
    prior_unresolved_unsupported_obligations: tuple[str, ...]
    unsupported_obligation_resolutions: dict[str, tuple[str, ...]]
    evaluation_method: str
    summary: str
    source_evaluation_id: str | None = None
    source_evaluation_hash: str | None = None
    source_evaluation_signature: str | None = None
    result_hash: str = ""

    @model_validator(mode="after")
    def _result_binding(self) -> Self:
        if (
            self.evaluation_contract_id
            != LIFECYCLE_CRITERION_EVALUATION_CONTRACT_ID
            or self.evaluation_contract_version
            != LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION
        ):
            raise ValueError(
                "lifecycle criterion result evaluation contract is incompatible"
            )
        expected_criterion_hash = _canonical_hash(
            {
                "checkpoint_id": self.checkpoint_id,
                "stage": self.stage.value,
                "criterion": self.criterion,
            }
        )
        if self.criterion_hash != expected_criterion_hash:
            raise ValueError("lifecycle criterion result criterion hash is stale")
        if self.status not in {"satisfied", "not_satisfied"}:
            raise ValueError("lifecycle criterion result status is unsupported")
        if self.status == "satisfied" and (
            self.source_evaluation_id is None
            or self.source_evaluation_hash is None
            or self.source_evaluation_signature is None
            or self.trust_root_id is None
            or self.issuer_id is None
        ):
            raise ValueError(
                "satisfied lifecycle criterion requires a qualified evaluation"
            )
        if (
            self.status == "satisfied"
            and not self.output_record_hashes
            and not self.evidence_record_hashes
        ):
            raise ValueError(
                "satisfied lifecycle criterion requires bound evidence"
            )
        expected = _canonical_hash(
            self.model_dump(mode="json", exclude={"result_hash"})
        )
        if self.result_hash and self.result_hash != expected:
            raise ValueError("lifecycle criterion result hash is stale")
        object.__setattr__(self, "result_hash", expected)
        return self


class LifecycleTransitionReceipt(BaseModel):
    """Content-bound proof of one lifecycle decision and immutable transition."""

    model_config = ConfigDict(extra="allow", frozen=True)

    contract_id: str = LIFECYCLE_EXECUTION_CONTRACT_ID
    contract_version: str = LIFECYCLE_EXECUTION_CONTRACT_VERSION
    receipt_id: str
    command_id: str
    project_id: str
    program_id: str
    stage: LifecycleStage
    checkpoint_id: str
    checkpoint_status: str
    disposition: LifecycleDisposition
    prior_revision_id: str
    new_revision_id: str
    prior_state_hash: str
    new_state_hash: str
    command_hash: str
    evidence_ids: tuple[str, ...] = ()
    output_record_ids: tuple[str, ...] = ()
    output_record_hashes: dict[str, str] = Field(default_factory=dict)
    exit_criteria_satisfied: tuple[str, ...] = ()
    criterion_results: tuple[LifecycleCriterionResult, ...] = ()
    blockers: tuple[str, ...] = ()
    unsupported_obligations: tuple[str, ...] = ()
    next_stage: LifecycleStage | None = None
    created_at: str
    receipt_hash: str = ""

    @model_validator(mode="after")
    def _hash_binding(self) -> Self:
        if self.contract_id != LIFECYCLE_EXECUTION_CONTRACT_ID:
            raise ValueError("lifecycle receipt contract ID is incompatible")
        expected = _canonical_hash(
            self.model_dump(mode="json", exclude={"receipt_hash"})
        )
        if self.receipt_hash and self.receipt_hash != expected:
            raise ValueError("lifecycle receipt hash is stale")
        object.__setattr__(self, "receipt_hash", expected)
        return self


class LifecycleReadiness(BaseModel):
    """Bounded projection for native and API progress views."""

    model_config = ConfigDict(extra="allow", frozen=True)

    project_id: str
    revision_id: str
    active_stage: LifecycleStage | None
    completed_stage_count: int
    total_stage_count: int
    active_work_package_ids: tuple[str, ...]
    ready_work_package_ids: tuple[str, ...]
    competency_gap_count: int
    advisory_competency_gap_count: int
    verified_competency_gap_count: int
    competency_authority_verified: bool
    stale_record_count: int
    mandatory_claim_count: int
    passing_mandatory_claim_count: int
    release_boundary_status: str
    external_release_authorized: bool
    can_release: bool
    blockers: tuple[str, ...]


class UniversalLifecycleEngine:
    """Advance one canonical checkpoint while preserving the full project."""

    _COMPLETED = {"completed", "not_applicable"}
    _RELEASE_SATISFIED = {"completed", "not_applicable"}

    def __init__(
        self,
        *,
        trusted_evaluator_keys: Mapping[tuple[str, str], bytes] | None = None,
    ) -> None:
        registry: dict[tuple[str, str], bytes] = {}
        for identity, key in (trusted_evaluator_keys or {}).items():
            if (
                not isinstance(identity, tuple)
                or len(identity) != 2
                or not all(
                    isinstance(value, str) and value.strip() for value in identity
                )
            ):
                raise ValueError(
                    "lifecycle evaluator trust identities require root and issuer IDs"
                )
            if not isinstance(key, bytes) or len(key) != 32:
                raise ValueError(
                    "lifecycle evaluator trust keys must be exactly 32 bytes"
                )
            registry[identity] = bytes(key)
        self._trusted_evaluator_keys = MappingProxyType(registry)

    @property
    def trust_policy_hash(self) -> str:
        """Return a non-secret fingerprint of the exact evaluator trust set."""

        return _canonical_hash(
            {
                "policy_id": LIFECYCLE_EVALUATOR_TRUST_POLICY_ID,
                "policy_version": LIFECYCLE_EVALUATOR_TRUST_POLICY_VERSION,
                "issuers": [
                    {
                        "trust_root_id": trust_root_id,
                        "issuer_id": issuer_id,
                        "verification_key_hash": hashlib.sha256(key).hexdigest(),
                    }
                    for (trust_root_id, issuer_id), key in sorted(
                        self._trusted_evaluator_keys.items()
                    )
                ],
            }
        )

    def authenticated_production_release_checkpoint(
        self,
        state: UniversalProjectState,
    ) -> LifecycleCheckpoint:
        """Return the exact authenticated stage-13 technical release record.

        This is the public trust boundary used by release authorization.  It
        deliberately derives the checkpoint from a revalidated project state;
        callers cannot submit a detached checkpoint or a self-authored status.
        """

        try:
            canonical = UniversalProjectState.model_validate(
                state.model_dump(mode="json", exclude_none=False)
            )
        except ValueError as exc:
            raise ValueError(
                "production release baseline is not a valid immutable state"
            ) from exc
        if canonical.spec.release_state is not ReleaseState.VERIFIED:
            raise ValueError(
                "production release baseline must be technically VERIFIED"
            )
        program = self._program(canonical)
        through_release = tuple(
            checkpoint
            for checkpoint in program.lifecycle_checkpoints
            if checkpoint.sequence <= 13
        )
        if (
            len(through_release) != 13
            or tuple(checkpoint.sequence for checkpoint in through_release)
            != tuple(range(1, 14))
            or not all(
                self._checkpoint_complete(canonical, checkpoint)
                for checkpoint in through_release
            )
        ):
            raise ValueError(
                "production release requires authenticated completion of "
                "lifecycle checkpoints 1 through 13"
            )
        if not self._release_checkpoint_chain_is_exact(
            canonical,
            through_release,
        ):
            raise ValueError(
                "production release requires a monotonic authenticated "
                "revision chain for lifecycle checkpoints 1 through 13"
            )
        production_release = tuple(
            checkpoint
            for checkpoint in program.lifecycle_checkpoints
            if checkpoint.stage is LifecycleStage.PRODUCTION_RELEASE
        )
        if (
            len(production_release) != 1
            or production_release[0].sequence != 13
            or production_release[0].status != "completed"
        ):
            raise ValueError(
                "production release checkpoint must be the one completed "
                "sequence-13 checkpoint"
            )
        post_release = tuple(
            checkpoint
            for checkpoint in program.lifecycle_checkpoints
            if checkpoint.sequence > 13
        )
        completion_fields = {
            "completion_authentication_tags",
            "committed_revision_id",
            "evaluated_parent_revision_id",
            "evaluated_parent_state_hash",
            "evidence_record_hashes",
            "evidence_record_semantic_hashes",
            "exit_criteria_satisfied",
            "exit_criterion_results",
            "output_record_hashes",
            "output_record_ids",
            "output_record_semantic_hashes",
        }
        if (
            len(post_release) != 2
            or tuple(checkpoint.sequence for checkpoint in post_release)
            != (14, 15)
            or any(
                checkpoint.status != "pending"
                or bool(
                    set(checkpoint.model_extra or {}) & completion_fields
                )
                for checkpoint in post_release
            )
        ):
            raise ValueError(
                "production release baseline requires pristine pending "
                "post-release checkpoints"
            )
        boundaries = tuple(
            boundary
            for boundary in program.release_boundaries
            if boundary.kind == "final_release"
            and boundary.status == "release_ready"
        )
        if len(boundaries) != 1:
            raise ValueError(
                "production release requires exactly one release-ready final "
                "boundary"
            )
        return production_release[0]

    @staticmethod
    def _historical_state(
        state: UniversalProjectState,
        revision_index: int,
    ) -> UniversalProjectState | None:
        """Reconstruct and validate one retained historical project state."""

        if revision_index < 0 or revision_index >= len(state.revision_history):
            return None
        entry = state.revision_history[revision_index]
        snapshot = entry.snapshot
        if not isinstance(snapshot, dict):
            return None
        required = {
            "id",
            "contract_id",
            "contract_version",
            "spec",
            "graph",
        }
        if not required.issubset(snapshot):
            return None
        payload = state.model_dump(
            mode="json",
            exclude={"state_hash"},
            exclude_none=False,
        )
        for field_name in (
            "id",
            "contract_id",
            "contract_version",
            "spec",
            "graph",
        ):
            payload[field_name] = snapshot[field_name]
        if "engineering_program" in snapshot:
            payload["engineering_program"] = snapshot[
                "engineering_program"
            ]
        else:
            payload["engineering_program"] = None
        payload["revision_history"] = [
            historical.model_dump(mode="json", exclude_none=False)
            for historical in state.revision_history[: revision_index + 1]
        ]
        payload["state_hash"] = content_sha256(payload)
        try:
            return UniversalProjectState.model_validate(payload)
        except ValueError:
            return None

    def _release_checkpoint_chain_is_exact(
        self,
        state: UniversalProjectState,
        checkpoints: tuple[LifecycleCheckpoint, ...],
    ) -> bool:
        """Prove each checkpoint was completed by a retained linear revision."""

        history = tuple(state.revision_history)
        if not history:
            return False
        revision_indexes = {
            entry.revision_id: index for index, entry in enumerate(history)
        }
        if len(revision_indexes) != len(history):
            return False

        prior_completion_index = -1
        for checkpoint in checkpoints:
            extra = checkpoint.model_extra or {}
            parent_revision_id = extra.get("evaluated_parent_revision_id")
            parent_state_hash = extra.get("evaluated_parent_state_hash")
            committed_revision_id = extra.get("committed_revision_id")
            if (
                not isinstance(parent_revision_id, str)
                or not parent_revision_id.strip()
                or not isinstance(parent_state_hash, str)
                or not isinstance(committed_revision_id, str)
                or not committed_revision_id.strip()
            ):
                return False
            parent_index = revision_indexes.get(parent_revision_id)
            completion_index = revision_indexes.get(committed_revision_id)
            if (
                parent_index is None
                or completion_index is None
                or parent_index < prior_completion_index
                or completion_index != parent_index + 1
                or history[completion_index].parent_revision_id
                != parent_revision_id
            ):
                return False

            parent_state = self._historical_state(state, parent_index)
            completion_state = self._historical_state(
                state,
                completion_index,
            )
            if (
                parent_state is None
                or completion_state is None
                or parent_state.state_hash != parent_state_hash
                or parent_state.engineering_program is None
                or completion_state.engineering_program is None
            ):
                return False
            parent_checkpoints = (
                parent_state.engineering_program.lifecycle_checkpoints
            )
            completion_checkpoints = (
                completion_state.engineering_program.lifecycle_checkpoints
            )
            if (
                len(parent_checkpoints) < 15
                or len(completion_checkpoints) < 15
                or checkpoint.sequence > len(parent_checkpoints)
                or checkpoint.sequence > len(completion_checkpoints)
            ):
                return False
            parent_checkpoint = parent_checkpoints[
                checkpoint.sequence - 1
            ]
            completed_checkpoint = completion_checkpoints[
                checkpoint.sequence - 1
            ]
            if (
                parent_checkpoint.id != checkpoint.id
                or completed_checkpoint.id != checkpoint.id
                or self._checkpoint_complete(
                    parent_state,
                    parent_checkpoint,
                )
                or not self._checkpoint_complete(
                    completion_state,
                    completed_checkpoint,
                )
                or completed_checkpoint.model_dump(
                    mode="json",
                    exclude_none=False,
                )
                != checkpoint.model_dump(
                    mode="json",
                    exclude_none=False,
                )
            ):
                return False

            for sequence, historical_checkpoint in enumerate(
                parent_checkpoints[:13],
                start=1,
            ):
                if self._checkpoint_complete(
                    parent_state,
                    historical_checkpoint,
                ) != (sequence < checkpoint.sequence):
                    return False
            for sequence, historical_checkpoint in enumerate(
                completion_checkpoints[:13],
                start=1,
            ):
                if self._checkpoint_complete(
                    completion_state,
                    historical_checkpoint,
                ) != (sequence <= checkpoint.sequence):
                    return False
            prior_completion_index = completion_index

        return (
            prior_completion_index == len(history) - 1
            and history[-1].revision_id == state.spec.revision_id
        )

    def readiness(
        self,
        state: UniversalProjectState,
        *,
        approval_service: ApprovalGateService | None = None,
        approval_generation_id: str | None = None,
        competency_service: Any | None = None,
        competency_generation_id: str | None = None,
        competency_subject_id: str | None = None,
    ) -> LifecycleReadiness:
        program = self._program(state)
        if (approval_service is None) != (approval_generation_id is None):
            raise ValueError(
                "release readiness requires both approval service and generation ID"
            )
        if (
            approval_service is not None
            and type(approval_service) is not ApprovalGateService
        ):
            raise TypeError(
                "release readiness requires the canonical ApprovalGateService"
            )
        competency_inputs = (
            competency_service,
            competency_generation_id,
            competency_subject_id,
        )
        if any(value is not None for value in competency_inputs) and not all(
            value is not None for value in competency_inputs
        ):
            raise ValueError(
                "competency readiness requires service, generation ID, and "
                "subject ID together"
            )
        if competency_service is not None:
            from .competency_awards import CompetencyAwardService

            if type(competency_service) is not CompetencyAwardService:
                raise TypeError(
                    "competency readiness requires the canonical "
                    "CompetencyAwardService"
                )
        trust_policy_compatible = (
            approval_service is None
            or approval_service.lifecycle_trust_policy_hash
            == self.trust_policy_hash
        )
        technical_release_authenticated = False
        if state.spec.release_state is ReleaseState.VERIFIED:
            try:
                self.authenticated_production_release_checkpoint(state)
            except ValueError:
                technical_release_authenticated = False
            else:
                technical_release_authenticated = True
        external_release_authorized = False
        if (
            technical_release_authenticated
            and trust_policy_compatible
            and approval_service is not None
            and approval_generation_id is not None
        ):
            external_release_authorized = self._verified_external_release(
                state,
                approval_service,
                approval_generation_id,
            )
        active = next(
            (
                checkpoint
                for checkpoint in program.lifecycle_checkpoints
                if not self._checkpoint_complete(state, checkpoint)
            ),
            None,
        )
        complete_packages = {
            package.id
            for package in program.work_packages
            if package.status in {"completed", "passed", "not_applicable"}
        }
        ready_packages = tuple(
            package.id
            for package in program.work_packages
            if package.status in {"pending", "ready", "blocked"}
            and set(package.dependency_work_package_ids).issubset(complete_packages)
        )
        active_packages = tuple(
            package.id
            for package in program.work_packages
            if package.status in {"active", "running"}
        )
        mandatory_claims = tuple(
            claim
            for claim in program.claim_evidence_graph.claims
            if claim.mandatory
        )
        bindings = {
            binding.id: binding
            for binding in program.claim_evidence_graph.evidence_bindings
        }
        evidence = {record.id: record for record in state.spec.evidence}
        passing = tuple(
            claim
            for claim in mandatory_claims
            if claim.status == "passed"
            and not claim.stale
            and claim.evidence_binding_ids
            and all(
                (binding := bindings.get(binding_id)) is not None
                and binding.current
                and binding.revision_id == program.revision_id
                and (record := evidence.get(binding.evidence_id)) is not None
                and state.evidence_is_current(record)
                for binding_id in claim.evidence_binding_ids
            )
        )
        boundary = next(
            (
                record
                for record in program.release_boundaries
                if record.kind == "final_release"
            ),
            None,
        )
        boundary_status = boundary.status if boundary is not None else "missing"
        pre_release_checkpoints = tuple(
            checkpoint
            for checkpoint in program.lifecycle_checkpoints
            if checkpoint.sequence < 13
        )
        pre_release_complete = all(
            self._checkpoint_release_satisfied(state, checkpoint)
            for checkpoint in pre_release_checkpoints
        )
        mandatory_requirement_ids = (
            set(boundary.mandatory_requirement_ids) if boundary is not None else set()
        )
        boundary_claim_ids = set(boundary.claim_ids) if boundary is not None else set()
        passing_by_requirement = {
            requirement_id: {
                claim.id
                for claim in passing
                if requirement_id in claim.requirement_ids
                and claim.id in boundary_claim_ids
            }
            for requirement_id in mandatory_requirement_ids
        }
        mandatory_coverage_complete = bool(mandatory_requirement_ids) and all(
            passing_by_requirement[requirement_id]
            for requirement_id in mandatory_requirement_ids
        )
        blockers: list[str] = []
        if not pre_release_complete:
            blockers.append(
                "lifecycle checkpoints through validation are incomplete"
            )
        if not technical_release_authenticated:
            blockers.append(
                "authenticated production-release checkpoint chain is incomplete"
            )
        if not trust_policy_compatible:
            blockers.append(
                "release authorization evaluator trust policy does not match "
                "readiness policy"
            )
        if program.stale_record_ids:
            blockers.append("stale engineering records remain")
        if not mandatory_claims:
            blockers.append("no mandatory engineering claims are defined")
        elif len(passing) != len(mandatory_claims):
            blockers.append("mandatory claims lack current passing evidence")
        if not mandatory_requirement_ids:
            blockers.append("final release boundary has no mandatory requirements")
        elif not mandatory_coverage_complete:
            blockers.append(
                "final release requirements lack boundary-bound passing claims"
            )
        if boundary is None:
            blockers.append("final release boundary is missing")
        elif boundary_status not in {"release_ready", "released"}:
            blockers.append("technical release boundary is not release-ready")
        if not external_release_authorized:
            blockers.append(
                "immutable configuration-bound human ReleaseAuthorization is absent"
            )
        can_release = (
            pre_release_complete
            and technical_release_authenticated
            and not program.stale_record_ids
            and bool(mandatory_claims)
            and len(passing) == len(mandatory_claims)
            and mandatory_coverage_complete
            and boundary is not None
            and boundary_status in {"release_ready", "released"}
            and external_release_authorized
        )
        advisory_competency_gap_count = sum(
            requirement.gap > 0
            for requirement in program.competency_graph.requirements
        )
        if competency_service is not None:
            verified_competency_gap_count = (
                competency_service.verified_competency_gap_count(
                    generation_id=competency_generation_id,
                    candidate_state=state,
                    subject_id=competency_subject_id,
                )
            )
            competency_authority_verified = True
        else:
            verified_competency_gap_count = sum(
                requirement.required_level >= 3
                or requirement.gap > 0
                for requirement in program.competency_graph.requirements
            )
            competency_authority_verified = False
        return LifecycleReadiness(
            project_id=program.project_id,
            revision_id=program.revision_id,
            active_stage=active.stage if active is not None else None,
            completed_stage_count=sum(
                self._checkpoint_complete(state, checkpoint)
                for checkpoint in program.lifecycle_checkpoints
            ),
            total_stage_count=len(program.lifecycle_checkpoints),
            active_work_package_ids=active_packages,
            ready_work_package_ids=ready_packages,
            competency_gap_count=verified_competency_gap_count,
            advisory_competency_gap_count=advisory_competency_gap_count,
            verified_competency_gap_count=verified_competency_gap_count,
            competency_authority_verified=competency_authority_verified,
            stale_record_count=len(program.stale_record_ids),
            mandatory_claim_count=len(mandatory_claims),
            passing_mandatory_claim_count=len(passing),
            release_boundary_status=boundary_status,
            external_release_authorized=external_release_authorized,
            can_release=can_release,
            blockers=tuple(blockers),
        )

    def transition(
        self,
        state: UniversalProjectState,
        command: LifecycleCommand,
        *,
        new_revision_id: str,
        created_at: str,
    ) -> tuple[UniversalProjectState, LifecycleTransitionReceipt]:
        program = self._program(state)
        if state.calculate_state_hash() != state.state_hash:
            raise ValueError("lifecycle intake state hash is stale")
        if (
            command.expected_revision_id != state.spec.revision_id
            or command.expected_state_hash != state.state_hash
        ):
            raise ValueError("lifecycle command parent revision or state hash is stale")
        if new_revision_id == state.spec.revision_id:
            raise ValueError("lifecycle transition requires a new revision identity")
        active = next(
            (
                checkpoint
                for checkpoint in program.lifecycle_checkpoints
                if not self._checkpoint_complete(state, checkpoint)
            ),
            None,
        )
        if active is None:
            raise ValueError("engineering lifecycle has no remaining checkpoint")
        if active.sequence > 13:
            raise ValueError(
                "post-release lifecycle stages require append-only operational "
                "records bound to a ReleaseAuthorization"
            )
        if command.stage is not active.stage:
            raise ValueError(
                f"active lifecycle checkpoint is {active.stage.value}, "
                f"not {command.stage.value}"
            )
        known_evidence = {record.id: record for record in state.spec.evidence}
        unknown_evidence = set(command.evidence_ids) - set(known_evidence)
        if unknown_evidence:
            raise ValueError(
                f"lifecycle command refers to unknown evidence: {sorted(unknown_evidence)}"
            )
        allowed_outputs = set(self.allowed_output_record_ids(state, command.stage))
        invalid_outputs = set(command.output_record_ids) - allowed_outputs
        if invalid_outputs:
            raise ValueError(
                f"{command.stage.value} output records are unrelated to the stage: "
                f"{sorted(invalid_outputs)}"
            )
        record_payloads = self._record_payloads(state)
        output_record_hashes = {
            record_id: _canonical_hash(record_payloads[record_id])
            for record_id in command.output_record_ids
        }
        evidence_record_hashes = {
            evidence_id: _canonical_hash(record_payloads[evidence_id])
            for evidence_id in command.evidence_ids
        }
        output_record_semantic_hashes = self._semantic_record_hashes(
            state,
            command.output_record_ids,
        )
        evidence_record_semantic_hashes = self._semantic_record_hashes(
            state,
            command.evidence_ids,
        )
        current_record_hashes = {
            **output_record_hashes,
            **evidence_record_hashes,
        }
        (
            prior_unresolved_unsupported,
            unresolved_unsupported,
            resolved_unsupported,
            obligation_record_hash_history,
        ) = self._resolve_unsupported_obligations(
            active,
            command=command,
            current_record_hashes=current_record_hashes,
        )
        missing_required = set(active.required_evidence_ids) - set(command.evidence_ids)
        untrusted_physical = tuple(
            evidence_id
            for evidence_id in command.evidence_ids
            if self._is_physical_evidence(known_evidence[evidence_id].evidence_type)
        )
        (
            disposition,
            checkpoint_status,
            blockers,
            unsupported,
        ) = self._decide(
            command,
            active,
            missing_required=missing_required,
            untrusted_physical=untrusted_physical,
            has_stage_output=bool(command.output_record_ids),
            unresolved_unsupported=unresolved_unsupported,
            technical_release_ready=any(
                boundary.kind == "final_release"
                and boundary.status in {"release_ready", "released"}
                for boundary in program.release_boundaries
            ),
        )
        criterion_results = self._evaluate_exit_criteria(
            active,
            state=state,
            output_record_hashes=output_record_hashes,
            evidence_record_hashes=evidence_record_hashes,
            evaluations=command.criterion_evaluations,
            prior_unresolved_unsupported_obligations=(
                prior_unresolved_unsupported
            ),
            unsupported_obligation_resolutions=(
                command.unsupported_obligation_resolutions
            ),
        )
        satisfied_exit_criteria = tuple(
            result.criterion
            for result in criterion_results
            if result.status == "satisfied"
        )
        all_exit_criteria_satisfied = bool(active.exit_criteria) and len(
            satisfied_exit_criteria
        ) == len(active.exit_criteria)
        if (
            command.unsupported_obligation_resolutions
            and not all_exit_criteria_satisfied
        ):
            raise ValueError(
                "lifecycle obligation resolution requires qualified satisfied "
                "criterion evaluations"
            )
        if (
            disposition is LifecycleDisposition.COMPLETED
            and not all_exit_criteria_satisfied
        ):
            disposition = LifecycleDisposition.PARTIAL
            checkpoint_status = "blocked"
            blockers = tuple(
                dict.fromkeys(
                    (
                        *blockers,
                        *(
                            f"exit criterion lacks a qualified satisfied evaluation: "
                            f"{criterion}"
                            for criterion in active.exit_criteria
                            if criterion not in satisfied_exit_criteria
                        ),
                        *(
                            ("checkpoint declares no exit criteria",)
                            if not active.exit_criteria
                            else ()
                        ),
                    )
                )
            )
        command_hash = _canonical_hash(command)
        updated_checkpoint = active.model_copy(
            update={
                "status": checkpoint_status,
                "required_evidence_ids": tuple(
                    dict.fromkeys(
                        (*active.required_evidence_ids, *command.evidence_ids)
                    )
                ),
                "output_record_ids": tuple(command.output_record_ids),
                "output_record_hashes": output_record_hashes,
                "output_record_semantic_hashes": (
                    output_record_semantic_hashes
                ),
                "evidence_record_hashes": evidence_record_hashes,
                "evidence_record_semantic_hashes": (
                    evidence_record_semantic_hashes
                ),
                "exit_criteria_satisfied": satisfied_exit_criteria,
                "exit_criterion_results": criterion_results,
                "evaluated_parent_revision_id": state.spec.revision_id,
                "evaluated_parent_state_hash": state.state_hash,
                "committed_revision_id": new_revision_id,
                "prior_unresolved_unsupported_obligations": (
                    prior_unresolved_unsupported
                ),
                "evaluated_unsupported_obligation_resolutions": (
                    command.unsupported_obligation_resolutions
                ),
                "unresolved_unsupported_obligations": unresolved_unsupported,
                "resolved_unsupported_obligations": resolved_unsupported,
                "unsupported_obligation_record_hash_history": (
                    obligation_record_hash_history
                ),
            }
        )
        updated_checkpoint = updated_checkpoint.model_copy(
            update={
                "completion_authentication_tags": (
                    self._sign_checkpoint_completion(
                        updated_checkpoint,
                        criterion_results,
                    )
                )
            }
        )
        checkpoints = tuple(
            updated_checkpoint if item.id == active.id else item
            for item in program.lifecycle_checkpoints
        )
        notebook_entry = NotebookEntry(
            id=f"notebook-entry-{command_hash[:20]}",
            sequence=len(program.notebook.entries) + 1,
            created_at=created_at,
            author=command.actor,
            entry_type="lifecycle_transition",
            text=command.concise_rationale,
            dependency_ids=(active.id,),
            record_references=tuple(command.output_record_ids),
            evidence_ids=tuple(command.evidence_ids),
            limitations=tuple(
                dict.fromkeys(
                    (
                        *blockers,
                        *unsupported,
                        *command.specialist_or_authority_needs,
                    )
                )
            ),
            equations=command.equations,
            assumptions=command.assumptions,
            alternatives=command.alternatives,
            command_id=command.command_id,
            command_hash=command_hash,
            resource_usage=command.resource_usage,
        )
        notebook = EngineeringNotebook(
            id=program.notebook.id,
            entries=(*program.notebook.entries, notebook_entry),
            **(program.notebook.model_extra or {}),
        )
        carried_bindings = tuple(
            binding.model_copy(
                update={
                    "revision_id": new_revision_id,
                    "validity": "carried_forward",
                    "carried_forward_from_revision_id": binding.revision_id,
                }
            )
            if binding.current
            else binding
            for binding in program.claim_evidence_graph.evidence_bindings
        )
        program_payload = program.model_dump(mode="json")
        program_payload.update(
            {
                "parent_revision_id": program.revision_id,
                "revision_id": new_revision_id,
                "updated_at": created_at,
                "lifecycle_checkpoints": checkpoints,
                "notebook": notebook,
                "claim_evidence_graph": (
                    program.claim_evidence_graph.model_copy(
                        update={"evidence_bindings": carried_bindings}
                    )
                ),
            }
        )
        new_program = EngineeringProgram.model_validate(program_payload)
        new_spec = state.spec.model_copy(
            update={
                "parent_revision_id": state.spec.revision_id,
                "revision_id": new_revision_id,
                "updated_at": created_at,
                "release_state": (
                    ReleaseState.VERIFIED
                    if active.stage is LifecycleStage.PRODUCTION_RELEASE
                    and disposition is LifecycleDisposition.COMPLETED
                    else ReleaseState.PROPOSED
                ),
                "tasks": [
                    task.model_copy(
                        update={"graph_revision_id": new_revision_id}
                    )
                    for task in state.spec.tasks
                ],
                "alternatives": [
                    alternative.model_copy(
                        update={"graph_revision_id": new_revision_id}
                    )
                    for alternative in state.spec.alternatives
                ],
                "artifacts": [
                    artifact.model_copy(update={"revision_id": new_revision_id})
                    for artifact in state.spec.artifacts
                ],
            }
        )
        new_graph = state.graph.model_copy(
            update={
                "parent_revision_id": state.graph.revision_id,
                "revision_id": new_revision_id,
                "nodes": [
                    node.model_copy(update={"revision_id": new_revision_id})
                    for node in state.graph.nodes
                ],
                "edges": [
                    edge.model_copy(update={"revision_id": new_revision_id})
                    for edge in state.graph.edges
                ],
                "workflow": [
                    stage.model_copy(
                        update={"graph_revision_id": new_revision_id}
                    )
                    for stage in state.graph.workflow
                ],
            }
        )
        carried_evidence = tuple(
            self._carry_evidence(
                state,
                evidence,
                target_spec=new_spec,
                target_graph=new_graph,
                target_program=new_program,
            )
            for evidence in state.spec.evidence
        )
        new_spec = new_spec.model_copy(
            update={"evidence": list(carried_evidence)}
        )
        transitioned = state.commit_revision(
            spec=new_spec,
            graph=new_graph,
            engineering_program=new_program,
            actor=command.actor,
            reason=(
                f"lifecycle {command.stage.value}: {disposition.value}"
            ),
            created_at=created_at,
        )
        next_stage = next(
            (
                checkpoint.stage
                for checkpoint in new_program.lifecycle_checkpoints
                if not self._checkpoint_complete(transitioned, checkpoint)
            ),
            None,
        )
        receipt = LifecycleTransitionReceipt(
            receipt_id=f"lifecycle-receipt-{content_sha256([command_hash, transitioned.state_hash])[:20]}",
            command_id=command.command_id,
            project_id=program.project_id,
            program_id=program.program_id,
            stage=command.stage,
            checkpoint_id=active.id,
            checkpoint_status=checkpoint_status,
            disposition=disposition,
            prior_revision_id=state.spec.revision_id,
            new_revision_id=transitioned.spec.revision_id,
            prior_state_hash=state.state_hash,
            new_state_hash=transitioned.state_hash,
            command_hash=command_hash,
            evidence_ids=tuple(command.evidence_ids),
            output_record_ids=tuple(command.output_record_ids),
            output_record_hashes=output_record_hashes,
            exit_criteria_satisfied=satisfied_exit_criteria,
            criterion_results=criterion_results,
            blockers=blockers,
            unsupported_obligations=unsupported,
            next_stage=next_stage,
            created_at=created_at,
        )
        return transitioned, receipt

    @staticmethod
    def _resolve_unsupported_obligations(
        checkpoint: LifecycleCheckpoint,
        *,
        command: LifecycleCommand,
        current_record_hashes: dict[str, str],
    ) -> tuple[
        tuple[str, ...],
        tuple[str, ...],
        dict[str, dict[str, str]],
        dict[str, tuple[str, ...]],
    ]:
        extra = checkpoint.model_extra or {}
        prior_unresolved_value = extra.get(
            "unresolved_unsupported_obligations",
            (),
        )
        if not isinstance(prior_unresolved_value, (list, tuple)) or any(
            not isinstance(obligation, str) or not obligation.strip()
            for obligation in prior_unresolved_value
        ):
            raise ValueError(
                "lifecycle checkpoint unsupported obligations are malformed"
            )
        prior_unresolved = tuple(dict.fromkeys(prior_unresolved_value))

        history_value = extra.get(
            "unsupported_obligation_record_hash_history",
            {},
        )
        if not isinstance(history_value, dict):
            raise ValueError(
                "lifecycle checkpoint obligation record history is malformed"
            )
        history: dict[str, tuple[str, ...]] = {}
        for record_id, hashes in history_value.items():
            if (
                not isinstance(record_id, str)
                or not record_id.strip()
                or not isinstance(hashes, (list, tuple))
                or any(not isinstance(value, str) for value in hashes)
            ):
                raise ValueError(
                    "lifecycle checkpoint obligation record history is malformed"
                )
            history[record_id] = tuple(dict.fromkeys(hashes))
        prior_output_hashes = extra.get("output_record_hashes", {})
        if not isinstance(prior_output_hashes, dict) or any(
            not isinstance(record_id, str)
            or not isinstance(record_hash, str)
            for record_id, record_hash in prior_output_hashes.items()
        ):
            raise ValueError(
                "lifecycle checkpoint output record hashes are malformed"
            )
        for record_id, record_hash in prior_output_hashes.items():
            history[record_id] = tuple(
                dict.fromkeys((*history.get(record_id, ()), record_hash))
            )

        resolved_value = extra.get("resolved_unsupported_obligations", {})
        if not isinstance(resolved_value, dict):
            raise ValueError(
                "lifecycle checkpoint obligation resolutions are malformed"
            )
        resolved: dict[str, dict[str, str]] = {}
        for obligation, bindings in resolved_value.items():
            if (
                not isinstance(obligation, str)
                or not obligation.strip()
                or not isinstance(bindings, dict)
                or any(
                    not isinstance(record_id, str)
                    or not isinstance(record_hash, str)
                    for record_id, record_hash in bindings.items()
                )
            ):
                raise ValueError(
                    "lifecycle checkpoint obligation resolutions are malformed"
                )
            resolved[obligation] = dict(bindings)

        requested_resolutions = command.unsupported_obligation_resolutions
        unknown_obligations = set(requested_resolutions) - set(prior_unresolved)
        if unknown_obligations:
            raise ValueError(
                "lifecycle obligation resolution does not match a prior obligation: "
                f"{sorted(unknown_obligations)}"
            )
        for obligation, record_ids in requested_resolutions.items():
            unknown_records = set(record_ids) - set(current_record_hashes)
            if unknown_records:
                raise ValueError(
                    "lifecycle obligation resolution records are not bound by the "
                    f"current command: {sorted(unknown_records)}"
                )
            newly_bound = {
                record_id: current_record_hashes[record_id]
                for record_id in record_ids
                if record_id not in history
            }
            if not newly_bound:
                raise ValueError(
                    "lifecycle obligation resolution requires at least one "
                    "never-before-bound record ID"
                )
            resolved[obligation] = {
                record_id: current_record_hashes[record_id]
                for record_id in record_ids
            }

        unresolved = tuple(
            dict.fromkeys(
                (
                    *(
                        obligation
                        for obligation in prior_unresolved
                        if obligation not in requested_resolutions
                    ),
                    *command.unsupported_obligations,
                )
            )
        )
        updated_history = dict(history)
        for record_id, record_hash in current_record_hashes.items():
            updated_history[record_id] = tuple(
                dict.fromkeys((*updated_history.get(record_id, ()), record_hash))
            )
        return prior_unresolved, unresolved, resolved, updated_history

    def _decide(
        self,
        command: LifecycleCommand,
        checkpoint: LifecycleCheckpoint,
        *,
        missing_required: set[str],
        untrusted_physical: tuple[str, ...],
        has_stage_output: bool,
        unresolved_unsupported: tuple[str, ...],
        technical_release_ready: bool,
    ) -> tuple[
        LifecycleDisposition,
        str,
        tuple[str, ...],
        tuple[str, ...],
    ]:
        if command.refusal_reason is not None:
            reason = command.refusal_reason.strip()
            if not reason:
                raise ValueError("lifecycle refusal reason must not be blank")
            return (
                LifecycleDisposition.REFUSED,
                "refused",
                (reason,),
                unresolved_unsupported,
            )
        if command.blocking_questions:
            return (
                LifecycleDisposition.CLARIFICATION_REQUIRED,
                "blocked",
                tuple(command.blocking_questions),
                unresolved_unsupported,
            )
        if command.missing_capability_ids:
            return (
                LifecycleDisposition.ACQUIRE_CAPABILITY,
                "blocked",
                tuple(
                    f"missing capability: {item}"
                    for item in command.missing_capability_ids
                ),
                unresolved_unsupported,
            )
        blockers = tuple(
            dict.fromkeys(
                (
                    *(
                        f"required evidence absent: {item}"
                        for item in sorted(missing_required)
                    ),
                    *(
                        f"physical evidence is not host-authenticated: {item}"
                        for item in untrusted_physical
                    ),
                    *(
                        ("technical release boundary is not release-ready",)
                        if checkpoint.stage is LifecycleStage.PRODUCTION_RELEASE
                        and not technical_release_ready
                        else ()
                    ),
                )
            )
        )
        unsupported = unresolved_unsupported
        if blockers or unsupported:
            if (
                command.allow_partial_progress
                and checkpoint.stage is not LifecycleStage.PRODUCTION_RELEASE
                and has_stage_output
            ):
                return (
                    LifecycleDisposition.PARTIAL,
                    "completed_partial",
                    blockers,
                    unsupported,
                )
            return (
                LifecycleDisposition.PARTIAL,
                "blocked",
                blockers,
                unsupported,
            )
        if not has_stage_output:
            raise ValueError(
                "completed lifecycle checkpoint requires a stage-specific output record"
            )
        return LifecycleDisposition.COMPLETED, "completed", (), ()

    @staticmethod
    def _program(state: UniversalProjectState) -> EngineeringProgram:
        program = state.engineering_program
        if program is None:
            raise ValueError(
                "lifecycle execution requires a materialized EngineeringProgram"
            )
        return program

    @staticmethod
    def _checkpoint_has_unresolved(
        checkpoint: LifecycleCheckpoint,
    ) -> bool:
        extra = checkpoint.model_extra or {}
        unresolved = extra.get("unresolved_unsupported_obligations", ())
        if not isinstance(unresolved, (list, tuple)) or any(
            not isinstance(obligation, str) or not obligation.strip()
            for obligation in unresolved
        ):
            raise ValueError(
                "lifecycle checkpoint unsupported obligations are malformed"
            )
        return bool(unresolved)

    @staticmethod
    def _checkpoint_completion_payload(
        checkpoint: LifecycleCheckpoint,
        results: tuple[LifecycleCriterionResult, ...],
    ) -> dict[str, Any]:
        extra = checkpoint.model_extra or {}
        contract_version = (
            LIFECYCLE_CHECKPOINT_AUTHENTICATION_CONTRACT_VERSION
            if "committed_revision_id" in extra
            else LIFECYCLE_CHECKPOINT_AUTHENTICATION_LEGACY_VERSION
        )
        payload = {
            "contract_id": LIFECYCLE_CHECKPOINT_AUTHENTICATION_CONTRACT_ID,
            "contract_version": contract_version,
            "checkpoint_id": checkpoint.id,
            "stage": checkpoint.stage.value,
            "sequence": checkpoint.sequence,
            "status": checkpoint.status,
            "entry_criteria": checkpoint.entry_criteria,
            "exit_criteria": checkpoint.exit_criteria,
            "required_evidence_ids": checkpoint.required_evidence_ids,
            "authority_record_ids": checkpoint.authority_record_ids,
            "output_record_ids": extra.get("output_record_ids", ()),
            "output_record_hashes": extra.get("output_record_hashes", {}),
            "output_record_semantic_hashes": extra.get(
                "output_record_semantic_hashes",
                {},
            ),
            "evidence_record_hashes": extra.get("evidence_record_hashes", {}),
            "evidence_record_semantic_hashes": extra.get(
                "evidence_record_semantic_hashes",
                {},
            ),
            "exit_criteria_satisfied": extra.get(
                "exit_criteria_satisfied",
                (),
            ),
            "criterion_result_hashes": tuple(
                result.result_hash for result in results
            ),
            "evaluated_parent_revision_id": extra.get(
                "evaluated_parent_revision_id"
            ),
            "evaluated_parent_state_hash": extra.get(
                "evaluated_parent_state_hash"
            ),
            "prior_unresolved_unsupported_obligations": extra.get(
                "prior_unresolved_unsupported_obligations",
                (),
            ),
            "evaluated_unsupported_obligation_resolutions": extra.get(
                "evaluated_unsupported_obligation_resolutions",
                {},
            ),
            "unresolved_unsupported_obligations": extra.get(
                "unresolved_unsupported_obligations",
                (),
            ),
            "resolved_unsupported_obligations": extra.get(
                "resolved_unsupported_obligations",
                {},
            ),
            "unsupported_obligation_record_hash_history": extra.get(
                "unsupported_obligation_record_hash_history",
                {},
            ),
        }
        if contract_version == (
            LIFECYCLE_CHECKPOINT_AUTHENTICATION_CONTRACT_VERSION
        ):
            payload["committed_revision_id"] = extra[
                "committed_revision_id"
            ]
        return payload

    def _sign_checkpoint_completion(
        self,
        checkpoint: LifecycleCheckpoint,
        results: tuple[LifecycleCriterionResult, ...],
    ) -> dict[str, str]:
        payload = self._checkpoint_completion_payload(checkpoint, results)
        tags: dict[str, str] = {}
        for result in results:
            if (
                result.trust_root_id is None
                or result.issuer_id is None
                or result.source_evaluation_id is None
            ):
                continue
            trust_key = self._trusted_evaluator_keys.get(
                (result.trust_root_id, result.issuer_id)
            )
            if trust_key is None:
                raise ValueError(
                    "lifecycle criterion result issuer or trust root is not trusted"
                )
            tags[result.result_id] = _criterion_signature(
                trust_key,
                {
                    "checkpoint_completion": payload,
                    "criterion_result_id": result.result_id,
                },
            )
        return tags

    def _checkpoint_complete(
        self,
        state: UniversalProjectState,
        checkpoint: LifecycleCheckpoint,
    ) -> bool:
        if checkpoint.status not in self._COMPLETED:
            return False
        try:
            if self._checkpoint_has_unresolved(checkpoint):
                return False
            if (
                not checkpoint.exit_criteria
                or len(set(checkpoint.exit_criteria))
                != len(checkpoint.exit_criteria)
            ):
                return False
            extra = checkpoint.model_extra or {}
            if tuple(extra.get("exit_criteria_satisfied", ())) != tuple(
                checkpoint.exit_criteria
            ):
                return False
            raw_results = extra.get("exit_criterion_results", ())
            if not isinstance(raw_results, (list, tuple)) or len(
                raw_results
            ) != len(checkpoint.exit_criteria):
                return False
            output_record_hashes = extra.get("output_record_hashes", {})
            if not isinstance(output_record_hashes, dict) or not output_record_hashes:
                return False
            output_record_semantic_hashes = extra.get(
                "output_record_semantic_hashes",
                {},
            )
            evidence_record_hashes = extra.get("evidence_record_hashes", {})
            evidence_record_semantic_hashes = extra.get(
                "evidence_record_semantic_hashes",
                {},
            )
            hash_maps = (
                output_record_hashes,
                output_record_semantic_hashes,
                evidence_record_hashes,
                evidence_record_semantic_hashes,
            )
            if any(
                not isinstance(value, dict)
                or any(
                    not isinstance(record_id, str)
                    or not record_id.strip()
                    or not isinstance(record_hash, str)
                    or len(record_hash) != 64
                    or any(
                        character not in "0123456789abcdef"
                        for character in record_hash
                    )
                    for record_id, record_hash in value.items()
                )
                for value in hash_maps
            ):
                return False
            output_record_ids = extra.get("output_record_ids", ())
            if (
                not isinstance(output_record_ids, (list, tuple))
                or len(set(output_record_ids)) != len(output_record_ids)
                or set(output_record_ids) != set(output_record_hashes)
                or set(output_record_ids)
                != set(output_record_semantic_hashes)
                or set(checkpoint.required_evidence_ids)
                != set(evidence_record_hashes)
                or set(evidence_record_hashes)
                != set(evidence_record_semantic_hashes)
            ):
                return False
            if not set(output_record_ids).issubset(
                self.allowed_output_record_ids(
                    state,
                    checkpoint.stage,
                    include_used=True,
                )
            ):
                return False
            evaluated_parent_revision_id = extra.get(
                "evaluated_parent_revision_id"
            )
            evaluated_parent_state_hash = extra.get(
                "evaluated_parent_state_hash"
            )
            if (
                not isinstance(evaluated_parent_revision_id, str)
                or not evaluated_parent_revision_id.strip()
                or not isinstance(evaluated_parent_state_hash, str)
                or len(evaluated_parent_state_hash) != 64
                or any(
                    character not in "0123456789abcdef"
                    for character in evaluated_parent_state_hash
                )
            ):
                return False
            prior_unresolved = extra.get(
                "prior_unresolved_unsupported_obligations",
                (),
            )
            evaluated_resolutions = extra.get(
                "evaluated_unsupported_obligation_resolutions",
                {},
            )
            if (
                not isinstance(prior_unresolved, (list, tuple))
                or any(
                    not isinstance(obligation, str) or not obligation.strip()
                    for obligation in prior_unresolved
                )
                or not isinstance(evaluated_resolutions, dict)
            ):
                return False
            source_evaluation_ids: set[str] = set()
            result_ids: set[str] = set()
            results: list[LifecycleCriterionResult] = []
            for criterion, raw_result in zip(
                checkpoint.exit_criteria,
                raw_results,
                strict=True,
            ):
                if isinstance(raw_result, BaseModel):
                    raw_result = raw_result.model_dump(
                        mode="json",
                        exclude_none=False,
                    )
                if not isinstance(raw_result, dict):
                    return False
                raw_result_hash = raw_result.get("result_hash")
                raw_evaluation_hash = raw_result.get(
                    "source_evaluation_hash"
                )
                if (
                    not isinstance(raw_result_hash, str)
                    or len(raw_result_hash) != 64
                    or any(
                        character not in "0123456789abcdef"
                        for character in raw_result_hash
                    )
                    or not isinstance(raw_evaluation_hash, str)
                    or len(raw_evaluation_hash) != 64
                    or any(
                        character not in "0123456789abcdef"
                        for character in raw_evaluation_hash
                    )
                ):
                    return False
                result = LifecycleCriterionResult.model_validate(raw_result)
                if (
                    result.checkpoint_id != checkpoint.id
                    or result.stage is not checkpoint.stage
                    or result.criterion != criterion
                    or result.status != "satisfied"
                    or result.output_record_hashes != output_record_hashes
                    or result.evidence_record_hashes
                    != evidence_record_hashes
                    or result.parent_revision_id
                    != evaluated_parent_revision_id
                    or result.parent_state_hash != evaluated_parent_state_hash
                    or tuple(
                        result.prior_unresolved_unsupported_obligations
                    )
                    != tuple(prior_unresolved)
                    or result.unsupported_obligation_resolutions
                    != evaluated_resolutions
                    or result.source_evaluation_id is None
                    or result.source_evaluation_id in source_evaluation_ids
                    or result.result_id in result_ids
                    or result.result_hash != raw_result_hash
                    or result.source_evaluation_hash
                    != raw_evaluation_hash
                ):
                    return False
                evaluation = self._evaluation_from_result(result)
                self._authenticate_criterion_evaluation(evaluation)
                if evaluation.evaluation_hash != raw_evaluation_hash:
                    return False
                source_evaluation_ids.add(result.source_evaluation_id)
                result_ids.add(result.result_id)
                results.append(result)
            completion_tags = extra.get("completion_authentication_tags", {})
            if (
                not isinstance(completion_tags, dict)
                or set(completion_tags) != result_ids
                or any(
                    not isinstance(tag, str)
                    or len(tag) != 64
                    or any(
                        character not in "0123456789abcdef"
                        for character in tag
                    )
                    for tag in completion_tags.values()
                )
            ):
                return False
            result_tuple = tuple(results)
            completion_payload = self._checkpoint_completion_payload(
                checkpoint,
                result_tuple,
            )
            for result in result_tuple:
                if result.trust_root_id is None or result.issuer_id is None:
                    return False
                trust_key = self._trusted_evaluator_keys.get(
                    (result.trust_root_id, result.issuer_id)
                )
                if trust_key is None:
                    return False
                expected_tag = _criterion_signature(
                    trust_key,
                    {
                        "checkpoint_completion": completion_payload,
                        "criterion_result_id": result.result_id,
                    },
                )
                if not hmac.compare_digest(
                    completion_tags[result.result_id],
                    expected_tag,
                ):
                    return False
            current_output_semantic_hashes = self._semantic_record_hashes(
                state,
                tuple(output_record_ids),
                require_current=True,
            )
            current_evidence_semantic_hashes = self._semantic_record_hashes(
                state,
                tuple(evidence_record_hashes),
                require_current=True,
            )
            return (
                current_output_semantic_hashes
                == output_record_semantic_hashes
                and current_evidence_semantic_hashes
                == evidence_record_semantic_hashes
            )
        except (TypeError, ValueError):
            return False

    def _checkpoint_release_satisfied(
        self,
        state: UniversalProjectState,
        checkpoint: LifecycleCheckpoint,
    ) -> bool:
        return (
            checkpoint.status in self._RELEASE_SATISFIED
            and self._checkpoint_complete(state, checkpoint)
        )

    @classmethod
    def allowed_output_record_ids(
        cls,
        state: UniversalProjectState,
        stage: LifecycleStage,
        *,
        include_used: bool = False,
    ) -> tuple[str, ...]:
        """Return canonical record IDs that can truthfully complete ``stage``."""

        program = cls._program(state)
        spec = state.spec
        tasks_by_kind: dict[str, set[str]] = {}
        for task in spec.tasks:
            tasks_by_kind.setdefault(task.task_type, set()).add(task.id)
        completed_task_ids = {
            task.id
            for task in spec.tasks
            if task.status.value == "completed"
            and (
                task.evidence_ids
                or task.output_hashes
            )
        }
        analysis_task_ids = set().union(
            tasks_by_kind.get("research", set()),
            tasks_by_kind.get("calculation", set()),
            tasks_by_kind.get("simulation", set()),
            tasks_by_kind.get("analysis", set()),
        )
        completed_analysis_task_ids = completed_task_ids & analysis_task_ids
        work_packages_by_task = {
            package.id
            for package in program.work_packages
            if package.status in {"completed", "passed"}
            and set(package.task_ids) & completed_analysis_task_ids
        }
        verification_task_ids = set().union(
            tasks_by_kind.get("requirement_verification", set()),
            tasks_by_kind.get("verification", set()),
            tasks_by_kind.get("inspection", set()),
        )
        verification_work_packages = {
            package.id
            for package in program.work_packages
            if package.status in {"completed", "passed"}
            and set(package.task_ids) & verification_task_ids & completed_task_ids
        }
        geometry_task_ids = set().union(
            tasks_by_kind.get("geometry_generation", set()),
            tasks_by_kind.get("geometry_inspection", set()),
            tasks_by_kind.get("prototype", set()),
        )
        current_evidence = {
            record.id
            for record in spec.evidence
            if record.result.value == "pass"
            and state.evidence_is_current(record)
        }
        current_bindings = {
            binding.id
            for binding in program.claim_evidence_graph.evidence_bindings
            if binding.current
            and binding.revision_id == program.revision_id
            and binding.evidence_id in current_evidence
        }
        passing_claims = {
            claim.id
            for claim in program.claim_evidence_graph.claims
            if claim.status == "passed"
            and not claim.stale
            and claim.evidence_binding_ids
            and set(claim.evidence_binding_ids).issubset(current_bindings)
        }
        current_artifacts = {
            record.id
            for record in spec.artifacts
            if not record.stale and record.revision_id == spec.revision_id
        }
        passing_criteria = {
            record.id
            for record in spec.verification_criteria
            if record.result.value == "pass"
            and record.evidence_ids
            and set(record.evidence_ids).issubset(current_evidence)
        }
        validation_evidence = {
            record.id
            for record in spec.evidence
            if record.id in current_evidence
            and any(
                token in record.evidence_type.casefold()
                for token in (
                    "validation",
                    "physical",
                    "test_measurement",
                    "user_acceptance",
                    "field_trial",
                )
            )
        }
        operation_evidence = {
            record.id
            for record in spec.evidence
            if record.id in current_evidence
            and any(
                token in record.evidence_type.casefold()
                for token in ("operation", "service", "maintenance", "sustainment")
            )
        }
        retirement_evidence = {
            record.id
            for record in spec.evidence
            if record.id in current_evidence
            and any(
                token in record.evidence_type.casefold()
                for token in ("retirement", "disposal", "decommission")
            )
        }
        mapping: dict[LifecycleStage, set[str]] = {
            LifecycleStage.NEED: {program.need.id},
            LifecycleStage.STAKEHOLDER_REQUIREMENTS: {
                record.id for record in program.stakeholders
            },
            LifecycleStage.CONCEPT_OF_OPERATIONS: {
                program.concept_of_operations.id,
                *(record.id for record in program.operating_environments),
            },
            LifecycleStage.SYSTEM_REQUIREMENTS: {
                program.requirement_graph.id,
                *program.requirement_graph.requirement_ids,
                *program.requirement_graph.requirement_node_ids,
            },
            LifecycleStage.ARCHITECTURE_DEFINITION: {
                program.system_boundary.id,
            },
            LifecycleStage.CONCEPT_DESIGN: {
                *(record.id for record in program.decisions),
                *(record.id for record in spec.alternatives),
                *(record.id for record in spec.decisions),
            },
            LifecycleStage.PRELIMINARY_DESIGN: {
                *(record.id for record in program.configurations),
                *(record.id for record in program.budgets),
                *(record.id for record in program.risks),
            },
            LifecycleStage.DETAILED_DESIGN: {
                *current_artifacts,
                *(record.id for record in spec.parameters),
                *(record.id for record in spec.interfaces),
                *(record.id for record in spec.materials_and_processes),
            },
            LifecycleStage.ANALYSIS_AND_SIMULATION: {
                *completed_analysis_task_ids,
                *work_packages_by_task,
                *passing_claims,
                *current_bindings,
                *current_evidence,
            },
            LifecycleStage.PROTOTYPE_REALIZATION: {
                *(geometry_task_ids & completed_task_ids),
                *current_artifacts,
            },
            LifecycleStage.VERIFICATION: {
                *passing_criteria,
                *(verification_task_ids & completed_task_ids),
                *verification_work_packages,
                *passing_claims,
                *current_bindings,
                *current_evidence,
            },
            LifecycleStage.VALIDATION: {
                *passing_claims,
                *current_bindings,
                *validation_evidence,
            },
            LifecycleStage.PRODUCTION_RELEASE: {
                *(record.id for record in program.release_boundaries),
            },
            LifecycleStage.OPERATION_AND_SUSTAINMENT: {
                *(
                    record.id
                    for record in program.work_packages
                    if record.status in {"completed", "passed"}
                    and any(
                        token in record.stage.casefold()
                        for token in ("operation", "service", "sustainment")
                    )
                ),
                *operation_evidence,
            },
            LifecycleStage.RETIREMENT_AND_DISPOSAL: {
                *(
                    record.id
                    for record in program.decisions
                    if record.status in {"approved", "completed"}
                    and any(
                        token in (record.question + record.outcome).casefold()
                        for token in ("retire", "disposal", "decommission")
                    )
                ),
                *retirement_evidence,
            },
        }
        if include_used:
            return tuple(sorted(mapping[stage]))
        active = next(
            (
                checkpoint
                for checkpoint in program.lifecycle_checkpoints
                if checkpoint.status not in cls._COMPLETED
                or cls._checkpoint_has_unresolved(checkpoint)
            ),
            None,
        )
        used_by_other_checkpoints = {
            reference
            for entry in program.notebook.entries
            if entry.entry_type == "lifecycle_transition"
            and (active is None or active.id not in entry.dependency_ids)
            for reference in entry.record_references
        }
        return tuple(sorted(mapping[stage] - used_by_other_checkpoints))

    @classmethod
    def _record_entries(
        cls,
        state: UniversalProjectState,
    ) -> dict[str, tuple[BaseModel | None, dict[str, Any]]]:
        records: dict[str, tuple[BaseModel | None, dict[str, Any]]] = {}

        def visit(value: Any) -> None:
            if isinstance(value, BaseModel):
                payload = value.model_dump(mode="json", exclude_none=False)
                identifier = payload.get("id")
                if isinstance(identifier, str):
                    existing = records.get(identifier)
                    if existing is not None and existing[1] != payload:
                        raise ValueError(
                            f"record ID {identifier!r} has ambiguous lifecycle payloads"
                        )
                    records[identifier] = (value, payload)
                for field_name in value.__class__.model_fields:
                    visit(getattr(value, field_name))
                for child in (value.model_extra or {}).values():
                    visit(child)
                return
            if isinstance(value, dict):
                identifier = value.get("id")
                if isinstance(identifier, str):
                    existing = records.get(identifier)
                    if existing is not None and existing[1] != value:
                        raise ValueError(
                            f"record ID {identifier!r} has ambiguous lifecycle payloads"
                        )
                    records[identifier] = (None, value)
                for child in value.values():
                    visit(child)
                return
            if isinstance(value, (list, tuple)):
                for child in value:
                    visit(child)

        visit(state.spec)
        visit(state.graph)
        visit(cls._program(state))
        return records

    @classmethod
    def _record_payloads(
        cls,
        state: UniversalProjectState,
    ) -> dict[str, dict[str, Any]]:
        return {
            record_id: payload
            for record_id, (_record, payload) in cls._record_entries(state).items()
        }

    @staticmethod
    def _record_is_current_for_lifecycle(
        state: UniversalProjectState,
        record: BaseModel | None,
    ) -> bool:
        if isinstance(record, EngineeringTaskRecord):
            return record.graph_revision_id == state.spec.revision_id
        if isinstance(record, AlternativeRecord):
            return record.graph_revision_id == state.spec.revision_id
        if isinstance(record, ArtifactRecord):
            return (
                record.revision_id == state.spec.revision_id
                and not record.stale
            )
        if isinstance(record, (DesignNode, DesignEdge)):
            return record.revision_id == state.graph.revision_id
        if isinstance(record, WorkflowStageRecord):
            return record.graph_revision_id == state.graph.revision_id
        if isinstance(record, EvidenceBinding):
            program = state.engineering_program
            return (
                program is not None
                and record.current
                and record.revision_id == program.revision_id
            )
        if isinstance(record, UniversalEvidenceRecord):
            return state.evidence_is_current(record)
        return True

    @classmethod
    def _semantic_record_hashes(
        cls,
        state: UniversalProjectState,
        record_ids: tuple[str, ...],
        *,
        require_current: bool = False,
    ) -> dict[str, str]:
        entries = cls._record_entries(state)
        fingerprints: dict[str, str] = {}
        for record_id in record_ids:
            entry = entries.get(record_id)
            if entry is None:
                raise ValueError(
                    f"lifecycle record {record_id!r} is absent from current state"
                )
            record, raw_payload = entry
            if require_current and not cls._record_is_current_for_lifecycle(
                state,
                record,
            ):
                raise ValueError(
                    f"lifecycle record {record_id!r} is not current"
                )
            payload = dict(raw_payload)
            if isinstance(record, EngineeringTaskRecord):
                payload.pop("graph_revision_id", None)
            elif isinstance(record, AlternativeRecord):
                payload.pop("graph_revision_id", None)
            elif isinstance(record, ArtifactRecord):
                payload.pop("revision_id", None)
            elif isinstance(record, (DesignNode, DesignEdge)):
                payload.pop("revision_id", None)
            elif isinstance(record, WorkflowStageRecord):
                payload.pop("graph_revision_id", None)
            elif isinstance(record, EvidenceBinding):
                payload.pop("revision_id", None)
                payload.pop("carried_forward_from_revision_id", None)
                if record.validity in {"current", "carried_forward"}:
                    payload["validity"] = "applicable"
            elif isinstance(record, UniversalEvidenceRecord):
                payload.pop("carried_forward_from_revision_id", None)
                payload.pop("applicability_target", None)
                if record.validity in {"current", "carried_forward"}:
                    payload["validity"] = "applicable"
                target = UniversalProjectState._derive_evidence_applicability_target(
                    spec=state.spec,
                    graph=state.graph,
                    engineering_program=state.engineering_program,
                    evidence=record,
                )
                if target is None:
                    raise ValueError(
                        f"lifecycle evidence {record.id!r} has no derivable "
                        "applicability context"
                    )
                payload["dependency_fingerprint"] = target.dependency_fingerprint
                payload["configuration_fingerprint"] = (
                    target.configuration_fingerprint
                )
                payload["applicability_fingerprint"] = (
                    target.applicability_fingerprint
                )
            fingerprints[record_id] = _canonical_hash(
                {
                    "contract_id": LIFECYCLE_RECORD_FINGERPRINT_CONTRACT_ID,
                    "contract_version": (
                        LIFECYCLE_RECORD_FINGERPRINT_CONTRACT_VERSION
                    ),
                    "record_type": (
                        f"{record.__class__.__module__}."
                        f"{record.__class__.__qualname__}"
                        if record is not None
                        else "builtins.dict"
                    ),
                    "record": payload,
                }
            )
        return fingerprints

    @staticmethod
    def _evaluation_from_result(
        result: LifecycleCriterionResult,
    ) -> LifecycleCriterionEvaluation:
        return LifecycleCriterionEvaluation.model_validate(
            {
                "contract_id": result.evaluation_contract_id,
                "contract_version": result.evaluation_contract_version,
                "evaluation_id": result.source_evaluation_id,
                "checkpoint_id": result.checkpoint_id,
                "stage": result.stage,
                "criterion": result.criterion,
                "criterion_hash": result.criterion_hash,
                "trust_root_id": result.trust_root_id,
                "issuer_id": result.issuer_id,
                "evaluator_id": result.evaluator_id,
                "evaluator_version": result.evaluator_version,
                "status": result.status,
                "parent_revision_id": result.parent_revision_id,
                "parent_state_hash": result.parent_state_hash,
                "output_record_hashes": result.output_record_hashes,
                "evidence_record_hashes": result.evidence_record_hashes,
                "prior_unresolved_unsupported_obligations": (
                    result.prior_unresolved_unsupported_obligations
                ),
                "unsupported_obligation_resolutions": (
                    result.unsupported_obligation_resolutions
                ),
                "evaluation_method": result.evaluation_method,
                "summary": result.summary,
                "signature": result.source_evaluation_signature,
                "evaluation_hash": result.source_evaluation_hash,
            }
        )

    def _authenticate_criterion_evaluation(
        self,
        evaluation: LifecycleCriterionEvaluation,
    ) -> None:
        trust_key = self._trusted_evaluator_keys.get(
            (evaluation.trust_root_id, evaluation.issuer_id)
        )
        if trust_key is None:
            raise ValueError(
                "lifecycle criterion evaluation issuer or trust root is not trusted"
            )
        expected_signature = _criterion_signature(
            trust_key,
            evaluation.signature_payload(),
        )
        if not hmac.compare_digest(evaluation.signature, expected_signature):
            raise ValueError("lifecycle criterion evaluation signature is invalid")

    def _evaluate_exit_criteria(
        self,
        checkpoint: LifecycleCheckpoint,
        *,
        state: UniversalProjectState,
        output_record_hashes: dict[str, str],
        evidence_record_hashes: dict[str, str],
        evaluations: tuple[LifecycleCriterionEvaluation, ...],
        prior_unresolved_unsupported_obligations: tuple[str, ...],
        unsupported_obligation_resolutions: dict[str, tuple[str, ...]],
    ) -> tuple[LifecycleCriterionResult, ...]:
        """Validate explicit criterion evaluations against the exact parent inputs."""

        if len(set(checkpoint.exit_criteria)) != len(checkpoint.exit_criteria):
            raise ValueError("lifecycle checkpoint declares duplicate exit criteria")
        declared = set(checkpoint.exit_criteria)
        submitted: dict[str, LifecycleCriterionEvaluation] = {}
        for candidate in evaluations:
            evaluation = LifecycleCriterionEvaluation.model_validate(
                candidate.model_dump(mode="json", exclude_none=False)
            )
            self._authenticate_criterion_evaluation(evaluation)
            if evaluation.criterion not in declared:
                raise ValueError(
                    "lifecycle criterion evaluation targets an undeclared criterion"
                )
            if evaluation.criterion in submitted:
                raise ValueError(
                    "lifecycle criterion evaluation is duplicated for one criterion"
                )
            if (
                evaluation.checkpoint_id != checkpoint.id
                or evaluation.stage is not checkpoint.stage
            ):
                raise ValueError(
                    "lifecycle criterion evaluation targets the wrong checkpoint"
                )
            if (
                evaluation.parent_revision_id != state.spec.revision_id
                or evaluation.parent_state_hash != state.state_hash
            ):
                raise ValueError("lifecycle criterion evaluation parent is stale")
            if evaluation.output_record_hashes != output_record_hashes:
                raise ValueError(
                    "lifecycle criterion evaluation output evidence is stale"
                )
            if evaluation.evidence_record_hashes != evidence_record_hashes:
                raise ValueError(
                    "lifecycle criterion evaluation evidence records are stale"
                )
            if (
                evaluation.prior_unresolved_unsupported_obligations
                != prior_unresolved_unsupported_obligations
            ):
                raise ValueError(
                    "lifecycle criterion evaluation prior unsupported obligations "
                    "do not match the checkpoint"
                )
            if (
                evaluation.unsupported_obligation_resolutions
                != unsupported_obligation_resolutions
            ):
                raise ValueError(
                    "lifecycle criterion evaluation obligation resolutions do not "
                    "match the command"
                )
            submitted[evaluation.criterion] = evaluation

        results: list[LifecycleCriterionResult] = []
        for index, criterion in enumerate(checkpoint.exit_criteria, start=1):
            evaluation = submitted.get(criterion)
            criterion_hash = _canonical_hash(
                {
                    "checkpoint_id": checkpoint.id,
                    "stage": checkpoint.stage.value,
                    "criterion": criterion,
                }
            )
            if evaluation is None:
                trust_root_id = None
                issuer_id = None
                evaluator_id = "lattice.lifecycle.no-qualified-evaluation"
                evaluator_version = LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION
                status = "not_satisfied"
                method = "No criterion-specific evaluation was submitted."
                summary = "The declared exit criterion remains unsatisfied."
                source_evaluation_id = None
                source_evaluation_hash = None
                source_evaluation_signature = None
            else:
                trust_root_id = evaluation.trust_root_id
                issuer_id = evaluation.issuer_id
                evaluator_id = evaluation.evaluator_id
                evaluator_version = evaluation.evaluator_version
                status = evaluation.status
                method = evaluation.evaluation_method
                summary = evaluation.summary
                source_evaluation_id = evaluation.evaluation_id
                source_evaluation_hash = evaluation.evaluation_hash
                source_evaluation_signature = evaluation.signature
            results.append(
                LifecycleCriterionResult(
                    result_id=(
                        f"criterion-result-{content_sha256([checkpoint.id, index, state.state_hash, output_record_hashes, evidence_record_hashes, source_evaluation_hash])[:20]}"
                    ),
                    evaluation_contract_id=(
                        LIFECYCLE_CRITERION_EVALUATION_CONTRACT_ID
                    ),
                    evaluation_contract_version=(
                        LIFECYCLE_CRITERION_EVALUATION_CONTRACT_VERSION
                    ),
                    checkpoint_id=checkpoint.id,
                    stage=checkpoint.stage,
                    criterion=criterion,
                    criterion_hash=criterion_hash,
                    trust_root_id=trust_root_id,
                    issuer_id=issuer_id,
                    evaluator_id=evaluator_id,
                    evaluator_version=evaluator_version,
                    status=status,
                    parent_revision_id=state.spec.revision_id,
                    parent_state_hash=state.state_hash,
                    output_record_hashes=output_record_hashes,
                    evidence_record_hashes=evidence_record_hashes,
                    prior_unresolved_unsupported_obligations=(
                        prior_unresolved_unsupported_obligations
                    ),
                    unsupported_obligation_resolutions=(
                        unsupported_obligation_resolutions
                    ),
                    evaluation_method=method,
                    summary=summary,
                    source_evaluation_id=source_evaluation_id,
                    source_evaluation_hash=source_evaluation_hash,
                    source_evaluation_signature=source_evaluation_signature,
                )
            )
        return tuple(results)

    def _verified_external_release(
        self,
        state: UniversalProjectState,
        approval_service: ApprovalGateService,
        generation_id: str,
    ) -> bool:
        if type(approval_service) is not ApprovalGateService:
            raise TypeError(
                "release verification requires the canonical "
                "ApprovalGateService"
            )
        if state.spec.release_state is not ReleaseState.VERIFIED:
            return False
        if (
            approval_service.lifecycle_trust_policy_hash
            != self.trust_policy_hash
        ):
            raise ValueError(
                "release authorization and readiness use different evaluator "
                "trust policies"
            )
        self.authenticated_production_release_checkpoint(state)
        store = StateStore(approval_service.state_root)
        manifest = store.generation_manifest(generation_id)
        if manifest is None or not isinstance(manifest.get("state_hash"), str):
            raise ValueError(
                "approval generation is not a complete immutable generation"
            )
        entities = store.verify_generation(generation_id)
        matches = [
            entity
            for entity in entities
            if isinstance(entity, UniversalProjectState)
            and entity.id == state.id
            and entity.spec.revision_id == state.spec.revision_id
            and entity.state_hash == state.state_hash
        ]
        if len(matches) != 1 or (
            matches[0].model_dump(mode="json", exclude_none=False)
            != state.model_dump(mode="json", exclude_none=False)
        ):
            raise ValueError(
                "approval generation does not contain the exact lifecycle state"
            )
        authorization = approval_service.verified_release_authorization(
            generation_id=generation_id,
            candidate_state=state,
        )
        return authorization is not None

    @staticmethod
    def _is_physical_evidence(evidence_type: str) -> bool:
        normalized = evidence_type.casefold()
        return any(
            token in normalized
            for token in (
                "physical",
                "inspection",
                "supplier_acceptance",
                "laboratory",
                "test_measurement",
                "regulatory",
            )
        )

    @staticmethod
    def _carry_evidence(
        source_state: UniversalProjectState,
        evidence: UniversalEvidenceRecord,
        *,
        target_spec: UniversalDesignSpec,
        target_graph: DesignGraph,
        target_program: EngineeringProgram | None,
    ) -> UniversalEvidenceRecord:
        if not source_state.evidence_is_current(evidence):
            return evidence
        source_target = UniversalProjectState._derive_evidence_applicability_target(
            spec=source_state.spec,
            graph=source_state.graph,
            engineering_program=source_state.engineering_program,
            evidence=evidence,
        )
        target: EvidenceApplicabilityTarget | None = (
            UniversalProjectState._derive_evidence_applicability_target(
                spec=target_spec,
                graph=target_graph,
                engineering_program=target_program,
                evidence=evidence,
            )
        )
        if (
            source_target is None
            or target is None
            or source_target.target_branch_id != target.target_branch_id
            or source_target.dependency_fingerprint
            != target.dependency_fingerprint
            or source_target.configuration_fingerprint
            != target.configuration_fingerprint
            or source_target.applicability_fingerprint
            != target.applicability_fingerprint
        ):
            return evidence
        return evidence.model_copy(
            update={
                "dependency_fingerprint": target.dependency_fingerprint,
                "configuration_fingerprint": target.configuration_fingerprint,
                "applicability_fingerprint": target.applicability_fingerprint,
                "applicability_target": target,
                "validity": "carried_forward",
                "carried_forward_from_revision_id": (
                    evidence.carried_forward_from_revision_id
                    or evidence.revision_id
                ),
            }
        )


__all__ = [
    "LIFECYCLE_EXECUTION_CONTRACT_ID",
    "LIFECYCLE_EXECUTION_CONTRACT_VERSION",
    "LifecycleCommand",
    "LifecycleDisposition",
    "LifecycleReadiness",
    "LifecycleTransitionReceipt",
    "UniversalLifecycleEngine",
]
