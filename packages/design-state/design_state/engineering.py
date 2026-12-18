"""Universal, family-neutral engineering decision records.

These entities are intentionally about decisions, evidence, dependencies, and
tool execution.  Geometry implementations live behind registered tool
providers and are not eligibility gates here.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from types import MappingProxyType
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .competencies import (
    COMPETENCY_TAXONOMY_ID,
    COMPETENCY_TAXONOMY_VERSION,
    DEFAULT_COMPETENCY_TAXONOMY,
)
from .ids import check_prefixed_id
from .models import Entity
from .schema import CapabilityTierName, EngineeringStatus


def _canonical_hash(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _sha256(value: str, *, field_name: str = "sha256") -> str:
    normalized = value.removeprefix("sha256:").lower()
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        raise ValueError(f"{field_name} must be a full SHA-256 digest")
    return normalized


def _iso8601_with_timezone(value: str, *, field_name: str) -> str:
    if not value.strip() or value != value.strip():
        raise ValueError(f"{field_name} must be non-blank and trimmed")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return value


class AttachmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    media_type: str
    sha256: str
    size_bytes: int = Field(ge=0)
    provenance: dict[str, Any] = Field(default_factory=dict)

    @field_validator("sha256")
    @classmethod
    def _valid_hash(cls, value: str) -> str:
        return _sha256(value)


class Conversation(Entity):
    type: Literal["conversation"] = "conversation"
    project: str | None = None
    turn_ids: list[str] = Field(default_factory=list)
    created_at: str

    def depends_on(self) -> list[str]:
        return [self.project] if self.project is not None else []


class ConversationTurn(Entity):
    type: Literal["conversation_turn"] = "conversation_turn"
    conversation: str
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    attachments: list[AttachmentRef] = Field(default_factory=list)
    parent_turn: str | None = None
    generation: str | None = None
    created_at: str
    status: Literal["recorded", "in_progress", "blocked", "completed", "canceled"] = (
        "recorded"
    )
    orchestration: dict[str, Any] = Field(default_factory=dict)

    def depends_on(self) -> list[str]:
        return [self.conversation, *([self.parent_turn] if self.parent_turn else [])]


class UserAnswer(Entity):
    """One immutable answer revision bound to a question generation."""

    model_config = ConfigDict(frozen=True)

    type: Literal["user_answer"] = "user_answer"
    question: str
    value: Any
    revision: int = Field(ge=1)
    question_generation: str
    provenance: dict[str, Any]
    recorded_at: str
    supersedes: str | None = None
    disposition: Literal["accepted", "rejected"] = "accepted"

    def depends_on(self) -> list[str]:
        return [self.question, *([self.supersedes] if self.supersedes else [])]


class Feature(Entity):
    type: Literal["feature"] = "feature"
    component: str
    name: str
    category: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    requirement_ids: list[str] = Field(default_factory=list)
    interface_ids: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)

    def depends_on(self) -> list[str]:
        return [
            self.component,
            *self.requirement_ids,
            *self.interface_ids,
            *self.source_ids,
        ]


EvidenceKind = Literal[
    "artifact_measurement",
    "deterministic_check",
    "simulation",
    "physical_test",
    "human_process",
]


class EvidenceReference(BaseModel):
    """A reference to evidence, never a declared input parameter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str
    kind: EvidenceKind
    artifact_id: str | None = None
    sha256: str | None = None
    method: str
    producer: str
    generation: str

    @field_validator("sha256")
    @classmethod
    def _valid_optional_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else value

    @model_validator(mode="after")
    def _artifact_evidence_is_hash_bound(self):
        if self.kind == "artifact_measurement" and (
            self.artifact_id is None or self.sha256 is None
        ):
            raise ValueError("artifact measurements require artifact_id and sha256")
        if not self.method.strip() or not self.producer.strip():
            raise ValueError("evidence requires a method and producer")
        return self


class MeasuredEvidence(Entity):
    type: Literal["measured_evidence"] = "measured_evidence"
    target: str
    quantity: str
    value: Any
    unit: str | None = None
    reference: EvidenceReference
    uncertainty: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _declared_values_are_not_measurements(self):
        if self.reference.kind not in {
            "artifact_measurement",
            "deterministic_check",
            "simulation",
            "physical_test",
        }:
            raise ValueError("human/process declarations are not measured facts")
        return self

    def depends_on(self) -> list[str]:
        return [self.target, self.reference.evidence_id]


class EngineeringValidation(Entity):
    type: Literal["engineering_validation"] = "engineering_validation"
    check_id: str
    target_ids: list[str]
    status: EngineeringStatus
    evidence: list[EvidenceReference] = Field(default_factory=list)
    message: str = ""
    policy_version: str
    generation: str

    @model_validator(mode="after")
    def _pass_requires_evidence(self):
        if self.status == EngineeringStatus.PASS and not self.evidence:
            raise ValueError("pass requires evidence")
        return self

    def depends_on(self) -> list[str]:
        return [*self.target_ids, *(item.evidence_id for item in self.evidence)]


class ToolPlanNode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    node_id: str
    provider_id: str
    tool_id: str
    tool_version: str
    category: str
    risk_class: Literal["low", "moderate", "high", "critical"]
    depends_on_nodes: list[str] = Field(default_factory=list)
    input_payload: dict[str, Any] = Field(default_factory=dict)
    affected_entities: list[str] = Field(default_factory=list)
    required_evidence: list[str] = Field(default_factory=list)
    expected_artifact_types: list[str] = Field(default_factory=list)
    timeout_seconds: float = Field(gt=0)

    @field_validator("node_id")
    @classmethod
    def _node_id(cls, value: str) -> str:
        if not value.startswith("node-"):
            raise ValueError("tool-plan node ids must start with 'node-'")
        return value


class ToolPlan(Entity):
    type: Literal["tool_plan"] = "tool_plan"
    turn_id: str
    generation: str
    nodes: list[ToolPlanNode]
    status: Literal["planned", "executing", "blocked", "completed", "canceled"] = (
        "planned"
    )
    planner: str
    registry_fingerprint: str

    @model_validator(mode="after")
    def _valid_dag(self):
        node_ids = [node.node_id for node in self.nodes]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("tool plan contains duplicate node ids")
        known: set[str] = set()
        for node in self.nodes:
            unknown = set(node.depends_on_nodes) - set(node_ids)
            if unknown:
                raise ValueError(f"tool-plan node has unknown dependencies: {sorted(unknown)}")
            if node.node_id in node.depends_on_nodes:
                raise ValueError("tool-plan node cannot depend on itself")
            if not set(node.depends_on_nodes).issubset(known):
                raise ValueError("tool-plan nodes must be in deterministic topological order")
            known.add(node.node_id)
        return self

    def depends_on(self) -> list[str]:
        return [self.turn_id]


