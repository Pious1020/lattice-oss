"""Parametric structural bracket recipes.

The recipes in this module deliberately clamp user supplied dimensions instead of
rejecting them.  Mounting holes are always described with the shared
``screw_type``/``hole_style`` vocabulary and are produced by :mod:`.hardware`.
All solids use millimetres and are returned as CadQuery workplanes.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

import cadquery as cq

from .hardware import (
    get_fastener_spec,
    make_hole_cutter,
    normalize_hole_style,
    normalize_screw_type,
)

_EPSILON = 0.05
_MINIMUM_SMALL_HOLE_THROAT = 0.4


def _clamp_float(value: object, minimum: float, maximum: float, default: float) -> float:
    """Coerce a finite float and clamp it to an inclusive range."""

    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return max(minimum, min(maximum, number))


def _clamp_count(value: object, minimum: int = 0, maximum: int = 12) -> int:
    """Coerce a layout count without propagating invalid user input."""

    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        number = minimum
    return max(minimum, min(maximum, number))


def _normalized_hardware(screw_type: str, hole_style: str) -> tuple[str, str]:
    return normalize_screw_type(screw_type), normalize_hole_style(hole_style)


def _feature_diameter(screw_type: str, hole_style: str) -> float:
    """Conservative envelope used only for layout and edge-ligament clamping."""

    spec = get_fastener_spec(screw_type)
    style = normalize_hole_style(hole_style)
    return {
        "tapped": spec.tapped_diameter,
        "clearance": spec.clearance_diameter,
        "heat_set": spec.heat_set_mouth_diameter,
        "counterbore": spec.counterbore_diameter,
        "countersink": spec.countersink_diameter,
    }[style]


def _minimum_hole_stock_thickness(
    screw_type: str,
    hole_style: str,
    existing_minimum: float,
) -> float:
    """Keep a 0.4 mm throat below each canonical entry feature.

    Clearance and tapped holes have no entry feature, so their historical
    minimum thickness remains unchanged.  The other styles mirror the exact
    default recess or taper depth constructed by ``make_hole_cutter``.
    """

    spec = get_fastener_spec(screw_type)
    style = normalize_hole_style(hole_style)
    if style in {"clearance", "tapped"}:
        return existing_minimum
    if style == "heat_set":
        feature_depth = min(1.2, max(0.6, spec.heat_set_diameter * 0.2))
    elif style == "counterbore":
        feature_depth = spec.counterbore_depth
    else:
        feature_depth = (
            (spec.countersink_diameter - spec.clearance_diameter)
            / 2.0
            / math.tan(math.radians(spec.countersink_angle / 2.0))
        )
    return max(existing_minimum, feature_depth + _MINIMUM_SMALL_HOLE_THROAT)


def _linear_positions(
    start: float,
    end: float,
    requested_count: object,
    minimum_pitch: float,
) -> list[float]:
    """Place an evenly spaced row while preventing overlapping hole envelopes."""

    count = _clamp_count(requested_count)
    if count == 0 or end < start:
        return []
    span = max(0.0, end - start)
    maximum_count = max(1, int(math.floor(span / max(minimum_pitch, 0.1))) + 1)
    count = min(count, maximum_count)
    if count == 1:
        return [(start + end) / 2.0]
    pitch = span / (count - 1)
    return [start + index * pitch for index in range(count)]


def _cut_top_entry_holes(
    part: cq.Workplane,
    positions: Iterable[tuple[float, float]],
    entry_z: float,
    depth: float,
    screw_type: str,
    hole_style: str,
) -> cq.Workplane:
    """Cut holes along -Z so counter-features open on the upper face."""

    for x_position, y_position in positions:
        cutter = make_hole_cutter(
            screw_type=screw_type,
            hole_style=hole_style,
            depth=depth + 2.0 * _EPSILON,
        )
        cutter = cutter.rotate((0, 0, 0), (1, 0, 0), 180).translate(
            (x_position, y_position, entry_z + _EPSILON)
        )
        part = part.cut(cutter)
    return part


def _cut_positive_y_holes(
    part: cq.Workplane,
    positions: Iterable[tuple[float, float]],
    depth: float,
    screw_type: str,
    hole_style: str,
) -> cq.Workplane:
    """Cut holes from the outside upright face along +Y."""

    for x_position, z_position in positions:
        cutter = make_hole_cutter(
            screw_type=screw_type,
            hole_style=hole_style,
            depth=depth + 2.0 * _EPSILON,
        )
        cutter = cutter.rotate((0, 0, 0), (1, 0, 0), -90).translate(
            (x_position, -_EPSILON, z_position)
        )
        part = part.cut(cutter)
    return part


def _tag_top_hole_row(
    part: cq.Workplane,
    positions: Iterable[tuple[float, float]],
    name: str,
) -> None:
    """Tag final cylindrical and conical faces belonging to a vertical hole row."""

    row_positions = list(positions)
    feature_faces = []
    for face in part.faces().vals():
        if face.geomType() not in {"CYLINDER", "CONE"}:
            continue
        center = face.Center()
        if any(
            math.hypot(center.x - x_position, center.y - y_position) <= _EPSILON
            for x_position, y_position in row_positions
        ):
            feature_faces.append(face)
    part.newObject(feature_faces).tag(name)


def _tag_upward_faces_at_z(
    part: cq.Workplane,
    z_position: float,
    name: str,
) -> None:
    """Tag final upward planar faces lying at one semantic elevation."""

    faces = [
        face
        for face in part.faces("+Z").vals()
        if abs(face.Center().z - z_position) <= _EPSILON
    ]
    part.newObject(faces).tag(name)


def _tag_gusset_rib_faces(part: cq.Workplane) -> None:
    """Tag the final oblique faces unique to triangular gusset ribs."""

    faces = []
    for face in part.faces("%Plane").vals():
        normal = face.normalAt()
        if abs(normal.y) > _EPSILON and abs(normal.z) > _EPSILON:
            faces.append(face)
    part.newObject(faces).tag("gusset_ribs")


def make_flat_l_bracket(
    arm_length_x: float = 60.0,
    arm_length_y: float = 60.0,
    arm_width: float = 20.0,
    thickness: float = 4.0,
    holes_per_arm: int = 2,
    hole_edge_offset: float = 10.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a flat, planar L mounting bracket with two independent hole rows.

    The X and Y arms are measured from the outside corner.  Hole rows begin past
    the overlapping corner square, which avoids duplicate or intersecting holes.
    """

    screw_type, hole_style = _normalized_hardware(screw_type, hole_style)
    feature_diameter = _feature_diameter(screw_type, hole_style)
    minimum_width = max(8.0, feature_diameter + 4.0)
    width = _clamp_float(arm_width, minimum_width, 120.0, 20.0)
    minimum_thickness = _minimum_hole_stock_thickness(
        screw_type,
        hole_style,
        1.0,
    )
    plate_thickness = _clamp_float(
        thickness,
        minimum_thickness,
        min(20.0, width * 0.6),
        4.0,
    )
    minimum_margin = feature_diameter / 2.0 + 1.5
    margin = _clamp_float(
        hole_edge_offset,
        minimum_margin,
        max(minimum_margin, width * 0.75),
        max(10.0, minimum_margin),
    )
    minimum_arm_length = width + 2.0 * margin
    length_x = _clamp_float(arm_length_x, minimum_arm_length, 600.0, 60.0)
    length_y = _clamp_float(arm_length_y, minimum_arm_length, 600.0, 60.0)

    outline = [
        (0.0, 0.0),
        (length_x, 0.0),
        (length_x, width),
        (width, width),
        (width, length_y),
        (0.0, length_y),
    ]
    part = cq.Workplane("XY").polyline(outline).close().extrude(plate_thickness)

    minimum_pitch = feature_diameter + 3.0
    x_positions = _linear_positions(
        width + margin,
        length_x - margin,
        holes_per_arm,
        minimum_pitch,
    )
    y_positions = _linear_positions(
        width + margin,
        length_y - margin,
        holes_per_arm,
        minimum_pitch,
    )
    x_hole_positions = [(x_position, width / 2.0) for x_position in x_positions]
    y_hole_positions = [(width / 2.0, y_position) for y_position in y_positions]
    hole_positions = [*x_hole_positions, *y_hole_positions]
    part = _cut_top_entry_holes(
        part,
        hole_positions,
        plate_thickness,
        plate_thickness,
        screw_type,
        hole_style,
    )

    _tag_top_hole_row(part, x_hole_positions, "x_arm_hole_row")
    _tag_top_hole_row(part, y_hole_positions, "y_arm_hole_row")
    part.faces(">Z").tag("mounting_face")
    return part


