"""Parametric ventilated heat-sink retention bracket."""

from __future__ import annotations

import math

import cadquery as cq

from .hardware import (
    cut_hole,
    get_fastener_spec,
    normalize_hole_style,
    normalize_screw_type,
)


_MINIMUM_BASE_THICKNESS = 1.0
_MINIMUM_HOLE_THROAT = 0.4
_MINIMUM_PRINTABLE_LIGAMENT = 1.0
_BOOLEAN_OVERLAP = 0.05


def _bounded(value: float, minimum: float, maximum: float | None = None) -> float:
    """Coerce non-finite or undersized dimensions to a buildable value."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = minimum
    if not math.isfinite(result):
        result = maximum if result > 0.0 and maximum is not None else minimum
    result = max(minimum, result)
    return min(result, maximum) if maximum is not None else result


def _minimum_base_thickness(screw_type: str, hole_style: str) -> float:
    """Preserve the canonical entry feature plus a printable pilot throat."""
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
        return _MINIMUM_BASE_THICKNESS
    return max(_MINIMUM_BASE_THICKNESS, entry_depth + _MINIMUM_HOLE_THROAT)


def _mounting_hole_envelope(screw_type: str, hole_style: str) -> float:
    """Return the maximum entry diameter of one standardized mounting hole."""
    fastener = get_fastener_spec(screw_type)
    return {
        "clearance": fastener.clearance_diameter,
        "tapped": fastener.tapped_diameter,
        "heat_set": fastener.heat_set_mouth_diameter,
        "counterbore": fastener.counterbore_diameter,
        "countersink": fastener.countersink_diameter,
    }[hole_style]


def _mounting_row_layout(
    frame_depth: float,
    opening_depth: float,
    wall_thickness: float,
    mounting_envelope: float,
    requested_spacing: float | None,
) -> tuple[float, float]:
    """Return a safe base depth and normalized same-side row spacing."""
    edge_margin = max(
        4.0,
        wall_thickness * 1.5,
        mounting_envelope / 2.0 + _MINIMUM_PRINTABLE_LIGAMENT,
    )
    minimum_two_row_spacing = mounting_envelope + _MINIMUM_PRINTABLE_LIGAMENT
    mounting_outer_depth = max(
        frame_depth,
        2.0 * edge_margin + minimum_two_row_spacing,
    )
    maximum_spacing = mounting_outer_depth - 2.0 * edge_margin
    if requested_spacing is None:
        normalized_spacing = max(
            minimum_two_row_spacing,
            opening_depth - 2.0 * edge_margin,
        )
    else:
        normalized_spacing = _bounded(requested_spacing, 0.0, maximum_spacing)
        if normalized_spacing >= 0.01:
            normalized_spacing = max(
                normalized_spacing,
                minimum_two_row_spacing,
            )
    return mounting_outer_depth, normalized_spacing


def build_heat_sink_bracket(
    sink_width: float = 40.0,
    sink_depth: float = 40.0,
    sink_height: float = 15.0,
    *,
    fit_clearance: float = 0.5,
    wall_thickness: float = 2.4,
    base_thickness: float = 2.4,
    bracket_height: float | None = None,
    retention_lip: float = 1.2,
    ear_extension: float = 9.0,
    mounting_spacing_y: float | None = None,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a four-hole, side-clamping heat-sink bracket.

    The heat sink passes through the ventilated centre opening.  Raised side rails
    locate it and shallow top lips retain it without covering the fin field.  The
    bracket's four base holes always use the shared ``screw_type`` and
    ``hole_style`` hardware vocabulary.

    Invalid or extreme numeric inputs are clamped to conservative printable
    limits instead of being allowed to create zero-area solids.
    """
    sink_width = _bounded(sink_width, 8.0, 500.0)
    sink_depth = _bounded(sink_depth, 8.0, 500.0)
    sink_height = _bounded(sink_height, 3.0, 300.0)
    fit_clearance = _bounded(fit_clearance, 0.1, 5.0)
    wall_thickness = _bounded(wall_thickness, 1.0, 20.0)
    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    mounting_envelope = _mounting_hole_envelope(screw_type, hole_style)
    base_thickness = _bounded(
        base_thickness,
        _minimum_base_thickness(screw_type, hole_style),
        20.0,
    )
    requested_height = sink_height * 0.55 if bracket_height is None else bracket_height
    bracket_height = _bounded(requested_height, wall_thickness, sink_height)
    retention_lip = _bounded(retention_lip, 0.0, sink_width * 0.2)
    minimum_ear_extension = max(
        6.0,
        mounting_envelope + 2.0 * _MINIMUM_PRINTABLE_LIGAMENT,
    )
    ear_extension = _bounded(ear_extension, minimum_ear_extension, 50.0)
    opening_width = sink_width + 2.0 * fit_clearance
    opening_depth = sink_depth + 2.0 * fit_clearance
    frame_width = opening_width + 2.0 * wall_thickness
    frame_depth = opening_depth + 2.0 * wall_thickness
    total_width = frame_width + 2.0 * ear_extension
    mounting_outer_depth, mounting_spacing_y = _mounting_row_layout(
        frame_depth,
        opening_depth,
        wall_thickness,
        mounting_envelope,
        mounting_spacing_y,
    )

    # Start with the low, planar frame so every mounting hole is referenced from
    # one unambiguous +Z face before the taller retention rails are added.
    base = cq.Workplane("XY").box(
        total_width,
        mounting_outer_depth,
        base_thickness,
        centered=(True, True, False),
    )
    ventilation = (
        cq.Workplane("XY")
        .transformed(offset=(0.0, 0.0, -0.05))
        .box(opening_width, opening_depth, base_thickness + 0.1, centered=(True, True, False))
    )
    base = base.cut(ventilation)

    hole_x = frame_width / 2.0 + ear_extension / 2.0
    hole_y_values = (0.0,) if mounting_spacing_y < 0.01 else (
        -mounting_spacing_y / 2.0,
        mounting_spacing_y / 2.0,
    )
    mounting_points = [(x, y) for x in (-hole_x, hole_x) for y in hole_y_values]
    hole_workplane = base.faces(">Z").workplane().pushPoints(mounting_points)
    base = cut_hole(
        hole_workplane,
        screw_type=screw_type,
        hole_style=hole_style,
        depth=base_thickness + 0.2,
    )

    rail_z = base_thickness - _BOOLEAN_OVERLAP
    rail_x = opening_width / 2.0 + wall_thickness / 2.0
    left_rail = (
        cq.Workplane("XY")
        .transformed(offset=(-rail_x, 0.0, rail_z))
        .box(
            wall_thickness,
            frame_depth,
            bracket_height + _BOOLEAN_OVERLAP,
            centered=(True, True, False),
        )
    )
    right_rail = left_rail.mirror("YZ")
    bracket = base.union(left_rail).union(right_rail)

    if retention_lip > 0.01:
        lip_thickness = min(
            wall_thickness,
            bracket_height,
            max(0.8, base_thickness * 0.5),
        )
        lip_width = wall_thickness + retention_lip
        lip_x = opening_width / 2.0 - retention_lip / 2.0 + wall_thickness / 2.0
        left_lip = (
            cq.Workplane("XY")
            .transformed(
                offset=(
                    -lip_x,
                    0.0,
                    base_thickness + bracket_height - lip_thickness,
                )
            )
            .box(lip_width, frame_depth, lip_thickness, centered=(True, True, False))
        )
        bracket = bracket.union(left_lip).union(left_lip.mirror("YZ"))

    bracket = bracket.clean()
    bracket = bracket.faces("<Z").tag("mounting_face").end()
    bracket = bracket.faces(">Z").tag("retention_interface").end()
    return bracket


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point."""
    return build_heat_sink_bracket(**parameters)


__all__ = ["build", "build_heat_sink_bracket"]
