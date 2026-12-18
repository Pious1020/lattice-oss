#!/usr/bin/env python
"""Measure generated-CAD success rates across a fixed single-part brief suite.

Each sample invokes ``make_part.py`` as a separate process, preserving the CLI's
five-attempt verification loop. A sample passes only when that process exits 0.
Explicit infrastructure and transport failures are ``not_attempted`` and excluded
from every probability denominator; publication-evidence blockers remain product
failures but are excluded from the geometry-only denominator.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import importlib
import json
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_TIMEOUT_SECONDS = 2_700
_MAX_ATTEMPTS = 5
_ATTEMPT_FAILURE = re.compile(r"^\s*attempt\s+(\d+)/(\d+)\s+failed\b", re.MULTILINE)
_FAILURE_AFTER = re.compile(r"\bFAILED after\s+(\d+)\s+attempts\b", re.IGNORECASE)

# These patterns intentionally match only words emitted by make_part.py and its
# underlying generated-CAD executor.  ``evidence`` records the matching output
# text alongside every classification in the JSON result.
_FAILURE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "containment-hardlink-preflight",
        (
            "hardlink preflight failed",
            "untrusted hardlink preflight",
            "refusing hardlinked",
            "refusing a hardlinked",
        ),
    ),
    (
        "containment-unavailable",
        (
            "containmentunavailable",
            "containment_error",
            "containment unavailable",
            "strong containment is unavailable",
        ),
    ),
    (
        "provider-transport",
        (
            "zaiboundedtransporterror",
            "cerebrasboundedtransporterror",
            "zainetworkerror",
            "cerebrasnetworkerror",
            "connectionerror:",
            "zaihttperror: http 500",
            "zaihttperror: http 502",
            "zaihttperror: http 503",
            "zaihttperror: http 504",
            "cerebrashttperror: http 500",
            "cerebrashttperror: http 502",
            "cerebrashttperror: http 503",
            "cerebrashttperror: http 504",
            "connection reset by peer",
            "temporary failure in name resolution",
        ),
    ),
    (
        "publication-evidence-unavailable",
        (
            "not_attempted: material:",
            "not_verifiable: material:",
            "not_attempted: treatment:",
            "not_verifiable: treatment:",
            "publication candidate attempts to credit not-verifiable requirements",
        ),
    ),
    (
        "benchmark-process-start",
        ("benchmark failed to start make_part.py:",),
    ),
    (
        "recipe-selection-not-attempted",
        ("recipe selection is not_attempted:",),
    ),
    (
        "planning-capability-limit",
        ("planning reached a truthful capability limit:",),
    ),
    ("workspace-integrity", ("workspace contains an unindexed path:",)),
    (
        "vision-provider-protocol",
        ("zairesponsecontenterror",),
    ),
    (
        "vision",
        ("did not pass visual verification:", "visionresponsecontracterror"),
    ),
    ("provider-rate-limit", ("http 429", "ratelimiterror")),
    ("timeout", ("timeout", "timed out", "deadline elapsed", "wall-clock deadline")),
    (
        "token-limit",
        ("token limit", "max tokens", "completion truncated", "stopped on its token"),
    ),
    (
        "protocol-intent",
        (
            "patchbundle",
            "authoringprotocolerror",
            "output schema",
            "protocol_error",
            "protocol error",
            "intent must be",
            "strict patchbundle",
        ),
    ),
    (
        "watertight",
        ("stl watertight verification failed:", "non-manifold stl", "nonmanifold stl"),
    ),
    (
        "bbox-envelope",
        (
            "overall-envelope",
            "overall envelope",
            "bounding box",
            "bbox_size_",
            "measured overall extent",
            "axis measured",
        ),
    ),
    (
        "vision",
        (
            "vision verification",
            "canonical views",
            "not visibly",
            "feature_inspections",
            "feature ",
            "rendered + inspected",
        ),
    ),
    (
        "cadquery-exec",
        (
            "driver reported an error",
            "exec_error",
            "captured exception from generated source",
        ),
    ),
)

# These classes mean the part was never evaluated. They are excluded from every
# success-probability denominator. Any unclassified or ambiguous non-zero exit
# remains a scored failure so this allowlist cannot hide geometry defects.
_NOT_ATTEMPTED_FAILURE_CLASSES = frozenset(
    {
        "benchmark-process-start",
        "containment-hardlink-preflight",
        "containment-unavailable",
        "provider-rate-limit",
        "provider-transport",
        "vision-provider-protocol",
    }
)

# Brief revision 2 corrects three v1 envelopes that were geometrically
# impossible under their own stated dimensions.  Keep the old wording and the
# arithmetic here and in every report so a future benchmark cannot silently
# regress to an unsatisfiable contract.
BRIEF_REVISION = 2
BRIEF_CORRECTIONS: dict[str, dict[str, str]] = {
    "connecting-rod": {
        "old_brief": "overall 170 x 48 x 22 mm",
        "reason": "145 mm centres + 31 mm big-end outer radius + 17 mm small-end outer radius = 193 mm; 170 mm was impossible.",
        "arithmetic": "145 + 31 + 17 = 193 mm; selected generator geometry is 193 x 62 x 22 mm.",
    },
    "crankshaft-throw": {
        "old_brief": "overall 150 x 100 x 70 mm",
        "reason": "Two 18 mm main journals, one 18 mm rod journal, and two 12 mm counterweight/web sections total 78 mm axially; 70 mm was impossible.",
        "arithmetic": "18 + 12 + 18 + 12 + 18 = 78 mm; selected generator geometry is 150 x 90 x 78 mm.",
    },
    "camshaft-lobe": {
        "old_brief": "overall 46 x 46 x 24 mm",
        "reason": "An asymmetric one-lobe profile with the stated timing has a non-square axis-aligned envelope; 46 x 46 incorrectly treated its peak diameter as both AABB axes.",
        "arithmetic": "measured profile bounds: x = -23 to 15 (38 mm), y = -17.430 to 19.016 (36.446 mm), z = 24 mm.",
    },
}

# Values are the fixed benchmark instantiations.  Recipe selection itself is
# dynamic: a brief is covered only when a matching module and parameterizer are
# discoverable under recipe_library.recipes.
RECIPE_PARAMETERS: dict[str, dict[str, float | int]] = {
    "piston": {
        "crown_thickness_mm": 8.0,
        "dome_height_mm": 8.0,
        "outer_diameter_mm": 86.0,
        "overall_height_mm": 70.0,
        "ring_groove_count": 3,
        "ring_groove_depth_mm": 2.0,
        "ring_groove_spacing_mm": 2.0,
        "ring_groove_width_mm": 2.0,
        "skirt_wall_thickness_mm": 5.0,
        "wrist_pin_axis_height_mm": 25.0,
        "wrist_pin_bore_diameter_mm": 22.0,
    },
    "connecting-rod": {
        "big_end_bore_diameter_mm": 48.0,
        "big_end_outer_diameter_mm": 62.0,
        "centre_to_centre_mm": 145.0,
        "edge_flange_width_mm": 3.0,
        "end_thickness_mm": 22.0,
        "minimum_boss_wall_mm": 4.0,
        "minimum_web_thickness_mm": 4.0,
        "shank_big_end_width_mm": 30.0,
        "shank_small_end_width_mm": 20.0,
        "small_end_bore_diameter_mm": 22.0,
        "small_end_outer_diameter_mm": 34.0,
        "web_thickness_mm": 8.0,
    },
    "crankshaft-throw": {
        "counterweight_diameter_mm": 90.0,
        "counterweight_offset_mm": 38.0,
        "main_journal_diameter_mm": 52.0,
        "main_journal_length_mm": 18.0,
        "minimum_web_radial_wall_mm": 6.0,
        "rod_journal_diameter_mm": 46.0,
        "rod_journal_length_mm": 18.0,
        "throw_offset_mm": 38.0,
        "web_thickness_mm": 12.0,
    },
    "camshaft-lobe": {
        "base_circle_diameter_mm": 30.0,
        "valve_lift_mm": 8.0,
        "lobe_width_mm": 24.0,
        "shaft_bore_diameter_mm": 20.0,
        "opening_flank_angle_deg": 100.0,
        "closing_flank_angle_deg": 130.0,
        "nose_dwell_angle_deg": 30.0,
    },
    "bearing-cap": {
        "bearing_bore_diameter_mm": 52.0,
        "bolt_center_distance_mm": 86.0,
        "bolt_hole_diameter_mm": 12.0,
        "bolt_row_offset_mm": 35.0,
        "cap_length_mm": 110.0,
        "cap_thickness_mm": 18.0,
        "cap_width_mm": 70.0,
        "minimum_wall_mm": 4.0,
        "outer_corner_radius_mm": 8.0,
    },
    "bracket": {
        "bracket_width_mm": 80.0,
        "horizontal_leg_length_mm": 60.0,
        "inside_fillet_radius_mm": 8.0,
        "minimum_edge_wall_mm": 4.0,
        "mounting_hole_diameter_mm": 10.0,
        "hole_spacing_mm": 40.0,
        "plate_thickness_mm": 8.0,
        "vertical_leg_height_mm": 80.0,
    },
    "spur-gear": {
        "tooth_count": 32,
        "module_mm": 2.0,
        "pressure_angle_deg": 20.0,
        "face_width_mm": 20.0,
        "bore_diameter_mm": 20.0,
        "keyway_width_mm": 6.0,
        "keyway_depth_mm": 3.0,
    },
}


BRIEFS: tuple[tuple[str, str], ...] = (
    (
        "piston",
        "a piston for an internal combustion engine: 86 mm bore diameter, 3 ring "
        "grooves, a 22 mm wrist pin bore through the skirt, domed crown, machined "
        "from forged aluminium, overall 86 x 86 x 70 mm",
    ),
    (
        "connecting-rod",
        "a connecting rod for an internal combustion engine: 22 mm small-end pin "
        "bore, 48 mm big-end crank bore, 145 mm center-to-center length, I-beam "
        "shank, machined from forged steel, overall 193 x 62 x 22 mm",
    ),
    (
        "crankshaft-throw",
        "a single crankshaft throw: 52 mm main journal diameter, 46 mm rod journal "
        "diameter offset 38 mm from the main axis, 18 mm wide journals and 12 mm "
        "thick counterweights, machined from forged steel, overall 150 x 90 x 78 mm",
    ),
    (
        "camshaft-lobe",
        "a camshaft lobe: 30 mm base-circle diameter, 8 mm valve lift, 24 mm lobe "
        "width, 20 mm shaft bore, asymmetric opening and closing flanks, CNC machined "
        "from hardened steel, overall 38 x 36.446 x 24 mm",
    ),
    (
        "spur-gear",
        "a spur gear: 32 teeth, module 2 mm, 20 degree pressure angle, 20 mm face "
        "width, 20 mm keyed bore, machined from steel billet, overall 68 x 68 x 20 mm",
    ),
    (
        "bearing-cap",
        "a split main bearing cap: 52 mm semicircular bearing bore, two 12 mm bolt "
        "holes on 86 mm centers, 18 mm cap thickness, filleted outer corners, CNC "
        "machined from cast iron, overall 110 x 70 x 18 mm",
    ),
    (
        "bracket",
        "an L-shaped mounting bracket: 80 mm vertical leg, 60 mm horizontal leg, "
        "8 mm plate thickness, two 10 mm mounting holes in each leg, 8 mm inside "
        "fillet, laser-cut and bent from steel sheet, overall 80 x 60 x 80 mm",
    ),
    (
        "flanged-housing",
        "a flanged cylindrical bearing housing: 62 mm through bore, 100 mm outside "
        "flange diameter, 70 mm body diameter, four 10 mm flange bolt holes on an "
        "85 mm bolt circle, CNC machined from aluminium billet, overall 100 x 100 x 55 mm",
    ),
    (
        "impeller",
        "a closed centrifugal pump impeller: 80 mm outside diameter, 20 mm hub bore, "
        "six backward-swept blades between front and back shrouds, 18 mm axial width, "
        "CNC machined from stainless steel billet, overall 80 x 80 x 18 mm",
    ),
    (
        "intake-manifold-runner",
        "an intake manifold runner: 42 mm circular inlet, 34 mm circular outlet, "
        "smooth 70 degree bend, 3 mm wall thickness, flange pads at both ends, CNC "
        "machined from aluminium billet, overall 180 x 100 x 75 mm",
    ),
    (
        "poppet-valve",
        "an engine poppet valve: 34 mm valve head diameter, 7 mm stem diameter, "
        "105 mm stem length, 45 degree seating face, 3 keeper grooves at the stem "
        "end, CNC machined from stainless steel, overall 34 x 34 x 135 mm",
    ),
    (
        "stepped-shaft",
        "a stepped drive shaft: 25 mm diameter by 45 mm long left journal, 35 mm "
        "diameter by 70 mm long center section, 20 mm diameter by 35 mm long right "
        "journal, 6 mm keyway in the center section, turned and milled from alloy "
        "steel bar, overall 150 x 35 x 35 mm",
    ),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _brief_map() -> dict[str, str]:
    return dict(BRIEFS)


def _selected_briefs(values: Sequence[str] | None) -> tuple[tuple[str, str], ...]:
    if not values:
        return BRIEFS
    requested = [item.strip() for value in values for item in value.split(",") if item.strip()]
    available = _brief_map()
    unknown = sorted(set(requested) - set(available))
    if unknown:
        raise ValueError(
            "unknown brief ID(s): " + ", ".join(unknown) + "; choices: " + ", ".join(available)
        )
    requested_set = set(requested)
    return tuple((brief_id, brief) for brief_id, brief in BRIEFS if brief_id in requested_set)


def _attempts_used(output: str, exit_code: int) -> int:
    failed_attempts = [int(match.group(1)) for match in _ATTEMPT_FAILURE.finditer(output)]
    exhausted = _FAILURE_AFTER.search(output)
    if exhausted is not None:
        return int(exhausted.group(1))
    if exit_code == 0:
        return min(_MAX_ATTEMPTS, (max(failed_attempts) if failed_attempts else 0) + 1)
    return max(failed_attempts, default=0)


def _classify_failure(terminal_output: str) -> tuple[str, list[str]]:
    """Classify terminal failure evidence, never positive or retry output."""

    normalized = terminal_output.casefold()
    for failure_class, patterns in _FAILURE_PATTERNS:
        evidence = [pattern for pattern in patterns if pattern in normalized]
        if evidence:
            return failure_class, evidence
    return "other", []


def _classified_outcome(
    *,
    exit_code: int | None,
    failure_class: str | None,
) -> tuple[bool | None, str]:
    """Return pass/fail/not-attempted without laundering ambiguous exits.

    Only the explicit infrastructure and transport allowlist is excluded.
    Unknown non-zero exits and publication-gate blockers remain scored failures.
    """

    if exit_code == 0:
        return True, "pass"
    if failure_class in _NOT_ATTEMPTED_FAILURE_CLASSES:
        return None, "not_attempted"
    return False, "fail"


def _terminal_failure_output(stdout: str, stderr: str) -> str:
    """Return only stderr or the final FAILED block, excluding successful banners."""

    if stderr.strip():
        return stderr
    matches = list(_FAILURE_AFTER.finditer(stdout))
    if matches:
        return stdout[matches[-1].start() :]
    return stdout.rsplit("\n", 1)[-1]


def _classify_recipe_report(report: dict[str, Any]) -> tuple[str, list[str]]:
    """Classify structured verifier failures without matching incidental JSON text."""

    missing = report.get("missing_or_failed")
    if not isinstance(missing, list):
        return "other", []
    failures = [item for item in missing if isinstance(item, str)]
    if any(item.startswith("check:overall_envelope:fail") for item in failures):
        return "bbox-envelope", ["check:overall_envelope:fail"]
    feature_failures = [item for item in failures if item.startswith("feature:")]
    publication_evidence_terms = (
        "billet",
        "forged",
        "machined",
        "material",
        "process",
        "temper",
        "treatment",
    )
    publication_failures = [
        item
        for item in feature_failures
        if any(term in item.casefold() for term in publication_evidence_terms)
    ]
    if publication_failures:
        return "publication-evidence-unavailable", publication_failures
    if feature_failures:
        return "vision", feature_failures
    return "other", failures


def _attempt_failure_classes(stdout: str) -> dict[str, int]:
    """Keep retry observations separate from the terminal outcome histogram."""

    counts: Counter[str] = Counter()
    for line in stdout.splitlines():
        if _ATTEMPT_FAILURE.match(line):
            failure_class, _evidence = _classify_failure(line)
            counts[failure_class] += 1
    return dict(sorted(counts.items()))


def _run_one(
    brief_id: str,
    brief: str,
    run: int,
    *,
    repo_root: Path,
    artifacts_root: Path,
) -> dict[str, Any]:
    output_dir = artifacts_root / brief_id / f"run-{run:03d}"
    command = [
        sys.executable,
        str(repo_root / "make_part.py"),
        "--timeout",
        str(_TIMEOUT_SECONDS),
        "--out",
        str(output_dir),
        brief,
    ]
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=repo_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        exit_code = completed.returncode
        stdout = completed.stdout
        stderr = completed.stderr
    except OSError as exc:
        exit_code = None
        stdout = ""
        stderr = f"benchmark failed to start make_part.py: {type(exc).__name__}: {exc}\n"
    duration = time.monotonic() - started
    output = stdout + stderr
    failure_class: str | None
    evidence: list[str]
    terminal_output = ""
    if exit_code == 0:
        failure_class = None
        evidence = []
    else:
        terminal_output = _terminal_failure_output(stdout, stderr)
        failure_class, evidence = _classify_failure(terminal_output)
    passed, outcome = _classified_outcome(
        exit_code=exit_code,
        failure_class=failure_class,
    )
    return {
        "brief_id": brief_id,
        "brief": brief,
        "run": run,
        "command": command,
        "output_dir": str(output_dir),
        "exit_code": exit_code,
        "passed": passed,
        "attempts_used": _attempts_used(output, exit_code if exit_code is not None else 1),
        "failure_class": failure_class,
        "failure_class_evidence": evidence,
        "terminal_failure_output": terminal_output,
        "attempt_failure_classes": _attempt_failure_classes(stdout),
        "outcome": outcome,
        "duration_seconds": round(duration, 3),
        "stdout": stdout,
        "stderr": stderr,
    }


def _discover_recipe(brief_id: str) -> tuple[str, Any] | None:
    """Discover a parameterizer from the recipe package; never maintain a module list."""

    if brief_id not in RECIPE_PARAMETERS:
        return None
    package = importlib.import_module("recipe_library.recipes")
    recipes_root = Path(package.__file__).resolve().parent
    target = brief_id.replace("-", "_")
    modules = {path.stem for path in recipes_root.glob("*.py") if path.stem != "__init__"}
    if target not in modules:
        return None
    module = importlib.import_module(f"recipe_library.recipes.{target}")
    parameterize = getattr(module, f"parameterize_{target}", None)
    if not callable(parameterize):
        return None
    return target, parameterize


def _file_binding(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _run_recipe_one(
    brief_id: str,
    brief: str,
    run: int,
    *,
    repo_root: Path,
    artifacts_root: Path,
    no_vision: bool = False,
) -> dict[str, Any]:
    """Run a recipe through full or explicitly deterministic-only verification."""

    output_dir = artifacts_root / brief_id / f"run-{run:03d}"
    output_dir.mkdir(parents=True, exist_ok=True)
    discovered = _discover_recipe(brief_id)
    if discovered is None:
        return {
            "brief_id": brief_id,
            "brief": brief,
            "run": run,
            "command": [],
            "output_dir": str(output_dir),
            "exit_code": None,
            "passed": None,
            "attempts_used": 0,
            "failure_class": "no_generator",
            "failure_class_evidence": [],
            "terminal_failure_output": "",
            "attempt_failure_classes": {},
            "outcome": "no_generator",
            "duration_seconds": 0.0,
            "stdout": "",
            "stderr": "",
        }

    recipe_name, parameterize = discovered
    started = time.monotonic()
    try:
        from cad_runner import run_generated_part_source, verify_generated_step_artifact
        from agent_orchestrator.cad_verification import (
            CADVerificationLoop,
            _evaluate_check,
            _safe_measurement_result,
        )
        from agent_orchestrator.generated_cad import (
            _requested_visual_feature_ids,
            derive_generated_verification_requirements,
        )
        from agent_orchestrator.construction_replay import (
            construction_record_bytes,
            create_construction_record,
        )
        from agent_orchestrator.verification_adapters import (
            ARTIFACT_VERIFICATION_CONTRACT_VERSION,
            ArtifactMeasurementRunner,
            ArtifactViewportCapture,
            build_vision_inspector,
        )

        recipe = parameterize(RECIPE_PARAMETERS[brief_id])
        raw_dir = output_dir / "contained-run"
        raw_dir.mkdir()
        result = run_generated_part_source(
            recipe.source,
            recipe.runner_parameters(),
            raw_dir,
            name="recipe-part",
            timeout_s=120,
        )
        raw_exports = result.facts.get("exports", {}) if result.ok else {}
        raw_step = raw_exports.get("step") if isinstance(raw_exports, dict) else None
        if not result.ok or not isinstance(raw_step, str):
            raise RuntimeError(
                f"contained recipe execution failed: {result.status}/{result.error_type}: {result.error}"
            )
        step_path = Path(raw_step)
        step_sha256, step_size = _file_binding(step_path)
        canonical_stl_path = output_dir / "verified-step-derived.stl"
        verification = verify_generated_step_artifact(
            step_path,
            expected_sha256=step_sha256,
            expected_size_bytes=step_size,
            canonical_stl_path=canonical_stl_path,
            timeout_s=60,
        )
        if not verification.ok:
            raise RuntimeError(
                "STEP canonicalization failed: "
                f"{verification.status}/{verification.error_type}: {verification.error}"
            )
        stl_sha256, stl_size = _file_binding(canonical_stl_path)
        record = create_construction_record(
            source=recipe.source,
            parameters=recipe.runner_parameters(),
            artifact_sha256=step_sha256,
            artifact_size_bytes=step_size,
        )
        record_path = output_dir / "construction-record.json"
        record_path.write_bytes(construction_record_bytes(record))
        record_sha256, _record_size = _file_binding(record_path)
        required_checks, structural_checks = derive_generated_verification_requirements(brief)
        all_checks = (*required_checks, *structural_checks)
        model = {
            "construction_record_path": str(record_path),
            "construction_record_sha256": record_sha256,
            "construction_witness_path": None,
            "construction_witness_sha256": None,
            "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
            "original_brief": brief,
            "step_path": str(step_path),
            "step_sha256": step_sha256,
            "step_size_bytes": step_size,
            "stl_path": str(canonical_stl_path),
            "stl_sha256": stl_sha256,
            "stl_size_bytes": stl_size,
            "verification_checks": [
                {
                    "check_id": item.check_id,
                    "expected": dict(item.expected),
                    "kind": item.kind,
                    "parameters": {},
                }
                for item in all_checks
            ],
        }
        measurements = ArtifactMeasurementRunner()
        if no_vision:
            measured = [
                _evaluate_check(
                    requirement, _safe_measurement_result(measurements, model, requirement.check_id)
                )
                for requirement in all_checks
            ]
            passed = all(check.passed for check in measured)
            checks = [check.to_dict() for check in measured]
            report_payload = {
                "verification_mode": "deterministic_no_vision",
                "visual_confirmation": "not_run",
                "measured_checks": checks,
                "missing_or_failed": [
                    f"check:{check.check_id}:{check.status}"
                    for check in measured
                    if not check.passed
                ],
            }
        else:
            loop = CADVerificationLoop(
                capture=ArtifactViewportCapture(),
                inspector=build_vision_inspector(),
                measurements=measurements,
                max_iterations=1,
            )
            report = loop.run(
                brief=brief,
                model=model,
                required_feature_ids=_requested_visual_feature_ids(brief),
                required_checks=required_checks,
                structural_checks=structural_checks,
            )
            passed = report.success
            checks = [item.to_dict() for item in report.measured_checks]
            report_payload = report.to_dict()
        output = json.dumps(report_payload, sort_keys=True)
        failure_class, evidence = (None, []) if passed else _classify_recipe_report(report_payload)
        exit_code = 0 if passed else 1
        measured_passed, outcome = _classified_outcome(
            exit_code=exit_code,
            failure_class=failure_class,
        )
        return {
            "brief_id": brief_id,
            "brief": brief,
            "run": run,
            "command": ["discovered-recipe", recipe_name],
            "output_dir": str(output_dir),
            "exit_code": exit_code,
            "passed": measured_passed,
            "attempts_used": 1,
            "failure_class": failure_class,
            "failure_class_evidence": evidence,
            "terminal_failure_output": output if not passed else "",
            "attempt_failure_classes": {},
            "outcome": outcome,
            "duration_seconds": round(time.monotonic() - started, 3),
            "recipe_module": recipe_name,
            "verification_checks": checks,
            "stdout": "",
            "stderr": "",
        }
    except Exception as exc:
        terminal = f"recipe verification failed: {type(exc).__name__}: {exc}"
        failure_class, evidence = _classify_failure(terminal)
        measured_passed, outcome = _classified_outcome(
            exit_code=1,
            failure_class=failure_class,
        )
        return {
            "brief_id": brief_id,
            "brief": brief,
            "run": run,
            "command": ["discovered-recipe", recipe_name],
            "output_dir": str(output_dir),
            "exit_code": 1,
            "passed": measured_passed,
            "attempts_used": 1,
            "failure_class": failure_class,
            "failure_class_evidence": evidence,
            "terminal_failure_output": terminal,
            "attempt_failure_classes": {},
            "outcome": outcome,
            "duration_seconds": round(time.monotonic() - started, 3),
            "recipe_module": recipe_name,
            "stdout": "",
            "stderr": terminal + "\n",
        }


def _run_recipe_production_one(
    brief_id: str,
    brief: str,
    run: int,
    *,
    repo_root: Path,
    artifacts_root: Path,
) -> dict[str, Any]:
    """Run recipe selection through the complete production publication chain.

    Unlike the retained ``_run_recipe_one`` artifact-level diagnostic, this
    calls ``GeneratedCadExecutor.execute`` (and hence ``_execute_locked``),
    including recipe selection, candidate preparation, replay/freeze,
    verification, and the final PublicationGate.
    """

    output_dir = artifacts_root / brief_id / f"run-{run:03d}"
    output_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        from engineering_workspaces.artifacts import ContentAddressedArtifactStore
        from model_router.router import Ledger, Router
        from make_part import build_executor
        from agent_orchestrator.generated_cad import GeneratedCadExecutionError, GeneratedCadRequest
        from recipe_library.selection import discovered_recipe_records

        work = output_dir / "production-work"
        store = ContentAddressedArtifactStore(work / "artifacts")
        router = Router(ledger=Ledger(path=work / "ledger.json"))
        executor = build_executor(work, artifact_store=store, router=router, vision=True)
        request = GeneratedCadRequest.from_text(brief)
        result = executor.execute(
            request.to_payload(),
            generation=f"benchmark-{brief_id}-{run}",
            execution_id=f"benchmark-{brief_id}-{run}",
            deadline=time.monotonic() + _TIMEOUT_SECONDS,
        )
        provenance = result["output"]["execution_provenance"]
        published_source_sha = str(provenance["source_sha256"])
        recipe_sources = {
            hashlib.sha256(record.source.text.encode("utf-8")).hexdigest(): record.recipe_id
            for record in discovered_recipe_records()
        }
        matched_recipe_id = recipe_sources.get(published_source_sha)
        passed = matched_recipe_id is not None
        failure_class = None if passed else "raw-authoring-fallback"
        return {
            "brief_id": brief_id,
            "brief": brief,
            "run": run,
            "command": ["production-executor", "GeneratedCadExecutor.execute"],
            "output_dir": str(output_dir),
            "exit_code": 0 if passed else 1,
            "passed": passed,
            "attempts_used": 1,
            "failure_class": failure_class,
            "failure_class_evidence": (
                [] if passed else ["published source does not match a recipe source"]
            ),
            "terminal_failure_output": "",
            "attempt_failure_classes": {},
            "outcome": "pass" if passed else "fail",
            "duration_seconds": round(time.monotonic() - started, 3),
            "publication_status": result["output"].get("status"),
            "published_source_sha256": published_source_sha,
            "selected_recipe_source_sha256": published_source_sha if passed else None,
            "published_source_matches_selected_recipe": passed,
            "matched_recipe_id": matched_recipe_id,
            "stdout": "",
            "stderr": "",
        }
    except GeneratedCadExecutionError as exc:
        terminal = str(exc)
        failure_class, evidence = _classify_failure(terminal)
        measured_passed, outcome = _classified_outcome(
            exit_code=1,
            failure_class=failure_class,
        )
        return {
            "brief_id": brief_id,
            "brief": brief,
            "run": run,
            "command": ["production-executor", "GeneratedCadExecutor.execute"],
            "output_dir": str(output_dir),
            "exit_code": 1,
            "passed": measured_passed,
            "attempts_used": 1,
            "failure_class": failure_class,
            "failure_class_evidence": evidence,
            "terminal_failure_output": terminal,
            "attempt_failure_classes": {},
            "outcome": outcome,
            "duration_seconds": round(time.monotonic() - started, 3),
            "publication_status": "failed_before_publication",
            "published_source_sha256": None,
            "selected_recipe_source_sha256": None,
            "published_source_matches_selected_recipe": None,
            "matched_recipe_id": None,
            "stdout": "",
            "stderr": terminal + "\n",
        }


def _summary(results: Iterable[dict[str, Any]]) -> dict[str, Any]:
    by_brief: dict[str, list[dict[str, Any]]] = {brief_id: [] for brief_id, _ in BRIEFS}
    for result in results:
        by_brief[result["brief_id"]].append(result)

    per_brief: list[dict[str, Any]] = []
    all_results: list[dict[str, Any]] = []
    for brief_id, _brief in BRIEFS:
        items = by_brief[brief_id]
        if not items:
            continue
        scored = [item for item in items if item.get("outcome") in {"pass", "fail"}]
        not_attempted = [item for item in items if item.get("outcome") == "not_attempted"]
        no_generator = [item for item in items if item.get("outcome") == "no_generator"]
        successes = sum(item.get("outcome") == "pass" for item in scored)
        failures = sum(item.get("outcome") == "fail" for item in scored)
        per_brief.append(
            {
                "brief_id": brief_id,
                "scheduled_runs": len(items),
                "runs": len(scored),
                "successes": successes,
                "failures": failures,
                "not_attempted": len(not_attempted),
                "no_generator": len(no_generator),
                "p": successes / len(scored) if scored else None,
                "failure_classes": dict(
                    sorted(
                        Counter(
                            item.get("failure_class") or "other"
                            for item in scored
                            if item.get("outcome") == "fail"
                        ).items()
                    )
                ),
                "excluded_classes": dict(
                    sorted(
                        Counter(
                            item.get("failure_class") or "unclassified-not-attempted"
                            for item in not_attempted
                        ).items()
                    )
                ),
            }
        )
        all_results.extend(items)

    scored_results = [item for item in all_results if item.get("outcome") in {"pass", "fail"}]
    not_attempted_results = [item for item in all_results if item.get("outcome") == "not_attempted"]
    no_generator_results = [item for item in all_results if item.get("outcome") == "no_generator"]
    successes = sum(item.get("outcome") == "pass" for item in scored_results)
    failures = sum(item.get("outcome") == "fail" for item in scored_results)
    failure_classes = Counter(
        item.get("failure_class") or "other"
        for item in scored_results
        if item.get("outcome") == "fail"
    )
    excluded_classes = Counter(
        item.get("failure_class") or "unclassified-not-attempted" for item in not_attempted_results
    )
    attempt_classes = Counter()
    for item in all_results:
        attempt_classes.update(item.get("attempt_failure_classes", {}))

    provider_unavailable = [
        item
        for item in not_attempted_results
        if item.get("failure_class")
        in {"provider-rate-limit", "provider-transport", "vision-provider-protocol"}
    ]
    impossible_historical = [
        item
        for item in scored_results
        if item.get("brief_id") in BRIEF_CORRECTIONS
        and item.get("brief_revision", 1) < BRIEF_REVISION
    ]
    vision_scope_unverifiable = [
        item for item in scored_results if item.get("failure_class") == "unverifiable-by-vision"
    ]
    publication_evidence_unavailable = [
        item
        for item in scored_results
        if item.get("failure_class") == "publication-evidence-unavailable"
    ]
    geometry_evaluable = [
        item
        for item in scored_results
        if item not in impossible_historical
        and item not in vision_scope_unverifiable
        and item not in publication_evidence_unavailable
    ]
    geometry_successes = sum(item.get("outcome") == "pass" for item in geometry_evaluable)
    geometry_excluded_classes = Counter(excluded_classes)
    geometry_excluded_classes.update(
        {"historical-impossible-brief": len(impossible_historical)} if impossible_historical else {}
    )
    geometry_excluded_classes.update(
        {"unverifiable-by-vision": len(vision_scope_unverifiable)}
        if vision_scope_unverifiable
        else {}
    )
    geometry_excluded_classes.update(
        {"publication-evidence-unavailable": len(publication_evidence_unavailable)}
        if publication_evidence_unavailable
        else {}
    )
    return {
        "per_brief": per_brief,
        "aggregate": {
            "scheduled_runs": len(all_results),
            "runs": len(scored_results),
            "successes": successes,
            "failures": failures,
            "not_attempted": len(not_attempted_results),
            "no_generator": len(no_generator_results),
            "p": successes / len(scored_results) if scored_results else None,
            "failure_classes": dict(sorted(failure_classes.items())),
            "excluded_classes": dict(sorted(excluded_classes.items())),
            "ambiguous_failures_counted": failure_classes.get("other", 0),
            "attempt_failure_classes": dict(sorted(attempt_classes.items())),
            "provider_available_runs": len(scored_results),
            "provider_available_successes": successes,
            "provider_rate_limit_failures": excluded_classes.get("provider-rate-limit", 0),
            "provider_transport_not_attempted": len(provider_unavailable),
            "p_provider_available": (successes / len(scored_results) if scored_results else None),
            "geometry_evaluable_runs": len(geometry_evaluable),
            "geometry_successes": geometry_successes,
            "geometry_excluded_classes": dict(sorted(geometry_excluded_classes.items())),
            "geometry_excluded_provider_rate_limit": excluded_classes.get("provider-rate-limit", 0),
            "geometry_excluded_vision_scope": len(vision_scope_unverifiable),
            "geometry_excluded_vision_provider_protocol": excluded_classes.get(
                "vision-provider-protocol", 0
            ),
            "geometry_excluded_publication_evidence": len(publication_evidence_unavailable),
            "geometry_excluded_impossible_brief": len(impossible_historical),
            "p_geometry": (
                geometry_successes / len(geometry_evaluable) if geometry_evaluable else None
            ),
            "probability_contract": {
                "denominator_outcomes": ["pass", "fail"],
                "excluded_outcomes": ["no_generator", "not_attempted"],
                "not_attempted_failure_classes": sorted(_NOT_ATTEMPTED_FAILURE_CLASSES),
                "ambiguous_nonzero_exit": "fail",
            },
        },
    }


def _print_table(
    results: Sequence[dict[str, Any]], summary: dict[str, Any], json_path: Path
) -> None:
    print("\nTrial results")
    print(f"{'brief':<24} {'run':>3} {'attempts':>8} {'result':<13} failure class")
    print("-" * 80)
    for result in results:
        status = {
            "fail": "FAIL",
            "no_generator": "NO_GEN",
            "not_attempted": "NOT_ATTEMPTED",
            "pass": "PASS",
        }.get(str(result.get("outcome")), "INVALID")
        failure_class = result["failure_class"] or "-"
        print(
            f"{result['brief_id']:<24} {result['run']:>3} {result['attempts_used']:>8} "
            f"{status:<13} {failure_class}"
        )

    print("\nPer-brief success probability")
    print(
        f"{'brief':<24} {'p':>8} {'successes/runs':>16} {'failures':>8} "
        f"{'not_attempted':>14} {'no_generator':>13}"
    )
    print("-" * 80)
    for item in summary["per_brief"]:
        probability = "n/a" if item["p"] is None else f"{item['p']:.3f}"
        print(
            f"{item['brief_id']:<24} {probability:>8} "
            f"{item['successes']:>7}/{item['runs']:<8} {item['failures']:>8} "
            f"{item['not_attempted']:>14} {item['no_generator']:>13}"
        )
    aggregate = summary["aggregate"]
    probability = "n/a" if aggregate["p"] is None else f"{aggregate['p']:.3f}"
    print("-" * 80)
    print(
        f"{'aggregate':<24} {probability:>8} "
        f"{aggregate['successes']:>7}/{aggregate['runs']:<8} {aggregate['failures']:>8} "
        f"{aggregate['not_attempted']:>14} {aggregate['no_generator']:>13}"
    )
    if aggregate["failure_classes"]:
        failures = ", ".join(
            f"{name}={count}" for name, count in aggregate["failure_classes"].items()
        )
        print(f"terminal failure classes (counted in p): {failures}")
    if aggregate["excluded_classes"]:
        exclusions = ", ".join(
            f"{name}={count}" for name, count in aggregate["excluded_classes"].items()
        )
        print(f"not-attempted classes (excluded from every p): {exclusions}")
    if aggregate["provider_transport_not_attempted"]:
        available_probability = aggregate["p_provider_available"]
        probability_text = (
            "n/a" if available_probability is None else f"{available_probability:.3f}"
        )
        print(
            "provider-available success probability: "
            f"{probability_text} "
            f"({aggregate['provider_available_successes']}/{aggregate['provider_available_runs']}; "
            f"provider transport not_attempted={aggregate['provider_transport_not_attempted']})"
        )
    geometry_probability = aggregate["p_geometry"]
    geometry_text = "n/a" if geometry_probability is None else f"{geometry_probability:.3f}"
    geometry_exclusions = (
        ", ".join(
            f"{name}={count}" for name, count in aggregate["geometry_excluded_classes"].items()
        )
        or "none"
    )
    print(
        "geometry success probability: "
        f"{geometry_text} ({aggregate['geometry_successes']}/{aggregate['geometry_evaluable_runs']}; "
        f"excluded {geometry_exclusions})"
    )
    if aggregate["attempt_failure_classes"]:
        attempts = ", ".join(
            f"{name}={count}" for name, count in aggregate["attempt_failure_classes"].items()
        )
        print(f"attempt failure classes: {attempts}")
    print(f"JSON: {json_path}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3, help="runs per selected brief (default: 3)")
    parser.add_argument(
        "--mode",
        choices=("authoring", "recipe"),
        default="authoring",
        help="raw model authoring or dynamically discovered bounded recipes",
    )
    parser.add_argument(
        "--reclassify",
        type=Path,
        metavar="REPORT",
        help="reclassify retained authoring JSON without re-running trials",
    )
    parser.add_argument(
        "--jobs", type=int, default=1, help="parallel make_part.py processes (default: 1)"
    )
    parser.add_argument(
        "--no-vision",
        action="store_true",
        help="recipe mode only: run contained STEP/STL and deterministic BREP checks without visual confirmation",
    )
    parser.add_argument(
        "--briefs",
        nargs="+",
        metavar="ID",
        help="brief IDs to run (space- or comma-separated; default: all)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="JSON report path (default: bench-parts-YYYYMMDD-HHMMSS.json)",
    )
    return parser


def _reclassify_report(source: Path, destination: Path) -> int:
    report = json.loads(source.read_text(encoding="utf-8"))
    raw_results = report.get("results")
    if not isinstance(raw_results, list):
        raise SystemExit("retained report has no results list")
    results: list[dict[str, Any]] = []
    for raw in raw_results:
        if not isinstance(raw, dict):
            raise SystemExit("retained report contains a malformed result")
        item = dict(raw)
        if item.get("outcome") == "no_generator":
            results.append(item)
            continue
        stdout = str(item.get("stdout") or "")
        stderr = str(item.get("stderr") or "")
        exit_code = item.get("exit_code")
        process_succeeded = exit_code == 0
        item["attempt_failure_classes"] = _attempt_failure_classes(stdout)
        if process_succeeded:
            item["failure_class"] = None
            item["failure_class_evidence"] = []
            item["terminal_failure_output"] = ""
        else:
            terminal = str(
                item.get("terminal_failure_output") or _terminal_failure_output(stdout, stderr)
            )
            try:
                parsed_terminal = json.loads(terminal)
            except json.JSONDecodeError:
                parsed_terminal = None
            if isinstance(parsed_terminal, dict) and "missing_or_failed" in parsed_terminal:
                failure_class, evidence = _classify_recipe_report(parsed_terminal)
            else:
                failure_class, evidence = _classify_failure(terminal)
            item["failure_class"] = failure_class
            item["failure_class_evidence"] = evidence
            item["terminal_failure_output"] = terminal
        passed, outcome = _classified_outcome(
            exit_code=exit_code if isinstance(exit_code, int) else None,
            failure_class=item.get("failure_class"),
        )
        item["passed"] = passed
        item["outcome"] = outcome
        results.append(item)
    order = {brief_id: index for index, (brief_id, _brief) in enumerate(BRIEFS)}
    results.sort(
        key=lambda item: (order.get(str(item.get("brief_id")), len(order)), item.get("run", 0))
    )
    summary = _summary(results)
    replacement = {
        **report,
        "schema_version": 3,
        "measurement": {
            **dict(report.get("measurement") or {}),
            "reclassified_at": _utc_now(),
            "reclassified_from": str(source),
        },
        "results": results,
        "summary": summary,
    }
    destination.write_text(
        json.dumps(replacement, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _print_table(results, summary, destination)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.runs < 1:
        raise SystemExit("--runs must be at least 1")
    if args.jobs < 1:
        raise SystemExit("--jobs must be at least 1")
    try:
        briefs = _selected_briefs(args.briefs)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    repo_root = Path(__file__).resolve().parent.parent
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if args.reclassify is not None:
        source = args.reclassify.expanduser().resolve()
        json_path = (
            (args.output or source.with_name(source.stem + "-reclassified.json"))
            .expanduser()
            .resolve()
        )
        json_path.parent.mkdir(parents=True, exist_ok=True)
        return _reclassify_report(source, json_path)
    json_path = (args.output or (repo_root / f"bench-parts-{stamp}.json")).expanduser().resolve()
    artifacts_root = json_path.with_suffix("").with_name(json_path.stem + "-artifacts")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    artifacts_root.mkdir(parents=True, exist_ok=True)

    planned = [
        (brief_id, brief, run) for brief_id, brief in briefs for run in range(1, args.runs + 1)
    ]
    print(
        f"Benchmarking {len(briefs)} brief(s) x {args.runs} run(s) in {args.mode} mode "
        f"with {args.jobs} job(s); authoring make_part.py timeout={_TIMEOUT_SECONDS}s."
    )
    started_at = _utc_now()
    if args.no_vision:
        raise SystemExit(
            "--no-vision is retained only for artifact-level diagnostics and cannot measure production publication"
        )
    results: list[dict[str, Any]] = []
    runner = _run_recipe_production_one if args.mode == "recipe" else _run_one
    runner_options: dict[str, Any] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as executor:
        futures = [
            executor.submit(
                runner,
                brief_id,
                brief,
                run,
                repo_root=repo_root,
                artifacts_root=artifacts_root,
                **runner_options,
            )
            for brief_id, brief, run in planned
        ]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    for item in results:
        item["brief_revision"] = BRIEF_REVISION
    order = {brief_id: index for index, (brief_id, _brief) in enumerate(BRIEFS)}
    results.sort(key=lambda item: (order[item["brief_id"]], item["run"]))
    summary = _summary(results)
    report = {
        "schema_version": 3,
        "measurement": {
            "started_at": started_at,
            "completed_at": _utc_now(),
            "mode": args.mode,
            "vision_mode": "deterministic_no_vision"
            if args.no_vision
            else "full_visual_confirmation",
            "brief_revision": BRIEF_REVISION,
            "brief_corrections": BRIEF_CORRECTIONS,
            "runs_per_brief": args.runs,
            "jobs": args.jobs,
            "make_part_timeout_seconds": _TIMEOUT_SECONDS,
            "make_part_python": sys.executable,
            "make_part_path": str(repo_root / "make_part.py"),
            "artifacts_root": str(artifacts_root),
        },
        "briefs": [{"id": brief_id, "brief": brief} for brief_id, brief in briefs],
        "results": results,
        "summary": summary,
    }
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _print_table(results, summary, json_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
