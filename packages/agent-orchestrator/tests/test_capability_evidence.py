from __future__ import annotations

import hashlib

import pytest

from agent_orchestrator.capability_evidence import build_capability_state
from design_state import (
    ApprovalDecision,
    Artifact,
    CapabilityTierName,
    EngineeringValidation,
    EvidenceReference,
    MeasuredEvidence,
    ToolCallRecord,
)


HASH = hashlib.sha256(b"capability-evidence").hexdigest()


def _artifact(artifact_id: str = "art-geometry", kind: str = "step") -> Artifact:
    return Artifact(
        id=artifact_id,
        run="turn-capability",
        kind=kind,
        path=f"artifacts/{artifact_id}",
        sha256=HASH,
        source_generation="gen-capability",
    )


def _call(*artifact_ids: str) -> ToolCallRecord:
    return ToolCallRecord(
        id="call-geometry",
        plan_id="tpl-capability",
        node_id="node-geometry",
        provider_id="provider.geometry",
        tool_id="geometry.make",
        tool_version="1.0.0",
        attempt=1,
        input_hash=HASH,
        output_hash=HASH,
        status="pass",
        artifact_ids=list(artifact_ids),
        started_at="2026-07-15T00:00:00Z",
        finished_at="2026-07-15T00:00:01Z",
    )


def _reference(kind: str, evidence_id: str = "evd-proof") -> EvidenceReference:
    return EvidenceReference(
        evidence_id=evidence_id,
        kind=kind,
        artifact_id=("art-geometry" if kind == "artifact_measurement" else None),
        sha256=(HASH if kind == "artifact_measurement" else None),
        method="bounded test method",
        producer="test.provider",
        generation="gen-capability",
    )


def test_no_evidence_never_becomes_a_capability_pass():
    state = build_capability_state(
        state_id="cap-empty",
        generation="gen-capability",
    )
    assert [claim.tier for claim in state.claims] == list(CapabilityTierName)
    assert {claim.status.value for claim in state.claims} == {"not_evaluated"}
    assert all(not claim.evidence_ids for claim in state.claims)


def test_geometry_execution_does_not_imply_measurement_or_assembly():
    artifact = _artifact()
    state = build_capability_state(
        state_id="cap-geometry",
        generation="gen-capability",
        artifacts=[artifact],
        tool_calls=[_call(artifact.id)],
    )
    by_tier = {claim.tier: claim for claim in state.claims}
    assert by_tier[CapabilityTierName.EXECUTABLE_GEOMETRY].status == "pass"
    assert by_tier[CapabilityTierName.GEOMETRY_MEASURED].status == "not_evaluated"
    assert by_tier[CapabilityTierName.ASSEMBLY_CHECKED].status == "not_evaluated"


def test_measurement_simulation_assembly_and_physical_tiers_require_exact_evidence():
    artifact = _artifact()
    measurement = MeasuredEvidence(
        id="evd-measurement",
        target="art-geometry",
        quantity="bounding_box",
        value=[1.0, 2.0, 3.0],
        unit="mm",
        reference=_reference("artifact_measurement", "evd-measurement"),
    )
    assembly = EngineeringValidation(
        id="eval-interference",
        check_id="assembly-interference",
        target_ids=["art-geometry"],
        status="pass",
        evidence=[_reference("deterministic_check", artifact.id)],
        policy_version="validator@1",
        generation="gen-capability",
    )
    simulation = EngineeringValidation(
        id="eval-simulation",
        check_id="static-stress",
        target_ids=["art-geometry"],
        status="pass",
        evidence=[_reference("simulation", artifact.id)],
        policy_version="validator@1",
        generation="gen-capability",
    )
    physical = EngineeringValidation(
        id="eval-physical",
        check_id="fit-check",
        target_ids=["art-geometry"],
        status="pass",
        evidence=[_reference("physical_test", artifact.id)],
        policy_version="validator@1",
        generation="gen-capability",
    )

    state = build_capability_state(
        state_id="cap-evidenced",
        generation="gen-capability",
        artifacts=[artifact],
        measured_evidence=[measurement],
        validations=[assembly, simulation, physical],
    )
    by_tier = {claim.tier: claim for claim in state.claims}
    assert by_tier[CapabilityTierName.GEOMETRY_MEASURED].status == "pass"
    assert by_tier[CapabilityTierName.ASSEMBLY_CHECKED].status == "pass"
    assert by_tier[CapabilityTierName.SIMULATION_PERFORMED].status == "pass"
    assert by_tier[CapabilityTierName.PHYSICALLY_VALIDATED].status == "pass"
    assert by_tier[CapabilityTierName.EXECUTABLE_GEOMETRY].status == "not_evaluated"


