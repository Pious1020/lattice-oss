from __future__ import annotations

import hashlib

import pytest

from geometry_evidence import (
    EXTERNAL_INSPECTION_SCHEMA_VERSION,
    CoverageKind,
    EvidenceStatus,
    EvidenceValidationError,
    ExpectedCondition,
    ExpectedOperator,
    ProvenanceKind,
    Tolerance,
    UncertaintyKind,
    evidence_from_json,
    import_external_inspection,
    to_goal2_record,
)


REPORT_BYTES = b"signed CMM report: feature bore-1 diameter 4.195 mm"


def external_payload(artifact, **updates):
    values = {
        "schema_version": EXTERNAL_INSPECTION_SCHEMA_VERSION,
        "inspection_id": "inspection-cmm-42",
        "inspection_type": "cmm",
        "specimen_id": "specimen-bracket-007",
        "inspected_artifact_sha256": artifact.sha256,
        "result": "pass",
        "method": {"id": "zeiss-cmm-bore", "version": "2026.1"},
        "report_artifact": {
            "artifact_id": "art-cmm-report-42",
            "sha256": hashlib.sha256(REPORT_BYTES).hexdigest(),
            "kind": "cmm-report",
            "byte_size": len(REPORT_BYTES),
        },
        "observed": {"value": 4.195, "units": "mm"},
        "coverage": {
            "fraction": 1.0,
            "required_fraction": 1.0,
            "sample_count": 4,
            "population_count": 4,
            "resolution": "four-point bore circle",
        },
        "uncertainty": {
            "kind": "bounded",
            "units": "mm",
            "absolute": 0.002,
            "basis": "calibrated instrument certificate",
        },
        "performed_at": "2026-07-15T14:30:00-05:00",
        "inspector": {"id": "inspector-7", "organization": "qualified-lab"},
        "topology_references": [
            {"kind": "face", "topology_id": "face-17", "persistent_name": "bore-wall"}
        ],
        "notes": "CMM result imported from the retained report.",
    }
    values.update(updates)
    return values


@pytest.fixture
def physical_expected():
    return ExpectedCondition(
        operator=ExpectedOperator.EQUALS,
        value=4.2,
        units="mm",
        description="M4 clearance bore inspection",
    )


def test_absent_physical_evidence_is_truthful_not_evaluated_not_blocker(
    artifact, subject, physical_expected
):
    evidence = import_external_inspection(
        None,
        evidence_id="evd-physical-bore",
        quantity="bore_diameter",
        artifact=artifact,
        subject=subject,
        expected=physical_expected,
        tolerance=Tolerance(absolute=0.02, units="mm"),
    )
    assert evidence.status is EvidenceStatus.NOT_EVALUATED
    assert evidence.observed is None
    assert evidence.coverage.kind is CoverageKind.NONE
    assert evidence.uncertainty.kind is UncertaintyKind.UNKNOWN
    assert evidence.provenance.kind is ProvenanceKind.MISSING
    assert to_goal2_record(evidence)["is_measured_proof"] is False


def test_valid_cmm_evidence_requires_and_hashes_real_report_bytes(
    artifact, subject, physical_expected
):
    evidence = import_external_inspection(
        external_payload(artifact),
        evidence_id="evd-physical-bore",
        quantity="bore_diameter",
        artifact=artifact,
        subject=subject,
        expected=physical_expected,
        report_bytes=REPORT_BYTES,
        tolerance=Tolerance(absolute=0.01, units="mm"),
    )
    assert evidence.status is EvidenceStatus.PASS
    assert evidence.provenance.kind is ProvenanceKind.PHYSICAL_INSPECTION
    assert evidence.provenance.source_artifact.sha256 == hashlib.sha256(REPORT_BYTES).hexdigest()
    assert evidence.provenance.recorded_at == "2026-07-15T19:30:00Z"
    assert evidence.topology_references[0].topology_id == "face-17"
    assert to_goal2_record(evidence)["is_measured_proof"] is True
    assert evidence_from_json(evidence.canonical_bytes()) == evidence


