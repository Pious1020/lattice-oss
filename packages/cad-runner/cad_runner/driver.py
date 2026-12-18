"""In-subprocess CAD driver. Never imported by the parent process.

Invoked as: python -I -m cad_runner.driver <config.json>
config = {
  "script": "/abs/path/part.py",     # must define build(params) -> Workplane|Shape
  "params": {...},
  "out_dir": "/abs/path",
  "name": "part",
  "hole_probes": [                   # from interface specs, part-local coords
    # bore_clear (legacy + kind field):
    {"id": "...", "kind": "bore_clear", "origin": [x,y,z], "axis": [x,y,z],
     "dia_mm": 2.7, "thru": true}
    # zone_clear:
    {"id": "...", "kind": "zone_clear", "min": [x,y,z], "max": [x,y,z]}
    # cutout_open:
    {"id": "...", "kind": "cutout_open", "wall": "+x",
     "center_u_mm": 10.0, "center_z_mm": 5.0, "width_mm": 8.0, "height_mm": 4.0,
     "actual_width_mm": 9.6, "actual_height_mm": 4.8,
     "min_material_margin_mm": 2.0,
     "wall_ref": {"size_x_mm": 60.0, "size_y_mm": 40.0, "height_mm": 24.0,
                  "floor_mm": 2.0, "wall_mm": 2.0}}
    # vent_pattern:
    {"id": "...", "kind": "vent_pattern", "wall": "+y", "count": 3,
     "slot_width_mm": 8.0, "slot_height_mm": 2.0, "spacing_mm": 2.0,
     "center_u_mm": 0.0, "center_z_mm": 12.0, "min_ligament_mm": 1.6,
     "target_open_area_mm2": 48.0, "slots": [...], "protected_zones": [...],
     "wall_ref": {...}}
    # material_present:
    {"id": "...", "kind": "material_present", "origin": [x,y,z]}
  ]
}
Prints a single JSON result to stdout (geometry facts protocol, ADR-009).
"""

import importlib.util
import json
import os
import sys
import time
import traceback

from cad_runner.runtime_diagnostics import diagnose_cadquery_exception


def _load_build(script_path: str):
    spec = importlib.util.spec_from_file_location("lattice_part_script", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "build"):
        raise AttributeError("script must define build(params)")
    return mod.build


def _estimate_min_wall(compound, bb) -> float:
    """Estimate the shortest axis-aligned solid run through the part.

    Thin probe boxes traverse the complete bounding box along X, Y, and Z. The
    intersection may contain multiple disconnected solids: a ray through a
    hollow shell, for example, crosses two separate walls. Recording each
    connected run independently preserves the shell's true wall thickness,
    while a run through a solid fin or cube spans its complete extent instead of
    stopping artificially at the bounding-box centre.

    The estimate is the minimum connected span >= 0.05 mm across all probes.

    A PROBE THAT GRAZES A CURVED SILHOUETTE IS NOT MEASURING A WALL.

    `span` divides the run's volume by the probe's full cross-section, which is only the
    run's length when the run actually fills that cross-section. A probe placed where the
    grid line straddles a curved boundary contains a sliver: it runs the part's whole
    length while occupying a few percent of the probe's width, and the quotient comes back
    as a fraction of a millimetre.

    Measured 2026-08-03 on a plain solid cylinder of radius 17.5 and height 30 -- no bore,
    no cavity, no wall of any kind -- this returned 0.9938023905628115, the identical
    value the retained pump run reported for its Shaft Journal Bearing, whose wall is 7.5
    mm by construction and which the kernel's own scalar measurement puts at 7.5. The
    number is a property of the radius and the grid, not of the part, so it is
    byte-identical on every repair attempt and no author can move it. Across the 416
    retained cad-results carrying both numbers, 55 read under 1 mm here while the kernel
    read at or above it, every one a round part, and each is a hard failure of
    `design-intent-<process>-min-wall`.

    So a run is only trusted when it fills at least half the probe's cross-section. Below
    that the quotient is dominated by empty space rather than by material, and the probe
    is straddling a boundary instead of crossing a wall. Well-placed probes fill the
    cross-section almost exactly and are unaffected; the sliver probes that produced the
    phantom walls are discarded. This deliberately keeps the existing quotient for every
    probe it does trust, so a shape whose estimate was already right cannot move.
    """
    import cadquery as cq

    GRID = 12
    MIN_SPAN = 0.05  # mm — ignore dust / numerical noise
    PROBE_WIDTH = 0.1  # mm — thin probe for accuracy
    MIN_PROBE_FILL = 0.5  # fraction of the probe cross-section the run must occupy

    source_solids = tuple(compound.Solids())
    if not source_solids:
        raise ValueError("minimum wall estimation requires at least one solid")

    xspan = bb.xmax - bb.xmin
    yspan = bb.ymax - bb.ymin
    zspan = bb.zmax - bb.zmin
    min_wall = float("inf")
    pw = PROBE_WIDTH
    probe_area = pw * pw

    def _record_probe_runs(probe_solid, axis):
        nonlocal min_wall
        for source_solid in source_solids:
            hit = source_solid.intersect(probe_solid)
            if not hit:
                continue
            for run in hit.Solids():
                volume = float(run.Volume())
                span = volume / probe_area
                if span < MIN_SPAN:
                    continue
                run_box = run.BoundingBox()
                extent = getattr(run_box, f"{axis}len")
                if extent <= 0.0:
                    continue
                # The run's own extent along the probe is the length it would have if it
                # filled the probe; the quotient of the two is how much of the probe the
                # material actually occupies.
                if volume / (probe_area * extent) < MIN_PROBE_FILL:
                    continue
                min_wall = min(min_wall, span)

    def _tgrid(n, a_min, a_max):
        step = (a_max - a_min) / (n + 1)
        return [a_min + (i + 1) * step for i in range(n)]

    # Full-X probes: each connected intersection is one X-directed solid run.
    for py in _tgrid(GRID, bb.ymin, bb.ymax):
        for pz in _tgrid(GRID, bb.zmin, bb.zmax):
            try:
                probe = cq.Solid.makeBox(
                    xspan,
                    pw,
                    pw,
                    pnt=cq.Vector(bb.xmin, py - pw / 2, pz - pw / 2),
                )
                _record_probe_runs(probe, "x")
            except Exception:
                pass

    # Full-Y probes: each connected intersection is one Y-directed solid run.
    for px in _tgrid(GRID, bb.xmin, bb.xmax):
        for pz in _tgrid(GRID, bb.zmin, bb.zmax):
            try:
                probe = cq.Solid.makeBox(
                    pw,
                    yspan,
                    pw,
                    pnt=cq.Vector(px - pw / 2, bb.ymin, pz - pw / 2),
                )
                _record_probe_runs(probe, "y")
            except Exception:
                pass

    # Full-Z probes: detects plates, floors, roofs, and vertical feature runs.
    for px in _tgrid(GRID, bb.xmin, bb.xmax):
        for py in _tgrid(GRID, bb.ymin, bb.ymax):
            try:
                probe = cq.Solid.makeBox(
                    pw,
                    pw,
                    zspan,
                    pnt=cq.Vector(px - pw / 2, py - pw / 2, bb.zmin),
                )
                _record_probe_runs(probe, "z")
            except Exception:
                pass

    if min_wall == float("inf"):
        raise RuntimeError("minimum wall probes found no measurable solid run")
    return min_wall


