#!/usr/bin/env python3
"""Run Phase D mobility and 720-degree motion checks on retained engine STEP solids."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import assembly_composer.engine_mating as engine_mating_module
import assembly_graph.mating_manifest as mating_manifest_module
import cad_runner.motion_sweep as motion_sweep_module
import validator.mobility as mobility_module
from assembly_composer import (
    compose_verified_mating_set,
    default_reciprocating_engine_mating_plan,
    engine_feature_selectors,
)
from assembly_graph import (
    AssemblyPart,
    measure_crankcase_placement,
    measure_cylindrical_feature,
    verify_mating_set_binding,
    verify_mating_set_for_motion,
)
from cad_runner.collision_inspector import load_step_shape
from cad_runner.motion_sweep import SliderCrankSweepConfig, verify_slider_crank_step_files
from validator.mobility import (
    ConstraintIndependence,
    Joint,
    JointType,
    MechanismGraph,
    MotionModel,
    verify_mobility,
)

CHECK_MOBILITY = "chk-engine-mobility"
CHECK_FULL_CYCLE = "chk-engine-full-cycle-motion"
MOTION_PART_IDS = (
    "piston",
    "connecting_rod",
    "crankshaft_throw",
    "cylinder_liner",
    "wrist_pin",
)
ALL_RETAINED_PART_IDS = (*MOTION_PART_IDS, "crankcase")
CRANKCASE_MOVING_PART_IDS = (
    "piston",
    "connecting_rod",
    "crankshaft_throw",
    "wrist_pin",
)
INFRASTRUCTURE_MARKERS = (
    "artifact STEP could not be independently imported and bound to its STL",
    "Darwin untrusted hardlink preflight failed",
    "ContainmentUnavailable",
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--brief",
        required=True,
        type=Path,
        help="Authoritative engineering brief that declares the rod-journal basic diameter.",
    )
    parser.add_argument(
        "--minimum-deck-clearance-mm",
        type=float,
        default=None,
        help=(
            "Host-owned positive deck-clearance requirement. When omitted, the sweep still "
            "uses a 0 mm non-penetration baseline to detect wrong geometry, but cannot pass."
        ),
    )
    return parser.parse_args()


def _rod_journal_basic_diameter_from_brief(brief_path: Path) -> float:
    """Read the required rod-journal basic diameter from the authoritative brief."""

    try:
        brief = brief_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"engineering brief is unavailable: {brief_path}") from exc
    matches = re.findall(
        r"^\|\s*Rod-journal basic diameter\s*\|\s*([0-9]+(?:\.[0-9]+)?)\s*mm\s*\|\s*$",
        brief,
        flags=re.MULTILINE,
    )
    if len(matches) != 1:
        raise ValueError(
            "engineering brief must declare exactly one Rod-journal basic diameter"
        )
    diameter_mm = float(matches[0])
    if not math.isfinite(diameter_mm) or diameter_mm <= 0.0:
        raise ValueError("engineering brief rod-journal basic diameter is invalid")
    return diameter_mm


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _file_state(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {
        "path": str(path),
        "size_bytes": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _quantity(relation: dict[str, Any], quantity_id: str) -> float:
    for quantity in relation["quantities"]:
        if quantity["id"] == quantity_id:
            return float(quantity["value"])
    raise KeyError(f"{relation['id']} lacks measured quantity {quantity_id}")


def _relation(manifest: dict[str, Any], relation_id: str) -> dict[str, Any]:
    relations = [
        manifest["ground_relation"],
        manifest["deck_relation"],
        *manifest["placement_relations"],
    ]
    for relation in relations:
        if relation["id"] == relation_id:
            return relation
    raise KeyError(f"manifest lacks relation {relation_id}")


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _infrastructure_reason(value: object) -> str | None:
    text = json.dumps(value, sort_keys=True, default=str)
    for marker in INFRASTRUCTURE_MARKERS:
        if marker in text:
            return (
                "infrastructure/containment failure; geometry was not classified: " + marker
            )
    return None


def _measure_and_recompose(
    parts: dict[str, AssemblyPart],
    *,
    crank_journal_basic_diameter_mm: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    selectors = engine_feature_selectors()
    features = tuple(
        measure_cylindrical_feature(parts[key.split(".", 1)[0]], selector)
        for key, selector in selectors.items()
    )
    crank_main = next(
        feature
        for feature in features
        if (feature.component_id, feature.feature_id)
        == ("crankshaft_throw", "main_journal")
    )
    crankcase = measure_crankcase_placement(parts["crankcase"], crank_main)
    recomposed = compose_verified_mating_set(
        default_reciprocating_engine_mating_plan(
            crank_journal_basic_diameter_mm=crank_journal_basic_diameter_mm
        ),
        parts,
        features,
        ground_relation=crankcase.ground_relation,
        deck_relation=crankcase.deck_relation,
    )
    return recomposed.to_dict(), {
        "brief_bound_rod_journal_basic_diameter_mm": crank_journal_basic_diameter_mm,
        "measured_cylindrical_feature_count": len(features),
        "measured_planar_feature_count": 1,
        "production_cylindrical_seam": str(
            Path(mating_manifest_module.__file__).resolve()
        ),
        "production_planar_seam": str(Path(mating_manifest_module.__file__).resolve()),
        "production_composition_seam": str(Path(engine_mating_module.__file__).resolve()),
    }


def _run_mobility(manifest: dict[str, Any]) -> dict[str, Any]:
    contract = manifest["mobility_contract"]
    expected_functional_dof = int(contract["expected_functional_dof"])
    passive_dofs = contract["passive_dofs"]
    expected_geometric_dof = expected_functional_dof + len(passive_dofs)

    graph = MechanismGraph(
        links=(
            "grounded_frame",
            "crankshaft_throw",
            "connecting_rod",
            "wrist_pin",
            "piston",
        ),
        joints=(
            Joint(
                "main-bearing",
                JointType.REVOLUTE,
                "grounded_frame",
                "crankshaft_throw",
            ),
            Joint(
                "rod-big-end",
                JointType.REVOLUTE,
                "crankshaft_throw",
                "connecting_rod",
            ),
            Joint(
                "rod-small-end-to-pin",
                JointType.REVOLUTE,
                "connecting_rod",
                "wrist_pin",
            ),
            Joint(
                "pin-to-piston",
                JointType.REVOLUTE,
                "wrist_pin",
                "piston",
            ),
            Joint(
                "piston-to-liner",
                JointType.PRISMATIC,
                "piston",
                "grounded_frame",
            ),
        ),
        ground_link="grounded_frame",
        motion_model=MotionModel.PLANAR,
        constraint_independence=ConstraintIndependence.INDEPENDENT,
    )
    geometric = verify_mobility(graph, expected_mobility=expected_geometric_dof)
    functional_dof = (
        geometric.mobility - len(passive_dofs)
        if geometric.mobility is not None
        else None
    )
    if geometric.status in ("not_verifiable", "not_attempted"):
        status = geometric.status
        reason = geometric.reason
    elif functional_dof != expected_functional_dof:
        status = "verified_wrong"
        reason = (
            f"functional mobility is {functional_dof} DOF after quotienting "
            f"{len(passive_dofs)} independently free passive rotation(s); expected exactly "
            f"{expected_functional_dof}"
        )
    else:
        status = "verified_correct"
        reason = (
            f"geometric mobility is {geometric.mobility} DOF and the manifest quotients "
            f"{len(passive_dofs)} independently free passive rotation(s), leaving exactly "
            f"{functional_dof} functional DOF"
        )
    return {
        "check_id": CHECK_MOBILITY,
        "status": status,
        "reason": reason,
        "measured": {
            "formula": geometric.formula,
            "link_count": geometric.link_count,
            "lower_pair_count": geometric.lower_pair_count,
            "higher_pair_count": geometric.higher_pair_count,
            "geometric_total_dof": geometric.mobility,
            "independently_free_passive_rotation_count": len(passive_dofs),
            "functional_dof": functional_dof,
            "expected_functional_dof": expected_functional_dof,
            "accounting_rule": contract["accounting_rule"],
            "passive_dofs": passive_dofs,
            "grounded_frame_members": ["crankcase", "cylinder_liner"],
            "production_result": asdict(geometric),
        },
    }


def _run_crankcase_obstruction_sweep(
    step_paths: dict[str, Path],
    config: SliderCrankSweepConfig,
    ground_axis_point_mm: tuple[float, float, float],
) -> dict[str, Any]:
    """Orchestrate production pose, motion-bound, and collision primitives.

    Geometry transforms, slider-crank poses, exact collision decisions, and
    between-sample displacement bounds remain owned by ``cad_runner.motion_sweep``.
    This harness adds the sixth retained obstruction solid that the five-part public
    entrypoint does not accept.
    """

    shapes = {part_id: load_step_shape(step_paths[part_id]) for part_id in MOTION_PART_IDS}
    base = motion_sweep_module._base_shapes(shapes, config)
    motion_bounds = motion_sweep_module._motion_bounds(base, config)
    crankcase = load_step_shape(step_paths["crankcase"]).translate(
        tuple(-coordinate for coordinate in ground_axis_point_mm)
    )
    states = {
        part_id: {
            "pair_id": f"{part_id}_vs_crankcase",
            "left_part_id": part_id,
            "right_part_id": "crankcase",
            "sampled_collision_count": 0,
            "first_collision_angle_degrees": None,
            "minimum_sampled_clearance_mm": math.inf,
            "minimum_continuous_margin_mm": math.inf,
            "between_sample_relative_motion_bound_mm": motion_bounds[part_id],
            "maximum_intersection_volume_mm3": 0.0,
        }
        for part_id in CRANKCASE_MOVING_PART_IDS
    }
    cache: dict[int, dict[str, dict[str, Any]]] = {}
    for angle_degrees in range(
        0,
        motion_sweep_module.CYCLE_DEGREES + 1,
        motion_sweep_module.STEP_DEGREES,
    ):
        phase = angle_degrees % 360
        if phase not in cache:
            posed = motion_sweep_module._pose_at(base, config, phase)
            cache[phase] = {
                part_id: motion_sweep_module._inspect_pair(
                    posed[part_id],
                    crankcase,
                    right_id="crankcase",
                    certification_bound_mm=motion_bounds[part_id],
                )
                for part_id in CRANKCASE_MOVING_PART_IDS
            }
        for part_id, state in states.items():
            measured = cache[phase][part_id]
            clearance = float(measured["minimum_distance_mm"])
            state["minimum_sampled_clearance_mm"] = min(
                state["minimum_sampled_clearance_mm"], clearance
            )
            state["minimum_continuous_margin_mm"] = min(
                state["minimum_continuous_margin_mm"],
                clearance - state["between_sample_relative_motion_bound_mm"],
            )
            state["maximum_intersection_volume_mm3"] = max(
                state["maximum_intersection_volume_mm3"],
                float(measured["intersection_volume_mm3"]),
            )
            if measured["collision"]:
                state["sampled_collision_count"] += 1
                if state["first_collision_angle_degrees"] is None:
                    state["first_collision_angle_degrees"] = angle_degrees

    pair_results = []
    for state in states.values():
        if state["sampled_collision_count"]:
            state["status"] = "verified_wrong"
        elif state["minimum_continuous_margin_mm"] <= 0.0:
            state["status"] = "not_verifiable"
        else:
            state["status"] = "verified_correct"
        pair_results.append(state)
    statuses = {result["status"] for result in pair_results}
    if "verified_wrong" in statuses:
        status = "verified_wrong"
    elif "not_verifiable" in statuses:
        status = "not_verifiable"
    else:
        status = "verified_correct"
    return {
        "status": status,
        "cycle_degrees": motion_sweep_module.CYCLE_DEGREES,
        "sample_count": motion_sweep_module.SAMPLE_COUNT,
        "step_degrees": motion_sweep_module.STEP_DEGREES,
        "worst_case_angular_gap_degrees": (
            motion_sweep_module.WORST_CASE_ANGULAR_GAP_DEGREES
        ),
        "unique_periodic_pose_count": len(cache),
        "crankcase_transform": {
            "measured_ground_axis_point_mm": list(ground_axis_point_mm),
            "translation_to_crank_origin_mm": [
                -coordinate for coordinate in ground_axis_point_mm
            ],
        },
        "pair_results": pair_results,
    }


def _run_motion(
    manifest: dict[str, Any],
    step_paths: dict[str, Path],
    minimum_deck_clearance_mm: float | None,
) -> dict[str, Any]:
    rod_relation = _relation(manifest, "connecting-rod-centre-distance")
    throw_relation = _relation(manifest, "crank-throw")
    pin_relation = _relation(manifest, "piston-pin-axis-height")
    deck_relation = _relation(manifest, "cylinder-deck-to-crank-main-axis")
    ground_relation = _relation(manifest, "crankshaft-main-axis-to-ground")
    dimensions = {
        "crank_throw_mm": _quantity(throw_relation, "throw_mm"),
        "rod_length_mm": _quantity(rod_relation, "centre_distance_mm"),
        "piston_pin_axis_height_mm": _quantity(pin_relation, "pin_axis_height_mm"),
        "cylinder_deck_z_mm": _quantity(deck_relation, "deck_height_mm"),
    }
    ground_axis_point = tuple(
        _quantity(ground_relation, f"ground_axis_point_mm_{axis}")
        for axis in ("x", "y", "z")
    )
    sweep_requirement = (
        minimum_deck_clearance_mm
        if minimum_deck_clearance_mm is not None
        else 0.0
    )
    config = SliderCrankSweepConfig(
        **dimensions,
        minimum_deck_clearance_mm=sweep_requirement,
        valve_train_present=False,
    )
    production_report = verify_slider_crank_step_files(
        {part_id: step_paths[part_id] for part_id in MOTION_PART_IDS},
        config,
    )
    infrastructure_reason = _infrastructure_reason(production_report)
    try:
        crankcase_report = _run_crankcase_obstruction_sweep(
            step_paths,
            config,
            ground_axis_point,
        )
    except Exception as exc:  # The report must preserve a four-way infrastructure outcome.
        infrastructure_reason = _infrastructure_reason(str(exc))
        if infrastructure_reason is None:
            crankcase_report = {
                "status": "not_verifiable",
                "reason": f"crankcase obstruction sweep could not be evaluated: {exc}",
                "pair_results": [],
            }
        else:
            crankcase_report = {
                "status": "not_attempted",
                "reason": infrastructure_reason,
                "pair_results": [],
            }

    deck_check = next(
        (
            check
            for check in production_report.get("checks", [])
            if check.get("check_id") == "piston_crown_vs_cylinder_deck_at_tdc"
        ),
        None,
    )
    conclusive_wrong = (
        production_report.get("verdict") == "verified_wrong"
        or crankcase_report.get("status") == "verified_wrong"
        or (deck_check is not None and deck_check.get("status") == "verified_wrong")
    )
    if infrastructure_reason is not None:
        status = "not_attempted"
        reason = infrastructure_reason
    elif conclusive_wrong:
        status = "verified_wrong"
        wrong_pairs = [
            result["pair_id"]
            for result in [
                *production_report.get("pair_results", []),
                *crankcase_report.get("pair_results", []),
            ]
            if result.get("status") == "verified_wrong"
        ]
        reason = "720-degree production sweep found interference"
        if wrong_pairs:
            reason += ": " + ", ".join(wrong_pairs)
        if deck_check is not None and deck_check.get("status") == "verified_wrong":
            reason += "; piston crown crosses the measured cylinder-deck plane"
    elif (
        production_report.get("verdict") != "verified_correct"
        or crankcase_report.get("status") != "verified_correct"
    ):
        status = "not_verifiable"
        reason = "one or more between-sample intervals could not be certified clear"
    elif minimum_deck_clearance_mm is None:
        status = "not_verifiable"
        reason = (
            "the sweep is clear at the zero-penetration baseline, but no host-owned positive "
            "minimum deck-clearance requirement was supplied"
        )
    else:
        status = "verified_correct"
        reason = "all included obstruction pairs are continuously certified clear for 720 degrees"

    return {
        "check_id": CHECK_FULL_CYCLE,
        "status": status,
        "reason": reason,
        "measured": {
            "dimensions_from_measured_relations": dimensions,
            "minimum_deck_clearance_requirement_mm": minimum_deck_clearance_mm,
            "sweep_baseline_mm": sweep_requirement,
            "sweep_baseline_basis": (
                "host-owned requirement"
                if minimum_deck_clearance_mm is not None
                else "0 mm non-penetration baseline; may establish wrong, never a pass"
            ),
            "included_step_solids": list(ALL_RETAINED_PART_IDS),
            "moving_step_solids": list(CRANKCASE_MOVING_PART_IDS),
            "grounded_obstruction_step_solids": ["cylinder_liner", "crankcase"],
            "not_included": [
                "valve train (not present in retained manifest)",
                "cylinder head and all other non-retained engine parts",
            ],
            "valve_train_present": False,
            "production_five_part_report": production_report,
            "production_crankcase_obstruction_report": crankcase_report,
        },
    }


def main() -> int:
    args = _parse_args()
    started = time.time()
    manifest_path = args.manifest.resolve()
    output_path = args.output.resolve()
    brief_path = args.brief.resolve()
    try:
        crank_journal_basic_diameter_mm = _rod_journal_basic_diameter_from_brief(
            brief_path
        )
        brief_error = None
    except ValueError as exc:
        crank_journal_basic_diameter_mm = None
        brief_error = str(exc)
    manifest_bytes = manifest_path.read_bytes()
    retained = json.loads(manifest_bytes)
    expected_hashes = {
        item["component_id"]: item["artifact_sha256"]
        for item in retained["artifacts"]
    }
    missing_components = sorted(set(ALL_RETAINED_PART_IDS) - set(expected_hashes))
    step_paths = {
        component_id: manifest_path.parent / component_id / f"{component_id}.step"
        for component_id in ALL_RETAINED_PART_IDS
    }
    missing_files = sorted(
        str(path) for path in step_paths.values() if not path.is_file()
    )
    source_paths = tuple(
        Path(module.__file__).resolve()
        for module in (
            engine_mating_module,
            mating_manifest_module,
            motion_sweep_module,
            mobility_module,
        )
    )
    watched_paths = (manifest_path, brief_path, *step_paths.values(), *source_paths)
    initial_states = {str(path): _file_state(path) for path in watched_paths if path.exists()}

    artifact_results: dict[str, Any] = {}
    parts: dict[str, AssemblyPart] = {}
    for component_id, path in step_paths.items():
        if not path.is_file():
            continue
        payload = path.read_bytes()
        actual_hash = _sha256(payload)
        expected_hash = expected_hashes.get(component_id)
        artifact_results[component_id] = {
            "path": str(path),
            "expected_sha256": expected_hash,
            "actual_sha256": actual_hash,
            "size_bytes": len(payload),
            "matches_manifest": actual_hash == expected_hash,
        }
        if expected_hash is not None:
            parts[component_id] = AssemblyPart(
                component_id,
                actual_hash,
                artifact_path=str(path.resolve()),
            )

    missing_reason = None
    if missing_components or missing_files:
        missing_reason = "missing required retained inputs"
        if missing_components:
            missing_reason += f"; manifest components: {missing_components}"
        if missing_files:
            missing_reason += f"; STEP files: {missing_files}"
    elif any(not result["matches_manifest"] for result in artifact_results.values()):
        missing_reason = "one or more retained STEP hashes do not match the manifest"
    if brief_error is not None:
        missing_reason = (
            f"{missing_reason}; {brief_error}"
            if missing_reason is not None
            else f"not verifiable: {brief_error}"
        )

    recomposition: dict[str, Any] = {}
    binding_details: dict[str, Any] = {}
    if missing_reason is None:
        if crank_journal_basic_diameter_mm is None:
            raise AssertionError("validated brief diameter is unexpectedly absent")
        try:
            recomposed, recomposition_details = _measure_and_recompose(
                parts,
                crank_journal_basic_diameter_mm=crank_journal_basic_diameter_mm,
            )
            recomposition = {
                **recomposition_details,
                "canonical_sha256": recomposed["canonical_sha256"],
                "matches_retained_manifest": recomposed == retained,
            }
            binding = verify_mating_set_binding(
                retained,
                expected_artifact_sha256=expected_hashes,
            )
            motion_prerequisite = verify_mating_set_for_motion(
                retained,
                expected_artifact_sha256=expected_hashes,
            )
            binding_details = {
                "binding_status": _enum_value(binding.status),
                "binding_reason": binding.reason,
                "motion_prerequisite_status": _enum_value(motion_prerequisite.status),
                "motion_prerequisite_reason": motion_prerequisite.reason,
            }
            if recomposed != retained:
                missing_reason = "production remeasurement does not reproduce the retained manifest"
            elif _enum_value(binding.status) != "verified_correct":
                missing_reason = binding.reason or "manifest binding is not verified"
            elif _enum_value(motion_prerequisite.status) != "verified_correct":
                missing_reason = (
                    motion_prerequisite.reason
                    or "measured motion prerequisites are not verified"
                )
        except Exception as exc:
            infrastructure = _infrastructure_reason(str(exc))
            if infrastructure is not None:
                missing_reason = infrastructure
            else:
                missing_reason = f"production remeasurement failed: {exc}"

    if missing_reason is None:
        mobility = _run_mobility(retained)
        motion = _run_motion(
            retained,
            step_paths,
            args.minimum_deck_clearance_mm,
        )
    else:
        infrastructure = _infrastructure_reason(missing_reason)
        status = "not_attempted" if infrastructure is not None else "not_verifiable"
        mobility = {
            "check_id": CHECK_MOBILITY,
            "status": status,
            "reason": missing_reason,
            "measured": {},
        }
        motion = {
            "check_id": CHECK_FULL_CYCLE,
            "status": status,
            "reason": missing_reason,
            "measured": {
                "included_step_solids": sorted(artifact_results),
                "not_included": sorted(set(ALL_RETAINED_PART_IDS) - set(artifact_results)),
            },
        }

    final_states = {str(path): _file_state(path) for path in watched_paths if path.exists()}
    changed_during_run = sorted(
        path
        for path, initial in initial_states.items()
        if final_states.get(path) != initial
    )
    if manifest_path.read_bytes() != manifest_bytes:
        changed_during_run.append(str(manifest_path))
    changed_during_run = sorted(set(changed_during_run))
    if changed_during_run:
        race_reason = (
            "inputs or production seams changed during verification; rerun required: "
            + ", ".join(changed_during_run)
        )
        for check in (mobility, motion):
            check["status"] = "not_attempted"
            check["reason"] = race_reason

    report = {
        "contract_version": "lattice.phase-d-engine-verification/1",
        "manifest_path": str(manifest_path),
        "brief_binding": {
            "path": str(brief_path),
            "rod_journal_basic_diameter_mm": crank_journal_basic_diameter_mm,
            "error": brief_error,
        },
        "manifest_sha256": retained.get("canonical_sha256"),
        "retained_manifest_file_sha256": _sha256(manifest_bytes),
        "elapsed_seconds": time.time() - started,
        "artifact_bindings": artifact_results,
        "production_recomposition": recomposition,
        "production_binding": binding_details,
        "race_check": {
            "changed_during_run": changed_during_run,
            "initial_file_states": initial_states,
            "final_file_states": final_states,
        },
        "checks": {
            CHECK_MOBILITY: mobility,
            CHECK_FULL_CYCLE: motion,
        },
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