def test_present_external_evidence_without_bytes_is_invalid_not_absent(
    artifact, subject, physical_expected
):
    with pytest.raises(EvidenceValidationError, match="requires report_bytes"):
        import_external_inspection(
            external_payload(artifact),
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
        )

    empty_report = external_payload(
        artifact,
        report_artifact={
            "artifact_id": "art-empty-report",
            "sha256": hashlib.sha256(b"").hexdigest(),
            "kind": "cmm-report",
            "byte_size": 0,
        },
    )
    with pytest.raises(EvidenceValidationError, match="must not be empty"):
        import_external_inspection(
            empty_report,
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
            report_bytes=b"",
        )


@pytest.mark.parametrize(
    "mutation, expected_message",
    [
        ({"inspected_artifact_sha256": "0" * 64}, "not bound to the target"),
        (
            {
                "report_artifact": {
                    "artifact_id": "art-cmm-report-42",
                    "sha256": "0" * 64,
                    "kind": "cmm-report",
                }
            },
            "do not match report sha256",
        ),
        (
            {
                "report_artifact": {
                    "artifact_id": "art-cmm-report-42",
                    "sha256": hashlib.sha256(REPORT_BYTES).hexdigest(),
                    "kind": "cmm-report",
                    "byte_size": len(REPORT_BYTES) + 1,
                }
            },
            "do not match report byte_size",
        ),
        ({"inspection_type": "imaginary"}, "unsupported physical inspection"),
    ],
)
def test_external_identity_and_type_mismatches_are_rejected(
    artifact, subject, physical_expected, mutation, expected_message
):
    with pytest.raises(EvidenceValidationError, match=expected_message):
        import_external_inspection(
            external_payload(artifact, **mutation),
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
            report_bytes=REPORT_BYTES,
        )


def test_external_pass_requires_observation_and_adequate_coverage(
    artifact, subject, physical_expected
):
    payload = external_payload(artifact)
    del payload["observed"]
    with pytest.raises(EvidenceValidationError, match="requires an observed value"):
        import_external_inspection(
            payload,
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
            report_bytes=REPORT_BYTES,
        )

    payload = external_payload(
        artifact,
        coverage={"fraction": 0.25, "required_fraction": 1.0, "sample_count": 1},
    )
    with pytest.raises(EvidenceValidationError, match="inadequate coverage"):
        import_external_inspection(
            payload,
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
            report_bytes=REPORT_BYTES,
        )


def test_external_claim_cannot_contradict_observation(artifact, subject, physical_expected):
    payload = external_payload(artifact, observed={"value": 4.5, "units": "mm"})
    with pytest.raises(EvidenceValidationError, match="status contradicts"):
        import_external_inspection(
            payload,
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
            report_bytes=REPORT_BYTES,
            tolerance=Tolerance(absolute=0.01, units="mm"),
        )


def test_external_measurement_error_remains_error(artifact, subject, physical_expected):
    payload = external_payload(
        artifact,
        result="error",
        observed=None,
        coverage={"fraction": 0.0, "sample_count": 0},
        uncertainty={"kind": "unknown", "units": "mm"},
        error="CMM probe qualification failed.",
    )
    evidence = import_external_inspection(
        payload,
        evidence_id="evd-physical-bore",
        quantity="bore_diameter",
        artifact=artifact,
        subject=subject,
        expected=physical_expected,
        report_bytes=REPORT_BYTES,
    )
    assert evidence.status is EvidenceStatus.ERROR
    assert to_goal2_record(evidence)["status"] == "execution_error"


def test_unknown_external_keys_are_rejected(artifact, subject, physical_expected):
    payload = external_payload(artifact)
    payload["claimed_certified"] = True
    with pytest.raises(EvidenceValidationError, match="unknown keys"):
        import_external_inspection(
            payload,
            evidence_id="evd-physical-bore",
            quantity="bore_diameter",
            artifact=artifact,
            subject=subject,
            expected=physical_expected,
            report_bytes=REPORT_BYTES,
        )
