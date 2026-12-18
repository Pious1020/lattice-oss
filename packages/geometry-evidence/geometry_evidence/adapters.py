"""Stable adapters for the Goal 2 engineering spine and legacy validators."""

from __future__ import annotations

import re
from typing import Any

from .canonical import to_primitive
from .models import (
    Applicability,
    CoverageKind,
    EvidenceStatus,
    MeasurementEvidence,
    ObservationKind,
    ProvenanceKind,
)

ENGINEERING_STATE_ADAPTER_VERSION = "geometry-evidence.engineering-state/v1"
LEGACY_VALIDATION_ADAPTER_VERSION = "geometry-evidence.legacy-validation/v1"


def _is_measured_proof(evidence: MeasurementEvidence) -> bool:
    return bool(
        evidence.status in (EvidenceStatus.PASS, EvidenceStatus.FAIL)
        and evidence.observed is not None
        and evidence.observed.kind
        in (ObservationKind.MEASURED, ObservationKind.DERIVED_FROM_MEASUREMENTS)
        and evidence.provenance.kind
        in (
            ProvenanceKind.CAD_MEASUREMENT,
            ProvenanceKind.PHYSICAL_INSPECTION,
            ProvenanceKind.DERIVED_MEASUREMENT,
        )
        and (
            evidence.coverage.adequate
            if evidence.status is EvidenceStatus.PASS
            else evidence.coverage.kind is not CoverageKind.NONE
        )
        and evidence.uncertainty.known
    )


def _goal2_status(evidence: MeasurementEvidence) -> str:
    if evidence.applicability is Applicability.NOT_APPLICABLE:
        return "not_applicable"
    if evidence.status is EvidenceStatus.ERROR:
        return "execution_error"
    return evidence.status.value


def _goal2_reference_kind(evidence: MeasurementEvidence) -> str:
    return {
        ProvenanceKind.CAD_MEASUREMENT: "artifact_measurement",
        ProvenanceKind.PHYSICAL_INSPECTION: "physical_test",
        ProvenanceKind.DERIVED_MEASUREMENT: "deterministic_check",
        ProvenanceKind.DECLARED_PARAMETER: "human_process",
        ProvenanceKind.MISSING: "human_process",
    }[evidence.provenance.kind]


def to_goal2_evidence_reference(evidence: MeasurementEvidence) -> dict[str, Any]:
    """Emit the exact dependency-free shape of Goal 2 ``EvidenceReference``."""

    kind = _goal2_reference_kind(evidence)
    referenced_artifact = evidence.artifact
    if (
        evidence.provenance.kind is ProvenanceKind.PHYSICAL_INSPECTION
        and evidence.provenance.source_artifact is not None
    ):
        referenced_artifact = evidence.provenance.source_artifact
    artifact_backed = kind != "human_process"
    return {
        "evidence_id": evidence.evidence_id,
        "kind": kind,
        "artifact_id": referenced_artifact.artifact_id if artifact_backed else None,
        "sha256": referenced_artifact.sha256 if artifact_backed else None,
        "method": f"{evidence.method.method_id}@{evidence.method.version}",
        "producer": evidence.provenance.producer,
        "generation": evidence.subject.generation_id,
    }


def to_goal2_measured_evidence_record(
    evidence: MeasurementEvidence,
) -> dict[str, Any] | None:
    """Emit a Goal 2 ``MeasuredEvidence`` entity, or ``None`` for non-measurements."""

    if evidence.observed is None or evidence.observed.kind not in (
        ObservationKind.MEASURED,
        ObservationKind.DERIVED_FROM_MEASUREMENTS,
    ):
        return None
    if evidence.provenance.kind not in (
        ProvenanceKind.CAD_MEASUREMENT,
        ProvenanceKind.PHYSICAL_INSPECTION,
        ProvenanceKind.DERIVED_MEASUREMENT,
    ):
        return None
    return {
        "id": evidence.evidence_id,
        "type": "measured_evidence",
        "target": evidence.subject.entity_id,
        "quantity": evidence.quantity,
        "value": to_primitive(evidence.observed.value),
        "unit": evidence.observed.units,
        "reference": to_goal2_evidence_reference(evidence),
        "uncertainty": {
            "measurement": to_primitive(evidence.uncertainty),
            "coverage": to_primitive(evidence.coverage),
            "topology_references": to_primitive(evidence.topology_references),
            "artifact": to_primitive(evidence.artifact),
            "evidence_sha256": evidence.digest_sha256,
        },
    }


def to_goal2_validation_record(
    evidence: MeasurementEvidence,
    *,
    check_id: str,
    policy_version: str,
    validation_id: str | None = None,
) -> dict[str, Any]:
    """Emit the exact dependency-free shape of Goal 2 ``EngineeringValidation``."""

    if not isinstance(check_id, str) or not check_id.strip():
        raise ValueError("check_id must be a non-empty string")
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise ValueError("policy_version must be a non-empty string")
    resolved_id = validation_id or f"eval-{evidence.evidence_id.removeprefix('evd-')}"
    if not re.fullmatch(r"eval-[a-z0-9]+(?:-[a-z0-9]+)*", resolved_id):
        raise ValueError("validation_id must be a canonical lowercase 'eval-' dash slug")
    measured_reference = to_goal2_measured_evidence_record(evidence)
    physical_error_report = bool(
        evidence.provenance.kind is ProvenanceKind.PHYSICAL_INSPECTION
        and evidence.provenance.source_artifact is not None
    )
    references = (
        [to_goal2_evidence_reference(evidence)]
        if measured_reference or physical_error_report
        else []
    )
    return {
        "id": resolved_id,
        "type": "engineering_validation",
        "check_id": check_id.strip(),
        "target_ids": [evidence.subject.entity_id],
        "status": _goal2_status(evidence),
        "evidence": references,
        "message": evidence.error or evidence.message,
        "policy_version": policy_version.strip(),
        "generation": evidence.subject.generation_id,
    }


