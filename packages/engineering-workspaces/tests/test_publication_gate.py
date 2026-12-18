from __future__ import annotations

from dataclasses import replace

import pytest

from engineering_workspaces.publication import (
    CheckStatus,
    EvidenceProducerKind,
    EvidenceRecord,
    EvidenceResult,
    PublicationCandidate,
    PublicationGate,
    PublicationStatus,
    RequirementEvidenceRule,
)

HASH_A = "a" * 64
HASH_B = "b" * 64


def _evidence(
    *,
    evidence_id: str,
    evidence_type: str,
    requirement_id: str,
    result: EvidenceResult = EvidenceResult.PASS,
    producer_kind: EvidenceProducerKind = EvidenceProducerKind.ENGINEERING_TOOL,
    human_review_status: str = "not_required",
) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id=evidence_id,
        evidence_type=evidence_type,
        producer="fixture independent verifier",
        producer_kind=producer_kind,
        tool_id="fixture.verifier",
        tool_version="1.0.0",
        input_hashes=(HASH_A,),
        output_hashes=(HASH_B,),
        units="mm",
        method="independent deterministic fixture",
        timestamp="2026-07-25T00:00:00Z",
        requirement_ids=(requirement_id,),
        result=result,
        revision_id="revision-one",
        configuration_ids=("configuration-open", "configuration-closed"),
        criterion_ids=(
            f"criterion-{requirement_id.removeprefix('requirement-')}",
        ),
        human_review_status=human_review_status,
    )


def _candidate(evidence: tuple[EvidenceRecord, ...]) -> PublicationCandidate:
    return PublicationCandidate(
        candidate_id="candidate-one",
        revision_id="revision-one",
        checks={
            name: CheckStatus.PASS
            for name in (
                "source_policy",
                "compilation",
                "geometry",
                "topology",
                "identity",
                "measurements",
                "calculations",
                "analyses",
                "manufacturing",
                "assembly",
                "visual",
                "preservation",
                "reproducibility",
            )
        },
        requirements=(
            RequirementEvidenceRule(
                requirement_id="requirement-dimension",
                accepted_evidence_types=("structured_measurement",),
                required_configuration_ids=("configuration-open",),
                accepted_methods=("independent deterministic fixture",),
                required_input_hashes=(HASH_A,),
                required_criterion_ids=("criterion-dimension",),
            ),
            RequirementEvidenceRule(
                requirement_id="requirement-analysis",
                accepted_evidence_types=("solver_result",),
                accepted_methods=("independent deterministic fixture",),
                required_input_hashes=(HASH_A,),
                required_criterion_ids=("criterion-analysis",),
            ),
        ),
        evidence=evidence,
        artifact_hashes={"assembly-step": HASH_A},
        configuration_ids=("configuration-open", "configuration-closed"),
    )


def test_verified_publication_requires_matching_hash_bound_evidence() -> None:
    candidate = _candidate(
        (
            _evidence(
                evidence_id="evidence-dimension",
                evidence_type="structured_measurement",
                requirement_id="requirement-dimension",
            ),
            _evidence(
                evidence_id="evidence-analysis",
                evidence_type="solver_result",
                requirement_id="requirement-analysis",
            ),
        )
    )

    first = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )
    second = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )

    assert first.allowed is True
    assert first.blocking_reasons == ()
    assert first.manifest_hash == second.manifest_hash


@pytest.mark.parametrize(
    ("field_name", "reason_suffix"),
    [
        ("accepted_methods", "accepted-methods"),
        ("required_input_hashes", "input-hashes"),
        ("required_criterion_ids", "criterion-ids"),
    ],
)
def test_verified_publication_rejects_incomplete_requirement_bindings(
    field_name,
    reason_suffix,
) -> None:
    evidence = _evidence(
        evidence_id="evidence-dimension",
        evidence_type="structured_measurement",
        requirement_id="requirement-dimension",
    )
    candidate = replace(
        _candidate((evidence,)),
        requirements=(
            replace(
                _candidate(()).requirements[0],
                **{field_name: ()},
            ),
        ),
    )

    verified = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )
    conceptual = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.CONCEPTUAL,
    )

    assert verified.allowed is False
    assert (
        "requirement-binding-incomplete:"
        f"requirement-dimension:{reason_suffix}"
    ) in verified.blocking_reasons
    assert conceptual.allowed is True


@pytest.mark.parametrize(
    ("changed_field", "changed_value"),
    [
        ("method", "different verification method"),
        ("input_hashes", (HASH_B,)),
        ("criterion_ids", ("criterion-other",)),
    ],
)
def test_requirement_rule_binds_method_definition_hash_and_criterion(
    changed_field,
    changed_value,
) -> None:
    evidence = replace(
        _evidence(
            evidence_id="evidence-dimension",
            evidence_type="structured_measurement",
            requirement_id="requirement-dimension",
        ),
        criterion_ids=("criterion-dimension",),
    )
    rule = RequirementEvidenceRule(
        requirement_id="requirement-dimension",
        accepted_evidence_types=("structured_measurement",),
        accepted_methods=("independent deterministic fixture",),
        required_input_hashes=(HASH_A,),
        required_criterion_ids=("criterion-dimension",),
    )
    candidate = replace(
        _candidate((evidence,)),
        requirements=(rule,),
    )
    assert PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    ).allowed

    rejected = replace(
        candidate,
        evidence=(replace(evidence, **{changed_field: changed_value}),),
    )
    decision = PublicationGate().evaluate(
        rejected,
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )
    assert decision.allowed is False
    assert decision.unverified_requirement_ids == ("requirement-dimension",)


