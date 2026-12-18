from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from design_state import (
    DesignEdge,
    DesignGraph,
    DesignNode,
    EvidenceApplicabilityTarget,
    FactClassification,
    ImageObservationRecord,
    Provenance,
    ReleaseState,
    UniversalDesignSpec,
    UniversalEvidenceRecord,
    UniversalProjectState,
    VerificationResult,
    WorkState,
    canonical_json_bytes,
    content_sha256,
    evaluate_formula,
    normalize_quantity,
)


def _provenance() -> Provenance:
    return Provenance(
        classification=FactClassification.MODEL_PROPOSAL,
        actor="test",
        created_at="2026-07-25T00:00:00Z",
    )


def _graph() -> DesignGraph:
    provenance = _provenance()
    nodes = [
        DesignNode(id="node-project", node_type="project", name="P", revision_id="revision-one", provenance=provenance),
        DesignNode(id="node-left", node_type="part", name="Left", revision_id="revision-one", provenance=provenance),
        DesignNode(id="node-right", node_type="part", name="Right", revision_id="revision-one", provenance=provenance),
        DesignNode(id="node-left-task", node_type="task", name="Left task", revision_id="revision-one", provenance=provenance),
        DesignNode(id="node-right-task", node_type="task", name="Right task", revision_id="revision-one", provenance=provenance),
    ]
    edges = [
        DesignEdge(id="edge-project-left", edge_type="contains", source_node_id="node-project", target_node_id="node-left", revision_id="revision-one", provenance=provenance),
        DesignEdge(id="edge-project-right", edge_type="contains", source_node_id="node-project", target_node_id="node-right", revision_id="revision-one", provenance=provenance),
        DesignEdge(id="edge-left-task", edge_type="drives", source_node_id="node-left", target_node_id="node-left-task", revision_id="revision-one", propagates_change=True, provenance=provenance),
        DesignEdge(id="edge-right-task", edge_type="drives", source_node_id="node-right", target_node_id="node-right-task", revision_id="revision-one", propagates_change=True, provenance=provenance),
    ]
    return DesignGraph(graph_id="graph-test", project_id="project-test", revision_id="revision-one", nodes=nodes, edges=edges)


def test_incremental_invalidation_preserves_unaffected_branch() -> None:
    revised = _graph().invalidate(
        ["node-left"],
        new_revision_id="revision-two",
        reason="left interface changed",
        created_at="2026-07-25T00:01:00Z",
    )
    by_id = {node.id: node for node in revised.nodes}
    assert revised.invalidations[-1].affected_node_ids == ["node-left-task"]
    assert by_id["node-left-task"].stale is True
    assert by_id["node-right-task"].stale is False
    assert all(edge.revision_id == "revision-two" for edge in revised.edges)


def test_graph_rejects_unknown_reference_and_containment_cycle() -> None:
    payload = _graph().model_dump(mode="json")
    payload["edges"].append(
        {
            **payload["edges"][0],
            "id": "edge-cycle-back",
            "source_node_id": "node-left",
            "target_node_id": "node-project",
        }
    )
    with pytest.raises(ValidationError, match="physical containment"):
        DesignGraph.model_validate(payload)


def test_graph_rejects_change_propagation_cycle() -> None:
    payload = _graph().model_dump(mode="json")
    payload["edges"].append(
        {
            **payload["edges"][2],
            "id": "edge-propagation-cycle",
            "source_node_id": "node-left-task",
            "target_node_id": "node-left",
        }
    )
    with pytest.raises(ValidationError, match="change propagation"):
        DesignGraph.model_validate(payload)


def test_units_and_safe_formula_evaluation() -> None:
    inch = normalize_quantity(1, "in")
    millimetre = normalize_quantity(25.4, "mm")
    assert inch.value == pytest.approx(millimetre.value)
    assert evaluate_formula("width * 2", {"width": inch}).value == pytest.approx(0.0508)
    with pytest.raises(Exception):
        evaluate_formula("__import__('os').system('true')", {})


def test_unscaled_image_cannot_claim_exact_dimension() -> None:
    with pytest.raises(ValidationError, match="unscaled image"):
        ImageObservationRecord(
            id="observation-test",
            attachment_id="attachment-test",
            image_hash="a" * 64,
            mime_type="image/png",
            width_px=100,
            height_px=100,
            observation_type="dimension",
            description="looks 42 mm wide",
            scale_available=False,
            exact_dimension_claim=True,
            confidence=0.8,
            model_provider="test",
            model_id="vision-test",
        )


