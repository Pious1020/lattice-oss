#!/usr/bin/env python3
"""Analyze dimensional closure from a retained Phase D report and its STEP solids.

This script consumes the production sweep report. It does not repeat the 720-degree
collision sweep. It adds deterministic assembly-level arithmetic and solid envelope
measurements that the mating manifest currently omits.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import cadquery as cq

TARGET_MANIFEST_SHA256 = "0a23dbcde21c051278e31eaa099f00aaafa250eeaaf41b7dbeabfa268fe6fef0"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Override the manifest path recorded in the production report.",
    )
    parser.add_argument(
        "--expected-manifest-sha256",
        default=TARGET_MANIFEST_SHA256,
        help="Fail unless the retained manifest has this canonical identity.",
    )
    parser.add_argument(
        "--minimum-deck-clearance-mm",
        type=float,
        default=None,
        help="Optional brief-owned positive crown-to-deck clearance.",
    )
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relation(manifest: dict[str, Any], relation_id: str) -> dict[str, Any]:
    relations = [
        manifest["ground_relation"],
        manifest["deck_relation"],
        *manifest["placement_relations"],
    ]
    return next(item for item in relations if item["id"] == relation_id)


def _quantity(manifest: dict[str, Any], relation_id: str, quantity_id: str) -> float:
    relation = _relation(manifest, relation_id)
    return float(next(item["value"] for item in relation["quantities"] if item["id"] == quantity_id))


def _feature(manifest: dict[str, Any], component_id: str, feature_id: str) -> dict[str, Any]:
    return next(
        item
        for item in manifest["measured_features"]
        if (item["component_id"], item["feature_id"]) == (component_id, feature_id)
    )


def _fit(manifest: dict[str, Any], interface_id: str) -> dict[str, Any]:
    return next(item for item in manifest["fit_verdicts"] if item["check_id"].endswith(interface_id))


def _pair(report: dict[str, Any], pair_id: str) -> dict[str, Any]:
    motion = report["checks"]["chk-engine-full-cycle-motion"]["measured"]
    pairs = motion["production_five_part_report"]["pair_results"]
    return next(item for item in pairs if item["pair_id"] == pair_id)


def _load_bound_shape(path: Path, expected_sha256: str) -> cq.Shape:
    if _sha256(path) != expected_sha256:
        raise ValueError(f"{path}: STEP hash does not match retained manifest")
    shape = cq.importers.importStep(str(path)).val()
    solids = shape.Solids()
    if not solids or any(not solid.isValid() for solid in solids):
        raise ValueError(f"{path}: STEP has no valid retained solid")
    return shape


def _parallel(left: tuple[float, float, float], right: tuple[float, float, float]) -> bool:
    left_length = math.sqrt(sum(value * value for value in left))
    right_length = math.sqrt(sum(value * value for value in right))
    dot = sum(a * b for a, b in zip(left, right, strict=True)) / (left_length * right_length)
    return math.isclose(abs(dot), 1.0, rel_tol=0.0, abs_tol=1e-7)


def _cylinders(shape: cq.Shape) -> list[dict[str, Any]]:
    measured: list[dict[str, Any]] = []
    for face in shape.Faces():
        if face.geomType() != "CYLINDER":
            continue
        cylinder = face._geomAdaptor().Cylinder()
        axis = cylinder.Axis()
        location = axis.Location()
        direction = axis.Direction()
        measured.append(
            {
                "diameter_mm": 2.0 * float(cylinder.Radius()),
                "radius_mm": float(cylinder.Radius()),
                "axis_point_mm": (
                    float(location.X()),
                    float(location.Y()),
                    float(location.Z()),
                ),
                "axis_direction": (
                    float(direction.X()),
                    float(direction.Y()),
                    float(direction.Z()),
                ),
                "area_mm2": float(face.Area()),
            }
        )
    return measured


def _radial_support_about_axis(
    cylinders: list[dict[str, Any]],
    *,
    reference_axis: tuple[float, float, float],
    reference_point: tuple[float, float, float],
) -> float:
    candidates = []
    for item in cylinders:
        if not _parallel(item["axis_direction"], reference_axis):
            continue
        offset = tuple(
            item["axis_point_mm"][index] - reference_point[index] for index in range(3)
        )
        along = sum(offset[index] * reference_axis[index] for index in range(3))
        perpendicular = tuple(
            offset[index] - along * reference_axis[index] for index in range(3)
        )
        candidates.append(math.sqrt(sum(value * value for value in perpendicular)) + item["radius_mm"])
    if not candidates:
        raise ValueError("solid has no cylindrical support parallel to its measured axis")
    return max(candidates)


def _outer_boss_radius(
    cylinders: list[dict[str, Any]],
    *,
    axis_point: tuple[float, float, float],
    axis_direction: tuple[float, float, float],
) -> float:
    candidates = []
    for item in cylinders:
        if not _parallel(item["axis_direction"], axis_direction):
            continue
        offset = math.dist(item["axis_point_mm"], axis_point)
        if offset <= 1e-6:
            candidates.append(item["radius_mm"])
    if not candidates:
        raise ValueError("solid has no cylindrical boss on the measured joint axis")
    return max(candidates)


def _artifact_map(manifest: dict[str, Any]) -> dict[str, str]:
    return {item["component_id"]: item["artifact_sha256"] for item in manifest["artifacts"]}


def analyze(
    report_path: Path,
    manifest_path: Path,
    *,
    expected_manifest_sha256: str,
    minimum_deck_clearance_mm: float | None,
) -> dict[str, Any]:
    report = json.loads(report_path.read_text())
    manifest = json.loads(manifest_path.read_text())
    if manifest["canonical_sha256"] != expected_manifest_sha256:
        raise ValueError(
            "retained manifest identity mismatch: "
            f"{manifest['canonical_sha256']} != {expected_manifest_sha256}"
        )
    if report["manifest_sha256"] != manifest["canonical_sha256"]:
        raise ValueError("production report and retained manifest identities differ")
    if not report["production_recomposition"]["matches_retained_manifest"]:
        raise ValueError("production report did not reproduce the retained manifest")
    if report["race_check"]["changed_during_run"]:
        raise ValueError("production report observed inputs changing during verification")
    if minimum_deck_clearance_mm is not None and (
        not math.isfinite(minimum_deck_clearance_mm) or minimum_deck_clearance_mm < 0.0
    ):
        raise ValueError("minimum deck clearance must be finite and non-negative")

    artifacts = _artifact_map(manifest)
    root = manifest_path.parent
    step_paths = {
        component_id: root / component_id / f"{component_id}.step"
        for component_id in artifacts
    }
    shapes = {
        component_id: _load_bound_shape(step_paths[component_id], digest)
        for component_id, digest in artifacts.items()
    }

    bore_basic = float(
        next(
            item["basic_size_mm"]
            for item in manifest["size_facts"]
            if item["id"] == "piston-cylinder-basic-diameter"
        )
    )
    throw = _quantity(manifest, "crank-throw", "throw_mm")
    rod_length = _quantity(manifest, "connecting-rod-centre-distance", "centre_distance_mm")
    pin_height = _quantity(manifest, "piston-pin-axis-height", "pin_axis_height_mm")
    deck = _quantity(manifest, "cylinder-deck-to-crank-main-axis", "deck_height_mm")
    stroke = 2.0 * throw
    piston_outer = _feature(manifest, "piston", "outer_diameter")
    piston_open_end = min(float(item[0]) for item in piston_outer["axial_intervals_mm"])
    piston_crown = float(shapes["piston"].BoundingBox().zmax)
    piston_overall_height = piston_crown - piston_open_end
    crown_above_pin = piston_crown - (piston_open_end + pin_height)
    liner_length = float(shapes["cylinder_liner"].BoundingBox().zlen)
    liner_top = deck
    liner_bottom = liner_top - liner_length

    crank_main = _feature(manifest, "crankshaft_throw", "main_journal")
    crank_axis = tuple(float(item) for item in crank_main["axis"])
    crank_axis_point = tuple(float(item) for item in crank_main["axis_offset_mm"])
    crank_swing_radius = _radial_support_about_axis(
        _cylinders(shapes["crankshaft_throw"]),
        reference_axis=crank_axis,
        reference_point=crank_axis_point,
    )
    rod_big = _feature(manifest, "connecting_rod", "big_end_bore")
    rod_big_axis = tuple(float(item) for item in rod_big["axis"])
    rod_big_point = tuple(float(item) for item in rod_big["axis_offset_mm"])
    rod_big_outer_radius = _outer_boss_radius(
        _cylinders(shapes["connecting_rod"]),
        axis_point=rod_big_point,
        axis_direction=rod_big_axis,
    )
    conservative_rod_lower_swing_radius = throw + rod_big_outer_radius
    liner_bore_radius = _feature(manifest, "cylinder_liner", "cylinder_bore")["diameter_mm"] / 2.0

    required_deck_zero = throw + rod_length + crown_above_pin
    required_deck_declared = (
        required_deck_zero + minimum_deck_clearance_mm
        if minimum_deck_clearance_mm is not None
        else None
    )
    corrected_reference_deck = required_deck_declared or required_deck_zero
    corrected_liner_bottom = corrected_reference_deck - liner_length

    crank_clear_bottom = crank_swing_radius
    rod_clear_bottom = conservative_rod_lower_swing_radius
    crank_required_deck = liner_length + crank_clear_bottom
    rod_required_deck = liner_length + rod_clear_bottom

    pin_bdc = rod_length - throw
    pin_tdc = rod_length + throw
    open_end_bdc = pin_bdc - pin_height
    open_end_tdc = pin_tdc - pin_height
    crown_bdc = pin_bdc + crown_above_pin
    crown_tdc = pin_tdc + crown_above_pin

    outer_intervals = sorted(
        (float(lower), float(upper)) for lower, upper in piston_outer["axial_intervals_mm"]
    )
    ring_grooves = [
        (left[1], right[0])
        for left, right in zip(outer_intervals, outer_intervals[1:], strict=False)
        if right[0] > left[1] + 1e-7
    ]
    ring_pack_open_end = (
        (min(item[0] for item in ring_grooves), max(item[1] for item in ring_grooves))
        if ring_grooves
        else None
    )
    ring_pack_positions: dict[str, list[float]] | None = None
    if ring_pack_open_end is not None:
        relative_to_pin = (
            ring_pack_open_end[0] - pin_height,
            ring_pack_open_end[1] - pin_height,
        )
        ring_pack_positions = {
            "source_from_open_end_mm": list(ring_pack_open_end),
            "relative_to_pin_axis_mm": list(relative_to_pin),
            "at_bdc_mm": [pin_bdc + relative_to_pin[0], pin_bdc + relative_to_pin[1]],
            "at_tdc_mm": [pin_tdc + relative_to_pin[0], pin_tdc + relative_to_pin[1]],
        }

    rod_fit = _fit(manifest, "rod-big-end-to-crank-journal")
    fit_observed = rod_fit["observed"]
    piston_liner = _pair(report, "piston_vs_cylinder_liner")
    rod_liner = _pair(report, "rod_shank_vs_cylinder_skirt")
    crank_liner = _pair(report, "crankshaft_vs_cylinder_skirt")

    return {
        "contract_version": "lattice.engine-dimensional-closure-analysis/1",
        "evidence": {
            "production_report": str(report_path.resolve()),
            "retained_manifest": str(manifest_path.resolve()),
            "manifest_sha256": manifest["canonical_sha256"],
            "production_recomposition_matches": True,
            "race_check_changed_during_run": [],
            "artifact_sha256_matches": True,
            "collision_measurements_reused_not_recomputed": True,
        },
        "measured_dimensions_mm": {
            "bore_basic": bore_basic,
            "crank_throw": throw,
            "stroke": stroke,
            "rod_centres": rod_length,
            "piston_pin_axis_from_open_end": pin_height,
            "piston_overall_height": piston_overall_height,
            "piston_crown_above_pin_axis": crown_above_pin,
            "deck_height": deck,
            "liner_length": liner_length,
            "liner_top": liner_top,
            "liner_bottom": liner_bottom,
            "liner_bore_radius": liner_bore_radius,
            "crank_swept_radial_support": crank_swing_radius,
            "rod_big_end_outer_radius": rod_big_outer_radius,
            "conservative_rod_lower_swing_radius": conservative_rod_lower_swing_radius,
        },
        "deck_closure": {
            "relation": "D >= r + l + (H_p - h_p) + C_min",
            "zero_penetration_required_deck_mm": required_deck_zero,
            "brief_owned_minimum_clearance_mm": minimum_deck_clearance_mm,
            "required_deck_with_declared_clearance_mm": required_deck_declared,
            "current_deck_mm": deck,
            "current_zero_baseline_shortfall_mm": required_deck_zero - deck,
            "pin_bdc_mm": pin_bdc,
            "pin_tdc_mm": pin_tdc,
            "piston_open_end_bdc_mm": open_end_bdc,
            "piston_open_end_tdc_mm": open_end_tdc,
            "piston_crown_bdc_mm": crown_bdc,
            "piston_crown_tdc_mm": crown_tdc,
        },
        "liner_crank_closure": {
            "relation": "B_liner >= R_crank + C_crank_liner when radial swept sets overlap",
            "radial_overlap_mm": crank_swing_radius - liner_bore_radius,
            "required_liner_bottom_zero_clearance_mm": crank_clear_bottom,
            "current_liner_bottom_mm": liner_bottom,
            "current_bottom_shortfall_mm": crank_clear_bottom - liner_bottom,
            "maximum_liner_length_at_current_deck_mm": deck - crank_clear_bottom,
            "minimum_deck_for_current_liner_length_mm": crank_required_deck,
            "liner_bottom_at_deck_closure_mm": corrected_liner_bottom,
            "axial_margin_at_deck_closure_mm": corrected_liner_bottom - crank_clear_bottom,
            "production_collision": crank_liner,
        },
        "liner_rod_closure": {
            "relation": "B_liner >= r + R_rod_big + C_rod_liner (conservative sufficient bound)",
            "required_liner_bottom_zero_clearance_mm": rod_clear_bottom,
            "current_liner_bottom_mm": liner_bottom,
            "current_bottom_shortfall_mm": rod_clear_bottom - liner_bottom,
            "maximum_liner_length_at_current_deck_mm": deck - rod_clear_bottom,
            "minimum_deck_for_current_liner_length_mm": rod_required_deck,
            "liner_bottom_at_deck_closure_mm": corrected_liner_bottom,
            "axial_margin_at_deck_closure_mm": corrected_liner_bottom - rod_clear_bottom,
            "production_collision": rod_liner,
        },
        "piston_liner_axial_engagement": {
            "current_liner_top_mm": liner_top,
            "current_minimum_open_end_gap_at_bdc_mm": open_end_bdc - liner_top,
            "current_open_end_gap_at_tdc_mm": open_end_tdc - liner_top,
            "ring_pack_positions": ring_pack_positions,
            "production_pair_result": piston_liner,
            "interpretation": (
                "The reported positive margin is axial separation: the piston open end remains "
                "above the liner top for the entire cycle. It is not radial running clearance."
            ),
        },
        "rod_journal_basic_size_closure": {
            "relation": (
                "selected bore nominal == selected shaft nominal == host basic size; measured "
                "bore and shaft must each lie in the host-derived ISO zones"
            ),
            "host_basic_size_mm": float(fit_observed["basic_size_mm"]),
            "measured_rod_bore_mm": float(fit_observed["measured_hole_diameter_mm"]),
            "measured_crank_journal_mm": float(fit_observed["measured_shaft_diameter_mm"]),
            "measured_clearance_mm": float(fit_observed["measured_clearance_mm"]),
            "hole_limits_mm": fit_observed["hole_limits_mm"],
            "shaft_limits_mm": fit_observed["shaft_limits_mm"],
            "retained_pair_status": rod_fit["status"],
        },
    }


def main() -> int:
    args = _parse_args()
    report_path = args.report.resolve()
    report = json.loads(report_path.read_text())
    manifest_path = (
        args.manifest.resolve()
        if args.manifest is not None
        else Path(report["manifest_path"]).resolve()
    )
    result = analyze(
        report_path,
        manifest_path,
        expected_manifest_sha256=args.expected_manifest_sha256,
        minimum_deck_clearance_mm=args.minimum_deck_clearance_mm,
    )
    payload = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.resolve().write_text(payload)
    print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
