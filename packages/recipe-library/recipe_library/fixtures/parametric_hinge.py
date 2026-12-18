"""Parametric interleaved-knuckle enclosure hinge."""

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
_MINIMUM_KNUCKLE_SEGMENT = 0.8
_BOOLEAN_OVERLAP = 0.05
_GEOMETRY_EPSILON = 0.05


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


def _resolve_knuckle_layout(
    leaf_length: float,
    requested_count: object,
    requested_gap: object,
) -> tuple[int, float, float]:
    """Return an odd count, axial gap, and printable knuckle length.

    Very short leaves cannot carry fifteen printable knuckles.  Reduce the
    count by pairs until every knuckle (and its matching attachment tab) can
    retain at least 0.8 mm along the hinge axis, then clamp the requested gap
    without sacrificing that minimum.
    """

    count = _bounded_int(requested_count, 3, 15)
    if count % 2 == 0:
        count = min(15, count + 1)
    while (
        count > 3
        and count * _MINIMUM_KNUCKLE_SEGMENT + (count - 1) * 0.1
        > leaf_length
    ):
        count -= 2

    maximum_gap_for_segment = (
        leaf_length - count * _MINIMUM_KNUCKLE_SEGMENT
    ) / (count - 1)
    maximum_gap = min(
        leaf_length / (count * 3.0),
        maximum_gap_for_segment,
    )
    gap = _bounded(requested_gap, 0.1, max(0.1, maximum_gap))
    segment_length = (
        leaf_length - (count - 1) * gap
    ) / count
    return count, gap, segment_length


def _knuckle(
    outer_radius: float,
    bore_radius: float,
    length: float,
    y_start: float,
) -> cq.Workplane:
    """Create one hollow knuckle whose axis runs in +Y."""
    axial_overcut = 0.05
    shell = cq.Workplane("XY").circle(outer_radius).extrude(length)
    bore = (
        cq.Workplane("XY")
        .workplane(offset=-axial_overcut)
        .circle(bore_radius)
        .extrude(length + 2.0 * axial_overcut)
    )
    return (
        shell.cut(bore)
        .rotate((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), -90.0)
        .translate((0.0, y_start, outer_radius))
    )


def _attachment_tab(
    leaf_inner_x: float,
    attachment_height: float,
    segment_length: float,
    y_start: float,
    *,
    right_side: bool,
) -> cq.Workplane:
    """Bridge one axial knuckle segment to only its assigned outer leaf.

    The tab remains at or below the pin bore's lowest tangent.  It therefore
    joins the solid underside of the barrel without filling the bore.  Left
    and right tabs occupy alternating, gap-separated Y intervals.
    """

    tab = (
        cq.Workplane("XY")
        .box(
            leaf_inner_x + _BOOLEAN_OVERLAP,
            segment_length,
            attachment_height,
            centered=(False, False, False),
        )
        .translate((-leaf_inner_x - _BOOLEAN_OVERLAP, y_start, 0.0))
    )
    return tab.mirror("YZ") if right_side else tab