def test_unknown_fields_round_trip_and_tampering_fails() -> None:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan("Design a novel compliant widget", use_model=False)
    payload = state.model_dump(mode="json")
    payload["future_extension"] = {"solver": "future"}
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )
    state_with_extension = UniversalProjectState.model_validate(payload)
    assert state_with_extension.model_dump()["future_extension"] == {"solver": "future"}

    tampered = deepcopy(payload)
    tampered["spec"]["original_user_request"] = "changed without resealing"
    with pytest.raises(ValidationError, match="state_hash"):
        UniversalProjectState.model_validate(tampered)


def test_initial_revision_snapshot_hash_and_authoritative_revision_integrity() -> None:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan(
        "Design a deterministic linkage.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )

    assert len(state.revision_history) == 1
    entry = state.revision_history[0]
    assert entry.parent_revision_id is None
    assert entry.revision_id == state.spec.revision_id
    assert entry.snapshot == state.revision_snapshot()
    assert entry.state_hash == state.calculate_revision_snapshot_hash()

    changed_spec = state.spec.model_copy(
        update={"normalized_engineering_intent": "changed without a revision"}
    )
    with pytest.raises(ValueError, match="same revision"):
        state.commit_revision(
            spec=changed_spec,
            graph=state.graph,
            engineering_program=state.engineering_program,
            actor="test",
            reason="illegal amendment",
            created_at="2026-07-25T12:35:00Z",
        )


def test_legacy_payload_without_engineering_program_remains_byte_canonical() -> None:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan(
        "Design a legacy-compatible mechanism.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    payload = state.model_dump(mode="json")
    payload.pop("engineering_program")
    payload["revision_history"] = []
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )

    decoded = UniversalProjectState.model_validate(payload)

    assert decoded.engineering_program is None
    assert "engineering_program" not in decoded.model_dump(mode="json")
    assert decoded.state_hash == decoded.calculate_state_hash()


def test_legacy_truncated_revision_ancestry_remains_parseable() -> None:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan(
        "Design a legacy-compatible mechanism 20 mm wide.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    revised = state.revise_parameter(
        state.spec.parameters[0].id,
        canonical_value=0.021,
        original_value_text="21 mm",
        original_units="mm",
        canonical_units="m",
        new_revision_id="revision-legacy-second",
        actor="user",
        reason="legacy revision",
        created_at="2026-07-25T13:00:00Z",
    )
    payload = revised.model_dump(mode="json")
    payload.pop("engineering_program")
    latest = payload["revision_history"][-1]
    latest.pop("snapshot")
    latest.pop("hash_scope")
    payload["revision_history"] = [latest]
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )

    decoded = UniversalProjectState.model_validate(payload)

    assert decoded.revision_history[0].parent_revision_id == state.spec.revision_id


def test_dangling_evidence_cannot_satisfy_a_requirement() -> None:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan("Design an unfamiliar compliant mechanism", use_model=False)
    requirement = state.spec.requirements[0].model_copy(
        update={"evidence_ids": ["evidence-that-does-not-exist"]}
    )
    spec = state.spec.model_copy(
        update={"requirements": [requirement, *state.spec.requirements[1:]]}
    )

    with pytest.raises(ValidationError, match="unknown evidence"):
        UniversalProjectState.seal(
            id=state.id,
            spec=spec,
            graph=state.graph,
        )


def _state_with_applicability_evidence() -> UniversalProjectState:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan(
        "Design a 40 mm mechanism and retain exact verification context.",
        use_model=False,
        created_at="2026-07-25T00:00:00Z",
    )
    requirement = state.spec.requirements[0]
    assert state.engineering_program is not None
    evidence = UniversalEvidenceRecord(
        id="evidence-applicability",
        evidence_type="deterministic_verification",
        producer="fixture-verifier",
        tool_id="fixture.applicability",
        tool_version="1.0.0",
        input_hashes=state.spec.input_hashes,
        output_hashes=["a" * 64],
        units="mm",
        method="provider-free applicability fixture",
        created_at="2026-07-25T00:30:00Z",
        requirement_ids=[requirement.id],
        configuration_ids=[state.engineering_program.configurations[0].id],
        revision_id=state.spec.revision_id,
        result=VerificationResult.PASS,
        provenance=_provenance(),
    )
    return UniversalProjectState.seal(
        id=state.id,
        spec=state.spec.model_copy(update={"evidence": [evidence]}),
        graph=state.graph,
        engineering_program=state.engineering_program,
    )


