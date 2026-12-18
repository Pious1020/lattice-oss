"""Fail-closed recipe admission checks; this module never executes recipe code."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from cad_runner.containment import ContainmentCapabilities, detect_capabilities
from cad_runner.source_policy import SourcePolicyError, validate_source

from .schema import CanonicalToken, FrozenModel, RecipeRecord, Sha256


class RecipeFeatureConfig(FrozenModel):
    # No environment-variable shortcut: callers must enable the feature explicitly.
    enabled: bool = False


class SplitVerifierAttestation(FrozenModel):
    verifier_id: CanonicalToken
    verifier_version: CanonicalToken
    recipe_source_sha256: Sha256
    build_boundary_sha256: Sha256
    measure_boundary_sha256: Sha256
    separate_processes: bool
    untrusted_build_containment: bool
    frozen_geometry_hash_verified: bool
    measurement_import_only: bool
    measurement_cannot_import_recipe_source: bool


@dataclass(frozen=True)
class AdmissionDecision:
    admitted: bool
    reasons: tuple[str, ...]
    containment_backend: str
    source_policy_checked: bool = True


class RecipeAdmissionGate:
    """Check future eligibility without invoking ``run_part_script`` or any CAD code."""

    def __init__(
        self,
        *,
        capability_detector: Callable[[], ContainmentCapabilities] = detect_capabilities,
    ) -> None:
        self._capability_detector = capability_detector

    def evaluate(
        self,
        recipe: RecipeRecord,
        *,
        adapted_source: str | None = None,
        feature: RecipeFeatureConfig | None = None,
        verifier: SplitVerifierAttestation | None = None,
    ) -> AdmissionDecision:
        reasons: list[str] = []

        # Always parse first, including disabled, unlicensed, and quarantined records.
        try:
            validate_source(recipe.source.text, policy="untrusted_recipe")
        except SourcePolicyError as exc:
            reasons.append(f"source_policy_{exc.code}")

        # Adaptation changes the exact program that crosses the compiler
        # boundary. Callers that adapt a recipe must supply that output here;
        # eligibility is denied if the generated program is outside policy.
        if adapted_source is not None:
            try:
                validate_source(adapted_source, policy="untrusted_recipe")
            except SourcePolicyError as exc:
                reasons.append(f"adapted_source_policy_{exc.code}")

        if recipe.license.approval_status == "pending":
            reasons.append("license_pending")
        elif recipe.license.approval_status == "rejected":
            reasons.append("license_rejected")
        if recipe.license.redistribution != "allowed":
            reasons.append("redistribution_not_approved")

        config = feature or RecipeFeatureConfig()
        if not config.enabled:
            reasons.append("feature_disabled")

        capabilities = self._capability_detector()
        if not capabilities.strong_untrusted:
            reasons.append("strong_untrusted_containment_unavailable")

        if verifier is None:
            reasons.append("split_verifier_missing")
        else:
            if verifier.recipe_source_sha256 != recipe.source.sha256:
                reasons.append("split_verifier_source_mismatch")
            if verifier.build_boundary_sha256 == verifier.measure_boundary_sha256:
                reasons.append("split_verifier_boundary_reuse")
            if not (
                verifier.separate_processes
                and verifier.untrusted_build_containment
                and verifier.frozen_geometry_hash_verified
                and verifier.measurement_import_only
                and verifier.measurement_cannot_import_recipe_source
            ):
                reasons.append("split_verifier_contract_unproven")

        stable_reasons = tuple(sorted(set(reasons)))
        return AdmissionDecision(
            admitted=not stable_reasons,
            reasons=stable_reasons,
            containment_backend=capabilities.backend,
        )