def to_goal2_entities(
    evidence: MeasurementEvidence,
    *,
    check_id: str,
    policy_version: str,
    validation_id: str | None = None,
) -> dict[str, Any]:
    """Return Goal 2 reference, optional measurement, and validation records together."""

    return {
        "reference": to_goal2_evidence_reference(evidence),
        "measured_evidence": to_goal2_measured_evidence_record(evidence),
        "validation": to_goal2_validation_record(
            evidence,
            check_id=check_id,
            policy_version=policy_version,
            validation_id=validation_id,
        ),
    }


def to_engineering_state_record(evidence: MeasurementEvidence) -> dict[str, Any]:
    """Adapt v1 evidence to Goal 2's canonical engineering-state vocabulary."""

    return {
        "adapter_version": ENGINEERING_STATE_ADAPTER_VERSION,
        "evidence_schema_version": evidence.schema_version,
        "evidence_id": evidence.evidence_id,
        "evidence_sha256": evidence.digest_sha256,
        "quantity": evidence.quantity,
        "generation": evidence.subject.generation_id,
        "entity": evidence.subject.entity_id,
        "state_version": evidence.subject.state_version,
        "run": evidence.subject.run_id,
        "artifact": to_primitive(evidence.artifact),
        "method": to_primitive(evidence.method),
        "status": _goal2_status(evidence),
        "evidence_status": evidence.status.value,
        "applicability": evidence.applicability.value,
        "expected": to_primitive(evidence.expected),
        "observed": to_primitive(evidence.observed),
        "tolerance": to_primitive(evidence.tolerance),
        "topology_references": to_primitive(evidence.topology_references),
        "provenance": to_primitive(evidence.provenance),
        "coverage": to_primitive(evidence.coverage),
        "uncertainty": to_primitive(evidence.uncertainty),
        "is_measured_proof": _is_measured_proof(evidence),
        "message": evidence.message,
        "error": evidence.error,
    }


def to_goal2_record(evidence: MeasurementEvidence) -> dict[str, Any]:
    """Named compatibility alias for Goal 2 consumers."""

    return to_engineering_state_record(evidence)


def to_legacy_validation_record(
    evidence: MeasurementEvidence,
    *,
    check: str,
    severity: str = "hard",
    validation_id: str | None = None,
) -> dict[str, Any]:
    """Return a dependency-free dict accepted by legacy ValidationResult paths.

    The compatibility model now carries converged engineering statuses, so
    absence remains ``not_evaluated`` and measurement failure remains
    ``execution_error``. Neither is collapsed into a contradictory pass/fail
    meaning. The canonical status and digest remain embedded for audit.
    """

    if not isinstance(check, str) or not check.strip():
        raise ValueError("check must be a non-empty string")
    if severity not in {"hard", "soft"}:
        raise ValueError("severity must be hard or soft")
    resolved_id = validation_id or f"vr-{evidence.evidence_id.removeprefix('evd-')}"
    if not re.fullmatch(r"vr-[a-z0-9]+(?:-[a-z0-9]+)*", resolved_id):
        raise ValueError("validation_id must be a canonical lowercase 'vr-' dash slug")
    legacy_status = {
        EvidenceStatus.PASS: "pass",
        EvidenceStatus.FAIL: "fail",
        EvidenceStatus.NOT_EVALUATED: "not_evaluated",
        EvidenceStatus.ERROR: "execution_error",
    }[evidence.status]
    artifact_kind = (
        evidence.artifact.kind
        if evidence.artifact.kind in {"facts", "step", "stl"}
        else "other"
    )
    observed = to_primitive(evidence.observed)
    measured = {
        "observed": observed,
        "quantity": evidence.quantity,
        "canonical_status": evidence.status.value,
        "applicability": evidence.applicability.value,
        "coverage": to_primitive(evidence.coverage),
        "uncertainty": to_primitive(evidence.uncertainty),
        "topology_references": to_primitive(evidence.topology_references),
        "method": to_primitive(evidence.method),
        "provenance": to_primitive(evidence.provenance),
        "evidence_sha256": evidence.digest_sha256,
        "is_measured_proof": _is_measured_proof(evidence),
    }
    return {
        "adapter_version": LEGACY_VALIDATION_ADAPTER_VERSION,
        "id": resolved_id,
        "type": "validation_result",
        "check": check.strip(),
        "severity": severity,
        "target": {"entity": evidence.subject.entity_id},
        "status": legacy_status,
        "measured": measured,
        "message": evidence.error or evidence.message,
        "suggested_fix": None,
        "run": evidence.subject.run_id,
        "state_version": evidence.subject.state_version,
        "producer": evidence.method.method_id,
        "expected": to_primitive(evidence.expected),
        "tolerance": to_primitive(evidence.tolerance),
        "evidence": [
            {
                "kind": "artifact",
                "artifact": evidence.artifact.artifact_id,
                "artifact_kind": artifact_kind,
                "sha256": evidence.artifact.sha256,
                "run": evidence.subject.run_id or evidence.subject.generation_id,
                "producer": evidence.method.method_id,
                "generation": evidence.subject.generation_id,
            }
        ],
        "requires_geometry_evidence": True,
    }