def _tag_hinge_features(
    hinge: cq.Workplane,
    outer_radius: float,
    leaf_inner_x: float,
    leaf_length: float,
    leaf_width: float,
    open_angle: float,
) -> cq.Workplane:
    """Tag final leaf mounting planes and barrel surfaces without hole/pin noise."""
    angle = math.radians(open_angle)
    cosine = math.cos(angle)
    sine = math.sin(angle)
    moving_top_x = -sine
    moving_top_z = cosine

    mounting_faces = []
    for face in hinge.faces("%Plane").vals():
        normal = face.normalAt()
        bounds = face.BoundingBox()
        # Cleaning can merge coplanar attachment tabs into a leaf face and
        # pull that face's centroid toward the barrel.  Final-topology extents
        # remain stable: a mounting plane spans the continuous leaf length and
        # reaches its outer edge, while recess shoulders and standalone tabs
        # do neither.
        fixed_alignment = (
            abs(normal.x) <= _GEOMETRY_EPSILON
            and abs(normal.y) <= _GEOMETRY_EPSILON
            and abs(normal.z) >= 1.0 - _GEOMETRY_EPSILON
        )
        spans_leaf_length = (
            bounds.ylen >= leaf_length - _GEOMETRY_EPSILON
        )
        reaches_fixed_outer_edge = (
            bounds.xmin
            <= -leaf_inner_x - leaf_width + _GEOMETRY_EPSILON
        )
        is_fixed_leaf = (
            fixed_alignment
            and spans_leaf_length
            and reaches_fixed_outer_edge
        )

        moving_outer_x = max(
            x_position * cosine
            + (z_position - outer_radius) * sine
            for x_position in (bounds.xmin, bounds.xmax)
            for z_position in (bounds.zmin, bounds.zmax)
        )
        moving_alignment = abs(
            normal.x * moving_top_x + normal.z * moving_top_z
        )
        is_moving_leaf = (
            abs(normal.y) <= _GEOMETRY_EPSILON
            and moving_alignment >= 1.0 - _GEOMETRY_EPSILON
            and spans_leaf_length
            and (
                moving_outer_x
                >= leaf_inner_x + leaf_width - _GEOMETRY_EPSILON
            )
        )
        if is_fixed_leaf or is_moving_leaf:
            mounting_faces.append(face)

    barrel_faces = []
    barrel_diameter = 2.0 * outer_radius
    for face in hinge.faces("%Cylinder").vals():
        bounds = face.BoundingBox()
        if (
            abs(bounds.xlen - barrel_diameter) <= _GEOMETRY_EPSILON
            and abs(bounds.zlen - barrel_diameter) <= _GEOMETRY_EPSILON
        ):
            barrel_faces.append(face)

    hinge = hinge.tag("hinge_assembly")
    hinge.newObject(mounting_faces).tag("mounting_faces")
    hinge.newObject(barrel_faces).tag("hinge_barrels")
    return hinge


