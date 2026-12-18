from __future__ import annotations

from dataclasses import replace

import pytest

from engineering_workspaces.adversarial import (
    AdversarialScenario,
    BaseSolidKind,
    CompositionGrammar,
    CompositionSpec,
    EvidenceKind,
    FailureKind,
    FeatureKind,
    ManufacturingKind,
    MaterialProperties,
    RequirementDomain,
    ResourceBudget,
    ScenarioStatus,
)


def _available_plugins(composition: CompositionSpec) -> tuple[str, ...]:
    capability = composition.required_plugin_capability
    return (capability,) if capability is not None else ()


def test_provider_free_corpus_is_deterministic_hierarchical_and_noun_agnostic() -> None:
    first = CompositionGrammar("universal-workbench-v1").corpus(24)
    second = CompositionGrammar("universal-workbench-v1").corpus(24)

    assert [item.as_mapping() for item in first] == [
        item.as_mapping() for item in second
    ]
    assert len({item.composition_id for item in first}) == 24
    assert {solid for item in first for solid in item.base_solids} == set(
        BaseSolidKind
    )
    assert {item.manufacturing for item in first} == set(ManufacturingKind)
    assert all(item.actual_assembly_depth() == item.assembly_depth for item in first)
    assert all(
        set(component.body_id for component in item.assembly_components)
        == set(item.body_ids)
        for item in first
    )
    assert all(
        constraint.body_a in item.body_ids
        and constraint.body_b in item.body_ids
        for item in first
        for constraint in item.interface_constraints
    )
    assert any(item.imported_references for item in first)
    assert any(item.required_plugin_capability is not None for item in first)
    serialized = repr([item.as_mapping() for item in first]).casefold()
    for named_product in ("bracket", "mount", "gearbox", "pulley", "housing"):
        assert named_product not in serialized


def test_units_canonicalize_and_tolerance_only_invalidates_dimensional_evidence() -> None:
    composition = CompositionGrammar("metamorphic-units").generate(3)
    primary = next(
        parameter
        for parameter in composition.parameters
        if parameter.parameter_id == "parameter-primary-span"
    )
    canonicalized = composition.revise_parameter_mm(
        primary.parameter_id,
        primary.canonical_mm,
    )
    revised_tolerance = composition.revise_tolerance_mm(
        primary.parameter_id,
        primary.tolerance_mm * 2.0,
    )

    assert (
        composition.with_display_unit("in").geometry_input_hash()
        == composition.with_display_unit("mm").geometry_input_hash()
        == canonicalized.geometry_input_hash()
    )
    assert revised_tolerance.geometry_input_hash() == composition.geometry_input_hash()
    assert (
        revised_tolerance.dimensional_input_hash()
        != composition.dimensional_input_hash()
    )
    assert (
        revised_tolerance.module_input_hashes()
        == composition.module_input_hashes()
    )


def test_one_local_parameter_invalidates_only_its_dependent_module_and_descendants() -> None:
    composition = CompositionGrammar("selective-invalidation").generate(7)
    before_modules = composition.module_input_hashes()
    before_artifacts = composition.canonical_execution_artifacts()
    revised = composition.revise_parameter_mm(
        "parameter-primary-span",
        next(
            parameter.canonical_mm + 1.0
            for parameter in composition.parameters
            if parameter.parameter_id == "parameter-primary-span"
        ),
    )
    after_modules = revised.module_input_hashes()
    after_artifacts = revised.canonical_execution_artifacts()
    changed_body_id = composition.body_ids[0]

    assert before_modules[changed_body_id] != after_modules[changed_body_id]
    assert all(
        before_modules[body_id] == after_modules[body_id]
        for body_id in composition.body_ids[1:]
    )
    assert (
        before_artifacts[f"build:{changed_body_id}"]
        != after_artifacts[f"build:{changed_body_id}"]
    )
    assert all(
        before_artifacts[f"build:{body_id}"]
        == after_artifacts[f"build:{body_id}"]
        for body_id in composition.body_ids[1:]
    )
    assert before_artifacts["assemble"] != after_artifacts["assemble"]
    assert before_artifacts["publish"] != after_artifacts["publish"]


