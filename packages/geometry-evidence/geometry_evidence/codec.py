"""Strict v1 decoding for canonical measurement evidence."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .models import (
    SCHEMA_VERSION,
    ArtifactIdentity,
    Coverage,
    EvidenceValidationError,
    ExpectedCondition,
    MeasurementEvidence,
    MeasurementMethod,
    ObservedValue,
    Provenance,
    SubjectRef,
    Tolerance,
    TopologyReference,
    Uncertainty,
)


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


def artifact_identity_from_dict(value: object) -> ArtifactIdentity:
    data = _object(value, "artifact")
    _keys(
        data,
        "artifact",
        required={"artifact_id", "sha256", "kind"},
        optional={"byte_size"},
    )
    return ArtifactIdentity(
        artifact_id=data["artifact_id"],  # type: ignore[arg-type]
        sha256=data["sha256"],  # type: ignore[arg-type]
        kind=data["kind"],  # type: ignore[arg-type]
        byte_size=data.get("byte_size"),  # type: ignore[arg-type]
    )


def topology_reference_from_dict(value: object) -> TopologyReference:
    data = _object(value, "topology reference")
    _keys(
        data,
        "topology reference",
        required={"kind", "topology_id"},
        optional={"persistent_name", "path", "transform_id"},
    )
    path = data.get("path", ())
    if not isinstance(path, (list, tuple)):
        raise EvidenceValidationError("topology reference path must be an array")
    return TopologyReference(
        kind=data["kind"],  # type: ignore[arg-type]
        topology_id=data["topology_id"],  # type: ignore[arg-type]
        persistent_name=data.get("persistent_name"),  # type: ignore[arg-type]
        path=tuple(path),  # type: ignore[arg-type]
        transform_id=data.get("transform_id"),  # type: ignore[arg-type]
    )


def evidence_from_dict(value: object) -> MeasurementEvidence:
    """Decode a complete v1 evidence object and reject schema drift."""

    data = _object(value, "evidence")
    _keys(
        data,
        "evidence",
        required={
            "schema_version",
            "evidence_id",
            "quantity",
            "artifact",
            "subject",
            "method",
            "expected",
            "status",
            "applicability",
            "provenance",
            "coverage",
            "uncertainty",
        },
        optional={"observed", "tolerance", "topology_references", "message", "error"},
    )
    if data["schema_version"] != SCHEMA_VERSION:
        raise EvidenceValidationError(
            f"unsupported evidence schema_version: {data['schema_version']!r}"
        )

    subject = _object(data["subject"], "subject")
    _keys(
        subject,
        "subject",
        required={"generation_id", "entity_id"},
        optional={"state_version", "run_id"},
    )
    method = _object(data["method"], "method")
    _keys(
        method,
        "method",
        required={"method_id", "version", "kind", "deterministic"},
        optional={"implementation_sha256"},
    )
    expected = _object(data["expected"], "expected")
    _keys(
        expected,
        "expected",
        required={"operator", "units"},
        optional={"value", "minimum", "maximum", "description"},
    )

    observed_data = data.get("observed")
    observed = None
    if observed_data is not None:
        observed_object = _object(observed_data, "observed")
        _keys(
            observed_object,
            "observed",
            required={"value", "units", "kind"},
        )
        observed = ObservedValue(
            value=observed_object["value"],
            units=observed_object["units"],  # type: ignore[arg-type]
            kind=observed_object["kind"],  # type: ignore[arg-type]
        )

    tolerance_data = _object(data.get("tolerance", {}), "tolerance")
    _keys(
        tolerance_data,
        "tolerance",
        required=set(),
        optional={"absolute", "relative_fraction", "units"},
    )
    coverage = _object(data["coverage"], "coverage")
    _keys(
        coverage,
        "coverage",
        required={"kind", "fraction"},
        optional={
            "required_fraction",
            "sample_count",
            "population_count",
            "resolution",
        },
    )
    uncertainty = _object(data["uncertainty"], "uncertainty")
    _keys(
        uncertainty,
        "uncertainty",
        required={"kind", "units"},
        optional={"absolute", "relative_fraction", "confidence", "basis"},
    )
    provenance = _object(data["provenance"], "provenance")
    _keys(
        provenance,
        "provenance",
        required={"kind", "producer"},
        optional={"source_id", "source_artifact", "recorded_at", "metadata"},
    )
    source_artifact_data = provenance.get("source_artifact")
    source_artifact = (
        artifact_identity_from_dict(source_artifact_data)
        if source_artifact_data is not None
        else None
    )

    topology_data = data.get("topology_references", ())
    if not isinstance(topology_data, (list, tuple)):
        raise EvidenceValidationError("topology_references must be an array")

    return MeasurementEvidence(
        evidence_id=data["evidence_id"],  # type: ignore[arg-type]
        quantity=data["quantity"],  # type: ignore[arg-type]
        artifact=artifact_identity_from_dict(data["artifact"]),
        subject=SubjectRef(
            generation_id=subject["generation_id"],  # type: ignore[arg-type]
            entity_id=subject["entity_id"],  # type: ignore[arg-type]
            state_version=subject.get("state_version"),  # type: ignore[arg-type]
            run_id=subject.get("run_id"),  # type: ignore[arg-type]
        ),
        method=MeasurementMethod(
            method_id=method["method_id"],  # type: ignore[arg-type]
            version=method["version"],  # type: ignore[arg-type]
            kind=method["kind"],  # type: ignore[arg-type]
            deterministic=method["deterministic"],  # type: ignore[arg-type]
            implementation_sha256=method.get("implementation_sha256"),  # type: ignore[arg-type]
        ),
        expected=ExpectedCondition(
            operator=expected["operator"],  # type: ignore[arg-type]
            units=expected["units"],  # type: ignore[arg-type]
            value=expected.get("value"),
            minimum=expected.get("minimum"),  # type: ignore[arg-type]
            maximum=expected.get("maximum"),  # type: ignore[arg-type]
            description=expected.get("description", ""),  # type: ignore[arg-type]
        ),
        status=data["status"],  # type: ignore[arg-type]
        applicability=data["applicability"],  # type: ignore[arg-type]
        provenance=Provenance(
            kind=provenance["kind"],  # type: ignore[arg-type]
            producer=provenance["producer"],  # type: ignore[arg-type]
            source_id=provenance.get("source_id"),  # type: ignore[arg-type]
            source_artifact=source_artifact,
            recorded_at=provenance.get("recorded_at"),  # type: ignore[arg-type]
            metadata=provenance.get("metadata", {}),  # type: ignore[arg-type]
        ),
        coverage=Coverage(
            kind=coverage["kind"],  # type: ignore[arg-type]
            fraction=coverage["fraction"],  # type: ignore[arg-type]
            required_fraction=coverage.get("required_fraction", 1.0),  # type: ignore[arg-type]
            sample_count=coverage.get("sample_count", 0),  # type: ignore[arg-type]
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
        tolerance=Tolerance(
            absolute=tolerance_data.get("absolute", 0.0),  # type: ignore[arg-type]
            relative_fraction=tolerance_data.get("relative_fraction", 0.0),  # type: ignore[arg-type]
            units=tolerance_data.get("units", "1"),  # type: ignore[arg-type]
        ),
        topology_references=tuple(
            topology_reference_from_dict(item) for item in topology_data
        ),
        message=data.get("message", ""),  # type: ignore[arg-type]
        error=data.get("error"),  # type: ignore[arg-type]
    )


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvidenceValidationError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def evidence_from_json(value: str | bytes) -> MeasurementEvidence:
    """Decode JSON without accepting duplicate object keys."""

    try:
        decoded = json.loads(value, object_pairs_hook=_reject_duplicate_keys)
    except EvidenceValidationError:
        raise
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise EvidenceValidationError("evidence JSON is malformed") from exc
    return evidence_from_dict(decoded)