def build_parametric_hinge(
    leaf_length: float = 50.0,
    leaf_width: float = 18.0,
    leaf_thickness: float = 2.5,
    *,
    barrel_outer_diameter: float = 7.0,
    pin_diameter: float = 3.0,
    pin_clearance: float = 0.25,
    knuckle_count: int = 5,
    knuckle_gap: float = 0.4,
    mounting_holes_per_leaf: int = 2,
    mounting_edge_margin: float = 5.0,
    open_angle: float = 0.0,
    include_pin: bool = True,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build two interleaved hinge leaves and an optional captured pin.

    The returned Workplane holds a compound rather than fusing the two moving
    leaves.  ``open_angle`` rotates the right leaf away from the stationary
    leaf about the true barrel axis, allowing closed, flat, and partially open
    previews from the same recipe.
    Mounting holes on both leaves use ``screw_type``/``hole_style``.
    """
    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    fastener = get_fastener_spec(screw_type)
    leaf_length = _bounded(leaf_length, 12.0, 500.0)
    mounting_envelope = _mounting_hole_envelope(screw_type, hole_style)
    minimum_leaf_width = max(8.0, mounting_envelope + 2.0)
    leaf_width = _bounded(leaf_width, minimum_leaf_width, 250.0)
    minimum_leaf_thickness = _minimum_hole_stock_thickness(
        1.0,
        screw_type,
        hole_style,
    )
    leaf_thickness = _bounded(leaf_thickness, minimum_leaf_thickness, 30.0)
    pin_diameter = _bounded(pin_diameter, 1.0, 30.0)
    pin_clearance = _bounded(pin_clearance, 0.1, 2.0)
    # Keeping the hinge axis at or above both leaf top faces prevents the
    # moving leaf from sweeping through the stationary leaf during a 0--180
    # degree preview.  The other bound retains 0.8 mm of barrel wall around
    # the pin bore.
    minimum_barrel_diameter = max(
        pin_diameter + 2.0 * pin_clearance + 1.6,
        2.0 * leaf_thickness,
    )
    barrel_outer_diameter = _bounded(
        barrel_outer_diameter,
        minimum_barrel_diameter,
        60.0,
    )
    outer_radius = barrel_outer_diameter / 2.0
    bore_radius = pin_diameter / 2.0 + pin_clearance
    open_angle = _bounded(open_angle, 0.0, 180.0)

    knuckle_count, knuckle_gap, segment_length = _resolve_knuckle_layout(
        leaf_length,
        knuckle_count,
        knuckle_gap,
    )

    mounting_holes_per_leaf = _bounded_int(mounting_holes_per_leaf, 1, 6)
    minimum_mount_margin = fastener.counterbore_diameter / 2.0 + 1.0
    mounting_edge_margin = _bounded(
        mounting_edge_margin,
        minimum_mount_margin,
        max(minimum_mount_margin, leaf_length / 2.0),
    )
    usable_hole_span = max(0.0, leaf_length - 2.0 * mounting_edge_margin)
    mounting_holes_per_leaf = _cap_mounting_hole_count(
        mounting_holes_per_leaf,
        usable_hole_span,
        mounting_envelope,
    )
    if mounting_holes_per_leaf == 1:
        hole_y_values = [0.0]
    else:
        step = usable_hole_span / (mounting_holes_per_leaf - 1)
        hole_y_values = [
            -usable_hole_span / 2.0 + index * step
            for index in range(mounting_holes_per_leaf)
        ]

    # Continuous leaf stock stops outside the complete barrel envelope.  Only
    # alternating axial attachment tabs enter that envelope, so a knuckle can
    # join its own leaf without intersecting the opposite continuous leaf or
    # the opposite leaf's gap-separated knuckles.
    inner_leaf_gap = max(0.2, min(outer_radius * 0.35, pin_clearance))
    leaf_inner_x = outer_radius + inner_leaf_gap
    leaf_x = leaf_inner_x + leaf_width / 2.0
    left = (
        cq.Workplane("XY")
        .transformed(offset=(-leaf_x, 0.0, 0.0))
        .box(leaf_width, leaf_length, leaf_thickness, centered=(True, True, False))
    )
    right = left.mirror("YZ")
    left = cut_hole(
        left.faces(">Z").workplane().pushPoints([(0.0, y) for y in hole_y_values]),
        screw_type=screw_type,
        hole_style=hole_style,
        depth=leaf_thickness + 0.2,
    )
    right = cut_hole(
        right.faces(">Z").workplane().pushPoints([(0.0, y) for y in hole_y_values]),
        screw_type=screw_type,
        hole_style=hole_style,
        depth=leaf_thickness + 0.2,
    )

    y_cursor = -leaf_length / 2.0
    attachment_height = min(
        leaf_thickness,
        outer_radius - bore_radius,
    )
    for index in range(knuckle_count):
        knuckle = _knuckle(outer_radius, bore_radius, segment_length, y_cursor)
        right_side = index % 2 == 1
        attachment = _attachment_tab(
            leaf_inner_x,
            attachment_height,
            segment_length,
            y_cursor,
            right_side=right_side,
        )
        attached_knuckle = knuckle.union(attachment)
        if right_side:
            right = right.union(attached_knuckle)
        else:
            left = left.union(attached_knuckle)
        y_cursor += segment_length + knuckle_gap

    left = left.clean()
    right = right.clean()
    if open_angle > 0.0:
        right = right.rotate(
            (0.0, 0.0, outer_radius),
            (0.0, 1.0, outer_radius),
            -open_angle,
        )

    shapes: list[cq.Shape] = [left.val(), right.val()]
    if bool(include_pin):
        pin_overhang = max(0.6, pin_diameter * 0.3)
        pin = (
            cq.Workplane("XY")
            .circle(pin_diameter / 2.0)
            .extrude(leaf_length + 2.0 * pin_overhang)
            .rotate((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), -90.0)
            .translate((0.0, -leaf_length / 2.0 - pin_overhang, outer_radius))
        )
        shapes.append(pin.val())

    hinge = cq.Workplane("XY").newObject([cq.Compound.makeCompound(shapes)])
    return _tag_hinge_features(
        hinge,
        outer_radius,
        leaf_inner_x,
        leaf_length,
        leaf_width,
        open_angle,
    )


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point."""
    return build_parametric_hinge(**parameters)


__all__ = ["build", "build_parametric_hinge"]