def test_interface_orientation_changes_assembly_without_rewriting_part_modules() -> None:
    composition = CompositionGrammar("mate-orientation").generate(5)
    first_interface = composition.interface_constraints[0]
    revised = replace(
        composition,
        interface_constraints=(
            replace(
                first_interface,
                orientation_degrees=first_interface.orientation_degrees + 90.0,
            ),
            *composition.interface_constraints[1:],
        ),
    )

    assert revised.module_input_hashes() == composition.module_input_hashes()
    assert revised.geometry_input_hash() == composition.geometry_input_hash()
    assert revised.assembly_input_hash() != composition.assembly_input_hash()
    assert (
        revised.canonical_execution_artifacts()["assemble"]
        != composition.canonical_execution_artifacts()["assemble"]
    )


def test_material_mutation_changes_analysis_but_not_nominal_geometry_or_views() -> None:
    composition = CompositionGrammar("material-metamorphism").generate(4)
    revised = composition.with_material(
        MaterialProperties(
            family="metallic-test",
            density_kg_per_mm3=4.50e-6,
            elastic_modulus_mpa=110_000.0,
            yield_strength_mpa=825.0,
        )
    )

    assert revised.geometry_input_hash() == composition.geometry_input_hash()
    assert revised.module_input_hashes() == composition.module_input_hashes()
    assert revised.assembly_input_hash() == composition.assembly_input_hash()
    assert revised.visual_input_hash() == composition.visual_input_hash()
    assert revised.material_input_hash() != composition.material_input_hash()
    assert revised.analysis_input_hash() != composition.analysis_input_hash()

    stale = revised.assess_publication(
        composition.expected_evidence(),
        available_plugin_capabilities=_available_plugins(revised),
    )
    statuses = dict(stale.statuses)
    assert statuses["requirement-material"] == "failed"
    assert statuses["requirement-analysis-static_stress"] == "failed"
    assert not stale.allowed


def test_import_content_and_provenance_have_distinct_invalidation_boundaries() -> None:
    composition = CompositionGrammar("import-lineage").generate(2)
    reference = composition.imported_references[0]
    provenance_only = replace(
        composition,
        imported_references=(
            replace(reference, provenance_sha256="a" * 64),
        ),
    )
    content_change = replace(
        composition,
        imported_references=(
            replace(reference, content_sha256="b" * 64),
        ),
    )
    affected_body = reference.affected_module_ids[0]

    assert provenance_only.geometry_input_hash() == composition.geometry_input_hash()
    assert (
        provenance_only.provenance_input_hash()
        != composition.provenance_input_hash()
    )
    assert content_change.geometry_input_hash() != composition.geometry_input_hash()
    assert (
        content_change.module_input_hashes()[affected_body]
        != composition.module_input_hashes()[affected_body]
    )

    assessment = provenance_only.assess_publication(
        composition.expected_evidence(),
        available_plugin_capabilities=_available_plugins(provenance_only),
    )
    assert dict(assessment.statuses)["requirement-import-provenance"] == "failed"
    assert not assessment.allowed


def test_publication_requires_typed_current_evidence_solver_and_plugin() -> None:
    composition = CompositionGrammar("publication-contract").generate(0)
    plugin = composition.required_plugin_capability
    assert plugin is not None
    evidence = composition.expected_evidence()

    accepted = composition.assess_publication(
        evidence,
        available_plugin_capabilities=(plugin,),
    )
    assert accepted.allowed

    missing_dimensions = dict(evidence)
    missing_dimensions.pop("requirement-dimensional")
    missing = composition.assess_publication(
        missing_dimensions,
        available_plugin_capabilities=(plugin,),
    )
    assert dict(missing.statuses)["requirement-dimensional"] == "unverified"
    assert not missing.allowed

    wrong_type = dict(evidence)
    wrong_type["requirement-dimensional"] = replace(
        evidence["requirement-dimensional"],
        kind=EvidenceKind.VIEWPORT_CAPTURE,
    )
    rejected_type = composition.assess_publication(
        wrong_type,
        available_plugin_capabilities=(plugin,),
    )
    assert dict(rejected_type.statuses)["requirement-dimensional"] == "failed"
    assert not rejected_type.allowed

    failed_solver = composition.assess_publication(
        evidence,
        solver_converged=False,
        available_plugin_capabilities=(plugin,),
    )
    assert all(
        status == "failed"
        for requirement_id, status in failed_solver.statuses
        if requirement_id.startswith("requirement-analysis-")
    )
    assert not failed_solver.allowed

    missing_plugin = composition.assess_publication(evidence)
    assert dict(missing_plugin.statuses)["requirement-plugin"] == "unsupported"
    assert not missing_plugin.allowed


