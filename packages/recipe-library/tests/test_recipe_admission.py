from __future__ import annotations

from dataclasses import replace

import pytest
from cad_runner.containment import ContainmentCapabilities

from recipe_library import (
    LicenseDecision,
    RecipeAdmissionGate,
    RecipeFeatureConfig,
    RecipeRecord,
    SplitVerifierAttestation,
    hand_authored_fixtures,
    make_source,
)

from helpers import approved_recipe, proof_for, strong_capabilities, verifier_for
from recipe_library.hashing import canonical_json_bytes, decode_canonical_json
from recipe_library.proofs import aggregate_verdict, build_claim, verify_measured_pass


def weak_capabilities() -> ContainmentCapabilities:
    return ContainmentCapabilities(
        platform="TestOS",
        backend="test-weak",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=False,
        process_limit_enforced=True,
        strong_untrusted=False,
    )


def test_feature_flag_defaults_off_and_pending_license_is_explicit() -> None:
    recipe = hand_authored_fixtures()[0]
    decision = RecipeAdmissionGate(capability_detector=weak_capabilities).evaluate(recipe)
    assert not decision.admitted
    assert decision.source_policy_checked
    assert decision.reasons == (
        "feature_disabled",
        "license_pending",
        "redistribution_not_approved",
        "split_verifier_missing",
        "strong_untrusted_containment_unavailable",
    )


def test_rejected_and_redistribution_unknown_licenses_are_distinct() -> None:
    recipe = approved_recipe()
    rejected_license = LicenseDecision(
        license_id="LicenseRef-Rejected",
        approval_status="rejected",
        redistribution="unknown",
        decision_record="test-rejected-decision",
        decided_by="test-maintainer",
    )
    rejected = RecipeRecord.model_validate(
        {**recipe.model_dump(mode="python"), "license": rejected_license}
    )
    decision = RecipeAdmissionGate(capability_detector=strong_capabilities).evaluate(
        rejected,
        feature=RecipeFeatureConfig(enabled=True),
        verifier=verifier_for(rejected),
    )
    assert decision.reasons == ("license_rejected", "redistribution_not_approved")


def test_current_style_containment_unavailable_refuses_admission() -> None:
    recipe = approved_recipe()
    decision = RecipeAdmissionGate(capability_detector=weak_capabilities).evaluate(
        recipe,
        feature=RecipeFeatureConfig(enabled=True),
        verifier=verifier_for(recipe),
    )
    assert not decision.admitted
    assert decision.reasons == ("strong_untrusted_containment_unavailable",)


def test_source_policy_rejection_is_reported_even_when_feature_disabled() -> None:
    recipe = approved_recipe()
    unsafe = make_source("import os\n\ndef build(params):\n    return params\n")
    unsafe_recipe = RecipeRecord.model_validate(
        {**recipe.model_dump(mode="python"), "source": unsafe}
    )
    decision = RecipeAdmissionGate(capability_detector=weak_capabilities).evaluate(unsafe_recipe)
    assert "source_policy_import_not_allowed" in decision.reasons
    assert "feature_disabled" in decision.reasons


def test_split_verifier_must_be_source_bound_and_prove_distinct_import_only_measurement() -> None:
    recipe = approved_recipe()
    verifier = verifier_for(recipe)
    invalid = SplitVerifierAttestation.model_validate(
        {
            **verifier.model_dump(mode="python"),
            "recipe_source_sha256": "f" * 64,
            "measure_boundary_sha256": verifier.build_boundary_sha256,
            "measurement_import_only": False,
        }
    )
    decision = RecipeAdmissionGate(capability_detector=strong_capabilities).evaluate(
        recipe,
        feature=RecipeFeatureConfig(enabled=True),
        verifier=invalid,
    )
    assert decision.reasons == (
        "split_verifier_boundary_reuse",
        "split_verifier_contract_unproven",
        "split_verifier_source_mismatch",
    )


def test_all_future_prerequisites_can_only_mark_eligibility_without_execution(monkeypatch) -> None:
    recipe = approved_recipe()

    def forbidden(*args, **kwargs):
        raise AssertionError("recipe execution must not be called by admission")

    monkeypatch.setattr("cad_runner.runner.run_part_script", forbidden)
    decision = RecipeAdmissionGate(capability_detector=strong_capabilities).evaluate(
        recipe,
        feature=RecipeFeatureConfig(enabled=True),
        verifier=verifier_for(recipe),
    )
    assert decision.admitted
    assert decision.reasons == ()


def _reseal_evidence(recipe: RecipeRecord, claim, bundle, evidence: dict):
    return build_claim(
        recipe=recipe,
        validation_id=claim.validation_id,
        source_generation_id=claim.source_generation_id,
        measured_at_utc=claim.measured_at_utc,
        bundle_without_manifest=replace(
            bundle,
            generation_manifest=b"not-sealed",
            evidence=canonical_json_bytes(evidence),
        ),
    )


