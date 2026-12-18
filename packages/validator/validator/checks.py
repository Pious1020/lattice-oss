"""Deterministic validation checks (lattice_ops/VALIDATION.md). Zero AI.

Each check: pure function (ctx: CheckContext) -> list[ValidationResult].
ctx carries state slices + geometry facts (ADR-009); checks never touch a CAD kernel.

Result IDs are assigned by the suite runner.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bom import (
    FastenerStandardsError,
    JointStack,
    get_clearance,
    get_recess,
    required_length,
)
from assembly_graph.patterns import expand_pattern
from design_state import (
    PROCESS_MIN_WALL_MM,
    Component,
    Interface,
    PartSpec,
    ValidationResult,
)

from design_state.wall_scopes import EXACT_GLOBAL_WALL_SCOPES

from .measured import measured_geometry, measured_geometry_for_component


@dataclass
class CheckContext:
    spec: PartSpec | None = None
    component: Component | None = None
    interfaces: dict[str, Interface] = field(default_factory=dict)
    facts: dict[str, Any] = field(default_factory=dict)  # cad-runner geometry facts
    geometry_evidence: dict[str, Any] = field(default_factory=dict)
    cad_status: str = "ok"  # CadResult.status
    cad_error: str | None = None
    fasteners: list[Component] = field(default_factory=list)
    joint_stacks: dict[str, JointStack] = field(default_factory=dict)  # fastener id -> stack
    pending_dirty: set[str] = field(default_factory=set)
    dirty_upstream: bool = False


def _res(check: str, severity: str, status: str, target: dict[str, str],
         measured: dict[str, Any], message: str, fix: str | None = None) -> ValidationResult:
    return ValidationResult(
        id="vr-pending", check=check, severity=severity, status=status,
        target=target, measured=measured, message=message, suggested_fix=fix,
    )


def _target(ctx: CheckContext) -> dict[str, str]:
    if ctx.component:
        return {"component": ctx.component.id}
    if ctx.spec:
        return {"part_spec": ctx.spec.id}
    return {}


def _finite_scalar(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


# ------------------------------------------------------------------ hard checks


def chk_cad_exec(ctx: CheckContext) -> list[ValidationResult]:
    ok = ctx.cad_status == "ok"
    return [_res(
        "chk-cad-exec", "hard", "pass" if ok else "fail", _target(ctx),
        {"status": ctx.cad_status},
        "CAD script executed" if ok else f"CAD execution failed: {ctx.cad_error}",
    )]


def chk_solid(ctx: CheckContext) -> list[ValidationResult]:
    evidence = measured_geometry(ctx)
    if evidence.usable:
        assert evidence.facts is not None
        facts = evidence.facts
        ok = (
            facts.get("solid_count") == 1
            and facts.get("is_valid") is True
            and isinstance(facts.get("volume_mm3"), (int, float))
            and not isinstance(facts.get("volume_mm3"), bool)
            and math.isfinite(facts["volume_mm3"])
            and facts["volume_mm3"] > 0.0
        )
        status = "pass" if ok else "fail"
        message = (
            "hash-bound STEP contains one valid watertight solid"
            if ok
            else "hash-bound STEP is not one valid positive-volume solid"
        )
        measured = {
            key: facts.get(key)
            for key in ("solid_count", "is_valid", "volume_mm3", "solid_policy")
        }
        measured.update(
            {
                "artifact_sha256": evidence.artifact_sha256,
                "measurement_method_version": facts.get(
                    "measurement_method_version"
                ),
            }
        )
    elif evidence.status == "execution_error":
        status = "execution_error"
        message = f"STEP solid measurement failed: {evidence.error}"
        measured = {"measurement_error": evidence.error}
    else:
        legacy = ctx.facts
        legacy_failure = (
            "solid_count" in legacy
            and (
                legacy.get("solid_count") != 1
                or legacy.get("is_valid") is not True
                or isinstance(legacy.get("volume_mm3"), bool)
                or not isinstance(legacy.get("volume_mm3"), (int, float))
                or not math.isfinite(legacy["volume_mm3"])
                or legacy["volume_mm3"] <= 0.0
            )
        )
        status = "fail" if legacy_failure else "not_evaluated"
        message = (
            "legacy geometry facts prove the part is not one valid solid"
            if legacy_failure
            else "solid validity lacks hash-bound STEP measurement evidence"
        )
        measured = {
            **{
                key: legacy.get(key)
                for key in ("solid_count", "is_valid", "volume_mm3")
            },
            "evidence_scope": "legacy_unbound_failure_only",
        }
    return [_res(
        "chk-solid", "hard", status, _target(ctx), measured, message,
    )]


def chk_export(ctx: CheckContext) -> list[ValidationResult]:
    from pathlib import Path

    exports = ctx.facts.get("exports", {})
    missing = [k for k in ("step", "stl") if not (exports.get(k) and Path(exports[k]).exists()
                                                  and Path(exports[k]).stat().st_size > 0)]
    ok = not missing
    return [_res(
        "chk-export", "hard", "pass" if ok else "fail", _target(ctx),
        {"exports": exports, "missing": missing},
        "STEP+STL exported" if ok else f"missing exports: {missing}",
    )]


def chk_interfaces_realized(ctx: CheckContext) -> list[ValidationResult]:
    """Every geometry-backed must-satisfy interface is realized.

    Hole/boss interfaces require clear bores with surrounding wall material;
    connector interfaces require a measured open window for the plug envelope.
    """
    out = []
    legacy_probes = [
        probe
        for probe in ctx.facts.get("hole_probes", [])
        if isinstance(probe, dict) and isinstance(probe.get("id"), str)
    ]
    evidence = measured_geometry(ctx)
    for ifc_id in (ctx.spec.must_satisfy_interfaces if ctx.spec else []):
        ifc = ctx.interfaces.get(ifc_id)
        if ifc is None or ifc.kind not in (
            "hole_pattern",
            "boss_pattern",
            "connector_keepout",
        ):
            continue
        if evidence.status == "execution_error":
            out.append(
                _res(
                    "chk-interfaces-realized",
                    "hard",
                    "execution_error",
                    {"interface": ifc_id},
                    {"measurement_error": evidence.error},
                    f"{ifc_id} measurement failed: {evidence.error}",
                )
            )
            continue
        probe_prefix = f"{ifc_id}-"
        ifc_probes = [
            probe
            for probe in legacy_probes
            if probe["id"].startswith(probe_prefix)
            and probe["id"][len(probe_prefix) :].isdecimal()
        ]
        bad: list[dict[str, Any]] = []
        if ifc.kind == "connector_keepout":
            connector_hash = (
                ifc_probes[0].get("artifact_sha256")
                if len(ifc_probes) == 1
                else None
            )
            if not ifc_probes:
                status = "not_evaluated"
                message = f"interface {ifc_id} lacks an executed connector-opening probe"
            elif (
                len(ifc_probes) != 1
                or ifc_probes[0].get("id") != f"{ifc_id}-0"
                or ifc_probes[0].get("error")
                or ifc_probes[0].get("kind") != "cutout_open"
                or ifc_probes[0].get("clear") is not True
                or ifc_probes[0].get("opening_clear") is not True
                or ifc_probes[0].get("within_wall_bounds") is not True
                or ifc_probes[0].get("surrounding_material_present") is not True
                or not isinstance(connector_hash, str)
                or len(connector_hash) != 64
                or any(character not in "0123456789abcdef" for character in connector_hash)
            ):
                bad = ifc_probes
                status = "fail"
                message = f"interface {ifc_id} has malformed or obstructed connector-opening evidence"
            elif not evidence.usable:
                status = "not_evaluated"
                message = f"interface {ifc_id} lacks hash-bound STEP evidence"
            elif connector_hash != evidence.artifact_sha256:
                bad = ifc_probes
                status = "fail"
                message = f"interface {ifc_id} connector probe is bound to a different STEP artifact"
            else:
                status = "pass"
                message = f"interface {ifc_id} realized by an executed clear connector-opening probe"
            fix = "regenerate the wall cutout to clear the required connector opening"
        else:
            measured_probes = evidence.hole_probe_results(ifc_id)
            expected_count = len(_pattern_hole_positions(ifc.spec))
            if measured_probes:
                bad = [
                    probe
                    for probe in measured_probes
                    if probe.get("matched") is not True
                    or not isinstance(probe.get("actual"), dict)
                    or probe["actual"].get("is_internal") is not True
                    or probe["actual"].get("through") is not True
                ]
                count_ok = len(measured_probes) == expected_count
                ok = not bad and count_ok
                status = "pass" if ok else "fail"
                message = (
                    f"interface {ifc_id} realized by {expected_count} measured STEP bore(s)"
                    if ok
                    else f"interface {ifc_id} measured bore pattern is incomplete or obstructed"
                )
                ifc_probes = measured_probes
            else:
                bad = [
                    probe
                    for probe in ifc_probes
                    if probe.get("error")
                    or not (probe.get("clear") and probe.get("has_wall"))
                ]
                if bad:
                    status = "fail"
                    message = f"interface {ifc_id} has {len(bad)} legacy obstruction failure(s)"
                else:
                    status = "not_evaluated"
                    message = f"interface {ifc_id} lacks measured STEP bore evidence"
            fix = "regenerate part: hole positions/diameters must match interface spec"
        out.append(_res(
            "chk-interfaces-realized", "hard", status,
            {"interface": ifc_id},
            {
                "probes": len(ifc_probes),
                "probe_results": ifc_probes,
                "failing": bad,
                "artifact_sha256": evidence.artifact_sha256,
            },
            message,
            fix if status == "fail" else None,
        ))
    return out


def _pattern_hole_positions(spec: dict[str, Any]) -> list[tuple[float, float, float]]:
    """Hole centers from the shared canonical pattern expander."""

    z = spec.get("z_mm", 0.0)
    return [(x, y, z) for x, y in expand_pattern(spec)]


def chk_edge_distance(ctx: CheckContext) -> list[ValidationResult]:
    """Measured hole edges must clear the measured STEP boundary."""
    out = []
    if not ctx.spec:
        return out
    evidence = measured_geometry(ctx)
    measured_bbox = evidence.axis_aligned_bounds()
    legacy_bbox = ctx.facts.get("bbox_mm")
    for ifc_id in ctx.spec.must_satisfy_interfaces:
        ifc = ctx.interfaces.get(ifc_id)
        if ifc is None or ifc.kind not in ("hole_pattern", "boss_pattern"):
            continue
        declared_dia = ifc.spec.get("hole_dia_mm")
        if declared_dia is None:
            continue
        if evidence.status == "execution_error":
            out.append(
                _res(
                    "chk-edge-distance",
                    "hard",
                    "execution_error",
                    {"interface": ifc_id},
                    {"measurement_error": evidence.error},
                    "edge distance could not be measured from STEP",
                )
            )
            continue
        measured_probes = evidence.hole_probe_results(ifc_id)
        has_hash_bound_probe_attempts = measured_bbox is not None and bool(measured_probes)
        bb = measured_bbox if has_hash_bound_probe_attempts else legacy_bbox
        if not isinstance(bb, dict):
            out.append(
                _res(
                    "chk-edge-distance",
                    "hard",
                    "not_evaluated",
                    {"interface": ifc_id},
                    {},
                    "no measured STEP boundary is available",
                )
            )
            continue
        positions: list[tuple[float, float, float, float]] = []
        expected_failure_only_positions: list[tuple[float, float, float, float]] = []
        if has_hash_bound_probe_attempts:
            for probe in measured_probes:
                actual = probe.get("actual")
                center = actual.get("center_mm") if isinstance(actual, dict) else None
                diameter = (
                    actual.get("diameter_mm") if isinstance(actual, dict) else None
                )
                if (
                    probe.get("matched") is True
                    and isinstance(center, list)
                    and len(center) == 3
                    and isinstance(diameter, (int, float))
                    and not isinstance(diameter, bool)
                    and math.isfinite(diameter)
                ):
                    positions.append(
                        (float(center[0]), float(center[1]), float(center[2]), float(diameter))
                    )
                    continue
                expected_center = probe.get("expected_center_mm")
                expected_diameter = probe.get("expected_diameter_mm")
                if (
                    probe.get("matched") is False
                    and isinstance(expected_center, list)
                    and len(expected_center) == 3
                    and all(_finite_scalar(value) for value in expected_center)
                    and _finite_scalar(expected_diameter)
                ):
                    expected_failure_only_positions.append(
                        (
                            float(expected_center[0]),
                            float(expected_center[1]),
                            float(expected_center[2]),
                            float(expected_diameter),
                        )
                    )
        else:
            positions = [
                (x, y, z, float(declared_dia))
                for x, y, z in _pattern_hole_positions(ifc.spec)
            ]
        violations = []
        for position_scope, candidate_positions in (
            ("measured_actual", positions),
            ("unmatched_expected_failure_only", expected_failure_only_positions),
        ):
            for x, y, _z, diameter in candidate_positions:
                radius = diameter / 2.0
                min_req = max(2.0 * diameter, 4.0)
                edge_dist = min(
                    x - bb["min"][0], bb["max"][0] - x,
                    y - bb["min"][1], bb["max"][1] - y,
                ) - radius
                if edge_dist < min_req - 1e-6:
                    violations.append(
                        {
                            "x_mm": x,
                            "y_mm": y,
                            "diameter_mm": diameter,
                            "edge_distance_mm": round(edge_dist, 3),
                            "required_mm": round(min_req, 3),
                            "position_scope": position_scope,
                        }
                    )
        expected_count = len(_pattern_hole_positions(ifc.spec))
        canonical = (
            measured_bbox is not None
            and len(positions) == expected_count
            and len(measured_probes) == expected_count
        )
        if violations:
            status = "fail"
        elif canonical:
            status = "pass"
        else:
            status = "not_evaluated"
        out.append(_res(
            "chk-edge-distance", "hard", status, {"interface": ifc_id},
            {
                "violations": violations,
                "measured_hole_count": len(positions),
                "unmatched_probe_count": len(expected_failure_only_positions),
                "artifact_sha256": evidence.artifact_sha256,
                "evidence_scope": (
                    "hash_bound_step"
                    if canonical
                    else "hash_bound_unmatched_probe_failure_only"
                    if has_hash_bound_probe_attempts
                    else "legacy_unbound_failure_only"
                ),
            },
            (
                f"{ifc_id} measured holes clear the measured boundary"
                if status == "pass"
                else f"{ifc_id}: {len(violations)} hole(s) too close to the part edge"
                if status == "fail"
                else f"{ifc_id} edge clearance lacks measured hole placement"
            ),
            "move holes inward or shrink hole diameter" if status == "fail" else None,
        ))
    return out


def _interface_radius_mm(ifc: Interface) -> float:
    if ifc.kind == "boss_pattern":
        return float(ifc.spec.get("boss_od_mm", 0.0)) / 2
    return float(ifc.spec.get("hole_dia_mm", 0.0)) / 2


def chk_pattern_collisions(ctx: CheckContext) -> list[ValidationResult]:
    """Detect overlapping actual feature positions across interface patterns.

    This deliberately expands each pattern instead of comparing only their
    origins: two patterns can share an origin yet be separate, or have distinct
    origins while individual members overlap.
    """
    if not ctx.spec:
        return []
    # Separate hole patterns on an adapter plate can intentionally reuse the
    # same drilled holes.  This check protects *independent boss systems*
    # (PCB standoffs versus lid inserts), whose solid bodies cannot share space.
    interfaces = [ctx.interfaces[i] for i in ctx.spec.must_satisfy_interfaces
                  if i in ctx.interfaces and ctx.interfaces[i].kind == "boss_pattern"]
    out: list[ValidationResult] = []
    for index, left in enumerate(interfaces):
        collisions = []
        for right in interfaces[index + 1:]:
            min_distance = _interface_radius_mm(left) + _interface_radius_mm(right)
            for left_point in expand_pattern(left.spec):
                for right_point in expand_pattern(right.spec):
                    distance = ((left_point[0] - right_point[0]) ** 2 +
                                (left_point[1] - right_point[1]) ** 2) ** 0.5
                    if distance + 1e-6 < min_distance:
                        collisions.append({"other_interface": right.id,
                                           "left_mm": list(left_point), "right_mm": list(right_point),
                                           "distance_mm": round(distance, 6),
                                           "required_mm": round(min_distance, 6)})
        out.append(_res(
            "chk-pattern-collisions", "hard", "fail" if collisions else "pass",
            {"interface": left.id}, {"collisions": collisions},
            f"{left.id} feature pattern is clear" if not collisions
            else f"{left.id} overlaps {len(collisions)} feature(s) in another interface pattern",
            None if not collisions else "move one pattern or reduce its feature diameter",
        ))
    return out


def chk_bbox(ctx: CheckContext) -> list[ValidationResult]:
    if not ctx.spec or not ctx.spec.envelope_bbox_mm:
        return []
    env = ctx.spec.envelope_bbox_mm
    evidence = measured_geometry(ctx)
    bb = evidence.axis_aligned_bounds()
    canonical = bb is not None
    if evidence.status == "execution_error":
        return [
            _res(
                "chk-bbox",
                "hard",
                "execution_error",
                _target(ctx),
                {"measurement_error": evidence.error},
                "STEP bounds measurement failed",
            )
        ]
    if bb is None:
        bb = ctx.facts.get("bbox_mm")
    if not isinstance(bb, dict):
        return [
            _res(
                "chk-bbox", "hard", "not_evaluated", _target(ctx), {},
                "no hash-bound STEP bounds are available"
            )
        ]
    tol = 1e-3
    ok = all(bb["min"][i] >= env.min[i] - tol and bb["max"][i] <= env.max[i] + tol for i in range(3))
    status = "pass" if ok and canonical else "fail" if not ok else "not_evaluated"
    return [_res(
        "chk-bbox", "hard", status, _target(ctx),
        {
            "bbox": bb,
            "envelope": {"min": env.min, "max": env.max},
            "tolerance_mm": tol,
            "artifact_sha256": evidence.artifact_sha256,
            "evidence_scope": (
                "hash_bound_step" if canonical else "legacy_unbound_failure_only"
            ),
        },
        (
            "measured STEP is within envelope"
            if status == "pass"
            else "part exceeds spec envelope"
            if status == "fail"
            else "legacy bounds do not establish a measured pass"
        ),
    )]


def chk_screw_length(ctx: CheckContext) -> list[ValidationResult]:
    out = []
    for f in ctx.fasteners:
        fs = f.fastener
        stack = ctx.joint_stacks.get(f.id)
        if fs is None or stack is None:
            out.append(_res("chk-screw-length", "hard", "skip", {"fastener": f.id},
                            {}, "no joint stack provided"))
            continue
        lo, hi = required_length(stack, fs.thread)
        ok = lo <= fs.length_mm <= hi
        fix = None
        if not ok:
            from bom import select_screw_length
            better = select_screw_length(stack, fs.thread)
            fix = f"use {fs.thread}x{better:g}" if better else "redesign joint: no standard length fits"
        out.append(_res(
            "chk-screw-length", "hard", "pass" if ok else "fail", {"fastener": f.id},
            {"length_mm": fs.length_mm, "required_min": round(lo, 2), "required_max": round(hi, 2),
             "grip_mm": stack.grip_mm},
            f"{fs.thread}x{fs.length_mm:g} ok for {stack.grip_mm:g}mm stack" if ok
            else f"{fs.thread}x{fs.length_mm:g} wrong for {stack.grip_mm:g}mm stack "
                 f"(need {lo:.1f}–{hi:.1f}mm)",
            fix,
        ))
    return out


def chk_hole_dia(ctx: CheckContext) -> list[ValidationResult]:
    """Actual STEP bores must match the exact selected fastener fit."""
    out = []
    for f in ctx.fasteners:
        fs = f.fastener
        if fs is None:
            continue
        for ifc_id in fs.through_interfaces:
            ifc = ctx.interfaces.get(ifc_id)
            if ifc is None:
                out.append(
                    _res(
                        "chk-hole-dia",
                        "hard",
                        "not_evaluated",
                        {"fastener": f.id, "interface": ifc_id},
                        {},
                        f"interface {ifc_id} is unavailable",
                    )
                )
                continue
            evidence = measured_geometry_for_component(ctx, ifc.component)
            declared = ifc.spec.get("hole_dia_mm")
            fit = ifc.spec.get("clearance_fit", ifc.spec.get("fit"))
            fit_source = "explicit"
            if fit is None and _finite_scalar(declared) and float(declared) > 0.0:
                exact_matches = []
                for candidate in ("close", "normal", "loose"):
                    try:
                        candidate_diameter = get_clearance(fs.thread, candidate).mm
                    except FastenerStandardsError:
                        break
                    if math.isclose(
                        float(declared),
                        candidate_diameter,
                        rel_tol=0.0,
                        abs_tol=1e-9,
                    ):
                        exact_matches.append(candidate)
                if len(exact_matches) == 1:
                    fit = exact_matches[0]
                    fit_source = "legacy_exact_declared_diameter"
            if fit is None:
                out.append(
                    _res(
                        "chk-hole-dia",
                        "hard",
                        "not_evaluated",
                        {"fastener": f.id, "interface": ifc_id},
                        {
                            "thread": fs.thread,
                            "declared_hole_dia_mm": declared,
                            "fit": None,
                        },
                        "clearance fit is unspecified and cannot be inferred exactly",
                        "declare clearance_fit as close, normal, or loose",
                    )
                )
                continue
            try:
                selected = get_clearance(fs.thread, fit)
            except FastenerStandardsError as exc:
                out.append(
                    _res(
                        "chk-hole-dia",
                        "hard",
                        "unsupported",
                        {"fastener": f.id, "interface": ifc_id},
                        {"thread": fs.thread, "fit": fit},
                        str(exc),
                        "select an explicitly supported fastener and fit",
                    )
                )
                continue
            wanted = selected.mm
            tolerance = ifc.spec.get("diameter_tolerance_mm", 0.15)
            if (
                isinstance(tolerance, bool)
                or not isinstance(tolerance, (int, float))
                or not math.isfinite(tolerance)
                or tolerance < 0.0
            ):
                out.append(
                    _res(
                        "chk-hole-dia",
                        "hard",
                        "fail",
                        {"interface": ifc_id},
                        {"diameter_tolerance_mm": tolerance},
                        "hole diameter tolerance is invalid",
                    )
                )
                continue
            if (
                isinstance(declared, (int, float))
                and not isinstance(declared, bool)
                and math.isfinite(declared)
                and abs(float(declared) - wanted) > float(tolerance)
            ):
                out.append(
                    _res(
                        "chk-hole-dia",
                        "hard",
                        "fail",
                        {"interface": ifc_id},
                        {
                            "declared_hole_dia_mm": float(declared),
                            "selected_hole_dia_mm": wanted,
                            "fit": str(fit),
                            "fit_source": fit_source,
                            "tolerance_mm": float(tolerance),
                            "source_standard": selected.source.designation,
                            "evidence_scope": "declared_design_mismatch",
                        },
                        f"{ifc_id} declaration does not match {fs.thread} {fit} fit",
                        f"set hole_dia_mm to {wanted:g}",
                    )
                )
                continue
            if evidence.status == "execution_error":
                out.append(
                    _res(
                        "chk-hole-dia",
                        "hard",
                        "execution_error",
                        {"interface": ifc_id},
                        {"measurement_error": evidence.error},
                        f"{ifc_id} STEP bore measurement failed",
                    )
                )
                continue
            probes = evidence.hole_probe_results(ifc_id)
            expected_count = len(_pattern_hole_positions(ifc.spec))
            recess_style = ifc.spec.get("recess_style")
            selected_recess = None
            recess_depth_tolerance = ifc.spec.get(
                "recess_depth_tolerance_mm", 0.15
            )
            countersink_angle_tolerance = ifc.spec.get(
                "countersink_angle_tolerance_deg", 0.5
            )
            if recess_style is not None:
                try:
                    selected_recess = get_recess(fs.thread, recess_style)
                except FastenerStandardsError as exc:
                    out.append(
                        _res(
                            "chk-hole-dia",
                            "hard",
                            "unsupported",
                            {"fastener": f.id, "interface": ifc_id},
                            {"thread": fs.thread, "recess_style": recess_style},
                            str(exc),
                            "select a supported recess for the exact fastener",
                        )
                    )
                    continue
                tolerance_errors = {}
                if (
                    not _finite_scalar(recess_depth_tolerance)
                    or float(recess_depth_tolerance) < 0.0
                ):
                    tolerance_errors["recess_depth_tolerance_mm"] = (
                        recess_depth_tolerance
                    )
                if (
                    not _finite_scalar(countersink_angle_tolerance)
                    or float(countersink_angle_tolerance) < 0.0
                ):
                    tolerance_errors["countersink_angle_tolerance_deg"] = (
                        countersink_angle_tolerance
                    )
                if tolerance_errors:
                    out.append(
                        _res(
                            "chk-hole-dia",
                            "hard",
                            "fail",
                            {"fastener": f.id, "interface": ifc_id},
                            tolerance_errors,
                            "recess tolerance is invalid",
                        )
                    )
                    continue
            actuals = [
                probe.get("actual")
                for probe in probes
                if probe.get("matched") is True and isinstance(probe.get("actual"), dict)
            ]
            failures = []
            for actual in actuals:
                reasons = []
                diameter = actual.get("diameter_mm")
                if (
                    not isinstance(diameter, (int, float))
                    or isinstance(diameter, bool)
                    or not math.isfinite(diameter)
                    or abs(float(diameter) - wanted) > float(tolerance)
                ):
                    reasons.append("clearance_diameter")
                if actual.get("through") is not True:
                    reasons.append("not_through")
                if selected_recess is not None:
                    recess = actual.get(selected_recess.style.value)
                    if not isinstance(recess, dict):
                        reasons.append(f"missing_{selected_recess.style.value}")
                    elif selected_recess.style.value == "counterbore":
                        expected_depth = (
                            selected_recess.depth.mm
                            if selected_recess.depth is not None
                            else None
                        )
                        if (
                            not _finite_scalar(recess.get("diameter_mm"))
                            or abs(
                                float(recess["diameter_mm"])
                                - selected_recess.diameter.mm
                            )
                            > float(tolerance)
                            or expected_depth is None
                            or not _finite_scalar(recess.get("depth_mm"))
                            or abs(float(recess["depth_mm"]) - expected_depth)
                            > float(recess_depth_tolerance)
                        ):
                            reasons.append("counterbore_dimensions")
                    elif (
                        not _finite_scalar(recess.get("major_diameter_mm"))
                        or abs(
                            float(recess["major_diameter_mm"])
                            - selected_recess.diameter.mm
                        )
                        > float(tolerance)
                        or not _finite_scalar(recess.get("included_angle_deg"))
                        or selected_recess.included_angle_degrees is None
                        or abs(
                            float(recess["included_angle_deg"])
                            - float(selected_recess.included_angle_degrees)
                        )
                        > float(countersink_angle_tolerance)
                    ):
                        reasons.append("countersink_dimensions")
                if reasons:
                    failures.append(
                        {
                            "diameter_mm": diameter,
                            "through": actual.get("through"),
                            "solid_id": actual.get("solid_id"),
                            "topology_refs": actual.get("topology_refs"),
                            "reasons": reasons,
                        }
                    )
            complete = len(probes) == expected_count and len(actuals) == expected_count
            if failures or probes and not complete:
                status = "fail"
            elif complete:
                status = "pass"
            else:
                status = "not_evaluated"
            out.append(_res(
                "chk-hole-dia", "hard", status, {"interface": ifc_id},
                {
                    "selected_hole_dia_mm": wanted,
                    "fit": str(fit),
                    "fit_source": fit_source,
                    "tolerance_mm": float(tolerance),
                    "source_standard": selected.source.designation,
                    "selected_recess": (
                        None
                        if selected_recess is None
                        else {
                            "style": selected_recess.style.value,
                            "diameter_mm": selected_recess.diameter.mm,
                            "depth_mm": (
                                None
                                if selected_recess.depth is None
                                else selected_recess.depth.mm
                            ),
                            "included_angle_degrees": (
                                selected_recess.included_angle_degrees
                            ),
                            "source_standard": selected_recess.source.designation,
                        }
                    ),
                    "measured_holes": actuals,
                    "failures": failures,
                    "expected_count": expected_count,
                    "artifact_sha256": evidence.artifact_sha256,
                },
                (
                    f"{ifc_id} measured STEP bore geometry fits {fs.thread} {fit}"
                    if status == "pass"
                    else f"{ifc_id} measured STEP bore geometry does not fit {fs.thread} {fit}"
                    if status == "fail"
                    else f"{ifc_id} has no measured STEP bore proof for {fs.thread} {fit}"
                ),
                f"generate {expected_count} through bore(s) at Ø{wanted:g}mm"
                if status == "fail"
                else None,
            ))
    return out


def chk_wall_thickness(ctx: CheckContext) -> list[ValidationResult]:
    """Require complete exact or bounded-coverage STEP wall evidence to pass."""
    if not ctx.spec:
        return []

    min_wall = PROCESS_MIN_WALL_MM.get(ctx.spec.process)
    if min_wall is None:
        return [
            _res(
                "chk-wall-thickness",
                "hard",
                "not_evaluated",
                _target(ctx),
                {
                    "process": ctx.spec.process,
                    "process_source": ctx.spec.process_source,
                    "process_evidence": list(ctx.spec.process_evidence),
                    "minimum_required_mm": None,
                },
                "wall thickness was not evaluated because the manufacturing process is unresolved",
                "state one supported process: FDM, SLA, CNC, sheet, or none",
            )
        ]
    thin = {k: v for k, v in ctx.spec.parameters.items()
            if ("wall" in k or "thickness" in k) and v < min_wall}
    if thin:
        return [
            _res(
                "chk-wall-thickness", "hard", "fail", _target(ctx),
                {
                    "minimum_required_mm": min_wall,
                    "declared_violations": thin,
                    "evidence_scope": "declared_design_mismatch",
                },
                f"declared walls are below {ctx.spec.process} minimum {min_wall}mm",
                f"increase to >= {min_wall}mm",
            )
        ]
    evidence = measured_geometry(ctx)
    if evidence.status == "execution_error":
        return [
            _res(
                "chk-wall-thickness", "hard", "execution_error", _target(ctx),
                {"measurement_error": evidence.error},
                "STEP wall measurement failed",
            )
        ]
    if evidence.usable:
        assert evidence.facts is not None
        facts = evidence.facts
        complete = facts.get("wall_thickness_evidence_complete") is True
        measured = facts.get("minimum_wall_thickness_mm")
        summaries = facts.get("wall_thickness_solid_summaries")
        summary_rows = summaries if isinstance(summaries, list) else []
        # Read from the one place these scopes are defined. This used to be a second
        # copy, and when the X and Y prismatic scopes were added it silently scored a
        # complete measurement on those axes as not globally covered.
        exact_global_scopes = EXACT_GLOBAL_WALL_SCOPES
        scope = facts.get("wall_thickness_scope")
        global_coverage_complete = complete and (
            scope in exact_global_scopes
            or (
                scope == "all_solid_set_members"
                and bool(summary_rows)
                and all(
                    isinstance(summary, dict)
                    and summary.get("wall_thickness_evidence_complete") is True
                    and summary.get("wall_thickness_scope") in exact_global_scopes
                    for summary in summary_rows
                )
            )
        )
        if (
            complete
            and isinstance(measured, (int, float))
            and not isinstance(measured, bool)
            and math.isfinite(measured)
        ):
            uncertainty_values = [
                float(summary["uncertainty_mm"])
                for summary in summary_rows
                if isinstance(summary, dict)
                and isinstance(summary.get("uncertainty_mm"), (int, float))
                and not isinstance(summary["uncertainty_mm"], bool)
                and math.isfinite(summary["uncertainty_mm"])
                and summary["uncertainty_mm"] >= 0.0
            ]
            uncertainty = max(uncertainty_values, default=0.0)
            ok = float(measured) - uncertainty >= min_wall
            if ok and not global_coverage_complete:
                return [
                    _res(
                        "chk-wall-thickness",
                        "hard",
                        "not_evaluated",
                        _target(ctx),
                        {
                            "minimum_wall_thickness_mm": float(measured),
                            "minimum_required_mm": min_wall,
                            "uncertainty_mm": uncertainty,
                            "coverage_complete": complete,
                            "global_coverage_complete": False,
                            "scope": scope,
                            "solid_summaries": summaries,
                            "artifact_sha256": evidence.artifact_sha256,
                        },
                        "measured critical zones pass, but global wall coverage is inadequate",
                    )
                ]
            return [
                _res(
                    "chk-wall-thickness", "hard", "pass" if ok else "fail", _target(ctx),
                    {
                        "minimum_wall_thickness_mm": float(measured),
                        "minimum_required_mm": min_wall,
                        "uncertainty_mm": uncertainty,
                        "global_coverage_complete": global_coverage_complete,
                        "scope": scope,
                        "solid_summaries": summaries,
                        "artifact_sha256": evidence.artifact_sha256,
                    },
                    (
                        f"measured wall {float(measured):.3f}mm meets {min_wall:g}mm minimum"
                        if ok
                        else f"measured wall {float(measured):.3f}mm is below {min_wall:g}mm minimum"
                    ),
                    None if ok else f"increase to >= {min_wall}mm",
                )
            ]
        return [
            _res(
                "chk-wall-thickness", "hard", "not_evaluated", _target(ctx),
                {
                    "minimum_required_mm": min_wall,
                    "coverage_complete": complete,
                    "global_coverage_complete": global_coverage_complete,
                    "scope": scope,
                    "solid_summaries": summaries,
                    "artifact_sha256": evidence.artifact_sha256,
                },
                "wall sampling coverage is inadequate for a measured pass",
            )
        ]
    legacy = ctx.facts.get("min_wall_mm_est")
    legacy_failure = (
        isinstance(legacy, (int, float))
        and not isinstance(legacy, bool)
        and math.isfinite(legacy)
        and float(legacy) < min_wall
    )
    return [
        _res(
            "chk-wall-thickness",
            "hard",
            "fail" if legacy_failure else "not_evaluated",
            _target(ctx),
            {
                "minimum_required_mm": min_wall,
                "legacy_estimate_mm": legacy,
                "evidence_scope": "legacy_unbound_failure_only",
                **({"min_wall_mm_est": legacy} if legacy is not None else {}),
            },
            (
                f"legacy estimate indicates a wall below {min_wall:g}mm"
                if legacy_failure
                else "wall thickness lacks complete hash-bound STEP measurement coverage"
            ),
            f"increase to >= {min_wall}mm" if legacy_failure else None,
        )
    ]


def chk_dirty_clean(ctx: CheckContext) -> list[ValidationResult]:
    ok = not ctx.dirty_upstream
    return [_res(
        "chk-dirty-clean", "hard", "pass" if ok else "fail", _target(ctx),
        {"pending_dirty": sorted(ctx.pending_dirty)},
        "no stale upstream state" if ok else "artifact has unprocessed upstream changes",
        None if ok else "process dirty queue before exporting",
    )]


def chk_interference(ctx: CheckContext) -> list[ValidationResult]:
    """No pairwise all-solid intersection except explicitly modeled fits."""
    if "interference" not in ctx.facts:
        return [
            _res(
                "chk-interference",
                "hard",
                "not_evaluated",
                {},
                {},
                "assembly interference has not been measured",
            )
        ]
    records = ctx.facts["interference"]
    if not isinstance(records, list):
        return [
            _res(
                "chk-interference",
                "hard",
                "fail",
                {},
                {"interference": records},
                "interference evidence is malformed",
                "rerun exact posed-body interference measurement",
            )
        ]

    legacy_keys = {
        "body_pair",
        "common_volume_mm3",
        "coordinate_convention",
        "length_unit",
        "pair",
        "source_sha256_pair",
    }
    # DERIVED FROM THE PRODUCER, NOT RESTATED.
    #
    # This was a hand-written copy of the record shape `cad_runner` emits, and it
    # was the THIRD independent copy of that contract. Adding one field to the
    # producer broke this check silently: `frozenset(rec)` matched neither shape,
    # every record was rejected as malformed, `measured` came back without
    # `common_volume_mm3`, and a clear assembly reported FAILED.
    #
    # Exact-match is kept deliberately -- a superset check would let an unknown
    # field through a containment boundary. What changes is where the expected set
    # comes from: the producer owns it, and this reads it.
    try:
        from cad_runner.runner import _INTERFERENCE_RECORD_KEYS

        all_solid_keys = set(_INTERFERENCE_RECORD_KEYS)
    except ImportError:  # pragma: no cover - keep validating without the producer
        all_solid_keys = legacy_keys | {
            "minimum_distance_mm",
            "solid_count_pair",
            "solid_ids_pair",
            "solid_policy",
        }
    out = []
    for index, rec in enumerate(records):
        valid_shape = isinstance(rec, dict) and frozenset(rec) in {
            frozenset(legacy_keys),
            frozenset(all_solid_keys),
        }
        pair = rec.get("pair") if isinstance(rec, dict) else None
        body_pair = rec.get("body_pair") if isinstance(rec, dict) else None
        hashes = rec.get("source_sha256_pair") if isinstance(rec, dict) else None
        volume = rec.get("common_volume_mm3") if isinstance(rec, dict) else None
        all_solid_record = isinstance(rec, dict) and set(rec) == all_solid_keys
        solid_counts = rec.get("solid_count_pair") if all_solid_record else None
        solid_ids = rec.get("solid_ids_pair") if all_solid_record else None
        valid_record = (
            valid_shape
            and isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(value, str) and value.startswith("cmp-") for value in pair)
            and pair[0] != pair[1]
            and isinstance(body_pair, list)
            and len(body_pair) == 2
            and all(
                isinstance(value, str) and value.startswith("body:")
                for value in body_pair
            )
            and body_pair[0] != body_pair[1]
            and isinstance(hashes, list)
            and len(hashes) == 2
            and all(
                isinstance(value, str)
                and len(value) == 64
                and all(character in "0123456789abcdef" for character in value)
                for value in hashes
            )
            and rec.get("length_unit") == "mm"
            and rec.get("coordinate_convention") == "right-handed-z-up"
            and not isinstance(volume, bool)
            and isinstance(volume, (int, float))
            and math.isfinite(volume)
            and volume >= 0.0
            and (
                not all_solid_record
                or (
                    rec.get("solid_policy") == "all_relevant_solids"
                    and isinstance(solid_counts, list)
                    and len(solid_counts) == 2
                    and all(
                        isinstance(value, int) and not isinstance(value, bool) and value >= 1
                        for value in solid_counts
                    )
                    and isinstance(solid_ids, list)
                    and len(solid_ids) == 2
                    and all(
                        isinstance(group, list)
                        and len(group) == solid_counts[group_index]
                        and len(group) == len(set(group))
                        and all(
                            isinstance(solid_id, str) and solid_id.startswith("solid-")
                            for solid_id in group
                        )
                        for group_index, group in enumerate(solid_ids)
                    )
                )
            )
        )
        if not valid_record:
            out.append(
                _res(
                    "chk-interference",
                    "hard",
                    "fail",
                    {"record": str(index)},
                    {"record": rec},
                    f"interference record {index} is malformed or lacks exact body ownership",
                    "rerun exact posed-body interference measurement",
                )
            )
            continue
        vol = float(volume)
        ok = vol <= 0.001
        out.append(_res(
            "chk-interference", "hard", "pass" if ok else "fail",
            {"body_a": body_pair[0], "body_b": body_pair[1]},
            {
                "pair": pair,
                "body_pair": body_pair,
                "source_sha256_pair": hashes,
                "length_unit": "mm",
                "coordinate_convention": "right-handed-z-up",
                "common_volume_mm3": vol,
                "solid_policy": (
                    rec.get("solid_policy")
                    if all_solid_record
                    else "legacy_exact_body_compatibility"
                ),
                "solid_count_pair": solid_counts,
                "solid_ids_pair": solid_ids,
            },
            f"{body_pair[0]} / {body_pair[1]} clear" if ok
            else f"{body_pair[0]} / {body_pair[1]} interfere: {vol:.4f}mm^3 common volume",
            None if ok else "adjust pose or geometry to remove overlap",
        ))
    return out


# ------------------------------------------------------------------ soft checks


def chk_bom_complete(ctx: CheckContext) -> list[ValidationResult]:
    missing = [f.id for f in ctx.fasteners
               if f.fastener and not (f.source.get("mpn") or f.fastener.standard)]
    ok = not missing
    return [_res(
        "chk-bom-complete", "soft", "pass" if ok else "warn", {},
        {"missing_callouts": missing},
        "all fasteners have callouts" if ok else f"fasteners missing MPN/standard: {missing}",
    )]


from .checks_fasteners import chk_screw_clearance, chk_thread_engagement  # noqa: E402


@dataclass(frozen=True)
class CheckDefinition:
    """Typed validator registration, including its evidence contract."""

    check_id: str
    function: Callable[[CheckContext], list[ValidationResult]]
    requires_geometry_evidence: bool


PER_PART_SUITE = [
    CheckDefinition("chk-cad-exec", chk_cad_exec, True),
    CheckDefinition("chk-solid", chk_solid, True),
    CheckDefinition("chk-export", chk_export, True),
    CheckDefinition("chk-interfaces-realized", chk_interfaces_realized, True),
    CheckDefinition("chk-bbox", chk_bbox, True),
    CheckDefinition("chk-wall-thickness", chk_wall_thickness, True),
    CheckDefinition("chk-edge-distance", chk_edge_distance, True),
    CheckDefinition("chk-pattern-collisions", chk_pattern_collisions, False),
]
ASSEMBLY_SUITE = [
    CheckDefinition("chk-screw-length", chk_screw_length, False),
    CheckDefinition("chk-hole-dia", chk_hole_dia, True),
    CheckDefinition("chk-interference", chk_interference, True),
    CheckDefinition("chk-screw-clearance", chk_screw_clearance, False),
    CheckDefinition("chk-thread-engagement", chk_thread_engagement, False),
]
RELEASE_SUITE = [
    CheckDefinition("chk-dirty-clean", chk_dirty_clean, False),
    CheckDefinition("chk-bom-complete", chk_bom_complete, False),
]