# ---------------------------------------------------------------------------
# Per-kind probe handlers
# ---------------------------------------------------------------------------


def _measured_bore_radius(compound, start, axis, length, dia: float) -> float:
    """Actual hole radius along the probe axis: grow a coaxial cylinder outward
    from the nominal bore until it first intersects material, and return the
    largest radius that is still essentially clear. Lets the wall check anchor
    to the real hole edge even when the declared probe dia is smaller."""
    import cadquery as cq

    r = dia * 0.40          # bore probe already establishes this radius is clear
    step = dia * 0.15
    max_r = dia * 4.0       # generous cap so the scan can't run away
    last_clear = r
    while r <= max_r:
        cyl = cq.Solid.makeCylinder(r, length, pnt=start, dir=axis)
        hit = compound.intersect(cyl)
        if (float(hit.Volume()) if hit else 0.0) > 1e-6:
            break
        last_clear = r
        r += step
    return last_clear


def _run_bore_clear_probe(compound, probe: dict, diag: float) -> dict:
    """Legacy bore + wall-ring probe. Returns result dict (id, clear, …)."""
    import cadquery as cq
    from cadquery import Vector

    origin = Vector(*probe["origin"])
    axis = Vector(*probe["axis"]).normalized()
    dia = float(probe["dia_mm"])
    length = diag + 10.0
    start = origin - axis * (length / 2.0)

    # bore probe: thin cylinder along the hole axis must pass through clear
    bore = cq.Solid.makeCylinder(dia * 0.40, length, pnt=start, dir=axis)
    bore_hit = compound.intersect(bore)
    bore_vol = float(bore_hit.Volume()) if bore_hit else 0.0

    # wall probe: an annulus just outside the actual hole must contain material.
    # Anchor the ring to the *measured* bore radius rather than the probe's
    # nominal dia: when the real hole is larger than the declared dia, a ring
    # sized off dia lands inside the hole and falsely reports no wall.
    r_bore = _measured_bore_radius(compound, start, axis, length, dia)
    inner_r = r_bore + dia * 0.10
    outer_r = r_bore + dia * 0.35
    outer = cq.Solid.makeCylinder(outer_r, length, pnt=start, dir=axis)
    inner = cq.Solid.makeCylinder(inner_r, length, pnt=start, dir=axis)
    ring = outer.cut(inner)
    ring_hit = compound.intersect(ring)
    ring_vol = float(ring_hit.Volume()) if ring_hit else 0.0

    return {
        "id": probe["id"],
        "kind": "bore_clear",
        "clear": bore_vol < 1e-6,
        "bore_obstruction_mm3": bore_vol,
        "has_wall": ring_vol > 1e-6,
    }


def _run_zone_clear_probe(compound, probe: dict) -> dict:
    """Box-intersection probe: the clearance zone box must not overlap the part.

    The zone is clear when intersection volume ≈ 0.
    """
    import cadquery as cq

    mn = probe["min"]
    mx = probe["max"]
    dx = mx[0] - mn[0]
    dy = mx[1] - mn[1]
    dz = mx[2] - mn[2]

    # Guard against degenerate (zero-volume) zones
    if dx <= 0 or dy <= 0 or dz <= 0:
        return {
            "id": probe["id"],
            "kind": "zone_clear",
            "clear": False,
            "intersection_mm3": None,
            "error_code": "degenerate_zone",
            "error": (
                "clearance zone must have positive extent on every axis; "
                f"got dx={dx!r}, dy={dy!r}, dz={dz!r}"
            ),
        }

    zone_box = cq.Solid.makeBox(dx, dy, dz, pnt=cq.Vector(*mn))
    hit = compound.intersect(zone_box)
    vol = float(hit.Volume()) if hit else 0.0
    return {
        "id": probe["id"],
        "kind": "zone_clear",
        "clear": vol < 1e-6,
        "intersection_mm3": vol,
    }


