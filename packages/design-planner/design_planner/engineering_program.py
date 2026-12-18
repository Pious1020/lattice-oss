"""Provider-free engineering-program materialization and competency allocation."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from design_state.competencies import (
    DEFAULT_COMPETENCY_TAXONOMY,
    CompetencyDefinition,
    CompetencyTaxonomy,
)
from design_state.engineering_program import (
    ENGINEERING_PROGRAM_CONTRACT_VERSION,
    AnalysisGraph,
    BudgetRecord,
    CapabilityAcquisition,
    CapabilityApplicability,
    CapabilityProvenance,
    CapabilityRecord,
    CapabilityRegistry,
    CapabilitySecurity,
    CapabilityTestRecord,
    ClaimEvidenceGraph,
    CompetencyAssessment,
    CompetencyGraph,
    CompetencyRequirement,
    ConceptOfOperations,
    ConfigurationRecord,
    DependencyLink,
    EngineeringNotebook,
    EngineeringProgram,
    LifecycleCheckpoint,
    LIFECYCLE_STAGES,
    NeedStatement,
    NotebookEntry,
    OperatingEnvironment,
    ProductDefinitionGraph,
    ProgramDecision,
    ReleaseBoundary,
    RequirementGraph,
    RiskRecord,
    StakeholderRecord,
    SystemBoundary,
    WorkPackage,
    engineering_fingerprint,
)
from design_state.universal import (
    DesignGraph,
    EngineeringTaskRecord,
    UniversalDesignSpec,
    content_sha256,
)
from pydantic import BaseModel, ConfigDict


class TaskCompetencyAllocation(BaseModel):
    """Deterministic competency requirements and gaps for one engineering task."""

    model_config = ConfigDict(extra="allow", frozen=True)

    task_id: str
    stage: str
    method: str
    expected_outputs: tuple[str, ...]
    risks: tuple[str, ...]
    requirements: tuple[CompetencyRequirement, ...]

    @property
    def gaps(self) -> tuple[CompetencyRequirement, ...]:
        return tuple(requirement for requirement in self.requirements if requirement.gap)


def allocate_task_competencies(
    task: EngineeringTaskRecord | Mapping[str, Any],
    *,
    risks: Iterable[str] = (),
    available_proficiency: Mapping[str, int] | None = None,
    taxonomy: CompetencyTaxonomy = DEFAULT_COMPETENCY_TAXONOMY,
) -> TaskCompetencyAllocation:
    """Allocate process/physics/topic competencies from task semantics.

    The allocator consumes only task stage, method, expected outputs, and risk
    language.  Product/object nouns never grant or deny a competency.
    """

    if isinstance(task, EngineeringTaskRecord):
        task_id = task.id
        stage = task.stage
        method = task.method
        outputs = tuple(task.expected_outputs)
        task_risks = tuple(risks)
    else:
        task_id = str(task["id"])
        stage = str(task.get("stage", ""))
        method = str(task.get("method", ""))
        raw_outputs = task.get("expected_outputs", task.get("outputs", ()))
        raw_risks = task.get("risks", risks)
        outputs = tuple(str(value) for value in raw_outputs)
        task_risks = tuple(str(value) for value in raw_risks)
    proficiency = dict(available_proficiency or {})
    stage_text = stage.casefold()
    method_text = method.casefold()
    output_text = " ".join(outputs).casefold()
    risk_text = " ".join(task_risks).casefold()
    matches: list[tuple[int, CompetencyDefinition, tuple[str, ...], int]] = []
    for competency in taxonomy.competencies:
        matched: list[str] = []
        stage_hits = _signal_hits(stage_text, competency.stage_signals)
        method_hits = _signal_hits(method_text, competency.method_signals)
        output_hits = _signal_hits(output_text, competency.output_signals)
        risk_hits = _signal_hits(risk_text, competency.risk_signals)
        matched.extend(f"stage:{signal}" for signal in stage_hits)
        matched.extend(f"method:{signal}" for signal in method_hits)
        matched.extend(f"output:{signal}" for signal in output_hits)
        matched.extend(f"risk:{signal}" for signal in risk_hits)
        score = len(stage_hits) + 2 * len(method_hits) + 2 * len(output_hits) + 3 * len(risk_hits)
        if not score:
            continue
        required_level = 1
        if method_hits or output_hits:
            required_level = 2
        if risk_hits:
            required_level = 3
        if any(
            token in risk_text
            for token in (
                "catastrophic",
                "life safety",
                "regulatory",
                "certification",
                "specialist authority",
            )
        ) and (
            risk_hits or "regulatory_codes_and_specialist_authority" in competency.normative_areas
        ):
            required_level = 4
        matches.append((score, competency, tuple(matched), required_level))
    if not matches:
        fallback = next(
            competency
            for competency in taxonomy.competencies
            if competency.id == "competency-program-planning"
        )
        matches.append(
            (
                1,
                fallback,
                ("fallback:bounded engineering work requires planning",),
                1,
            )
        )
    matches.sort(key=lambda item: (-item[0], item[1].id))
    requirements = tuple(
        CompetencyRequirement(
            id=_stable("competency-requirement", f"{task_id}:{competency.id}"),
            task_id=task_id,
            competency_id=competency.id,
            required_level=required_level,
            rationale=(f"Task stage/method/output/risk signals require {competency.name}."),
            risk_drivers=tuple(signal for signal in matched if signal.startswith("risk:")),
            matched_signals=matched,
            gap=max(required_level - proficiency.get(competency.id, 0), 0),
        )
        for _, competency, matched, required_level in matches
    )
    return TaskCompetencyAllocation(
        task_id=task_id,
        stage=stage,
        method=method,
        expected_outputs=outputs,
        risks=task_risks,
        requirements=requirements,
    )


def build_engineering_program(
    spec: UniversalDesignSpec,
    graph: DesignGraph,
    *,
    created_at: str,
    capability_records: tuple[CapabilityRecord, ...] | None = None,
    competency_assessments: tuple[CompetencyAssessment, ...] = (),
    budgets: tuple[BudgetRecord, ...] = (),
    risks: tuple[RiskRecord, ...] = (),
    decisions: tuple[ProgramDecision, ...] = (),
) -> EngineeringProgram:
    """Build the canonical v1 program from existing spec and graph IDs."""

    if spec.project_id != graph.project_id or spec.revision_id != graph.revision_id:
        raise ValueError("spec and graph identities must match before program materialization")
    program_id = _stable("engineering-program", spec.project_id)
    task_node_by_record_id = {
        reference: node.id
        for node in graph.nodes
        if node.node_type == "task"
        for reference in node.record_references
    }
    requirement_node_ids = tuple(
        node.id
        for node in graph.nodes
        if node.node_type == "requirement"
        and any(
            reference in {requirement.id for requirement in spec.requirements}
            for reference in node.record_references
        )
    )
    physical_nodes = tuple(
        node.id
        for node in graph.nodes
        if node.node_type not in {"task", "requirement", "parameter"}
    )
    product_definition_nodes = tuple(
        node.id for node in graph.nodes if node.node_type not in {"task", "requirement"}
    )
    physical_node_set = set(product_definition_nodes)
    physical_edges = tuple(
        edge.id
        for edge in graph.edges
        if edge.source_node_id in physical_node_set and edge.target_node_id in physical_node_set
    )
    configuration = ConfigurationRecord(
        id=_stable("configuration", f"{spec.project_id}:baseline"),
        name="Initial engineering baseline",
        baseline="initial",
        node_ids=physical_nodes,
        parameter_ids=tuple(parameter.id for parameter in spec.parameters),
        fingerprint=engineering_fingerprint(
            {
                "graph_hash": graph.canonical_hash(),
                "parameters": [
                    (
                        parameter.id,
                        parameter.canonical_value,
                        parameter.canonical_units,
                        parameter.revision_state,
                    )
                    for parameter in spec.parameters
                ],
            }
        ),
        status="draft",
    )
    allocations = tuple(
        allocate_task_competencies(
            task,
            risks=tuple(
                failure.effect
                for failure in spec.failure_modes
                if set(failure.affected_node_ids) & set(task.target_node_ids)
            ),
        )
        for task in spec.tasks
    )
    competency_requirements = tuple(
        requirement for allocation in allocations for requirement in allocation.requirements
    )
    package_by_task_id = {
        task.id: _stable("work-package", f"{spec.project_id}:{task.id}") for task in spec.tasks
    }
    task_record_by_node = {node_id: task_id for task_id, node_id in task_node_by_record_id.items()}
    task_dependencies: dict[str, tuple[str, ...]] = {}
    for task in spec.tasks:
        task_node_id = task_node_by_record_id.get(task.id)
        node = (
            next((item for item in graph.nodes if item.id == task_node_id), None)
            if task_node_id is not None
            else None
        )
        dependency_task_ids = tuple(
            task_record_by_node[dependency]
            for dependency in (node.dependency_ids if node is not None else ())
            if dependency in task_record_by_node
        )
        task_dependencies[task.id] = dependency_task_ids
    work_packages = tuple(
        WorkPackage(
            id=package_by_task_id[task.id],
            title=f"{task.stage}: {task.task_type}",
            stage=task.stage,
            task_ids=(task.id,),
            dependency_work_package_ids=tuple(
                package_by_task_id[dependency] for dependency in task_dependencies[task.id]
            ),
            required_competency_ids=tuple(
                requirement.competency_id
                for requirement in competency_requirements
                if requirement.task_id == task.id
            ),
            risk_ids=(),
            status=task.status.value,
        )
        for task in spec.tasks
    )
    dependency_links: list[DependencyLink] = []
    for package in work_packages:
        for dependency in package.dependency_work_package_ids:
            dependency_links.append(
                DependencyLink(
                    id=_stable(
                        "dependency-link",
                        f"{dependency}:{package.id}:work-package",
                    ),
                    source_id=dependency,
                    target_id=package.id,
                    relationship="precedes",
                    rationale="Existing task dependency ordering.",
                )
            )
        task = next(record for record in spec.tasks if record.id in package.task_ids)
        for target_node_id in task.target_node_ids:
            dependency_links.append(
                DependencyLink(
                    id=_stable(
                        "dependency-link",
                        f"{target_node_id}:{package.id}:task-target",
                    ),
                    source_id=target_node_id,
                    target_id=package.id,
                    relationship="defines_work",
                    rationale="Work package operates on an existing DesignGraph node.",
                )
            )
    release = ReleaseBoundary(
        id=_stable("release-boundary", f"{spec.project_id}:final"),
        kind="final_release",
        status="draft",
        configuration_ids=(configuration.id,),
        mandatory_requirement_ids=tuple(
            requirement.id for requirement in spec.requirements if requirement.mandatory
        ),
    )
    for requirement_id in release.mandatory_requirement_ids:
        dependency_links.append(
            DependencyLink(
                id=_stable(
                    "dependency-link",
                    f"{requirement_id}:{release.id}:release",
                ),
                source_id=requirement_id,
                target_id=release.id,
                relationship="gates_release",
                rationale="Mandatory requirements gate final release.",
            )
        )
    dependency_links.append(
        DependencyLink(
            id=_stable(
                "dependency-link",
                f"{configuration.id}:{release.id}:release",
            ),
            source_id=configuration.id,
            target_id=release.id,
            relationship="configures_release",
            rationale="Final release identifies an exact configuration baseline.",
        )
    )
    capabilities = (
        capability_records
        if capability_records is not None
        else (_planner_capability_snapshot(spec, graph, created_at),)
    )
    capability_registry = CapabilityRegistry(
        id=_stable("capability-registry", spec.project_id),
        registry_version=ENGINEERING_PROGRAM_CONTRACT_VERSION,
        captured_at=created_at,
        source_registry_hash=engineering_fingerprint(
            [record.model_dump(mode="json") for record in capabilities]
        ),
        records=capabilities,
    )
    environments = _operating_environments(spec, created_at)
    lifecycle = tuple(
        LifecycleCheckpoint(
            id=_stable(
                "lifecycle-checkpoint",
                f"{spec.project_id}:{stage.value}",
            ),
            stage=stage,
            sequence=index,
            status="pending",
            entry_criteria=(f"{stage.value} inputs are identified.",),
            exit_criteria=(f"{stage.value} outputs and evidence are reviewed.",),
        )
        for index, stage in enumerate(LIFECYCLE_STAGES, start=1)
    )
    competency_graph_id = _stable("competency-graph", spec.project_id)
    requirement_graph_id = _stable("requirement-graph", spec.project_id)
    analysis_graph_id = _stable("analysis-graph", spec.project_id)
    product_graph_id = _stable("product-definition-graph", spec.project_id)
    claim_graph_id = _stable("claim-evidence-graph", spec.project_id)
    notebook = EngineeringNotebook(
        id=_stable("engineering-notebook", spec.project_id),
        entries=(
            NotebookEntry(
                id=_stable("notebook-entry", f"{spec.project_id}:1"),
                sequence=1,
                created_at=created_at,
                author=spec.creating_actor,
                entry_type="program_materialization",
                text=(
                    "Created the canonical engineering program from the "
                    "UniversalDesignSpec and DesignGraph ID views."
                ),
                record_references=(
                    *tuple(requirement.id for requirement in spec.requirements),
                    *tuple(task.id for task in spec.tasks),
                ),
                limitations=(
                    "Lifecycle execution, evidence, and release authority remain pending.",
                ),
            ),
        ),
    )
    return EngineeringProgram(
        program_id=program_id,
        project_id=spec.project_id,
        revision_id=spec.revision_id,
        parent_revision_id=spec.parent_revision_id,
        created_at=created_at,
        updated_at=created_at,
        need=NeedStatement(
            id=_stable("need", spec.project_id),
            problem_or_opportunity=spec.original_user_request,
            desired_outcomes=(spec.normalized_engineering_intent,),
            constraints=tuple(spec.scope_boundaries),
            source_requirement_ids=tuple(requirement.id for requirement in spec.requirements),
        ),
        stakeholders=(
            StakeholderRecord(
                id=_stable("stakeholder", f"{spec.project_id}:requester"),
                name="Requesting owner",
                role="problem owner and acceptance stakeholder",
                needs=(spec.original_user_request,),
                authority_scopes=("requirements",),
                source_references=tuple(spec.input_hashes),
            ),
        ),
        concept_of_operations=ConceptOfOperations(
            id=_stable("concept-of-operations", spec.project_id),
            summary=spec.normalized_engineering_intent,
            actors=tuple(spec.intended_users) or ("intended user",),
            scenarios=tuple(spec.operating_context) or (spec.original_user_request,),
            operating_modes=("nominal",),
            success_outcomes=(spec.normalized_engineering_intent,),
            assumption_ids=tuple(assumption.id for assumption in spec.assumptions),
        ),
        system_boundary=SystemBoundary(
            id=_stable("system-boundary", spec.project_id),
            description=(
                "; ".join(spec.scope_boundaries)
                or "Boundary is the product-definition nodes in the canonical DesignGraph."
            ),
            inside_node_ids=physical_nodes,
            outside_entities=tuple(spec.explicit_exclusions),
            interface_ids=tuple(interface.id for interface in spec.interfaces),
            boundary_assumptions=tuple(assumption.reason for assumption in spec.assumptions),
        ),
        operating_environments=environments,
        lifecycle_checkpoints=lifecycle,
        configurations=(configuration,),
        budgets=budgets,
        risks=risks,
        decisions=decisions,
        work_packages=work_packages,
        release_boundaries=(release,),
        dependency_links=tuple(dependency_links),
        competency_graph=CompetencyGraph(
            id=competency_graph_id,
            requirements=competency_requirements,
            assessments=competency_assessments,
        ),
        requirement_graph=RequirementGraph(
            id=requirement_graph_id,
            requirement_ids=tuple(requirement.id for requirement in spec.requirements),
            requirement_node_ids=requirement_node_ids,
            dependency_link_ids=tuple(
                link.id
                for link in dependency_links
                if link.source_id in {requirement.id for requirement in spec.requirements}
            ),
        ),
        analysis_graph=AnalysisGraph(
            id=analysis_graph_id,
            task_ids=tuple(task.id for task in spec.tasks),
            task_node_ids=tuple(
                task_node_by_record_id[task.id]
                for task in spec.tasks
                if task.id in task_node_by_record_id
            ),
            dependency_link_ids=tuple(
                link.id
                for link in dependency_links
                if link.source_id in package_by_task_id.values()
                or link.target_id in package_by_task_id.values()
            ),
        ),
        product_definition_graph=ProductDefinitionGraph(
            id=product_graph_id,
            node_ids=product_definition_nodes,
            edge_ids=physical_edges,
            interface_ids=tuple(interface.id for interface in spec.interfaces),
            parameter_ids=tuple(parameter.id for parameter in spec.parameters),
            artifact_ids=tuple(artifact.id for artifact in spec.artifacts),
            configuration_ids=(configuration.id,),
            dependency_link_ids=tuple(
                link.id for link in dependency_links if link.source_id in physical_node_set
            ),
        ),
        claim_evidence_graph=ClaimEvidenceGraph(id=claim_graph_id),
        capability_registry=capability_registry,
        notebook=notebook,
    )


def _signal_hits(text: str, signals: Iterable[str]) -> tuple[str, ...]:
    return tuple(signal for signal in signals if signal.casefold() in text)


def _stable(prefix: str, text: str) -> str:
    return f"{prefix}-{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def _planner_capability_snapshot(
    spec: UniversalDesignSpec,
    graph: DesignGraph,
    created_at: str,
) -> CapabilityRecord:
    provenance_hash = content_sha256(
        {
            "contract": ENGINEERING_PROGRAM_CONTRACT_VERSION,
            "spec_schema": spec.schema_version,
            "graph_schema": graph.schema_version,
        }
    )
    return CapabilityRecord(
        id=_stable("capability", f"{spec.project_id}:program-materialization"),
        capability_key="engineering_program.materialize",
        version=ENGINEERING_PROGRAM_CONTRACT_VERSION,
        availability="available",
        applicability=CapabilityApplicability(
            stages=("planning",),
            methods=("deterministic canonical materialization",),
            inputs=("UniversalDesignSpec", "DesignGraph"),
            outputs=("EngineeringProgram",),
            exclusions=("Does not execute analyses, tests, approvals, or release authority.",),
        ),
        provenance=CapabilityProvenance(
            provider="lattice-design-planner",
            source_identity="design_planner.engineering_program.build_engineering_program",
            captured_at=created_at,
            content_hash=provenance_hash,
        ),
        tests=(
            CapabilityTestRecord(
                id=_stable("capability-test", f"{spec.project_id}:materialization"),
                test_name="canonical-input-identity",
                result="pass",
                executed_at=created_at,
                artifact_hash=content_sha256(
                    {
                        "project_id": spec.project_id,
                        "revision_id": spec.revision_id,
                        "graph_hash": graph.canonical_hash(),
                    }
                ),
            ),
        ),
        security=CapabilitySecurity(
            trust_class="deterministic_local",
            containment="no generated code execution",
            network_access="none",
            filesystem_access="none",
            data_classifications=("canonical project state",),
            known_risks=("Input semantics can remain incomplete or ambiguous.",),
        ),
        limits=("Materializes declared records only; it does not create engineering truth.",),
        acquisition=CapabilityAcquisition(
            mode="built_in",
            source="lattice-design-planner",
            acquired_at=created_at,
            approval_required=False,
            license_or_terms="repository distribution terms",
        ),
    )


def _operating_environments(
    spec: UniversalDesignSpec,
    created_at: str,
) -> tuple[OperatingEnvironment, ...]:
    environments: list[OperatingEnvironment] = []
    for index, raw in enumerate(spec.environments):
        identifier = raw.get("id")
        environments.append(
            OperatingEnvironment(
                id=_stable(
                    "operating-environment",
                    f"{spec.project_id}:{index}",
                ),
                name=str(raw.get("name", f"Environment {index + 1}")),
                description=str(raw.get("description", "Declared operating environment.")),
                conditions=tuple(str(value) for value in raw.get("conditions", ())),
                hazards=tuple(str(value) for value in raw.get("hazards", ())),
                applicable_standard_ids=tuple(
                    str(value) for value in raw.get("applicable_standard_ids", ())
                ),
                source_references=tuple(
                    [
                        *([identifier] if isinstance(identifier, str) else []),
                        *(str(value) for value in raw.get("source_references", ())),
                    ]
                ),
            )
        )
    if not environments:
        environments.append(
            OperatingEnvironment(
                id=_stable("operating-environment", f"{spec.project_id}:nominal"),
                name="Nominal declared environment",
                description=(
                    "; ".join(spec.operating_context)
                    or "Environment details are pending stakeholder clarification."
                ),
                conditions=tuple(spec.operating_context),
                source_references=(created_at,),
            )
        )
    return tuple(environments)