def test_measured_pass_rejects_the_legacy_self_declared_pass_blob() -> None:
    recipe = approved_recipe()
    claim, bundle = proof_for(recipe)
    evidence = decode_canonical_json(bundle.evidence)
    evidence.pop("brief")
    evidence.pop("proof_contract_version")
    evidence.pop("verdict")
    evidence.pop("verification_report")
    evidence["result"] = "PASS"
    resealed_claim, resealed_bundle = _reseal_evidence(recipe, claim, bundle, evidence)

    with pytest.raises(ValueError, match="complete proof-bound envelope"):
        verify_measured_pass(recipe, resealed_claim, resealed_bundle)


def test_measured_pass_rejects_a_recomputed_verified_wrong_required_check() -> None:
    recipe = approved_recipe()
    claim, bundle = proof_for(recipe)
    evidence = decode_canonical_json(bundle.evidence)
    report = evidence["verification_report"]
    report["status"] = "fail"
    report["missing_or_failed"] = ["check:radial_blade_pattern:verified_wrong"]
    report["measured_checks"][0]["status"] = "verified_wrong"
    report["measured_checks"][0]["actual"]["blade_count"] = 4
    evidence["verdict"] = "verified_wrong"
    resealed_claim, resealed_bundle = _reseal_evidence(recipe, claim, bundle, evidence)

    with pytest.raises(ValueError, match="requires verified_correct"):
        verify_measured_pass(recipe, resealed_claim, resealed_bundle)


def test_measured_pass_rejects_a_recomputed_not_attempted_required_check() -> None:
    recipe = approved_recipe()
    claim, bundle = proof_for(recipe)
    evidence = decode_canonical_json(bundle.evidence)
    report = evidence["verification_report"]
    report["status"] = "fail"
    report["missing_or_failed"] = ["check:radial_blade_pattern:not_attempted"]
    report["measured_checks"][0]["status"] = "not_attempted"
    report["measured_checks"][0]["actual"] = {}
    evidence["verdict"] = "not_attempted"
    resealed_claim, resealed_bundle = _reseal_evidence(recipe, claim, bundle, evidence)

    with pytest.raises(ValueError, match="requires verified_correct"):
        verify_measured_pass(recipe, resealed_claim, resealed_bundle)


def test_measured_pass_rejects_a_recomputed_not_verifiable_required_check() -> None:
    recipe = approved_recipe()
    claim, bundle = proof_for(recipe)
    evidence = decode_canonical_json(bundle.evidence)
    evidence["brief"] = "Create 2 mm diameter through holes evenly spaced."
    evidence["verdict"] = "not_verifiable"
    report = evidence["verification_report"]
    report["status"] = "fail"
    report["missing_or_failed"] = ["check:hole_pattern_metrology:not_verifiable"]
    report["required_check_ids"] = ["hole_pattern_metrology"]
    report["measured_checks"] = [
        {
            "check_id": "hole_pattern_metrology",
            "tool_id": "hole_pattern_metrology",
            "status": "not_verifiable",
            "expected": {
                "angular_tolerance_deg": 2.0,
                "diameter_tolerance_mm": 0.1,
                "evenly_spaced": True,
                "hole_diameter_mm": 2.0,
            },
            "actual": {"diameters_mm": [2.0]},
            "method": "test-kernel-measurement",
            "message": "",
            "failure_location_mm": None,
        }
    ]
    resealed_claim, resealed_bundle = _reseal_evidence(recipe, claim, bundle, evidence)

    with pytest.raises(ValueError, match="requires verified_correct"):
        verify_measured_pass(recipe, resealed_claim, resealed_bundle)


def test_measured_pass_rejects_a_missing_brief_derived_required_check() -> None:
    recipe = approved_recipe()
    claim, bundle = proof_for(recipe)
    evidence = decode_canonical_json(bundle.evidence)
    evidence["verification_report"]["required_check_ids"] = ["unrelated_check"]
    resealed_claim, resealed_bundle = _reseal_evidence(recipe, claim, bundle, evidence)

    with pytest.raises(ValueError, match="independently recomputed|brief-derived"):
        verify_measured_pass(recipe, resealed_claim, resealed_bundle)


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (("verified_correct",), "verified_correct"),
        (("not_verifiable", "verified_correct"), "not_verifiable"),
        (("not_attempted", "not_verifiable"), "not_attempted"),
        (("verified_wrong", "not_attempted"), "verified_wrong"),
    ],
)
def test_four_way_verdict_precedence(statuses: tuple[str, ...], expected: str) -> None:
    assert aggregate_verdict(statuses) == expected


def test_four_way_verdict_rejects_legacy_pass_vocabulary() -> None:
    with pytest.raises(ValueError, match="four-way verdict vocabulary"):
        aggregate_verdict(("pass",))
