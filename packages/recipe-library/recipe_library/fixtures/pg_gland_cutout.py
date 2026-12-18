"""Parametric PG cable-gland panel cutout tools."""

from __future__ import annotations

import math
from typing import Final

import cadquery as cq


# Recommended panel-bore diameters in millimetres.  These nominal clearances are
# intentionally data, not threaded geometry: PG glands normally clamp through a
# plain panel opening with a locknut.
PG_GLAND_CUTOUTS: Final[dict[str, float]] = {
    "PG7": 12.5,
    "PG9": 15.2,
    "PG11": 18.6,
    "PG13.5": 20.4,
    "PG16": 22.5,
    "PG21": 28.3,
    "PG29": 37.0,
    "PG36": 47.0,
    "PG42": 54.0,
    "PG48": 59.3,
}
_MINIMUM_RECESS_THROAT: Final = 0.4


def _bounded(value: float, minimum: float, maximum: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = minimum
    if not math.isfinite(result):
        result = maximum if result > 0.0 else minimum
    return min(max(result, minimum), maximum)


def normalize_pg_size(pg_size: object = "PG13.5") -> str:
    """Return a supported PG designation, snapping unknown numerics safely."""
    raw = str(pg_size).strip().upper().replace(" ", "").replace("-", "")
    if raw in PG_GLAND_CUTOUTS:
        return raw
    if raw.startswith("PG"):
        raw = raw[2:]
    try:
        nominal = float(raw)
    except (TypeError, ValueError):
        return "PG13.5"
    if not math.isfinite(nominal):
        return "PG13.5"
    candidates = [(float(key[2:]), key) for key in PG_GLAND_CUTOUTS]
    return min(candidates, key=lambda item: (abs(item[0] - nominal), item[0]))[1]


def build_pg_gland_cutout(
    pg_size: str = "PG13.5",
    *,
    panel_thickness: float = 3.0,
    fit_clearance: float = 0.2,
    custom_diameter: float | None = None,
    entry_chamfer: float = 0.4,
    anti_rotation_flat: float = 0.0,
    flange_recess_diameter: float | None = None,
    flange_recess_depth: float = 0.0,
) -> cq.Workplane:
    """Build a negative tool for a PG cable-gland opening.

    The cutter spans slightly beyond both panel faces and points along +Z.
    ``anti_rotation_flat`` removes a chord from the circular cutter to leave a
    D-flat in the panel.  An optional larger entry-side recess can seat a gland
    shoulder or sealing washer.  ``custom_diameter`` supports vendor-specific
    glands while retaining the PG designation as metadata.
    """
    pg_size = normalize_pg_size(pg_size)
    panel_thickness = _bounded(panel_thickness, 0.2, 100.0)
    fit_clearance = _bounded(fit_clearance, 0.0, 3.0)
    nominal_diameter = PG_GLAND_CUTOUTS[pg_size]
    requested_diameter = nominal_diameter if custom_diameter is None else custom_diameter
    bore_diameter = _bounded(requested_diameter, 2.0, 250.0) + 2.0 * fit_clearance
    bore_radius = bore_diameter / 2.0
    entry_chamfer = _bounded(entry_chamfer, 0.0, min(5.0, panel_thickness))
    anti_rotation_flat = _bounded(
        anti_rotation_flat,
        0.0,
        max(0.0, bore_radius - 0.5),
    )

    overcut = max(0.1, panel_thickness * 0.02)
    total_depth = panel_thickness + 2.0 * overcut
    cutter = (
        cq.Workplane("XY")
        .workplane(offset=-overcut)
        .circle(bore_radius)
        .extrude(total_depth)
    )

    if entry_chamfer > 0.01:
        lead_in = (
            cq.Workplane("XY")
            .workplane(offset=-overcut)
            .circle(bore_radius + entry_chamfer)
            .workplane(offset=entry_chamfer + overcut)
            .circle(bore_radius)
            .loft(combine=True)
        )
        cutter = cutter.union(lead_in)

    if anti_rotation_flat > 0.01:
        removal_width = anti_rotation_flat + 2.0 * overcut
        removal = (
            cq.Workplane("XY")
            .transformed(
                offset=(
                    bore_radius - anti_rotation_flat / 2.0 + overcut / 2.0,
                    0.0,
                    -overcut,
                )
            )
            .box(
                removal_width,
                bore_diameter + 4.0 * overcut,
                total_depth,
                centered=(True, True, False),
            )
        )
        cutter = cutter.cut(removal)

    if flange_recess_diameter is not None and flange_recess_depth != 0.0:
        recess_diameter = _bounded(
            flange_recess_diameter,
            bore_diameter,
            350.0,
        )
        maximum_recess_depth = max(
            0.0,
            panel_thickness - _MINIMUM_RECESS_THROAT,
        )
        recess_depth = _bounded(
            flange_recess_depth,
            0.0,
            maximum_recess_depth,
        )
        if recess_depth > 0.01 and recess_diameter > bore_diameter + 0.01:
            recess = (
                cq.Workplane("XY")
                .workplane(offset=-overcut)
                .circle(recess_diameter / 2.0)
                .extrude(recess_depth + overcut)
            )
            cutter = cutter.union(recess)

    cutter = cutter.clean().tag("pg_gland_cutout")
    cutter = cutter.faces("<Z").tag("panel_entry").end()
    cutter = cutter.faces("%Cylinder").tag("gland_bore").end()
    return cutter


def apply_pg_gland_cutout(
    panel: cq.Workplane,
    position: tuple[float, float, float] = (0.0, 0.0, 0.0),
    **parameters: object,
) -> cq.Workplane:
    """Cut a generated PG tool from a panel whose thickness runs along +Z."""
    try:
        x, y, z = (float(coordinate) for coordinate in position)
    except (TypeError, ValueError, OverflowError):
        x, y, z = 0.0, 0.0, 0.0
    if not all(math.isfinite(value) for value in (x, y, z)):
        x, y, z = 0.0, 0.0, 0.0
    result = panel.cut(build_pg_gland_cutout(**parameters).translate((x, y, z))).clean()
    result = result.faces("%Cylinder").tag("pg_gland_interface").end()
    return result


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point returning the negative cutout tool."""
    return build_pg_gland_cutout(**parameters)


__all__ = [
    "PG_GLAND_CUTOUTS",
    "apply_pg_gland_cutout",
    "build",
    "build_pg_gland_cutout",
    "normalize_pg_size",
]