def _run_cutout_open_probe(compound, probe: dict) -> dict:
    """Window-box probe for a cutout opening on a named wall.

    Builds the required opening window from complete ``wall_ref`` geometry and
    checks that the compound does not fill any of it.  Four strips immediately
    outside the declared actual cutout must retain the requested material
    margin.  BaseBox geometry emitted by cad-generation is centred on X/Y, so
    side-wall faces are at +/-size/2.

    Invalid or incomplete probe metadata is a structured, fail-closed result;
    this probe must never guess enclosure dimensions or a wall orientation.
    """
    import math

    import cadquery as cq

    probe_id = probe.get("id")
    wall = probe.get("wall")
    raw_wall_ref = probe.get("wall_ref")
    raw_center_u = probe.get("center_u_mm")
    raw_center_z = probe.get("center_z_mm")
    raw_width = probe.get("width_mm")
    raw_height = probe.get("height_mm")
    raw_actual_width = probe.get("actual_width_mm")
    raw_actual_height = probe.get("actual_height_mm")
    raw_material_margin = probe.get("min_material_margin_mm")

    def _error(
        code: str,
        message: str,
        *,
        wall_ref=raw_wall_ref,
        within_wall_bounds=None,
        bounds=None,
    ) -> dict:
        return {
            "id": probe_id,
            "kind": "cutout_open",
            "clear": False,
            "opening_clear": None,
            "within_wall_bounds": within_wall_bounds,
            "surrounding_material_present": None,
            "surrounding_material_strips": {},
            "error_code": code,
            "error": message,
            "intersection_mm3": None,
            "required_width_mm": raw_width,
            "required_height_mm": raw_height,
            "actual_width_mm": raw_actual_width,
            "actual_height_mm": raw_actual_height,
            "min_material_margin_mm": raw_material_margin,
            "probe_volume_mm3": None,
            "wall": wall,
            "center": {
                "u_mm": raw_center_u,
                "z_mm": raw_center_z,
                "xyz_mm": None,
            },
            "wall_ref": wall_ref,
            "bounds": bounds,
        }

    canonical_walls = {"+x", "-x", "+y", "-y"}
    if wall not in canonical_walls:
        return _error(
            "invalid_wall",
            f"wall must be one of {sorted(canonical_walls)!r}; got {wall!r}",
        )

    if not isinstance(raw_wall_ref, dict):
        return _error(
            "missing_wall_ref",
            "wall_ref must provide size_x_mm, size_y_mm, height_mm, floor_mm, "
            "and wall_mm",
        )

    wall_ref_fields = (
        "size_x_mm",
        "size_y_mm",
        "height_mm",
        "floor_mm",
        "wall_mm",
    )
    missing_wall_ref = [name for name in wall_ref_fields if name not in raw_wall_ref]
    if missing_wall_ref:
        return _error(
            "incomplete_wall_ref",
            f"wall_ref is missing required field(s): {', '.join(missing_wall_ref)}",
        )

    required_probe_fields = {
        "actual_width_mm": raw_actual_width,
        "actual_height_mm": raw_actual_height,
        "min_material_margin_mm": raw_material_margin,
    }
    missing_probe_fields = [
        name for name, value in required_probe_fields.items() if value is None
    ]
    if missing_probe_fields:
        return _error(
            "incomplete_cutout_evidence",
            "cutout probe is missing required field(s): "
            + ", ".join(missing_probe_fields),
        )

    def _finite_number(value, field: str, *, positive: bool = False) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{field} must be a finite number")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{field} must be a finite number") from exc
        if not math.isfinite(number):
            raise ValueError(f"{field} must be a finite number")
        if positive and number <= 0.0:
            raise ValueError(f"{field} must be greater than zero")
        return number

    try:
        cu = _finite_number(raw_center_u, "center_u_mm")
        cz = _finite_number(raw_center_z, "center_z_mm")
        w = _finite_number(raw_width, "width_mm", positive=True)
        h = _finite_number(raw_height, "height_mm", positive=True)
        size_x = _finite_number(
            raw_wall_ref["size_x_mm"], "wall_ref.size_x_mm", positive=True
        )
        size_y = _finite_number(
            raw_wall_ref["size_y_mm"], "wall_ref.size_y_mm", positive=True
        )
        wall_t = _finite_number(
            raw_wall_ref["wall_mm"], "wall_ref.wall_mm", positive=True
        )
        enclosure_height = _finite_number(
            raw_wall_ref["height_mm"], "wall_ref.height_mm", positive=True
        )
        floor = _finite_number(
            raw_wall_ref["floor_mm"], "wall_ref.floor_mm", positive=True
        )
        actual_w = _finite_number(
            raw_actual_width, "actual_width_mm", positive=True
        )
        actual_h = _finite_number(
            raw_actual_height, "actual_height_mm", positive=True
        )
        material_margin = _finite_number(
            raw_material_margin, "min_material_margin_mm", positive=True
        )
        wall_z_max = _finite_number(
            raw_wall_ref.get("rim_bottom_z_mm", enclosure_height),
            "wall_ref.rim_bottom_z_mm",
            positive=True,
        )
    except ValueError as exc:
        return _error("invalid_probe_geometry", str(exc))

    if floor >= enclosure_height or wall_z_max > enclosure_height or wall_z_max <= floor:
        return _error(
            "invalid_probe_geometry",
            "wall_ref.floor_mm must be less than the wall/rim upper bound within height_mm",
        )

    wall_ref = {
        "size_x_mm": size_x,
        "size_y_mm": size_y,
        "height_mm": enclosure_height,
        "floor_mm": floor,
        "wall_mm": wall_t,
        "rim_bottom_z_mm": wall_z_max,
    }

    lateral_axis = "y" if wall in {"+x", "-x"} else "x"
    lateral_half_extent = (size_y if lateral_axis == "y" else size_x) / 2.0
    required_bounds = {
        "lateral_min_mm": cu - w / 2.0,
        "lateral_max_mm": cu + w / 2.0,
        "z_min_mm": cz - h / 2.0,
        "z_max_mm": cz + h / 2.0,
    }
    actual_margin_bounds = {
        "lateral_min_mm": cu - actual_w / 2.0 - material_margin,
        "lateral_max_mm": cu + actual_w / 2.0 + material_margin,
        "z_min_mm": cz - actual_h / 2.0 - material_margin,
        "z_max_mm": cz + actual_h / 2.0 + material_margin,
    }
    bounds = {
        "lateral_axis": lateral_axis,
        "wall_lateral_min_mm": -lateral_half_extent,
        "wall_lateral_max_mm": lateral_half_extent,
        "wall_z_min_mm": floor,
        "wall_z_max_mm": wall_z_max,
        "required_opening": required_bounds,
        "actual_cutout_with_margin": actual_margin_bounds,
    }

    bounds_violations = []
    for label, candidate in (
        ("required opening", required_bounds),
        ("actual cutout plus minimum material margin", actual_margin_bounds),
    ):
        if candidate["lateral_min_mm"] < -lateral_half_extent:
            bounds_violations.append(
                f"{label} extends below the {lateral_axis}-axis wall bound "
                f"({candidate['lateral_min_mm']:.6g} < {-lateral_half_extent:.6g} mm)"
            )
        if candidate["lateral_max_mm"] > lateral_half_extent:
            bounds_violations.append(
                f"{label} extends above the {lateral_axis}-axis wall bound "
                f"({candidate['lateral_max_mm']:.6g} > {lateral_half_extent:.6g} mm)"
            )
        if candidate["z_min_mm"] < floor:
            bounds_violations.append(
                f"{label} extends below the enclosure floor "
                f"({candidate['z_min_mm']:.6g} < {floor:.6g} mm)"
            )
        if candidate["z_max_mm"] > wall_z_max:
            bounds_violations.append(
                f"{label} extends above the enclosure top rim or usable wall below the lid rim "
                f"({candidate['z_max_mm']:.6g} > {wall_z_max:.6g} mm)"
            )

    if bounds_violations:
        return _error(
            "cutout_out_of_wall_bounds",
            "; ".join(bounds_violations),
            wall_ref=wall_ref,
            within_wall_bounds=False,
            bounds=bounds,
        )

    # Include a margin on both sides of the wall so the executed probe spans
    # the entire material thickness despite coincident-face tolerances.
    normal_margin_mm = 1.0
    probe_depth = wall_t + 2.0 * normal_margin_mm
    hw = w / 2.0
    hh = h / 2.0

    def _wall_box(u_min: float, u_size: float, z_min: float, z_size: float):
        if wall == "+x":
            face = size_x / 2.0
            return cq.Solid.makeBox(
                probe_depth,
                u_size,
                z_size,
                pnt=cq.Vector(
                    face - wall_t - normal_margin_mm,
                    u_min,
                    z_min,
                ),
            )
        if wall == "-x":
            face = -size_x / 2.0
            return cq.Solid.makeBox(
                probe_depth,
                u_size,
                z_size,
                pnt=cq.Vector(face - normal_margin_mm, u_min, z_min),
            )
        if wall == "+y":
            face = size_y / 2.0
            return cq.Solid.makeBox(
                u_size,
                probe_depth,
                z_size,
                pnt=cq.Vector(
                    u_min,
                    face - wall_t - normal_margin_mm,
                    z_min,
                ),
            )
        face = -size_y / 2.0
        return cq.Solid.makeBox(
            u_size,
            probe_depth,
            z_size,
            pnt=cq.Vector(u_min, face - normal_margin_mm, z_min),
        )

    try:
        if wall == "+x":
            face = size_x / 2.0
            center_xyz = [face, cu, cz]
        elif wall == "-x":
            face = -size_x / 2.0
            center_xyz = [face, cu, cz]
        elif wall == "+y":
            face = size_y / 2.0
            center_xyz = [cu, face, cz]
        else:
            face = -size_y / 2.0
            center_xyz = [cu, face, cz]

        window = _wall_box(cu - hw, w, cz - hh, h)

        hit = compound.intersect(window)
        vol = float(hit.Volume()) if hit else 0.0
        probe_volume = float(window.Volume())

        actual_left = cu - actual_w / 2.0
        actual_right = cu + actual_w / 2.0
        actual_bottom = cz - actual_h / 2.0
        actual_top = cz + actual_h / 2.0
        strip_specs = {
            "left": (
                actual_left - material_margin,
                material_margin,
                actual_bottom,
                actual_h,
            ),
            "right": (
                actual_right,
                material_margin,
                actual_bottom,
                actual_h,
            ),
            "bottom": (
                actual_left - material_margin,
                actual_w + 2.0 * material_margin,
                actual_bottom - material_margin,
                material_margin,
            ),
            "top": (
                actual_left - material_margin,
                actual_w + 2.0 * material_margin,
                actual_top,
                material_margin,
            ),
        }
        surrounding_material_strips = {}
        for name, (u_min, u_size, z_min, z_size) in strip_specs.items():
            strip = _wall_box(u_min, u_size, z_min, z_size)
            strip_hit = compound.intersect(strip)
            strip_volume = float(strip_hit.Volume()) if strip_hit else 0.0
            expected_material_volume = u_size * z_size * wall_t
            minimum_material_volume = expected_material_volume * 0.95
            surrounding_material_strips[name] = {
                "u_min_mm": u_min,
                "u_max_mm": u_min + u_size,
                "z_min_mm": z_min,
                "z_max_mm": z_min + z_size,
                "intersection_mm3": strip_volume,
                "expected_material_mm3": expected_material_volume,
                "fill_ratio": strip_volume / expected_material_volume,
                "material_present": (
                    strip_volume + 1e-6 >= minimum_material_volume
                ),
                "probe_volume_mm3": float(strip.Volume()),
            }
    except Exception as exc:
        return _error(
            "probe_execution_error",
            f"{type(exc).__name__}: {exc}",
            wall_ref=wall_ref,
            within_wall_bounds=True,
            bounds=bounds,
        )

    opening_clear = vol < 1e-6
    surrounding_material_present = all(
        strip["material_present"] for strip in surrounding_material_strips.values()
    )
    failed_strips = [
        name
        for name, strip in surrounding_material_strips.items()
        if not strip["material_present"]
    ]
    failure_messages = []
    if not opening_clear:
        failure_messages.append(
            f"required opening intersects {vol:.6g} mm^3 of executed geometry"
        )
    if failed_strips:
        failure_messages.append(
            "minimum surrounding wall material is missing in strip(s): "
            + ", ".join(failed_strips)
        )

    return {
        "id": probe_id,
        "kind": "cutout_open",
        "clear": opening_clear and surrounding_material_present,
        "opening_clear": opening_clear,
        "within_wall_bounds": True,
        "surrounding_material_present": surrounding_material_present,
        "surrounding_material_strips": surrounding_material_strips,
        "failure_message": "; ".join(failure_messages) or None,
        "intersection_mm3": vol,
        "required_width_mm": w,
        "required_height_mm": h,
        "actual_width_mm": actual_w,
        "actual_height_mm": actual_h,
        "min_material_margin_mm": material_margin,
        "probe_volume_mm3": probe_volume,
        "wall": wall,
        "center": {
            "u_mm": cu,
            "z_mm": cz,
            "xyz_mm": center_xyz,
        },
        "wall_ref": wall_ref,
        "bounds": bounds,
    }