def test_plugin_content_change_invalidates_only_plugin_dependent_contract() -> None:
    composition = CompositionGrammar("plugin-content").generate(0)
    plugin = composition.required_plugin_capability
    assert plugin is not None
    revised = composition.with_plugin_content_hash("c" * 64)
    before = composition.canonical_execution_artifacts()
    after = revised.canonical_execution_artifacts()

    assert revised.geometry_input_hash() == composition.geometry_input_hash()
    assert all(
        before[f"build:{body_id}"] == after[f"build:{body_id}"]
        for body_id in composition.body_ids
    )
    assert before["plugin"] != after["plugin"]
    assert (
        before["verify:requirement-plugin"]
        != after["verify:requirement-plugin"]
    )
    assert before["publish"] != after["publish"]

    stale = revised.assess_publication(
        composition.expected_evidence(),
        available_plugin_capabilities=(plugin,),
    )
    assert dict(stale.statuses)["requirement-plugin"] == "failed"
    assert not stale.allowed


def test_camera_only_change_leaves_geometry_and_analysis_unchanged() -> None:
    composition = CompositionGrammar("camera-only").generate(8)
    revised = composition.with_camera("view-primary", (-1.0, 1.0, 1.0))

    assert revised.geometry_input_hash() == composition.geometry_input_hash()
    assert revised.assembly_input_hash() == composition.assembly_input_hash()
    assert revised.analysis_input_hash() == composition.analysis_input_hash()
    assert revised.visual_input_hash() != composition.visual_input_hash()


def test_independent_node_reordering_produces_identical_artifact_hashes() -> None:
    composition = CompositionGrammar("order-invariance").generate(9)
    default_order = composition.execution_order()
    build_nodes = tuple(
        node_id for node_id in default_order if node_id.startswith("build:")
    )
    reordered = tuple(reversed(build_nodes)) + tuple(
        node_id
        for node_id in default_order
        if not node_id.startswith("build:")
    )

    assert composition.canonical_execution_artifacts(
        node_order=reordered
    ) == composition.canonical_execution_artifacts()


def test_recoverable_failures_preserve_order_and_reach_publication() -> None:
    scenario = CompositionGrammar("repair-order").scenario(
        1,
        permutation_index=1,
    )

    result = scenario.execute()

    assert result.status is ScenarioStatus.SUCCEEDED
    assert result.published
    assert result.checkpoint.repair_attempts_used == 2
    invalid_source = next(
        index
        for index, event in enumerate(result.checkpoint.event_log)
        if FailureKind.INVALID_SOURCE.value in event
    )
    wrong_units = next(
        index
        for index, event in enumerate(result.checkpoint.event_log)
        if FailureKind.WRONG_UNITS.value in event
    )
    assert invalid_source < wrong_units
    assert "publish" in result.checkpoint.completed_node_ids


def test_cancellation_stops_descendants_and_resume_reuses_completed_artifact() -> None:
    scenario = CompositionGrammar("cancellation").scenario(
        3,
        permutation_index=3,
    )
    cancelled = scenario.execute()

    assert cancelled.status is ScenarioStatus.CANCELLED
    assert not cancelled.published
    cancellation_node = scenario.cancellation_after_node
    assert cancellation_node is not None
    completed_before_resume = dict(cancelled.checkpoint.artifact_hashes)
    assert cancellation_node in completed_before_resume
    assert "assemble" not in completed_before_resume
    assert "publish" not in completed_before_resume

    resumed = scenario.execute(cancelled.checkpoint)

    assert resumed.status is ScenarioStatus.SUCCEEDED
    assert resumed.published
    assert (
        dict(resumed.checkpoint.artifact_hashes)[cancellation_node]
        == completed_before_resume[cancellation_node]
    )
    assert (
        resumed.checkpoint.attempts_by_node
        == scenario.execute(cancelled.checkpoint).checkpoint.attempts_by_node
    )


