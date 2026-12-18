"""Conservative derivation of product capability tiers from persisted evidence."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from design_state import (
    ApprovalDecision,
    Artifact,
    CapabilityClaim,
    CapabilityState,
    CapabilityTierName,
    EngineeringStatus,
    EngineeringValidation,
    MeasuredEvidence,
    ToolCallRecord,
)


_GEOMETRY_ARTIFACTS = {"dxf", "glb", "step", "stl"}
_MANUFACTURING_ARTIFACTS = {
    "cam_plan",
    "gcode",
    "manufacturing_plan",
    "process_plan",
    "setup_sheet",
    "toolpath",
}
_ASSEMBLY_CHECK_MARKERS = {
    "assembly",
    "clearance",
    "contact",
    "interference",
    "mate",
}


def _passed_validation_ids(
    validations: Iterable[EngineeringValidation],
    *,
    predicate,
) -> list[str]:
    return sorted(
        item.id
        for item in validations
        if item.status == EngineeringStatus.PASS and predicate(item)
    )


def _claim(
    tier: CapabilityTierName,
    evidence_ids: Iterable[str],
    *,
    note: str,
    fallback: EngineeringStatus,
) -> CapabilityClaim:
    evidence = sorted(set(evidence_ids))
    return CapabilityClaim(
        tier=tier,
        status=EngineeringStatus.PASS if evidence else fallback,
        evidence_ids=evidence,
        note=note,
    )


def build_capability_state(
    *,
    state_id: str,
    generation: str,
    artifacts: Iterable[Artifact] = (),
    measured_evidence: Iterable[MeasuredEvidence] = (),
    validations: Iterable[EngineeringValidation] = (),
    tool_calls: Iterable[ToolCallRecord] = (),
    approvals: Iterable[ApprovalDecision] = (),
    state_hash: str | None = None,
    artifact_types: Mapping[str, str] | None = None,
    evidence_entity_ids: Iterable[str] = (),
    fallback_statuses: Mapping[CapabilityTierName | str, EngineeringStatus | str]
    | None = None,
) -> CapabilityState:
    """Build all seven tiers without inferring one tier from another.

    A geometry file does not prove measurements, a simulation does not prove a
    physical test, and a model/tool success never proves human release.
    """

    artifact_records = tuple(artifacts)
    evidence_records = tuple(measured_evidence)
    validation_records = tuple(validations)
    call_records = tuple(tool_calls)
    approval_records = tuple(approvals)
    source_types = dict(artifact_types or {})
    raw_fallbacks: Mapping[Any, Any] = fallback_statuses or {}
    fallbacks: dict[CapabilityTierName, EngineeringStatus] = {}
    for tier in CapabilityTierName:
        raw = raw_fallbacks.get(tier, raw_fallbacks.get(tier.value, EngineeringStatus.NOT_EVALUATED))
        status = EngineeringStatus(raw)
        if status == EngineeringStatus.PASS:
            raise ValueError("capability fallback status cannot create an unevidenced pass")
        fallbacks[tier] = status

    artifacts_by_id = {artifact.id: artifact for artifact in artifact_records}
    known_evidence_ids = {
        *artifacts_by_id,
        *(item.id for item in evidence_records),
        *evidence_entity_ids,
    }

    def current_reference(reference: Any) -> bool:
        if reference.generation != generation or reference.evidence_id not in known_evidence_ids:
            return False
        if reference.artifact_id is None:
            return True
        artifact = artifacts_by_id.get(reference.artifact_id)
        return (
            artifact is not None
            and reference.sha256 is not None
            and artifact.sha256 == reference.sha256
            and artifact.source_generation == generation
        )

    passed_artifacts = {
        artifact_id
        for call in call_records
        if call.status == EngineeringStatus.PASS
        for artifact_id in call.artifact_ids
    }
    executable = [
        artifact.id
        for artifact in artifact_records
        if artifact.id in passed_artifacts
        and artifact.kind in _GEOMETRY_ARTIFACTS
        and artifact.sha256 is not None
        and artifact.source_generation == generation
    ]

    measured = [
        item.id
        for item in evidence_records
        if item.reference.kind == "artifact_measurement"
        and item.reference.evidence_id == item.id
        and item.reference.artifact_id == item.target
        and current_reference(item.reference)
    ]

    assembly = _passed_validation_ids(
        validation_records,
        predicate=lambda item: item.generation == generation
        and any(marker in item.check_id.casefold() for marker in _ASSEMBLY_CHECK_MARKERS)
        and any(current_reference(evidence) for evidence in item.evidence),
    )
    simulation = _passed_validation_ids(
        validation_records,
        predicate=lambda item: item.generation == generation
        and any(
            evidence.kind == "simulation" and current_reference(evidence)
            for evidence in item.evidence
        ),
    )
    manufacturing = [
        artifact.id
        for artifact in artifact_records
        if artifact.id in passed_artifacts
        and source_types.get(artifact.id, artifact.kind).casefold()
        in _MANUFACTURING_ARTIFACTS
        and artifact.sha256 is not None
        and artifact.source_generation == generation
    ]
    physical = _passed_validation_ids(
        validation_records,
        predicate=lambda item: item.generation == generation
        and any(
            evidence.kind == "physical_test" and current_reference(evidence)
            for evidence in item.evidence
        ),
    )
    released = [
        decision.id
        for decision in approval_records
        if decision.gate == "final_release"
        and decision.decision == "approved"
        and state_hash is not None
        and decision.effective_for(generation=generation, state_hash=state_hash)
    ]

    claims = [
        _claim(
            CapabilityTierName.EXECUTABLE_GEOMETRY,
            executable,
            note="Hash-bound geometry was produced by a passed tool invocation.",
            fallback=fallbacks[CapabilityTierName.EXECUTABLE_GEOMETRY],
        ),
        _claim(
            CapabilityTierName.GEOMETRY_MEASURED,
            measured,
            note="Artifact-bound measurement records exist.",
            fallback=fallbacks[CapabilityTierName.GEOMETRY_MEASURED],
        ),
        _claim(
            CapabilityTierName.ASSEMBLY_CHECKED,
            assembly,
            note="An evidenced assembly, contact, mate, interference, or clearance check passed.",
            fallback=fallbacks[CapabilityTierName.ASSEMBLY_CHECKED],
        ),
        _claim(
            CapabilityTierName.SIMULATION_PERFORMED,
            simulation,
            note="A validation record cites simulation evidence.",
            fallback=fallbacks[CapabilityTierName.SIMULATION_PERFORMED],
        ),
        _claim(
            CapabilityTierName.MANUFACTURING_PLAN_GENERATED,
            manufacturing,
            note="A hash-bound manufacturing-plan artifact was produced.",
            fallback=fallbacks[CapabilityTierName.MANUFACTURING_PLAN_GENERATED],
        ),
        _claim(
            CapabilityTierName.PHYSICALLY_VALIDATED,
            physical,
            note="A validation record cites physical-test evidence.",
            fallback=fallbacks[CapabilityTierName.PHYSICALLY_VALIDATED],
        ),
        _claim(
            CapabilityTierName.HUMAN_RELEASED,
            released,
            note="A human final-release decision matches this generation and state hash.",
            fallback=fallbacks[CapabilityTierName.HUMAN_RELEASED],
        ),
    ]
    return CapabilityState(id=state_id, generation=generation, claims=claims)


__all__ = ["build_capability_state"]
