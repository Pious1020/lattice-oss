from __future__ import annotations

import pytest

from geometry_evidence import (
    Applicability,
    Coverage,
    CoverageKind,
    EvidenceStatus,
    Uncertainty,
    UncertaintyKind,
    to_engineering_state_record,
    to_goal2_entities,
    to_goal2_evidence_reference,
    to_goal2_measured_evidence_record,
    to_goal2_record,
    to_goal2_validation_record,
    to_legacy_validation_record,
)


def test_goal2_adapter_preserves_hash_binding_and_truth_status(pass_evidence):
    evidence = pass_evidence()
    record = to_engineering_state_record(evidence)
    assert record == to_goal2_record(evidence)
    assert record["status"] == "pass"
    assert record["evidence_status"] == "pass"
    assert record["is_measured_proof"] is True
    assert record["artifact"]["sha256"] == evidence.artifact.sha256
    assert record["evidence_sha256"] == evidence.digest_sha256
    assert record["quantity"] == "bore_diameter"
    assert record["generation"] == "gen-0007"
    assert record["entity"] == "cmp-bracket"


def test_goal2_adapter_maps_absence_error_and_applicability_without_pass(pass_evidence):
    missing = pass_evidence(
        status=EvidenceStatus.NOT_EVALUATED,
        observed=None,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
    )
    assert to_goal2_record(missing)["status"] == "not_evaluated"
    assert to_goal2_record(missing)["is_measured_proof"] is False

    not_applicable = pass_evidence(
        status=EvidenceStatus.NOT_EVALUATED,
        applicability=Applicability.NOT_APPLICABLE,
        observed=None,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
    )
    assert to_goal2_record(not_applicable)["status"] == "not_applicable"

    error = pass_evidence(
        status=EvidenceStatus.ERROR,
        observed=None,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
        error="measurement process failed",
    )
    assert to_goal2_record(error)["status"] == "execution_error"
    assert to_goal2_record(error)["is_measured_proof"] is False


@pytest.mark.parametrize(
    ("canonical_status", "legacy_status"),
    [
        (EvidenceStatus.NOT_EVALUATED, "not_evaluated"),
        (EvidenceStatus.ERROR, "execution_error"),
    ],
)
def test_legacy_adapter_never_turns_missing_or_error_into_pass(
    pass_evidence, canonical_status, legacy_status
):
    updates = {
        "status": canonical_status,
        "observed": None,
        "coverage": Coverage(kind=CoverageKind.NONE, fraction=0.0),
        "uncertainty": Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
    }
    if canonical_status is EvidenceStatus.ERROR:
        updates["error"] = "kernel failure"
    record = to_legacy_validation_record(
        pass_evidence(**updates),
        check="chk-bore-diameter",
    )
    assert record["status"] == legacy_status
    assert record["measured"]["canonical_status"] == canonical_status.value
    assert record["measured"]["is_measured_proof"] is False
    assert len(record["evidence"][0]["sha256"]) == 64
    from design_state import ValidationResult

    assert ValidationResult.model_validate(record).status == legacy_status


def test_legacy_adapter_validates_legacy_specific_arguments(pass_evidence):
    with pytest.raises(ValueError, match="check"):
        to_legacy_validation_record(pass_evidence(), check="")
    with pytest.raises(ValueError, match="severity"):
        to_legacy_validation_record(pass_evidence(), check="chk-x", severity="fatal")
    with pytest.raises(ValueError, match="validation_id"):
        to_legacy_validation_record(
            pass_evidence(),
            check="chk-x",
            validation_id="eval-wrong-prefix",
        )


def test_goal2_entity_adapters_validate_against_real_public_models(pass_evidence):
    from design_state import EngineeringValidation, EvidenceReference, MeasuredEvidence

    evidence = pass_evidence()
    reference = to_goal2_evidence_reference(evidence)
    measurement = to_goal2_measured_evidence_record(evidence)
    validation = to_goal2_validation_record(
        evidence,
        check_id="bore-diameter",
        policy_version="geometry-evidence@1",
    )
    assert EvidenceReference.model_validate(reference).artifact_id == evidence.artifact.artifact_id
    assert MeasuredEvidence.model_validate(measurement).quantity == "bore_diameter"
    assert EngineeringValidation.model_validate(validation).status == "pass"
    entities = to_goal2_entities(
        evidence,
        check_id="bore-diameter",
        policy_version="geometry-evidence@1",
    )
    assert entities == {
        "reference": reference,
        "measured_evidence": measurement,
        "validation": validation,
    }


def test_goal2_absence_has_no_measured_entity_or_evidence_claim(pass_evidence):
    from design_state import EngineeringValidation

    missing = pass_evidence(
        status=EvidenceStatus.NOT_EVALUATED,
        observed=None,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
    )
    assert to_goal2_measured_evidence_record(missing) is None
    validation = to_goal2_validation_record(
        missing,
        check_id="physical-bore-inspection",
        policy_version="geometry-evidence@1",
    )
    parsed = EngineeringValidation.model_validate(validation)
    assert parsed.status == "not_evaluated"
    assert parsed.evidence == []


def test_legacy_adapter_validates_against_real_validation_result(pass_evidence):
    from design_state import ValidationResult

    record = to_legacy_validation_record(
        pass_evidence(),
        check="chk-bore-diameter",
    )
    parsed = ValidationResult.model_validate(record)
    assert parsed.id == "vr-bore-diameter"
    assert parsed.status == "pass"
    assert parsed.evidence[0].sha256 == pass_evidence().artifact.sha256
