from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from geometry_evidence import (
    Applicability,
    Coverage,
    CoverageKind,
    EvidenceStatus,
    EvidenceValidationError,
    ExpectedCondition,
    ExpectedOperator,
    MeasurementEvidence,
    ObservationKind,
    ObservedValue,
    Provenance,
    ProvenanceKind,
    Tolerance,
    TopologyKind,
    TopologyReference,
    Uncertainty,
    UncertaintyKind,
    evaluate_condition,
)


def test_valid_hash_bound_evidence_is_deeply_immutable(pass_evidence):
    source = {"diameter": 4.2, "axis": [0.0, 0.0, 1.0]}
    evidence = pass_evidence(
        expected=ExpectedCondition(
            operator=ExpectedOperator.CUSTOM,
            units="mm",
            description="Named compound bore observation satisfies the method predicate.",
        ),
        observed=ObservedValue(value=source, units="mm"),
    )
    source["diameter"] = 99.0
    source["axis"].append(2.0)

    assert evidence.observed.value["diameter"] == 4.2
    assert evidence.observed.value["axis"] == (0.0, 0.0, 1.0)
    with pytest.raises(FrozenInstanceError):
        evidence.status = EvidenceStatus.FAIL
    with pytest.raises(TypeError):
        evidence.observed.value["diameter"] = 8.0


def test_declared_parameter_can_be_recorded_but_never_pass(pass_evidence):
    declared = ObservedValue(
        value=4.2,
        units="mm",
        kind=ObservationKind.DECLARED_PARAMETER,
    )
    provenance = Provenance(
        kind=ProvenanceKind.DECLARED_PARAMETER,
        producer="design-state",
    )
    with pytest.raises(EvidenceValidationError, match="measured or measurement-derived"):
        pass_evidence(observed=declared, provenance=provenance)

    record = pass_evidence(
        status=EvidenceStatus.NOT_EVALUATED,
        observed=declared,
        provenance=provenance,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
        message="Declared bore diameter retained only as design intent.",
    )
    assert record.status is EvidenceStatus.NOT_EVALUATED


@pytest.mark.parametrize("status", [EvidenceStatus.PASS, EvidenceStatus.FAIL])
def test_missing_observation_never_becomes_evaluated(pass_evidence, status):
    with pytest.raises(EvidenceValidationError, match="requires a measured"):
        pass_evidence(status=status, observed=None)


def test_error_requires_error_text_and_cannot_be_pass(pass_evidence):
    with pytest.raises(EvidenceValidationError, match="requires an error message"):
        pass_evidence(
            status=EvidenceStatus.ERROR,
            observed=None,
            coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
            uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
        )
    record = pass_evidence(
        status=EvidenceStatus.ERROR,
        observed=None,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
        error="OpenCascade could not classify the face.",
    )
    assert record.status is EvidenceStatus.ERROR