def test_stale_or_orphan_evidence_cannot_create_a_capability_pass():
    artifact = _artifact()
    orphan = MeasuredEvidence(
        id="evd-orphan",
        target=artifact.id,
        quantity="bounding_box",
        value=[1.0, 2.0, 3.0],
        unit="mm",
        reference=EvidenceReference(
            evidence_id="evd-orphan",
            kind="artifact_measurement",
            artifact_id=artifact.id,
            sha256="f" * 64,
            method="stale measurement",
            producer="test.provider",
            generation="gen-previous",
        ),
    )
    assembly = EngineeringValidation(
        id="eval-orphan",
        check_id="assembly-interference",
        target_ids=[artifact.id],
        status="pass",
        evidence=[_reference("deterministic_check", "missing-evidence")],
        policy_version="validator@1",
        generation="gen-capability",
    )

    state = build_capability_state(
        state_id="cap-orphan",
        generation="gen-capability",
        artifacts=[artifact],
        measured_evidence=[orphan],
        validations=[assembly],
    )
    by_tier = {claim.tier: claim for claim in state.claims}
    assert by_tier[CapabilityTierName.GEOMETRY_MEASURED].status == "not_evaluated"
    assert by_tier[CapabilityTierName.ASSEMBLY_CHECKED].status == "not_evaluated"


def test_manufacturing_plan_uses_original_artifact_type_not_generic_storage_kind():
    artifact = _artifact("art-toolpath", "other")
    state = build_capability_state(
        state_id="cap-manufacturing",
        generation="gen-capability",
        artifacts=[artifact],
        tool_calls=[_call(artifact.id)],
        artifact_types={artifact.id: "toolpath"},
    )
    claim = state.claims[list(CapabilityTierName).index(
        CapabilityTierName.MANUFACTURING_PLAN_GENERATED
    )]
    assert claim.status == "pass"
    assert claim.evidence_ids == [artifact.id]


def test_human_release_is_generation_and_state_hash_bound():
    approval = ApprovalDecision(
        id="apv-final-release",
        gate="final_release",
        decision="approved",
        generation="gen-capability",
        state_hash=HASH,
        actor_id="owner",
        rationale="Reviewed the complete evidence package.",
        recorded_at="2026-07-15T00:00:00Z",
    )
    current = build_capability_state(
        state_id="cap-release-current",
        generation="gen-capability",
        approvals=[approval],
        state_hash=HASH,
    )
    stale = build_capability_state(
        state_id="cap-release-stale",
        generation="gen-next",
        approvals=[approval],
        state_hash=HASH,
    )
    assert current.claims[-1].status == "pass"
    assert stale.claims[-1].status == "not_evaluated"


def test_fallback_can_report_unsupported_but_cannot_invent_pass():
    state = build_capability_state(
        state_id="cap-unsupported",
        generation="gen-capability",
        fallback_statuses={"simulation_performed": "unsupported"},
    )
    assert state.claims[3].status == "unsupported"
    with pytest.raises(ValueError, match="unevidenced pass"):
        build_capability_state(
            state_id="cap-invalid",
            generation="gen-capability",
            fallback_statuses={"human_released": "pass"},
        )
