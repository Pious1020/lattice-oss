"""Fastener-specific validation checks (lattice_ops/VALIDATION.md). Zero AI.

Each check: pure function (ctx: CheckContext) -> list[ValidationResult].
Follows the same conventions as checks.py (ADR-009).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from assembly_graph.patterns import expand_pattern
from design_state.wall_scopes import WALL_SCOPE_Z_PRISMATIC_PAIRS
from bom.fasteners import select_screw_length
from bom.imperial import select_screw_length_imperial
from bom.standards import (
    FastenerStandardsError,
    HeadProfile,
    HeadStyle,
    ThreadSystem,
    get_fastener_standard,
    get_head,
)
from design_state.models import BOMItem, ValidationResult

from validator.checks import CheckContext
from validator.measured import measured_geometry_for_component


# ------------------------------------------------------------------ small helpers (copied, not imported)


def _res(
    check: str,
    severity: str,
    status: str,
    target: dict[str, str],
    measured: dict[str, Any],
    message: str,
    fix: str | None = None,
) -> ValidationResult:
    return ValidationResult(
        id="vr-pending",
        check=check,
        severity=severity,
        status=status,
        target=target,
        measured=measured,
        message=message,
        suggested_fix=fix,
    )


# ------------------------------------------------------------------ check 1: screw clearance


def _selected_head(fastener: Any) -> HeadProfile:
    """Resolve one exact catalog product without substituting a screw."""

    head = get_head(fastener.thread, standard=fastener.standard)
    declared_style = {
        "cap": HeadStyle.SOCKET_CAP,
        "button": HeadStyle.BUTTON,
        "flat": HeadStyle.COUNTERSUNK,
    }.get(fastener.head)
    if declared_style is None:
        raise FastenerStandardsError(
            f"head style {fastener.head!r} is unsupported for "
            f"{fastener.standard} {fastener.thread}; no screw was substituted"
        )
    if head.style is not declared_style:
        raise FastenerStandardsError(
            f"declared head style {fastener.head!r} does not match "
            f"{head.standard.designation} ({head.style.value}); "
            "no screw was substituted"
        )
    return head


def _optional_positive_mm(value: object, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite positive millimetre value")
    normalized = float(value)
    if not math.isfinite(normalized) or normalized <= 0:
        raise ValueError(f"{field} must be a finite positive millimetre value")
    return normalized


def _measured_through_hole_evidence(
    ctx: CheckContext,
    ifc: Any,
) -> tuple[list[dict[str, Any]], list[float]]:
    """Return complete open through-bores and their exact radial ligaments."""

    evidence = measured_geometry_for_component(ctx, ifc.component)
    if not evidence.usable or evidence.facts is None:
        return [], []
    facts = evidence.facts
    if (
        facts.get("wall_thickness_evidence_complete") is not True
        # Z-ONLY ON PURPOSE, not merely by habit. Everything below reads `z_min` and
        # `z_max` from the bounding box and walks the probe records along Z, so an X- or
        # Y-measured wall would be correct evidence analysed in the wrong frame. Bailing
        # out is right; the constant names which frame this arithmetic assumes.
        or facts.get("wall_thickness_scope") != WALL_SCOPE_Z_PRISMATIC_PAIRS
    ):
        return [], []
    bounds = facts.get("bounding_box_mm")
    wall_records = facts.get("wall_thickness_probes")
    if not isinstance(bounds, Mapping) or not isinstance(wall_records, list):
        return [], []
    z_min = bounds.get("z_min")
    z_max = bounds.get("z_max")
    if not all(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        for value in (z_min, z_max)
    ):
        return [], []

    probes = evidence.hole_probe_results(ifc.id)
    expected_count = len(expand_pattern(ifc.spec))
    actuals = [
        probe.get("actual")
        for probe in probes
        if probe.get("matched") is True and isinstance(probe.get("actual"), dict)
    ]
    if len(probes) != expected_count or len(actuals) != expected_count:
        return [], []

    ligaments: list[float] = []
    for actual in actuals:
        assert isinstance(actual, dict)
        axis = actual.get("axis")
        openness = actual.get("openness")
        end_points = openness.get("end_points_mm") if isinstance(openness, dict) else None
        diameter = actual.get("diameter_mm")
        if (
            actual.get("through") is not True
            or actual.get("is_internal") is not True
            or actual.get("circumferential_coverage_complete") is not True
            or isinstance(diameter, bool)
            or not isinstance(diameter, (int, float))
            or not math.isfinite(diameter)
            or diameter <= 0.0
            or not isinstance(axis, list)
            or len(axis) != 3
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                for value in axis
            )
            or abs(float(axis[2])) < 1.0 - 1e-9
            or not isinstance(end_points, list)
            or len(end_points) != 2
            or any(
                not isinstance(point, list)
                or len(point) != 3
                or any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                    for value in point
                )
                for point in end_points
            )
            or openness.get("negative_axis_end") != "open"
            or openness.get("positive_axis_end") != "open"
        ):
            return [], []
        endpoint_z = sorted(float(point[2]) for point in end_points)
        if not math.isclose(endpoint_z[0], float(z_min), abs_tol=1e-5) or not math.isclose(
            endpoint_z[1], float(z_max), abs_tol=1e-5
        ):
            return [], []

        face_indices = {
            ref.get("index")
            for ref in actual.get("topology_refs", [])
            if isinstance(ref, dict)
            and ref.get("kind") == "face"
            and isinstance(ref.get("index"), int)
        }
        candidates: list[float] = []
        for record in wall_records:
            if not isinstance(record, dict) or record.get("status") != "measured":
                continue
            identifier = record.get("id")
            if (
                not isinstance(identifier, str)
                or not identifier.startswith("brep-boundary-")
            ):
                continue
            fields = identifier.split("-")
            if len(fields) < 4:
                continue
            try:
                pair = {int(fields[2]), int(fields[3])}
            except ValueError:
                continue
            thickness = record.get("thickness_mm")
            if (
                face_indices & pair
                and isinstance(thickness, (int, float))
                and not isinstance(thickness, bool)
                and math.isfinite(thickness)
                and thickness > 0.0
            ):
                candidates.append(float(thickness))
        if not candidates:
            return [], []
        ligaments.append(min(candidates))
    return actuals, ligaments


def chk_screw_clearance(ctx: CheckContext) -> list[ValidationResult]:
    """Validate exact head/tool requirements without promoting declarations.

    A contradictory declaration can fail this check. A compatible declaration
    remains ``not_evaluated`` until geometry or assembly evidence measures the
    head land and driver approach. The selected product standard is resolved
    exactly; incomplete or unsupported standards are never replaced silently.
    """

    out = []
    for f in ctx.fasteners:
        fs = f.fastener
        if fs is None:
            continue

        try:
            head = _selected_head(fs)
        except FastenerStandardsError as exc:
            out.append(
                _res(
                    "chk-screw-clearance",
                    "hard",
                    "unsupported",
                    {"fastener": f.id},
                    {"standard": fs.standard, "thread": fs.thread, "head": fs.head},
                    str(exc),
                )
            )
            continue

        head_dia = head.maximum_diameter.mm
        head_height = head.maximum_height.mm
        tool = head.tool_clearance
        source = {
            "product_standard": head.standard.designation,
            "product_standard_edition": head.standard.edition,
            "tool_clearance_source": tool.source.designation,
        }

        try:
            declared_head_dia = _optional_positive_mm(fs.head_dia_mm, "head_dia_mm")
        except ValueError as exc:
            out.append(
                _res(
                    "chk-screw-clearance",
                    "hard",
                    "execution_error",
                    {"fastener": f.id},
                    {"head_dia_mm": fs.head_dia_mm},
                    str(exc),
                )
            )
            continue
        if declared_head_dia is not None and abs(declared_head_dia - head_dia) > 1e-6:
            out.append(
                _res(
                    "chk-screw-clearance",
                    "hard",
                    "fail",
                    {"fastener": f.id},
                    {
                        "declared_head_dia_mm": declared_head_dia,
                        "catalog_max_head_dia_mm": head_dia,
                        **source,
                    },
                    f"{f.id}: declared head diameter does not match the selected catalog screw",
                    f"set head_dia_mm to {head_dia:g} or select the intended exact standard",
                )
            )

        for ifc_id in fs.through_interfaces:
            ifc = ctx.interfaces.get(ifc_id)
            if ifc is None:
                out.append(
                    _res(
                        "chk-screw-clearance",
                        "hard",
                        "not_evaluated",
                        {"fastener": f.id, "interface": ifc_id},
                        source,
                        f"interface {ifc_id} not found in ctx.interfaces",
                    )
                )
                continue

            try:
                declared_diameter = _optional_positive_mm(
                    ifc.spec.get("tool_access_dia_mm"),
                    "tool_access_dia_mm",
                )
                declared_depth = _optional_positive_mm(
                    ifc.spec.get("tool_access_depth_mm"),
                    "tool_access_depth_mm",
                )
                head_land = _optional_positive_mm(
                    ifc.spec.get("head_land_dia_mm"),
                    "head_land_dia_mm",
                )
                hole_dia = _optional_positive_mm(
                    ifc.spec.get("hole_dia_mm"),
                    "hole_dia_mm",
                )
            except ValueError as exc:
                out.append(
                    _res(
                        "chk-screw-clearance",
                        "hard",
                        "execution_error",
                        {"fastener": f.id, "interface": ifc_id},
                        {},
                        str(exc),
                    )
                )
                continue

            actual_holes, measured_ligaments = _measured_through_hole_evidence(
                ctx,
                ifc,
            )
            preinstall_access = (
                ifc.spec.get("installation_sequence")
                == "preinstall_before_mating"
            )
            measured_access = bool(actual_holes) and preinstall_access
            measured_land_ok = bool(actual_holes) and all(
                ligament
                >= max(
                    0.0,
                    (head_dia - float(actual["diameter_mm"])) / 2.0,
                )
                - 1e-6
                for actual, ligament in zip(
                    actual_holes,
                    measured_ligaments,
                    strict=True,
                )
            )

            # Driver access check
            if ifc.spec.get("access") == "blocked":
                out.append(
                    _res(
                        "chk-screw-clearance",
                        "hard",
                        "fail",
                        {"fastener": f.id, "interface": ifc_id},
                        {"access": "blocked"},
                        f"{ifc_id}: driver access is blocked",
                        "change interface access or use a different drive style",
                    )
                )
            else:
                diameter_ok = (
                    declared_diameter is None
                    or declared_diameter >= tool.access_diameter.mm
                )
                depth_ok = (
                    declared_depth is None
                    or declared_depth >= tool.minimum_axial_clearance.mm
                )
                declared_tool_ok = diameter_ok and depth_ok
                tool_status = (
                    "pass"
                    if declared_tool_ok and measured_access
                    else "not_evaluated"
                    if declared_tool_ok
                    else "fail"
                )
                out.append(
                    _res(
                        "chk-screw-clearance",
                        "hard",
                        tool_status,
                        {"fastener": f.id, "interface": ifc_id},
                        {
                            "access": ifc.spec.get("access", "open"),
                            "required_tool_access_dia_mm": tool.access_diameter.mm,
                            "required_tool_access_depth_mm": tool.minimum_axial_clearance.mm,
                            "declared_tool_access_dia_mm": declared_diameter,
                            "declared_tool_access_depth_mm": declared_depth,
                            "measured_open_through_holes": len(actual_holes),
                            "installation_sequence": ifc.spec.get(
                                "installation_sequence"
                            ),
                            **source,
                        },
                        (
                            f"{ifc_id}: measured open-end preinstall driver approach is clear"
                            if tool_status == "pass"
                            else f"{ifc_id}: declared driver envelope is compatible but "
                            "the actual approach volume is not measured"
                            if tool_status == "not_evaluated"
                            else f"{ifc_id}: declared driver envelope is smaller than required"
                        ),
                        None
                        if declared_tool_ok
                        else (
                            f"provide at least Ø{tool.access_diameter.mm:g}mm by "
                            f"{tool.minimum_axial_clearance.mm:g}mm driver clearance"
                        ),
                    )
                )

            # Head land check — expand the pattern to count holes for measured reporting
            hole_count = len(expand_pattern(ifc.spec))
            if head_land is not None:
                land_ok = head_dia <= head_land
                land_status = (
                    "pass"
                    if land_ok and measured_land_ok
                    else "fail"
                    if land_ok and actual_holes
                    else "not_evaluated"
                    if land_ok
                    else "fail"
                )
                out.append(
                    _res(
                        "chk-screw-clearance",
                        "hard",
                        land_status,
                        {"fastener": f.id, "interface": ifc_id},
                        {
                            "head_dia_mm": head_dia,
                            "head_height_mm": head_height,
                            "head_land_dia_mm": head_land,
                            "hole_count": hole_count,
                            "measured_radial_ligaments_mm": measured_ligaments,
                            **source,
                        },
                        f"{ifc_id}: measured bore ligaments retain the selected head"
                        if land_status == "pass"
                        else f"{ifc_id}: declared land fits head, but actual land is not measured"
                        if land_status == "not_evaluated"
                        else f"{ifc_id}: head Ø{head_dia:g} exceeds land Ø{head_land:g}",
                        None
                        if land_ok
                        else f"use a smaller head (max Ø{head_land:g}mm) or enlarge boss",
                    )
                )
            else:
                # Fallback: pull-through guard using hole_dia_mm
                if hole_dia is not None:
                    pull_ok = head_dia >= hole_dia + 1.0
                    pull_status = (
                        "pass"
                        if pull_ok and measured_land_ok
                        else "fail"
                        if pull_ok and actual_holes
                        else "not_evaluated"
                        if pull_ok
                        else "fail"
                    )
                    out.append(
                        _res(
                            "chk-screw-clearance",
                            "hard",
                            pull_status,
                            {"fastener": f.id, "interface": ifc_id},
                            {
                                "head_dia_mm": head_dia,
                                "hole_dia_mm": hole_dia,
                                "measured_radial_ligaments_mm": measured_ligaments,
                                **source,
                            },
                            f"{ifc_id}: measured bore ligaments prevent head pull-through"
                            if pull_status == "pass"
                            else f"{ifc_id}: pull-through declaration is compatible but not measured"
                            if pull_status == "not_evaluated"
                            else f"{ifc_id}: head Ø{head_dia:g} may pull through Ø{hole_dia:g} hole",
                            None
                            if pull_status == "pass"
                            else "add washer"
                            if not pull_ok
                            else "add washer or increase measured head-supporting land"
                            if actual_holes
                            else None,
                        )
                    )
                # No hole_dia_mm and no head_land_dia_mm: assume 2*edge margin is fine, no check
    return out


# ------------------------------------------------------------------ check 2: thread engagement


def chk_thread_engagement(ctx: CheckContext) -> list[ValidationResult]:
    """Validate engagement against the exact catalog thread policy.

    engagement = fastener.length_mm - stack.grip_mm
    pitch and minimum full pitches come from the canonical standards record
    suggested_fix via bom.fasteners.select_screw_length when failing.
    """
    out = []
    for f in ctx.fasteners:
        fs = f.fastener
        if fs is None:
            continue
        try:
            record = get_fastener_standard(fs.thread)
            _selected_head(fs)
        except FastenerStandardsError as exc:
            out.append(
                _res(
                    "chk-thread-engagement",
                    "hard",
                    "unsupported",
                    {"fastener": f.id},
                    {"standard": fs.standard, "thread": fs.thread, "head": fs.head},
                    str(exc),
                )
            )
            continue
        stack = ctx.joint_stacks.get(f.id)
        if stack is None:
            out.append(
                _res(
                    "chk-thread-engagement",
                    "hard",
                    "not_evaluated",
                    {"fastener": f.id},
                    {
                        "thread": record.thread.designation,
                        "thread_standard": record.thread.source.designation,
                    },
                    f"no joint stack for {f.id}",
                )
            )
            continue

        pitch = record.thread.pitch.mm
        engagement = fs.length_mm - stack.grip_mm
        min_required = record.engagement.minimum_depth_mm(record.thread)
        max_allowed = stack.thread_engagement_target_mm + 0.5

        ok = engagement >= min_required and engagement <= max_allowed

        fix: str | None = None
        if not ok:
            better = (
                select_screw_length(stack, fs.thread)
                if record.thread.system is ThreadSystem.ISO_METRIC
                else select_screw_length_imperial(stack, fs.thread)
            )
            fix = (
                (
                    f"use {record.thread.designation}x{better:g}mm"
                    if record.thread.system is ThreadSystem.ISO_METRIC
                    else (
                        f"use {record.thread.designation}x{better / 25.4:g}in "
                        f"({better:g}mm)"
                    )
                )
                if better
                else "redesign joint: no standard length fits engagement requirement"
            )

        out.append(
            _res(
                "chk-thread-engagement",
                "hard",
                "pass" if ok else "fail",
                {"fastener": f.id},
                {
                    "engagement_mm": round(engagement, 3),
                    "min_required_mm": round(min_required, 3),
                    "max_allowed_mm": round(max_allowed, 3),
                    "length_mm": fs.length_mm,
                    "grip_mm": stack.grip_mm,
                    "pitch_mm": pitch,
                    "minimum_full_pitches": record.engagement.minimum_full_pitches,
                    "thread_standard": record.thread.source.designation,
                    "thread_standard_edition": record.thread.source.edition,
                },
                f"{fs.thread}x{fs.length_mm:g}: engagement {engagement:.2f}mm ok"
                f" (>= {min_required:.2f}mm, <= {max_allowed:.2f}mm)"
                if ok
                else f"{fs.thread}x{fs.length_mm:g}: engagement {engagement:.2f}mm out of range"
                f" (need >= {min_required:.2f}mm, <= {max_allowed:.2f}mm)",
                fix,
            )
        )
    return out


# ------------------------------------------------------------------ check 3: BOM vs used


def chk_bom_vs_used(ctx: CheckContext, bom_items: list[BOMItem]) -> list[ValidationResult]:
    """Cross-check fastener component ids against the BOM.

    - Every fastener component id in ctx.fasteners must appear as some bom_item.component.
    - Every bom_item with source_kind=='buy' whose component is a fastener must have
      qty == fastener.qty.

    Returns one fail result per missing component and one per qty mismatch.
    """
    out = []

    # Build lookups. Aggregated BOM lines (bom.graph_bom) join merged fastener
    # component ids with commas — each id counts as covered by the merged line.
    fastener_by_cmp: dict[str, Any] = {f.id: f for f in ctx.fasteners if f.fastener is not None}
    bom_by_cmp: dict[str, list[BOMItem]] = {}
    for item in bom_items:
        for cmp_id in str(item.component).split(","):
            bom_by_cmp.setdefault(cmp_id.strip(), []).append(item)

    fastener_cmp_ids = set(fastener_by_cmp.keys())
    bom_cmp_ids = set(bom_by_cmp.keys())

    # Every fastener must appear in the BOM
    missing_in_bom = sorted(fastener_cmp_ids - bom_cmp_ids)
    if missing_in_bom:
        out.append(
            _res(
                "chk-bom-vs-used",
                "hard",
                "fail",
                {},
                {"missing_in_bom": missing_in_bom},
                f"fastener(s) missing from BOM: {missing_in_bom}",
                "add BOMItem entries for each missing fastener component",
            )
        )

    # Qty check for 'buy' BOM items whose component is a fastener. For merged
    # lines, the expected qty is the SUM over all fastener ids on the line.
    seen_items: set[str] = set()
    for cmp_id, items in bom_by_cmp.items():
        if cmp_id not in fastener_by_cmp:
            continue
        for item in items:
            if item.source_kind != "buy" or item.id in seen_items:
                continue
            seen_items.add(item.id)
            line_ids = [c.strip() for c in str(item.component).split(",")]
            expected_qty = float(sum(
                fastener_by_cmp[c].fastener.qty for c in line_ids if c in fastener_by_cmp
            ))
            got_qty = float(item.qty)
            if abs(got_qty - expected_qty) > 1e-9:
                out.append(
                    _res(
                        "chk-bom-vs-used",
                        "hard",
                        "fail",
                        {"fastener": cmp_id, "bom_item": item.id},
                        {"bom_qty": got_qty, "fastener_qty": expected_qty},
                        f"BOM qty mismatch for {cmp_id}: BOM has {got_qty:g},"
                        f" fastener.qty is {expected_qty:g}",
                        f"set BOMItem.qty to {expected_qty:g}",
                    )
                )

    # If no issues, emit a single pass
    if not out:
        out.append(
            _res(
                "chk-bom-vs-used",
                "hard",
                "pass",
                {},
                {
                    "fastener_count": len(fastener_cmp_ids),
                    "bom_fastener_count": len(fastener_cmp_ids & bom_cmp_ids),
                },
                "all fasteners present in BOM with correct quantities",
            )
        )

    return out
