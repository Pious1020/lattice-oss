from __future__ import annotations

from cad_runner.containment import ContainmentCapabilities

from recipe_library import (
    CompatibilitySignature,
    LicenseDecision,
    MeasuredArtifactBundle,
    RecipeAdmissionGate,
    RecipeFeatureConfig,
    RecipeRecord,
    SplitVerifierAttestation,
    hand_authored_fixtures,
)
from recipe_library.hashing import canonical_json_bytes, model_sha256, sha256_bytes
from recipe_library.proofs import MeasuredPassClaim, build_claim


def approved_recipe(
    recipe_id: str = "rcp-approved-box",
    *,
    compatibility: CompatibilitySignature | None = None,
    display_name: str = "Approved local box",
) -> RecipeRecord:
    fixture = hand_authored_fixtures()[0]
    return RecipeRecord.model_validate(
        {
            **fixture.model_dump(mode="python"),
            "recipe_id": recipe_id,
            "display_name": display_name,
            "compatibility": compatibility or fixture.compatibility,
            "license": LicenseDecision(
                license_id="LicenseRef-Lattice-Test-Authored",
                approval_status="approved",
                redistribution="allowed",
                decision_record="test-local-authorship-decision",
                decided_by="test-maintainer",
            ),
        }
    )


def strong_capabilities() -> ContainmentCapabilities:
    return ContainmentCapabilities(
        platform="TestOS",
        backend="test-proven-strong",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=True,
        strong_untrusted=True,
    )


def verifier_for(recipe: RecipeRecord) -> SplitVerifierAttestation:
    return SplitVerifierAttestation(
        verifier_id="split-verifier",
        verifier_version="v1",
        recipe_source_sha256=recipe.source.sha256,
        build_boundary_sha256="1" * 64,
        measure_boundary_sha256="2" * 64,
        separate_processes=True,
        untrusted_build_containment=True,
        frozen_geometry_hash_verified=True,
        measurement_import_only=True,
        measurement_cannot_import_recipe_source=True,
    )


def admitted_decision(recipe: RecipeRecord):
    return RecipeAdmissionGate(capability_detector=strong_capabilities).evaluate(
        recipe,
        feature=RecipeFeatureConfig(enabled=True),
        verifier=verifier_for(recipe),
    )


def proof_for(
    recipe: RecipeRecord,
    *,
    validation_id: str = "val-measured-one",
    generation_id: str = "gen-source-one",
) -> tuple[MeasuredPassClaim, MeasuredArtifactBundle]:
    declared_parameters = {parameter.key for parameter in recipe.parameters}
    inputs = canonical_json_bytes(
        {
            key: value
            for key, value in {
                "height_mm": 20.0,
                "length_mm": 40.0,
                "width_mm": 30.0,
            }.items()
            if key in declared_parameters
        }
    )
    script = recipe.source.text.encode("utf-8")
    geometry = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n"
    geometry_sha256 = sha256_bytes(geometry)
    facts = canonical_json_bytes(
        {
            "geometry_sha256": geometry_sha256,
            "is_valid": True,
            "solid_count": 1,
            "volume_mm3": 24000.0,
        }
    )
    facts_sha256 = sha256_bytes(facts)
    brief = "Create a part with 3 radial blades."
    report = {
        "contract_version": "lattice.cad-verification/2",
        "status": "pass",
        "iteration": 1,
        "max_iterations": 1,
        "required_feature_ids": ["whole_artifact"],
        "required_check_ids": ["radial_blade_pattern"],
        "rendered_views": [
            {
                "view_id": view_id,
                "media_type": "image/png",
                "sha256": sha256_bytes(view_id.encode("ascii")),
                "byte_count": 1,
            }
            for view_id in ("iso", "front", "back", "left", "right", "top", "bottom")
        ],
        "feature_inspections": [
            {"feature_id": "whole_artifact", "status": "pass", "note": "visible"}
        ],
        "measured_checks": [
            {
                "check_id": "radial_blade_pattern",
                "tool_id": "radial_blade_pattern",
                "status": "verified_correct",
                "expected": {"blade_count": 3},
                "actual": {"blade_count": 3},
                "method": "test-kernel-measurement",
                "message": "",
                "failure_location_mm": None,
            }
        ],
        "missing_or_failed": [],
        "model_usage": [
            {
                "provider": "test",
                "model_id": "test-vision",
                "purpose": "vision_inspection",
                "input_tokens": 1,
                "output_tokens": 1,
                "input_usd_per_mtok": 0.0,
                "output_usd_per_mtok": 0.0,
                "usd": 0.0,
            }
        ],
        "total_cost_usd": 0.0,
    }
    evidence = canonical_json_bytes(
        {
            "brief": brief,
            "exact_inputs_sha256": sha256_bytes(inputs),
            "facts_sha256": facts_sha256,
            "generation_id": generation_id,
            "geometry_sha256": geometry_sha256,
            "license_sha256": model_sha256(recipe.license),
            "proof_contract_version": "lattice.recipe-measured-proof/2",
            "provenance_sha256": model_sha256(recipe.provenance),
            "recipe_source_sha256": recipe.source.sha256,
            "requires_geometry_evidence": True,
            "script_sha256": sha256_bytes(script),
            "verdict": "verified_correct",
            "verification_report": report,
        }
    )
    unsealed = MeasuredArtifactBundle(
        generation_manifest=b"not-sealed-yet",
        exact_inputs=inputs,
        script=script,
        facts=facts,
        geometry=geometry,
        evidence=evidence,
    )
    return build_claim(
        recipe=recipe,
        validation_id=validation_id,
        source_generation_id=generation_id,
        measured_at_utc="2026-07-12T12:00:00Z",
        bundle_without_manifest=unsealed,
    )
