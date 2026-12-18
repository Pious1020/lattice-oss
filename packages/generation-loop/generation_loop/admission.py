"""Recipe-record construction and measured survivor admission."""

from __future__ import annotations

import ast
import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from recipe_library import (
    CompatibilitySignature,
    DuplicateRecipe,
    ExpectedOutput,
    LicenseDecision,
    MeasuredArtifactBundle,
    ParameterSpec,
    Provenance,
    RecipeAdmissionGate,
    RecipeFeatureConfig,
    RecipeNotFound,
    RecipeRecord,
    RecipeSource,
    SQLiteRecipeRepository,
    SplitVerifierAttestation,
    make_source,
    verify_measured_pass,
)
from recipe_library.hashing import canonical_json_bytes, sha256_bytes
from recipe_library.proofs import build_claim

from .models import ExtractedParameter, PartBrief


_TOKEN = re.compile(r"[^a-z0-9]+")


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _literal(node: ast.AST) -> float | int | bool | str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (float, int, bool, str)):
        return node.value
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.USub, ast.UAdd))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (float, int))
        and not isinstance(node.operand.value, bool)
    ):
        sign = -1 if isinstance(node.op, ast.USub) else 1
        return sign * node.operand.value
    return None


def extract_parameters(
    source: str, supplied: dict[str, float | int | bool | str]
) -> tuple[ExtractedParameter, ...]:
    """Statically extract data-only ``params`` accesses from validated source."""

    tree = ast.parse(source, mode="exec")
    extracted: dict[str, ExtractedParameter] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "params"
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            key = node.args[0].value
            default = _literal(node.args[1]) if len(node.args) >= 2 else None
            value = supplied.get(key, default)
            if isinstance(value, (float, int, bool, str)):
                extracted[key] = ExtractedParameter(
                    key=key,
                    value=value,
                    required=default is None,
                    default=default,
                )
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "params"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            key = node.slice.value
            value = supplied.get(key)
            if isinstance(value, (float, int, bool, str)):
                extracted[key] = ExtractedParameter(key=key, value=value, required=True)
    return tuple(extracted[key] for key in sorted(extracted))


def _number_bounds(values: tuple[float, ...]) -> tuple[float, float]:
    lower = min(values)
    upper = max(values)
    span = max(abs(lower), abs(upper), 1.0)
    return lower - span * 0.75, upper + span * 3.0


def _parameter_spec(parameter: ExtractedParameter) -> ParameterSpec:
    value = parameter.value
    default = parameter.default
    common: dict[str, Any] = {
        "key": parameter.key,
        "required": parameter.required,
    }
    if not parameter.required:
        common["default"] = default
    if isinstance(value, bool):
        return ParameterSpec(kind="boolean", **common)
    if isinstance(value, int):
        numeric = [value]
        if isinstance(default, int) and not isinstance(default, bool):
            numeric.append(default)
        minimum, maximum = _number_bounds(tuple(float(item) for item in numeric))
        return ParameterSpec(
            kind="integer",
            minimum=math_floor(minimum),
            maximum=math_ceil(maximum),
            unit="mm" if parameter.key.endswith("_mm") else None,
            **common,
        )
    if isinstance(value, float):
        numeric_float = [value]
        if isinstance(default, (float, int)) and not isinstance(default, bool):
            numeric_float.append(float(default))
        minimum, maximum = _number_bounds(tuple(numeric_float))
        return ParameterSpec(
            kind="number",
            minimum=minimum,
            maximum=maximum,
            unit="mm" if parameter.key.endswith("_mm") else None,
            **common,
        )
    choices = tuple(sorted({value, default} - {None}))
    return ParameterSpec(kind="enum", enum_values=choices, **common)