def test_application_restart_resumes_without_rebuilding_completed_siblings() -> None:
    scenario = CompositionGrammar("restart").scenario(
        6,
        permutation_index=2,
    )
    interrupted = scenario.execute()

    assert interrupted.status is ScenarioStatus.INTERRUPTED
    assert interrupted.failure_kind is FailureKind.PROVIDER_INTERRUPTION
    assert not interrupted.published
    completed_before_restart = dict(interrupted.checkpoint.artifact_hashes)
    assert completed_before_restart
    assert "assemble" not in completed_before_restart

    resumed = scenario.execute(interrupted.checkpoint)

    assert resumed.status is ScenarioStatus.SUCCEEDED
    assert resumed.published
    resumed_artifacts = dict(resumed.checkpoint.artifact_hashes)
    assert all(
        resumed_artifacts[node_id] == artifact_hash
        for node_id, artifact_hash in completed_before_restart.items()
    )
    resumed_attempts = dict(resumed.checkpoint.attempts_by_node)
    assert all(
        resumed_attempts[node_id] == 1 for node_id in completed_before_restart
    )


def test_solver_plugin_and_budget_failures_never_publish() -> None:
    grammar = CompositionGrammar("fail-closed")
    solver_failure = grammar.scenario(4, permutation_index=4).execute()
    plugin_failure = grammar.scenario(0, permutation_index=5).execute()
    bounded_composition = replace(
        grammar.generate(1),
        resource_budget=ResourceBudget(
            max_model_calls=1,
            max_repair_attempts=0,
            max_execution_steps=1,
            max_artifact_bytes=32,
        ),
    )
    budget_failure = AdversarialScenario(
        composition=bounded_composition,
        available_plugin_capabilities=_available_plugins(bounded_composition),
    ).execute()

    assert solver_failure.status is ScenarioStatus.FAILED
    assert solver_failure.failure_kind is FailureKind.SOLVER_NON_CONVERGENCE
    assert plugin_failure.status is ScenarioStatus.FAILED
    assert plugin_failure.failure_kind is FailureKind.PLUGIN_FAILURE
    assert budget_failure.status is ScenarioStatus.FAILED
    assert all(
        not result.published
        and "publish" not in result.checkpoint.completed_node_ids
        for result in (solver_failure, plugin_failure, budget_failure)
    )


def test_saved_inputs_reproduce_and_stale_checkpoint_is_rejected() -> None:
    grammar = CompositionGrammar("checkpoint-binding")
    scenario = grammar.scenario(11)
    first = scenario.execute()
    second = scenario.execute()

    assert first.status is ScenarioStatus.SUCCEEDED
    assert first.checkpoint.checkpoint_hash() == second.checkpoint.checkpoint_hash()
    assert first.checkpoint.artifact_hashes == second.checkpoint.artifact_hashes

    first_node, _first_hash = first.checkpoint.artifact_hashes[0]
    corrupted = replace(
        first.checkpoint,
        artifact_hashes=(
            (first_node, "0" * 64),
            *first.checkpoint.artifact_hashes[1:],
        ),
    )
    with pytest.raises(ValueError, match="corrupted artifact"):
        scenario.execute(corrupted)

    changed = scenario.composition.revise_parameter_mm(
        "parameter-primary-span",
        next(
            parameter.canonical_mm + 1.0
            for parameter in scenario.composition.parameters
            if parameter.parameter_id == "parameter-primary-span"
        ),
    )
    with pytest.raises(ValueError, match="stale composition"):
        AdversarialScenario(
            composition=changed,
            available_plugin_capabilities=_available_plugins(changed),
        ).execute(first.checkpoint)


def test_corpus_requires_real_feature_and_requirement_composition() -> None:
    corpus = CompositionGrammar("feature-breadth").corpus(32)

    assert any(FeatureKind.SHELL in item.features for item in corpus)
    assert any(FeatureKind.PATTERN in item.features for item in corpus)
    assert any(FeatureKind.THREAD in item.features for item in corpus)
    assert any(item.assembly_depth >= 3 for item in corpus)
    assert all(item.load_cases and item.manufacturing_rules for item in corpus)
    domains = {
        contract.domain
        for composition in corpus
        for contract in composition.requirement_contracts()
    }
    assert domains == set(RequirementDomain)
