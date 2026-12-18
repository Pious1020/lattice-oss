import hashlib

import pytest
from design_state import (
    ApprovalDecision,
    Artifact,
    CapabilityClaim,
    CapabilityState,
    CapabilityTierName,
    ConversationTurn,
    EngineeringStatus,
    EngineeringValidation,
    EvidenceReference,
    GenerationRecord,
    ToolPlan,
    ToolPlanNode,
    parse_entity,
)


HASH = hashlib.sha256(b"evidence").hexdigest()


def test_conversation_turn_persists_transport_neutral_orchestration_context():
    turn = ConversationTurn(
        id="turn-context",
        conversation="conv-context",
        role="user",
        content="Create a general engineering design.",
        generation="gen-context",
        created_at="2026-07-15T20:00:00Z",
        orchestration={
            "mode": "advanced",
            "allow_research": False,
            "capabilities": ["geometry"],
        },
    )
    assert parse_entity(turn.model_dump(mode="json")) == turn


def _evidence() -> EvidenceReference:
    return EvidenceReference(
        evidence_id="evd-wall",
        kind="artifact_measurement",
        artifact_id="art-wall-facts",
        sha256=HASH,
        method="bounded CAD facts probe",
        producer="tool.measure",
        generation="ver-0002",
    )


def test_explicit_truth_statuses_and_pass_requires_evidence():
    assert {status.value for status in EngineeringStatus} == {
        "pass",
        "fail",
        "warning",
        "not_applicable",
        "not_evaluated",
        "unsupported",
        "unavailable",
        "execution_error",
    }
    with pytest.raises(ValueError, match="pass requires evidence"):
        EngineeringValidation(
            id="eval-wall",
            check_id="wall-thickness",
            target_ids=["cmp-shell"],
            status="pass",
            policy_version="validator@2",
            generation="ver-0002",
        )
    result = EngineeringValidation(
        id="eval-wall",
        check_id="wall-thickness",
        target_ids=["cmp-shell"],
        status="pass",
        evidence=[_evidence()],
        policy_version="validator@2",
        generation="ver-0002",
    )
    assert parse_entity(result.model_dump(mode="json")) == result


def test_tool_plan_requires_deterministic_topological_order():
    first = ToolPlanNode(
        node_id="node-generate",
        provider_id="provider.generic",
        tool_id="generate",
        tool_version="1.2.0",
        category="geometry",
        risk_class="moderate",
        timeout_seconds=30,
    )
    second = ToolPlanNode(
        node_id="node-measure",
        provider_id="provider.generic",
        tool_id="measure",
        tool_version="1.0.0",
        category="measurement",
        risk_class="low",
        depends_on_nodes=[first.node_id],
        required_evidence=["bbox"],
        timeout_seconds=10,
    )
    plan = ToolPlan(
        id="tpl-turn-one",
        turn_id="turn-one",
        generation="ver-0002",
        nodes=[first, second],
        planner="deterministic-test",
        registry_fingerprint=HASH,
    )
    assert [node.node_id for node in plan.nodes] == ["node-generate", "node-measure"]
    with pytest.raises(ValueError, match="topological order"):
        plan.model_copy(update={"nodes": [second, first]}).__class__.model_validate(
            plan.model_copy(update={"nodes": [second, first]}).model_dump()
        )


def test_approval_is_human_only_hash_bound_and_generation_specific():
    decision = ApprovalDecision(
        id="apv-design-one",
        gate="design_review",
        decision="approved",
        generation="ver-0002",
        state_hash=HASH,
        affected_entities=["cmp-shell"],
        actor_id="reviewer-one",
        rationale="Reviewed the evidence package.",
        recorded_at="2026-07-15T20:00:00Z",
    )
    assert len(decision.decision_hash) == 64
    assert decision.effective_for(generation="ver-0002", state_hash=HASH)
    assert not decision.effective_for(generation="ver-0003", state_hash=HASH)
    with pytest.raises(ValueError, match="named covered checks"):
        ApprovalDecision(
            id="apv-waiver-one",
            gate="waiver_deviation",
            decision="waived",
            generation="ver-0002",
            state_hash=HASH,
            actor_id="reviewer-one",
            rationale="No named check supplied.",
            recorded_at="2026-07-15T20:00:00Z",
        )


def test_legacy_approval_hash_scope_remains_readable() -> None:
    decision = ApprovalDecision(
        id="apv-legacy-hash",
        gate="design_review",
        decision="approved",
        generation="ver-0002",
        state_hash=HASH,
        actor_id="legacy-reviewer",
        rationale="Persisted before issuer attestations were introduced.",
        recorded_at="2026-07-15T20:00:00Z",
    )
    legacy_payload = decision.model_dump(mode="json")
    legacy_payload.pop("actor_attestation")
    legacy_payload.pop("final_release_context")

    restored = ApprovalDecision.model_validate(legacy_payload)

    assert restored.decision_hash == decision.decision_hash
    assert restored.actor_attestation is None
    assert restored.final_release_context is None


def test_capability_tiers_are_complete_and_evidenced():
    claims = [
        CapabilityClaim(
            tier=tier,
            status=("pass" if tier == CapabilityTierName.EXECUTABLE_GEOMETRY else "not_evaluated"),
            evidence_ids=(["evd-geometry"] if tier == CapabilityTierName.EXECUTABLE_GEOMETRY else []),
        )
        for tier in CapabilityTierName
    ]
    state = CapabilityState(id="cap-generation-two", generation="ver-0002", claims=claims)
    assert state.claims[-1].tier == CapabilityTierName.HUMAN_RELEASED


def test_reusable_artifact_requires_complete_provenance():
    with pytest.raises(ValueError, match="sealed provenance"):
        Artifact(
            id="art-reuse",
            run="run-two",
            kind="step",
            path="artifacts/reuse.step",
            sha256=HASH,
            reusable=True,
        )

    artifact = Artifact(
        id="art-reuse",
        run="run-two",
        kind="step",
        path="artifacts/reuse.step",
        sha256=HASH,
        size_bytes=8,
        source_generation="ver-0001",
        producing_node="node-part",
        input_fingerprint=HASH,
        tool_id="generate",
        tool_version="1.0.0",
        validation_policy_version="validator@1",
        verifier_version="verifier@1",
        validation_status="pass",
        reusable=True,
    )
    assert artifact.reusable


def test_generation_records_separate_rerun_and_reuse_provenance():
    record = GenerationRecord(
        id="gen-two",
        generation="ver-0002",
        parent_generation="ver-0001",
        state_hash=HASH,
        input_hash=HASH,
        validation_policy_version="validator@2",
        reran_nodes=["node-shell"],
        reused_nodes=["node-lid"],
        reuse_provenance={"node-lid": {"generation": "ver-0001", "sha256": HASH}},
        status="completed",
        created_at="2026-07-15T20:00:00Z",
    )
    assert record.depends_on() == ["ver-0001"]
