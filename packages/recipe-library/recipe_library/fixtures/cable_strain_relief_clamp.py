"""Parametric split-block cable strain-relief clamp."""

from __future__ import annotations

import math

import cadquery as cq

from .hardware import (
    cut_hole,
    get_fastener_spec,
    normalize_hole_style,
    normalize_screw_type,
)


_MINIMUM_HOLE_THROAT = 0.4
_MINIMUM_PRINTABLE_LIGAMENT = 1.0
_EPSILON = 0.05


def _bounded(value: float, minimum: float, maximum: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = minimum
    if not math.isfinite(result):
        result = maximum if result > 0.0 else minimum
    return min(max(result, minimum), maximum)


def _bounded_int(value: int, minimum: int, maximum: int) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        result = minimum
    return min(max(result, minimum), maximum)


def _minimum_hole_stock_thickness(
    baseline: float,
    screw_type: str,
    hole_style: str,
) -> float:
    """Preserve the canonical entry feature plus a smaller-hole throat."""
    fastener = get_fastener_spec(screw_type)
    if hole_style == "counterbore":
        entry_depth = fastener.counterbore_depth
    elif hole_style == "countersink":
        entry_depth = (
            (fastener.countersink_diameter - fastener.clearance_diameter)
            / 2.0
            / math.tan(math.radians(fastener.countersink_angle / 2.0))
        )
    elif hole_style == "heat_set":
        entry_depth = min(1.2, max(0.6, fastener.heat_set_diameter * 0.2))
    else:
        return baseline
    return max(baseline, entry_depth + _MINIMUM_HOLE_THROAT)


def _mounting_hole_envelope(screw_type: str, hole_style: str) -> float:
    """Return the widest diameter removed at a mounting-hole entry."""
    fastener = get_fastener_spec(screw_type)
    return {
        "clearance": fastener.clearance_diameter,
        "tapped": fastener.tapped_diameter,
        "heat_set": fastener.heat_set_mouth_diameter,
        "counterbore": fastener.counterbore_diameter,
        "countersink": fastener.countersink_diameter,
    }[hole_style]


def _tag_mounting_faces(
    clamp: cq.Workplane,
    entry_z_values: tuple[float, float],
) -> None:
    """Tag only upward planar faces through which the clamp screws enter."""
    faces = []
    for face in clamp.faces("%Plane").vals():
        if face.normalAt().z <= 0.9:
            continue
        if any(
            abs(face.Center().z - entry_z) <= _EPSILON
            for entry_z in entry_z_values
        ):
            faces.append(face)
    clamp.newObject(faces).tag("mounting_faces")


def _tag_cable_channels(
    clamp: cq.Workplane,
    cable_x_values: list[float],
) -> None:
    """Tag only cylindrical passage faces at the requested cable centers."""
    faces = []
    for face in clamp.faces("%Cylinder").vals():
        if any(
            abs(face.Center().x - cable_x) <= _EPSILON
            for cable_x in cable_x_values
        ):
            faces.append(face)
    clamp.newObject(faces).tag("cable_channels")


def _transverse_cylinder(
    radius: float,
    length: float,
    x: float,
    z: float,
) -> cq.Workplane:
    overcut = 0.1
    return (
        cq.Workplane("XY")
        .circle(radius)
        .extrude(length + 2.0 * overcut)
        .rotate((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), -90.0)
        .translate((x, -length / 2.0 - overcut, z))
    )


def build_cable_strain_relief_clamp(
    cable_diameter: float = 6.0,
    *,
    cable_count: int = 1,
    cable_pitch: float | None = None,
    clamp_depth: float = 12.0,
    wall_thickness: float = 2.0,
    fit_clearance: float = 0.2,
    compression: float = 0.15,
    exploded_gap: float = 0.0,
    screw_type: str = "M3",
    hole_style: str = "counterbore",
) -> cq.Workplane:
    """Build a two-piece clamp for one to four parallel round cables.

    Cable passages run along Y and split exactly at their centreline, so the
    cable can be installed without feeding a connector through the clamp.
    ``compression`` intentionally undersizes each passage for strain relief;
    ``exploded_gap`` can separate the cap for presentation.  Both clamp screws
    use standardized ``screw_type``/``hole_style`` geometry.
    """
    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    fastener = get_fastener_spec(screw_type)
    cable_diameter = _bounded(cable_diameter, 1.0, 100.0)
    cable_count = _bounded_int(cable_count, 1, 4)
    wall_thickness = _bounded(wall_thickness, 0.8, 20.0)
    fit_clearance = _bounded(fit_clearance, 0.0, 3.0)
    compression = _bounded(compression, 0.0, cable_diameter * 0.25)
    passage_diameter = max(
        0.8,
        cable_diameter + 2.0 * fit_clearance - compression,
    )
    passage_radius = passage_diameter / 2.0
    mounting_envelope = _mounting_hole_envelope(screw_type, hole_style)
    minimum_pitch = passage_diameter + wall_thickness
    requested_pitch = minimum_pitch if cable_pitch is None else cable_pitch
    cable_pitch = _bounded(requested_pitch, minimum_pitch, 150.0)
    minimum_depth = fastener.counterbore_diameter + 2.0
    clamp_depth = _bounded(clamp_depth, minimum_depth, 250.0)
    exploded_gap = _bounded(exploded_gap, 0.0, 100.0)

    block_half_height = _minimum_hole_stock_thickness(
        passage_radius + wall_thickness,
        screw_type,
        hole_style,
    )
    cable_span = (cable_count - 1) * cable_pitch
    cable_x_values = [
        -cable_span / 2.0 + index * cable_pitch
        for index in range(cable_count)
    ]
    cable_outer_x = cable_span / 2.0 + passage_radius
    lateral_ligament = max(wall_thickness, _MINIMUM_PRINTABLE_LIGAMENT)
    mounting_margin = mounting_envelope + 2.0 * lateral_ligament
    block_width = 2.0 * (cable_outer_x + mounting_margin)
    screw_x = cable_outer_x + mounting_margin / 2.0

    lower = cq.Workplane("XY").box(
        block_width,
        clamp_depth,
        block_half_height,
        centered=(True, True, False),
    )
    upper = (
        cq.Workplane("XY")
        .transformed(offset=(0.0, 0.0, block_half_height))
        .box(
            block_width,
            clamp_depth,
            block_half_height,
            centered=(True, True, False),
        )
    )

    # Drill while each half still has one unambiguous planar entry face.  The
    # cable passages split that face into coplanar regions, which can otherwise
    # make CadQuery choose a surprising local origin for the pending points.
    screw_points = [(-screw_x, 0.0), (screw_x, 0.0)]
    lower = cut_hole(
        lower.faces(">Z").workplane().pushPoints(screw_points),
        screw_type=screw_type,
        hole_style=hole_style,
        depth=block_half_height + 0.2,
    )
    upper = cut_hole(
        upper.faces(">Z").workplane().pushPoints(screw_points),
        screw_type=screw_type,
        hole_style=hole_style,
        depth=block_half_height + 0.2,
    )

    for cable_x in cable_x_values:
        channel = _transverse_cylinder(
            passage_radius,
            clamp_depth,
            cable_x,
            block_half_height,
        )
        lower = lower.cut(channel)
        upper = upper.cut(channel)
    lower = lower.clean()
    upper = upper.clean()
    if exploded_gap > 0.0:
        upper = upper.translate((0.0, 0.0, exploded_gap))

    clamp = cq.Workplane("XY").newObject(
        [cq.Compound.makeCompound([lower.val(), upper.val()])]
    )
    clamp = clamp.tag("strain_relief_clamp")
    _tag_mounting_faces(
        clamp,
        (
            block_half_height,
            2.0 * block_half_height + exploded_gap,
        ),
    )
    _tag_cable_channels(clamp, cable_x_values)
    return clamp


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point."""
    return build_cable_strain_relief_clamp(**parameters)


__all__ = ["build", "build_cable_strain_relief_clamp"]
