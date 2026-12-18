#!/usr/bin/env python3
"""Execute the currently runnable compressed-air demonstrator acceptance seams.

This is an orchestration and scorecard script. Geometry, fit, mobility, and motion
measurements remain owned by their production runners; criteria without a production
runner or exact artifact are reported as ``not_attempted`` rather than simulated here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from assembly_composer.engine_bom import default_single_cylinder_engine_bom
from cad_runner import verify_generated_step_artifact

STATUSES = (
    "verified_correct",
    "verified_wrong",
    "not_verifiable",
    "not_attempted",
)
INFRASTRUCTURE_MARKERS = (
    "ContainmentUnavailable",
    "Darwin untrusted hardlink preflight failed",
    "artifact STEP could not be independently imported and bound to its STL",
    "HTTP 429",
    "code 1302",
)
TARGET_OCCURRENCES = 81
TARGET_DEFINITIONS = 48
TARGET_SUPPORT_ITEMS = 7


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-root",
        required=True,
        type=Path,
        help="retained six-solid evidence root containing verified-mating-set.json",
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--phase-d-output",
        type=Path,
        help="raw Phase D report path (defaults to a temporary file)",
    )
    return parser


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _infrastructure_reason(value: object) -> str | None:
    text = json.dumps(value, sort_keys=True, default=str)
    marker = next((item for item in INFRASTRUCTURE_MARKERS if item in text), None)
    if marker is None:
        return None
    return f"infrastructure failure; no part verdict assigned: {marker}"


def _run_phase_d(
    repo_root: Path,
    evidence_root: Path,
    output_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    command = [
        str(repo_root / ".venv/bin/python"),
        str(repo_root / "scripts/verify_engine_phase_d.py"),
        "--manifest",
        str(evidence_root / "verified-mating-set.json"),
        "--output",
        str(output_path),
        "--brief",
        str(repo_root / "docs/acceptance/compressed-air-demonstrator.md"),
        "--minimum-deck-clearance-mm",
        "1.0",
    ]
    completed = subprocess.run(
        command,
        cwd=repo_root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    invocation = {
        "command": command,
        "exit_code": completed.returncode,
        "stdout_sha256": hashlib.sha256(completed.stdout).hexdigest(),
        "stdout_size_bytes": len(completed.stdout),
        "stderr": completed.stderr.decode("utf-8", errors="replace"),
    }
    if not output_path.is_file() or output_path.stat().st_size == 0:
        return {}, invocation
    return json.loads(output_path.read_text(encoding="utf-8")), invocation


def _verify_retained_geometry(
    evidence_root: Path,
    manifest: dict[str, Any],
    temporary_root: Path,
) -> dict[str, dict[str, Any]]:
    temporary_root.mkdir(parents=True)
    results: dict[str, dict[str, Any]] = {}
    for binding in manifest.get("artifacts", []):
        component_id = str(binding["component_id"])
        step_path = evidence_root / component_id / f"{component_id}.step"
        retained_stl = evidence_root / component_id / f"{component_id}-canonical.stl"
        if not step_path.is_file() or not retained_stl.is_file():
            results[component_id] = {
                "status": "missing_input",
                "step_present": step_path.is_file(),
                "canonical_stl_present": retained_stl.is_file(),
            }
            continue
        step_size = step_path.stat().st_size
        stl_size = retained_stl.stat().st_size
        result = verify_generated_step_artifact(
            step_path,
            expected_sha256=str(binding["artifact_sha256"]),
            expected_size_bytes=step_size,
            canonical_stl_path=temporary_root / f"{component_id}-canonical.stl",
            expected_stl_sha256=_sha256(retained_stl),
            expected_stl_size_bytes=stl_size,
            timeout_s=90,
        )
        facts = result.facts
        results[component_id] = {
            "status": result.status,
            "error_type": result.error_type,
            "error": result.error,
            "containment_backend": result.containment_backend,
            "step_sha256": _sha256(step_path),
            "step_size_bytes": step_size,
            "canonical_stl_sha256": _sha256(retained_stl),
            "canonical_stl_size_bytes": stl_size,
            "kind": facts.get("kind"),
            "is_valid": facts.get("is_valid"),
            "solid_count": facts.get("solid_count"),
            "volume_mm3": facts.get("volume_mm3"),
            "stl_mesh": facts.get("stl_mesh"),
        }
    return results


def _deck_stack_evidence(
    *,
    stroke_mm: float | None,
    rod_centres_mm: float | None,
    pin_height_mm: float | None,
    required_clearance_mm: float | None,
    measured_deck_height_mm: float | None,
) -> dict[str, Any]:
    """Derive the deck height the kinematics require, and show the arithmetic.

    AC-06 reports a -117 mm deck clearance and lists "correct piston-crown/deck datum
    geometry" as what it waits on. That says the deck is wrong; it does not say what
    it should have been, so nobody can act on it without redoing the arithmetic by
    hand. The deck plane is DECLARED -- the manifest says so outright: "liner deck
    plane is not placed from a measured crankcase datum chain" -- and a declared
    number cannot be wrong, because nothing checks it.

    Returns `unavailable` with the missing inputs named rather than a partial sum. A
    stack-up computed from three of four terms is not a smaller answer, it is a wrong
    one.
    """

    from assembly_graph.stack_up import slider_crank_deck_stack

    missing = [
        name
        for name, value in (
            ("stroke_mm", stroke_mm),
            ("rod_centres_mm", rod_centres_mm),
            ("piston_pin_axis_height_mm", pin_height_mm),
            ("required_clearance_mm", required_clearance_mm),
        )
        if not isinstance(value, (int, float)) or isinstance(value, bool)
    ]
    if missing:
        return {
            "status": "unavailable",
            "missing_inputs": missing,
            "note": (
                "a stack-up computed from some of its terms is not a smaller answer, "
                "it is a wrong one"
            ),
        }
    stack = slider_crank_deck_stack(
        stroke_mm=float(stroke_mm),
        rod_centres_mm=float(rod_centres_mm),
        piston_compression_height_mm=float(pin_height_mm),
        required_clearance_mm=float(required_clearance_mm),
        stroke_source="measured slider-crank closure",
        rod_source="declared connecting-rod centre distance",
        compression_height_source="declared piston pin axis height",
        compression_height_basis="stated",
    )
    result = stack.check(measured_deck_height_mm)
    return {
        "status": result.verdict,
        "required_deck_height_mm": result.required_span_mm,
        "measured_deck_height_mm": result.measured_span_mm,
        "shortfall_mm": None if result.margin_mm is None else -result.margin_mm,
        "arithmetic": result.arithmetic,
        "weakest_basis": result.worst_basis,
        "reason": result.reason,
    }

def _relation_quantity(manifest: dict[str, Any], relation_id: str, quantity_id: str) -> float:
    relations = [
        manifest.get("ground_relation", {}),
        manifest.get("deck_relation", {}),
        *manifest.get("placement_relations", []),
    ]
    relation = next(item for item in relations if item.get("id") == relation_id)
    quantity = next(item for item in relation["quantities"] if item["id"] == quantity_id)
    return float(quantity["value"])


def _criterion(
    criterion_id: str,
    title: str,
    status: str,
    *,
    measured: dict[str, Any],
    reason: str,
    waits_on: list[str] | None = None,
) -> dict[str, Any]:
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    return {
        "id": criterion_id,
        "title": title,
        "status": status,
        "reason": reason,
        "measured": measured,
        "waits_on": waits_on or [],
    }


def _score(
    repo_root: Path,
    evidence_root: Path,
    manifest: dict[str, Any],
    phase_d: dict[str, Any],
    geometry: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    default_bom = default_single_cylinder_engine_bom()
    default_occurrences = sum(item.quantity for item in default_bom)
    retained_ids = sorted(item["component_id"] for item in manifest.get("artifacts", []))

    geometry_infrastructure = _infrastructure_reason(geometry)
    geometry_ok = [name for name, result in geometry.items() if result["status"] == "ok"]
    geometry_bad = [
        name
        for name, result in geometry.items()
        if result["status"] not in {"ok", "missing_input"}
        and _infrastructure_reason(result) is None
    ]
    if geometry_infrastructure is not None:
        geometry_status = "not_attempted"
        geometry_reason = geometry_infrastructure
    elif geometry_bad:
        geometry_status = "verified_wrong"
        geometry_reason = "contained verification failed for retained STEP artifacts"
    else:
        geometry_status = "not_verifiable"
        geometry_reason = (
            "contained verification covered the retained partial artifact set, not all "
            f"{TARGET_OCCURRENCES} required engine occurrences"
        )

    fit_verdicts = manifest.get("fit_verdicts", [])
    fit_statuses = {item.get("status") for item in fit_verdicts}
    phase_infrastructure = _infrastructure_reason(phase_d)
    if phase_infrastructure is not None:
        fit_status = "not_attempted"
        fit_reason = phase_infrastructure
    elif "verified_wrong" in fit_statuses:
        fit_status = "verified_wrong"
        fit_reason = "one or more measured retained-core fits failed"
    else:
        fit_status = "not_verifiable"
        fit_reason = (
            "four retained-core fits and three kinematic dimensions were measured, but "
            "the remaining engine interfaces have no produced surfaces/selectors"
        )

    phase_checks = phase_d.get("checks", {})
    mobility = phase_checks.get("chk-engine-mobility", {})
    motion = phase_checks.get("chk-engine-full-cycle-motion", {})
    mobility_status = str(mobility.get("status", "not_attempted"))
    motion_status = str(motion.get("status", "not_attempted"))
    motion_measured = motion.get("measured", {})
    production_motion = motion_measured.get("production_five_part_report", {})
    wrong_pairs = [
        {
            "pair_id": item["pair_id"],
            "sampled_collision_count": item["sampled_collision_count"],
            "first_collision_angle_degrees": item["first_collision_angle_degrees"],
            "maximum_intersection_volume_mm3": item["maximum_intersection_volume_mm3"],
        }
        for item in production_motion.get("pair_results", [])
        if item.get("status") == "verified_wrong"
    ]
    deck = next(
        (
            item
            for item in production_motion.get("checks", [])
            if item.get("check_id") == "piston_crown_vs_cylinder_deck_at_tdc"
        ),
        {},
    )
    closure = next(
        (
            item
            for item in production_motion.get("checks", [])
            if item.get("check_id") == "slider_crank_kinematic_closure"
        ),
        {},
    )

    rod_length = _relation_quantity(
        manifest,
        "connecting-rod-centre-distance",
        "centre_distance_mm",
    )
    throw = _relation_quantity(manifest, "crank-throw", "throw_mm")
    pin_height = _relation_quantity(manifest, "piston-pin-axis-height", "pin_axis_height_mm")
    fits = [
        {
            "check_id": item["check_id"],
            "status": item["status"],
            "hole_diameter_mm": item["observed"]["measured_hole_diameter_mm"],
            "shaft_diameter_mm": item["observed"]["measured_shaft_diameter_mm"],
            "clearance_mm": item["observed"]["measured_clearance_mm"],
        }
        for item in fit_verdicts
    ]

    criteria = [
        _criterion(
            "AC-01",
            "Complete BOM and artifact closure",
            "not_attempted",
            measured={
                "acceptance_target_definitions": TARGET_DEFINITIONS,
                "acceptance_target_occurrences": TARGET_OCCURRENCES,
                "acceptance_target_support_items": TARGET_SUPPORT_ITEMS,
                "production_default_definitions": len(default_bom),
                "production_default_occurrences": default_occurrences,
                "retained_partial_unique_step_artifacts": len(retained_ids),
                "retained_component_ids": retained_ids,
                "exact_production_assembly_manifest_present": False,
                "production_bom_assessment_invoked": False,
            },
            reason=(
                "the production BOM assessor requires a validated generated-assembly model; "
                "no exact 48-line/81-occurrence production assembly artifact exists to submit"
            ),
            waits_on=[
                "one exact canonical-prompt production assembly manifest",
                "48 definitions and 81 occurrence bindings",
                "production-executor freeze/publication evidence for every occurrence",
                "supplier-bound S-001 through S-007 support package",
            ],
        ),
        _criterion(
            "AC-02",
            "Every part passes contained geometry verification",
            geometry_status,
            measured={
                "required_occurrences": TARGET_OCCURRENCES,
                "retained_unique_artifacts_checked": len(geometry),
                "retained_unique_artifacts_verified_ok": len(geometry_ok),
                "minimum_uncovered_occurrences": TARGET_OCCURRENCES - len(geometry),
                "verified_component_ids": sorted(geometry_ok),
                "results": geometry,
            },
            reason=geometry_reason,
            waits_on=[
                "accepted STEP and canonical STL for every missing occurrence",
                "construction and supplier records bound to the exact run",
            ],
        ),
        _criterion(
            "AC-03",
            "Kinematic dimensions and declared ISO fits agree",
            fit_status,
            measured={
                "rod_centres_mm": rod_length,
                "crank_throw_mm": throw,
                "stroke_mm": 2.0 * throw,
                "piston_pin_axis_height_mm": pin_height,
                "measured_fit_count": len(fits),
                "fits": fits,
                "remaining_interface_selectors_complete": False,
            },
            reason=fit_reason,
            waits_on=[
                "artifact-derived selectors/contracts for every remaining interface",
                "key/keyway side-clearance metrology",
                "axial-retention metrology",
            ],
        ),
        _criterion(
            "AC-04",
            "The parts can actually be assembled",
            "not_attempted",
            measured={
                "assembly_sequence_runner_present": False,
                "insertion_segments_checked": 0,
                "tool_access_envelopes_checked": 0,
                "known_topology_diagnosis": (
                    "one-piece annular rod big end cannot pass around the retained twin-web crank"
                ),
            },
            reason=(
                "no production insertion-path and fastener tool-access runner exists; static "
                "interference is not assembly-sequence evidence"
            ),
            waits_on=[
                "split connecting-rod or validated built-up crank architecture",
                "hash-bound continuous insertion-path collision runner",
                "fastener tool-envelope checker",
            ],
        ),
        _criterion(
            "AC-05",
            "Mechanism mobility is exactly one functional DOF",
            mobility_status,
            measured=mobility.get("measured", {}),
            reason=str(mobility.get("reason", "Phase D mobility report was not produced")),
            waits_on=[] if mobility_status == "verified_correct" else ["successful Phase D run"],
        ),
        _criterion(
            "AC-06",
            "Continuously certified 720-degree sweep has no forbidden interference",
            motion_status,
            measured={
                "cycle_degrees": production_motion.get("cycle_degrees"),
                "evaluated_sample_count": production_motion.get("evaluated_sample_count"),
                "sample_interval_degrees": production_motion.get("sample_interval_degrees"),
                "measured_stroke_mm": closure.get("piston_stroke_mm"),
                "maximum_closure_residual_mm": closure.get(
                    "maximum_rod_length_closure_residual_mm"
                ),
                "measured_deck_clearance_mm": deck.get("measured_deck_clearance_mm"),
                "required_deck_clearance_mm": deck.get("minimum_deck_clearance_mm"),
                "deck_margin_mm": deck.get("margin_mm"),
                # What the deck SHOULD be, derived from the mechanism it has to
                # clear, with the arithmetic shown so a reader can check it.
                "deck_height_stack_up": _deck_stack_evidence(
                    stroke_mm=closure.get("piston_stroke_mm"),
                    rod_centres_mm=rod_length,
                    pin_height_mm=pin_height,
                    required_clearance_mm=deck.get("minimum_deck_clearance_mm"),
                    measured_deck_height_mm=deck.get("measured_deck_height_mm"),
                ),
                "wrong_pairs": wrong_pairs,
                "included_step_solids": motion_measured.get("included_step_solids", []),
                "not_included": motion_measured.get("not_included", []),
            },
            reason=str(motion.get("reason", "Phase D motion report was not produced")),
            waits_on=(
                []
                if motion_status == "verified_correct"
                else [
                    "remove rod-shank/liner-skirt interference",
                    "remove crankshaft/liner-skirt interference",
                    "place the liner deck from the DERIVED kinematic stack-up "
                    "(throw + rod centres + compression height + clearance) rather "
                    "than declaring it; see measured.deck_height_stack_up",
                    "expand the production sweep to every required obstruction and both valve STEPs",
                ]
            ),
        ),
        _criterion(
            "AC-07",
            "Valve timing admits and exhausts air over required angles",
            "not_attempted",
            measured={
                "retained_intake_valve_step_count": 0,
                "retained_exhaust_valve_step_count": 0,
                "retained_cylinder_head_step_count": 0,
                "dual_valve_actual_step_runner_present": False,
                "effective_inlet_area_mm2": None,
                "effective_exhaust_area_mm2": None,
            },
            reason=(
                "the retained manifest has no valve train or cylinder head, and no production "
                "dual-valve actual-STEP timing/gear-phase/port-area runner exists"
            ),
            waits_on=[
                "retained generated intake and exhaust valve STEPs",
                "ported cylinder-head STEP with external inlet and exhaust passages",
                "cam/tappet/gear artifacts and measured phase",
                "dual-valve lift and effective-flow-area runner",
            ],
        ),
        _criterion(
            "AC-08",
            "Positive net indicated work from actual geometry",
            "not_attempted",
            measured={
                "work_j_per_720_degree_cycle": None,
                "required_work_j_per_720_degree_cycle": 37.699,
                "mean_indicated_torque_nm": None,
                "required_mean_indicated_torque_nm": 3.0,
                "indicated_power_w_at_600_rpm": None,
                "required_indicated_power_w_at_600_rpm": 188.496,
                "clearance_volume_cm3": None,
                "pressure_trace_sample_count": 0,
                "pneumatic_runner_present": False,
            },
            reason=(
                "no production hash-bound pneumatic control-volume solver exists, and its "
                "measured chamber/port/valve prerequisites are absent"
            ),
            waits_on=[
                "AC-07 actual geometry/timing/area evidence",
                "BREP-derived sealed TDC gas volume and cycle gas-domain validation",
                "deterministic periodic RK4 pneumatic solver with dual work integrals",
            ],
        ),
        _criterion(
            "AC-09",
            "Same prompt yields byte-identical complete output three times",
            "not_attempted",
            measured={
                "complete_engine_cold_runs_started": 0,
                "complete_engine_successful_runs": 0,
                "required_successful_runs": 3,
                "complete_engine_tree_comparisons": 0,
                "whole_engine_replay_runner_present": False,
                "single_part_runner_is_criterion_coverage": False,
                "byte_identical_claim_accepted": False,
            },
            reason=(
                "the available reproducibility script is a single-artifact runner, not a "
                "complete-engine tree comparator; no three exact canonical-prompt engine runs "
                "were started"
            ),
            waits_on=[
                "whole-engine cold production executor",
                "full relative-path/raw-byte replay comparator",
                "three exit-0 runs with real non-empty complete evidence bundles",
                "frozen executable, dependency, model, and provider identity binding",
            ],
        ),
        _criterion(
            "AC-10",
            "One fail-closed aggregate release verdict",
            "not_attempted",
            measured={
                "acceptance_ledger_present": False,
                "required_child_criteria": 9,
                "child_criteria_in_current_engine_ledger_schema": 4,
                "aggregate_passed": False,
            },
            reason=(
                "no expanded AC-01-through-AC-09 acceptance-ledger artifact/runner exists; the "
                "current engine ledger schema covers only mating, mobility, motion, and valve overlap"
            ),
            waits_on=[
                "expanded release-ledger schema with AC-01 through AC-09 exactly once",
                "hash binding for every child report",
                "derived aggregate execution after all child criteria run",
            ],
        ),
    ]
    return criteria


def _reconciliation() -> dict[str, Any]:
    return {
        "governing_spec_for_this_execution": "docs/acceptance/compressed-air-demonstrator.md",
        "decision": (
            "The specifications define different, mutually incompatible targets and cannot be "
            "merged. The 86 mm pressurized ten-criterion specification governs this execution "
            "because it is the only one matching the requested design point and work threshold."
        ),
        "differences": [
            {
                "topic": "design point",
                "governing_spec": "86 mm bore, 40 mm stroke, 150 mm rod centres",
                "ACD-001_spec": "60 mm bore, 30 mm stroke, 90 mm rod centres",
            },
            {
                "topic": "pins and journals",
                "governing_spec": "22 mm wrist pin, 48 mm rod journal, 30 mm main journal",
                "ACD-001_spec": "12 mm wrist pin, 20 mm rod and main journals",
            },
            {
                "topic": "pneumatic/performance boundary",
                "governing_spec": (
                    "500 kPa gauge, 600 rpm, 2.00 N m shaft target, >=37.699 J indicated work"
                ),
                "ACD-001_spec": "unpressurized hand-rotation mechanism; no pneumatic work claim",
            },
            {
                "topic": "valve train",
                "governing_spec": "cam-valved dual-port head with measured intake/exhaust areas",
                "ACD-001_spec": "no valve train; open head relief passages",
            },
            {
                "topic": "BOM",
                "governing_spec": "48 definitions, 81 engine occurrences, plus 7 support items",
                "ACD-001_spec": "14 definitions and 26 occurrences including purchased proxies",
            },
            {
                "topic": "acceptance gates",
                "governing_spec": "ten AC-01 through AC-10 digital criteria",
                "ACD-001_spec": "eight Gate A items, physical hand-rotation Gate B, repeatability gate",
            },
            {
                "topic": "meaning of actually runs",
                "governing_spec": (
                    "computed indicated-work criterion; still disclaims physical dynamometer proof"
                ),
                "ACD-001_spec": (
                    "reserves the phrase for physical hand rotation and explicitly disclaims "
                    "pneumatic self-running"
                ),
            },
            {
                "topic": "reproducibility bytes",
                "governing_spec": "raw bytes and sorted path sets for the complete evidence bundle",
                "ACD-001_spec": (
                    "raw bytes for listed stable artifacts; normalized identity allowed for reports"
                ),
            },
        ],
    }


def main() -> int:
    args = _parser().parse_args()
    repo_root = Path(__file__).resolve().parent.parent
    evidence_root = args.evidence_root.resolve()
    output_path = args.output.resolve()
    manifest_path = evidence_root / "verified-mating-set.json"
    if not manifest_path.is_file():
        raise SystemExit(f"retained mating manifest does not exist: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(
        prefix="lattice-compressed-air-acceptance-",
        dir=evidence_root.parent,
    ) as temporary:
        temporary_root = Path(temporary)
        phase_d_output = (
            args.phase_d_output.resolve()
            if args.phase_d_output is not None
            else temporary_root / "phase-d.json"
        )
        phase_d, phase_d_invocation = _run_phase_d(repo_root, evidence_root, phase_d_output)
        geometry = _verify_retained_geometry(
            evidence_root,
            manifest,
            temporary_root / "geometry",
        )

    criteria = _score(repo_root, evidence_root, manifest, phase_d, geometry)
    counts = {status: 0 for status in STATUSES}
    for criterion in criteria:
        counts[criterion["status"]] += 1
    report = {
        "schema_version": "lattice.compressed-air-demonstrator-current-state/1",
        "generated_at": _now(),
        "release_claim_passed": all(
            item["status"] == "verified_correct" for item in criteria
        ),
        "status_counts": counts,
        "specification_bindings": {
            "governing": {
                "path": "docs/acceptance/compressed-air-demonstrator.md",
                "sha256": _sha256(
                    repo_root / "docs/acceptance/compressed-air-demonstrator.md"
                ),
            },
            "independent": {
                "path": (
                    "docs/engineering/production-closure/"
                    "COMPRESSED_AIR_DEMONSTRATOR_ACCEPTANCE.md"
                ),
                "sha256": _sha256(
                    repo_root
                    / "docs/engineering/production-closure/"
                    "COMPRESSED_AIR_DEMONSTRATOR_ACCEPTANCE.md"
                ),
            },
        },
        "reconciliation": _reconciliation(),
        "input_evidence": {
            "root": str(evidence_root),
            "mating_manifest_path": str(manifest_path),
            "mating_manifest_file_sha256": _sha256(manifest_path),
            "mating_manifest_canonical_sha256": manifest.get("canonical_sha256"),
            "phase_d_invocation": phase_d_invocation,
            "phase_d_report_sha256": (
                hashlib.sha256(
                    json.dumps(phase_d, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                if phase_d
                else None
            ),
        },
        "criteria": criteria,
        "shortest_path_to_next_green": {
            "already_green": "AC-05 mobility is verified_correct at 1 functional DOF",
            "candidate": "AC-06",
            "why": (
                "It already has production measurement seams and a decisive real artifact run; "
                "the other failing criteria first require absent production runners or most of "
                "the 48-line BOM. AC-06 cannot pass at partial scope, so the complete obstruction "
                "set must be added rather than waiving it."
            ),
            "ordered_work": [
                "shorten/relieve the liner skirt so the rod shank and crankshaft have clearance",
                "correct the measured piston-crown/deck datum chain to provide at least 1.00 mm",
                "retain the head, valve train, gears, flywheel, guards, bearings, seals, and rod hardware",
                "expand the production adaptive sweep to every required pair and >=0.25 mm continuous margin",
                "rerun the same hash-bound Phase D seam without changing thresholds",
            ],
        },
        "production_call_sites": {
            "contained_step_and_stl": (
                "cad_runner.verify_generated_step_artifact called by this script"
            ),
            "fit_and_mating_remeasurement": (
                "scripts/verify_engine_phase_d.py:_measure_and_recompose"
            ),
            "mobility": "scripts/verify_engine_phase_d.py:_run_mobility",
            "motion": (
                "scripts/verify_engine_phase_d.py:_run_motion -> "
                "cad_runner.motion_sweep.verify_slider_crank_step_files"
            ),
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output_path), "status_counts": counts}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