def _release_ready_applicability_state() -> UniversalProjectState:
    state = _state_with_applicability_evidence()
    evidence = state.spec.evidence[0]
    requirement = state.spec.requirements[0].model_copy(
        update={"evidence_ids": [evidence.id]}
    )
    criterion = state.spec.verification_criteria[0].model_copy(
        update={
            "result": VerificationResult.PASS,
            "evidence_ids": [evidence.id],
        }
    )
    tasks = [
        task.model_copy(
            update={
                "status": WorkState.COMPLETED,
                "result": VerificationResult.PASS,
                "evidence_ids": [evidence.id],
                "output_hashes": evidence.output_hashes,
            }
        )
        if task.id == criterion.verification_task_id
        else task
        for task in state.spec.tasks
    ]
    return UniversalProjectState.seal(
        id=state.id,
        spec=state.spec.model_copy(
            update={
                "requirements": [requirement],
                "verification_criteria": [criterion],
                "tasks": tasks,
            }
        ),
        graph=state.graph,
        engineering_program=state.engineering_program,
    )


def _carried_target_state(
    state: UniversalProjectState,
    *,
    target_update: dict[str, str] | None = None,
    carried_update: dict[str, object] | None = None,
    branch_id: str | None = None,
) -> UniversalProjectState:
    target_revision_id = "revision-applicability-target"
    target_branch_id = branch_id or state.spec.branch_id
    graph = state.graph.model_copy(
        update={
            "parent_revision_id": state.graph.revision_id,
            "revision_id": target_revision_id,
            "branch_id": target_branch_id,
            "nodes": [
                node.model_copy(update={"revision_id": target_revision_id})
                for node in state.graph.nodes
            ],
            "edges": [
                edge.model_copy(update={"revision_id": target_revision_id})
                for edge in state.graph.edges
            ],
            "workflow": [
                stage.model_copy(update={"graph_revision_id": target_revision_id})
                for stage in state.graph.workflow
            ],
        }
    )
    program = (
        state.engineering_program.model_copy(
            update={
                "parent_revision_id": state.engineering_program.revision_id,
                "revision_id": target_revision_id,
                "updated_at": "2026-07-25T01:00:00Z",
            }
        )
        if state.engineering_program is not None
        else None
    )
    spec = state.spec.model_copy(
        update={
            "parent_revision_id": state.spec.revision_id,
            "revision_id": target_revision_id,
            "branch_id": target_branch_id,
            "updated_at": "2026-07-25T01:00:00Z",
            "tasks": [
                task.model_copy(update={"graph_revision_id": target_revision_id})
                for task in state.spec.tasks
            ],
            "alternatives": [
                alternative.model_copy(
                    update={"graph_revision_id": target_revision_id}
                )
                for alternative in state.spec.alternatives
            ],
        }
    )
    evidence = state.spec.evidence[0]
    target: EvidenceApplicabilityTarget | None = (
        UniversalProjectState._derive_evidence_applicability_target(
            spec=spec,
            graph=graph,
            engineering_program=program,
            evidence=evidence,
        )
    )
    assert target is not None
    if target_update:
        target = target.model_copy(update=target_update)
    carried = evidence.model_copy(
        update={
            "dependency_fingerprint": target.dependency_fingerprint,
            "configuration_fingerprint": target.configuration_fingerprint,
            "applicability_fingerprint": target.applicability_fingerprint,
            "applicability_target": target,
            "validity": "carried_forward",
            "carried_forward_from_revision_id": evidence.revision_id,
            **(carried_update or {}),
        }
    )
    return state.commit_revision(
        spec=spec.model_copy(update={"evidence": [carried]}),
        graph=graph,
        engineering_program=program,
        actor="test",
        reason="exercise carried evidence applicability",
        created_at="2026-07-25T01:00:00Z",
    )


def test_same_revision_passing_evidence_is_current_without_a_target() -> None:
    state = _state_with_applicability_evidence()
    evidence = state.spec.evidence[0]

    assert evidence.applicability_target is None
    assert evidence.is_current_for(state.spec.revision_id)
    assert state.evidence_is_current(evidence)
    assert not evidence.model_copy(update={"result": VerificationResult.FAIL}).is_current_for(
        state.spec.revision_id
    )


