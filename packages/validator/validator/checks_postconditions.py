"""Postcondition validator: asserts each postcondition derived from the IR has a satisfied
probe or fact in the geometry execution results.

This is the layer that catches "boolean succeeded but design intent failed".
Postconditions come from cad_ir.derive_postconditions (intent); the CAD runner populates
ctx.facts with probe outcomes (geometry). This module bridges the two.
"""

from __future__ import annotations

from typing import Any

from design_state import ValidationResult

from .checks import CheckContext, _res, _target

_CHECK = "chk-postconditions"


def _probe_for_postcondition(
    postcond: dict[str, Any], hole_probes: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Find the matching hole probe for a bore_clear or hole_wall postcondition.

    Match priority (mirrors probe id convention in probes_from_postconditions):
      1. probe id starts with the postcondition's interface id (interface-bound probes)
      2. probe id equals the postcondition's feature id (feature-bound probes)
    """
    ifc = postcond.get("interface")
    feature = postcond.get("feature")
    probes_by_id = {p["id"]: p for p in hole_probes}

    # Try interface prefix match first
    if ifc:
        candidates = [p for pid, p in probes_by_id.items() if pid.startswith(ifc)]
        # Return the first matching probe; multiple are possible for a pattern — any obstructed
        # one is a problem; callers that need all should iterate postconditions individually.
        if candidates:
            return candidates[0]

    # Fall back to feature id exact match
    if feature and feature in probes_by_id:
        return probes_by_id[feature]

    return None


def _all_probes_for_postcondition(
    postcond: dict[str, Any], hole_probes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return every probe that matches this postcondition (interface prefix or feature id)."""
    ifc = postcond.get("interface")
    feature = postcond.get("feature")
    out = []
    for p in hole_probes:
        pid = p["id"]
        if ifc and pid.startswith(ifc):
            out.append(p)
        elif feature and pid == feature:
            out.append(p)
    return out


def _probe_kind(p: dict[str, Any]) -> str:
    """A probe's kind, defaulting to 'bore_clear' for legacy probes that predate the
    "kind" field (they only ever measured bores/walls)."""
    return p.get("kind", "bore_clear")


def chk_postconditions(
    ctx: CheckContext, postconditions: list[dict[str, Any]]
) -> list[ValidationResult]:
    """One ValidationResult per postcondition dict.

    Kinds:
      bore_clear      -> probe(s) must have clear=True
      hole_wall       -> probe(s) must have has_wall=True
      solid_valid     -> ctx.facts solid_count == expected_solids and is_valid
      zone_clear       -> probe(s) must have clear=True
      cutout_open      -> required opening window must have clear=True
      vent_pattern_open -> executed vent pattern must have clear=True
      material_present -> probe(s) must have present=True
    """
    out: list[ValidationResult] = []
    hole_probes: list[dict[str, Any]] = ctx.facts.get("hole_probes", [])
    feature = ""

    for pc in postconditions:
        kind = pc.get("kind", "unknown")
        feature = pc.get("feature", "")
        ifc = pc.get("interface", "")
        measured: dict[str, Any] = {"kind": kind, "feature": feature}
        tgt = _target(ctx)
        if ifc:
            tgt = {**tgt, "interface": ifc}

        if kind == "bore_clear":
            matching = [
                p for p in _all_probes_for_postcondition(pc, hole_probes)
                if _probe_kind(p) == "bore_clear"
            ]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"bore_clear {feature}: no probe result found",
                    "ensure hole probes are configured and ran for this feature",
                ))
                continue
            bad = [p for p in matching if p.get("error") or not p.get("clear")]
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {**measured, "probes": len(matching), "failing": bad},
                f"bore_clear {feature}: bore is clear" if ok
                else f"bore_clear {feature}: bore obstructed in {len(bad)} probe(s)",
                None if ok else "check hole placement/diameter — bore did not clear",
            ))

        elif kind == "hole_wall":
            # hole_wall has no probe kind of its own — the wall presence is measured
            # by the same bore_clear probe (see driver._run_bore_clear_probe's
            # "has_wall" field), so match on that probe kind.
            matching = [
                p for p in _all_probes_for_postcondition(pc, hole_probes)
                if _probe_kind(p) == "bore_clear"
            ]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"hole_wall {feature}: no probe result found",
                    "ensure hole probes are configured and ran for this feature",
                ))
                continue
            bad = [p for p in matching if p.get("error") or not p.get("has_wall")]
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {**measured, "probes": len(matching), "failing": bad},
                f"hole_wall {feature}: wall present" if ok
                else f"hole_wall {feature}: wall missing in {len(bad)} probe(s)",
                None if ok else "check hole passes through stock — wall not detected",
            ))

        elif kind == "solid_valid":
            expected = pc.get("expected_solids", 1)
            solid_count = ctx.facts.get("solid_count")
            is_valid = ctx.facts.get("is_valid")
            ok = (solid_count == expected) and bool(is_valid)
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {**measured, "solid_count": solid_count, "is_valid": is_valid,
                 "expected_solids": expected},
                f"solid_valid {feature}: {solid_count} solid(s), valid={is_valid}" if ok
                else (
                    f"solid_valid {feature}: expected {expected} solid(s), "
                    f"got {solid_count}, is_valid={is_valid}"
                ),
                None if ok else "regenerate: solid count or validity check failed",
            ))

        elif kind == "zone_clear":
            matching = [p for p in _all_probes_for_postcondition(pc, hole_probes) if p.get("kind") == kind]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"zone_clear {feature}: no geometry probe result found",
                    "configure and execute the clearance-zone geometry probe",
                ))
                continue
            bad = [p for p in matching if p.get("error") or not p.get("clear")]
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {**measured, "probes": len(matching), "failing": bad},
                f"zone_clear {feature}: zone is clear" if ok
                else f"zone_clear {feature}: zone obstructed in {len(bad)} probe(s)",
                None if ok else "check feature placement — zone did not clear",
            ))

        elif kind == "cutout_open":
            matching = [p for p in _all_probes_for_postcondition(pc, hole_probes) if p.get("kind") == kind]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"cutout_open {feature}: no geometry probe result found",
                    "ensure complete wall geometry and execute the cutout opening probe",
                ))
                continue
            bad = [p for p in matching if p.get("error") or not p.get("clear")]
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {
                    **measured,
                    "probes": len(matching),
                    "probe_results": matching,
                    "failing": bad,
                },
                f"cutout_open {feature}: required connector opening is clear" if ok
                else f"cutout_open {feature}: required opening obstructed in {len(bad)} probe(s)",
                None if ok else "increase or realign the cutout to clear the required opening",
            ))

        elif kind == "vent_pattern_open":
            matching = [
                p
                for p in _all_probes_for_postcondition(pc, hole_probes)
                if p.get("kind") == "vent_pattern"
            ]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"vent_pattern_open {feature}: no geometry probe result found",
                    "emit and execute the immutable vent-pattern geometry probe",
                ))
                continue
            bad = [p for p in matching if p.get("error") or not p.get("clear")]
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {
                    **measured,
                    "probes": len(matching),
                    "probe_results": matching,
                    "failing": bad,
                },
                f"vent_pattern_open {feature}: executed vents satisfy count, area, "
                "ligament, bounds, and protected zones" if ok
                else f"vent_pattern_open {feature}: geometry proof failed in "
                f"{len(bad)} probe(s)",
                None if ok else (
                    "inspect per-slot obstruction, ligament, wall-bound, open-area, "
                    "and protected-zone evidence"
                ),
            ))

        elif kind == "material_present":
            matching = [p for p in _all_probes_for_postcondition(pc, hole_probes) if p.get("kind") == kind]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"material_present {feature}: no geometry probe result found",
                    "configure and execute the material-presence geometry probe",
                ))
                continue
            bad = [p for p in matching if p.get("error") or not (p.get("present") or p.get("has_wall"))]
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {**measured, "probes": len(matching), "failing": bad},
                f"material_present {feature}: material present" if ok
                else f"material_present {feature}: material missing in {len(bad)} probe(s)",
                None if ok else "check feature placement — material missing",
            ))

        elif kind == "hole_center_tolerance":
            # Hole placement accuracy: the probed bore center must be within
            # tolerance_mm of the expected center. Reuses the bore_clear probe,
            # which carries the measured "center" (see hole_wall above).
            matching = [
                p for p in _all_probes_for_postcondition(pc, hole_probes)
                if _probe_kind(p) == "bore_clear"
            ]
            if not matching:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured, "probes_found": 0},
                    f"hole_center_tolerance {feature}: no probe result found",
                    "ensure hole probes are configured and ran for this feature",
                ))
                continue

            expected_center = pc.get("center") or pc.get("expected_center")
            tolerance = pc.get("tolerance_mm") or pc.get("tolerance")
            if expected_center is None or tolerance is None:
                out.append(_res(
                    _CHECK, "hard", "fail", tgt,
                    {**measured},
                    f"hole_center_tolerance {feature}: missing expected center or tolerance",
                ))
                continue

            bad = []
            for p in matching:
                if p.get("error"):
                    bad.append(p)
                    continue
                actual_center = p.get("center") or p.get("actual_center")
                if actual_center is None:
                    bad.append({**p, "error": "missing center in probe fact"})
                    continue
                dist = sum((a - b) ** 2 for a, b in zip(actual_center, expected_center)) ** 0.5
                if dist > tolerance:
                    bad.append({**p, "distance_mm": dist, "actual_center": actual_center})
            ok = not bad
            out.append(_res(
                _CHECK, "hard", "pass" if ok else "fail", tgt,
                {**measured, "probes": len(matching), "failing": bad},
                f"hole_center_tolerance {feature}: within tolerance" if ok
                else f"hole_center_tolerance {feature}: center out of tolerance in {len(bad)} probe(s)",
                None if ok else "check hole placement — center exceeds tolerance",
            ))

        else:
            # Unknown kind — skip with informative message
            out.append(_res(
                _CHECK, "hard", "skip", tgt,
                {**measured},
                f"unknown postcondition kind '{kind}' for {feature}: skipped",
            ))

    return [
        result.model_copy(update={"requires_geometry_evidence": True})
        for result in out
    ]
