"""DIN-35 top-hat rail clip and adapter recipes.

The clip uses a rigid hook on one rail flange and segmented cantilever catch tabs
on the opposite flange.  The catch lip has a triangular lead-in so it can flex
outward during installation.  Dimensions are in millimetres and invalid/extreme
inputs are coerced and clamped to printable ranges.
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

DIN35_NOMINAL_WIDTH = 35.0
_EPSILON = 0.05
_MINIMUM_SMALL_HOLE_THROAT = 0.4


def _clamp_float(value: object, minimum: float, maximum: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        number = default
    return max(minimum, min(maximum, number))


def _clamp_count(value: object, minimum: int, maximum: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(minimum, min(maximum, number))


def _hole_envelope(screw_type: str, hole_style: str) -> float:
    spec = get_fastener_spec(screw_type)
    return {
        "clearance": spec.clearance_diameter,
        "tapped": spec.tapped_diameter,
        "heat_set": spec.heat_set_mouth_diameter,
        "counterbore": spec.counterbore_diameter,
        "countersink": spec.countersink_diameter,
    }[hole_style]


def _minimum_hole_stock_thickness(
    screw_type: str,
    hole_style: str,
    existing_minimum: float,
) -> float:
    """Keep a 0.4 mm throat below each canonical entry feature."""

    spec = get_fastener_spec(screw_type)
    if hole_style in {"clearance", "tapped"}:
        return existing_minimum
    if hole_style == "heat_set":
        feature_depth = min(1.2, max(0.6, spec.heat_set_diameter * 0.2))
    elif hole_style == "counterbore":
        feature_depth = spec.counterbore_depth
    else:
        feature_depth = (
            (spec.countersink_diameter - spec.clearance_diameter)
            / 2.0
            / math.tan(math.radians(spec.countersink_angle / 2.0))
        )
    return max(existing_minimum, feature_depth + _MINIMUM_SMALL_HOLE_THROAT)


def _tag_mounting_hole_row(
    part: cq.Workplane,
    y_positions: list[float],
) -> None:
    """Tag final cylindrical and conical faces in the adapter's hole row."""

    feature_faces = []
    for face in part.faces().vals():
        if face.geomType() not in {"CYLINDER", "CONE"}:
            continue
        center = face.Center()
        if any(
            abs(center.x) <= _EPSILON
            and abs(center.y - y_position) <= _EPSILON
            for y_position in y_positions
        ):
            feature_faces.append(face)
    part.newObject(feature_faces).tag("mounting_hole_row")


def _tag_din35_clip_features(part: cq.Workplane) -> None:
    """Tag final hook and catch faces independently of plate side overhang.

    Both retaining features live below the adapter plate's ``z=0`` underside.
    The clamped DIN-35 span and engagement limits also keep the fixed feature
    entirely on negative X and every flexible feature entirely on positive X.
    Filtering final faces by those two invariants avoids selecting the farther
    outboard plate sides when ``side_overhang`` is nonzero.
    """

    fixed_faces = []
    flexible_faces = []
    for face in part.faces().vals():
        if face.BoundingBox().zmin >= -_EPSILON:
            continue
        if face.Center().x < 0.0:
            fixed_faces.append(face)
        else:
            flexible_faces.append(face)

    part.newObject(fixed_faces).tag("fixed_hook_faces")
    part.newObject(flexible_faces).tag("flexible_catch_tabs")
    part.faces("<Z").tag("din35_interface_faces")
    part.faces(">Z").tag("adapter_mounting_face")


def _tab_layout(
    clip_length: float,
    requested_count: object,
    requested_width: object,
    requested_relief: object,
    wall_thickness: float,
) -> tuple[list[tuple[float, float]], float]:
    """Return ``(start, width)`` spans for independently flexible catch tabs."""

    end_margin = max(2.0, wall_thickness)
    usable_length = max(4.0, clip_length - 2.0 * end_margin)
    relief = _clamp_float(requested_relief, 0.8, 8.0, 2.0)
    tab_width = _clamp_float(requested_width, 4.0, usable_length, 10.0)
    count = _clamp_count(requested_count, 1, 6, 2)
    maximum_count = max(1, int((usable_length + relief) / (tab_width + relief)))
    count = min(count, maximum_count)
    if count == 1:
        tab_width = min(tab_width, usable_length)
    else:
        maximum_width = (usable_length - (count - 1) * relief) / count
        tab_width = max(4.0, min(tab_width, maximum_width))
        while count > 1 and count * tab_width + (count - 1) * relief > usable_length:
            count -= 1

    occupied = count * tab_width + (count - 1) * relief
    first_start = (clip_length - occupied) / 2.0
    spans = [
        (first_start + index * (tab_width + relief), tab_width)
        for index in range(count)
    ]
    return spans, relief


