"""Canonical universal mechanical-engineering project contract.

The Python model is the schema-generation authority for
``contracts/universal-engineering.v1.schema.json``.  Other languages retain the
complete JSON document and implement bounded adapters around that generated
schema instead of redefining the engineering model.

The contract deliberately uses open string taxonomies for engineering kinds.
Closed enums are limited to lifecycle/truth states whose semantics are part of
the wire protocol.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import operator
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Iterable, Literal, Mapping, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .competencies import DEFAULT_COMPETENCY_TAXONOMY
from .engineering_program import EngineeringProgram
from .models import Entity
from .schema import CURRENT_SCHEMA_VERSION

UNIVERSAL_CONTRACT_ID = "lattice.universal-mechanical-engineering-project"
UNIVERSAL_CONTRACT_VERSION = "1.1.0"
UNIVERSAL_DESIGN_SPEC_VERSION = "1.1.0"
DESIGN_GRAPH_VERSION = "1.0.0"
REVISION_SNAPSHOT_HASH_SCOPE = "universal-project-state-core-snapshot-v1"

_ID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SYMBOL = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_UNIT_TOKEN = re.compile(r"([A-Za-zµ°]+|1|\*|/|\^|-?\d+)")


def canonical_json_bytes(value: object) -> bytes:
    """Return the deterministic JSON representation used for content identity."""

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude_none=False)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def content_sha256(value: object) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class OpenContractModel(BaseModel):
    """Forward-compatible record that preserves fields from newer producers."""

    model_config = ConfigDict(extra="allow", validate_assignment=True)


class WorkState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    SUPERSEDED = "superseded"
    SKIPPED_WITH_REASON = "skipped_with_reason"


class ReleaseState(StrEnum):
    DRAFT = "draft"
    PROPOSED = "proposed"
    RESEARCHED = "researched"
    CALCULATED = "calculated"
    GEOMETRY_AUTHORED = "geometry_authored"
    INSPECTED = "inspected"
    REPAIR_REQUIRED = "repair_required"
    PARTIALLY_VERIFIED = "partially_verified"
    VERIFIED = "verified"
    APPROVED = "approved"
    RELEASED = "released"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class VerificationResult(StrEnum):
    NOT_EVALUATED = "not_evaluated"
    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    EXECUTION_ERROR = "execution_error"


class FactClassification(StrEnum):
    USER_REQUIREMENT = "user_requirement"
    USER_PREFERENCE = "user_preference"
    SOURCED_FACT = "sourced_fact"
    DERIVED_VALUE = "derived_value"
    MEASUREMENT = "measurement"
    ASSUMPTION = "assumption"
    MODEL_PROPOSAL = "model_proposal"
    IMAGE_OBSERVATION = "image_observation"
    VERIFIED_RESULT = "verified_result"


class Provenance(OpenContractModel):
    classification: FactClassification
    actor: str
    source_ids: list[str] = Field(default_factory=list)
    source_location: str | None = None
    created_at: str
    model_provider: str | None = None
    model_id: str | None = None
    prompt_id: str | None = None
    prompt_version: str | None = None
    input_hashes: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale_summary: str | None = None


class RevisionEntry(OpenContractModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    revision_id: str
    parent_revision_id: str | None = None
    branch_id: str
    parent_branch_id: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    created_at: str
    actor: str
    reason: str
    state_hash: str
    hash_scope: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    snapshot: dict[str, Any] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )

    @field_validator("state_hash")
    @classmethod
    def _hash(cls, value: str) -> str:
        if not _SHA256.fullmatch(value):
            raise ValueError("state_hash must be a lowercase SHA-256 digest")
        return value

    @model_validator(mode="after")
    def _snapshot_hash(self) -> Self:
        if self.snapshot is None:
            return self
        if self.hash_scope != REVISION_SNAPSHOT_HASH_SCOPE:
            raise ValueError(f"{self.revision_id} has an unsupported revision hash scope")
        if self.state_hash != content_sha256(self.snapshot):
            raise ValueError(f"{self.revision_id} revision snapshot hash is stale")
        if self.snapshot.get("hash_scope") != self.hash_scope:
            raise ValueError(
                f"{self.revision_id} revision snapshot hash scope is stale"
            )
        spec = self.snapshot.get("spec")
        graph = self.snapshot.get("graph")
        if not isinstance(spec, dict) or not isinstance(graph, dict):
            raise ValueError(f"{self.revision_id} revision snapshot structure is invalid")
        if (
            spec.get("revision_id") != self.revision_id
            or graph.get("revision_id") != self.revision_id
        ):
            raise ValueError(
                f"{self.revision_id} revision snapshot revision identity is stale"
            )
        if (
            spec.get("parent_revision_id") != self.parent_revision_id
            or graph.get("parent_revision_id") != self.parent_revision_id
        ):
            raise ValueError(
                f"{self.revision_id} revision snapshot parent identity is stale"
            )
        if (
            spec.get("branch_id") != self.branch_id
            or graph.get("branch_id") != self.branch_id
        ):
            raise ValueError(
                f"{self.revision_id} revision snapshot branch identity is stale"
            )
        program = self.snapshot.get("engineering_program")
        if isinstance(program, dict):
            if program.get("revision_id") != self.revision_id:
                raise ValueError(
                    f"{self.revision_id} revision snapshot program identity is stale"
                )
            program_parent_revision_id = program.get("parent_revision_id")
            if (
                program_parent_revision_id is not None
                and program_parent_revision_id != self.parent_revision_id
            ):
                raise ValueError(
                    f"{self.revision_id} revision snapshot program parent is stale"
                )
        return self


class RequirementRecord(OpenContractModel):
    id: str
    original_wording: str
    normalized_wording: str
    requirement_type: str
    classification: str = "functional"
    priority: float = Field(default=1.0, ge=0.0)
    mandatory: bool = True
    source_classification: FactClassification
    source_reference: str | None = None
    quantity_references: list[str] = Field(default_factory=list)
    allocation_targets: list[str] = Field(default_factory=list)
    verification_method: str | None = None
    acceptance_threshold: dict[str, Any] | None = None
    # The typed planner's declaration is a host-structured fact. Keep it beside the
    # wording so manufacturing verification does not have to recover the value from
    # model prose whose phrasing is not part of the contract.
    declared: str | None = None
    # The typed kind travels with the declaration because the same declared field is
    # also used for process and treatment requirements. Verification must never treat
    # one of those values as a material merely because it is non-empty.
    declared_kind: str | None = None
    status: str = "active"
    conflict_ids: list[str] = Field(default_factory=list)
    rationale_summary: str | None = None
    revision_history: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    provenance: Provenance


class PreferenceRecord(OpenContractModel):
    id: str
    wording: str
    priority: float = Field(default=1.0, ge=0.0)
    tradeable: bool = True
    alternative_ids: list[str] = Field(default_factory=list)
    satisfaction_score: float | None = Field(default=None, ge=0.0, le=1.0)
    user_source: str | None = None
    revision_history: list[str] = Field(default_factory=list)
    provenance: Provenance


class AssumptionRecord(OpenContractModel):
    id: str
    condition: Any
    reason: str
    reversible: bool
    confidence: float = Field(ge=0.0, le=1.0)
    engineering_impact: str
    affected_node_ids: list[str] = Field(default_factory=list)
    requires_user_confirmation: bool = False
    replacement_fact_id: str | None = None
    status: str = "provisional"
    provenance: Provenance


class ConflictRecord(OpenContractModel):
    id: str
    conflict_type: str
    summary: str
    blocked_node_ids: list[str] = Field(default_factory=list)
    why_it_matters: str
    # Whether this record REFUSES the work, or merely records it.
    #
    # Every open record used to refuse, which meant the planner's own inability to
    # name a quantity's role -- a limitation of the HOST's classifier, not a defect
    # in the brief -- killed the part outright. Recording an observation and
    # refusing to proceed are different claims and must be separable, so that a
    # refusal always rests on evidence (a contradiction, an unmeasurable
    # threshold) rather than on an unfamiliar phrasing.
    #
    # Defaults to True: an existing producer that does not set it keeps refusing
    # exactly as before, so nothing becomes non-blocking by omission.
    blocking: bool = True
    reversible_default_available: bool = False
    reversible_default: Any = None
    smallest_useful_question: str | None = None
    alternatives: list[Any] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)
    status: str = "open"
    resolution: Any = None
    provenance: Provenance


class Tolerance(OpenContractModel):
    style: str
    lower: float | None = None
    upper: float | None = None
    distribution: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class ParameterRecord(OpenContractModel):
    id: str
    symbol: str
    name: str
    description: str = ""
    physical_dimension: str
    original_value_text: str | None = None
    original_units: str | None = None
    canonical_value: float | None = None
    canonical_units: str | None = None
    nominal: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    minimum_inclusive: bool = True
    maximum_inclusive: bool = True
    tolerance: Tolerance | None = None
    precision_digits: int | None = Field(default=None, ge=0)
    significant_figures: int | None = Field(default=None, ge=1)
    approximate: bool = False
    formula: str | None = None
    dependency_parameter_ids: list[str] = Field(default_factory=list)
    source_classification: FactClassification
    source_reference: str | None = None
    assumption_reference: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    editable: bool = True
    revision_state: str = "current"
    provenance: Provenance

    @field_validator("symbol")
    @classmethod
    def _symbol(cls, value: str) -> str:
        if not _SYMBOL.fullmatch(value):
            raise ValueError("parameter symbol must be a safe formula identifier")
        return value

    @model_validator(mode="after")
    def _valid_range(self) -> Self:
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError(f"{self.id} has a contradictory numeric range")
        if self.formula is None and self.dependency_parameter_ids:
            raise ValueError(f"{self.id} declares formula dependencies without a formula")
        return self


class CoordinateFrameRecord(OpenContractModel):
    id: str
    name: str
    frame_type: str
    parent_frame_id: str | None = None
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_quaternion_wxyz: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)
    orientation_convention: str = "quaternion_wxyz"
    handedness: str = "right"
    units: str = "mm"
    datum_feature_ids: list[str] = Field(default_factory=list)
    source_reference: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    revision_id: str

    @model_validator(mode="after")
    def _valid_transform(self) -> Self:
        values = (*self.translation, *self.rotation_quaternion_wxyz)
        if any(not math.isfinite(value) for value in values):
            raise ValueError(f"{self.id} transform must contain finite numbers")
        norm = math.sqrt(sum(value * value for value in self.rotation_quaternion_wxyz))
        if not math.isclose(norm, 1.0, rel_tol=0.0, abs_tol=1e-6):
            raise ValueError(f"{self.id} rotation quaternion must be unit length")
        return self


class InterfaceRecord(OpenContractModel):
    id: str
    interface_type: str
    owner_node_id: str
    frame_id: str
    geometry: dict[str, Any] = Field(default_factory=dict)
    contact_type: str | None = None
    allowed_loads: list[str] = Field(default_factory=list)
    required_clearances: list[str] = Field(default_factory=list)
    required_alignment: dict[str, Any] = Field(default_factory=dict)
    surface_condition: str | None = None
    joining_method: str | None = None
    compatibility_constraints: list[str] = Field(default_factory=list)
    connected_node_ids: list[str] = Field(default_factory=list)
    verification_criterion_ids: list[str] = Field(default_factory=list)
    provenance: Provenance


class JointRecord(OpenContractModel):
    id: str
    joint_type: str
    parent_frame_id: str
    child_frame_id: str
    degrees_of_freedom: list[str] = Field(default_factory=list)
    constrained_degrees_of_freedom: list[str] = Field(default_factory=list)
    motion_limits: dict[str, Any] = Field(default_factory=dict)
    stiffness: dict[str, Any] = Field(default_factory=dict)
    damping: dict[str, Any] = Field(default_factory=dict)
    backlash: dict[str, Any] = Field(default_factory=dict)
    preload: dict[str, Any] = Field(default_factory=dict)
    friction: dict[str, Any] = Field(default_factory=dict)
    actuation: dict[str, Any] = Field(default_factory=dict)
    sensing: dict[str, Any] = Field(default_factory=dict)
    failure_state: str | None = None
    provenance: Provenance


class MaterialProcessRecord(OpenContractModel):
    id: str
    scope_node_ids: list[str] = Field(default_factory=list)
    material_family: str | None = None
    exact_grade: str | None = None
    condition_or_temper: str | None = None
    # Missing basis is safe-by-default for records predating this field: material
    # remains a stated obligation unless the allocator explicitly says assumed.
    #
    # `unspecified` is NOT the same as missing, and both spellings must exist.
    # Missing means no basis was recorded, so the material stays an obligation.
    # `unspecified` means no material was ever named, so there is nothing to oblige
    # -- `dimensional_allocation.py:916` reads exactly this string to suppress the
    # material clause rather than turn an invented fact into a requirement.
    #
    # Measured 2026-08-06: the allocator's own vocabulary is (stated, assumed,
    # unspecified) and this one was (stated, derived, assumed), so the value the
    # allocation prompt instructs the model to produce could not be stored. One part
    # was lost outright -- "ValidationError: 1 validation error for
    # MaterialProcessRecord ... Input should be 'stated', 'derived' or 'assumed'
    # [type=literal_error, input_value='unspecified']". One fact written twice, drifted.
    material_basis: Literal["stated", "derived", "assumed", "unspecified"] | None = None
    property_source_ids: list[str] = Field(default_factory=list)
    stock_form: str | None = None
    starting_dimensions: list[str] = Field(default_factory=list)
    manufacturing_process: str | None = None
    secondary_processes: list[str] = Field(default_factory=list)
    heat_treatment: str | None = None
    surface_treatment: str | None = None
    finish: str | None = None
    coating: str | None = None
    inspection_process: str | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    production_volume: int | None = Field(default=None, ge=1)
    cost_assumptions: list[str] = Field(default_factory=list)
    lead_time_assumptions: list[str] = Field(default_factory=list)
    repair_recycling_constraints: list[str] = Field(default_factory=list)
    provenance: Provenance


class LoadCaseRecord(OpenContractModel):
    id: str
    name: str
    load_type: str
    target_node_ids: list[str]
    frame_id: str
    application: dict[str, Any]
    quantities: list[str] = Field(default_factory=list)
    boundary_conditions: list[dict[str, Any]] = Field(default_factory=list)
    duty_cycle: dict[str, Any] = Field(default_factory=dict)
    condition: str = "normal"
    environment_ids: list[str] = Field(default_factory=list)
    lifetime_cycles: float | None = Field(default=None, ge=0.0)
    safety_factor: float | None = Field(default=None, gt=0.0)
    reliability_target: float | None = Field(default=None, ge=0.0, le=1.0)
    provenance: Provenance


class FailureModeRecord(OpenContractModel):
    id: str
    affected_node_ids: list[str]
    cause: str
    effect: str
    severity: str
    likelihood: str | None = None
    detectability: str | None = None
    mitigation: str | None = None
    detection_method: str | None = None
    verification_task_id: str | None = None
    residual_risk: str | None = None
    status: str = "open"
    provenance: Provenance


class PurchasedComponentRecord(OpenContractModel):
    id: str
    graph_node_id: str
    manufacturer: str | None = None
    manufacturer_part_number: str | None = None
    product_name: str
    revision: str | None = None
    lifecycle_status: str | None = None
    official_source_id: str | None = None
    datasheet_source_id: str | None = None
    drawing_source_id: str | None = None
    cad_artifact_id: str | None = None
    retrieved_at: str | None = None
    content_hash: str | None = None
    sourced_fact_ids: list[str] = Field(default_factory=list)
    interface_ids: list[str] = Field(default_factory=list)
    substitution_constraints: list[str] = Field(default_factory=list)
    supplier_references: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    conflict_ids: list[str] = Field(default_factory=list)
    provenance: Provenance


class SourceRecord(OpenContractModel):
    id: str
    url: str | None = None
    document_identity: str | None = None
    title: str
    publisher: str | None = None
    manufacturer: str | None = None
    document_number: str | None = None
    revision: str | None = None
    retrieved_at: str
    mime_type: str
    content_hash: str
    retrieval_method: str
    authority_rank: int = Field(ge=0)
    locations: list[str] = Field(default_factory=list)
    quoted_fields: list[str] = Field(default_factory=list)
    referencing_fact_ids: list[str] = Field(default_factory=list)

    @field_validator("content_hash")
    @classmethod
    def _content_hash(cls, value: str) -> str:
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError("source content_hash must be a SHA-256 digest")
        return normalized


class SourceFactRecord(OpenContractModel):
    id: str
    source_id: str
    field_name: str
    original_text: str | None = None
    original_units: str | None = None
    parsed_value: Any = None
    confidence: float = Field(ge=0.0, le=1.0)
    selected: bool = False
    conflict_ids: list[str] = Field(default_factory=list)
    provenance: Provenance


class ImageRegion(OpenContractModel):
    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    width: float = Field(gt=0.0, le=1.0)
    height: float = Field(gt=0.0, le=1.0)


class ImageObservationRecord(OpenContractModel):
    id: str
    attachment_id: str
    image_hash: str
    mime_type: str
    width_px: int = Field(gt=0)
    height_px: int = Field(gt=0)
    observation_type: str
    description: str
    region: ImageRegion | None = None
    relative_relationships: list[str] = Field(default_factory=list)
    labels: list[str] = Field(default_factory=list)
    material_or_finish_hypotheses: list[str] = Field(default_factory=list)
    occlusions: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    scale_available: bool = False
    exact_dimension_claim: bool = False
    confidence: float = Field(ge=0.0, le=1.0)
    model_provider: str
    model_id: str

    @field_validator("image_hash")
    @classmethod
    def _image_hash(cls, value: str) -> str:
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError("image_hash must be a SHA-256 digest")
        return normalized

    @model_validator(mode="after")
    def _no_unscaled_exact_dimension(self) -> Self:
        if self.exact_dimension_claim and not self.scale_available:
            raise ValueError("an unscaled image cannot produce an exact physical dimension")
        return self


class EngineeringTaskRecord(OpenContractModel):
    id: str
    task_type: str
    stage: str
    graph_revision_id: str
    input_node_ids: list[str] = Field(default_factory=list)
    output_node_ids: list[str] = Field(default_factory=list)
    method: str
    fidelity: str = "concept"
    tool_or_solver: str | None = None
    tool_version: str | None = None
    assumption_ids: list[str] = Field(default_factory=list)
    target_node_ids: list[str] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    pass_fail_criteria: list[dict[str, Any]] = Field(default_factory=list)
    status: WorkState = WorkState.PENDING
    result: VerificationResult = VerificationResult.NOT_EVALUATED
    evidence_ids: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    input_hashes: list[str] = Field(default_factory=list)
    output_hashes: list[str] = Field(default_factory=list)
    attempt: int = Field(default=0, ge=0)
    error: str | None = None
    invalidated_by: list[str] = Field(default_factory=list)
    provenance: Provenance

    @model_validator(mode="after")
    def _completed_requires_execution_evidence(self) -> Self:
        if self.status == WorkState.COMPLETED:
            if self.result == VerificationResult.NOT_EVALUATED:
                raise ValueError(f"{self.id} cannot complete without a result")
            if self.result == VerificationResult.PASS and not self.evidence_ids:
                raise ValueError(f"{self.id} cannot pass without evidence")
        if (
            self.result
            in {
                VerificationResult.UNSUPPORTED,
                VerificationResult.UNAVAILABLE,
            }
            and self.status == WorkState.COMPLETED
        ):
            raise ValueError(f"{self.id} unsupported work cannot be marked completed")
        return self


class GeometryTaskRecord(EngineeringTaskRecord):
    parent_assembly_id: str | None = None
    parameter_ids: list[str] = Field(default_factory=list)
    frame_ids: list[str] = Field(default_factory=list)
    datum_ids: list[str] = Field(default_factory=list)
    interface_ids: list[str] = Field(default_factory=list)
    material_process_id: str | None = None
    manufacturing_intent: str | None = None
    expected_artifact_formats: list[str] = Field(default_factory=list)
    inspection_criterion_ids: list[str] = Field(default_factory=list)
    geometry_source_hash: str | None = None
    cad_engine_version: str | None = None


class RepairAttemptRecord(OpenContractModel):
    id: str
    geometry_task_id: str
    prior_artifact_id: str
    failure_evidence_ids: list[str]
    proposed_correction: str
    changed_source_hash: str
    new_artifact_id: str | None = None
    inspection_result: VerificationResult = VerificationResult.NOT_EVALUATED
    attempt_number: int = Field(ge=1)
    model_provider: str | None = None
    model_id: str | None = None


class VerificationCriterionRecord(OpenContractModel):
    id: str
    requirement_id: str
    allocated_node_ids: list[str]
    verification_task_id: str
    method: str
    pass_fail_criteria: dict[str, Any]
    evidence_ids: list[str] = Field(default_factory=list)
    result: VerificationResult = VerificationResult.NOT_EVALUATED
    invalidating_node_ids: list[str] = Field(default_factory=list)
    mandatory: bool = True

    @model_validator(mode="after")
    def _pass_requires_evidence(self) -> Self:
        if self.result == VerificationResult.PASS and not self.evidence_ids:
            raise ValueError(f"{self.id} cannot pass without evidence")
        return self


class EvidenceApplicabilityTarget(OpenContractModel):
    """Host-derived context in which carried evidence may remain current."""

    model_config = ConfigDict(extra="allow", frozen=True)

    target_revision_id: str
    target_branch_id: str
    dependency_fingerprint: str
    configuration_fingerprint: str
    applicability_fingerprint: str

    @field_validator(
        "dependency_fingerprint",
        "configuration_fingerprint",
        "applicability_fingerprint",
    )
    @classmethod
    def _fingerprints(cls, value: str) -> str:
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError(
                "evidence applicability target fingerprints must be lowercase SHA-256 digests"
            )
        return normalized


class UniversalEvidenceRecord(OpenContractModel):
    """Hash-bound evidence that can satisfy a task, criterion, or requirement."""

    id: str
    evidence_type: str
    producer: str
    tool_id: str
    tool_version: str
    input_hashes: list[str] = Field(default_factory=list)
    output_hashes: list[str]
    units: str | None = None
    method: str
    created_at: str
    requirement_ids: list[str] = Field(default_factory=list)
    artifact_ids: list[str] = Field(default_factory=list)
    revision_id: str
    result: VerificationResult
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    limitations: list[str] = Field(default_factory=list)
    human_review_status: str = "not_required"
    configuration_ids: list[str] = Field(default_factory=list)
    dependency_fingerprint: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    configuration_fingerprint: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    applicability_fingerprint: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    applicability_target: EvidenceApplicabilityTarget | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    validity: str = Field(
        default="current",
        exclude_if=lambda value: value == "current",
    )
    carried_forward_from_revision_id: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    invalidated_by: list[str] = Field(
        default_factory=list,
        exclude_if=lambda value: not value,
    )
    provenance: Provenance

    @field_validator("input_hashes", "output_hashes")
    @classmethod
    def _evidence_hashes(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        for value in values:
            digest = value.removeprefix("sha256:")
            if not _SHA256.fullmatch(digest):
                raise ValueError("evidence hashes must be lowercase SHA-256 digests")
            normalized.append(digest)
        return normalized

    @field_validator(
        "dependency_fingerprint",
        "configuration_fingerprint",
        "applicability_fingerprint",
    )
    @classmethod
    def _fingerprints(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError("evidence fingerprints must be lowercase SHA-256 digests")
        return normalized

    @model_validator(mode="after")
    def _passing_evidence_has_measured_output(self) -> Self:
        if self.result == VerificationResult.PASS and not self.output_hashes:
            raise ValueError(f"{self.id} cannot pass without a hash-bound output")
        return self

    def is_structurally_applicable_to(
        self,
        revision_id: str,
        *,
        branch_id: str,
    ) -> bool:
        """Return whether evidence has a well-formed target revision binding.

        This check deliberately does not authenticate carried-evidence
        fingerprints.  Only ``UniversalProjectState.evidence_is_current`` can
        compare them with context derived from the committed graph, program,
        and revision history.
        """

        if self.result != VerificationResult.PASS or self.validity == "stale":
            return False
        if self.validity == "current":
            return self.revision_id == revision_id
        target = self.applicability_target
        return (
            self.validity == "carried_forward"
            and self.revision_id != revision_id
            and self.carried_forward_from_revision_id == self.revision_id
            and target is not None
            and target.target_revision_id == revision_id
            and target.target_branch_id == branch_id
            and self.dependency_fingerprint == target.dependency_fingerprint
            and self.configuration_fingerprint
            == target.configuration_fingerprint
            and self.applicability_fingerprint
            == target.applicability_fingerprint
        )

    def is_current_for(
        self,
        revision_id: str,
        *,
        branch_id: str | None = None,
        dependency_fingerprint: str | None = None,
        configuration_fingerprint: str | None = None,
        applicability_fingerprint: str | None = None,
    ) -> bool:
        """Return whether evidence is current for a revision.

        A bare revision lookup intentionally accepts only same-revision evidence.
        Carried evidence additionally requires an explicit origin, a target bound
        to the requested revision and branch, and exact host-derived context
        fingerprints.  The enclosing project-state authority additionally checks
        that origin against committed ancestry.  Callers that cannot derive that
        context fail closed.
        """

        if self.validity == "current":
            return (
                self.result == VerificationResult.PASS
                and self.revision_id == revision_id
            )
        if branch_id is None or not self.is_structurally_applicable_to(
            revision_id,
            branch_id=branch_id,
        ):
            return False
        target = self.applicability_target
        return (
            target is not None
            and dependency_fingerprint is not None
            and configuration_fingerprint is not None
            and applicability_fingerprint is not None
            and target.dependency_fingerprint == dependency_fingerprint
            and target.configuration_fingerprint == configuration_fingerprint
            and target.applicability_fingerprint == applicability_fingerprint
        )


class AlternativeRecord(OpenContractModel):
    id: str
    name: str
    graph_revision_id: str
    criteria: list[str] = Field(default_factory=list)
    weightings: dict[str, float] = Field(default_factory=dict)
    calculated_metrics: dict[str, Any] = Field(default_factory=dict)
    qualitative_judgments: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    status: str = "candidate"
    provenance: Provenance


class DecisionRecord(OpenContractModel):
    id: str
    selected_alternative_id: str | None = None
    rejected_alternative_ids: list[str] = Field(default_factory=list)
    rationale: str
    owner: str
    revision_id: str
    evidence_ids: list[str] = Field(default_factory=list)
    provenance: Provenance


class ArtifactRecord(OpenContractModel):
    id: str
    artifact_type: str
    graph_node_ids: list[str]
    revision_id: str
    path_or_identity: str
    media_type: str
    content_hash: str
    size_bytes: int | None = Field(default=None, ge=0)
    source_hashes: list[str] = Field(default_factory=list)
    release_state: ReleaseState = ReleaseState.PROPOSED
    stale: bool = False
    evidence_ids: list[str] = Field(default_factory=list)
    provenance: Provenance

    @field_validator("content_hash")
    @classmethod
    def _artifact_hash(cls, value: str) -> str:
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError("artifact content_hash must be a SHA-256 digest")
        return normalized


class WorkflowStageRecord(OpenContractModel):
    id: str
    name: str
    sequence: int = Field(ge=0)
    graph_revision_id: str
    input_node_ids: list[str] = Field(default_factory=list)
    output_node_ids: list[str] = Field(default_factory=list)
    task_ids: list[str] = Field(default_factory=list)
    status: WorkState
    provenance: Provenance
    errors: list[str] = Field(default_factory=list)
    unresolved_question_ids: list[str] = Field(default_factory=list)
    invalidated_by: list[str] = Field(default_factory=list)
    skipped_reason: str | None = None

    @model_validator(mode="after")
    def _skip_has_reason(self) -> Self:
        if self.status == WorkState.SKIPPED_WITH_REASON and not self.skipped_reason:
            raise ValueError(f"{self.id} skipped stage requires a reason")
        return self


class DesignNode(OpenContractModel):
    id: str
    node_type: str
    name: str
    description: str = ""
    revision_id: str
    state: WorkState = WorkState.PENDING
    release_state: ReleaseState = ReleaseState.DRAFT
    dependency_ids: list[str] = Field(default_factory=list)
    record_references: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    stale: bool = False
    invalidated_by: list[str] = Field(default_factory=list)
    provenance: Provenance

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ID.fullmatch(value):
            raise ValueError("graph node IDs must be stable lowercase dash identifiers")
        return value


class DesignEdge(OpenContractModel):
    id: str
    edge_type: str
    source_node_id: str
    target_node_id: str
    revision_id: str
    propagates_change: bool = False
    attributes: dict[str, Any] = Field(default_factory=dict)
    provenance: Provenance

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ID.fullmatch(value):
            raise ValueError("graph edge IDs must be stable lowercase dash identifiers")
        return value


class InvalidationRecord(OpenContractModel):
    id: str
    changed_node_ids: list[str]
    affected_node_ids: list[str]
    reason: str
    prior_revision_id: str
    new_revision_id: str
    created_at: str


class DesignGraph(OpenContractModel):
    schema_version: str = DESIGN_GRAPH_VERSION
    graph_id: str
    project_id: str
    revision_id: str
    parent_revision_id: str | None = None
    branch_id: str = "main"
    nodes: list[DesignNode]
    edges: list[DesignEdge] = Field(default_factory=list)
    workflow: list[WorkflowStageRecord] = Field(default_factory=list)
    invalidations: list[InvalidationRecord] = Field(default_factory=list)

    @model_validator(mode="after")
    def _graph_invariants(self) -> Self:
        node_ids = [node.id for node in self.nodes]
        edge_ids = [edge.id for edge in self.edges]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("DesignGraph contains duplicate node IDs")
        if len(edge_ids) != len(set(edge_ids)):
            raise ValueError("DesignGraph contains duplicate edge IDs")
        known = set(node_ids)
        for node in self.nodes:
            unknown = set(node.dependency_ids) - known
            if unknown:
                raise ValueError(f"{node.id} has unknown dependencies: {sorted(unknown)}")
        for edge in self.edges:
            if edge.source_node_id not in known or edge.target_node_id not in known:
                raise ValueError(f"{edge.id} refers to an unknown graph node")
            if edge.source_node_id == edge.target_node_id:
                raise ValueError(f"{edge.id} cannot be a self-edge")
        propagation = [
            (dependency, node.id) for node in self.nodes for dependency in node.dependency_ids
        ]
        propagation.extend(
            (edge.source_node_id, edge.target_node_id)
            for edge in self.edges
            if edge.propagates_change
        )
        _assert_acyclic(propagation, "change propagation")
        containment = [
            (edge.source_node_id, edge.target_node_id)
            for edge in self.edges
            if edge.edge_type in {"contains", "belongs_to"}
        ]
        _assert_acyclic(containment, "physical containment")
        parents: dict[str, list[str]] = defaultdict(list)
        for parent, child in containment:
            parents[child].append(parent)
        multiple = {child: values for child, values in parents.items() if len(values) > 1}
        if multiple:
            raise ValueError(f"physical nodes have multiple containment parents: {multiple}")
        return self

    def canonical_hash(self) -> str:
        return content_sha256(self.model_dump(mode="json", exclude={"invalidations"}))

    def affected_closure(self, changed_node_ids: Iterable[str]) -> list[str]:
        """Return only downstream nodes connected by declared change propagation."""

        known = {node.id for node in self.nodes}
        changed = list(dict.fromkeys(changed_node_ids))
        unknown = set(changed) - known
        if unknown:
            raise KeyError(f"unknown changed graph nodes: {sorted(unknown)}")
        downstream: dict[str, list[str]] = defaultdict(list)
        for edge in self.edges:
            if edge.propagates_change:
                downstream[edge.source_node_id].append(edge.target_node_id)
        for node in self.nodes:
            for dependency in node.dependency_ids:
                downstream[dependency].append(node.id)
        queue = deque(changed)
        visited = set(changed)
        affected: list[str] = []
        while queue:
            current = queue.popleft()
            for target in sorted(set(downstream.get(current, []))):
                if target in visited:
                    continue
                visited.add(target)
                affected.append(target)
                queue.append(target)
        return affected

    def invalidate(
        self,
        changed_node_ids: Iterable[str],
        *,
        new_revision_id: str,
        reason: str,
        created_at: str,
    ) -> DesignGraph:
        changed = list(dict.fromkeys(changed_node_ids))
        affected = self.affected_closure(changed)
        affected_set = set(affected)
        invalidation_id = f"inv-{content_sha256([self.revision_id, changed, reason])[:20]}"
        nodes = [
            node.model_copy(
                update={
                    "revision_id": new_revision_id,
                    "state": (WorkState.PENDING if node.id in affected_set else node.state),
                    "release_state": (
                        ReleaseState.SUPERSEDED
                        if node.id in affected_set
                        and node.release_state not in {ReleaseState.DRAFT, ReleaseState.PROPOSED}
                        else node.release_state
                    ),
                    "stale": node.id in affected_set or node.stale,
                    "invalidated_by": (
                        [*node.invalidated_by, invalidation_id]
                        if node.id in affected_set
                        else node.invalidated_by
                    ),
                }
            )
            for node in self.nodes
        ]
        edges = [edge.model_copy(update={"revision_id": new_revision_id}) for edge in self.edges]
        workflow = [
            stage.model_copy(
                update={
                    "graph_revision_id": new_revision_id,
                    "status": (
                        WorkState.PENDING
                        if affected_set & set(stage.input_node_ids + stage.output_node_ids)
                        else stage.status
                    ),
                    "invalidated_by": (
                        [*stage.invalidated_by, invalidation_id]
                        if affected_set & set(stage.input_node_ids + stage.output_node_ids)
                        else stage.invalidated_by
                    ),
                }
            )
            for stage in self.workflow
        ]
        invalidation = InvalidationRecord(
            id=invalidation_id,
            changed_node_ids=changed,
            affected_node_ids=affected,
            reason=reason,
            prior_revision_id=self.revision_id,
            new_revision_id=new_revision_id,
            created_at=created_at,
        )
        return self.model_copy(
            update={
                "parent_revision_id": self.revision_id,
                "revision_id": new_revision_id,
                "nodes": nodes,
                "edges": edges,
                "workflow": workflow,
                "invalidations": [*self.invalidations, invalidation],
            }
        )


class UniversalDesignSpec(OpenContractModel):
    schema_version: str = UNIVERSAL_DESIGN_SPEC_VERSION
    project_id: str
    design_id: str
    revision_id: str
    parent_revision_id: str | None = None
    branch_id: str = "main"
    created_at: str
    updated_at: str
    creating_actor: str
    model_provider: str | None = None
    model_id: str | None = None
    planner_prompt_id: str
    planner_prompt_version: str
    planner_prompt_hash: str
    tool_contract_version: str
    input_hashes: list[str]
    graph_hash: str
    release_state: ReleaseState = ReleaseState.DRAFT
    original_user_request: str
    normalized_engineering_intent: str
    intended_users: list[str] = Field(default_factory=list)
    operating_context: list[str] = Field(default_factory=list)
    scope_boundaries: list[str] = Field(default_factory=list)
    explicit_exclusions: list[str] = Field(default_factory=list)
    requested_deliverables: list[str] = Field(default_factory=list)
    desired_fidelity: str = "concept"
    downstream_integrations: list[str] = Field(default_factory=list)
    safety_policy_disposition: str = "ordinary_mechanical_design"
    requirements: list[RequirementRecord] = Field(default_factory=list)
    preferences: list[PreferenceRecord] = Field(default_factory=list)
    assumptions: list[AssumptionRecord] = Field(default_factory=list)
    conflicts: list[ConflictRecord] = Field(default_factory=list)
    unresolved_questions: list[ConflictRecord] = Field(default_factory=list)
    parameters: list[ParameterRecord] = Field(default_factory=list)
    frames: list[CoordinateFrameRecord] = Field(default_factory=list)
    interfaces: list[InterfaceRecord] = Field(default_factory=list)
    joints: list[JointRecord] = Field(default_factory=list)
    materials_and_processes: list[MaterialProcessRecord] = Field(default_factory=list)
    load_cases: list[LoadCaseRecord] = Field(default_factory=list)
    environments: list[dict[str, Any]] = Field(default_factory=list)
    failure_modes: list[FailureModeRecord] = Field(default_factory=list)
    purchased_components: list[PurchasedComponentRecord] = Field(default_factory=list)
    requirement_allocations: list[dict[str, Any]] = Field(default_factory=list)
    sources: list[SourceRecord] = Field(default_factory=list)
    source_facts: list[SourceFactRecord] = Field(default_factory=list)
    image_observations: list[ImageObservationRecord] = Field(default_factory=list)
    tasks: list[EngineeringTaskRecord | GeometryTaskRecord] = Field(default_factory=list)
    repair_attempts: list[RepairAttemptRecord] = Field(default_factory=list)
    verification_criteria: list[VerificationCriterionRecord] = Field(default_factory=list)
    evidence: list[UniversalEvidenceRecord] = Field(default_factory=list)
    alternatives: list[AlternativeRecord] = Field(default_factory=list)
    decisions: list[DecisionRecord] = Field(default_factory=list)
    artifacts: list[ArtifactRecord] = Field(default_factory=list)
    research_capabilities: dict[str, bool] = Field(default_factory=dict)
    legacy_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("planner_prompt_hash", "graph_hash")
    @classmethod
    def _hashes(cls, value: str) -> str:
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError("contract hashes must be lowercase SHA-256 digests")
        return normalized

    @model_validator(mode="after")
    def _spec_invariants(self) -> Self:
        if not self.original_user_request.strip():
            raise ValueError("the original user request must be preserved")
        record_groups: tuple[Iterable[object], ...] = (
            self.requirements,
            self.preferences,
            self.assumptions,
            self.conflicts,
            self.unresolved_questions,
            self.parameters,
            self.frames,
            self.interfaces,
            self.joints,
            self.materials_and_processes,
            self.load_cases,
            self.failure_modes,
            self.purchased_components,
            self.sources,
            self.source_facts,
            self.image_observations,
            self.tasks,
            self.repair_attempts,
            self.verification_criteria,
            self.evidence,
            self.alternatives,
            self.decisions,
            self.artifacts,
        )
        identifiers: list[str] = []
        for group in record_groups:
            identifiers.extend(record.id for record in group if hasattr(record, "id"))
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("UniversalDesignSpec contains duplicate record IDs")
        parameter_ids = {parameter.id for parameter in self.parameters}
        parameter_symbols = [parameter.symbol for parameter in self.parameters]
        if len(parameter_symbols) != len(set(parameter_symbols)):
            raise ValueError("parameter symbols must be unique")
        dependency_edges: list[tuple[str, str]] = []
        for parameter in self.parameters:
            unknown = set(parameter.dependency_parameter_ids) - parameter_ids
            if unknown:
                raise ValueError(
                    f"{parameter.id} has unknown parameter dependencies: {sorted(unknown)}"
                )
            dependency_edges.extend(
                (dependency, parameter.id) for dependency in parameter.dependency_parameter_ids
            )
        _assert_acyclic(dependency_edges, "parameter dependency")
        if self.release_state in {
            ReleaseState.VERIFIED,
            ReleaseState.APPROVED,
            ReleaseState.RELEASED,
        }:
            criteria_by_requirement: dict[str, list[VerificationCriterionRecord]] = {}
            for criterion in self.verification_criteria:
                if criterion.mandatory:
                    criteria_by_requirement.setdefault(
                        criterion.requirement_id,
                        [],
                    ).append(criterion)
            evidence_by_id = {record.id: record for record in self.evidence}
            task_by_id = {record.id: record for record in self.tasks}
            artifact_by_id = {record.id: record for record in self.artifacts}
            invalid: list[str] = []
            for requirement in self.requirements:
                if not requirement.mandatory:
                    continue
                criteria = criteria_by_requirement.get(requirement.id, [])
                if not criteria:
                    invalid.append(f"{requirement.id}:missing-criterion")
                    continue
                for criterion in criteria:
                    if (
                        criterion.result != VerificationResult.PASS
                        or not criterion.evidence_ids
                        or not set(criterion.evidence_ids) <= set(requirement.evidence_ids)
                    ):
                        invalid.append(f"{criterion.id}:criterion-not-passing")
                        continue
                    task = task_by_id.get(criterion.verification_task_id)
                    if (
                        task is None
                        or task.status != WorkState.COMPLETED
                        or task.result != VerificationResult.PASS
                        or task.graph_revision_id != self.revision_id
                        or not set(criterion.evidence_ids) <= set(task.evidence_ids)
                    ):
                        invalid.append(f"{criterion.id}:verification-task-invalid")
                        continue
                    for evidence_id in criterion.evidence_ids:
                        evidence = evidence_by_id.get(evidence_id)
                        if (
                            evidence is None
                            or not evidence.is_structurally_applicable_to(
                                self.revision_id,
                                branch_id=self.branch_id,
                            )
                            or requirement.id not in evidence.requirement_ids
                            or not evidence.output_hashes
                        ):
                            invalid.append(f"{criterion.id}:evidence-invalid")
                            continue
                        if any(
                            artifact_id not in artifact_by_id
                            or artifact_by_id[artifact_id].revision_id != self.revision_id
                            or artifact_by_id[artifact_id].stale
                            for artifact_id in evidence.artifact_ids
                        ):
                            invalid.append(f"{criterion.id}:artifact-evidence-invalid")
            if invalid:
                raise ValueError(
                    "verified/released state requires structurally applicable "
                    "passing evidence and verification tasks for every mandatory "
                    "criterion: "
                    f"{sorted(set(invalid))}"
                )
        return self


class UniversalProjectState(Entity):
    """One durable, revisioned universal design document stored by Lattice."""

    type: str = "universal_project_state"
    contract_id: str = UNIVERSAL_CONTRACT_ID
    contract_version: str = UNIVERSAL_CONTRACT_VERSION
    spec: UniversalDesignSpec
    graph: DesignGraph
    engineering_program: EngineeringProgram | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    revision_history: list[RevisionEntry] = Field(default_factory=list)
    state_hash: str

    @field_validator("state_hash")
    @classmethod
    def _state_hash(cls, value: str) -> str:
        normalized = value.removeprefix("sha256:")
        if not _SHA256.fullmatch(normalized):
            raise ValueError("state_hash must be a lowercase SHA-256 digest")
        return normalized

    @model_validator(mode="after")
    def _state_invariants(self) -> Self:
        if self.contract_id != UNIVERSAL_CONTRACT_ID:
            raise ValueError("unsupported universal project contract ID")
        if self.contract_version.split(".", 1)[0] != UNIVERSAL_CONTRACT_VERSION.split(".", 1)[0]:
            raise ValueError("unsupported universal project contract major version")
        if self.spec.project_id != self.graph.project_id:
            raise ValueError("spec and graph project identities do not match")
        if self.spec.revision_id != self.graph.revision_id:
            raise ValueError("spec and graph revision identities do not match")
        if self.spec.branch_id != self.graph.branch_id:
            raise ValueError("spec and graph branch identities do not match")
        if self.engineering_program is not None:
            if self.engineering_program.project_id != self.spec.project_id:
                raise ValueError("EngineeringProgram project identity does not match")
            if self.engineering_program.revision_id != self.spec.revision_id:
                raise ValueError("EngineeringProgram revision identity does not match")
        graph_hash = self.graph.canonical_hash()
        if self.spec.graph_hash != graph_hash:
            raise ValueError("UniversalDesignSpec graph_hash is stale")
        self._validate_revision_history()
        self._validate_global_ids()
        self._validate_bindings()
        self._validate_release_evidence_context()
        expected = self.calculate_state_hash()
        if self.state_hash != expected:
            raise ValueError("UniversalProjectState state_hash is stale")
        return self

    def _validate_release_evidence_context(self) -> None:
        """Authenticate release evidence against the aggregate project context."""

        if self.spec.release_state not in {
            ReleaseState.VERIFIED,
            ReleaseState.APPROVED,
            ReleaseState.RELEASED,
        }:
            return
        mandatory_requirement_ids = {
            requirement.id
            for requirement in self.spec.requirements
            if requirement.mandatory
        }
        evidence_by_id = {
            evidence.id: evidence for evidence in self.spec.evidence
        }
        invalid: list[str] = []
        for criterion in self.spec.verification_criteria:
            if (
                not criterion.mandatory
                or criterion.requirement_id not in mandatory_requirement_ids
            ):
                continue
            for evidence_id in criterion.evidence_ids:
                evidence = evidence_by_id.get(evidence_id)
                if evidence is None or not self.evidence_is_current(evidence):
                    invalid.append(f"{criterion.id}:evidence-not-current")
        if invalid:
            raise ValueError(
                "verified/released project state requires authoritative current "
                "evidence for every mandatory criterion: "
                f"{sorted(set(invalid))}"
            )

    def revision_snapshot(self) -> dict[str, Any]:
        """Return the non-circular core snapshot hashed by revision entries."""

        snapshot: dict[str, Any] = {
            "hash_scope": REVISION_SNAPSHOT_HASH_SCOPE,
            "id": self.id,
            "contract_id": self.contract_id,
            "contract_version": self.contract_version,
            "spec": self.spec.model_dump(mode="json", exclude_none=False),
            "graph": self.graph.model_dump(mode="json", exclude_none=False),
        }
        if self.engineering_program is not None:
            snapshot["engineering_program"] = self.engineering_program.model_dump(
                mode="json",
                exclude_none=False,
            )
        return snapshot

    def calculate_revision_snapshot_hash(self) -> str:
        return content_sha256(self.revision_snapshot())

    def _validate_revision_history(self) -> None:
        if not self.revision_history:
            # Legacy documents predate durable revision entries.
            return
        revision_ids = [entry.revision_id for entry in self.revision_history]
        if len(revision_ids) != len(set(revision_ids)):
            raise ValueError("revision history contains duplicate revision identities")
        for index, entry in enumerate(self.revision_history):
            if entry.snapshot is not None:
                snapshot = entry.snapshot
                spec = snapshot.get("spec")
                graph = snapshot.get("graph")
                program = snapshot.get("engineering_program")
                snapshot_contract_version = snapshot.get("contract_version")
                if (
                    snapshot.get("id") != self.id
                    or snapshot.get("contract_id") != self.contract_id
                    or not isinstance(snapshot_contract_version, str)
                    or snapshot_contract_version.split(".", 1)[0]
                    != self.contract_version.split(".", 1)[0]
                    or not isinstance(spec, dict)
                    or spec.get("project_id") != self.spec.project_id
                    or not isinstance(graph, dict)
                    or graph.get("project_id") != self.spec.project_id
                    or (
                        program is not None
                        and (
                            not isinstance(program, dict)
                            or program.get("project_id") != self.spec.project_id
                        )
                    )
                ):
                    raise ValueError(
                        f"{entry.revision_id} revision snapshot project identity is stale"
                    )
            if index == 0:
                if entry.parent_revision_id in set(revision_ids):
                    raise ValueError(
                        f"{entry.revision_id} does not have unique linear ancestry"
                    )
                if (
                    entry.parent_branch_id is not None
                    and entry.parent_revision_id is None
                ):
                    raise ValueError(
                        f"{entry.revision_id} cannot name a parent branch without "
                        "a parent revision"
                    )
                if entry.parent_branch_id == entry.branch_id:
                    raise ValueError(
                        f"{entry.revision_id} has a spurious parent branch"
                    )
                continue
            parent = self.revision_history[index - 1]
            if entry.parent_revision_id != parent.revision_id:
                raise ValueError(
                    f"{entry.revision_id} does not have unique linear ancestry"
                )
            if entry.snapshot is not None and parent.snapshot is not None:
                program = entry.snapshot.get("engineering_program")
                parent_program = parent.snapshot.get("engineering_program")
                if isinstance(program, dict):
                    expected_program_parent = (
                        parent_program.get("revision_id")
                        if isinstance(parent_program, dict)
                        else None
                    )
                    if (
                        program.get("parent_revision_id")
                        != expected_program_parent
                    ):
                        raise ValueError(
                            f"{entry.revision_id} program does not descend from "
                            "the retained parent program"
                        )
            if entry.branch_id == parent.branch_id:
                if entry.parent_branch_id is not None:
                    raise ValueError(
                        f"{entry.revision_id} has a spurious parent branch"
                    )
            elif entry.parent_branch_id != parent.branch_id:
                raise ValueError(
                    f"{entry.revision_id} branch transition does not name its "
                    "exact parent branch"
                )
        latest = self.revision_history[-1]
        if latest.revision_id != self.spec.revision_id:
            raise ValueError("latest revision entry does not identify the committed state")
        if latest.branch_id != self.spec.branch_id:
            raise ValueError("latest revision branch does not match the committed state")
        if latest.snapshot is not None and latest.snapshot != self.revision_snapshot():
            raise ValueError(
                "latest revision entry snapshot/state_hash does not match committed state"
            )

    def _validate_global_ids(self) -> None:
        groups: tuple[Iterable[object], ...] = (
            self.spec.requirements,
            self.spec.preferences,
            self.spec.assumptions,
            self.spec.conflicts,
            self.spec.unresolved_questions,
            self.spec.parameters,
            self.spec.frames,
            self.spec.interfaces,
            self.spec.joints,
            self.spec.materials_and_processes,
            self.spec.load_cases,
            self.spec.failure_modes,
            self.spec.purchased_components,
            self.spec.sources,
            self.spec.source_facts,
            self.spec.image_observations,
            self.spec.tasks,
            self.spec.repair_attempts,
            self.spec.verification_criteria,
            self.spec.evidence,
            self.spec.alternatives,
            self.spec.decisions,
            self.spec.artifacts,
            self.graph.nodes,
            self.graph.edges,
            self.graph.workflow,
            self.graph.invalidations,
        )
        identifiers = [record.id for group in groups for record in group if hasattr(record, "id")]
        if self.engineering_program is not None:
            identifiers.extend(self.engineering_program.owned_ids())
        if len(identifiers) != len(set(identifiers)):
            duplicates = sorted(
                identifier for identifier in set(identifiers) if identifiers.count(identifier) > 1
            )
            raise ValueError(f"UniversalProjectState IDs must be globally unique: {duplicates}")

    def _validate_bindings(self) -> None:
        """Reject dangling engineering and evidence references across the contract."""

        graph_ids = {node.id for node in self.graph.nodes}
        requirement_ids = {record.id for record in self.spec.requirements}
        parameter_ids = {record.id for record in self.spec.parameters}
        assumption_ids = {record.id for record in self.spec.assumptions}
        task_ids = {record.id for record in self.spec.tasks}
        criterion_ids = {record.id for record in self.spec.verification_criteria}
        artifact_ids = {record.id for record in self.spec.artifacts}
        evidence_ids = {record.id for record in self.spec.evidence}
        frame_ids = {record.id for record in self.spec.frames}
        interface_ids = {record.id for record in self.spec.interfaces}
        material_ids = {record.id for record in self.spec.materials_and_processes}
        source_ids = {record.id for record in self.spec.sources}
        source_fact_ids = {record.id for record in self.spec.source_facts}
        alternative_ids = {record.id for record in self.spec.alternatives}
        conflict_ids = {
            record.id
            for record in [*self.spec.conflicts, *self.spec.unresolved_questions]
        }
        graph_invalidation_ids = {
            record.id for record in self.graph.invalidations
        }
        environment_ids = {
            value
            for record in self.spec.environments
            if isinstance(record, dict)
            for value in [record.get("id")]
            if isinstance(value, str)
        }
        program_configuration_ids = (
            {configuration.id for configuration in self.engineering_program.configurations}
            if self.engineering_program is not None
            else set()
        )
        known_record_ids = {
            *requirement_ids,
            *parameter_ids,
            *assumption_ids,
            *task_ids,
            *criterion_ids,
            *artifact_ids,
            *evidence_ids,
            *frame_ids,
            *interface_ids,
            *source_ids,
            *source_fact_ids,
            *alternative_ids,
            *(record.id for record in self.spec.joints),
            *(record.id for record in self.spec.materials_and_processes),
            *(record.id for record in self.spec.load_cases),
            *(record.id for record in self.spec.failure_modes),
            *(record.id for record in self.spec.purchased_components),
            *(record.id for record in self.spec.preferences),
            *(record.id for record in self.spec.conflicts),
            *(record.id for record in self.spec.unresolved_questions),
            *(record.id for record in self.spec.image_observations),
            *(record.id for record in self.spec.repair_attempts),
            *(record.id for record in self.spec.decisions),
            *environment_ids,
        }

        def require_known(
            values: Iterable[str],
            known: set[str],
            *,
            owner: str,
            field: str,
        ) -> None:
            unknown = set(values) - known
            if unknown:
                raise ValueError(f"{owner} has unknown {field}: {sorted(unknown)}")

        for node in self.graph.nodes:
            require_known(
                node.record_references,
                known_record_ids,
                owner=node.id,
                field="record references",
            )
            require_known(
                node.invalidated_by,
                graph_invalidation_ids,
                owner=node.id,
                field="invalidations",
            )
        for stage in self.graph.workflow:
            if stage.graph_revision_id != self.graph.revision_id:
                raise ValueError(f"{stage.id} has a stale graph revision")
            require_known(
                [*stage.input_node_ids, *stage.output_node_ids],
                graph_ids,
                owner=stage.id,
                field="graph nodes",
            )
            require_known(
                stage.task_ids,
                task_ids,
                owner=stage.id,
                field="tasks",
            )
            require_known(
                stage.invalidated_by,
                graph_invalidation_ids,
                owner=stage.id,
                field="invalidations",
            )
        for requirement in self.spec.requirements:
            require_known(
                requirement.quantity_references,
                parameter_ids,
                owner=requirement.id,
                field="quantity references",
            )
            require_known(
                requirement.allocation_targets,
                graph_ids,
                owner=requirement.id,
                field="allocation targets",
            )
            require_known(
                requirement.evidence_ids,
                evidence_ids,
                owner=requirement.id,
                field="evidence",
            )
            require_known(
                requirement.conflict_ids,
                conflict_ids,
                owner=requirement.id,
                field="conflicts",
            )
        for preference in self.spec.preferences:
            require_known(
                preference.alternative_ids,
                alternative_ids,
                owner=preference.id,
                field="alternatives",
            )
        for assumption in self.spec.assumptions:
            require_known(
                assumption.affected_node_ids,
                graph_ids,
                owner=assumption.id,
                field="graph nodes",
            )
            if assumption.replacement_fact_id is not None:
                require_known(
                    [assumption.replacement_fact_id],
                    known_record_ids,
                    owner=assumption.id,
                    field="replacement facts",
                )
        for conflict in [*self.spec.conflicts, *self.spec.unresolved_questions]:
            require_known(
                conflict.blocked_node_ids,
                graph_ids,
                owner=conflict.id,
                field="blocked graph nodes",
            )
            require_known(
                conflict.fact_ids,
                known_record_ids,
                owner=conflict.id,
                field="facts",
            )
        for task in self.spec.tasks:
            if task.graph_revision_id != self.graph.revision_id:
                raise ValueError(f"{task.id} has a stale graph revision")
            require_known(
                [*task.input_node_ids, *task.output_node_ids, *task.target_node_ids],
                graph_ids,
                owner=task.id,
                field="graph nodes",
            )
            require_known(
                task.assumption_ids,
                assumption_ids,
                owner=task.id,
                field="assumptions",
            )
            require_known(
                task.evidence_ids,
                evidence_ids,
                owner=task.id,
                field="evidence",
            )
            require_known(
                task.invalidated_by,
                graph_invalidation_ids,
                owner=task.id,
                field="invalidations",
            )
            if isinstance(task, GeometryTaskRecord):
                require_known(
                    task.parameter_ids,
                    parameter_ids,
                    owner=task.id,
                    field="parameters",
                )
                require_known(
                    task.frame_ids,
                    frame_ids,
                    owner=task.id,
                    field="frames",
                )
                require_known(
                    task.datum_ids,
                    graph_ids | frame_ids,
                    owner=task.id,
                    field="datums",
                )
                require_known(
                    task.interface_ids,
                    interface_ids,
                    owner=task.id,
                    field="interfaces",
                )
                if task.material_process_id is not None:
                    require_known(
                        [task.material_process_id],
                        material_ids,
                        owner=task.id,
                        field="material/process records",
                    )
                require_known(
                    task.inspection_criterion_ids,
                    criterion_ids,
                    owner=task.id,
                    field="verification criteria",
                )
        for criterion in self.spec.verification_criteria:
            require_known(
                [criterion.requirement_id],
                requirement_ids,
                owner=criterion.id,
                field="requirements",
            )
            require_known(
                [criterion.verification_task_id],
                task_ids,
                owner=criterion.id,
                field="verification tasks",
            )
            require_known(
                [*criterion.allocated_node_ids, *criterion.invalidating_node_ids],
                graph_ids,
                owner=criterion.id,
                field="graph nodes",
            )
            require_known(
                criterion.evidence_ids,
                evidence_ids,
                owner=criterion.id,
                field="evidence",
            )
        for artifact in self.spec.artifacts:
            require_known(
                artifact.graph_node_ids,
                graph_ids,
                owner=artifact.id,
                field="graph nodes",
            )
            require_known(
                artifact.evidence_ids,
                evidence_ids,
                owner=artifact.id,
                field="evidence",
            )
        for evidence in self.spec.evidence:
            require_known(
                evidence.requirement_ids,
                requirement_ids,
                owner=evidence.id,
                field="requirements",
            )
            require_known(
                evidence.artifact_ids,
                artifact_ids,
                owner=evidence.id,
                field="artifacts",
            )
            if program_configuration_ids:
                require_known(
                    evidence.configuration_ids,
                    program_configuration_ids,
                    owner=evidence.id,
                    field="configurations",
                )
        for frame in self.spec.frames:
            require_known(
                frame.datum_feature_ids,
                graph_ids,
                owner=frame.id,
                field="datum features",
            )
            if frame.parent_frame_id is not None:
                require_known(
                    [frame.parent_frame_id],
                    frame_ids,
                    owner=frame.id,
                    field="parent frames",
                )
        for interface in self.spec.interfaces:
            require_known(
                [interface.owner_node_id, *interface.connected_node_ids],
                graph_ids,
                owner=interface.id,
                field="graph nodes",
            )
            require_known(
                [interface.frame_id],
                frame_ids,
                owner=interface.id,
                field="frames",
            )
            require_known(
                interface.verification_criterion_ids,
                criterion_ids,
                owner=interface.id,
                field="verification criteria",
            )
        for joint in self.spec.joints:
            require_known(
                [joint.parent_frame_id, joint.child_frame_id],
                frame_ids,
                owner=joint.id,
                field="frames",
            )
        for material in self.spec.materials_and_processes:
            require_known(
                material.scope_node_ids,
                graph_ids,
                owner=material.id,
                field="graph nodes",
            )
            require_known(
                material.property_source_ids,
                source_ids,
                owner=material.id,
                field="property sources",
            )
        for load_case in self.spec.load_cases:
            require_known(
                load_case.target_node_ids,
                graph_ids,
                owner=load_case.id,
                field="graph nodes",
            )
            require_known(
                [load_case.frame_id],
                frame_ids,
                owner=load_case.id,
                field="frames",
            )
            require_known(
                load_case.environment_ids,
                environment_ids,
                owner=load_case.id,
                field="environments",
            )
        for failure_mode in self.spec.failure_modes:
            require_known(
                failure_mode.affected_node_ids,
                graph_ids,
                owner=failure_mode.id,
                field="graph nodes",
            )
            if failure_mode.verification_task_id is not None:
                require_known(
                    [failure_mode.verification_task_id],
                    task_ids,
                    owner=failure_mode.id,
                    field="verification tasks",
                )
        for component in self.spec.purchased_components:
            require_known(
                [component.graph_node_id],
                graph_ids,
                owner=component.id,
                field="graph nodes",
            )
            require_known(
                component.interface_ids,
                interface_ids,
                owner=component.id,
                field="interfaces",
            )
            require_known(
                component.sourced_fact_ids,
                source_fact_ids,
                owner=component.id,
                field="sourced facts",
            )
            for source_id in (
                component.official_source_id,
                component.datasheet_source_id,
                component.drawing_source_id,
            ):
                if source_id is not None:
                    require_known(
                        [source_id],
                        source_ids,
                        owner=component.id,
                        field="sources",
                    )
            if component.cad_artifact_id is not None:
                require_known(
                    [component.cad_artifact_id],
                    artifact_ids,
                    owner=component.id,
                    field="artifacts",
                )
        for source_fact in self.spec.source_facts:
            require_known(
                [source_fact.source_id],
                source_ids,
                owner=source_fact.id,
                field="sources",
            )
        for source in self.spec.sources:
            require_known(
                source.referencing_fact_ids,
                source_fact_ids,
                owner=source.id,
                field="referencing facts",
            )
        for repair in self.spec.repair_attempts:
            require_known(
                [repair.geometry_task_id],
                task_ids,
                owner=repair.id,
                field="geometry tasks",
            )
            require_known(
                repair.failure_evidence_ids,
                evidence_ids,
                owner=repair.id,
                field="failure evidence",
            )
            require_known(
                [repair.prior_artifact_id],
                artifact_ids,
                owner=repair.id,
                field="prior artifacts",
            )
            if repair.new_artifact_id is not None:
                require_known(
                    [repair.new_artifact_id],
                    artifact_ids,
                    owner=repair.id,
                    field="new artifacts",
                )
        for alternative in self.spec.alternatives:
            require_known(
                alternative.criteria,
                criterion_ids,
                owner=alternative.id,
                field="criteria",
            )
        for decision in self.spec.decisions:
            selected = (
                [decision.selected_alternative_id]
                if decision.selected_alternative_id is not None
                else []
            )
            require_known(
                [*selected, *decision.rejected_alternative_ids],
                alternative_ids,
                owner=decision.id,
                field="alternatives",
            )
            require_known(
                decision.evidence_ids,
                evidence_ids,
                owner=decision.id,
                field="evidence",
            )
        if self.engineering_program is not None:
            self._validate_program_bindings(
                require_known=require_known,
                graph_ids=graph_ids,
                requirement_ids=requirement_ids,
                parameter_ids=parameter_ids,
                assumption_ids=assumption_ids,
                task_ids=task_ids,
                criterion_ids=criterion_ids,
                artifact_ids=artifact_ids,
                evidence_ids=evidence_ids,
                interface_ids=interface_ids,
                known_record_ids=known_record_ids,
            )

    def _validate_program_bindings(
        self,
        *,
        require_known: Any,
        graph_ids: set[str],
        requirement_ids: set[str],
        parameter_ids: set[str],
        assumption_ids: set[str],
        task_ids: set[str],
        criterion_ids: set[str],
        artifact_ids: set[str],
        evidence_ids: set[str],
        interface_ids: set[str],
        known_record_ids: set[str],
    ) -> None:
        program = self.engineering_program
        if program is None:
            return
        edge_ids = {edge.id for edge in self.graph.edges}
        program_ids = set(program.owned_ids())
        competency_ids = {record.id for record in DEFAULT_COMPETENCY_TAXONOMY.competencies}
        configuration_ids = {configuration.id for configuration in program.configurations}
        claim_ids = {claim.id for claim in program.claim_evidence_graph.claims}
        binding_ids = {binding.id for binding in program.claim_evidence_graph.evidence_bindings}
        authority_ids = {authority.id for authority in program.authority_records}
        risk_ids = {risk.id for risk in program.risks}
        work_package_ids = {package.id for package in program.work_packages}
        all_known = {
            *graph_ids,
            *edge_ids,
            *known_record_ids,
            *program_ids,
            *competency_ids,
        }

        require_known(
            program.need.source_requirement_ids,
            requirement_ids,
            owner=program.need.id,
            field="source requirements",
        )
        require_known(
            program.concept_of_operations.assumption_ids,
            assumption_ids,
            owner=program.concept_of_operations.id,
            field="assumptions",
        )
        require_known(
            program.system_boundary.inside_node_ids,
            graph_ids,
            owner=program.system_boundary.id,
            field="inside graph nodes",
        )
        require_known(
            program.system_boundary.interface_ids,
            interface_ids,
            owner=program.system_boundary.id,
            field="interfaces",
        )
        for checkpoint in program.lifecycle_checkpoints:
            require_known(
                checkpoint.required_evidence_ids,
                evidence_ids,
                owner=checkpoint.id,
                field="evidence",
            )
            require_known(
                checkpoint.authority_record_ids,
                authority_ids,
                owner=checkpoint.id,
                field="authority",
            )
        for configuration in program.configurations:
            require_known(
                configuration.node_ids,
                graph_ids,
                owner=configuration.id,
                field="graph nodes",
            )
            require_known(
                configuration.parameter_ids,
                parameter_ids,
                owner=configuration.id,
                field="parameters",
            )
        for risk in program.risks:
            require_known(
                risk.mitigation_ids,
                all_known,
                owner=risk.id,
                field="mitigations",
            )
            require_known(
                risk.dependency_ids,
                all_known,
                owner=risk.id,
                field="dependencies",
            )
        for decision in program.decisions:
            require_known(
                decision.authority_record_ids,
                authority_ids,
                owner=decision.id,
                field="authority",
            )
            require_known(
                decision.evidence_ids,
                evidence_ids,
                owner=decision.id,
                field="evidence",
            )
            require_known(
                decision.dependency_ids,
                all_known,
                owner=decision.id,
                field="dependencies",
            )
        for package in program.work_packages:
            require_known(
                package.task_ids,
                task_ids,
                owner=package.id,
                field="tasks",
            )
            require_known(
                package.dependency_work_package_ids,
                work_package_ids,
                owner=package.id,
                field="work packages",
            )
            require_known(
                package.required_competency_ids,
                competency_ids,
                owner=package.id,
                field="competencies",
            )
            require_known(
                package.risk_ids,
                risk_ids,
                owner=package.id,
                field="risks",
            )
        for authority in program.authority_records:
            require_known(
                authority.evidence_ids,
                evidence_ids,
                owner=authority.id,
                field="evidence",
            )
        for link in program.dependency_links:
            require_known(
                [link.source_id, link.target_id],
                all_known,
                owner=link.id,
                field="dependency endpoints",
            )
        require_known(
            program.requirement_graph.requirement_ids,
            requirement_ids,
            owner=program.requirement_graph.id,
            field="requirements",
        )
        require_known(
            program.requirement_graph.requirement_node_ids,
            graph_ids,
            owner=program.requirement_graph.id,
            field="requirement nodes",
        )
        require_known(
            program.analysis_graph.task_ids,
            task_ids,
            owner=program.analysis_graph.id,
            field="tasks",
        )
        require_known(
            program.analysis_graph.task_node_ids,
            graph_ids,
            owner=program.analysis_graph.id,
            field="task nodes",
        )
        require_known(
            program.analysis_graph.claim_ids,
            claim_ids,
            owner=program.analysis_graph.id,
            field="claims",
        )
        require_known(
            program.product_definition_graph.node_ids,
            graph_ids,
            owner=program.product_definition_graph.id,
            field="graph nodes",
        )
        require_known(
            program.product_definition_graph.edge_ids,
            edge_ids,
            owner=program.product_definition_graph.id,
            field="graph edges",
        )
        require_known(
            program.product_definition_graph.interface_ids,
            interface_ids,
            owner=program.product_definition_graph.id,
            field="interfaces",
        )
        require_known(
            program.product_definition_graph.parameter_ids,
            parameter_ids,
            owner=program.product_definition_graph.id,
            field="parameters",
        )
        require_known(
            program.product_definition_graph.artifact_ids,
            artifact_ids,
            owner=program.product_definition_graph.id,
            field="artifacts",
        )
        require_known(
            program.product_definition_graph.configuration_ids,
            configuration_ids,
            owner=program.product_definition_graph.id,
            field="configurations",
        )
        evidence_by_id = {evidence.id: evidence for evidence in self.spec.evidence}
        binding_by_id = {
            binding.id: binding for binding in program.claim_evidence_graph.evidence_bindings
        }
        for requirement in program.competency_graph.requirements:
            require_known(
                [requirement.task_id],
                task_ids,
                owner=requirement.id,
                field="tasks",
            )
            require_known(
                [requirement.competency_id],
                competency_ids,
                owner=requirement.id,
                field="competencies",
            )
        for assessment in program.competency_graph.assessments:
            require_known(
                [assessment.competency_id],
                competency_ids,
                owner=assessment.id,
                field="competencies",
            )
            require_known(
                assessment.evidence_ids,
                evidence_ids,
                owner=assessment.id,
                field="evidence",
            )
        for binding in program.claim_evidence_graph.evidence_bindings:
            require_known(
                [binding.evidence_id],
                evidence_ids,
                owner=binding.id,
                field="evidence",
            )
            evidence = evidence_by_id[binding.evidence_id]
            if binding.current and not self.evidence_is_current(evidence):
                raise ValueError(f"{binding.id} current binding refers to stale evidence")
        for claim in program.claim_evidence_graph.claims:
            require_known(
                claim.requirement_ids,
                requirement_ids,
                owner=claim.id,
                field="requirements",
            )
            require_known(
                claim.task_ids,
                task_ids,
                owner=claim.id,
                field="tasks",
            )
            require_known(
                claim.evidence_binding_ids,
                binding_ids,
                owner=claim.id,
                field="evidence bindings",
            )
            if claim.status == "passed":
                for binding_id in claim.evidence_binding_ids:
                    evidence = evidence_by_id[binding_by_id[binding_id].evidence_id]
                    if not self.evidence_is_current(evidence):
                        raise ValueError(f"{claim.id} passed claim requires current evidence")
        for release in program.release_boundaries:
            require_known(
                release.configuration_ids,
                configuration_ids,
                owner=release.id,
                field="configurations",
            )
            require_known(
                release.mandatory_requirement_ids,
                requirement_ids,
                owner=release.id,
                field="mandatory requirements",
            )
            require_known(
                release.claim_ids,
                claim_ids,
                owner=release.id,
                field="claims",
            )
            require_known(
                release.authority_record_ids,
                authority_ids,
                owner=release.id,
                field="authority",
            )
            if release.kind == "final_release" and release.status == "released":
                mandatory = {
                    requirement.id
                    for requirement in self.spec.requirements
                    if requirement.mandatory
                }
                if set(release.mandatory_requirement_ids) != mandatory:
                    raise ValueError(
                        f"{release.id} final release must include every mandatory requirement"
                    )
                if self.spec.release_state != ReleaseState.RELEASED:
                    raise ValueError(
                        f"{release.id} cannot release before the design spec is released"
                    )
                if any(
                    not self._requirement_has_current_evidence(requirement_id)
                    for requirement_id in mandatory
                ):
                    raise ValueError(
                        f"{release.id} final release requires fresh mandatory requirements"
                    )
        for entry in program.notebook.entries:
            require_known(
                entry.dependency_ids,
                all_known,
                owner=entry.id,
                field="dependencies",
            )
            require_known(
                entry.record_references,
                all_known,
                owner=entry.id,
                field="record references",
            )
            require_known(
                entry.evidence_ids,
                evidence_ids,
                owner=entry.id,
                field="evidence",
            )

    def _requirement_has_current_evidence(self, requirement_id: str) -> bool:
        requirement = next(
            record for record in self.spec.requirements if record.id == requirement_id
        )
        evidence_by_id = {record.id: record for record in self.spec.evidence}
        return bool(requirement.evidence_ids) and all(
            (evidence := evidence_by_id.get(evidence_id)) is not None
            and requirement_id in evidence.requirement_ids
            and self.evidence_is_current(evidence)
            for evidence_id in requirement.evidence_ids
        )

    def evidence_is_current(
        self,
        evidence: UniversalEvidenceRecord | str,
    ) -> bool:
        """Evaluate evidence against authoritative project-derived context.

        The evidence producer may propose fingerprints, but only this method
        derives the expected dependency, configuration, and applicability
        fingerprints from the committed target state.
        """

        evidence_by_id = {record.id: record for record in self.spec.evidence}
        if isinstance(evidence, str):
            evidence = evidence_by_id.get(evidence)
            if evidence is None:
                return False
        elif evidence_by_id.get(evidence.id) != evidence:
            return False
        if evidence.is_current_for(self.spec.revision_id):
            return True
        if (
            evidence.carried_forward_from_revision_id
            not in {
                entry.revision_id
                for entry in self.revision_history
                if entry.snapshot is not None
                if entry.revision_id != self.spec.revision_id
            }
        ):
            return False
        target = self._derive_evidence_applicability_target(
            spec=self.spec,
            graph=self.graph,
            engineering_program=self.engineering_program,
            evidence=evidence,
        )
        return target is not None and evidence.is_current_for(
            self.spec.revision_id,
            branch_id=self.spec.branch_id,
            dependency_fingerprint=target.dependency_fingerprint,
            configuration_fingerprint=target.configuration_fingerprint,
            applicability_fingerprint=target.applicability_fingerprint,
        )

    @staticmethod
    def _derive_evidence_applicability_target(
        *,
        spec: UniversalDesignSpec,
        graph: DesignGraph,
        engineering_program: EngineeringProgram | None,
        evidence: UniversalEvidenceRecord,
    ) -> EvidenceApplicabilityTarget | None:
        requirements_by_id = {record.id: record for record in spec.requirements}
        artifacts_by_id = {record.id: record for record in spec.artifacts}
        parameters_by_id = {record.id: record for record in spec.parameters}
        graph_nodes_by_id = {record.id: record for record in graph.nodes}

        if (
            set(evidence.requirement_ids) - requirements_by_id.keys()
            or set(evidence.artifact_ids) - artifacts_by_id.keys()
        ):
            return None
        requirements = [
            requirements_by_id[record_id] for record_id in sorted(set(evidence.requirement_ids))
        ]
        dependency_parameter_ids = {
            parameter_id
            for requirement in requirements
            for parameter_id in requirement.quantity_references
        }
        if dependency_parameter_ids - parameters_by_id.keys():
            return None
        artifacts = [artifacts_by_id[record_id] for record_id in sorted(set(evidence.artifact_ids))]
        dependency_fingerprint = content_sha256(
            {
                "requirements": [
                    requirement.model_dump(mode="json", exclude={"evidence_ids"})
                    for requirement in requirements
                ],
                "parameters": [
                    parameters_by_id[parameter_id].model_dump(mode="json")
                    for parameter_id in sorted(dependency_parameter_ids)
                ],
                "artifacts": [
                    artifact.model_dump(mode="json", exclude={"evidence_ids"})
                    for artifact in artifacts
                ],
                "input_hashes": sorted(evidence.input_hashes),
            }
        )

        configuration_records: list[dict[str, Any]] = []
        configuration_parameter_ids: set[str] = set()
        configuration_node_ids: set[str] = set()
        if evidence.configuration_ids:
            if engineering_program is None:
                return None
            configurations_by_id = {
                record.id: record for record in engineering_program.configurations
            }
            if set(evidence.configuration_ids) - configurations_by_id.keys():
                return None
            for configuration_id in sorted(set(evidence.configuration_ids)):
                configuration = configurations_by_id[configuration_id]
                configuration_records.append(
                    configuration.model_dump(mode="json", exclude={"fingerprint"})
                )
                configuration_parameter_ids.update(configuration.parameter_ids)
                configuration_node_ids.update(configuration.node_ids)
        if (
            configuration_parameter_ids - parameters_by_id.keys()
            or configuration_node_ids - graph_nodes_by_id.keys()
        ):
            return None
        configuration_fingerprint = content_sha256(
            {
                "configurations": configuration_records,
                "parameters": [
                    parameters_by_id[parameter_id].model_dump(mode="json")
                    for parameter_id in sorted(configuration_parameter_ids)
                ],
                "graph_nodes": [
                    graph_nodes_by_id[node_id].model_dump(
                        mode="json",
                        exclude={
                            "revision_id",
                            "state",
                            "release_state",
                            "stale",
                            "invalidated_by",
                        },
                    )
                    for node_id in sorted(configuration_node_ids)
                ],
            }
        )
        applicability_fingerprint = content_sha256(
            {
                "evidence_type": evidence.evidence_type,
                "tool_id": evidence.tool_id,
                "tool_version": evidence.tool_version,
                "units": evidence.units,
                "method": evidence.method,
            }
        )
        return EvidenceApplicabilityTarget(
            target_revision_id=spec.revision_id,
            target_branch_id=spec.branch_id,
            dependency_fingerprint=dependency_fingerprint,
            configuration_fingerprint=configuration_fingerprint,
            applicability_fingerprint=applicability_fingerprint,
        )

    def depends_on(self) -> list[str]:
        return []

    def calculate_state_hash(self) -> str:
        payload = self.model_dump(mode="json", exclude={"state_hash"})
        return content_sha256(payload)

    @classmethod
    def seal(
        cls,
        *,
        id: str,
        spec: UniversalDesignSpec,
        graph: DesignGraph,
        engineering_program: EngineeringProgram | None = None,
        revision_history: list[RevisionEntry] | None = None,
        revision_actor: str | None = None,
        revision_reason: str | None = None,
        revision_created_at: str | None = None,
        revision_parent_branch_id: str | None = None,
    ) -> UniversalProjectState:
        sealed_spec = spec.model_copy(update={"graph_hash": graph.canonical_hash()})
        history = list(revision_history or ())
        if (
            engineering_program is None
            and history
            and history[-1].snapshot is not None
            and "engineering_program" in history[-1].snapshot
        ):
            engineering_program = EngineeringProgram.model_validate(
                history[-1].snapshot["engineering_program"]
            )
        provisional = cls.model_construct(
            id=id,
            type="universal_project_state",
            schema_version=CURRENT_SCHEMA_VERSION,
            contract_id=UNIVERSAL_CONTRACT_ID,
            contract_version=UNIVERSAL_CONTRACT_VERSION,
            spec=sealed_spec,
            graph=graph,
            engineering_program=engineering_program,
            revision_history=history,
            state_hash="0" * 64,
        )
        snapshot = provisional.revision_snapshot()
        snapshot_hash = content_sha256(snapshot)
        if history and history[-1].revision_id == sealed_spec.revision_id:
            latest = history[-1]
            if latest.snapshot != snapshot or latest.state_hash != snapshot_hash:
                # ``seal`` remains a low-level compatibility constructor for
                # existing runtimes.  Authoritative state transitions use
                # ``commit_revision`` below, which forbids same-revision edits.
                history[-1] = RevisionEntry(
                    revision_id=latest.revision_id,
                    parent_revision_id=latest.parent_revision_id,
                    branch_id=latest.branch_id,
                    parent_branch_id=latest.parent_branch_id,
                    created_at=latest.created_at,
                    actor=latest.actor,
                    reason=latest.reason,
                    state_hash=snapshot_hash,
                    hash_scope=REVISION_SNAPSHOT_HASH_SCOPE,
                    snapshot=snapshot,
                    **(latest.model_extra or {}),
                )
        elif not history or history[-1].revision_id != sealed_spec.revision_id:
            retained_parent_branch_id = (
                history[-1].branch_id if history else revision_parent_branch_id
            )
            if (
                history
                and revision_parent_branch_id is not None
                and revision_parent_branch_id != history[-1].branch_id
            ):
                raise ValueError(
                    "new revision parent branch conflicts with retained history"
                )
            if (
                retained_parent_branch_id is not None
                and sealed_spec.parent_revision_id is None
            ):
                raise ValueError(
                    "initial revision cannot declare a parent branch"
                )
            history.append(
                RevisionEntry(
                    revision_id=sealed_spec.revision_id,
                    parent_revision_id=sealed_spec.parent_revision_id,
                    branch_id=sealed_spec.branch_id,
                    parent_branch_id=(
                        retained_parent_branch_id
                        if retained_parent_branch_id is not None
                        and retained_parent_branch_id != sealed_spec.branch_id
                        else None
                    ),
                    created_at=revision_created_at or sealed_spec.updated_at,
                    actor=revision_actor or sealed_spec.creating_actor,
                    reason=revision_reason or "initial materialization",
                    state_hash=snapshot_hash,
                    hash_scope=REVISION_SNAPSHOT_HASH_SCOPE,
                    snapshot=snapshot,
                )
            )
        provisional = provisional.model_copy(update={"revision_history": history})
        state_hash = provisional.calculate_state_hash()
        return cls(
            id=id,
            spec=sealed_spec,
            graph=graph,
            engineering_program=engineering_program,
            revision_history=history,
            state_hash=state_hash,
        )

    def commit_revision(
        self,
        *,
        spec: UniversalDesignSpec,
        graph: DesignGraph,
        engineering_program: EngineeringProgram | None,
        actor: str,
        reason: str,
        created_at: str,
    ) -> UniversalProjectState:
        """Commit one authoritative immutable revision transition."""

        new_revision_id = spec.revision_id
        if new_revision_id == self.spec.revision_id:
            candidate_graph = graph.model_copy(update={"revision_id": self.graph.revision_id})
            candidate_spec = spec.model_copy(
                update={
                    "revision_id": self.spec.revision_id,
                    "graph_hash": candidate_graph.canonical_hash(),
                }
            )
            if (
                candidate_spec != self.spec
                or candidate_graph != self.graph
                or engineering_program != self.engineering_program
            ):
                raise ValueError("authoritative content cannot change under the same revision")
            return self
        if spec.parent_revision_id != self.spec.revision_id:
            raise ValueError("new spec revision must descend from the committed revision")
        if graph.parent_revision_id != self.graph.revision_id:
            raise ValueError("new graph revision must descend from the committed revision")
        if engineering_program is not None:
            if engineering_program.parent_revision_id != (
                self.engineering_program.revision_id
                if self.engineering_program is not None
                else None
            ):
                raise ValueError(
                    "new EngineeringProgram revision must descend from the committed revision"
                )
        return self.__class__.seal(
            id=self.id,
            spec=spec,
            graph=graph,
            engineering_program=engineering_program,
            revision_history=self.revision_history,
            revision_actor=actor,
            revision_reason=reason,
            revision_created_at=created_at,
            revision_parent_branch_id=self.spec.branch_id,
        )

    def revise_parameter(
        self,
        parameter_id: str,
        *,
        canonical_value: float,
        original_value_text: str,
        original_units: str,
        canonical_units: str,
        new_revision_id: str,
        actor: str,
        reason: str,
        created_at: str,
    ) -> UniversalProjectState:
        parameters: list[ParameterRecord] = []
        found = False
        for parameter in self.spec.parameters:
            if parameter.id != parameter_id:
                parameters.append(parameter)
                continue
            found = True
            parameters.append(
                parameter.model_copy(
                    update={
                        "canonical_value": canonical_value,
                        "nominal": canonical_value,
                        "original_value_text": original_value_text,
                        "original_units": original_units,
                        "canonical_units": canonical_units,
                        "revision_state": "revised",
                    }
                )
            )
        if not found:
            raise KeyError(f"unknown parameter {parameter_id}")
        parameter_nodes = [
            node.id for node in self.graph.nodes if parameter_id in node.record_references
        ]
        if not parameter_nodes:
            raise ValueError(f"parameter {parameter_id} is not allocated to a graph node")
        graph = self.graph.invalidate(
            parameter_nodes,
            new_revision_id=new_revision_id,
            reason=reason,
            created_at=created_at,
        )
        affected = set(graph.invalidations[-1].affected_node_ids)
        affected.update(parameter_nodes)
        invalidation_id = graph.invalidations[-1].id
        invalidated_task_ids: set[str] = set()
        tasks: list[EngineeringTaskRecord | GeometryTaskRecord] = []
        for task in self.spec.tasks:
            task_graph_node_ids = {
                node.id for node in graph.nodes if task.id in node.record_references
            }
            invalidated = bool(
                affected
                & (
                    set(task.target_node_ids + task.input_node_ids + task.output_node_ids)
                    | task_graph_node_ids
                )
            )
            if invalidated:
                invalidated_task_ids.add(task.id)
            tasks.append(
                task.model_copy(
                    update={
                        "graph_revision_id": new_revision_id,
                        "status": WorkState.PENDING if invalidated else task.status,
                        "result": (
                            VerificationResult.NOT_EVALUATED if invalidated else task.result
                        ),
                        "evidence_ids": [] if invalidated else task.evidence_ids,
                        "output_hashes": [] if invalidated else task.output_hashes,
                        "invalidated_by": (
                            [*task.invalidated_by, invalidation_id]
                            if invalidated
                            else task.invalidated_by
                        ),
                    }
                )
            )
        criteria: list[VerificationCriterionRecord] = []
        invalidated_requirement_ids: set[str] = set()
        for criterion in self.spec.verification_criteria:
            invalidated = criterion.verification_task_id in invalidated_task_ids or bool(
                affected & set(criterion.allocated_node_ids + criterion.invalidating_node_ids)
            )
            if invalidated:
                invalidated_requirement_ids.add(criterion.requirement_id)
            criteria.append(
                criterion.model_copy(
                    update={
                        "result": (
                            VerificationResult.NOT_EVALUATED if invalidated else criterion.result
                        ),
                        "evidence_ids": ([] if invalidated else criterion.evidence_ids),
                    }
                )
            )
        invalidated_evidence_ids = (
            {
                evidence_id
                for task in self.spec.tasks
                if task.id in invalidated_task_ids
                for evidence_id in task.evidence_ids
            }
            | {
                evidence_id
                for criterion in self.spec.verification_criteria
                if criterion.requirement_id in invalidated_requirement_ids
                for evidence_id in criterion.evidence_ids
            }
            | {
                evidence_id
                for requirement in self.spec.requirements
                if requirement.id in invalidated_requirement_ids
                for evidence_id in requirement.evidence_ids
            }
        )
        requirements = [
            requirement.model_copy(update={"evidence_ids": []})
            if requirement.id in invalidated_requirement_ids
            else requirement
            for requirement in self.spec.requirements
        ]
        artifacts = [
            artifact.model_copy(
                update={
                    "stale": True,
                    "release_state": ReleaseState.SUPERSEDED,
                }
            )
            if affected & set(artifact.graph_node_ids)
            else artifact
            for artifact in self.spec.artifacts
        ]
        invalidated_evidence_ids.update(
            evidence_id
            for artifact in self.spec.artifacts
            if affected & set(artifact.graph_node_ids)
            for evidence_id in artifact.evidence_ids
        )
        engineering_program = (
            self.engineering_program.invalidate(
                [
                    parameter_id,
                    *parameter_nodes,
                    *graph.invalidations[-1].affected_node_ids,
                ],
                new_revision_id=new_revision_id,
                reason=reason,
                created_at=created_at,
            )
            if self.engineering_program is not None
            else None
        )
        target_spec = self.spec.model_copy(
            update={
                "parent_revision_id": self.spec.revision_id,
                "revision_id": new_revision_id,
                "updated_at": created_at,
                "release_state": ReleaseState.PROPOSED,
                "parameters": parameters,
                "requirements": requirements,
                "tasks": tasks,
                "verification_criteria": criteria,
                "artifacts": artifacts,
            }
        )
        carry_targets: dict[str, EvidenceApplicabilityTarget] = {}
        for evidence in self.spec.evidence:
            if evidence.id in invalidated_evidence_ids:
                continue
            if not self.evidence_is_current(evidence):
                if evidence.result == VerificationResult.PASS and evidence.validity in {
                    "current",
                    "carried_forward",
                }:
                    invalidated_evidence_ids.add(evidence.id)
                continue
            source_target = self._derive_evidence_applicability_target(
                spec=self.spec,
                graph=self.graph,
                engineering_program=self.engineering_program,
                evidence=evidence,
            )
            target = self._derive_evidence_applicability_target(
                spec=target_spec,
                graph=graph,
                engineering_program=engineering_program,
                evidence=evidence,
            )
            if (
                source_target is None
                or target is None
                or source_target.target_branch_id != target.target_branch_id
                or source_target.dependency_fingerprint != target.dependency_fingerprint
                or source_target.configuration_fingerprint != target.configuration_fingerprint
                or source_target.applicability_fingerprint != target.applicability_fingerprint
            ):
                invalidated_evidence_ids.add(evidence.id)
            else:
                carry_targets[evidence.id] = target

        if invalidated_evidence_ids:
            tasks = [
                task.model_copy(
                    update={
                        "status": WorkState.PENDING,
                        "result": VerificationResult.NOT_EVALUATED,
                        "evidence_ids": [],
                        "output_hashes": [],
                        "invalidated_by": list(
                            dict.fromkeys([*task.invalidated_by, invalidation_id])
                        ),
                    }
                )
                if set(task.evidence_ids) & invalidated_evidence_ids
                else task
                for task in tasks
            ]
            invalidated_task_ids.update(
                task.id
                for task in self.spec.tasks
                if set(task.evidence_ids) & invalidated_evidence_ids
            )
            criteria = [
                criterion.model_copy(
                    update={
                        "result": VerificationResult.NOT_EVALUATED,
                        "evidence_ids": [],
                    }
                )
                if (
                    set(criterion.evidence_ids) & invalidated_evidence_ids
                    or criterion.verification_task_id in invalidated_task_ids
                )
                else criterion
                for criterion in criteria
            ]
            invalidated_requirement_ids.update(
                criterion.requirement_id
                for criterion in self.spec.verification_criteria
                if (
                    set(criterion.evidence_ids) & invalidated_evidence_ids
                    or criterion.verification_task_id in invalidated_task_ids
                )
            )
            requirements = [
                requirement.model_copy(update={"evidence_ids": []})
                if (
                    set(requirement.evidence_ids) & invalidated_evidence_ids
                    or requirement.id in invalidated_requirement_ids
                )
                else requirement
                for requirement in requirements
            ]
            artifacts = [
                artifact.model_copy(
                    update={
                        "evidence_ids": [
                            evidence_id
                            for evidence_id in artifact.evidence_ids
                            if evidence_id not in invalidated_evidence_ids
                        ]
                    }
                )
                if set(artifact.evidence_ids) & invalidated_evidence_ids
                else artifact
                for artifact in artifacts
            ]

        evidence_records: list[UniversalEvidenceRecord] = []
        for evidence in self.spec.evidence:
            target = carry_targets.get(evidence.id)
            if evidence.id in invalidated_evidence_ids:
                evidence_records.append(
                    evidence.model_copy(
                        update={
                            "validity": "stale",
                            "invalidated_by": list(
                                dict.fromkeys([*evidence.invalidated_by, invalidation_id])
                            ),
                        }
                    )
                )
            elif target is not None:
                evidence_records.append(
                    evidence.model_copy(
                        update={
                            "dependency_fingerprint": target.dependency_fingerprint,
                            "configuration_fingerprint": (target.configuration_fingerprint),
                            "applicability_fingerprint": (target.applicability_fingerprint),
                            "applicability_target": target,
                            "validity": "carried_forward",
                            "carried_forward_from_revision_id": (
                                evidence.carried_forward_from_revision_id or evidence.revision_id
                            ),
                        }
                    )
                )
            else:
                evidence_records.append(evidence)
        spec = self.spec.model_copy(
            update={
                "parent_revision_id": self.spec.revision_id,
                "revision_id": new_revision_id,
                "updated_at": created_at,
                "release_state": ReleaseState.PROPOSED,
                "parameters": parameters,
                "requirements": requirements,
                "tasks": tasks,
                "verification_criteria": criteria,
                "artifacts": artifacts,
                "evidence": evidence_records,
            }
        )
        return self.commit_revision(
            spec=spec,
            graph=graph,
            engineering_program=engineering_program,
            actor=actor,
            reason=reason,
            created_at=created_at,
        )


def _assert_acyclic(edges: Iterable[tuple[str, str]], label: str) -> None:
    edges = list(edges)
    nodes = {node for edge in edges for node in edge}
    downstream: dict[str, set[str]] = defaultdict(set)
    indegree = {node: 0 for node in nodes}
    for source, target in edges:
        if target not in downstream[source]:
            downstream[source].add(target)
            indegree[target] += 1
    queue = deque(sorted(node for node, degree in indegree.items() if degree == 0))
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for target in sorted(downstream.get(current, ())):
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if visited != len(nodes):
        raise ValueError(f"{label} graph contains a cycle")


# ---------------------------------------------------------------------------
# Dimensionally checked formula evaluation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _UnitDefinition:
    dimensions: tuple[tuple[str, int], ...]
    factor: float
    offset: float = 0.0
    canonical: str | None = None


def _dims(**values: int) -> tuple[tuple[str, int], ...]:
    return tuple(sorted((key, value) for key, value in values.items() if value))


_UNITS: dict[str, _UnitDefinition] = {
    "1": _UnitDefinition((), 1.0, canonical="1"),
    "mm": _UnitDefinition(_dims(length=1), 1e-3, canonical="m"),
    "cm": _UnitDefinition(_dims(length=1), 1e-2, canonical="m"),
    "m": _UnitDefinition(_dims(length=1), 1.0, canonical="m"),
    "in": _UnitDefinition(_dims(length=1), 0.0254, canonical="m"),
    "ft": _UnitDefinition(_dims(length=1), 0.3048, canonical="m"),
    "g": _UnitDefinition(_dims(mass=1), 1e-3, canonical="kg"),
    "kg": _UnitDefinition(_dims(mass=1), 1.0, canonical="kg"),
    "lb": _UnitDefinition(_dims(mass=1), 0.45359237, canonical="kg"),
    "s": _UnitDefinition(_dims(time=1), 1.0, canonical="s"),
    "min": _UnitDefinition(_dims(time=1), 60.0, canonical="s"),
    "h": _UnitDefinition(_dims(time=1), 3600.0, canonical="s"),
    "rad": _UnitDefinition(_dims(angle=1), 1.0, canonical="rad"),
    "deg": _UnitDefinition(_dims(angle=1), math.pi / 180.0, canonical="rad"),
    "°": _UnitDefinition(_dims(angle=1), math.pi / 180.0, canonical="rad"),
    "Hz": _UnitDefinition(_dims(time=-1), 1.0, canonical="Hz"),
    "rpm": _UnitDefinition(_dims(time=-1), 1.0 / 60.0, canonical="Hz"),
    "N": _UnitDefinition(_dims(mass=1, length=1, time=-2), 1.0, canonical="N"),
    "kN": _UnitDefinition(_dims(mass=1, length=1, time=-2), 1e3, canonical="N"),
    "lbf": _UnitDefinition(_dims(mass=1, length=1, time=-2), 4.4482216152605, canonical="N"),
    "Pa": _UnitDefinition(_dims(mass=1, length=-1, time=-2), 1.0, canonical="Pa"),
    "kPa": _UnitDefinition(_dims(mass=1, length=-1, time=-2), 1e3, canonical="Pa"),
    "MPa": _UnitDefinition(_dims(mass=1, length=-1, time=-2), 1e6, canonical="Pa"),
    "psi": _UnitDefinition(_dims(mass=1, length=-1, time=-2), 6894.757293168, canonical="Pa"),
    "J": _UnitDefinition(_dims(mass=1, length=2, time=-2), 1.0, canonical="J"),
    "W": _UnitDefinition(_dims(mass=1, length=2, time=-3), 1.0, canonical="W"),
    "K": _UnitDefinition(_dims(temperature=1), 1.0, canonical="K"),
    "C": _UnitDefinition(_dims(temperature=1), 1.0, 273.15, canonical="K"),
    "°C": _UnitDefinition(_dims(temperature=1), 1.0, 273.15, canonical="K"),
    "F": _UnitDefinition(_dims(temperature=1), 5.0 / 9.0, 255.3722222222222, canonical="K"),
    "°F": _UnitDefinition(_dims(temperature=1), 5.0 / 9.0, 255.3722222222222, canonical="K"),
    "A": _UnitDefinition(_dims(current=1), 1.0, canonical="A"),
    "L": _UnitDefinition(_dims(length=3), 1e-3, canonical="m^3"),
    "mL": _UnitDefinition(_dims(length=3), 1e-6, canonical="m^3"),
}


class UnitError(ValueError):
    pass


class FormulaError(ValueError):
    pass


class DimensionalValue(OpenContractModel):
    value: float
    dimensions: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _finite(self) -> Self:
        if not math.isfinite(self.value):
            raise ValueError("dimensional value must be finite")
        object.__setattr__(
            self,
            "dimensions",
            {key: exponent for key, exponent in sorted(self.dimensions.items()) if exponent},
        )
        return self


def parse_unit(unit: str) -> _UnitDefinition:
    """Parse a bounded product/division unit expression without ``eval``."""

    normalized = unit.strip().replace("·", "*").replace(" ", "")
    if normalized in _UNITS:
        return _UNITS[normalized]
    tokens = _UNIT_TOKEN.findall(normalized)
    if "".join(tokens) != normalized or not tokens:
        raise UnitError(f"unsupported or ambiguous unit expression {unit!r}")
    dimensions: dict[str, int] = defaultdict(int)
    factor = 1.0
    sign = 1
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "*":
            sign = 1
            index += 1
            continue
        if token == "/":
            sign = -1
            index += 1
            continue
        definition = _UNITS.get(token)
        if definition is None or definition.offset:
            raise UnitError(f"unit {token!r} is unsupported in a compound expression")
        exponent = 1
        if index + 2 < len(tokens) and tokens[index + 1] == "^":
            try:
                exponent = int(tokens[index + 2])
            except ValueError as exc:
                raise UnitError("unit exponent must be an integer") from exc
            index += 2
        exponent *= sign
        factor *= definition.factor**exponent
        for name, power in definition.dimensions:
            dimensions[name] += power * exponent
        sign = 1
        index += 1
    return _UnitDefinition(
        tuple(sorted((key, value) for key, value in dimensions.items() if value)),
        factor,
    )


def normalize_quantity(value: float, original_units: str) -> DimensionalValue:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnitError("quantity value must be numeric")
    definition = parse_unit(original_units)
    normalized = float(value) * definition.factor + definition.offset
    if not math.isfinite(normalized):
        raise UnitError("normalized quantity is not finite")
    return DimensionalValue(
        value=normalized,
        dimensions=dict(definition.dimensions),
    )


_BINARY_OPERATORS: Mapping[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
_UNARY_OPERATORS: Mapping[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def evaluate_formula(
    expression: str,
    variables: Mapping[str, DimensionalValue],
) -> DimensionalValue:
    """Evaluate arithmetic with dimension propagation and no language ``eval``."""

    if not isinstance(expression, str) or not 1 <= len(expression) <= 512:
        raise FormulaError("formula must be bounded non-empty text")
    if len(variables) > 128 or any(not _SYMBOL.fullmatch(name) for name in variables):
        raise FormulaError("formula variables are invalid or exceed the bound")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise FormulaError("formula syntax is invalid") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > 256:
        raise FormulaError("formula exceeds the syntax-node bound")

    def calculate(node: ast.AST) -> DimensionalValue:
        if isinstance(node, ast.Expression):
            return calculate(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise FormulaError("formula constants must be numeric")
            return DimensionalValue(value=float(node.value), dimensions={})
        if isinstance(node, ast.Name):
            try:
                return variables[node.id]
            except KeyError as exc:
                raise FormulaError(f"formula contains unknown symbol {node.id!r}") from exc
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPERATORS:
            value = calculate(node.operand)
            return DimensionalValue(
                value=_UNARY_OPERATORS[type(node.op)](value.value),
                dimensions=value.dimensions,
            )
        if isinstance(node, ast.BinOp):
            left = calculate(node.left)
            right = calculate(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                if left.dimensions != right.dimensions:
                    raise FormulaError("addition/subtraction requires matching dimensions")
                return DimensionalValue(
                    value=_BINARY_OPERATORS[type(node.op)](left.value, right.value),
                    dimensions=left.dimensions,
                )
            if isinstance(node.op, (ast.Mult, ast.Div)):
                if isinstance(node.op, ast.Div) and right.value == 0:
                    raise FormulaError("formula divides by zero")
                dimensions = defaultdict(int, left.dimensions)
                direction = 1 if isinstance(node.op, ast.Mult) else -1
                for name, exponent in right.dimensions.items():
                    dimensions[name] += direction * exponent
                return DimensionalValue(
                    value=_BINARY_OPERATORS[type(node.op)](left.value, right.value),
                    dimensions=dict(dimensions),
                )
            if isinstance(node.op, ast.Pow):
                if right.dimensions:
                    raise FormulaError("formula exponent must be dimensionless")
                exponent = right.value
                if not exponent.is_integer() or not -12 <= exponent <= 12:
                    raise FormulaError("formula exponent must be a bounded integer")
                power = int(exponent)
                return DimensionalValue(
                    value=left.value**power,
                    dimensions={name: value * power for name, value in left.dimensions.items()},
                )
        raise FormulaError(f"formula contains unsupported syntax {type(node).__name__}")

    try:
        result = calculate(tree)
    except (OverflowError, ZeroDivisionError) as exc:
        raise FormulaError("formula could not be evaluated") from exc
    if not math.isfinite(result.value):
        raise FormulaError("formula result is not finite")
    return result


def evaluate_parameter_formulas(
    parameters: Iterable[ParameterRecord],
) -> dict[str, DimensionalValue]:
    """Evaluate a dependency-ordered parameter set and detect cycles/unknowns."""

    records = list(parameters)
    by_id = {parameter.id: parameter for parameter in records}
    if len(by_id) != len(records):
        raise FormulaError("parameter IDs must be unique")
    values: dict[str, DimensionalValue] = {}
    remaining = set(by_id)
    while remaining:
        progressed = False
        for parameter_id in sorted(remaining):
            parameter = by_id[parameter_id]
            if any(dependency not in values for dependency in parameter.dependency_parameter_ids):
                continue
            if parameter.formula is None:
                if parameter.canonical_value is None or parameter.canonical_units is None:
                    raise FormulaError(f"{parameter.id} has no evaluable value")
                value = normalize_quantity(
                    parameter.canonical_value,
                    parameter.canonical_units,
                )
            else:
                variables = {
                    by_id[dependency].symbol: values[dependency]
                    for dependency in parameter.dependency_parameter_ids
                }
                value = evaluate_formula(parameter.formula, variables)
            values[parameter_id] = value
            remaining.remove(parameter_id)
            progressed = True
            break
        if not progressed:
            raise FormulaError(
                "parameter dependency cycle or unresolved dependency: "
                + ", ".join(sorted(remaining))
            )
    return values


UNIVERSAL_ENTITY_TYPES: dict[str, type[Entity]] = {
    "universal_project_state": UniversalProjectState,
}