def test_failed_solver_cannot_satisfy_analysis_requirement() -> None:
    failed = _evidence(
        evidence_id="evidence-analysis",
        evidence_type="solver_result",
        requirement_id="requirement-analysis",
        result=EvidenceResult.FAIL,
    )
    candidate = _candidate(
        (
            _evidence(
                evidence_id="evidence-dimension",
                evidence_type="structured_measurement",
                requirement_id="requirement-dimension",
            ),
            failed,
        )
    )

    decision = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.RELEASED,
    )

    assert decision.allowed is False
    assert "requirement-unverified:requirement-analysis" in decision.blocking_reasons


def test_render_and_model_claims_cannot_substitute_for_measurement_evidence() -> None:
    render = _evidence(
        evidence_id="evidence-render",
        evidence_type="render_inspection",
        requirement_id="requirement-dimension",
    )
    model_claim = _evidence(
        evidence_id="evidence-model-claim",
        evidence_type="structured_measurement",
        requirement_id="requirement-dimension",
        producer_kind=EvidenceProducerKind.LANGUAGE_MODEL,
    )
    analysis = _evidence(
        evidence_id="evidence-analysis",
        evidence_type="solver_result",
        requirement_id="requirement-analysis",
    )

    decision = PublicationGate().evaluate(
        _candidate((render, model_claim, analysis)),
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )

    assert decision.allowed is False
    assert "requirement-unverified:requirement-dimension" in decision.blocking_reasons


def test_missing_configuration_coverage_blocks_verified_publication() -> None:
    dimension = replace(
        _evidence(
            evidence_id="evidence-dimension",
            evidence_type="structured_measurement",
            requirement_id="requirement-dimension",
        ),
        configuration_ids=("configuration-closed",),
    )
    analysis = _evidence(
        evidence_id="evidence-analysis",
        evidence_type="solver_result",
        requirement_id="requirement-analysis",
    )

    decision = PublicationGate().evaluate(
        _candidate((dimension, analysis)),
        requested_status=PublicationStatus.RELEASED,
    )

    assert decision.allowed is False
    assert "requirement-unverified:requirement-dimension" in decision.blocking_reasons


def test_human_evidence_requires_explicit_rule_and_approval() -> None:
    human = _evidence(
        evidence_id="evidence-human",
        evidence_type="structured_measurement",
        requirement_id="requirement-dimension",
        producer_kind=EvidenceProducerKind.HUMAN,
    )
    analysis = _evidence(
        evidence_id="evidence-analysis",
        evidence_type="solver_result",
        requirement_id="requirement-analysis",
    )
    denied = PublicationGate().evaluate(
        _candidate((human, analysis)),
        requested_status=PublicationStatus.RELEASED,
    )

    approved_human = replace(human, human_review_status="approved")
    candidate = _candidate((approved_human, analysis))
    allowed_rule = replace(
        candidate.requirements[0],
        allow_human_review=True,
    )
    allowed = PublicationGate().evaluate(
        replace(
            candidate,
            requirements=(allowed_rule, candidate.requirements[1]),
        ),
        requested_status=PublicationStatus.RELEASED,
    )

    assert denied.allowed is False
    assert "requirement-unverified:requirement-dimension" in denied.blocking_reasons
    assert allowed.allowed is True


def test_conceptual_status_records_gaps_without_claiming_verification() -> None:
    candidate = replace(
        _candidate(()),
        checks={"source_policy": CheckStatus.PASS},
    )

    conceptual = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.CONCEPTUAL,
    )
    released = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.RELEASED,
    )

    assert conceptual.allowed is True
    assert conceptual.unverified_requirement_ids == (
        "requirement-analysis",
        "requirement-dimension",
    )
    assert "missing-check:geometry" in conceptual.advisory_reasons
    assert released.allowed is False
    assert "missing-check:geometry" in released.blocking_reasons


def test_raw_language_model_kind_is_coerced_and_cannot_satisfy_a_requirement() -> None:
    model_claim = _evidence(
        evidence_id="evidence-model-claim",
        evidence_type="structured_measurement",
        requirement_id="requirement-dimension",
    )
    model_claim = EvidenceRecord(
        **{
            **model_claim.as_mapping(),
            "producer_kind": "language_model",
            "result": EvidenceResult.PASS,
        }
    )

    assert model_claim.producer_kind is EvidenceProducerKind.LANGUAGE_MODEL
    assert model_claim.can_satisfy_requirement is False


def test_publication_candidate_rejects_an_empty_requirement_contract() -> None:
    with pytest.raises(ValueError, match="at least one requirement"):
        replace(_candidate(()), requirements=())


def test_gate_manifest_hash_binds_the_complete_requirement_rule() -> None:
    candidate = _candidate(
        (
            _evidence(
                evidence_id="evidence-dimension",
                evidence_type="structured_measurement",
                requirement_id="requirement-dimension",
            ),
            _evidence(
                evidence_id="evidence-analysis",
                evidence_type="solver_result",
                requirement_id="requirement-analysis",
            ),
        )
    )
    baseline = PublicationGate().evaluate(
        candidate,
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )
    changed_rule = replace(
        candidate.requirements[0],
        allow_human_review=True,
    )
    modified = PublicationGate().evaluate(
        replace(
            candidate,
            requirements=(changed_rule, candidate.requirements[1]),
        ),
        requested_status=PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
    )

    assert baseline.manifest_hash != modified.manifest_hash