def _build_din35_clip_geometry(
    clip_length: float,
    plate_thickness: float,
    rail_width: float,
    rail_height: float,
    rail_clearance: float,
    wall_thickness: float,
    hook_depth: float,
    fixed_hook_engagement: float,
    catch_engagement: float,
    catch_thickness: float,
    catch_tab_count: int,
    catch_tab_width: float,
    tab_relief: float,
    side_overhang: float,
) -> cq.Workplane:
    inner_span = rail_width + rail_clearance
    body_width = inner_span + 2.0 * (wall_thickness + side_overhang)
    left_inner_x = -inner_span / 2.0
    right_inner_x = inner_span / 2.0

    plate = (
        cq.Workplane("XY")
        .box(body_width, clip_length, plate_thickness, centered=(False, False, False))
        .translate((-body_width / 2.0, 0.0, 0.0))
    )
    fixed_wall = (
        cq.Workplane("XY")
        .box(wall_thickness, clip_length, hook_depth, centered=(False, False, False))
        .translate((left_inner_x - wall_thickness, 0.0, -hook_depth))
    )
    fixed_lip = (
        cq.Workplane("XY")
        .box(
            fixed_hook_engagement,
            clip_length,
            catch_thickness,
            centered=(False, False, False),
        )
        .translate((left_inner_x, 0.0, -hook_depth))
    )
    part = plate.union(fixed_wall).union(fixed_lip)

    tab_spans, _ = _tab_layout(
        clip_length,
        catch_tab_count,
        catch_tab_width,
        tab_relief,
        wall_thickness,
    )
    catch_profile = [
        (right_inner_x, -hook_depth + catch_thickness),
        (right_inner_x, -hook_depth),
        (right_inner_x - catch_engagement, -hook_depth),
    ]
    for y_start, tab_width in tab_spans:
        tab_wall = (
            cq.Workplane("XY")
            .box(wall_thickness, tab_width, hook_depth, centered=(False, False, False))
            .translate((right_inner_x, y_start, -hook_depth))
        )
        # The XZ plane normal is -Y, so start at the far end of the tab and
        # extrude toward its near end to create the snap-fit lead-in wedge.
        catch_lip = (
            cq.Workplane("XZ", origin=(0.0, y_start + tab_width, 0.0))
            .polyline(catch_profile)
            .close()
            .extrude(tab_width)
        )
        part = part.union(tab_wall).union(catch_lip)

    _tag_din35_clip_features(part)
    return part


def make_din35_rail_clip(
    clip_length: float = 45.0,
    plate_thickness: float = 4.0,
    rail_width: float = DIN35_NOMINAL_WIDTH,
    rail_height: float = 7.5,
    rail_clearance: float = 0.4,
    wall_thickness: float = 2.2,
    hook_depth: float = 9.0,
    fixed_hook_engagement: float = 2.0,
    catch_engagement: float = 2.0,
    catch_thickness: float = 1.4,
    catch_tab_count: int = 2,
    catch_tab_width: float = 10.0,
    tab_relief: float = 2.0,
    side_overhang: float = 3.0,
) -> cq.Workplane:
    """Build a standalone DIN-35 snap clip with segmented flexible catches."""

    length = _clamp_float(clip_length, 15.0, 180.0, 45.0)
    rail_width = _clamp_float(rail_width, 34.5, 35.5, DIN35_NOMINAL_WIDTH)
    rail_height = _clamp_float(rail_height, 5.0, 16.0, 7.5)
    clearance = _clamp_float(rail_clearance, 0.15, 1.5, 0.4)
    wall = _clamp_float(wall_thickness, 1.2, 5.0, 2.2)
    top_thickness = _clamp_float(plate_thickness, 2.0, 12.0, 4.0)
    catch_depth = _clamp_float(
        hook_depth,
        rail_height + 0.8,
        rail_height + 8.0,
        rail_height + 1.5,
    )
    catch_thickness = _clamp_float(catch_thickness, 0.8, wall, 1.4)
    maximum_engagement = min(5.0, (rail_width + clearance) * 0.2)
    fixed_engagement = _clamp_float(
        fixed_hook_engagement,
        0.5,
        maximum_engagement,
        2.0,
    )
    flexible_engagement = _clamp_float(
        catch_engagement,
        0.5,
        maximum_engagement,
        2.0,
    )
    overhang = _clamp_float(side_overhang, 0.0, 20.0, 3.0)

    return _build_din35_clip_geometry(
        length,
        top_thickness,
        rail_width,
        rail_height,
        clearance,
        wall,
        catch_depth,
        fixed_engagement,
        flexible_engagement,
        catch_thickness,
        catch_tab_count,
        catch_tab_width,
        tab_relief,
        overhang,
    )