def math_floor(value: float) -> int:
    return int(value // 1)


def math_ceil(value: float) -> int:
    floor = math_floor(value)
    return floor if floor == value else floor + 1


def _canonical_fragment(value: str, *, fallback: str) -> str:
    normalized = _TOKEN.sub("-", value.casefold()).strip("-")
    return normalized[:24].strip("-") or fallback


def build_recipe_record(
    *,
    brief: PartBrief,
    source: str,
    model_id: str,
    parameters: tuple[ExtractedParameter, ...],
    created_at_utc: str,
) -> RecipeRecord:
    recipe_source = make_source(source)
    recipe_id = (
        f"rcp-lattice-generated-{brief.brief_hash[:10]}-{recipe_source.sha256[:10]}"
    )
    model_ref = model_id.replace(";", "_").replace("\n", "_")[:80]
    source_ref = (
        f"lattice-generated;model={model_ref};brief_sha256={brief.brief_hash}"
    )
    features = ("fastener_holes",) if brief.fasteners else ()
    return RecipeRecord(
        recipe_id=recipe_id,
        display_name=brief.title,
        compatibility=CompatibilitySignature(
            part_family=_canonical_fragment(brief.category, fallback="generated_part"),
            interface_kinds=features,
            features=("generated",),
            processes=(_canonical_fragment(brief.process, fallback="unspecified"),),
        ),
        parameters=tuple(_parameter_spec(item) for item in parameters),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=recipe_source,
        license=LicenseDecision(
            license_id="LicenseRef-Lattice-Generated",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-generated-source-policy-and-measured-pass",
            decided_by="generation-loop",
        ),
        provenance=Provenance(
            origin="measured_learning",
            source_ref=source_ref,
            author="lattice-generated",
            created_at_utc=created_at_utc,
        ),
    )


def _verifier_for(source: RecipeSource) -> SplitVerifierAttestation:
    return SplitVerifierAttestation(
        verifier_id="generation-loop-split-verifier",
        verifier_version="v1",
        recipe_source_sha256=source.sha256,
        build_boundary_sha256=sha256_bytes(
            b"cad_runner.run_part_script:untrusted_recipe:v1"
        ),
        measure_boundary_sha256=sha256_bytes(
            b"cad_runner.run_reference_step_facts:import_only:v1"
        ),
        separate_processes=True,
        untrusted_build_containment=True,
        frozen_geometry_hash_verified=True,
        measurement_import_only=True,
        measurement_cannot_import_recipe_source=True,
    )


def admit_survivor(
    *,
    brief: PartBrief,
    source: str,
    model_id: str,
    measured_facts: dict[str, Any],
    step_path: Path,
    gate: RecipeAdmissionGate,
    database_path: Path,
    evidence_dir: Path,
) -> tuple[str, dict[str, Any]]:
    """Seal and persist a measured survivor through the real admission gate."""

    extracted = extract_parameters(source, brief.parameters)
    created_at = _utc_now()
    candidate = build_recipe_record(
        brief=brief,
        source=source,
        model_id=model_id,
        parameters=extracted,
        created_at_utc=created_at,
    )
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with SQLiteRecipeRepository(database_path) as repository:
        already_present = False
        try:
            existing = repository.get(candidate.recipe_id)
        except RecipeNotFound:
            record = candidate
        else:
            if existing.source.sha256 != candidate.source.sha256:
                raise RuntimeError("recipe id collision with different source")
            record = existing
            already_present = existing.admission_status == "admitted"

        decision = gate.evaluate(
            record,
            adapted_source=source,
            feature=RecipeFeatureConfig(enabled=True),
            verifier=_verifier_for(record.source),
        )
        decision_evidence = {
            "admitted": decision.admitted,
            "already_present": already_present,
            "containment_backend": decision.containment_backend,
            "reasons": list(decision.reasons),
            "source_policy_checked": decision.source_policy_checked,
        }
        if not decision.admitted:
            return record.recipe_id, decision_evidence

        resolved_inputs = {item.key: item.value for item in extracted}
        script_bytes = source.encode("utf-8")
        geometry_bytes = step_path.read_bytes()
        geometry_sha256 = hashlib.sha256(geometry_bytes).hexdigest()
        proof_facts = {
            **measured_facts,
            "geometry_sha256": geometry_sha256,
        }
        generation_id = (
            f"gen-lattice-{brief.brief_hash[:12]}-{record.source.sha256[:12]}"
        )
        facts_bytes = canonical_json_bytes(proof_facts)
        evidence_bytes = canonical_json_bytes(
            {
                "facts_sha256": sha256_bytes(facts_bytes),
                "generation_id": generation_id,
                "geometry_sha256": geometry_sha256,
                "recipe_source_sha256": record.source.sha256,
                "requires_geometry_evidence": True,
                "result": "PASS",
                "script_sha256": sha256_bytes(script_bytes),
            }
        )
        unsealed = MeasuredArtifactBundle(
            generation_manifest=b"pending",
            exact_inputs=canonical_json_bytes(resolved_inputs),
            script=script_bytes,
            facts=facts_bytes,
            geometry=geometry_bytes,
            evidence=evidence_bytes,
        )
        claim, bundle = build_claim(
            recipe=record,
            validation_id=f"val-lattice-{brief.brief_hash[:12]}-{record.source.sha256[:12]}",
            source_generation_id=generation_id,
            measured_at_utc=created_at,
            bundle_without_manifest=unsealed,
        )
        verify_measured_pass(record, claim, bundle)
        evidence_dir.mkdir(parents=True, exist_ok=False)
        retained_payloads = {
            "exact-inputs.json": bundle.exact_inputs,
            "generation-manifest.json": bundle.generation_manifest,
            "proof-evidence.json": bundle.evidence,
            "proof-facts.json": bundle.facts,
            # This is the exact record against which the measured proof was
            # sealed.  A newly learned recipe is still quarantined here; the
            # repository transitions it only after verifying the proof.
            "proof-recipe-record.json": canonical_json_bytes(record.model_dump(mode="json")),
            "recipe.py": bundle.script,
        }
        for name, payload in retained_payloads.items():
            (evidence_dir / name).write_bytes(payload)
        if already_present:
            (evidence_dir / "recipe-record.json").write_bytes(
                canonical_json_bytes(record.model_dump(mode="json"))
            )
            decision_evidence.update(
                {
                    "recipe_id": record.recipe_id,
                    "retained_proof_dir": str(evidence_dir),
                    "validation_id": claim.validation_id,
                }
            )
            return record.recipe_id, decision_evidence
        try:
            repository.put_quarantined(record)
        except DuplicateRecipe:
            pass
        admitted = repository.persist_measured_pass(
            record.recipe_id,
            decision=decision,
            claim=claim,
            bundle=bundle,
        )
        (evidence_dir / "recipe-record.json").write_bytes(
            canonical_json_bytes(admitted.model_dump(mode="json"))
        )
        decision_evidence.update(
            {
                "recipe_id": admitted.recipe_id,
                "retained_proof_dir": str(evidence_dir),
                "validation_id": claim.validation_id,
            }
        )
        return admitted.recipe_id, decision_evidence