def _run_vent_pattern_probe(compound, probe: dict) -> dict:
    """Verify an immutable rectangular ventilation pattern from executed geometry.

    Each expected slot reuses the hardened ``cutout_open`` primitive.  Count is
    proven independently by requiring full-thickness material in every
    inter-slot ligament, and effective open area is derived from measured
    obstruction volume divided by the declared wall thickness.
    """
    import math

    import cadquery as cq

    probe_id = probe.get("id")
    raw_wall_ref = probe.get("wall_ref")

    def _error(code: str, message: str, **details) -> dict:
        return {
            "id": probe_id,
            "kind": "vent_pattern",
            "feature": probe.get("feature"),
            "interface": probe.get("interface"),
            "requirement": probe.get("requirement"),
            "clear": False,
            "error_code": code,
            "error": message,
            "failure_message": message,
            "expected_count": probe.get("count"),
            "measured_count": 0,
            "count_verified": False,
            "target_open_area_mm2": probe.get("target_open_area_mm2"),
            "expected_open_area_mm2": None,
            "measured_open_area_mm2": None,
            "open_area_pass": False,
            "slot_results": [],
            "min_ligament_mm": probe.get("min_ligament_mm"),
            "ligament_lower_bound_mm": 0.0,
            "ligament_pass": False,
            "ligament_results": [],
            "protected_zones_clear": False,
            "protected_zone_results": [],
            "wall": probe.get("wall"),
            "wall_ref": raw_wall_ref,
            **details,
        }

    required_fields = (
        "feature",
        "interface",
        "requirement",
        "wall",
        "count",
        "slot_width_mm",
        "slot_height_mm",
        "spacing_mm",
        "center_u_mm",
        "center_z_mm",
        "min_ligament_mm",
        "target_open_area_mm2",
        "corner_radius_mm",
        "slots",
        "protected_zones",
        "keepout_evidence",
        "wall_ref",
    )
    missing = [name for name in required_fields if probe.get(name) is None]
    if missing:
        return _error(
            "incomplete_vent_evidence",
            "vent pattern probe is missing required field(s): " + ", ".join(missing),
        )
    for identity_field in ("feature", "interface", "requirement"):
        identity = probe.get(identity_field)
        if not isinstance(identity, str) or not identity.strip():
            return _error(
                "incomplete_vent_evidence",
                f"{identity_field} must be a non-empty stable id",
            )
    if probe["feature"] != f"vent-pattern-{probe['interface']}":
        return _error(
            "invalid_vent_identity",
            "feature id must be derived from the owning interface as "
            f"vent-pattern-{probe['interface']}",
        )

    wall = probe.get("wall")
    if wall not in {"+x", "-x", "+y", "-y"}:
        return _error(
            "invalid_wall",
            f"wall must be one of ['+x', '+y', '-x', '-y']; got {wall!r}",
        )

    def _finite(value, field: str, *, positive=False, nonnegative=False) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{field} must be a finite number")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{field} must be a finite number") from exc
        if not math.isfinite(number):
            raise ValueError(f"{field} must be a finite number")
        if positive and number <= 0:
            raise ValueError(f"{field} must be greater than zero")
        if nonnegative and number < 0:
            raise ValueError(f"{field} must be non-negative")
        return number

    raw_count = probe.get("count")
    if isinstance(raw_count, bool):
        return _error("invalid_vent_geometry", "count must be a positive integer")
    try:
        count = int(raw_count)
        count_exact = float(raw_count) == count
    except (TypeError, ValueError, OverflowError):
        count = 0
        count_exact = False
    if count <= 0 or not count_exact:
        return _error("invalid_vent_geometry", "count must be a positive integer")

    try:
        slot_width = _finite(probe["slot_width_mm"], "slot_width_mm", positive=True)
        slot_height = _finite(probe["slot_height_mm"], "slot_height_mm", positive=True)
        spacing = _finite(probe["spacing_mm"], "spacing_mm", nonnegative=True)
        center_u = _finite(probe["center_u_mm"], "center_u_mm")
        center_z = _finite(probe["center_z_mm"], "center_z_mm")
        min_ligament = _finite(
            probe["min_ligament_mm"], "min_ligament_mm", positive=True
        )
        target_area = _finite(
            probe["target_open_area_mm2"], "target_open_area_mm2", positive=True
        )
        corner_radius = _finite(
            probe["corner_radius_mm"], "corner_radius_mm", nonnegative=True
        )
    except ValueError as exc:
        return _error("invalid_vent_geometry", str(exc))
    if corner_radius != 0.0:
        return _error(
            "unsupported_corner_radius",
            "vent pattern corner_radius_mm must be 0 because executed geometry is rectangular",
        )
    if spacing + 1e-9 < min_ligament and count > 1:
        return _error(
            "insufficient_declared_ligament",
            f"declared clear spacing {spacing:.6g} mm is below the required "
            f"ligament {min_ligament:.6g} mm",
        )

    if not isinstance(raw_wall_ref, dict):
        return _error(
            "missing_wall_ref",
            "wall_ref must provide size_x_mm, size_y_mm, height_mm, floor_mm, and wall_mm",
        )
    wall_fields = (
        "size_x_mm",
        "size_y_mm",
        "height_mm",
        "floor_mm",
        "wall_mm",
        "rim_bottom_z_mm",
    )
    missing_wall = [name for name in wall_fields if name not in raw_wall_ref]
    if missing_wall:
        return _error(
            "incomplete_wall_ref",
            "wall_ref is missing required field(s): " + ", ".join(missing_wall),
        )
    try:
        wall_ref = {
            name: _finite(raw_wall_ref[name], f"wall_ref.{name}", positive=True)
            for name in wall_fields
        }
    except ValueError as exc:
        return _error("invalid_vent_geometry", str(exc))
    if (
        wall_ref["floor_mm"] >= wall_ref["rim_bottom_z_mm"]
        or wall_ref["rim_bottom_z_mm"] > wall_ref["height_mm"]
    ):
        return _error(
            "invalid_vent_geometry",
            "wall_ref must place floor_mm below rim_bottom_z_mm within height_mm",
        )

    raw_slots = probe.get("slots")
    if not isinstance(raw_slots, list) or len(raw_slots) != count:
        return _error(
            "invalid_slot_manifest",
            f"slots must contain exactly {count} immutable slot record(s)",
        )
    total_width = count * slot_width + (count - 1) * spacing
    first_center = center_u - total_width / 2.0 + slot_width / 2.0
    slots = []
    seen_slot_ids = set()
    for index, raw_slot in enumerate(raw_slots):
        if not isinstance(raw_slot, dict):
            return _error(
                "invalid_slot_manifest", f"slots[{index}] must be an object"
            )
        slot_required = (
            "id",
            "center_u_mm",
            "center_z_mm",
            "width_mm",
            "height_mm",
            "corner_radius_mm",
        )
        missing_slot = [name for name in slot_required if raw_slot.get(name) is None]
        if missing_slot:
            return _error(
                "invalid_slot_manifest",
                f"slots[{index}] missing field(s): {', '.join(missing_slot)}",
            )
        slot_id = raw_slot["id"]
        if not isinstance(slot_id, str) or not slot_id or slot_id in seen_slot_ids:
            return _error(
                "invalid_slot_manifest",
                f"slots[{index}].id must be a unique non-empty string",
            )
        seen_slot_ids.add(slot_id)
        expected_slot_id = f"vent-slot-{probe['interface']}-{index}"
        if slot_id != expected_slot_id:
            return _error(
                "invalid_slot_manifest",
                f"slots[{index}].id must be the stable id {expected_slot_id!r}",
            )
        try:
            slot = {
                "id": slot_id,
                "center_u_mm": _finite(
                    raw_slot["center_u_mm"], f"slots[{index}].center_u_mm"
                ),
                "center_z_mm": _finite(
                    raw_slot["center_z_mm"], f"slots[{index}].center_z_mm"
                ),
                "width_mm": _finite(
                    raw_slot["width_mm"], f"slots[{index}].width_mm", positive=True
                ),
                "height_mm": _finite(
                    raw_slot["height_mm"], f"slots[{index}].height_mm", positive=True
                ),
                "corner_radius_mm": _finite(
                    raw_slot["corner_radius_mm"],
                    f"slots[{index}].corner_radius_mm",
                    nonnegative=True,
                ),
            }
        except ValueError as exc:
            return _error("invalid_slot_manifest", str(exc))
        expected_center = first_center + index * (slot_width + spacing)
        mismatches = []
        if abs(slot["center_u_mm"] - expected_center) > 1e-7:
            mismatches.append(f"center_u_mm must be {expected_center:.9g}")
        if abs(slot["center_z_mm"] - center_z) > 1e-7:
            mismatches.append(f"center_z_mm must be {center_z:.9g}")
        if abs(slot["width_mm"] - slot_width) > 1e-7:
            mismatches.append(f"width_mm must be {slot_width:.9g}")
        if abs(slot["height_mm"] - slot_height) > 1e-7:
            mismatches.append(f"height_mm must be {slot_height:.9g}")
        if slot["corner_radius_mm"] != 0.0:
            mismatches.append("corner_radius_mm must be 0")
        if mismatches:
            return _error(
                "invalid_slot_manifest",
                f"slots[{index}] does not match the canonical pattern: "
                + "; ".join(mismatches),
            )
        slots.append(slot)

    raw_zones = probe.get("protected_zones")
    if not isinstance(raw_zones, list):
        return _error(
            "invalid_protected_zones", "protected_zones must be an explicit list"
        )
    zones = []
    seen_zone_ids = set()
    for index, raw_zone in enumerate(raw_zones):
        if not isinstance(raw_zone, dict):
            return _error(
                "invalid_protected_zones", f"protected_zones[{index}] must be an object"
            )
        zone_required = (
            "id",
            "center_u_mm",
            "center_z_mm",
            "width_mm",
            "height_mm",
            "require_material",
        )
        missing_zone = [name for name in zone_required if raw_zone.get(name) is None]
        if missing_zone:
            return _error(
                "invalid_protected_zones",
                f"protected_zones[{index}] missing field(s): {', '.join(missing_zone)}",
            )
        zone_id = raw_zone["id"]
        if not isinstance(zone_id, str) or not zone_id or zone_id in seen_zone_ids:
            return _error(
                "invalid_protected_zones",
                f"protected_zones[{index}].id must be a unique non-empty string",
            )
        seen_zone_ids.add(zone_id)
        if not isinstance(raw_zone["require_material"], bool):
            return _error(
                "invalid_protected_zones",
                f"protected_zones[{index}].require_material must be boolean",
            )
        try:
            zones.append({
                "id": zone_id,
                "center_u_mm": _finite(
                    raw_zone["center_u_mm"],
                    f"protected_zones[{index}].center_u_mm",
                ),
                "center_z_mm": _finite(
                    raw_zone["center_z_mm"],
                    f"protected_zones[{index}].center_z_mm",
                ),
                "width_mm": _finite(
                    raw_zone["width_mm"],
                    f"protected_zones[{index}].width_mm",
                    positive=True,
                ),
                "height_mm": _finite(
                    raw_zone["height_mm"],
                    f"protected_zones[{index}].height_mm",
                    positive=True,
                ),
                "require_material": raw_zone["require_material"],
                "note": str(raw_zone.get("note", "")),
            })
        except ValueError as exc:
            return _error("invalid_protected_zones", str(exc))

    lateral_extent = (
        wall_ref["size_y_mm"] if wall in {"+x", "-x"} else wall_ref["size_x_mm"]
    )
    lateral_min = -lateral_extent / 2.0
    lateral_max = lateral_extent / 2.0
    for zone in zones:
        if (
            zone["center_u_mm"] - zone["width_mm"] / 2.0 < lateral_min
            or zone["center_u_mm"] + zone["width_mm"] / 2.0 > lateral_max
            or zone["center_z_mm"] - zone["height_mm"] / 2.0 < wall_ref["floor_mm"]
            or zone["center_z_mm"] + zone["height_mm"] / 2.0
            > wall_ref["rim_bottom_z_mm"]
        ):
            return _error(
                "protected_zone_out_of_wall_bounds",
                f"protected zone {zone['id']} must lie wholly within the intended wall, "
                "above the floor and below the rim",
            )

    keepout_evidence = probe.get("keepout_evidence")
    required_keepout = (
        "method",
        "selected_wall",
        "evaluated_zone_ids",
        "zones_reaching_wall",
        "collisions",
        "status",
    )
    if not isinstance(keepout_evidence, dict):
        return _error("missing_keepout_evidence", "keepout_evidence must be an object")
    missing_keepout = [
        key for key in required_keepout if key not in keepout_evidence
    ]
    if missing_keepout:
        return _error(
            "missing_keepout_evidence",
            f"keepout_evidence missing field(s): {', '.join(missing_keepout)}",
        )
    if (
        keepout_evidence["selected_wall"] != wall
        or keepout_evidence["status"] != "pass"
        or keepout_evidence["collisions"] != []
        or not isinstance(keepout_evidence["evaluated_zone_ids"], list)
        or not keepout_evidence["evaluated_zone_ids"]
        or not isinstance(keepout_evidence["zones_reaching_wall"], list)
        or set(keepout_evidence["zones_reaching_wall"]) != {zone["id"] for zone in zones}
    ):
        return _error(
            "invalid_keepout_evidence",
            "keepout_evidence does not prove the selected wall's protected-zone set",
        )

    slot_results = []
    measured_open_area = 0.0
    measured_count = 0
    for slot in slots:
        slot_probe = {
            "id": slot["id"],
            "kind": "cutout_open",
            "wall": wall,
            "center_u_mm": slot["center_u_mm"],
            "center_z_mm": slot["center_z_mm"],
            "width_mm": slot_width,
            "height_mm": slot_height,
            "actual_width_mm": slot["width_mm"],
            "actual_height_mm": slot["height_mm"],
            "min_material_margin_mm": min_ligament,
            "wall_ref": wall_ref,
        }
        result = _run_cutout_open_probe(compound, slot_probe)
        obstruction = result.get("intersection_mm3")
        if isinstance(obstruction, (int, float)) and math.isfinite(float(obstruction)):
            effective_area = max(
                0.0,
                slot_width * slot_height - float(obstruction) / wall_ref["wall_mm"],
            )
        else:
            effective_area = 0.0
        result = {
            **result,
            "expected_slot": slot,
            "effective_open_area_mm2": effective_area,
        }
        slot_results.append(result)
        measured_open_area += effective_area
        if result.get("opening_clear") is True:
            measured_count += 1

    normal_margin = 1.0
    probe_depth = wall_ref["wall_mm"] + 2.0 * normal_margin

    def _wall_box(u_min: float, u_size: float, z_min: float, z_size: float):
        if wall == "+x":
            face = wall_ref["size_x_mm"] / 2.0
            return cq.Solid.makeBox(
                probe_depth,
                u_size,
                z_size,
                pnt=cq.Vector(
                    face - wall_ref["wall_mm"] - normal_margin, u_min, z_min
                ),
            )
        if wall == "-x":
            face = -wall_ref["size_x_mm"] / 2.0
            return cq.Solid.makeBox(
                probe_depth,
                u_size,
                z_size,
                pnt=cq.Vector(face - normal_margin, u_min, z_min),
            )
        if wall == "+y":
            face = wall_ref["size_y_mm"] / 2.0
            return cq.Solid.makeBox(
                u_size,
                probe_depth,
                z_size,
                pnt=cq.Vector(
                    u_min, face - wall_ref["wall_mm"] - normal_margin, z_min
                ),
            )
        face = -wall_ref["size_y_mm"] / 2.0
        return cq.Solid.makeBox(
            u_size,
            probe_depth,
            z_size,
            pnt=cq.Vector(u_min, face - normal_margin, z_min),
        )

    ligament_results = []
    try:
        for index, (left, right) in enumerate(zip(slots, slots[1:])):
            u_min = left["center_u_mm"] + slot_width / 2.0
            gap = right["center_u_mm"] - slot_width / 2.0 - u_min
            strip = _wall_box(
                u_min, gap, center_z - slot_height / 2.0, slot_height
            )
            hit = compound.intersect(strip)
            volume = float(hit.Volume()) if hit else 0.0
            expected_volume = gap * slot_height * wall_ref["wall_mm"]
            fill_ratio = volume / expected_volume if expected_volume > 0 else 0.0
            material_present = volume + 1e-6 >= expected_volume
            ligament_results.append({
                "id": f"ligament-{index}",
                "left_slot": left["id"],
                "right_slot": right["id"],
                "u_min_mm": u_min,
                "u_max_mm": u_min + gap,
                "gap_mm": gap,
                "required_min_ligament_mm": min_ligament,
                "intersection_mm3": volume,
                "expected_material_mm3": expected_volume,
                "fill_ratio": fill_ratio,
                "material_present": material_present,
                "proven_ligament_lower_bound_mm": gap if material_present else 0.0,
            })

        protected_zone_results = []
        for zone in zones:
            box = _wall_box(
                zone["center_u_mm"] - zone["width_mm"] / 2.0,
                zone["width_mm"],
                zone["center_z_mm"] - zone["height_mm"] / 2.0,
                zone["height_mm"],
            )
            hit = compound.intersect(box)
            volume = float(hit.Volume()) if hit else 0.0
            expected_volume = (
                zone["width_mm"] * zone["height_mm"] * wall_ref["wall_mm"]
            )
            fill_ratio = volume / expected_volume
            material_present = volume + 1e-6 >= expected_volume
            zone_u_min = zone["center_u_mm"] - zone["width_mm"] / 2.0
            zone_u_max = zone["center_u_mm"] + zone["width_mm"] / 2.0
            zone_z_min = zone["center_z_mm"] - zone["height_mm"] / 2.0
            zone_z_max = zone["center_z_mm"] + zone["height_mm"] / 2.0
            overlapping_slots = [
                slot["id"]
                for slot in slots
                if (
                    slot["center_u_mm"] - slot["width_mm"] / 2.0 < zone_u_max
                    and slot["center_u_mm"] + slot["width_mm"] / 2.0 > zone_u_min
                    and slot["center_z_mm"] - slot["height_mm"] / 2.0 < zone_z_max
                    and slot["center_z_mm"] + slot["height_mm"] / 2.0 > zone_z_min
                )
            ]
            zone_clear = not overlapping_slots and (
                material_present if zone["require_material"] else True
            )
            protected_zone_results.append({
                **zone,
                "intersection_mm3": volume,
                "expected_material_mm3": expected_volume,
                "fill_ratio": fill_ratio,
                "material_present": material_present,
                "overlapping_slot_ids": overlapping_slots,
                "clear": zone_clear,
            })
    except Exception as exc:
        return _error(
            "probe_execution_error",
            f"{type(exc).__name__}: {exc}",
            slot_results=slot_results,
            measured_count=measured_count,
            measured_open_area_mm2=measured_open_area,
        )

    all_slots_clear = all(result.get("clear") is True for result in slot_results)
    ligament_pass = all(
        result["material_present"] and result["gap_mm"] + 1e-9 >= min_ligament
        for result in ligament_results
    )
    if ligament_results:
        ligament_lower_bound = min(
            result["proven_ligament_lower_bound_mm"] for result in ligament_results
        )
    else:
        side_strips = slot_results[0].get("surrounding_material_strips", {})
        side_material = all(
            side_strips.get(side, {}).get("material_present")
            for side in ("left", "right")
        )
        ligament_pass = bool(side_material)
        ligament_lower_bound = min_ligament if side_material else 0.0
    count_verified = measured_count == count and ligament_pass
    open_area_pass = measured_open_area + 1e-6 >= target_area
    protected_zones_clear = all(
        result["clear"] for result in protected_zone_results
    )

    failures = []
    if not all_slots_clear:
        failures.append("one or more expected vent windows are obstructed or lack wall margins")
    if not count_verified:
        failures.append(
            f"expected {count} independent slots with intact ligaments; measured "
            f"{measured_count} clear window(s)"
        )
    if not open_area_pass:
        failures.append(
            f"measured open area {measured_open_area:.6g} mm^2 is below target "
            f"{target_area:.6g} mm^2"
        )
    if not ligament_pass:
        failures.append(
            f"executed inter-slot material does not prove the {min_ligament:.6g} mm "
            "minimum ligament"
        )
    failed_zones = [result["id"] for result in protected_zone_results if not result["clear"]]
    if failed_zones:
        failures.append(
            "vent openings collide with a protected zone or required wall material is missing in "
            "zone(s): " + ", ".join(failed_zones)
        )

    clear = (
        all_slots_clear
        and count_verified
        and open_area_pass
        and ligament_pass
        and protected_zones_clear
    )
    return {
        "id": probe_id,
        "kind": "vent_pattern",
        "feature": probe.get("feature"),
        "interface": probe.get("interface"),
        "requirement": probe.get("requirement"),
        "clear": clear,
        "failure_message": "; ".join(failures) or None,
        "expected_count": count,
        "measured_count": measured_count,
        "count_verified": count_verified,
        "expected_open_area_mm2": count * slot_width * slot_height,
        "target_open_area_mm2": target_area,
        "measured_open_area_mm2": measured_open_area,
        "open_area_pass": open_area_pass,
        "slot_results": slot_results,
        "min_ligament_mm": min_ligament,
        "ligament_lower_bound_mm": ligament_lower_bound,
        "ligament_pass": ligament_pass,
        "ligament_results": ligament_results,
        "protected_zones_clear": protected_zones_clear,
        "protected_zone_results": protected_zone_results,
        "keepout_evidence": keepout_evidence,
        "wall": wall,
        "wall_ref": wall_ref,
    }