@pytest.mark.parametrize(
    ("target_update", "carried_update"),
    [
        ({}, {"applicability_target": None}),
        ({"target_revision_id": "revision-wrong-target"}, {}),
        ({"dependency_fingerprint": "d" * 64}, {}),
        ({"configuration_fingerprint": "d" * 64}, {}),
        ({"applicability_fingerprint": "d" * 64}, {}),
        (
            {
                "dependency_fingerprint": "d" * 64,
                "configuration_fingerprint": "e" * 64,
                "applicability_fingerprint": "f" * 64,
            },
            {},
        ),
        ({}, {"carried_forward_from_revision_id": None}),
        ({}, {"carried_forward_from_revision_id": "revision-wrong-origin"}),
        (
            {},
            {
                "revision_id": "revision-unrelated-origin",
                "carried_forward_from_revision_id": "revision-unrelated-origin",
            },
        ),
        ({}, {"dependency_fingerprint": "d" * 64}),
        ({}, {"configuration_fingerprint": "d" * 64}),
        ({}, {"applicability_fingerprint": "d" * 64}),
    ],
    ids=[
        "missing-target",
        "wrong-revision",
        "dependency-mismatch",
        "configuration-mismatch",
        "applicability-mismatch",
        "arbitrary-digests",
        "missing-origin",
        "wrong-origin",
        "unrelated-origin",
        "duplicate-dependency-mismatch",
        "duplicate-configuration-mismatch",
        "duplicate-applicability-mismatch",
    ],
)
def test_carried_evidence_fails_closed_without_exact_target_context(
    target_update: dict[str, str],
    carried_update: dict[str, object],
) -> None:
    carried = _carried_target_state(
        _state_with_applicability_evidence(),
        target_update=target_update,
        carried_update=carried_update,
    )
    evidence = carried.spec.evidence[0]

    assert not evidence.is_current_for(carried.spec.revision_id)
    assert not carried.evidence_is_current(evidence)


def test_carried_evidence_requires_the_exact_target_branch() -> None:
    state = _state_with_applicability_evidence()
    carried = _carried_target_state(
        state,
        target_update={"target_branch_id": "branch-independent-experiment"},
    )

    assert not carried.evidence_is_current(carried.spec.evidence[0])


def test_project_derived_context_accepts_exact_carried_evidence() -> None:
    carried = _carried_target_state(_state_with_applicability_evidence())
    evidence = carried.spec.evidence[0]

    assert not evidence.is_current_for(carried.spec.revision_id)
    assert carried.evidence_is_current(evidence)


def test_branch_transition_binds_parent_branch_and_carried_evidence() -> None:
    parent = _state_with_applicability_evidence()
    child = _carried_target_state(
        parent,
        branch_id="branch-independent-experiment",
    )

    assert [entry.branch_id for entry in child.revision_history] == [
        parent.spec.branch_id,
        "branch-independent-experiment",
    ]
    assert child.revision_history[-1].parent_revision_id == parent.spec.revision_id
    assert child.revision_history[-1].parent_branch_id == parent.spec.branch_id
    assert child.spec.parent_revision_id == parent.spec.revision_id
    assert child.graph.parent_revision_id == parent.graph.revision_id
    assert child.engineering_program is not None
    assert parent.engineering_program is not None
    assert (
        child.engineering_program.parent_revision_id
        == parent.engineering_program.revision_id
    )
    assert child.evidence_is_current(child.spec.evidence[0])


def test_revision_history_rejects_relabeling_a_retained_snapshot() -> None:
    child = _carried_target_state(
        _state_with_applicability_evidence(),
        branch_id="branch-independent-experiment",
    )
    payload = child.model_dump(mode="json")
    payload["revision_history"][0]["revision_id"] = "revision-unrelated-origin"
    payload["revision_history"][0]["branch_id"] = "branch-unrelated"
    payload["revision_history"][1]["parent_revision_id"] = "revision-unrelated-origin"
    payload["revision_history"][1]["parent_branch_id"] = "branch-unrelated"
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )

    with pytest.raises(ValidationError, match="snapshot revision identity is stale"):
        UniversalProjectState.model_validate(payload)


def test_revision_history_rejects_rehashed_snapshot_scope_tampering() -> None:
    child = _carried_target_state(_state_with_applicability_evidence())
    payload = child.model_dump(mode="json")
    origin = payload["revision_history"][0]
    origin["snapshot"]["hash_scope"] = "different-or-unsupported-scope"
    origin["state_hash"] = content_sha256(origin["snapshot"])
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )

    with pytest.raises(ValidationError, match="snapshot hash scope is stale"):
        UniversalProjectState.model_validate(payload)


