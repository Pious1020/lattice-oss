"""Parametric paired C-channel tracks for sliding enclosure lids."""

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


def _mounting_hole_envelope(screw_type: str, hole_style: str) -> float:
    """Return the maximum entry diameter of one standardized hole."""
    fastener = get_fastener_spec(screw_type)
    return {
        "clearance": fastener.clearance_diameter,
        "tapped": fastener.tapped_diameter,
        "heat_set": fastener.heat_set_mouth_diameter,
        "counterbore": fastener.counterbore_diameter,
        "countersink": fastener.countersink_diameter,
    }[hole_style]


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


def _cap_mounting_hole_count(
    requested_count: int,
    usable_span: float,
    mounting_envelope: float,
) -> int:
    """Cap a linear hole row while retaining printable material between cuts."""
    minimum_pitch = mounting_envelope + _MINIMUM_PRINTABLE_LIGAMENT
    fitted_count = 1
    while (
        fitted_count < requested_count
        and fitted_count * minimum_pitch <= usable_span
    ):
        fitted_count += 1
    return fitted_count


def _tag_lid_interfaces(
    track_pair: cq.Workplane,
    wall_thickness: float,
    channel_height: float,
    inner_wall_edge: float,
    outer_wall_edge: float,
    stop_interface_y: float | None,
) -> None:
    """Tag only the channel faces that locate, support, or stop the lid."""
    bottom_interface_z = wall_thickness
    top_interface_z = wall_thickness + channel_height
    interface_faces = []
    for face in track_pair.faces("%Plane").vals():
        center = face.Center()
        normal = face.normalAt()
        bounds = face.BoundingBox()

        is_bottom_support = (
            normal.z > 0.9
            and abs(center.z - bottom_interface_z) <= _EPSILON
            and abs(center.x) < outer_wall_edge - _EPSILON
        )
        is_top_retainer = (
            normal.z < -0.9
            and abs(center.z - top_interface_z) <= _EPSILON
            and abs(center.x) < outer_wall_edge - _EPSILON
        )
        is_inner_wall = (
            abs(normal.x) > 0.9
            and normal.x * center.x < 0.0
            and abs(abs(center.x) - inner_wall_edge) <= _EPSILON
            and bounds.zmin <= bottom_interface_z + _EPSILON
            and bounds.zmax >= top_interface_z - _EPSILON
        )
        is_end_stop = (
            stop_interface_y is not None
            and normal.y < -0.9
            and abs(center.y - stop_interface_y) <= _EPSILON
        )
        if is_bottom_support or is_top_retainer or is_inner_wall or is_end_stop:
            interface_faces.append(face)

    track_pair.newObject(interface_faces).tag("lid_interfaces")