def test_inadequate_coverage_and_unknown_uncertainty_cannot_pass(pass_evidence):
    with pytest.raises(EvidenceValidationError, match="inadequate coverage"):
        pass_evidence(
            coverage=Coverage(
                kind=CoverageKind.SAMPLED,
                fraction=0.5,
                required_fraction=0.9,
                sample_count=5,
            )
        )
    with pytest.raises(EvidenceValidationError, match="unknown uncertainty"):
        pass_evidence(uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"))


def test_partial_coverage_can_prove_a_specific_failure_but_not_a_pass(pass_evidence):
    coverage = Coverage(
        kind=CoverageKind.SAMPLED,
        fraction=0.25,
        required_fraction=1.0,
        sample_count=1,
        population_count=4,
    )
    failed = pass_evidence(
        status=EvidenceStatus.FAIL,
        observed=ObservedValue(value=4.8, units="mm"),
        coverage=coverage,
    )
    assert failed.status is EvidenceStatus.FAIL
    with pytest.raises(EvidenceValidationError, match="inadequate coverage cannot pass"):
        pass_evidence(coverage=coverage)


def test_not_applicable_has_only_truthful_not_evaluated_state(pass_evidence):
    with pytest.raises(EvidenceValidationError, match="pass/fail evidence must be applicable"):
        pass_evidence(applicability=Applicability.NOT_APPLICABLE)
    record = pass_evidence(
        applicability=Applicability.NOT_APPLICABLE,
        status=EvidenceStatus.NOT_EVALUATED,
        observed=None,
        coverage=Coverage(kind=CoverageKind.NONE, fraction=0.0),
        uncertainty=Uncertainty(kind=UncertaintyKind.UNKNOWN, units="mm"),
    )
    assert record.applicability is Applicability.NOT_APPLICABLE


def test_units_and_status_must_agree_with_values(pass_evidence):
    with pytest.raises(EvidenceValidationError, match="units must match"):
        pass_evidence(observed=ObservedValue(value=4.2, units="in"))
    with pytest.raises(EvidenceValidationError, match="status contradicts"):
        pass_evidence(observed=ObservedValue(value=4.8, units="mm"))
    with pytest.raises(EvidenceValidationError, match="status contradicts"):
        pass_evidence(status=EvidenceStatus.FAIL)


def test_uncertainty_crossing_boundary_prevents_pass(pass_evidence):
    expected = ExpectedCondition(
        operator=ExpectedOperator.AT_MOST,
        maximum=10.0,
        units="mm",
    )
    observed = ObservedValue(value=9.9, units="mm")
    uncertainty = Uncertainty(
        kind=UncertaintyKind.BOUNDED,
        units="mm",
        absolute=0.2,
        basis="probe repeatability",
    )
    tolerance = Tolerance(absolute=0.0, units="mm")
    assert evaluate_condition(expected, observed, tolerance, uncertainty) is False
    with pytest.raises(EvidenceValidationError, match="status contradicts"):
        pass_evidence(
            expected=expected,
            observed=observed,
            uncertainty=uncertainty,
            tolerance=tolerance,
        )
    failed = pass_evidence(
        expected=expected,
        observed=observed,
        uncertainty=uncertainty,
        tolerance=tolerance,
        status=EvidenceStatus.FAIL,
    )
    assert failed.status is EvidenceStatus.FAIL


def test_duplicate_topology_references_are_rejected(pass_evidence):
    reference = TopologyReference(kind=TopologyKind.SOLID, topology_id="solid-1")
    with pytest.raises(EvidenceValidationError, match="must be unique"):
        pass_evidence(topology_references=(reference, reference))


def test_schema_rejects_nonfinite_and_structurally_invalid_values(pass_evidence):
    with pytest.raises(ValueError, match="finite"):
        ObservedValue(value=float("nan"), units="mm")
    with pytest.raises(EvidenceValidationError, match="minimum must not exceed"):
        ExpectedCondition(
            operator=ExpectedOperator.BETWEEN,
            minimum=5.0,
            maximum=4.0,
            units="mm",
        )
    with pytest.raises(EvidenceValidationError, match="exact coverage"):
        Coverage(kind=CoverageKind.EXACT, fraction=0.9, sample_count=1)


def test_artifact_hash_is_exact_lowercase_and_bound_to_bytes(artifact):
    assert artifact.sha256 == artifact.sha256.lower()
    assert len(artifact.sha256) == 64
    assert artifact.byte_size == len(b"ISO-10303-21; measured part bytes")
    with pytest.raises(EvidenceValidationError, match="64 hexadecimal"):
        type(artifact)(artifact_id="art-bad", sha256="not-a-hash", kind="step")


@pytest.mark.parametrize("evidence_id", ["ev-wrong-prefix", "evd-Upper", "evd-has_underscore"])
def test_evidence_identity_matches_goal2_canonical_prefix(pass_evidence, evidence_id):
    with pytest.raises(EvidenceValidationError, match="canonical lowercase 'evd-'"):
        pass_evidence(evidence_id=evidence_id)


def test_custom_predicate_still_requires_all_proof_boundaries(pass_evidence):
    custom = ExpectedCondition(
        operator=ExpectedOperator.CUSTOM,
        units="1",
        description="The topology classifier verifies a manifold-specific predicate.",
    )
    record = pass_evidence(
        expected=custom,
        observed=ObservedValue(value={"coaxial": True}, units="1"),
        uncertainty=Uncertainty(kind=UncertaintyKind.EXACT, units="1"),
        tolerance=Tolerance(units="1"),
    )
    assert isinstance(record, MeasurementEvidence)