def make_din35_rail_adapter(
    clip_length: float = 60.0,
    plate_thickness: float = 4.0,
    rail_width: float = DIN35_NOMINAL_WIDTH,
    rail_height: float = 7.5,
    rail_clearance: float = 0.4,
    wall_thickness: float = 2.2,
    hook_depth: float = 9.0,
    fixed_hook_engagement: float = 2.0,
    catch_engagement: float = 2.0,
    catch_thickness: float = 1.4,
    catch_tab_count: int = 2,
    catch_tab_width: float = 10.0,
    tab_relief: float = 2.0,
    side_overhang: float = 6.0,
    mounting_holes: int = 2,
    hole_edge_offset: float = 10.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
) -> cq.Workplane:
    """Build a DIN-35 clip-backed adapter plate with standardized holes."""

    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    length = _clamp_float(clip_length, 15.0, 180.0, 60.0)
    minimum_thickness = _minimum_hole_stock_thickness(
        screw_type,
        hole_style,
        2.0,
    )
    top_thickness = _clamp_float(
        plate_thickness,
        minimum_thickness,
        12.0,
        4.0,
    )
    part = make_din35_rail_clip(
        clip_length=length,
        plate_thickness=top_thickness,
        rail_width=rail_width,
        rail_height=rail_height,
        rail_clearance=rail_clearance,
        wall_thickness=wall_thickness,
        hook_depth=hook_depth,
        fixed_hook_engagement=fixed_hook_engagement,
        catch_engagement=catch_engagement,
        catch_thickness=catch_thickness,
        catch_tab_count=catch_tab_count,
        catch_tab_width=catch_tab_width,
        tab_relief=tab_relief,
        side_overhang=side_overhang,
    )

    hole_envelope = _hole_envelope(screw_type, hole_style)
    minimum_margin = hole_envelope / 2.0 + 1.5
    margin = _clamp_float(
        hole_edge_offset,
        minimum_margin,
        max(minimum_margin, length / 2.0),
        max(10.0, minimum_margin),
    )
    count = _clamp_count(mounting_holes, 0, 8, 2)
    span = max(0.0, length - 2.0 * margin)
    maximum_count = max(1, int(span / (hole_envelope + 3.0)) + 1)
    count = min(count, maximum_count)
    if count == 0:
        y_positions: list[float] = []
    elif count == 1:
        y_positions = [length / 2.0]
    else:
        pitch = span / (count - 1)
        y_positions = [margin + index * pitch for index in range(count)]

    for y_position in y_positions:
        cutter = make_hole_cutter(
            screw_type=screw_type,
            hole_style=hole_style,
            depth=top_thickness + 2.0 * _EPSILON,
        )
        cutter = cutter.rotate((0, 0, 0), (1, 0, 0), 180).translate(
            (0.0, y_position, top_thickness + _EPSILON)
        )
        part = part.cut(cutter)

    _tag_din35_clip_features(part)
    _tag_mounting_hole_row(part, y_positions)
    return part


__all__ = [
    "DIN35_NOMINAL_WIDTH",
    "make_din35_rail_adapter",
    "make_din35_rail_clip",
]
