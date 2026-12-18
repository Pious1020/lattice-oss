"""Durable canonical engineering-program contract.

The program is an additive orchestration and assurance layer over
``UniversalDesignSpec`` and ``DesignGraph``.  Its named graph contracts are
views: they retain the canonical IDs of those source records instead of
copying requirements, tasks, or product-definition nodes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from enum import StrEnum
from typing import Iterable, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .competencies import (
    COMPETENCY_TAXONOMY_ID,
    COMPETENCY_TAXONOMY_VERSION,
)

ENGINEERING_PROGRAM_CONTRACT_ID = "lattice.engineering-program"
ENGINEERING_PROGRAM_CONTRACT_VERSION = "1.0.0"
ENGINEERING_PROGRAM_SCHEMA_VERSION = "1.0.0"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def engineering_fingerprint(value: object) -> str:
    """Return a deterministic fingerprint for applicability and dependency state."""

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude_none=False)
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class OpenFrozenRecord(BaseModel):
    """Open, immutable durable record that preserves fields from new producers."""

    model_config = ConfigDict(extra="allow", frozen=True)


class EngineeringTruthState(StrEnum):
    """Closed terminal engineering-truth semantics on the wire."""

    DETERMINISTIC = "deterministic"
    SOLVER = "solver"
    PHYSICAL = "physical"
    VISUAL = "visual"
    ESTIMATED = "estimated"
    ASSUMED = "assumed"
    FAILED = "failed"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"
    SPECIALIST_AUTHORITY = "specialist_authority"


class LifecycleStage(StrEnum):
    """The complete v1 engineering lifecycle, in checkpoint order."""

    NEED = "need"
    STAKEHOLDER_REQUIREMENTS = "stakeholder_requirements"
    CONCEPT_OF_OPERATIONS = "concept_of_operations"
    SYSTEM_REQUIREMENTS = "system_requirements"
    ARCHITECTURE_DEFINITION = "architecture_definition"
    CONCEPT_DESIGN = "concept_design"
    PRELIMINARY_DESIGN = "preliminary_design"
    DETAILED_DESIGN = "detailed_design"
    ANALYSIS_AND_SIMULATION = "analysis_and_simulation"
    PROTOTYPE_REALIZATION = "prototype_realization"
    VERIFICATION = "verification"
    VALIDATION = "validation"
    PRODUCTION_RELEASE = "production_release"
    OPERATION_AND_SUSTAINMENT = "operation_and_sustainment"
    RETIREMENT_AND_DISPOSAL = "retirement_and_disposal"


LIFECYCLE_STAGES: tuple[LifecycleStage, ...] = tuple(LifecycleStage)


class NeedStatement(OpenFrozenRecord):
    id: str
    problem_or_opportunity: str
    desired_outcomes: tuple[str, ...]
    constraints: tuple[str, ...] = ()
    source_requirement_ids: tuple[str, ...] = ()


class StakeholderRecord(OpenFrozenRecord):
    id: str
    name: str
    role: str
    needs: tuple[str, ...] = ()
    authority_scopes: tuple[str, ...] = ()
    source_references: tuple[str, ...] = ()


class ConceptOfOperations(OpenFrozenRecord):
    id: str
    summary: str
    actors: tuple[str, ...] = ()
    scenarios: tuple[str, ...] = ()
    operating_modes: tuple[str, ...] = ()
    success_outcomes: tuple[str, ...] = ()
    assumption_ids: tuple[str, ...] = ()


class SystemBoundary(OpenFrozenRecord):
    id: str
    description: str
    inside_node_ids: tuple[str, ...] = ()
    outside_entities: tuple[str, ...] = ()
    interface_ids: tuple[str, ...] = ()
    boundary_assumptions: tuple[str, ...] = ()


class OperatingEnvironment(OpenFrozenRecord):
    id: str
    name: str
    description: str
    conditions: tuple[str, ...] = ()
    hazards: tuple[str, ...] = ()
    applicable_standard_ids: tuple[str, ...] = ()
    source_references: tuple[str, ...] = ()


class LifecycleCheckpoint(OpenFrozenRecord):
    id: str
    stage: LifecycleStage
    sequence: int = Field(ge=1, le=15)
    status: str
    entry_criteria: tuple[str, ...] = ()
    exit_criteria: tuple[str, ...] = ()
    required_evidence_ids: tuple[str, ...] = ()
    authority_record_ids: tuple[str, ...] = ()


class ConfigurationRecord(OpenFrozenRecord):
    id: str
    name: str
    baseline: str
    parent_configuration_id: str | None = None
    node_ids: tuple[str, ...] = ()
    parameter_ids: tuple[str, ...] = ()
    fingerprint: str
    status: str

    @field_validator("fingerprint")
    @classmethod
    def _fingerprint(cls, value: str) -> str:
        return _validate_hash(value, "configuration fingerprint")


class BudgetRecord(OpenFrozenRecord):
    id: str
    name: str
    category: str
    limit: float | None = None
    units: str | None = None
    allocations: dict[str, float] = Field(default_factory=dict)
    owner: str
    status: str
    dependency_ids: tuple[str, ...] = ()


class RiskRecord(OpenFrozenRecord):
    id: str
    description: str
    cause: str
    consequence: str
    likelihood: str
    severity: str
    mitigation_ids: tuple[str, ...] = ()
    owner: str
    dependency_ids: tuple[str, ...] = ()
    status: str


class ProgramDecision(OpenFrozenRecord):
    id: str
    question: str
    outcome: str
    rationale: str
    owner: str
    authority_record_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    dependency_ids: tuple[str, ...] = ()
    status: str


class WorkPackage(OpenFrozenRecord):
    id: str
    title: str
    stage: str
    task_ids: tuple[str, ...]
    dependency_work_package_ids: tuple[str, ...] = ()
    required_competency_ids: tuple[str, ...] = ()
    risk_ids: tuple[str, ...] = ()
    status: str


class AuthorityRecord(OpenFrozenRecord):
    id: str
    actor_id: str
    actor_name: str
    human: bool
    scope: str
    decision: str
    signed_at: str
    evidence_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class ReleaseBoundary(OpenFrozenRecord):
    id: str
    kind: str
    status: str
    configuration_ids: tuple[str, ...]
    mandatory_requirement_ids: tuple[str, ...]
    claim_ids: tuple[str, ...] = ()
    authority_record_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class DependencyLink(OpenFrozenRecord):
    id: str
    source_id: str
    target_id: str
    relationship: str
    propagates_staleness: bool = True
    rationale: str = ""
    applicability: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _not_self_link(self) -> Self:
        if self.source_id == self.target_id:
            raise ValueError(f"{self.id} cannot be a self-dependency")
        return self


class CompetencyRequirement(OpenFrozenRecord):
    id: str
    task_id: str
    competency_id: str
    required_level: int = Field(ge=1, le=4)
    rationale: str
    risk_drivers: tuple[str, ...] = ()
    matched_signals: tuple[str, ...] = ()
    gap: int = Field(ge=0, le=4)


class CompetencyAssessment(OpenFrozenRecord):
    """Advisory assessment; never an authenticated level-3/4 award."""

    id: str
    authority: Literal["advisory"] = "advisory"
    subject_id: str
    competency_id: str
    level: int = Field(ge=0, le=4)
    evidence_ids: tuple[str, ...] = ()
    independent_evidence_ids: tuple[str, ...] = ()
    assessed_at: str
    assessor: str
    limitations: tuple[str, ...] = ()
    candidate_award_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _senior_levels_need_independent_evidence(self) -> Self:
        if self.level >= 3 and not self.independent_evidence_ids:
            raise ValueError(f"{self.id} level {self.level} requires independent evidence")
        if set(self.independent_evidence_ids) - set(self.evidence_ids):
            raise ValueError(f"{self.id} independent evidence must also appear in evidence_ids")
        if self.candidate_award_ids != tuple(sorted(set(self.candidate_award_ids))):
            raise ValueError(f"{self.id} candidate award IDs must be unique and sorted")
        return self


class CompetencyGraph(OpenFrozenRecord):
    id: str
    taxonomy_id: str = COMPETENCY_TAXONOMY_ID
    taxonomy_version: str = COMPETENCY_TAXONOMY_VERSION
    requirements: tuple[CompetencyRequirement, ...] = ()
    assessments: tuple[CompetencyAssessment, ...] = ()
    dependency_link_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _competency_integrity(self) -> Self:
        requirement_ids = [record.id for record in self.requirements]
        assessment_ids = [record.id for record in self.assessments]
        if len(requirement_ids) != len(set(requirement_ids)):
            raise ValueError("CompetencyGraph contains duplicate requirement IDs")
        if len(assessment_ids) != len(set(assessment_ids)):
            raise ValueError("CompetencyGraph contains duplicate assessment IDs")
        return self


class RequirementGraph(OpenFrozenRecord):
    id: str
    requirement_ids: tuple[str, ...]
    requirement_node_ids: tuple[str, ...]
    dependency_link_ids: tuple[str, ...] = ()


class AnalysisGraph(OpenFrozenRecord):
    id: str
    task_ids: tuple[str, ...]
    task_node_ids: tuple[str, ...]
    claim_ids: tuple[str, ...] = ()
    dependency_link_ids: tuple[str, ...] = ()


class ProductDefinitionGraph(OpenFrozenRecord):
    id: str
    node_ids: tuple[str, ...]
    edge_ids: tuple[str, ...]
    interface_ids: tuple[str, ...] = ()
    parameter_ids: tuple[str, ...] = ()
    artifact_ids: tuple[str, ...] = ()
    configuration_ids: tuple[str, ...] = ()
    dependency_link_ids: tuple[str, ...] = ()


class EngineeringClaim(OpenFrozenRecord):
    id: str
    statement: str
    status: str
    truth_state: EngineeringTruthState
    requirement_ids: tuple[str, ...] = ()
    task_ids: tuple[str, ...] = ()
    dependency_ids: tuple[str, ...] = ()
    evidence_binding_ids: tuple[str, ...] = ()
    mandatory: bool = False
    stale: bool = False
    limitations: tuple[str, ...] = ()


class EvidenceBinding(OpenFrozenRecord):
    id: str
    evidence_id: str
    claim_id: str
    evidence_class: str
    revision_id: str
    dependency_fingerprint: str
    configuration_fingerprint: str
    applicability_fingerprint: str
    validity: str
    carried_forward_from_revision_id: str | None = None
    invalidated_by: tuple[str, ...] = ()

    @field_validator(
        "dependency_fingerprint",
        "configuration_fingerprint",
        "applicability_fingerprint",
    )
    @classmethod
    def _fingerprints(cls, value: str) -> str:
        return _validate_hash(value, "evidence applicability fingerprint")

    @property
    def current(self) -> bool:
        return self.validity in {"current", "carried_forward"}

    def applies_to(
        self,
        *,
        dependency_fingerprint: str,
        configuration_fingerprint: str,
        applicability_fingerprint: str,
    ) -> bool:
        return (
            self.current
            and self.dependency_fingerprint == dependency_fingerprint
            and self.configuration_fingerprint == configuration_fingerprint
            and self.applicability_fingerprint == applicability_fingerprint
        )


class ClaimEvidenceGraph(OpenFrozenRecord):
    id: str
    claims: tuple[EngineeringClaim, ...] = ()
    evidence_bindings: tuple[EvidenceBinding, ...] = ()
    dependency_link_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _claim_evidence_integrity(self) -> Self:
        claims = {claim.id: claim for claim in self.claims}
        bindings = {binding.id: binding for binding in self.evidence_bindings}
        if len(claims) != len(self.claims):
            raise ValueError("ClaimEvidenceGraph contains duplicate claim IDs")
        if len(bindings) != len(self.evidence_bindings):
            raise ValueError("ClaimEvidenceGraph contains duplicate binding IDs")
        by_claim: dict[str, list[EvidenceBinding]] = defaultdict(list)
        for binding in self.evidence_bindings:
            if binding.claim_id not in claims:
                raise ValueError(f"{binding.id} refers to unknown claim {binding.claim_id}")
            by_claim[binding.claim_id].append(binding)
        failure_states = {
            EngineeringTruthState.FAILED,
            EngineeringTruthState.BLOCKED,
            EngineeringTruthState.UNSUPPORTED,
        }
        evidence_class_by_truth = {
            EngineeringTruthState.SOLVER: "solver",
            EngineeringTruthState.PHYSICAL: "physical",
            EngineeringTruthState.SPECIALIST_AUTHORITY: "specialist_authority",
        }
        for claim in self.claims:
            unknown = set(claim.evidence_binding_ids) - set(bindings)
            if unknown:
                raise ValueError(
                    f"{claim.id} refers to unknown evidence bindings: {sorted(unknown)}"
                )
            selected = [bindings[item] for item in claim.evidence_binding_ids]
            foreign = [
                binding.id for binding in selected if binding.claim_id != claim.id
            ]
            if foreign:
                raise ValueError(
                    f"{claim.id} selects evidence bindings owned by another claim: "
                    f"{sorted(foreign)}"
                )
            if claim.status != "passed":
                continue
            if claim.truth_state in failure_states:
                raise ValueError(
                    f"{claim.id} cannot pass with truth state {claim.truth_state.value}"
                )
            if not selected or any(not binding.current for binding in selected):
                raise ValueError(f"{claim.id} passed claim requires current evidence")
            required_class = evidence_class_by_truth.get(claim.truth_state)
            if required_class and not any(
                binding.evidence_class == required_class for binding in selected
            ):
                raise ValueError(
                    f"{claim.id} {claim.truth_state.value} claim requires {required_class} evidence"
                )
        return self


class CapabilityApplicability(OpenFrozenRecord):
    stages: tuple[str, ...]
    methods: tuple[str, ...]
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    exclusions: tuple[str, ...]


class CapabilityProvenance(OpenFrozenRecord):
    provider: str
    source_identity: str
    captured_at: str
    content_hash: str

    @field_validator("content_hash")
    @classmethod
    def _content_hash(cls, value: str) -> str:
        return _validate_hash(value, "capability provenance content hash")


class CapabilityTestRecord(OpenFrozenRecord):
    id: str
    test_name: str
    result: str
    executed_at: str
    artifact_hash: str

    @field_validator("artifact_hash")
    @classmethod
    def _artifact_hash(cls, value: str) -> str:
        return _validate_hash(value, "capability test artifact hash")


class CapabilitySecurity(OpenFrozenRecord):
    trust_class: str
    containment: str
    network_access: str
    filesystem_access: str
    data_classifications: tuple[str, ...]
    known_risks: tuple[str, ...]


class CapabilityAcquisition(OpenFrozenRecord):
    mode: str
    source: str
    acquired_at: str
    approval_required: bool
    license_or_terms: str


class CapabilityRecord(OpenFrozenRecord):
    id: str
    capability_key: str
    version: str
    availability: str
    applicability: CapabilityApplicability
    provenance: CapabilityProvenance
    tests: tuple[CapabilityTestRecord, ...] = Field(min_length=1)
    security: CapabilitySecurity
    limits: tuple[str, ...] = Field(min_length=1)
    acquisition: CapabilityAcquisition

    @field_validator("capability_key", "version", "availability")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("capability identity, version, and availability are required")
        return value

    @model_validator(mode="after")
    def _exact_capability_snapshot(self) -> Self:
        applicability_values = (
            self.applicability.stages,
            self.applicability.methods,
            self.applicability.inputs,
            self.applicability.outputs,
        )
        if any(not values for values in applicability_values):
            raise ValueError(
                f"{self.id} must state stages, methods, inputs, and outputs applicability"
            )
        if not self.provenance.provider.strip() or not self.provenance.source_identity.strip():
            raise ValueError(f"{self.id} must state exact capability provenance")
        if not self.security.trust_class.strip() or not self.security.containment.strip():
            raise ValueError(f"{self.id} must state exact security disposition")
        return self


class CapabilityRegistry(OpenFrozenRecord):
    """Durable snapshot; deliberately distinct from any runtime registry object."""

    id: str
    registry_version: str
    captured_at: str
    source_registry_hash: str
    records: tuple[CapabilityRecord, ...] = ()

    @field_validator("source_registry_hash")
    @classmethod
    def _source_registry_hash(cls, value: str) -> str:
        return _validate_hash(value, "capability registry source hash")


class NotebookEntry(OpenFrozenRecord):
    id: str
    sequence: int = Field(ge=1)
    created_at: str
    author: str
    entry_type: str
    text: str
    dependency_ids: tuple[str, ...] = ()
    record_references: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


class EngineeringNotebook(OpenFrozenRecord):
    id: str
    entries: tuple[NotebookEntry, ...] = ()

    @model_validator(mode="after")
    def _entry_sequence(self) -> Self:
        sequences = [entry.sequence for entry in self.entries]
        if sequences != sorted(sequences) or len(sequences) != len(set(sequences)):
            raise ValueError("EngineeringNotebook entries require unique ordered sequence")
        return self


class ProgramInvalidation(OpenFrozenRecord):
    id: str
    changed_ids: tuple[str, ...]
    stale_descendant_ids: tuple[str, ...]
    reason: str
    prior_revision_id: str
    new_revision_id: str
    created_at: str
    carried_forward_evidence_binding_ids: tuple[str, ...] = ()


class EngineeringProgram(OpenFrozenRecord):
    """Canonical v1 engineering program embedded in universal project state."""

    schema_version: str = ENGINEERING_PROGRAM_SCHEMA_VERSION
    contract_id: str = ENGINEERING_PROGRAM_CONTRACT_ID
    contract_version: str = ENGINEERING_PROGRAM_CONTRACT_VERSION
    program_id: str
    project_id: str
    revision_id: str
    parent_revision_id: str | None = None
    created_at: str
    updated_at: str
    need: NeedStatement
    stakeholders: tuple[StakeholderRecord, ...]
    concept_of_operations: ConceptOfOperations
    system_boundary: SystemBoundary
    operating_environments: tuple[OperatingEnvironment, ...]
    lifecycle_checkpoints: tuple[LifecycleCheckpoint, ...]
    configurations: tuple[ConfigurationRecord, ...]
    budgets: tuple[BudgetRecord, ...] = ()
    risks: tuple[RiskRecord, ...] = ()
    decisions: tuple[ProgramDecision, ...] = ()
    work_packages: tuple[WorkPackage, ...]
    release_boundaries: tuple[ReleaseBoundary, ...]
    authority_records: tuple[AuthorityRecord, ...] = ()
    dependency_links: tuple[DependencyLink, ...] = ()
    stale_record_ids: tuple[str, ...] = ()
    invalidations: tuple[ProgramInvalidation, ...] = ()
    competency_graph: CompetencyGraph
    requirement_graph: RequirementGraph
    analysis_graph: AnalysisGraph
    product_definition_graph: ProductDefinitionGraph
    claim_evidence_graph: ClaimEvidenceGraph
    capability_registry: CapabilityRegistry
    notebook: EngineeringNotebook

    @model_validator(mode="after")
    def _program_integrity(self) -> Self:
        if self.contract_id != ENGINEERING_PROGRAM_CONTRACT_ID:
            raise ValueError("unsupported EngineeringProgram contract ID")
        if (
            self.contract_version.split(".", 1)[0]
            != ENGINEERING_PROGRAM_CONTRACT_VERSION.split(".", 1)[0]
        ):
            raise ValueError("unsupported EngineeringProgram contract major version")
        stages = tuple(checkpoint.stage for checkpoint in self.lifecycle_checkpoints)
        sequences = tuple(checkpoint.sequence for checkpoint in self.lifecycle_checkpoints)
        if stages != LIFECYCLE_STAGES or sequences != tuple(range(1, 16)):
            raise ValueError("EngineeringProgram requires all 15 ordered lifecycle checkpoints")
        identifiers = _owned_identifiers(self)
        if len(identifiers) != len(set(identifiers)):
            duplicates = sorted(
                identifier for identifier in set(identifiers) if identifiers.count(identifier) > 1
            )
            raise ValueError(f"EngineeringProgram IDs must be globally unique: {duplicates}")
        self._validate_references(set(identifiers))
        _assert_acyclic(
            (
                (link.source_id, link.target_id)
                for link in self.dependency_links
                if link.propagates_staleness
            ),
            "EngineeringProgram dependency",
        )
        return self

    def _validate_references(self, owned_ids: set[str]) -> None:
        link_ids = {link.id for link in self.dependency_links}
        competency_ids = {
            requirement.competency_id for requirement in self.competency_graph.requirements
        } | {assessment.competency_id for assessment in self.competency_graph.assessments}
        external_ids = {
            *self.need.source_requirement_ids,
            *self.system_boundary.inside_node_ids,
            *self.system_boundary.interface_ids,
            *self.requirement_graph.requirement_ids,
            *self.requirement_graph.requirement_node_ids,
            *self.analysis_graph.task_ids,
            *self.analysis_graph.task_node_ids,
            *self.product_definition_graph.node_ids,
            *self.product_definition_graph.edge_ids,
            *self.product_definition_graph.interface_ids,
            *self.product_definition_graph.parameter_ids,
            *self.product_definition_graph.artifact_ids,
            *(binding.evidence_id for binding in self.claim_evidence_graph.evidence_bindings),
            *(item for package in self.work_packages for item in package.task_ids),
            *competency_ids,
        }
        known = owned_ids | external_ids

        def require_known(values: Iterable[str], owner: str, field: str) -> None:
            unknown = set(values) - known
            if unknown:
                raise ValueError(f"{owner} has unknown {field}: {sorted(unknown)}")

        for link in self.dependency_links:
            require_known((link.source_id, link.target_id), link.id, "dependency refs")
        graph_views = (
            self.competency_graph,
            self.requirement_graph,
            self.analysis_graph,
            self.product_definition_graph,
            self.claim_evidence_graph,
        )
        for graph in graph_views:
            unknown = set(graph.dependency_link_ids) - link_ids
            if unknown:
                raise ValueError(f"{graph.id} has unknown dependency links: {sorted(unknown)}")
        for checkpoint in self.lifecycle_checkpoints:
            require_known(
                checkpoint.authority_record_ids,
                checkpoint.id,
                "authority records",
            )
        for configuration in self.configurations:
            if configuration.parent_configuration_id is not None:
                require_known(
                    (configuration.parent_configuration_id,),
                    configuration.id,
                    "parent configuration",
                )
        for work_package in self.work_packages:
            require_known(
                (
                    *work_package.dependency_work_package_ids,
                    *work_package.required_competency_ids,
                    *work_package.risk_ids,
                ),
                work_package.id,
                "work-package refs",
            )
        for release in self.release_boundaries:
            require_known(
                (
                    *release.configuration_ids,
                    *release.mandatory_requirement_ids,
                    *release.claim_ids,
                    *release.authority_record_ids,
                ),
                release.id,
                "release refs",
            )
            if release.kind == "final_release" and release.status == "released":
                raise ValueError(
                    f"{release.id} cannot embed final-release authority; "
                    "released status derives only from an immutable "
                    "ReleaseAuthorization projection"
                )
        for requirement in self.competency_graph.requirements:
            require_known(
                (requirement.task_id, requirement.competency_id),
                requirement.id,
                "task or competency",
            )
        for assessment in self.competency_graph.assessments:
            require_known(
                (assessment.competency_id,),
                assessment.id,
                "competency",
            )
        for claim in self.claim_evidence_graph.claims:
            require_known(
                (
                    *claim.requirement_ids,
                    *claim.task_ids,
                    *claim.dependency_ids,
                    *claim.evidence_binding_ids,
                ),
                claim.id,
                "claim refs",
            )
        for binding in self.claim_evidence_graph.evidence_bindings:
            require_known((binding.claim_id,), binding.id, "claim")
        require_known(self.stale_record_ids, self.program_id, "stale records")

    def affected_closure(self, changed_ids: Iterable[str]) -> tuple[str, ...]:
        """Return dependency descendants only; changed records are not marked stale."""

        changed = tuple(dict.fromkeys(changed_ids))
        known = set(_owned_identifiers(self)) | {
            *self.requirement_graph.requirement_ids,
            *self.requirement_graph.requirement_node_ids,
            *self.analysis_graph.task_ids,
            *self.analysis_graph.task_node_ids,
            *self.product_definition_graph.node_ids,
            *self.product_definition_graph.edge_ids,
            *self.product_definition_graph.interface_ids,
            *self.product_definition_graph.parameter_ids,
            *self.product_definition_graph.artifact_ids,
            *(binding.evidence_id for binding in self.claim_evidence_graph.evidence_bindings),
        }
        unknown = set(changed) - known
        if unknown:
            raise KeyError(f"unknown changed EngineeringProgram IDs: {sorted(unknown)}")
        downstream: dict[str, list[str]] = defaultdict(list)
        for link in self.dependency_links:
            if link.propagates_staleness:
                downstream[link.source_id].append(link.target_id)
        visited = set(changed)
        queue = deque(changed)
        affected: list[str] = []
        while queue:
            current = queue.popleft()
            for target in sorted(set(downstream.get(current, ()))):
                if target in visited:
                    continue
                visited.add(target)
                affected.append(target)
                queue.append(target)
        return tuple(affected)

    def owned_ids(self) -> tuple[str, ...]:
        """Return IDs owned by the program (not IDs referenced through graph views)."""

        return tuple(_owned_identifiers(self))

    def invalidate(
        self,
        changed_ids: Iterable[str],
        *,
        new_revision_id: str,
        reason: str,
        created_at: str,
    ) -> "EngineeringProgram":
        """Create an immutable selective-invalidation revision.

        Evidence records remain in the graph.  Bindings for affected descendants
        become stale; unaffected current bindings are explicitly carried forward
        with their dependency/configuration/applicability fingerprints intact.
        """

        if new_revision_id == self.revision_id:
            raise ValueError("EngineeringProgram content cannot change under one revision")
        changed = tuple(dict.fromkeys(changed_ids))
        affected = self.affected_closure(changed)
        affected_set = set(affected)
        invalidation_id = (
            f"invalidation-{engineering_fingerprint((self.revision_id, changed, reason))[:20]}"
        )
        carried: list[str] = []
        bindings: list[EvidenceBinding] = []
        for binding in self.claim_evidence_graph.evidence_bindings:
            if binding.claim_id in affected_set or binding.evidence_id in affected_set:
                bindings.append(
                    binding.model_copy(
                        update={
                            "validity": "stale",
                            "invalidated_by": (
                                *binding.invalidated_by,
                                invalidation_id,
                            ),
                        }
                    )
                )
            elif binding.current:
                carried.append(binding.id)
                bindings.append(
                    binding.model_copy(
                        update={
                            "validity": "carried_forward",
                            "revision_id": new_revision_id,
                            "carried_forward_from_revision_id": self.revision_id,
                        }
                    )
                )
            else:
                bindings.append(binding)
        claims = tuple(
            claim.model_copy(update={"stale": True, "status": "stale"})
            if claim.id in affected_set
            else claim
            for claim in self.claim_evidence_graph.claims
        )
        invalidation = ProgramInvalidation(
            id=invalidation_id,
            changed_ids=changed,
            stale_descendant_ids=affected,
            reason=reason,
            prior_revision_id=self.revision_id,
            new_revision_id=new_revision_id,
            created_at=created_at,
            carried_forward_evidence_binding_ids=tuple(carried),
        )
        payload = self.model_dump(mode="json")
        payload.update(
            {
                "parent_revision_id": self.revision_id,
                "revision_id": new_revision_id,
                "updated_at": created_at,
                "stale_record_ids": tuple(dict.fromkeys((*self.stale_record_ids, *affected))),
                "invalidations": (*self.invalidations, invalidation),
                "claim_evidence_graph": self.claim_evidence_graph.model_copy(
                    update={
                        "claims": claims,
                        "evidence_bindings": tuple(bindings),
                    }
                ),
            }
        )
        return EngineeringProgram.model_validate(payload)


def _validate_hash(value: str, label: str) -> str:
    normalized = value.removeprefix("sha256:")
    if not _SHA256.fullmatch(normalized):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return normalized


def _owned_identifiers(program: EngineeringProgram) -> list[str]:
    """Collect IDs of records owned by the program, excluding external ID views."""

    identifiers: list[str] = []

    def visit(value: object, *, include_id: bool = True) -> None:
        if isinstance(value, BaseModel):
            record_id = getattr(value, "id", None)
            if include_id and isinstance(record_id, str):
                identifiers.append(record_id)
            for field_name in type(value).model_fields:
                visit(getattr(value, field_name), include_id=True)
        elif isinstance(value, (tuple, list)):
            for item in value:
                visit(item, include_id=True)
        elif isinstance(value, dict):
            for item in value.values():
                visit(item, include_id=True)

    visit(program, include_id=False)
    return identifiers


def _assert_acyclic(edges: Iterable[tuple[str, str]], label: str) -> None:
    edge_list = list(edges)
    nodes = {node for edge in edge_list for node in edge}
    downstream: dict[str, set[str]] = defaultdict(set)
    indegree = {node: 0 for node in nodes}
    for source, target in edge_list:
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
