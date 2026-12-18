"""Validated import boundary for real external physical inspection evidence."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from enum import Enum

from .codec import artifact_identity_from_dict, topology_reference_from_dict
from .models import (
    Applicability,
    ArtifactIdentity,
    Coverage,
    CoverageKind,
    EvidenceStatus,
    EvidenceValidationError,
    ExpectedCondition,
    MeasurementEvidence,
    MeasurementMethod,
    MethodKind,
    ObservationKind,
    ObservedValue,
    Provenance,
    ProvenanceKind,
    SubjectRef,
    Tolerance,
    TopologyReference,
    Uncertainty,
    UncertaintyKind,
)

EXTERNAL_INSPECTION_SCHEMA_VERSION = "external-physical-inspection/v1"


class InspectionKind(str, Enum):
    PRINT = "print"
    CMM = "cmm"
    LOAD_TEST = "load_test"
    SUPPLIER = "supplier"


def _object(value: object, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise EvidenceValidationError(f"{field_name} must be an object")
    return value


def _keys(
    value: Mapping[str, object],
    field_name: str,
    *,
    required: set[str],
    optional: set[str] = frozenset(),
) -> None:
    missing = required - set(value)
    extra = set(value) - required - optional
    if missing:
        raise EvidenceValidationError(
            f"{field_name} is missing keys: {', '.join(sorted(missing))}"
        )
    if extra:
        raise EvidenceValidationError(
            f"{field_name} contains unknown keys: {', '.join(sorted(extra))}"
        )


def _inspection_kind(value: object) -> InspectionKind:
    try:
        return InspectionKind(value)
    except (TypeError, ValueError) as exc:
        raise EvidenceValidationError("unsupported physical inspection type") from exc


def _status(value: object) -> EvidenceStatus:
    try:
        return EvidenceStatus(value)
    except (TypeError, ValueError) as exc:
        raise EvidenceValidationError("invalid external inspection result") from exc


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise EvidenceValidationError(f"{field_name} must be a non-empty trimmed string")
    return value


def _verified_report_artifact(value: object, report_bytes: bytes | None) -> ArtifactIdentity:
    if not isinstance(report_bytes, bytes):
        raise EvidenceValidationError("supplied inspection evidence requires report_bytes")
    if not report_bytes:
        raise EvidenceValidationError("inspection report bytes must not be empty")
    artifact = artifact_identity_from_dict(value)
    digest = hashlib.sha256(report_bytes).hexdigest()
    if artifact.sha256 != digest:
        raise EvidenceValidationError("inspection report bytes do not match report sha256")
    if artifact.byte_size is not None and artifact.byte_size != len(report_bytes):
        raise EvidenceValidationError("inspection report bytes do not match report byte_size")
    return artifact


def _absence_record(
    *,
    evidence_id: str,
    quantity: str,
    artifact: ArtifactIdentity,
    subject: SubjectRef,
    expected: ExpectedCondition,
    tolerance: Tolerance,
    topology_references: tuple[TopologyReference, ...],
) -> MeasurementEvidence:
    return MeasurementEvidence(
        evidence_id=evidence_id,
        quantity=quantity,
        artifact=artifact,
        subject=subject,
        method=MeasurementMethod(
            method_id="external-physical-inspection-import",
            version="1.0.0",
            kind=MethodKind.PHYSICAL_INSPECTION,
            deterministic=False,
        ),
        expected=expected,
        status=EvidenceStatus.NOT_EVALUATED,
        applicability=Applicability.APPLICABLE,
        provenance=Provenance(
            kind=ProvenanceKind.MISSING,
            producer="external-physical-inspection-import",
        ),
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units=expected.units),
        observed=None,
        tolerance=tolerance,
        topology_references=topology_references,
        message="No external physical inspection evidence was supplied.",
    )


def import_external_inspection(
    payload: Mapping[str, object] | None,
    *,
    evidence_id: str,
    quantity: str,
    artifact: ArtifactIdentity,
    subject: SubjectRef,
    expected: ExpectedCondition,
    report_bytes: bytes | None = None,
    tolerance: Tolerance | None = None,
    topology_references: tuple[TopologyReference, ...] = (),
) -> MeasurementEvidence:
    """Import a hash-verified print/CMM/load/supplier inspection record.

    ``None`` is intentional absence and returns truthful ``not_evaluated``.
    A present but malformed payload raises :class:`EvidenceValidationError`;
    invalid evidence is never silently converted into a missing record.
    """

    if not isinstance(artifact, ArtifactIdentity) or not isinstance(subject, SubjectRef):
        raise EvidenceValidationError("artifact and subject must be validated schema objects")
    if not isinstance(expected, ExpectedCondition):
        raise EvidenceValidationError("expected must be a validated expected condition")
    effective_tolerance = tolerance or Tolerance(units=expected.units)
    topology_references = tuple(topology_references)
    if payload is None:
        return _absence_record(
            evidence_id=evidence_id,
            quantity=quantity,
            artifact=artifact,
            subject=subject,
            expected=expected,
            tolerance=effective_tolerance,
            topology_references=topology_references,
        )

    data = _object(payload, "external inspection")
    _keys(
        data,
        "external inspection",
        required={
            "schema_version",
            "inspection_id",
            "inspection_type",
            "specimen_id",
            "inspected_artifact_sha256",
            "result",
            "method",
            "report_artifact",
            "coverage",
            "uncertainty",
            "performed_at",
            "inspector",
        },
        optional={"observed", "topology_references", "notes", "error"},
    )
    if data["schema_version"] != EXTERNAL_INSPECTION_SCHEMA_VERSION:
        raise EvidenceValidationError("unsupported external inspection schema_version")
    inspection_kind = _inspection_kind(data["inspection_type"])
    specimen_id = _required_text(data["specimen_id"], "specimen_id")
    inspected_sha = data["inspected_artifact_sha256"]
    if not isinstance(inspected_sha, str) or inspected_sha.lower() != artifact.sha256:
        raise EvidenceValidationError("inspection is not bound to the target artifact sha256")
    if len(inspected_sha) != 64 or any(
        character not in "0123456789abcdefABCDEF" for character in inspected_sha
    ):
        raise EvidenceValidationError("inspected_artifact_sha256 is malformed")

    result = _status(data["result"])
    report_artifact = _verified_report_artifact(data["report_artifact"], report_bytes)
    method = _object(data["method"], "external inspection method")
    _keys(method, "external inspection method", required={"id", "version"})
    coverage = _object(data["coverage"], "external inspection coverage")
    _keys(
        coverage,
        "external inspection coverage",
        required={"fraction", "sample_count"},
        optional={"required_fraction", "population_count", "resolution"},
    )
    uncertainty = _object(data["uncertainty"], "external inspection uncertainty")
    _keys(
        uncertainty,
        "external inspection uncertainty",
        required={"kind", "units"},
        optional={"absolute", "relative_fraction", "confidence", "basis"},
    )
    inspector = _object(data["inspector"], "inspector")
    _keys(inspector, "inspector", required={"id"}, optional={"organization"})
    _required_text(inspector["id"], "inspector.id")
    if inspector.get("organization") is not None:
        _required_text(inspector["organization"], "inspector.organization")
    notes = data.get("notes")
    if notes is not None:
        notes = _required_text(notes, "external inspection notes")

    observed_data = data.get("observed")
    observed = None
    if observed_data is not None:
        observed_object = _object(observed_data, "external inspection observed")
        _keys(
            observed_object,
            "external inspection observed",
            required={"value", "units"},
        )
        observed = ObservedValue(
            value=observed_object["value"],
            units=observed_object["units"],  # type: ignore[arg-type]
            kind=ObservationKind.MEASURED,
        )
    if result in (EvidenceStatus.PASS, EvidenceStatus.FAIL) and observed is None:
        raise EvidenceValidationError("pass/fail inspection requires an observed value")
    if result is EvidenceStatus.NOT_EVALUATED and observed is not None:
        raise EvidenceValidationError("not_evaluated inspection cannot claim an observation")
    error = data.get("error")
    if result is EvidenceStatus.ERROR and not error:
        raise EvidenceValidationError("error inspection requires an error message")
    if result is not EvidenceStatus.ERROR and error is not None:
        raise EvidenceValidationError("only error inspection may contain an error message")

    payload_topology = data.get("topology_references", ())
    if not isinstance(payload_topology, (list, tuple)):
        raise EvidenceValidationError("external topology_references must be an array")
    imported_topology = tuple(
        topology_reference_from_dict(item) for item in payload_topology
    )
    combined_topology = topology_references + imported_topology
    metadata = {
        "import_validation": "schema_and_report_hash_only",
        "inspection_type": inspection_kind.value,
        "specimen_id": specimen_id,
        "inspector": dict(inspector),
    }
    if notes is not None:
        metadata["notes"] = notes

    coverage_kind = (
        CoverageKind.NONE
        if coverage["fraction"] == 0 and coverage["sample_count"] == 0
        else CoverageKind.INSPECTION
    )

    return MeasurementEvidence(
        evidence_id=evidence_id,
        quantity=quantity,
        artifact=artifact,
        subject=subject,
        method=MeasurementMethod(
            method_id=method["id"],  # type: ignore[arg-type]
            version=method["version"],  # type: ignore[arg-type]
            kind=MethodKind.PHYSICAL_INSPECTION,
            deterministic=False,
        ),
        expected=expected,
        status=result,
        applicability=Applicability.APPLICABLE,
        provenance=Provenance(
            kind=ProvenanceKind.PHYSICAL_INSPECTION,
            producer="external-physical-inspection-import",
            source_id=data["inspection_id"],  # type: ignore[arg-type]
            source_artifact=report_artifact,
            recorded_at=data["performed_at"],  # type: ignore[arg-type]
            metadata=metadata,
        ),
        coverage=Coverage(
            kind=coverage_kind,
            fraction=coverage["fraction"],  # type: ignore[arg-type]
            required_fraction=coverage.get("required_fraction", 1.0),  # type: ignore[arg-type]
            sample_count=coverage["sample_count"],  # type: ignore[arg-type]
            population_count=coverage.get("population_count"),  # type: ignore[arg-type]
            resolution=coverage.get("resolution"),  # type: ignore[arg-type]
        ),
        uncertainty=Uncertainty(
            kind=uncertainty["kind"],  # type: ignore[arg-type]
            units=uncertainty["units"],  # type: ignore[arg-type]
            absolute=uncertainty.get("absolute"),  # type: ignore[arg-type]
            relative_fraction=uncertainty.get("relative_fraction"),  # type: ignore[arg-type]
            confidence=uncertainty.get("confidence"),  # type: ignore[arg-type]
            basis=uncertainty.get("basis", ""),  # type: ignore[arg-type]
        ),
        observed=observed,
        tolerance=effective_tolerance,
        topology_references=combined_topology,
        message=notes or "External physical inspection evidence imported.",
        error=error,  # type: ignore[arg-type]
    )
