"""Round and hexagonal PCB standoff recipes.

Standoff configurations describe the bottom and top ends in that order:
``female_female``, ``male_female``, ``female_male``, or ``male_male``.  Female
ends use the shared fastener cutter, while male ends use the selected metric
fastener's nominal diameter with an optional print allowance.  Modelled studs
are thread envelopes; manufacturing/export tooling may add cosmetic threads.
"""

from __future__ import annotations

import math

import cadquery as cq

from .hardware import (
    get_fastener_spec,
    make_hole_cutter,
    normalize_hole_style,
    normalize_screw_type,
)

_EPSILON = 0.05
_CONFIGURATIONS = {
    "female_female": ("female", "female"),
    "male_female": ("male", "female"),
    "female_male": ("female", "male"),
    "male_male": ("male", "male"),
}


def _clamp_float(value: object, minimum: float, maximum: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return max(minimum, min(maximum, number))


def _normalize_body_shape(value: object) -> str:
    token = str(value).strip().lower().replace("-", "_")
    return "round" if token in {"round", "circular", "circle"} else "hex"


def _normalize_configuration(value: object) -> str:
    token = (
        str(value)
        .strip()
        .lower()
        .replace("-", "_")
        .replace("/", "_")
        .replace(" ", "_")
    )
    aliases = {
        "ff": "female_female",
        "mf": "male_female",
        "fm": "female_male",
        "mm": "male_male",
        "female": "female_female",
        "male": "male_male",
    }
    token = aliases.get(token, token)
    return token if token in _CONFIGURATIONS else "female_female"


def _hole_envelope(screw_type: str, hole_style: str) -> float:
    spec = get_fastener_spec(screw_type)
    return {
        "clearance": spec.clearance_diameter,
        "tapped": spec.tapped_diameter,
        "heat_set": spec.heat_set_mouth_diameter,
        "counterbore": spec.counterbore_diameter,
        "countersink": spec.countersink_diameter,
    }[hole_style]


def _make_body(body_shape: str, body_size: float, height: float) -> cq.Workplane:
    if body_shape == "round":
        return cq.Workplane("XY").circle(body_size / 2.0).extrude(height)

    # ``body_size`` is across flats.  A regular hexagon's circumradius is
    # across_flats / sqrt(3); using explicit vertices avoids API ambiguity over
    # whether a polygon diameter is inscribed or circumscribed.
    radius = body_size / math.sqrt(3.0)
    points = [
        (
            radius * math.cos(math.radians(30.0 + index * 60.0)),
            radius * math.sin(math.radians(30.0 + index * 60.0)),
        )
        for index in range(6)
    ]
    return cq.Workplane("XY").polyline(points).close().extrude(height)


def _tag_body_faces(
    part: cq.Workplane,
    body_shape: str,
    body_size: float,
    body_height: float,
) -> None:
    """Tag final outside body faces without including studs or female bores."""

    if body_shape == "round":
        faces = []
        for face in part.faces("%Cylinder").vals():
            bounds = face.BoundingBox()
            if (
                abs(bounds.xlen - body_size) <= _EPSILON
                and abs(bounds.ylen - body_size) <= _EPSILON
                and abs(bounds.zmin) <= _EPSILON
                and abs(bounds.zmax - body_height) <= _EPSILON
            ):
                faces.append(face)
        part.newObject(faces).tag("round_body")
        return

    faces = []
    for face in part.faces("%Plane").vals():
        bounds = face.BoundingBox()
        normal = face.normalAt()
        if (
            abs(normal.z) <= _EPSILON
            and abs(bounds.zmin) <= _EPSILON
            and abs(bounds.zmax - body_height) <= _EPSILON
        ):
            faces.append(face)
    part.newObject(faces).tag("hex_body")


def make_pcb_standoff(
    height: float = 10.0,
    body_size: float = 7.0,
    body_shape: str = "hex",
    configuration: str = "female_female",
    male_length: float = 6.0,
    female_depth: float = 5.0,
    wall_thickness: float = 1.2,
    male_diameter_allowance: float = -0.1,
    screw_type: str = "M3",
    hole_style: str = "tapped",
) -> cq.Workplane:
    """Build a PCB standoff with independently selected bottom/top end types.

    For round bodies, ``body_size`` is the outside diameter.  For hex bodies it
    is the distance across flats.  Blind female depths are clamped so opposing
    bores retain a solid centre web.
    """

    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    shape = _normalize_body_shape(body_shape)
    configuration = _normalize_configuration(configuration)
    bottom_end, top_end = _CONFIGURATIONS[configuration]

    spec = get_fastener_spec(screw_type)
    nominal_diameter = spec.nominal_diameter
    wall = _clamp_float(wall_thickness, 0.8, 6.0, 1.2)
    female_count = (bottom_end == "female") + (top_end == "female")
    minimum_female_depth = max(2.5, nominal_diameter * 1.2)
    centre_web = max(1.2, nominal_diameter * 0.4)
    if female_count == 2:
        minimum_height = 2.0 * minimum_female_depth + centre_web
    elif female_count == 1:
        minimum_height = minimum_female_depth + centre_web
    else:
        minimum_height = max(2.0, nominal_diameter)
    body_height = _clamp_float(height, minimum_height, 100.0, max(10.0, minimum_height))

    if female_count == 2:
        maximum_female_depth = (body_height - centre_web) / 2.0
    elif female_count == 1:
        maximum_female_depth = body_height - centre_web
    else:
        maximum_female_depth = minimum_female_depth
    bore_depth = _clamp_float(
        female_depth,
        min(minimum_female_depth, maximum_female_depth),
        max(minimum_female_depth, maximum_female_depth),
        min(5.0, maximum_female_depth),
    )

    interface_envelope = (
        _hole_envelope(screw_type, hole_style)
        if female_count
        else nominal_diameter
    )
    minimum_body_size = interface_envelope + 2.0 * wall
    outside_size = _clamp_float(body_size, minimum_body_size, 50.0, max(7.0, minimum_body_size))
    stud_length = _clamp_float(
        male_length,
        max(2.0, nominal_diameter),
        30.0,
        max(6.0, nominal_diameter),
    )
    allowance = _clamp_float(male_diameter_allowance, -0.4, 0.4, -0.1)
    stud_diameter = max(1.0, nominal_diameter + allowance)

    part = _make_body(shape, outside_size, body_height)

    if bottom_end == "male":
        bottom_stud = (
            cq.Workplane("XY")
            .circle(stud_diameter / 2.0)
            .extrude(stud_length)
            .translate((0.0, 0.0, -stud_length))
        )
        part = part.union(bottom_stud)
    else:
        bottom_cutter = make_hole_cutter(
            screw_type=screw_type,
            hole_style=hole_style,
            depth=bore_depth + _EPSILON,
        ).translate((0.0, 0.0, -_EPSILON))
        part = part.cut(bottom_cutter)

    if top_end == "male":
        top_stud = (
            cq.Workplane("XY")
            .circle(stud_diameter / 2.0)
            .extrude(stud_length)
            .translate((0.0, 0.0, body_height))
        )
        part = part.union(top_stud)
    else:
        top_cutter = make_hole_cutter(
            screw_type=screw_type,
            hole_style=hole_style,
            depth=bore_depth + _EPSILON,
        )
        top_cutter = top_cutter.rotate((0, 0, 0), (1, 0, 0), 180).translate(
            (0.0, 0.0, body_height + _EPSILON)
        )
        part = part.cut(top_cutter)

    _tag_body_faces(part, shape, outside_size, body_height)
    part.faces("<Z").tag("bottom_interface_face")
    part.faces(">Z").tag("top_interface_face")
    return part


def make_round_pcb_standoff(
    height: float = 10.0,
    body_diameter: float = 7.0,
    configuration: str = "female_female",
    male_length: float = 6.0,
    female_depth: float = 5.0,
    wall_thickness: float = 1.2,
    male_diameter_allowance: float = -0.1,
    screw_type: str = "M3",
    hole_style: str = "tapped",
) -> cq.Workplane:
    """Build a round PCB standoff; ``body_diameter`` is the outside diameter."""

    return make_pcb_standoff(
        height=height,
        body_size=body_diameter,
        body_shape="round",
        configuration=configuration,
        male_length=male_length,
        female_depth=female_depth,
        wall_thickness=wall_thickness,
        male_diameter_allowance=male_diameter_allowance,
        screw_type=screw_type,
        hole_style=hole_style,
    )


def make_hex_pcb_standoff(
    height: float = 10.0,
    across_flats: float = 7.0,
    configuration: str = "female_female",
    male_length: float = 6.0,
    female_depth: float = 5.0,
    wall_thickness: float = 1.2,
    male_diameter_allowance: float = -0.1,
    screw_type: str = "M3",
    hole_style: str = "tapped",
) -> cq.Workplane:
    """Build a hex PCB standoff; ``across_flats`` is the wrench size."""

    return make_pcb_standoff(
        height=height,
        body_size=across_flats,
        body_shape="hex",
        configuration=configuration,
        male_length=male_length,
        female_depth=female_depth,
        wall_thickness=wall_thickness,
        male_diameter_allowance=male_diameter_allowance,
        screw_type=screw_type,
        hole_style=hole_style,
    )


__all__ = [
    "make_hex_pcb_standoff",
    "make_pcb_standoff",
    "make_round_pcb_standoff",
]