class ToolCallRecord(Entity):
    type: Literal["tool_call_record"] = "tool_call_record"
    plan_id: str
    node_id: str
    provider_id: str
    tool_id: str
    tool_version: str
    attempt: int = Field(ge=1)
    input_hash: str
    output_hash: str | None = None
    status: EngineeringStatus = EngineeringStatus.NOT_EVALUATED
    artifact_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    started_at: str
    finished_at: str | None = None
    error: dict[str, Any] | None = None
    lease_epoch: int = Field(default=0, ge=0)
    worker_token_hash: str | None = None

    @field_validator("input_hash", "output_hash")
    @classmethod
    def _valid_hashes(cls, value: str | None) -> str | None:
        return _sha256(value, field_name="content hash") if value is not None else value

    @model_validator(mode="after")
    def _success_is_proven(self):
        if self.status == EngineeringStatus.PASS and not (
            self.output_hash and (self.artifact_ids or self.evidence_ids)
        ):
            raise ValueError("successful tool calls require a hashed evidenced output")
        return self

    def depends_on(self) -> list[str]:
        return [self.plan_id, *self.artifact_ids, *self.evidence_ids]


DependencyKind = Literal[
    "feature",
    "interface",
    "assembly",
    "evidence",
    "policy",
    "tool_version",
]


