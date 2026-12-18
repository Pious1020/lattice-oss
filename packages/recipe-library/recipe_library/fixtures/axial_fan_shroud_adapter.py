"""Parametric axial-fan shroud and circular outlet adapter."""

from __future__ import annotations

import math
from typing import Final

import cadquery as cq

from .hardware import (
    get_fastener_spec,
    make_hole_cutter,
    normalize_hole_style,
    normalize_screw_type,
)


FAN_PATTERNS: Final[dict[int, tuple[float, float]]] = {
    # fan size: (square mounting-hole pitch, unobstructed inlet diameter)
    40: (32.0, 36.0),
    80: (71.5, 74.0),
    120: (105.0, 112.0),
}
_MINIMUM_PLATE_THICKNESS: Final = 1.0
_MINIMUM_HOLE_THROAT: Final = 0.4
_MINIMUM_FEATURE_LIGAMENT: Final = 1.0
_MAXIMUM_LOFT_SLOPE: Final = 4.0
_EPSILON: Final = 0.05


def _bounded(value: float, minimum: float, maximum: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = minimum
    if not math.isfinite(result):
        result = maximum if result > 0.0 else minimum
    return min(max(result, minimum), maximum)


def _fan_size(value: object) -> int:
    """Snap any numeric or common string input to 40, 80, or 120 mm."""
    try:
        numeric = float(str(value).lower().replace("mm", "").strip())
    except (TypeError, ValueError):
        return 40
    if not math.isfinite(numeric):
        return 40
    return min(FAN_PATTERNS, key=lambda size: (abs(size - numeric), size))


def _minimum_plate_thickness(screw_type: str, hole_style: str) -> float:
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
        return _MINIMUM_PLATE_THICKNESS
    return max(_MINIMUM_PLATE_THICKNESS, entry_depth + _MINIMUM_HOLE_THROAT)


def _mounting_hole_envelope(screw_type: str, hole_style: str) -> float:
    """Return the largest entry diameter made by a standardized fan hole."""

    fastener = get_fastener_spec(screw_type)
    return {
        "clearance": fastener.clearance_diameter,
        "tapped": fastener.tapped_diameter,
        "heat_set": fastener.heat_set_mouth_diameter,
        "counterbore": fastener.counterbore_diameter,
        "countersink": fastener.countersink_diameter,
    }[hole_style]


def _maximum_safe_inlet_diameter(
    mounting_pitch: float,
    mounting_envelope: float,
) -> float:
    """Keep one millimetre between the circular vent and every fan hole."""

    hole_center_radius = mounting_pitch / math.sqrt(2.0)
    return max(
        8.0,
        2.0
        * (
            hole_center_radius
            - mounting_envelope / 2.0
            - _MINIMUM_FEATURE_LIGAMENT
        ),
    )


def _maximum_safe_corner_radius(
    plate_size: float,
    mounting_pitch: float,
    mounting_envelope: float,
) -> float:
    """Return a fillet cap that preserves each corner mounting interface.

    Once a rounded-square corner reaches a mounting-hole centre, its local
    boundary clearance is ``sqrt(2) * edge_distance - (sqrt(2) - 1) * radius``.
    Solving that expression for the required hole radius plus one millimetre
    of stock produces the largest safe fillet.
    """

    half_size = plate_size / 2.0
    edge_distance = half_size - mounting_pitch / 2.0
    required_clearance = (
        mounting_envelope / 2.0 + _MINIMUM_FEATURE_LIGAMENT
    )
    rounded_corner_limit = (
        math.sqrt(2.0) * edge_distance - required_clearance
    ) / (math.sqrt(2.0) - 1.0)
    return max(
        0.0,
        min(half_size - 0.1, rounded_corner_limit),
    )


def _profile_wall_offset(
    inlet_diameter: float,
    outlet_diameter: float,
    axial_span: float,
    requested_wall: float,
) -> float:
    """Convert requested normal wall thickness to a safe radial loft offset."""

    radius_change = (outlet_diameter - inlet_diameter) / 2.0
    slope = radius_change / axial_span
    return requested_wall * math.hypot(1.0, slope)


def _minimum_depth_for_safe_slope(
    inlet_diameter: float,
    outlet_diameter: float,
    base_overlap: float,
) -> float:
    """Grow shallow transitions enough to keep ``abs(dr/dz)`` at most four."""

    radius_change = abs(outlet_diameter - inlet_diameter) / 2.0
    return max(1.0, radius_change / _MAXIMUM_LOFT_SLOPE - base_overlap)


def build_axial_fan_shroud_adapter(
    fan_size: int | str = 40,
    *,
    outlet_diameter: float | None = None,
    plate_thickness: float = 3.0,
    shroud_depth: float = 18.0,
    wall_thickness: float = 2.0,
    plate_border: float = 7.0,
    corner_radius: float = 4.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a fan plate and lofted circular shroud for a standard fan pattern.

    ``fan_size`` is gracefully snapped to the nearest supported 40, 80, or
    120 mm pattern.  ``outlet_diameter`` may shrink or expand the flow path,
    making the same recipe useful for ducts, filters, and differently sized
    fans.  The four fan fasteners use the shared hardware vocabulary.
    """
    resolved_size = _fan_size(fan_size)
    mounting_pitch, nominal_inlet_diameter = FAN_PATTERNS[resolved_size]
    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    mounting_envelope = _mounting_hole_envelope(screw_type, hole_style)
    wall_thickness = _bounded(wall_thickness, 0.8, 20.0)
    plate_thickness = _bounded(
        plate_thickness,
        _minimum_plate_thickness(screw_type, hole_style),
        20.0,
    )
    shroud_depth = _bounded(shroud_depth, 1.0, 500.0)
    minimum_border = max(
        3.0,
        mounting_envelope / 2.0 + _MINIMUM_FEATURE_LIGAMENT,
    )
    plate_border = _bounded(plate_border, minimum_border, 50.0)
    inlet_diameter = min(
        nominal_inlet_diameter,
        _maximum_safe_inlet_diameter(mounting_pitch, mounting_envelope),
    )
    outlet_default = inlet_diameter if outlet_diameter is None else outlet_diameter
    outlet_diameter = _bounded(outlet_default, 8.0, 500.0)

    overlap = min(0.05, plate_thickness * 0.02)
    shroud_depth = _bounded(
        max(
            shroud_depth,
            _minimum_depth_for_safe_slope(
                inlet_diameter,
                outlet_diameter,
                overlap,
            ),
        ),
        1.0,
        500.0,
    )
    axial_span = shroud_depth + overlap
    profile_wall = _profile_wall_offset(
        inlet_diameter,
        outlet_diameter,
        axial_span,
        wall_thickness,
    )

    plate_size = max(
        resolved_size + 2.0 * plate_border,
        mounting_pitch + mounting_envelope + 4.0,
        inlet_diameter + 2.0 * profile_wall + 2.0,
    )
    corner_radius = _bounded(
        corner_radius,
        0.0,
        _maximum_safe_corner_radius(
            plate_size,
            mounting_pitch,
            mounting_envelope,
        ),
    )

    plate = cq.Workplane("XY").box(
        plate_size,
        plate_size,
        plate_thickness,
        centered=(True, True, False),
    )
    if corner_radius > 0.05:
        plate = plate.edges("|Z").fillet(corner_radius)

    # The airflow opening is not a screw feature, so it intentionally remains a
    # direct cylindrical cut.  The four mounting holes below use hardware.py.
    plate = plate.faces(">Z").workplane().hole(
        inlet_diameter,
        depth=plate_thickness + 0.2,
    )
    half_pitch = mounting_pitch / 2.0
    mounting_points = [
        (-half_pitch, -half_pitch),
        (-half_pitch, half_pitch),
        (half_pitch, -half_pitch),
        (half_pitch, half_pitch),
    ]
    outer = (
        cq.Workplane("XY")
        .workplane(offset=plate_thickness - overlap)
        .circle(inlet_diameter / 2.0 + profile_wall)
        .workplane(offset=shroud_depth + overlap)
        .circle(outlet_diameter / 2.0 + profile_wall)
        .loft(combine=True)
    )
    inner = (
        cq.Workplane("XY")
        .workplane(offset=plate_thickness - overlap)
        .circle(inlet_diameter / 2.0)
        .workplane(offset=shroud_depth + overlap)
        .circle(outlet_diameter / 2.0)
        .loft(combine=True)
    )
    shroud = outer.cut(inner)
    adapter = plate.union(shroud).clean()
    # Apply every standardized mounting cutter after the shell is joined.  The
    # style cutter opens on the plate's +Z entry plane and travels down through
    # the plate.  A widest-envelope access column then continues upward beyond
    # the shroud top, preventing a straight or flared wall from obstructing the
    # screw head, insert, or tool path above that plate interface.
    for x_position, y_position in mounting_points:
        cutter = make_hole_cutter(
            screw_type=screw_type,
            hole_style=hole_style,
            depth=plate_thickness + 2.0 * _EPSILON,
        )
        cutter = cutter.rotate((0, 0, 0), (1, 0, 0), 180).translate(
            (x_position, y_position, plate_thickness + _EPSILON)
        )
        adapter = adapter.cut(cutter)

        access_keepout = (
            cq.Workplane("XY")
            .circle(mounting_envelope / 2.0)
            .extrude(shroud_depth + _EPSILON)
            .translate((x_position, y_position, plate_thickness))
        )
        adapter = adapter.cut(access_keepout)

    adapter = adapter.faces("<Z").tag("mounting_face").end()
    adapter = adapter.faces(">Z").tag("airflow_outlet").end()
    return adapter


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point."""
    return build_axial_fan_shroud_adapter(**parameters)


__all__ = ["FAN_PATTERNS", "build", "build_axial_fan_shroud_adapter"]