def test_revision_history_rejects_divergent_program_parentage() -> None:
    parent = _state_with_applicability_evidence()
    child = _carried_target_state(
        parent,
        branch_id="branch-independent-experiment",
    )
    assert child.engineering_program is not None
    divergent_program = child.engineering_program.model_copy(
        update={"parent_revision_id": "revision-unrelated-program-parent"}
    )

    with pytest.raises(ValueError, match="program parent"):
        UniversalProjectState.seal(
            id=child.id,
            spec=child.spec,
            graph=child.graph,
            engineering_program=divergent_program,
            revision_history=parent.revision_history,
        )
    with pytest.raises(ValueError, match="program parent"):
        UniversalProjectState.seal(
            id=child.id,
            spec=child.spec,
            graph=child.graph,
            engineering_program=divergent_program,
            revision_history=[],
        )

    payload = child.model_dump(mode="json")
    latest = payload["revision_history"][-1]
    latest["snapshot"]["engineering_program"]["parent_revision_id"] = []
    latest["state_hash"] = content_sha256(latest["snapshot"])
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )
    with pytest.raises(ValidationError, match="program parent"):
        UniversalProjectState.model_validate(payload)


def test_minor_contract_upgrade_preserves_compatible_retained_history() -> None:
    parent = _state_with_applicability_evidence()
    payload = parent.model_dump(mode="json")
    payload["contract_version"] = "1.0.0"
    payload["revision_history"][0]["snapshot"]["contract_version"] = "1.0.0"
    payload["revision_history"][0]["state_hash"] = content_sha256(
        payload["revision_history"][0]["snapshot"]
    )
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )
    compatible_parent = UniversalProjectState.model_validate(payload)

    child = _carried_target_state(
        compatible_parent,
        branch_id="branch-independent-experiment",
    )

    assert child.contract_version != compatible_parent.contract_version
    assert child.revision_history[0].snapshot is not None
    assert (
        child.revision_history[0].snapshot["contract_version"]
        == compatible_parent.contract_version
    )
    assert child.revision_history[-1].parent_branch_id == parent.spec.branch_id
    assert child.evidence_is_current(child.spec.evidence[0])


def test_snapshotless_legacy_ancestry_cannot_authorize_carried_evidence() -> None:
    carried = _carried_target_state(_state_with_applicability_evidence())
    payload = carried.model_dump(mode="json")
    payload["revision_history"][0].pop("snapshot")
    payload["revision_history"][0].pop("hash_scope")
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )

    decoded = UniversalProjectState.model_validate(payload)

    assert not decoded.evidence_is_current(decoded.spec.evidence[0])


def test_branch_transition_after_truncated_history_retains_known_parent_branch() -> None:
    parent = _state_with_applicability_evidence()
    payload = parent.model_dump(mode="json")
    payload["revision_history"] = []
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )
    legacy_parent = UniversalProjectState.model_validate(payload)

    child = _carried_target_state(
        legacy_parent,
        branch_id="branch-independent-experiment",
    )

    assert len(child.revision_history) == 1
    assert child.revision_history[0].parent_revision_id == parent.spec.revision_id
    assert child.revision_history[0].parent_branch_id == parent.spec.branch_id
    assert not child.evidence_is_current(child.spec.evidence[0])
    assert UniversalProjectState.model_validate_json(
        child.model_dump_json()
    ).model_dump(mode="json") == child.model_dump(mode="json")


@pytest.mark.parametrize(
    ("branch_id", "parent_branch_id", "error"),
    [
        (
            "branch-independent-experiment",
            None,
            "exact parent branch",
        ),
        (
            "branch-independent-experiment",
            "branch-unrelated",
            "exact parent branch",
        ),
        (
            "main",
            "branch-unrelated",
            "spurious parent branch",
        ),
    ],
)
def test_revision_history_rejects_ambiguous_branch_ancestry(
    branch_id: str,
    parent_branch_id: str | None,
    error: str,
) -> None:
    parent = _state_with_applicability_evidence()
    child = _carried_target_state(parent, branch_id=branch_id)
    payload = child.model_dump(mode="json")
    latest = payload["revision_history"][-1]
    if parent_branch_id is None:
        latest.pop("parent_branch_id", None)
    else:
        latest["parent_branch_id"] = parent_branch_id

    with pytest.raises(ValidationError, match=error):
        UniversalProjectState.model_validate(payload)