def _run_material_present_probe(compound, probe: dict) -> dict:
    """1 mm cube at origin must intersect material.

    Result: present=True when intersection volume > threshold.
    """
    import cadquery as cq

    origin = probe["origin"]
    side = 1.0  # mm
    cube = cq.Solid.makeBox(
        side, side, side,
        pnt=cq.Vector(origin[0] - side / 2, origin[1] - side / 2, origin[2] - side / 2),
    )
    hit = compound.intersect(cube)
    vol = float(hit.Volume()) if hit else 0.0
    return {
        "id": probe["id"],
        "kind": "material_present",
        "present": vol > 1e-6,
        "intersection_mm3": vol,
    }


# ---------------------------------------------------------------------------
# Main facts + export routine
# ---------------------------------------------------------------------------


def _facts_and_exports(result, cfg):
    import cadquery as cq
    from cadquery import Vector  # noqa: F401 — kept for legacy callers

    if hasattr(result, "vals"):
        shapes = result.vals()
        if not shapes:
            raise ValueError("build returned an empty Workplane")
    else:
        shapes = [result]
    solids = [solid for shape in shapes for solid in shape.Solids()]
    if not solids:
        raise ValueError("build returned geometry with no solid bodies")
    compound = cq.Compound.makeCompound(solids) if len(solids) != 1 else solids[0]
    bb = compound.BoundingBox()
    original_volume = float(compound.Volume())
    facts = {
        "solid_count": len(solids),
        "is_valid": bool(compound.isValid()),
        "volume_mm3": original_volume,
        "bbox_mm": {
            "min": [bb.xmin, bb.ymin, bb.zmin],
            "max": [bb.xmax, bb.ymax, bb.zmax],
        },
        "center_of_mass": list(compound.Center().toTuple()),
    }

    # --- min-wall estimate (probe-box method) ---
    try:
        facts["min_wall_mm_est"] = _estimate_min_wall(compound, bb)
    except Exception as e:
        facts["min_wall_mm_est"] = None
        facts["min_wall_error"] = f"{type(e).__name__}: {e}"

    diag = (
        (bb.xmax - bb.xmin) ** 2 + (bb.ymax - bb.ymin) ** 2 + (bb.zmax - bb.zmin) ** 2
    ) ** 0.5

    hole_results = []
    for probe in cfg.get("hole_probes", []):
        try:
            # Determine probe kind; fall back to bore_clear for legacy probes
            # that lack the "kind" key (backward-compat with pre-U07 configs).
            kind = probe.get("kind", "bore_clear")

            if kind == "bore_clear":
                hole_results.append(_run_bore_clear_probe(compound, probe, diag))

            elif kind == "zone_clear":
                hole_results.append(_run_zone_clear_probe(compound, probe))

            elif kind == "cutout_open":
                hole_results.append(_run_cutout_open_probe(compound, probe))

            elif kind == "vent_pattern":
                hole_results.append(_run_vent_pattern_probe(compound, probe))

            elif kind == "material_present":
                hole_results.append(_run_material_present_probe(compound, probe))

            else:
                hole_results.append({
                    "id": probe.get("id"),
                    "kind": kind,
                    "error": f"unknown probe kind: {kind!r}",
                })

        except Exception as e:  # probe failure is data, not a crash
            hole_results.append({"id": probe.get("id"), "error": f"{type(e).__name__}: {e}"})

    facts["hole_probes"] = hole_results

    out_dir = cfg["out_dir"]
    os.makedirs(out_dir, exist_ok=True)
    name = cfg.get("name", "part")
    exports = {}
    step_path = f"{out_dir}/{name}.step"
    stl_path = f"{out_dir}/{name}.stl"
    cq.exporters.export(cq.Workplane(obj=compound), step_path)
    cq.exporters.export(cq.Workplane(obj=compound), stl_path)
    exports["step"] = step_path
    exports["stl"] = stl_path

    # --- STEP reimport check ---
    reimported_solid_count = None
    try:
        from cadquery import importers

        reimported = importers.importStep(step_path)
        # importStep returns a Workplane; use lowercase .solids().vals()
        ri_solids = reimported.solids().vals() if hasattr(reimported, "solids") else []
        reimported_solid_count = len(ri_solids)
        ri_vol = sum(float(s.Volume()) for s in ri_solids)
        delta_frac = abs(ri_vol - original_volume) / max(original_volume, 1e-9)
        exports["step_reimport_ok"] = bool(ri_solids and delta_frac < 0.01)
    except Exception as e:
        exports["step_reimport_ok"] = False
        exports["step_reimport_error"] = f"{type(e).__name__}: {e}"
    if reimported_solid_count is not None and reimported_solid_count != len(solids):
        raise RuntimeError(
            "STEP export changed the generated solid count "
            f"from {len(solids)} to {reimported_solid_count}"
        )

    # Independent STEP/BREP measurement is authoritative for mechanical
    # validation.  Legacy in-memory probes remain available as compatibility
    # diagnostics, but declarations and estimates cannot become measured pass
    # evidence through this adapter.
    from cad_runner.step_measurements import measure_step_file

    measured_hole_probes = []
    for probe in cfg.get("hole_probes", []):
        kind = probe.get("kind", "bore_clear")
        center = probe.get("center_mm", probe.get("origin"))
        diameter = probe.get("diameter_mm", probe.get("dia_mm"))
        if kind != "bore_clear" or center is None or diameter is None:
            continue
        measured = {
            "id": probe.get("id", f"hole-probe-{len(measured_hole_probes):04d}"),
            "center_mm": center,
            "diameter_mm": diameter,
        }
        for key in (
            "axis",
            "axial_tolerance_mm",
            "center_tolerance_mm",
            "diameter_tolerance_mm",
        ):
            if key in probe:
                measured[key] = probe[key]
        measured_hole_probes.append(measured)
    facts["measured_geometry"] = measure_step_file(
        step_path,
        hole_probes=measured_hole_probes,
        wall_probes=cfg.get("wall_probes", []),
    )
    measured_facts = facts["measured_geometry"].get("facts")
    artifact_sha256 = (
        measured_facts.get("source_sha256")
        if isinstance(measured_facts, dict)
        else None
    )
    if isinstance(artifact_sha256, str):
        for probe_result in hole_results:
            if isinstance(probe_result, dict):
                probe_result["artifact_sha256"] = artifact_sha256

    # --- GLB export attempt ---
    glb_path = f"{out_dir}/{name}.glb"
    try:
        assy = cq.Assembly()
        assy.add(compound)
        assy.save(glb_path)
        exports["glb"] = glb_path
    except Exception:
        # Try alternate exporters path if Assembly.save doesn't support glb
        try:
            cq.exporters.export(cq.Workplane(obj=compound), glb_path)
            exports["glb"] = glb_path
        except Exception as e2:
            exports["glb_error"] = f"{type(e2).__name__}: {e2}"

    facts["exports"] = exports
    return facts


def main():
    cfg = json.loads(open(sys.argv[1]).read())
    try:
        build = _load_build(cfg["script"])
        build_started = time.monotonic()
        result = build(cfg.get("params", {}))
        build_seconds = time.monotonic() - build_started
        facts = _facts_and_exports(result, cfg)
        facts["build_seconds"] = build_seconds
        print(json.dumps({"status": "ok", "facts": facts}))
    except Exception as e:
        diagnostic = diagnose_cadquery_exception(e, cfg.get("script"))
        if diagnostic is None:
            error_type = type(e).__name__
            error = str(e)
        else:
            error_type, error = diagnostic
        print(json.dumps({
            "status": "error",
            "error_type": error_type,
            "error": error,
            "traceback": traceback.format_exc()[-3000:],
        }))
        sys.exit(0)  # structured error is a successful report


if __name__ == "__main__":
    main()
