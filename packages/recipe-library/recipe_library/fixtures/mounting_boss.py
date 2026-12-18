"""Printable enclosure and equipment mounting boss recipe.

The boss is intentionally forgiving at the recipe boundary: numeric values are
clamped to printable ranges, screw inputs are normalized by :mod:`hardware`,
and undersized bodies grow around the *largest* profile used by the selected
hole style.  The axial interface remains blind so a solid centre web is always
left against the base mounting face.
"""

from __future__ import annotations

from math import cos, hypot, isfinite, pi, radians, tan

import cadquery as cq

from .hardware import (
    cut_hole,
    get_fastener_spec,
    hole_dimensions,
    normalize_hole_style,
    normalize_screw_type,
)


FEATURE_TAGS = (
    "base_mounting_face",
    "hardware_interface",
    "gusset_faces",
    "boss_outline",
)

__all__ = ["FEATURE_TAGS", "build", "build_mounting_boss"]


def _clamped_number(
    value: object,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    """Return a finite float inside the supplied closed interval."""

    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if not isfinite(result):
        return default
    return min(max(result, minimum), maximum)


def _clamped_gusset_count(value: object) -> int:
    """Return an integer radial gusset count in the supported 0--8 range."""

    if isinstance(value, bool):
        return 4
    try:
        result = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return 4
    return min(max(result, 0), 8)


def _body_shape(value: object) -> str:
    if isinstance(value, str):
        normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
        if normalized in {"hex", "hexagon", "hexagonal"}:
            return "hex"
    return "round"


def _interface_envelope(
    screw_type: str,
    hole_style: str,
) -> tuple[float, float, float]:
    """Return cutter diameter, recess depth, and useful minimum hole depth."""

    spec = get_fastener_spec(screw_type)
    dimensions = hole_dimensions(screw_type, hole_style)
    envelope_diameter = max(
        dimensions["diameter"],
        dimensions.get("entry_diameter", 0.0),
        dimensions.get("recess_diameter", 0.0),
    )

    recess_depth = 0.0
    if hole_style == "counterbore":
        recess_depth = dimensions["recess_depth"]
    elif hole_style == "countersink":
        radial_change = (
            dimensions["recess_diameter"] - dimensions["diameter"]
        ) / 2.0
        recess_depth = radial_change / tan(radians(dimensions["angle"] / 2.0))
    elif hole_style == "heat_set":
        # Keep in step with hardware.make_hole_cutter's printable lead-in.
        recess_depth = min(1.2, max(0.6, spec.heat_set_diameter * 0.2))

    useful_depth = max(1.0, recess_depth + 0.4)
    if hole_style in {"tapped", "heat_set"}:
        useful_depth = max(useful_depth, spec.nominal_diameter * 1.5)
    elif hole_style == "clearance":
        useful_depth = max(useful_depth, spec.nominal_diameter)
    return envelope_diameter, recess_depth, useful_depth


def _tag_features(
    part: cq.Workplane,
    *,
    body_diameter: float,
    flange_thickness: float,
    gusset_count: int,
) -> cq.Workplane:
    """Attach stable validator query tags to final-result topology."""

    part.faces("<Z").tag("base_mounting_face")
    top_faces = part.faces(">Z")
    top_faces.tag("hardware_interface")

    outline_edges = []
    for edge in top_faces.edges().vals():
        bounds = edge.BoundingBox()
        radial_extent = max(
            abs(bounds.xmin),
            abs(bounds.xmax),
            abs(bounds.ymin),
            abs(bounds.ymax),
        )
        if radial_extent >= body_diameter * 0.45:
            outline_edges.append(edge)
    part.newObject(outline_edges).tag("boss_outline")

    gusset_faces = []
    if gusset_count:
        for face in part.faces().vals():
            centre = face.Center()
            radial_centre = hypot(centre.x, centre.y)
            if (
                radial_centre > body_diameter / 2.0
                and centre.z > flange_thickness * 0.9
            ):
                gusset_faces.append(face)
    part.newObject(gusset_faces).tag("gusset_faces")
    return part


def build_mounting_boss(
    height: float = 12.0,
    body_diameter: float = 10.0,
    body_shape: str = "round",
    flange_diameter: float = 18.0,
    flange_thickness: float = 2.4,
    flange_edge_margin: float = 2.0,
    gusset_count: int = 4,
    gusset_thickness: float = 2.0,
    gusset_height: float = 7.0,
    screw_type: str = "M3",
    hole_style: str = "heat_set",
    hole_depth: float = 8.0,
    wall_thickness: float = 1.6,
    center_web: float = 1.2,
) -> cq.Workplane:
    """Build one parametric mounting boss centred on the global Z axis.

    ``body_diameter`` is the outside diameter of a round boss and the
    across-flats width of a hex boss.  ``height`` and ``gusset_height`` are
    measured from the base mounting face.  All hole styles enter through the
    top face and stop above ``center_web``.
    """

    resolved_screw_type = normalize_screw_type(screw_type)
    resolved_hole_style = normalize_hole_style(hole_style)
    resolved_body_shape = _body_shape(body_shape)
    resolved_gusset_count = _clamped_gusset_count(gusset_count)

    resolved_wall = _clamped_number(wall_thickness, 1.6, 0.8, 30.0)
    resolved_web = _clamped_number(center_web, 1.2, 0.8, 20.0)
    resolved_flange_thickness = _clamped_number(
        flange_thickness, 2.4, 0.8, 50.0
    )
    resolved_flange_margin = _clamped_number(
        flange_edge_margin, 2.0, 0.8, 30.0
    )

    envelope_diameter, _recess_depth, useful_depth = _interface_envelope(
        resolved_screw_type,
        resolved_hole_style,
    )
    resolved_body_diameter = max(
        _clamped_number(body_diameter, 10.0, 2.0, 200.0),
        envelope_diameter + 2.0 * resolved_wall,
    )
    requested_hole_depth = _clamped_number(hole_depth, 8.0, 0.5, 100.0)
    resolved_hole_depth = max(requested_hole_depth, useful_depth)
    resolved_height = max(
        _clamped_number(height, 12.0, 2.0, 200.0),
        resolved_hole_depth + resolved_web,
        resolved_flange_thickness + 0.8,
    )
    # The height clamp above grows the stock instead of shortening a standard
    # recess.  This final cap documents and enforces the preserved centre web.
    resolved_hole_depth = min(
        resolved_hole_depth,
        resolved_height - resolved_web,
    )

    if resolved_body_shape == "hex":
        body_corner_diameter = resolved_body_diameter / cos(pi / 6.0)
    else:
        body_corner_diameter = resolved_body_diameter
    resolved_flange_diameter = max(
        _clamped_number(flange_diameter, 18.0, 4.0, 300.0),
        body_corner_diameter + 2.0 * resolved_flange_margin,
    )

    flange = (
        cq.Workplane("XY")
        .circle(resolved_flange_diameter / 2.0)
        .extrude(resolved_flange_thickness)
    )
    if resolved_body_shape == "hex":
        body = (
            cq.Workplane("XY")
            .polygon(6, body_corner_diameter)
            .extrude(resolved_height)
        )
    else:
        body = (
            cq.Workplane("XY")
            .circle(resolved_body_diameter / 2.0)
            .extrude(resolved_height)
        )
    part = flange.union(body)

    if resolved_gusset_count:
        resolved_gusset_thickness = min(
            _clamped_number(gusset_thickness, 2.0, 0.8, 30.0),
            resolved_body_diameter,
            resolved_flange_diameter / 4.0,
        )
        maximum_gusset_height = resolved_height - 0.25
        resolved_gusset_height = min(
            max(
                _clamped_number(gusset_height, 7.0, 1.0, 190.0),
                resolved_flange_thickness + 0.5,
            ),
            maximum_gusset_height,
        )
        gusset_base_z = resolved_flange_thickness * 0.6
        inner_radius = resolved_body_diameter * 0.38
        outer_radius = (
            resolved_flange_diameter / 2.0 - resolved_flange_margin * 0.25
        )
        gusset = (
            cq.Workplane("XZ")
            .moveTo(inner_radius, gusset_base_z)
            .lineTo(outer_radius, gusset_base_z)
            .lineTo(inner_radius, resolved_gusset_height)
            .close()
            .extrude(resolved_gusset_thickness / 2.0, both=True)
        )
        angle_step = 360.0 / resolved_gusset_count
        for index in range(resolved_gusset_count):
            rotated_gusset = gusset.rotate(
                (0.0, 0.0, 0.0),
                (0.0, 0.0, 1.0),
                index * angle_step,
            )
            part = part.union(rotated_gusset)

    interface_workplane = part.faces(">Z").workplane(
        centerOption="CenterOfBoundBox"
    )
    part = cut_hole(
        interface_workplane,
        screw_type=resolved_screw_type,
        hole_style=resolved_hole_style,
        depth=resolved_hole_depth,
    ).clean()
    return _tag_features(
        part,
        body_diameter=resolved_body_diameter,
        flange_thickness=resolved_flange_thickness,
        gusset_count=resolved_gusset_count,
    )


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point for :func:`build_mounting_boss`."""

    return build_mounting_boss(**parameters)


__all__ = ["FEATURE_TAGS", "build", "build_mounting_boss"]