def test_verified_spec_accepts_structurally_bound_carried_evidence() -> None:
    carried = _carried_target_state(_release_ready_applicability_state())
    payload = carried.spec.model_dump(mode="json")
    payload["release_state"] = ReleaseState.VERIFIED.value

    spec = UniversalDesignSpec.model_validate(payload)
    evidence = spec.evidence[0]

    assert evidence.is_structurally_applicable_to(
        spec.revision_id,
        branch_id=spec.branch_id,
    )
    assert not evidence.is_current_for(spec.revision_id)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing-target",
        "wrong-target-revision",
        "wrong-target-branch",
        "missing-origin",
        "wrong-origin",
        "same-revision-carried",
        "duplicate-dependency",
        "duplicate-configuration",
        "duplicate-applicability",
    ],
)
def test_verified_spec_rejects_structurally_invalid_carried_evidence(
    mutation: str,
) -> None:
    carried = _carried_target_state(_release_ready_applicability_state())
    payload = carried.spec.model_dump(mode="json")
    payload["release_state"] = ReleaseState.VERIFIED.value
    evidence = payload["evidence"][0]
    target = evidence["applicability_target"]
    if mutation == "missing-target":
        evidence["applicability_target"] = None
    elif mutation == "wrong-target-revision":
        target["target_revision_id"] = "revision-wrong-target"
    elif mutation == "wrong-target-branch":
        target["target_branch_id"] = "branch-wrong-target"
    elif mutation == "missing-origin":
        evidence["carried_forward_from_revision_id"] = None
    elif mutation == "wrong-origin":
        evidence["carried_forward_from_revision_id"] = "revision-wrong-origin"
    elif mutation == "same-revision-carried":
        evidence["revision_id"] = payload["revision_id"]
        evidence["carried_forward_from_revision_id"] = payload["revision_id"]
    elif mutation == "duplicate-dependency":
        evidence["dependency_fingerprint"] = "d" * 64
    elif mutation == "duplicate-configuration":
        evidence["configuration_fingerprint"] = "d" * 64
    else:
        evidence["applicability_fingerprint"] = "d" * 64

    with pytest.raises(ValidationError, match="structurally applicable"):
        UniversalDesignSpec.model_validate(payload)


def test_verified_project_accepts_exact_carried_evidence_context() -> None:
    carried = _carried_target_state(_release_ready_applicability_state())
    spec_payload = carried.spec.model_dump(mode="json")
    spec_payload["release_state"] = ReleaseState.VERIFIED.value
    spec = UniversalDesignSpec.model_validate(spec_payload)

    verified = UniversalProjectState.seal(
        id=carried.id,
        spec=spec,
        graph=carried.graph,
        engineering_program=carried.engineering_program,
        revision_history=carried.revision_history,
    )
    decoded = UniversalProjectState.model_validate(
        verified.model_dump(mode="json", exclude_none=False)
    )

    assert decoded.spec.release_state is ReleaseState.VERIFIED
    assert decoded.evidence_is_current(decoded.spec.evidence[0])


@pytest.mark.parametrize(
    ("target_update", "carried_update"),
    [
        ({"dependency_fingerprint": "d" * 64}, {}),
        ({"configuration_fingerprint": "d" * 64}, {}),
        ({"applicability_fingerprint": "d" * 64}, {}),
        (
            {
                "dependency_fingerprint": "d" * 64,
                "configuration_fingerprint": "e" * 64,
                "applicability_fingerprint": "f" * 64,
            },
            {},
        ),
        (
            {},
            {
                "revision_id": "revision-unrelated-origin",
                "carried_forward_from_revision_id": "revision-unrelated-origin",
            },
        ),
    ],
    ids=[
        "forged-dependency",
        "forged-configuration",
        "forged-applicability",
        "forged-all-context",
        "non-ancestor-origin",
    ],
)
def test_verified_project_rejects_forged_carried_evidence_context(
    target_update: dict[str, str],
    carried_update: dict[str, object],
) -> None:
    carried = _carried_target_state(
        _release_ready_applicability_state(),
        target_update=target_update,
        carried_update=carried_update,
    )
    spec_payload = carried.spec.model_dump(mode="json")
    spec_payload["release_state"] = ReleaseState.VERIFIED.value
    structurally_valid_spec = UniversalDesignSpec.model_validate(spec_payload)

    with pytest.raises(ValidationError, match="authoritative current evidence"):
        UniversalProjectState.seal(
            id=carried.id,
            spec=structurally_valid_spec,
            graph=carried.graph,
            engineering_program=carried.engineering_program,
            revision_history=carried.revision_history,
        )


def test_legacy_evidence_without_applicability_target_keeps_canonical_hash() -> None:
    state = _state_with_applicability_evidence()
    payload = state.model_dump(mode="json")
    payload["contract_version"] = "1.0.0"
    payload["spec"]["schema_version"] = "1.0.0"
    payload["revision_history"] = []
    payload["state_hash"] = content_sha256(
        {key: value for key, value in payload.items() if key != "state_hash"}
    )
    before = canonical_json_bytes(payload)

    decoded = UniversalProjectState.model_validate(payload)

    assert decoded.spec.evidence[0].applicability_target is None
    assert canonical_json_bytes(decoded.model_dump(mode="json")) == before
    assert decoded.state_hash == decoded.calculate_state_hash()