class DependencyEdge(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    upstream: str
    downstream: str
    kind: DependencyKind


class DependencyGraphState(Entity):
    type: Literal["dependency_graph_state"] = "dependency_graph_state"
    generation: str
    edges: list[DependencyEdge]
    dirty_roots: list[str] = Field(default_factory=list)
    dirty_closure: list[str] = Field(default_factory=list)
    policy_version: str

    @model_validator(mode="after")
    def _stable_unique_edges(self):
        keys = [(edge.upstream, edge.downstream, edge.kind) for edge in self.edges]
        if keys != sorted(set(keys)):
            raise ValueError("dependency edges must be unique and deterministically sorted")
        if len(self.dirty_closure) != len(set(self.dirty_closure)):
            raise ValueError("dirty closure must not contain duplicates")
        return self

    def depends_on(self) -> list[str]:
        return sorted({edge.upstream for edge in self.edges})


ApprovalGate = Literal[
    "design_review",
    "manufacturing_review",
    "supplier_release",
    "physical_validation",
    "waiver_deviation",
    "final_release",
]

RELEASE_AUTHORIZATION_REQUIRED_GATES: tuple[ApprovalGate, ...] = (
    "design_review",
    "manufacturing_review",
    "supplier_release",
    "physical_validation",
    "final_release",
)
APPROVAL_ACTOR_ATTESTATION_CONTRACT_ID = "lattice.approval-actor-attestation"
APPROVAL_ACTOR_ATTESTATION_CONTRACT_VERSION = "2.0.0"
APPROVAL_ACTOR_TRUST_POLICY_VERSION = "1.0.0"
RELEASE_AUTHORIZATION_POLICY_ID = "lattice.release-authorization-policy"
RELEASE_AUTHORIZATION_POLICY_VERSION = "1.0.0"
RELEASE_WITHDRAWAL_POLICY_ID = "lattice.release-withdrawal-policy"
RELEASE_WITHDRAWAL_POLICY_VERSION = "1.0.0"
COMPETENCY_AWARD_POLICY_ID = "lattice.competency-award-policy"
COMPETENCY_AWARD_POLICY_VERSION = "1.0.0"
COMPETENCY_AWARD_WITHDRAWAL_POLICY_ID = (
    "lattice.competency-award-withdrawal-policy"
)
COMPETENCY_AWARD_WITHDRAWAL_POLICY_VERSION = "1.0.0"
RELEASE_AUTHORIZATION_ROLE_BY_GATE: Mapping[ApprovalGate, str] = (
    MappingProxyType(
        {
            "design_review": "design_authority",
            "manufacturing_review": "manufacturing_authority",
            "supplier_release": "supply_chain_authority",
            "physical_validation": "validation_authority",
            "final_release": "release_authority",
        }
    )
)
_RELEASE_GATES_BY_POLICY: dict[tuple[str, str], tuple[ApprovalGate, ...]] = {
    (
        RELEASE_AUTHORIZATION_POLICY_ID,
        RELEASE_AUTHORIZATION_POLICY_VERSION,
    ): RELEASE_AUTHORIZATION_REQUIRED_GATES,
}


class ReleaseDecisionBinding(BaseModel):
    """One active human gate decision captured by a release authorization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    gate: ApprovalGate
    decision_id: str
    decision_hash: str

    @field_validator("decision_hash")
    @classmethod
    def _decision_hash(cls, value: str) -> str:
        return _sha256(value, field_name="decision_hash")

    @model_validator(mode="after")
    def _release_gate_only(self):
        if self.gate == "waiver_deviation":
            raise ValueError(
                "release authorization cannot bind a waiver as an approval"
            )
        if not self.decision_id.strip():
            raise ValueError(
                "release authorization decision IDs must not be blank"
            )
        return self


class TechnicalReleaseBinding(BaseModel):
    """Exact technical evidence selected for one human release authorization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["production_release_checkpoint"]
    record_id: str
    content_hash: str
    evaluator_trust_policy_hash: str

    @field_validator("content_hash", "evaluator_trust_policy_hash")
    @classmethod
    def _content_hash(cls, value: str) -> str:
        return _sha256(value, field_name="technical release hash")

    @model_validator(mode="after")
    def _record_id_is_present(self):
        if not self.record_id.strip():
            raise ValueError(
                "technical release record ID must not be blank"
            )
        return self


class FinalReleaseDecisionContext(BaseModel):
    """Exact aggregate release package approved by the final human signer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_id: Literal["lattice.release-authorization-policy"] = (
        RELEASE_AUTHORIZATION_POLICY_ID
    )
    policy_version: Literal["1.0.0"] = (
        RELEASE_AUTHORIZATION_POLICY_VERSION
    )
    project_id: str
    revision_id: str
    reviewed_generation_id: str
    reviewed_generation_state_hash: str
    verified_state_id: str
    verified_state_hash: str
    technical_release: TechnicalReleaseBinding
    prerequisite_decisions: tuple[ReleaseDecisionBinding, ...]
    context_hash: str = ""

    @field_validator(
        "reviewed_generation_state_hash",
        "verified_state_hash",
    )
    @classmethod
    def _state_hashes(cls, value: str) -> str:
        return _sha256(value, field_name="final release context state hash")

    @model_validator(mode="after")
    def _bind_context(self):
        non_blank = (
            self.project_id,
            self.revision_id,
            self.reviewed_generation_id,
            self.verified_state_id,
        )
        if any(not value.strip() or value != value.strip() for value in non_blank):
            raise ValueError(
                "final release context identity fields must be non-blank "
                "and trimmed"
            )
        expected_gates = RELEASE_AUTHORIZATION_REQUIRED_GATES[:-1]
        actual_gates = tuple(
            binding.gate for binding in self.prerequisite_decisions
        )
        if actual_gates != expected_gates:
            raise ValueError(
                "final release context must bind every prerequisite gate "
                "in canonical order"
            )
        decision_ids = tuple(
            binding.decision_id
            for binding in self.prerequisite_decisions
        )
        if len(decision_ids) != len(set(decision_ids)):
            raise ValueError(
                "final release context prerequisite decision IDs must be unique"
            )
        material = self.model_dump(mode="json", exclude={"context_hash"})
        expected = _canonical_hash(material)
        if self.context_hash and self.context_hash != expected:
            raise ValueError(
                "final release context hash does not match its immutable binding"
            )
        object.__setattr__(self, "context_hash", expected)
        return self


class ApprovalActorAttestation(BaseModel):
    """Issuer-authenticated identity bound to one exact approval payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_id: Literal["lattice.approval-actor-attestation"] = (
        APPROVAL_ACTOR_ATTESTATION_CONTRACT_ID
    )
    contract_version: Literal["2.0.0"] = (
        APPROVAL_ACTOR_ATTESTATION_CONTRACT_VERSION
    )
    trust_root_id: str
    issuer_id: str
    key_id: str
    trust_policy_version: Literal["1.0.0"] = (
        APPROVAL_ACTOR_TRUST_POLICY_VERSION
    )
    audience: str
    environment_id: str
    subject_id: str
    organization_id: str
    credential_id: str
    roles: tuple[str, ...] = Field(min_length=1)
    authorized_scopes: tuple[str, ...] = Field(min_length=1)
    authentication_method: Literal[
        "webauthn",
        "hardware_key",
        "enterprise_mfa",
    ]
    authentication_event_id: str
    issued_at: str
    expires_at: str
    decision_payload_hash: str
    signature: str

    @field_validator("decision_payload_hash", "signature")
    @classmethod
    def _hashes(cls, value: str) -> str:
        return _sha256(value, field_name="approval actor attestation hash")

    @model_validator(mode="after")
    def _identity_is_bounded(self):
        identity_values = (
            self.trust_root_id,
            self.issuer_id,
            self.key_id,
            self.audience,
            self.environment_id,
            self.subject_id,
            self.organization_id,
            self.credential_id,
            self.authentication_event_id,
        )
        if any(
            not value.strip() or value != value.strip()
            for value in identity_values
        ):
            raise ValueError(
                "approval actor attestation identity fields must be non-blank "
                "and trimmed"
            )
        for field_name, values in (
            ("roles", self.roles),
            ("authorized_scopes", self.authorized_scopes),
        ):
            if (
                any(
                    not value.strip() or value != value.strip()
                    for value in values
                )
                or tuple(values) != tuple(sorted(set(values)))
            ):
                raise ValueError(
                    f"approval actor attestation {field_name} must be "
                    "non-blank, unique, and sorted"
                )
        _iso8601_with_timezone(
            self.issued_at,
            field_name="approval actor attestation issued_at",
        )
        _iso8601_with_timezone(
            self.expires_at,
            field_name="approval actor attestation expires_at",
        )
        issued = datetime.fromisoformat(
            self.issued_at.replace("Z", "+00:00")
        )
        expires = datetime.fromisoformat(
            self.expires_at.replace("Z", "+00:00")
        )
        if expires <= issued:
            raise ValueError(
                "approval actor attestation expiry must follow issuance"
            )
        return self

    def signature_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"signature"})

    @classmethod
    def signed(
        cls,
        *,
        trust_key: bytes,
        trust_root_id: str,
        issuer_id: str,
        key_id: str,
        audience: str,
        environment_id: str,
        subject_id: str,
        organization_id: str,
        credential_id: str,
        roles: tuple[str, ...],
        authorized_scopes: tuple[str, ...],
        authentication_method: Literal[
            "webauthn",
            "hardware_key",
            "enterprise_mfa",
        ],
        authentication_event_id: str,
        issued_at: str,
        expires_at: str,
        decision_payload_hash: str,
    ) -> ApprovalActorAttestation:
        if not isinstance(trust_key, bytes) or len(trust_key) != 32:
            raise ValueError(
                "approval actor attestation keys must be exactly 32 bytes"
            )
        payload = {
            "contract_id": APPROVAL_ACTOR_ATTESTATION_CONTRACT_ID,
            "contract_version": APPROVAL_ACTOR_ATTESTATION_CONTRACT_VERSION,
            "trust_root_id": trust_root_id,
            "issuer_id": issuer_id,
            "key_id": key_id,
            "trust_policy_version": APPROVAL_ACTOR_TRUST_POLICY_VERSION,
            "audience": audience,
            "environment_id": environment_id,
            "subject_id": subject_id,
            "organization_id": organization_id,
            "credential_id": credential_id,
            "roles": tuple(sorted(set(roles))),
            "authorized_scopes": tuple(
                sorted(set(authorized_scopes))
            ),
            "authentication_method": authentication_method,
            "authentication_event_id": authentication_event_id,
            "issued_at": issued_at,
            "expires_at": expires_at,
            "decision_payload_hash": _sha256(
                decision_payload_hash,
                field_name="approval decision payload hash",
            ),
        }
        signature = hmac.new(
            trust_key,
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return cls(**payload, signature=signature)


class ApprovalDecision(Entity):
    """Immutable, human-only, hash-bound approval or named-check waiver."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["approval_decision"] = "approval_decision"
    gate: ApprovalGate
    decision: Literal["approved", "rejected", "waived"]
    generation: str
    state_hash: str
    affected_entities: list[str] = Field(default_factory=list)
    affected_artifact_hashes: list[str] = Field(default_factory=list)
    covered_checks: list[str] = Field(default_factory=list)
    actor_id: str
    actor_kind: Literal["human"] = "human"
    actor_attestation: ApprovalActorAttestation | None = None
    final_release_context: FinalReleaseDecisionContext | None = None
    rationale: str
    recorded_at: str
    supersedes: str | None = None
    decision_hash: str = ""

    @field_validator("state_hash")
    @classmethod
    def _state_hash(cls, value: str) -> str:
        return _sha256(value, field_name="state_hash")

    @field_validator("affected_artifact_hashes")
    @classmethod
    def _artifact_hashes(cls, values: list[str]) -> list[str]:
        return [_sha256(value, field_name="artifact hash") for value in values]

    @field_validator("recorded_at")
    @classmethod
    def _recorded_at(cls, value: str) -> str:
        return _iso8601_with_timezone(
            value,
            field_name="approval decision recorded_at",
        )

    @model_validator(mode="after")
    def _bind_decision(self):
        if self.decision == "waived":
            if self.gate != "waiver_deviation" or not self.covered_checks:
                raise ValueError("waivers require the waiver gate and named covered checks")
        elif self.covered_checks:
            raise ValueError("covered_checks are only valid for waivers")
        if self.final_release_context is not None and (
            self.gate != "final_release" or self.decision != "approved"
        ):
            raise ValueError(
                "final_release_context is only valid for an approved "
                "final_release decision"
            )
        if not self.actor_id.strip() or not self.rationale.strip():
            raise ValueError("approval decisions require a human actor and rationale")
        if self.actor_attestation is not None:
            if self.actor_attestation.subject_id != self.actor_id:
                raise ValueError(
                    "approval actor attestation subject does not match actor_id"
                )
            expected_payload_hash = _canonical_hash(
                self.authentication_payload()
            )
            if (
                self.actor_attestation.decision_payload_hash
                != expected_payload_hash
            ):
                raise ValueError(
                    "approval actor attestation does not bind the decision payload"
                )
            recorded = datetime.fromisoformat(
                self.recorded_at.replace("Z", "+00:00")
            )
            issued = datetime.fromisoformat(
                self.actor_attestation.issued_at.replace("Z", "+00:00")
            )
            expires = datetime.fromisoformat(
                self.actor_attestation.expires_at.replace("Z", "+00:00")
            )
            if not issued <= recorded <= expires:
                raise ValueError(
                    "approval decision time must fall within the "
                    "authenticated event validity window"
                )
        material = self._canonical_decision_material(
            include_actor_attestation=True,
        )
        expected = _canonical_hash(material)
        if self.decision_hash and self.decision_hash != expected:
            raise ValueError("approval decision hash does not match its immutable binding")
        object.__setattr__(self, "decision_hash", expected)
        return self

    def _canonical_decision_material(
        self,
        *,
        include_actor_attestation: bool,
    ) -> dict[str, Any]:
        """Keep absent extension fields out of the legacy decision hash scope."""

        excluded = {"decision_hash"}
        if not include_actor_attestation or self.actor_attestation is None:
            excluded.add("actor_attestation")
        if self.final_release_context is None:
            excluded.add("final_release_context")
        return self.model_dump(
            mode="json",
            exclude=excluded,
            exclude_none=False,
        )

    def authentication_payload(self) -> dict[str, Any]:
        """Return the exact decision semantics authenticated by the issuer."""

        return self._canonical_decision_material(
            include_actor_attestation=False,
        )

    @classmethod
    def signed(
        cls,
        *,
        trust_key: bytes,
        trust_root_id: str,
        issuer_id: str,
        key_id: str,
        audience: str,
        environment_id: str,
        organization_id: str,
        credential_id: str,
        roles: tuple[str, ...],
        authorized_scopes: tuple[str, ...],
        authentication_method: Literal[
            "webauthn",
            "hardware_key",
            "enterprise_mfa",
        ],
        authentication_event_id: str,
        issued_at: str,
        expires_at: str,
        **decision_fields: Any,
    ) -> ApprovalDecision:
        reserved = {"actor_attestation", "decision_hash"} & set(decision_fields)
        if reserved:
            raise ValueError(
                "signed approval decision fields cannot supply "
                + ", ".join(sorted(reserved))
            )
        if (
            decision_fields.get("gate") == "final_release"
            and decision_fields.get("decision") == "approved"
            and decision_fields.get("final_release_context") is None
        ):
            raise ValueError(
                "signed approved final_release decisions require the exact "
                "final release context"
            )
        unsigned = cls(**decision_fields)
        attestation = ApprovalActorAttestation.signed(
            trust_key=trust_key,
            trust_root_id=trust_root_id,
            issuer_id=issuer_id,
            key_id=key_id,
            audience=audience,
            environment_id=environment_id,
            subject_id=unsigned.actor_id,
            organization_id=organization_id,
            credential_id=credential_id,
            roles=roles,
            authorized_scopes=authorized_scopes,
            authentication_method=authentication_method,
            authentication_event_id=authentication_event_id,
            issued_at=issued_at,
            expires_at=expires_at,
            decision_payload_hash=_canonical_hash(
                unsigned.authentication_payload()
            ),
        )
        return cls(
            **decision_fields,
            actor_attestation=attestation,
        )

    def effective_for(self, *, generation: str, state_hash: str) -> bool:
        """A changed generation or state hash invalidates the decision."""

        return self.generation == generation and self.state_hash == _sha256(state_hash)

    def depends_on(self) -> list[str]:
        prerequisite_ids = (
            tuple(
                binding.decision_id
                for binding in self.final_release_context.prerequisite_decisions
            )
            if self.final_release_context is not None
            else ()
        )
        return [
            *self.affected_entities,
            *prerequisite_ids,
            *([self.supersedes] if self.supersedes else []),
        ]


class ReleaseAuthorization(Entity):
    """Immutable human release authority for one exact verified baseline.

    This receipt does not promote or mutate the reviewed project state.  It
    records the exact immutable generation, verified project-state bytes,
    technical validation evidence, and active human gate decisions that made
    release eligible at the instant of authorization.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["release_authorization"] = "release_authorization"
    policy_id: Literal["lattice.release-authorization-policy"] = (
        RELEASE_AUTHORIZATION_POLICY_ID
    )
    policy_version: Literal["1.0.0"] = RELEASE_AUTHORIZATION_POLICY_VERSION
    project_id: str
    revision_id: str
    reviewed_generation_id: str
    reviewed_generation_state_hash: str
    verified_state_id: str
    verified_state_hash: str
    technical_release: TechnicalReleaseBinding
    required_decisions: tuple[ReleaseDecisionBinding, ...] = Field(min_length=1)
    authorized_at: str
    authorization_hash: str = ""

    @model_validator(mode="after")
    def _check_id(self):
        check_prefixed_id("rel", self.id)
        return self

    @field_validator("reviewed_generation_state_hash", "verified_state_hash")
    @classmethod
    def _bound_hashes(cls, value: str) -> str:
        return _sha256(value, field_name="release authorization state hash")

    @model_validator(mode="after")
    def _bind_authorization(self):
        non_blank = {
            "project_id": self.project_id,
            "revision_id": self.revision_id,
            "reviewed_generation_id": self.reviewed_generation_id,
            "verified_state_id": self.verified_state_id,
            "authorized_at": self.authorized_at,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
        }
        missing = [name for name, value in non_blank.items() if not value.strip()]
        if missing:
            raise ValueError(
                "release authorization requires non-blank fields: "
                + ", ".join(missing)
            )

        policy_gates = _RELEASE_GATES_BY_POLICY.get(
            (self.policy_id, self.policy_version)
        )
        if policy_gates is None:
            raise ValueError(
                "release authorization policy ID/version is unsupported"
            )
        gates = tuple(binding.gate for binding in self.required_decisions)
        if gates != policy_gates:
            raise ValueError(
                "release authorization decisions must contain every required "
                "gate in canonical order"
            )
        decision_ids = tuple(binding.decision_id for binding in self.required_decisions)
        if len(decision_ids) != len(set(decision_ids)):
            raise ValueError("release authorization decision IDs must be unique")
        _iso8601_with_timezone(
            self.authorized_at,
            field_name="release authorization authorized_at",
        )

        material = self.model_dump(mode="json", exclude={"authorization_hash"})
        expected = _canonical_hash(material)
        if self.authorization_hash and self.authorization_hash != expected:
            raise ValueError(
                "release authorization hash does not match its immutable binding"
            )
        object.__setattr__(self, "authorization_hash", expected)
        return self

    def depends_on(self) -> list[str]:
        return [
            self.reviewed_generation_id,
            self.verified_state_id,
            *(binding.decision_id for binding in self.required_decisions),
        ]


class ReleaseAuthorizationWithdrawal(Entity):
    """Signed append-only withdrawal or revocation of one authorization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["release_authorization_withdrawal"] = (
        "release_authorization_withdrawal"
    )
    policy_id: Literal["lattice.release-withdrawal-policy"] = (
        RELEASE_WITHDRAWAL_POLICY_ID
    )
    policy_version: Literal["1.0.0"] = (
        RELEASE_WITHDRAWAL_POLICY_VERSION
    )
    kind: Literal["human_withdrawal", "security_revocation"]
    authorization_id: str
    authorization_hash: str
    project_id: str
    revision_id: str
    actor_id: str
    actor_kind: Literal["human"] = "human"
    actor_attestation: ApprovalActorAttestation | None = None
    reason: str
    effective_at: str
    withdrawal_hash: str = ""

    @model_validator(mode="after")
    def _check_id(self):
        check_prefixed_id("rwd", self.id)
        return self

    @field_validator("authorization_hash")
    @classmethod
    def _authorization_hash(cls, value: str) -> str:
        return _sha256(value, field_name="release authorization hash")

    @field_validator("effective_at")
    @classmethod
    def _effective_at(cls, value: str) -> str:
        return _iso8601_with_timezone(
            value,
            field_name="release withdrawal effective_at",
        )

    @model_validator(mode="after")
    def _bind_withdrawal(self):
        identity_values = (
            self.authorization_id,
            self.project_id,
            self.revision_id,
            self.actor_id,
            self.reason,
        )
        if any(
            not value.strip() or value != value.strip()
            for value in identity_values
        ):
            raise ValueError(
                "release withdrawal identity and reason fields must be "
                "non-blank and trimmed"
            )
        if self.actor_attestation is not None:
            if self.actor_attestation.subject_id != self.actor_id:
                raise ValueError(
                    "release withdrawal attestation subject does not match "
                    "actor_id"
                )
            expected_payload_hash = _canonical_hash(
                self.authentication_payload()
            )
            if (
                self.actor_attestation.decision_payload_hash
                != expected_payload_hash
            ):
                raise ValueError(
                    "release withdrawal attestation does not bind the "
                    "withdrawal payload"
                )
            effective = datetime.fromisoformat(
                self.effective_at.replace("Z", "+00:00")
            )
            issued = datetime.fromisoformat(
                self.actor_attestation.issued_at.replace("Z", "+00:00")
            )
            expires = datetime.fromisoformat(
                self.actor_attestation.expires_at.replace("Z", "+00:00")
            )
            if not issued <= effective <= expires:
                raise ValueError(
                    "release withdrawal effective time must fall within the "
                    "authenticated event validity window"
                )
        material = self.model_dump(
            mode="json",
            exclude={"withdrawal_hash"},
            exclude_none=False,
        )
        if self.actor_attestation is None:
            material.pop("actor_attestation", None)
        expected = _canonical_hash(material)
        if self.withdrawal_hash and self.withdrawal_hash != expected:
            raise ValueError(
                "release withdrawal hash does not match its immutable binding"
            )
        object.__setattr__(self, "withdrawal_hash", expected)
        return self

    def authentication_payload(self) -> dict[str, Any]:
        payload = self.model_dump(
            mode="json",
            exclude={"actor_attestation", "withdrawal_hash"},
            exclude_none=False,
        )
        return payload

    @classmethod
    def signed(
        cls,
        *,
        trust_key: bytes,
        trust_root_id: str,
        issuer_id: str,
        key_id: str,
        audience: str,
        environment_id: str,
        organization_id: str,
        credential_id: str,
        roles: tuple[str, ...],
        authorized_scopes: tuple[str, ...],
        authentication_method: Literal[
            "webauthn",
            "hardware_key",
            "enterprise_mfa",
        ],
        authentication_event_id: str,
        issued_at: str,
        expires_at: str,
        **withdrawal_fields: Any,
    ) -> ReleaseAuthorizationWithdrawal:
        reserved = {"actor_attestation", "withdrawal_hash"} & set(
            withdrawal_fields
        )
        if reserved:
            raise ValueError(
                "signed release withdrawal fields cannot supply "
                + ", ".join(sorted(reserved))
            )
        unsigned = cls(**withdrawal_fields)
        attestation = ApprovalActorAttestation.signed(
            trust_key=trust_key,
            trust_root_id=trust_root_id,
            issuer_id=issuer_id,
            key_id=key_id,
            audience=audience,
            environment_id=environment_id,
            subject_id=unsigned.actor_id,
            organization_id=organization_id,
            credential_id=credential_id,
            roles=roles,
            authorized_scopes=authorized_scopes,
            authentication_method=authentication_method,
            authentication_event_id=authentication_event_id,
            issued_at=issued_at,
            expires_at=expires_at,
            decision_payload_hash=_canonical_hash(
                unsigned.authentication_payload()
            ),
        )
        return cls(
            **withdrawal_fields,
            actor_attestation=attestation,
        )

    def depends_on(self) -> list[str]:
        return [self.authorization_id]


class CompetencyEvidenceBinding(BaseModel):
    """Exact reviewed evidence used by one project-scoped competency award."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str
    evidence_hash: str
    output_hashes: tuple[str, ...] = Field(min_length=1)
    configuration_ids: tuple[str, ...] = Field(min_length=1)
    dependency_fingerprint: str
    configuration_fingerprint: str
    applicability_fingerprint: str
    independent: bool

    @field_validator(
        "evidence_hash",
        "dependency_fingerprint",
        "configuration_fingerprint",
        "applicability_fingerprint",
    )
    @classmethod
    def _binding_hashes(cls, value: str) -> str:
        return _sha256(value, field_name="competency evidence hash")

    @field_validator("output_hashes")
    @classmethod
    def _output_hashes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(
            _sha256(value, field_name="competency evidence output hash") for value in values
        )
        if normalized != tuple(sorted(set(normalized))):
            raise ValueError("competency evidence output hashes must be unique and sorted")
        return normalized

    @model_validator(mode="after")
    def _canonical_identity(self):
        if not self.evidence_id.strip() or self.evidence_id != self.evidence_id.strip():
            raise ValueError("competency evidence binding requires a canonical evidence ID")
        if self.configuration_ids != tuple(sorted(set(self.configuration_ids))):
            raise ValueError("competency evidence configuration IDs must be unique and sorted")
        if any(not value.strip() or value != value.strip() for value in self.configuration_ids):
            raise ValueError("competency evidence configuration IDs must be canonical")
        return self


class CompetencyAward(Entity):
    """Immutable, project-scoped independent award of competency level 3 or 4.

    The record is deliberately separate from the open EngineeringProgram.
    Embedded assessments remain advisory and cannot create this authority.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["competency_award"] = "competency_award"
    policy_id: Literal["lattice.competency-award-policy"] = COMPETENCY_AWARD_POLICY_ID
    policy_version: Literal["1.0.0"] = COMPETENCY_AWARD_POLICY_VERSION
    taxonomy_id: Literal["lattice.mechanical-engineering-competencies"] = COMPETENCY_TAXONOMY_ID
    taxonomy_version: Literal["1.0.0"] = COMPETENCY_TAXONOMY_VERSION
    subject_id: str
    competency_id: str
    level: Literal[3, 4]
    project_id: str
    revision_id: str
    reviewed_generation_id: str
    reviewed_generation_state_hash: str
    verified_state_id: str
    verified_state_hash: str
    program_id: str
    program_revision_id: str
    configuration_ids: tuple[str, ...] = Field(min_length=1)
    configuration_snapshot_hash: str
    rubric_id: str
    rubric_version: str
    rubric_hash: str
    corpus_id: str
    corpus_version: str
    corpus_hash: str
    evidence_bindings: tuple[CompetencyEvidenceBinding, ...] = Field(min_length=1)
    review_evidence_ids: tuple[str, ...] = ()
    method_evidence_ids: tuple[str, ...] = ()
    planted_defect_evidence_ids: tuple[str, ...] = ()
    teaching_evidence_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = Field(min_length=1)
    assessor_attestations: tuple[ApprovalActorAttestation, ...] = Field(
        min_length=1,
        max_length=8,
    )
    awarded_at: str
    award_hash: str = ""

    @model_validator(mode="after")
    def _check_id(self):
        check_prefixed_id("caw", self.id)
        return self

    @field_validator(
        "reviewed_generation_state_hash",
        "verified_state_hash",
        "configuration_snapshot_hash",
        "rubric_hash",
        "corpus_hash",
    )
    @classmethod
    def _bound_hashes(cls, value: str) -> str:
        return _sha256(value, field_name="competency award hash")

    def authentication_payload(self) -> dict[str, Any]:
        """Return the exact award semantics authenticated by every assessor."""

        return self.model_dump(
            mode="json",
            exclude={"assessor_attestations", "award_hash"},
            exclude_none=False,
        )

    @staticmethod
    def deterministic_id_material(
        payload: Mapping[str, Any],
        assessor_attestations: tuple[ApprovalActorAttestation, ...],
    ) -> dict[str, Any]:
        """Return non-circular identity material known before signatures."""

        return CompetencyAward.signing_identity_material(
            payload,
            tuple(
                {
                    "trust_root_id": attestation.trust_root_id,
                    "issuer_id": attestation.issuer_id,
                    "key_id": attestation.key_id,
                    "subject_id": attestation.subject_id,
                    "organization_id": attestation.organization_id,
                    "credential_id": attestation.credential_id,
                }
                for attestation in assessor_attestations
            ),
        )

    @staticmethod
    def signing_identity_material(
        payload: Mapping[str, Any],
        assessor_identities: tuple[Mapping[str, str], ...],
    ) -> dict[str, Any]:
        """Return the pre-signature identity material for one challenge."""

        material = dict(payload)
        material.pop("id", None)
        material.pop("type", None)
        material.pop("award_hash", None)
        material.pop("assessor_attestations", None)
        return {
            "award": material,
            "assessors": [
                {
                    field_name: identity[field_name]
                    for field_name in (
                        "trust_root_id",
                        "issuer_id",
                        "key_id",
                        "subject_id",
                        "organization_id",
                        "credential_id",
                    )
                }
                for identity in assessor_identities
            ],
        }

    @classmethod
    def deterministic_id(
        cls,
        payload: Mapping[str, Any],
        assessor_attestations: tuple[ApprovalActorAttestation, ...],
    ) -> str:
        digest = _canonical_hash(
            cls.deterministic_id_material(
                payload,
                assessor_attestations,
            )
        )
        return f"caw-{digest[:32]}"

    @classmethod
    def deterministic_id_from_identities(
        cls,
        payload: Mapping[str, Any],
        assessor_identities: tuple[Mapping[str, str], ...],
    ) -> str:
        """Return the exact award ID before authentication receipts exist."""

        digest = _canonical_hash(
            cls.signing_identity_material(
                payload,
                assessor_identities,
            )
        )
        return f"caw-{digest[:32]}"

    @classmethod
    def validate_signing_challenge(
        cls,
        payload: Mapping[str, Any],
        assessor_identities: tuple[Mapping[str, str], ...],
    ) -> None:
        """Validate all award invariants that do not require signatures."""

        if (
            payload.get("type") != "competency_award"
            or payload.get("policy_id") != COMPETENCY_AWARD_POLICY_ID
            or payload.get("policy_version")
            != COMPETENCY_AWARD_POLICY_VERSION
            or payload.get("taxonomy_id") != COMPETENCY_TAXONOMY_ID
            or payload.get("taxonomy_version")
            != COMPETENCY_TAXONOMY_VERSION
        ):
            raise ValueError(
                "competency award challenge policy identity is invalid"
            )
        identity_field_names = (
            "subject_id",
            "competency_id",
            "taxonomy_id",
            "taxonomy_version",
            "project_id",
            "revision_id",
            "reviewed_generation_id",
            "verified_state_id",
            "program_id",
            "program_revision_id",
            "rubric_id",
            "rubric_version",
            "corpus_id",
            "corpus_version",
        )
        identity_values = tuple(
            payload.get(field_name) for field_name in identity_field_names
        )
        if any(
            not isinstance(value, str)
            or not value.strip()
            or value != value.strip()
            for value in identity_values
        ):
            raise ValueError(
                "competency award identity fields must be non-blank and "
                "trimmed"
            )

        def canonical_string_collection(
            field_name: str,
            *,
            required: bool = False,
        ) -> tuple[str, ...]:
            raw_values = payload.get(field_name)
            if not isinstance(raw_values, (tuple, list)):
                raise ValueError(
                    f"competency award {field_name} must be a collection"
                )
            values = tuple(raw_values)
            if required and not values:
                raise ValueError(
                    f"competency award {field_name} must be non-empty"
                )
            if any(
                not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
                for value in values
            ):
                raise ValueError(
                    f"competency award {field_name} must be canonical"
                )
            if values != tuple(sorted(set(values))):
                raise ValueError(
                    f"competency award {field_name} must be canonical"
                )
            return values

        configuration_ids = canonical_string_collection(
            "configuration_ids",
            required=True,
        )
        canonical_string_collection(
            "limitations",
            required=True,
        )
        review_evidence_ids = canonical_string_collection(
            "review_evidence_ids"
        )
        method_evidence_ids = canonical_string_collection(
            "method_evidence_ids"
        )
        planted_defect_evidence_ids = canonical_string_collection(
            "planted_defect_evidence_ids"
        )
        teaching_evidence_ids = canonical_string_collection(
            "teaching_evidence_ids"
        )

        raw_bindings = payload.get("evidence_bindings")
        if not isinstance(raw_bindings, (tuple, list)) or not raw_bindings:
            raise ValueError(
                "competency award evidence bindings must be non-empty"
            )
        try:
            evidence_bindings = tuple(
                CompetencyEvidenceBinding.model_validate(binding)
                for binding in raw_bindings
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "competency award evidence bindings are invalid"
            ) from exc
        binding_ids = tuple(
            binding.evidence_id for binding in evidence_bindings
        )
        if binding_ids != tuple(sorted(set(binding_ids))):
            raise ValueError(
                "competency award evidence bindings must be unique and sorted"
            )
        known_competencies = {
            definition.id
            for definition in DEFAULT_COMPETENCY_TAXONOMY.competencies
        }
        if payload["competency_id"] not in known_competencies:
            raise ValueError(
                "competency award names an unknown canonical competency"
            )
        bound_configuration_ids = {
            configuration_id
            for binding in evidence_bindings
            for configuration_id in binding.configuration_ids
        }
        if set(configuration_ids) != bound_configuration_ids:
            raise ValueError(
                "competency award configurations must exactly match the "
                "evidence configuration baseline"
            )
        level = payload.get("level")
        if level not in {3, 4}:
            raise ValueError(
                "immutable competency awards support only levels 3 and 4"
            )
        independent_count = sum(
            binding.independent for binding in evidence_bindings
        )
        if independent_count < (2 if level == 4 else 1):
            raise ValueError(
                f"competency level {level} requires independent evidence"
            )

        identity_fields = (
            "trust_root_id",
            "issuer_id",
            "key_id",
            "subject_id",
            "organization_id",
            "credential_id",
        )
        normalized_assessors: list[dict[str, str]] = []
        for identity in assessor_identities:
            if not isinstance(identity, Mapping):
                raise ValueError("competency assessor identity is invalid")
            try:
                normalized = {
                    field_name: identity[field_name]
                    for field_name in identity_fields
                }
            except KeyError as exc:
                raise ValueError(
                    "competency assessor identity is incomplete"
                ) from exc
            if any(
                not isinstance(value, str)
                or not value.strip()
                or value != value.strip()
                for value in normalized.values()
            ):
                raise ValueError(
                    "competency assessor identity is non-canonical"
                )
            normalized_assessors.append(normalized)
        required_assessors = 2 if level == 4 else 1
        if not required_assessors <= len(normalized_assessors) <= 8:
            raise ValueError(
                f"competency level {level} requires between "
                f"{required_assessors} and 8 assessor identities"
            )
        assessor_subjects = tuple(
            identity["subject_id"] for identity in normalized_assessors
        )
        assessor_credentials = tuple(
            (
                identity["trust_root_id"],
                identity["issuer_id"],
                identity["credential_id"],
            )
            for identity in normalized_assessors
        )
        if payload["subject_id"] in assessor_subjects:
            raise ValueError(
                "competency award subject cannot assess their own work"
            )
        if len(assessor_subjects) != len(set(assessor_subjects)):
            raise ValueError(
                "competency award assessors must have distinct subjects"
            )
        if len(assessor_credentials) != len(set(assessor_credentials)):
            raise ValueError(
                "competency award assessors must have distinct credentials"
            )
        assessor_order = tuple(
            (
                identity["trust_root_id"],
                identity["issuer_id"],
                identity["key_id"],
                identity["subject_id"],
                identity["credential_id"],
            )
            for identity in normalized_assessors
        )
        if assessor_order != tuple(sorted(assessor_order)):
            raise ValueError(
                "competency award assessors must use canonical identity order"
            )

        evidence_ids = set(binding_ids)
        level_four_categories = (
            review_evidence_ids,
            method_evidence_ids,
            planted_defect_evidence_ids,
            teaching_evidence_ids,
        )
        if level == 4:
            if any(not values for values in level_four_categories):
                raise ValueError(
                    "competency level 4 requires review, method, planted-"
                    "defect, and teaching evidence"
                )
            if any(
                set(values) - evidence_ids
                for values in level_four_categories
            ):
                raise ValueError(
                    "competency level 4 categories must select bound evidence"
                )
            category_sets = tuple(
                set(values) for values in level_four_categories
            )
            if any(
                category_sets[left] & category_sets[right]
                for left in range(len(category_sets))
                for right in range(left + 1, len(category_sets))
            ):
                raise ValueError(
                    "competency level 4 evidence categories must be disjoint"
                )
        elif any(level_four_categories):
            raise ValueError(
                "competency level 3 cannot claim level 4 evidence categories"
            )

        expected_corpus_hash = _canonical_hash(
            {
                "corpus_id": payload["corpus_id"],
                "corpus_version": payload["corpus_version"],
                "evidence_bindings": [
                    binding.model_dump(
                        mode="json",
                        exclude_none=False,
                    )
                    for binding in evidence_bindings
                ],
            }
        )
        if payload.get("corpus_hash") != expected_corpus_hash:
            raise ValueError(
                "competency award corpus hash does not match its evidence"
            )
        awarded_at = payload.get("awarded_at")
        if not isinstance(awarded_at, str):
            raise ValueError(
                "competency award awarded_at must be ISO-8601"
            )
        _iso8601_with_timezone(
            awarded_at,
            field_name="competency award awarded_at",
        )
        expected_id = cls.deterministic_id_from_identities(
            payload,
            tuple(normalized_assessors),
        )
        if payload.get("id") != expected_id:
            raise ValueError(
                "competency award ID is not its deterministic identity"
            )

    @model_validator(mode="after")
    def _bind_award(self):
        self.validate_signing_challenge(
            self.authentication_payload(),
            tuple(
                {
                    "trust_root_id": attestation.trust_root_id,
                    "issuer_id": attestation.issuer_id,
                    "key_id": attestation.key_id,
                    "subject_id": attestation.subject_id,
                    "organization_id": attestation.organization_id,
                    "credential_id": attestation.credential_id,
                }
                for attestation in self.assessor_attestations
            ),
        )
        expected_payload_hash = _canonical_hash(self.authentication_payload())
        if any(
            attestation.decision_payload_hash != expected_payload_hash
            for attestation in self.assessor_attestations
        ):
            raise ValueError("competency assessor attestation does not bind the award payload")
        awarded = datetime.fromisoformat(self.awarded_at.replace("Z", "+00:00"))
        for attestation in self.assessor_attestations:
            issued = datetime.fromisoformat(attestation.issued_at.replace("Z", "+00:00"))
            expires = datetime.fromisoformat(attestation.expires_at.replace("Z", "+00:00"))
            if not issued <= awarded <= expires:
                raise ValueError(
                    "competency award time must fall within every assessor authentication window"
                )
        material = self.model_dump(
            mode="json",
            exclude={"award_hash"},
            exclude_none=False,
        )
        expected_hash = _canonical_hash(material)
        if self.award_hash and self.award_hash != expected_hash:
            raise ValueError("competency award hash does not match its immutable binding")
        object.__setattr__(self, "award_hash", expected_hash)
        return self

    def depends_on(self) -> list[str]:
        return [
            self.reviewed_generation_id,
            self.verified_state_id,
            *(binding.evidence_id for binding in self.evidence_bindings),
        ]


class CompetencyAwardWithdrawal(Entity):
    """Signed append-only withdrawal of one immutable competency award."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["competency_award_withdrawal"] = "competency_award_withdrawal"
    policy_id: Literal["lattice.competency-award-withdrawal-policy"] = (
        COMPETENCY_AWARD_WITHDRAWAL_POLICY_ID
    )
    policy_version: Literal["1.0.0"] = COMPETENCY_AWARD_WITHDRAWAL_POLICY_VERSION
    award_id: str
    award_hash: str
    project_id: str
    revision_id: str
    subject_id: str
    competency_id: str
    level: Literal[3, 4]
    actor_id: str
    actor_attestation: ApprovalActorAttestation | None = None
    reason: str
    effective_at: str
    withdrawal_hash: str = ""

    @model_validator(mode="after")
    def _check_id(self):
        check_prefixed_id("cwd", self.id)
        return self

    @field_validator("award_hash")
    @classmethod
    def _award_hash(cls, value: str) -> str:
        return _sha256(value, field_name="competency award hash")

    def authentication_payload(self) -> dict[str, Any]:
        return self.model_dump(
            mode="json",
            exclude={"actor_attestation", "withdrawal_hash"},
            exclude_none=False,
        )

    @classmethod
    def signed(
        cls,
        *,
        trust_key: bytes,
        trust_root_id: str,
        issuer_id: str,
        key_id: str,
        audience: str,
        environment_id: str,
        organization_id: str,
        credential_id: str,
        roles: tuple[str, ...],
        authorized_scopes: tuple[str, ...],
        authentication_method: str,
        authentication_event_id: str,
        issued_at: str,
        expires_at: str,
        **withdrawal_fields: Any,
    ) -> "CompetencyAwardWithdrawal":
        """Create a withdrawal whose actor signs its exact immutable payload."""

        reserved = {
            "actor_attestation",
            "withdrawal_hash",
        } & set(withdrawal_fields)
        if reserved:
            raise ValueError(
                "signed competency withdrawal fields cannot supply " + ", ".join(sorted(reserved))
            )
        unsigned = cls(**withdrawal_fields)
        attestation = ApprovalActorAttestation.signed(
            trust_key=trust_key,
            trust_root_id=trust_root_id,
            issuer_id=issuer_id,
            key_id=key_id,
            audience=audience,
            environment_id=environment_id,
            subject_id=unsigned.actor_id,
            organization_id=organization_id,
            credential_id=credential_id,
            roles=roles,
            authorized_scopes=authorized_scopes,
            authentication_method=authentication_method,
            authentication_event_id=authentication_event_id,
            issued_at=issued_at,
            expires_at=expires_at,
            decision_payload_hash=_canonical_hash(unsigned.authentication_payload()),
        )
        return cls(
            **withdrawal_fields,
            actor_attestation=attestation,
        )

    @model_validator(mode="after")
    def _bind_withdrawal(self):
        identity_values = (
            self.award_id,
            self.project_id,
            self.revision_id,
            self.subject_id,
            self.competency_id,
            self.actor_id,
            self.reason,
        )
        if any(not value.strip() or value != value.strip() for value in identity_values):
            raise ValueError("competency award withdrawal identity and reason must be canonical")
        _iso8601_with_timezone(
            self.effective_at,
            field_name="competency award withdrawal effective_at",
        )
        attestation = self.actor_attestation
        if attestation is not None:
            if attestation.subject_id != self.actor_id:
                raise ValueError("competency award withdrawal actor does not match its attestation")
            if attestation.decision_payload_hash != _canonical_hash(self.authentication_payload()):
                raise ValueError(
                    "competency award withdrawal attestation does not bind its payload"
                )
            effective = datetime.fromisoformat(self.effective_at.replace("Z", "+00:00"))
            issued = datetime.fromisoformat(attestation.issued_at.replace("Z", "+00:00"))
            expires = datetime.fromisoformat(attestation.expires_at.replace("Z", "+00:00"))
            if not issued <= effective <= expires:
                raise ValueError(
                    "competency award withdrawal time must fall within the "
                    "authenticated event validity window"
                )
        material = self.model_dump(
            mode="json",
            exclude={"withdrawal_hash"},
            exclude_none=False,
        )
        if self.actor_attestation is None:
            material.pop("actor_attestation", None)
        expected_hash = _canonical_hash(material)
        if self.withdrawal_hash and self.withdrawal_hash != expected_hash:
            raise ValueError(
                "competency award withdrawal hash does not match its immutable binding"
            )
        object.__setattr__(self, "withdrawal_hash", expected_hash)
        return self

    def depends_on(self) -> list[str]:
        return [self.award_id]


class CapabilityClaim(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tier: CapabilityTierName
    status: EngineeringStatus = EngineeringStatus.NOT_EVALUATED
    evidence_ids: list[str] = Field(default_factory=list)
    note: str = ""

    @model_validator(mode="after")
    def _pass_requires_evidence(self):
        if self.status == EngineeringStatus.PASS and not self.evidence_ids:
            raise ValueError("a passed capability tier requires evidence")
        return self


class CapabilityState(Entity):
    type: Literal["capability_state"] = "capability_state"
    generation: str
    claims: list[CapabilityClaim]

    @model_validator(mode="after")
    def _exact_tiers(self):
        tiers = [claim.tier for claim in self.claims]
        expected = list(CapabilityTierName)
        if tiers != expected:
            raise ValueError("capability claims must contain every tier in canonical order")
        return self

    def depends_on(self) -> list[str]:
        return [evidence for claim in self.claims for evidence in claim.evidence_ids]


class GenerationRecord(Entity):
    type: Literal["generation_record"] = "generation_record"
    generation: str
    parent_generation: str | None = None
    state_hash: str
    input_hash: str
    source_hashes: dict[str, str] = Field(default_factory=dict)
    reference_hashes: dict[str, str] = Field(default_factory=dict)
    tool_versions: dict[str, str] = Field(default_factory=dict)
    validation_policy_version: str
    reran_nodes: list[str] = Field(default_factory=list)
    reused_nodes: list[str] = Field(default_factory=list)
    reuse_provenance: dict[str, dict[str, Any]] = Field(default_factory=dict)
    status: Literal["running", "completed", "failed", "canceled"] = "running"
    created_at: str

    @field_validator("state_hash", "input_hash")
    @classmethod
    def _required_hashes(cls, value: str) -> str:
        return _sha256(value)

    @field_validator("source_hashes", "reference_hashes")
    @classmethod
    def _hash_maps(cls, values: dict[str, str]) -> dict[str, str]:
        return {key: _sha256(value) for key, value in values.items()}

    @model_validator(mode="after")
    def _execution_sets_are_disjoint(self):
        if set(self.reran_nodes) & set(self.reused_nodes):
            raise ValueError("a node cannot be both rerun and reused")
        if set(self.reuse_provenance) != set(self.reused_nodes):
            raise ValueError("every reused node requires exact provenance")
        return self

    def depends_on(self) -> list[str]:
        return [self.parent_generation] if self.parent_generation else []


ENGINEERING_ENTITY_TYPES: dict[str, type[Entity]] = {
    "conversation": Conversation,
    "conversation_turn": ConversationTurn,
    "user_answer": UserAnswer,
    "feature": Feature,
    "measured_evidence": MeasuredEvidence,
    "engineering_validation": EngineeringValidation,
    "tool_plan": ToolPlan,
    "tool_call_record": ToolCallRecord,
    "dependency_graph_state": DependencyGraphState,
    "approval_decision": ApprovalDecision,
    "release_authorization": ReleaseAuthorization,
    "release_authorization_withdrawal": ReleaseAuthorizationWithdrawal,
    "competency_award": CompetencyAward,
    "competency_award_withdrawal": CompetencyAwardWithdrawal,
    "capability_state": CapabilityState,
    "generation_record": GenerationRecord,
}


def utc_now() -> str:
    """Return a stable UTC timestamp format for callers creating records."""

    return datetime.now().astimezone().isoformat(timespec="seconds")