def make_gusseted_corner_mount(
    length: float = 70.0,
    base_depth: float = 35.0,
    upright_height: float = 35.0,
    thickness: float = 4.0,
    rib_count: int = 2,
    rib_thickness: float = 4.0,
    gusset_depth: float = 22.0,
    gusset_height: float = 22.0,
    holes_per_leg: int = 2,
    hole_edge_offset: float = 10.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a 90-degree mount with triangular ribs and holes on both legs.

    ``rib_count`` may be zero for an ungusseted angle or up to twelve.  Ribs are
    distributed along the joint and their thickness is clamped to prevent them
    from merging into a solid wall at short bracket lengths.
    """

    screw_type, hole_style = _normalized_hardware(screw_type, hole_style)
    feature_diameter = _feature_diameter(screw_type, hole_style)
    minimum_margin = feature_diameter / 2.0 + 1.5
    minimum_thickness = _minimum_hole_stock_thickness(
        screw_type,
        hole_style,
        1.5,
    )
    plate_thickness = _clamp_float(thickness, minimum_thickness, 20.0, 4.0)
    margin = _clamp_float(
        hole_edge_offset,
        minimum_margin,
        80.0,
        max(10.0, minimum_margin),
    )
    bracket_length = _clamp_float(
        length,
        max(20.0, 2.0 * margin + feature_diameter),
        600.0,
        70.0,
    )
    depth = _clamp_float(
        base_depth,
        max(plate_thickness * 3.0, plate_thickness + 2.0 * margin),
        300.0,
        35.0,
    )
    height = _clamp_float(
        upright_height,
        max(plate_thickness * 3.0, plate_thickness + 2.0 * margin),
        300.0,
        35.0,
    )

    count = _clamp_count(rib_count)
    maximum_rib_thickness = min(
        plate_thickness * 2.0,
        bracket_length / max(2.0, count * 1.5),
    )
    rib_width = _clamp_float(
        rib_thickness,
        min(1.0, maximum_rib_thickness),
        max(1.0, maximum_rib_thickness),
        min(plate_thickness, max(1.0, maximum_rib_thickness)),
    )
    rib_depth = _clamp_float(
        gusset_depth,
        plate_thickness * 2.0,
        max(plate_thickness * 2.0, depth - minimum_margin),
        min(22.0, depth - minimum_margin),
    )
    rib_height = _clamp_float(
        gusset_height,
        plate_thickness * 2.0,
        max(plate_thickness * 2.0, height - minimum_margin),
        min(22.0, height - minimum_margin),
    )

    base = cq.Workplane("XY").box(
        bracket_length,
        depth,
        plate_thickness,
        centered=(False, False, False),
    )
    upright = cq.Workplane("XY").box(
        bracket_length,
        plate_thickness,
        height,
        centered=(False, False, False),
    )
    part = base.union(upright)

    if count:
        edge_clearance = min(plate_thickness, bracket_length * 0.1)
        available = max(0.0, bracket_length - 2.0 * edge_clearance - rib_width)
        maximum_count = max(1, int(available / max(rib_width * 1.5, 1.0)) + 1)
        count = min(count, maximum_count)
        if count == 1:
            rib_starts = [(bracket_length - rib_width) / 2.0]
        else:
            pitch = available / (count - 1)
            rib_starts = [edge_clearance + index * pitch for index in range(count)]

        rib_profile = [
            (plate_thickness, plate_thickness),
            (rib_depth, plate_thickness),
            (plate_thickness, rib_height),
        ]
        for x_start in rib_starts:
            rib = (
                cq.Workplane("YZ", origin=(x_start, 0.0, 0.0))
                .polyline(rib_profile)
                .close()
                .extrude(rib_width)
            )
            part = part.union(rib)

    minimum_pitch = feature_diameter + 3.0
    x_positions = _linear_positions(
        margin,
        bracket_length - margin,
        holes_per_leg,
        minimum_pitch,
    )
    base_hole_y = max(
        plate_thickness + minimum_margin,
        (plate_thickness + depth) / 2.0,
    )
    base_hole_y = min(base_hole_y, depth - minimum_margin)
    upright_hole_z = max(
        plate_thickness + minimum_margin,
        (plate_thickness + height) / 2.0,
    )
    upright_hole_z = min(upright_hole_z, height - minimum_margin)

    part = _cut_top_entry_holes(
        part,
        [(x_position, base_hole_y) for x_position in x_positions],
        plate_thickness,
        plate_thickness,
        screw_type,
        hole_style,
    )
    part = _cut_positive_y_holes(
        part,
        [(x_position, upright_hole_z) for x_position in x_positions],
        plate_thickness,
        screw_type,
        hole_style,
    )

    _tag_upward_faces_at_z(part, plate_thickness, "base_mounting_face")
    _tag_gusset_rib_faces(part)
    part.faces("<Y").tag("upright_mounting_face")
    return part


def make_t_joint(
    crossbar_length: float = 90.0,
    crossbar_width: float = 24.0,
    stem_length: float = 55.0,
    stem_width: float = 24.0,
    thickness: float = 4.0,
    crossbar_holes: int = 3,
    stem_holes: int = 2,
    hole_edge_offset: float = 10.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a planar T-joint plate with separate crossbar and stem layouts."""

    screw_type, hole_style = _normalized_hardware(screw_type, hole_style)
    feature_diameter = _feature_diameter(screw_type, hole_style)
    minimum_width = max(8.0, feature_diameter + 4.0)
    bar_width = _clamp_float(crossbar_width, minimum_width, 160.0, 24.0)
    vertical_width = _clamp_float(stem_width, minimum_width, 160.0, 24.0)
    minimum_thickness = _minimum_hole_stock_thickness(
        screw_type,
        hole_style,
        1.0,
    )
    plate_thickness = _clamp_float(
        thickness,
        minimum_thickness,
        min(20.0, min(bar_width, vertical_width) * 0.6),
        4.0,
    )
    minimum_margin = feature_diameter / 2.0 + 1.5
    margin = _clamp_float(
        hole_edge_offset,
        minimum_margin,
        max(minimum_margin, min(bar_width, vertical_width) * 0.75),
        max(10.0, minimum_margin),
    )
    bar_length = _clamp_float(
        crossbar_length,
        max(vertical_width + 2.0 * margin, 2.0 * margin + feature_diameter),
        600.0,
        90.0,
    )
    vertical_length = _clamp_float(
        stem_length,
        2.0 * margin + feature_diameter,
        600.0,
        55.0,
    )

    crossbar = (
        cq.Workplane("XY")
        .box(bar_length, bar_width, plate_thickness, centered=(False, False, False))
        .translate((-bar_length / 2.0, 0.0, 0.0))
    )
    stem = (
        cq.Workplane("XY")
        .box(
            vertical_width,
            vertical_length + bar_width,
            plate_thickness,
            centered=(False, False, False),
        )
        .translate((-vertical_width / 2.0, 0.0, 0.0))
    )
    part = crossbar.union(stem)

    minimum_pitch = feature_diameter + 3.0
    crossbar_positions = _linear_positions(
        -bar_length / 2.0 + margin,
        bar_length / 2.0 - margin,
        crossbar_holes,
        minimum_pitch,
    )
    stem_positions = _linear_positions(
        bar_width + margin,
        bar_width + vertical_length - margin,
        stem_holes,
        minimum_pitch,
    )
    crossbar_hole_positions = [
        (x_position, bar_width / 2.0) for x_position in crossbar_positions
    ]
    stem_hole_positions = [(0.0, y_position) for y_position in stem_positions]
    hole_positions = [*crossbar_hole_positions, *stem_hole_positions]
    part = _cut_top_entry_holes(
        part,
        hole_positions,
        plate_thickness,
        plate_thickness,
        screw_type,
        hole_style,
    )

    _tag_top_hole_row(part, crossbar_hole_positions, "crossbar_hole_row")
    _tag_top_hole_row(part, stem_hole_positions, "stem_hole_row")
    part.faces(">Z").tag("mounting_face")
    return part


__all__ = [
    "make_flat_l_bracket",
    "make_gusseted_corner_mount",
    "make_t_joint",
]