def test_parameter_revision_clears_dependent_requirement_evidence() -> None:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan(
        "Create a mechanism 40 mm wide and verify its geometry",
        use_model=False,
    )
    requirement = state.spec.requirements[0]
    verification_task = next(
        task
        for task in state.spec.tasks
        if task.task_type == "requirement_verification"
    )
    evidence = UniversalEvidenceRecord(
        id="evidence-verification",
        evidence_type="measurement",
        producer="fixture-verifier",
        tool_id="fixture.measure",
        tool_version="1.0.0",
        input_hashes=state.spec.input_hashes,
        output_hashes=["a" * 64],
        units="mm",
        method="provider-free fixture measurement",
        created_at="2026-07-25T00:30:00Z",
        requirement_ids=[requirement.id],
        revision_id=state.spec.revision_id,
        result=VerificationResult.PASS,
        provenance=_provenance(),
    )
    requirements = [
        item.model_copy(update={"evidence_ids": [evidence.id]})
        if item.id == requirement.id
        else item
        for item in state.spec.requirements
    ]
    tasks = [
        item.model_copy(
            update={
                "status": WorkState.COMPLETED,
                "result": VerificationResult.PASS,
                "evidence_ids": [evidence.id],
                "output_hashes": evidence.output_hashes,
            }
        )
        if item.id == verification_task.id
        else item
        for item in state.spec.tasks
    ]
    criteria = [
        item.model_copy(
            update={
                "result": VerificationResult.PASS,
                "evidence_ids": [evidence.id],
            }
        )
        if item.requirement_id == requirement.id
        else item
        for item in state.spec.verification_criteria
    ]
    verified = UniversalProjectState.seal(
        id=state.id,
        spec=state.spec.model_copy(
            update={
                "requirements": requirements,
                "tasks": tasks,
                "verification_criteria": criteria,
                "evidence": [evidence],
            }
        ),
        graph=state.graph,
    )

    revised = verified.revise_parameter(
        state.spec.parameters[0].id,
        canonical_value=0.041,
        original_value_text="41 mm",
        original_units="mm",
        canonical_units="m",
        new_revision_id="revision-evidence-invalidated",
        actor="user",
        reason="width changed",
        created_at="2026-07-25T01:00:00Z",
    )

    revised_requirement = next(
        item for item in revised.spec.requirements if item.id == requirement.id
    )
    revised_criterion = next(
        item
        for item in revised.spec.verification_criteria
        if item.requirement_id == requirement.id
    )
    revised_task = next(
        item for item in revised.spec.tasks if item.id == verification_task.id
    )
    assert revised_requirement.evidence_ids == []
    assert revised_criterion.result == VerificationResult.NOT_EVALUATED
    assert revised_criterion.evidence_ids == []
    assert revised_task.status == WorkState.PENDING
    assert revised_task.evidence_ids == []
    revised_evidence = next(
        item for item in revised.spec.evidence if item.id == evidence.id
    )
    assert revised_evidence.validity == "stale"
    assert revised_evidence.invalidated_by
    assert not revised.evidence_is_current(revised_evidence)


def test_parameter_revision_carries_only_exact_unrelated_evidence_context() -> None:
    state = _state_with_applicability_evidence()
    unrelated = state.spec.evidence[0].model_copy(
        update={
            "id": "evidence-unrelated-context",
            "requirement_ids": [],
            "configuration_ids": [],
        }
    )
    state = UniversalProjectState.seal(
        id=state.id,
        spec=state.spec.model_copy(update={"evidence": [unrelated]}),
        graph=state.graph,
        engineering_program=state.engineering_program,
    )

    revised = state.revise_parameter(
        state.spec.parameters[0].id,
        canonical_value=0.041,
        original_value_text="41 mm",
        original_units="mm",
        canonical_units="m",
        new_revision_id="revision-unrelated-evidence",
        actor="user",
        reason="unrelated parameter context changed",
        created_at="2026-07-25T01:00:00Z",
    )
    carried = revised.spec.evidence[0]

    assert carried.validity == "carried_forward"
    assert carried.applicability_target is not None
    assert carried.applicability_target.target_revision_id == revised.spec.revision_id
    assert revised.evidence_is_current(carried)


def test_parameter_revision_stales_unattached_configuration_bound_evidence() -> None:
    state = _state_with_applicability_evidence()
    evidence = state.spec.evidence[0]
    assert all(
        evidence.id not in record.evidence_ids
        for record in [
            *state.spec.requirements,
            *state.spec.tasks,
            *state.spec.verification_criteria,
        ]
    )

    revised = state.revise_parameter(
        state.spec.parameters[0].id,
        canonical_value=0.041,
        original_value_text="41 mm",
        original_units="mm",
        canonical_units="m",
        new_revision_id="revision-configuration-evidence",
        actor="user",
        reason="configuration parameter changed",
        created_at="2026-07-25T01:00:00Z",
    )
    stale = revised.spec.evidence[0]

    assert stale.validity == "stale"
    assert not revised.evidence_is_current(stale)


