"""Exact measured-PASS proof verification for recipe learning/admission."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .hashing import canonical_json_bytes, decode_canonical_json, model_sha256, sha256_bytes
from .schema import GenerationId, MeasuredValidationRecord, RecipeRecord, ValidationId


MAX_PROOF_JSON_BYTES = 2 * 1024 * 1024
MAX_GEOMETRY_BYTES = 64 * 1024 * 1024
MAX_VERIFICATION_CHECKS = 128
VERIFICATION_CONTRACT = "lattice.cad-verification/2"
MEASURED_PROOF_CONTRACT = "lattice.recipe-measured-proof/2"
VERDICTS = frozenset(
    {"verified_correct", "verified_wrong", "not_attempted", "not_verifiable"}
)
_VERDICT_PRECEDENCE = (
    "verified_wrong",
    "not_attempted",
    "not_verifiable",
    "verified_correct",
)
_MEASURED_EVIDENCE_KEYS = frozenset(
    {
        "brief",
        "exact_inputs_sha256",
        "facts_sha256",
        "generation_id",
        "geometry_sha256",
        "license_sha256",
        "proof_contract_version",
        "provenance_sha256",
        "recipe_source_sha256",
        "requires_geometry_evidence",
        "script_sha256",
        "verdict",
        "verification_report",
    }
)
_SHA256_EVIDENCE_KEYS = frozenset(
    {
        "exact_inputs_sha256",
        "facts_sha256",
        "geometry_sha256",
        "license_sha256",
        "provenance_sha256",
        "recipe_source_sha256",
        "script_sha256",
    }
)


@dataclass(frozen=True)
class MeasuredArtifactBundle:
    generation_manifest: bytes
    exact_inputs: bytes
    script: bytes
    facts: bytes
    geometry: bytes
    evidence: bytes


class MeasuredPassClaim(MeasuredValidationRecord):
    """Typed claim; acceptance still requires every exact byte in a bundle."""


def _bounded_nonempty(name: str, payload: bytes, limit: int) -> None:
    if not isinstance(payload, bytes) or not payload:
        raise ValueError(f"{name} must contain exact non-empty bytes")
    if len(payload) > limit:
        raise ValueError(f"{name} exceeds the {limit}-byte proof bound")


def _expected_manifest(recipe: RecipeRecord, claim: MeasuredPassClaim) -> dict[str, str]:
    return {
        "evidence_sha256": claim.evidence_sha256,
        "facts_sha256": claim.facts_sha256,
        "generation_id": claim.source_generation_id,
        "geometry_sha256": claim.geometry_sha256,
        "inputs_sha256": claim.exact_inputs_sha256,
        "license_sha256": claim.license_sha256,
        "provenance_sha256": claim.provenance_sha256,
        "recipe_id": recipe.recipe_id,
        "recipe_source_sha256": recipe.source.sha256,
        "script_sha256": claim.script_sha256,
    }


def _verification_contract() -> tuple[Any, Any]:
    """Load the product verifier lazily and fail closed outside the full workspace."""

    try:
        from agent_orchestrator.cad_verification import (
            derive_generated_verification_requirements,
            truthful_completion_report,
        )
    except (ImportError, RuntimeError) as exc:
        raise ValueError("the complete CAD verification contract is unavailable") from exc
    return derive_generated_verification_requirements, truthful_completion_report


def _bounded_unique_ids(value: object, *, label: str) -> tuple[str, ...]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or not value
        or len(value) > MAX_VERIFICATION_CHECKS
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise ValueError(f"verification report {label} are missing or invalid")
    result = tuple(value)
    if len(set(result)) != len(result):
        raise ValueError(f"verification report {label} contain duplicates")
    return result


def aggregate_verdict(statuses: Sequence[str]) -> str:
    """Apply the fail-closed four-way verdict precedence."""

    if not statuses or any(status not in VERDICTS for status in statuses):
        raise ValueError("required checks must use the four-way verdict vocabulary")
    return next(verdict for verdict in _VERDICT_PRECEDENCE if verdict in statuses)


def recompute_verification_report(
    evidence: Mapping[str, Any],
    *,
    require_verified_correct: bool,
) -> str:
    """Recompute one brief-derived v2 report with the canonical product verifier."""

    if set(evidence) != _MEASURED_EVIDENCE_KEYS:
        raise ValueError("measured evidence is not the complete proof-bound envelope")
    if evidence.get("proof_contract_version") != MEASURED_PROOF_CONTRACT:
        raise ValueError("measured evidence uses an unsupported proof contract")
    if evidence.get("requires_geometry_evidence") is not True:
        raise ValueError("measured evidence does not require frozen geometry")
    if not isinstance(evidence.get("generation_id"), str) or not evidence["generation_id"]:
        raise ValueError("measured evidence omits its source generation")
    if any(
        not isinstance(evidence.get(key), str)
        or len(evidence[key]) != 64
        or any(character not in "0123456789abcdef" for character in evidence[key])
        for key in _SHA256_EVIDENCE_KEYS
    ):
        raise ValueError("measured evidence contains an invalid proof hash")
    brief = evidence.get("brief")
    report_value = evidence.get("verification_report")
    if not isinstance(brief, str) or not brief.strip() or "\x00" in brief:
        raise ValueError("measured evidence omits the exact verification brief")
    if not isinstance(report_value, Mapping):
        raise ValueError("measured evidence omits the full verification report")
    if report_value.get("contract_version") != VERIFICATION_CONTRACT:
        raise ValueError("measured evidence requires lattice.cad-verification/2")

    derive_requirements, parse_report = _verification_contract()
    try:
        required, _structural = derive_requirements(brief)
        recomputed = parse_report(report_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("verification report could not be independently recomputed") from exc

    if canonical_json_bytes(recomputed.to_dict()) != canonical_json_bytes(dict(report_value)):
        raise ValueError("verification report fields contradict the recomputed report")

    required_ids = tuple(item.check_id for item in required)
    advertised_ids = _bounded_unique_ids(
        report_value.get("required_check_ids"), label="required check IDs"
    )
    if not required_ids or advertised_ids != required_ids:
        raise ValueError("verification report does not contain every brief-derived required check")
    if tuple(recomputed.required_feature_ids) != ("whole_artifact",):
        raise ValueError("verification report is not an artifact verification report")

    checks = tuple(recomputed.measured_checks)
    if not checks or len(checks) > MAX_VERIFICATION_CHECKS:
        raise ValueError("verification report measured checks are missing or unbounded")
    checks_by_id = {item.check_id: item for item in checks}
    if len(checks_by_id) != len(checks):
        raise ValueError("verification report contains duplicate measured checks")

    statuses: list[str] = []
    for requirement in required:
        check = checks_by_id.get(requirement.check_id)
        if check is None:
            raise ValueError(
                f"verification report omits required check {requirement.check_id!r}"
            )
        if canonical_json_bytes(dict(check.expected)) != canonical_json_bytes(
            dict(requirement.expected)
        ):
            raise ValueError(
                f"verification report changes brief-derived check {requirement.check_id!r}"
            )
        statuses.append(check.status)

    verdict = aggregate_verdict(statuses)
    if evidence.get("verdict") != verdict:
        raise ValueError("measured evidence verdict contradicts the recomputed report")
    if require_verified_correct and verdict != "verified_correct":
        raise ValueError(f"measured PASS requires verified_correct, got {verdict}")
    if require_verified_correct and not recomputed.success:
        raise ValueError("full verification report does not pass its completion gate")
    return verdict


def verify_measured_pass(
    recipe: RecipeRecord,
    claim: MeasuredPassClaim,
    bundle: MeasuredArtifactBundle,
) -> MeasuredValidationRecord:
    """Verify real bytes and geometry-derived PASS semantics before persistence."""

    for name in ("generation_manifest", "exact_inputs", "facts", "evidence"):
        _bounded_nonempty(name, getattr(bundle, name), MAX_PROOF_JSON_BYTES)
    _bounded_nonempty("script", bundle.script, 256 * 1024)
    _bounded_nonempty("geometry", bundle.geometry, MAX_GEOMETRY_BYTES)

    if claim.recipe_id != recipe.recipe_id:
        raise ValueError("measured proof is bound to another recipe ID")
    if claim.recipe_source_sha256 != recipe.source.sha256:
        raise ValueError("measured proof is bound to an old recipe source")
    if claim.license_sha256 != model_sha256(recipe.license):
        raise ValueError("measured proof is bound to another license decision")
    if claim.provenance_sha256 != model_sha256(recipe.provenance):
        raise ValueError("measured proof is bound to another provenance record")

    exact_hashes = {
        "generation_manifest_sha256": sha256_bytes(bundle.generation_manifest),
        "exact_inputs_sha256": sha256_bytes(bundle.exact_inputs),
        "script_sha256": sha256_bytes(bundle.script),
        "facts_sha256": sha256_bytes(bundle.facts),
        "geometry_sha256": sha256_bytes(bundle.geometry),
        "evidence_sha256": sha256_bytes(bundle.evidence),
    }
    for field, actual in exact_hashes.items():
        if getattr(claim, field) != actual:
            raise ValueError(f"measured proof {field} does not match exact bytes")

    if bundle.script != recipe.source.text.encode("utf-8"):
        raise ValueError("measured script is not the exact immutable recipe source")
    if b"ISO-10303-21;" not in bundle.geometry[:4096]:
        raise ValueError("measured geometry is not a frozen STEP artifact")

    parameters = decode_canonical_json(bundle.exact_inputs)
    validated = recipe.validate_parameters(dict(parameters))
    if canonical_json_bytes(validated) != bundle.exact_inputs:
        raise ValueError("exact inputs omit defaults or are not the resolved parameter set")

    facts = decode_canonical_json(bundle.facts)
    if (
        facts.get("is_valid") is not True
        or isinstance(facts.get("solid_count"), bool)
        or not isinstance(facts.get("solid_count"), int)
        or facts["solid_count"] < 1
        or isinstance(facts.get("volume_mm3"), bool)
        or not isinstance(facts.get("volume_mm3"), (int, float))
        or float(facts["volume_mm3"]) <= 0
        or facts.get("geometry_sha256") != claim.geometry_sha256
    ):
        raise ValueError("facts are not positive, valid, geometry-bound measurements")

    evidence = decode_canonical_json(bundle.evidence)
    required_evidence = {
        "exact_inputs_sha256": claim.exact_inputs_sha256,
        "facts_sha256": claim.facts_sha256,
        "generation_id": claim.source_generation_id,
        "geometry_sha256": claim.geometry_sha256,
        "license_sha256": claim.license_sha256,
        "provenance_sha256": claim.provenance_sha256,
        "recipe_source_sha256": recipe.source.sha256,
        "requires_geometry_evidence": True,
        "script_sha256": claim.script_sha256,
    }
    if any(evidence.get(key) != value for key, value in required_evidence.items()):
        raise ValueError("evidence is not exactly bound to the measured artifact")
    recompute_verification_report(evidence, require_verified_correct=True)

    manifest = decode_canonical_json(bundle.generation_manifest)
    if manifest != _expected_manifest(recipe, claim):
        raise ValueError("source generation manifest omits or changes proof bindings")
    return MeasuredValidationRecord.model_validate(claim.model_dump())


def build_claim(
    *,
    recipe: RecipeRecord,
    validation_id: ValidationId,
    source_generation_id: GenerationId,
    measured_at_utc: str,
    bundle_without_manifest: MeasuredArtifactBundle,
) -> tuple[MeasuredPassClaim, MeasuredArtifactBundle]:
    """Test/local helper that seals an already-produced measured artifact bundle."""

    partial = {
        "validation_id": validation_id,
        "recipe_id": recipe.recipe_id,
        "source_generation_id": source_generation_id,
        "measured_at_utc": measured_at_utc,
        "recipe_source_sha256": recipe.source.sha256,
        "exact_inputs_sha256": sha256_bytes(bundle_without_manifest.exact_inputs),
        "script_sha256": sha256_bytes(bundle_without_manifest.script),
        "facts_sha256": sha256_bytes(bundle_without_manifest.facts),
        "geometry_sha256": sha256_bytes(bundle_without_manifest.geometry),
        "evidence_sha256": sha256_bytes(bundle_without_manifest.evidence),
        "license_sha256": model_sha256(recipe.license),
        "provenance_sha256": model_sha256(recipe.provenance),
    }
    placeholder = MeasuredPassClaim(
        **partial,
        generation_manifest_sha256="0" * 64,
    )
    manifest = canonical_json_bytes(_expected_manifest(recipe, placeholder))
    bundle = MeasuredArtifactBundle(
        generation_manifest=manifest,
        exact_inputs=bundle_without_manifest.exact_inputs,
        script=bundle_without_manifest.script,
        facts=bundle_without_manifest.facts,
        geometry=bundle_without_manifest.geometry,
        evidence=bundle_without_manifest.evidence,
    )
    return (
        MeasuredPassClaim(
            **partial,
            generation_manifest_sha256=sha256_bytes(manifest),
        ),
        bundle,
    )