def build_sliding_lid_track(
    panel_width: float = 80.0,
    track_length: float = 100.0,
    lid_thickness: float = 2.0,
    *,
    fit_clearance: float = 0.3,
    wall_thickness: float = 2.0,
    groove_overlap: float = 4.0,
    mounting_flange_width: float = 9.0,
    mounting_holes_per_track: int = 3,
    mounting_edge_margin: float = 8.0,
    include_end_stops: bool = True,
    end_stop_length: float = 2.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a matched left/right track pair around a nominal lid width.

    The C-shaped channels open inward, leaving the lid free to slide along Y.
    Optional positive-end stops retain the lid while the negative end remains
    open for insertion.  Both mounting flanges use standardized hardware holes.
    """
    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    fastener = get_fastener_spec(screw_type)
    mounting_envelope = _mounting_hole_envelope(screw_type, hole_style)
    panel_width = _bounded(panel_width, 15.0, 1000.0)
    track_length = _bounded(track_length, 20.0, 2000.0)
    lid_thickness = _bounded(lid_thickness, 0.6, 20.0)
    fit_clearance = _bounded(fit_clearance, 0.1, 3.0)
    wall_thickness = _bounded(wall_thickness, 0.8, 20.0)
    groove_overlap = _bounded(groove_overlap, 1.0, panel_width * 0.2)
    minimum_flange_width = fastener.counterbore_diameter + 2.0
    mounting_flange_width = _bounded(
        mounting_flange_width,
        minimum_flange_width,
        60.0,
    )
    mounting_thickness = _minimum_hole_stock_thickness(
        wall_thickness,
        screw_type,
        hole_style,
    )

    channel_height = lid_thickness + 2.0 * fit_clearance
    track_height = 2.0 * wall_thickness + channel_height
    shelf_width = wall_thickness + fit_clearance + groove_overlap
    back_x = panel_width / 2.0 + fit_clearance + wall_thickness / 2.0
    outer_wall_edge = back_x + wall_thickness / 2.0
    inner_wall_edge = back_x - wall_thickness / 2.0
    union_overlap = min(0.15, wall_thickness * 0.08)
    flange_box_width = mounting_flange_width + union_overlap
    flange_x = (
        outer_wall_edge
        + mounting_flange_width / 2.0
        - union_overlap / 2.0
    )

    mounting_holes_per_track = _bounded_int(mounting_holes_per_track, 1, 12)
    minimum_margin = fastener.counterbore_diameter / 2.0 + 1.0
    mounting_edge_margin = _bounded(
        mounting_edge_margin,
        minimum_margin,
        max(minimum_margin, track_length / 2.0),
    )
    usable_span = max(0.0, track_length - 2.0 * mounting_edge_margin)
    mounting_holes_per_track = _cap_mounting_hole_count(
        mounting_holes_per_track,
        usable_span,
        mounting_envelope,
    )
    if mounting_holes_per_track == 1:
        hole_y_values = [0.0]
    else:
        step = usable_span / (mounting_holes_per_track - 1)
        hole_y_values = [
            -usable_span / 2.0 + index * step
            for index in range(mounting_holes_per_track)
        ]

    # Build and drill the right mounting flange before adding taller channel
    # members, keeping the hole-entry face deterministic.
    right_flange = (
        cq.Workplane("XY")
        .transformed(offset=(flange_x, 0.0, 0.0))
        .box(
            flange_box_width,
            track_length,
            mounting_thickness,
            centered=(True, True, False),
        )
    )
    right_flange = cut_hole(
        right_flange.faces(">Z").workplane().pushPoints(
            [(0.0, y) for y in hole_y_values]
        ),
        screw_type=screw_type,
        hole_style=hole_style,
        depth=mounting_thickness + 0.2,
    )

    right_wall = (
        cq.Workplane("XY")
        .transformed(offset=(back_x, 0.0, 0.0))
        .box(wall_thickness, track_length, track_height, centered=(True, True, False))
    )
    shelf_x = outer_wall_edge - shelf_width / 2.0
    right_bottom = (
        cq.Workplane("XY")
        .transformed(offset=(shelf_x, 0.0, 0.0))
        .box(shelf_width, track_length, wall_thickness, centered=(True, True, False))
    )
    right_top = (
        cq.Workplane("XY")
        .transformed(offset=(shelf_x, 0.0, wall_thickness + channel_height))
        .box(shelf_width, track_length, wall_thickness, centered=(True, True, False))
    )
    right_track = right_flange.union(right_wall).union(right_bottom).union(right_top)

    stop_interface_y = None
    if bool(include_end_stops):
        end_stop_length = _bounded(end_stop_length, 0.8, track_length * 0.25)
        stop_width = fit_clearance + groove_overlap
        stop_box_width = stop_width + union_overlap
        stop_x = inner_wall_edge - stop_width / 2.0 + union_overlap / 2.0
        stop_interface_y = track_length / 2.0 - end_stop_length
        stop = (
            cq.Workplane("XY")
            .transformed(
                offset=(
                    stop_x,
                    track_length / 2.0 - end_stop_length / 2.0,
                    wall_thickness - union_overlap,
                )
            )
            .box(
                stop_box_width,
                end_stop_length,
                channel_height + 2.0 * union_overlap,
                centered=(True, True, False),
            )
        )
        right_track = right_track.union(stop)

    right_track = right_track.clean()
    left_track = right_track.mirror("YZ").clean()
    track_pair = cq.Workplane("XY").newObject(
        [cq.Compound.makeCompound([left_track.val(), right_track.val()])]
    )
    track_pair = track_pair.tag("lid_tracks")
    track_pair = track_pair.faces("<Z").tag("mounting_faces").end()
    _tag_lid_interfaces(
        track_pair,
        wall_thickness,
        channel_height,
        inner_wall_edge,
        outer_wall_edge,
        stop_interface_y,
    )
    return track_pair


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point."""
    return build_sliding_lid_track(**parameters)


__all__ = ["build", "build_sliding_lid_track"]