def _release_ready_spec() -> UniversalDesignSpec:
    from design_planner import UniversalPlanner

    state = UniversalPlanner().plan(
        "Design a compact mechanism and verify every stated requirement",
        use_model=False,
    )
    payload = state.spec.model_dump(mode="json")
    evidence_by_requirement: dict[str, str] = {}
    evidence_records: list[dict[str, object]] = []
    for index, requirement in enumerate(state.spec.requirements, start=1):
        if not requirement.mandatory:
            continue
        evidence = UniversalEvidenceRecord(
            id=f"evidence-release-{index}",
            evidence_type="deterministic_verification",
            producer="fixture-verifier",
            tool_id="fixture.release",
            tool_version="1.0.0",
            output_hashes=[f"{index:064x}"],
            method="provider-free release fixture",
            created_at="2026-07-25T02:00:00Z",
            requirement_ids=[requirement.id],
            revision_id=state.spec.revision_id,
            result=VerificationResult.PASS,
            provenance=_provenance(),
        )
        evidence_by_requirement[requirement.id] = evidence.id
        evidence_records.append(evidence.model_dump(mode="json"))
    payload["evidence"] = evidence_records
    for requirement in payload["requirements"]:
        evidence_id = evidence_by_requirement.get(requirement["id"])
        if evidence_id is not None:
            requirement["evidence_ids"] = [evidence_id]
    evidence_by_task: dict[str, list[str]] = {}
    for criterion in payload["verification_criteria"]:
        evidence_id = evidence_by_requirement.get(criterion["requirement_id"])
        if not criterion["mandatory"] or evidence_id is None:
            continue
        criterion["result"] = VerificationResult.PASS.value
        criterion["evidence_ids"] = [evidence_id]
        evidence_by_task.setdefault(
            criterion["verification_task_id"],
            [],
        ).append(evidence_id)
    for task in payload["tasks"]:
        task_evidence = evidence_by_task.get(task["id"])
        if task_evidence is None:
            continue
        task["status"] = WorkState.COMPLETED.value
        task["result"] = VerificationResult.PASS.value
        task["evidence_ids"] = sorted(set(task_evidence))
        task["output_hashes"] = [
            next(
                record["output_hashes"][0]
                for record in evidence_records
                if record["id"] == evidence_id
            )
            for evidence_id in task["evidence_ids"]
        ]
    payload["release_state"] = ReleaseState.RELEASED.value
    return UniversalDesignSpec.model_validate(payload)


@pytest.mark.parametrize("mutation", ["failed", "stale", "wrong-requirement"])
def test_released_spec_rejects_invalid_requirement_evidence(mutation: str) -> None:
    payload = _release_ready_spec().model_dump(mode="json")
    target = payload["evidence"][0]
    if mutation == "failed":
        target["result"] = VerificationResult.FAIL.value
    elif mutation == "stale":
        target["revision_id"] = "revision-stale"
    else:
        target["requirement_ids"] = []

    with pytest.raises(ValidationError, match="structurally applicable"):
        UniversalDesignSpec.model_validate(payload)


def test_released_spec_rejects_legacy_unbound_carried_forward_evidence() -> None:
    payload = _release_ready_spec().model_dump(mode="json")
    for evidence in payload["evidence"]:
        evidence["revision_id"] = "revision-prior-applicable"
        evidence["validity"] = "carried_forward"
        evidence["carried_forward_from_revision_id"] = "revision-prior-applicable"
        evidence["dependency_fingerprint"] = "a" * 64
        evidence["configuration_fingerprint"] = "b" * 64
        evidence["applicability_fingerprint"] = "c" * 64

    with pytest.raises(ValidationError, match="structurally applicable"):
        UniversalDesignSpec.model_validate(payload)


def test_released_spec_requires_every_mandatory_criterion_to_pass() -> None:
    payload = _release_ready_spec().model_dump(mode="json")
    extra = deepcopy(payload["verification_criteria"][0])
    extra["id"] = "criterion-additional-mandatory"
    extra["result"] = VerificationResult.FAIL.value
    extra["evidence_ids"] = []
    payload["verification_criteria"].append(extra)

    with pytest.raises(ValidationError, match="criterion-not-passing"):
        UniversalDesignSpec.model_validate(payload)
