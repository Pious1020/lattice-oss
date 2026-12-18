"""Parametric mounting plate with hardware-aware elongated adjustment slots.

The recipe accepts intentionally forgiving inputs because generated calls may
probe outside a useful manufacturing range.  Counts are clamped to two through
eight slots; unsafe pitches and plate dimensions grow to retain a real material
ligament instead of allowing slot or opening cutters to merge with an edge.
All dimensions are millimetres.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import cos, isfinite, radians, sin, tan

import cadquery as cq

from .hardware import get_fastener_spec, hole_dimensions, normalize_hole_style


FEATURE_TAGS = ("mounting_face", "adjustment_slots", "adapter_outline")

_CUTTER_OVERSHOOT = 0.05
_MIN_PLATE_DIMENSION = 12.0
_MAX_PLATE_DIMENSION = 1_000.0
_MIN_THICKNESS = 1.2
_MAX_THICKNESS = 40.0
_MIN_SLOT_COUNT = 2
_MAX_SLOT_COUNT = 8


@dataclass(frozen=True, slots=True)
class _SlotEnvelope:
    """Resolved shaft slot and any larger entry profile."""

    screw_type: str
    hole_style: str
    slot_width: float
    slot_length: float
    recess_width: float
    recess_length: float
    recess_depth: float


def _bounded_number(
    value: object,
    default: float,
    minimum: float,
    maximum: float,
) -> float:
    """Return a finite float clamped to inclusive modelling bounds."""

    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not isfinite(number):
        number = default
    return min(max(number, minimum), maximum)


def _bounded_count(value: object) -> int:
    if isinstance(value, bool):
        return 4
    try:
        count = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        count = 4
    return min(max(count, _MIN_SLOT_COUNT), _MAX_SLOT_COUNT)


def _enabled(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    return bool(value)


def _layout_name(value: object) -> str:
    if not isinstance(value, str):
        return "rectangular"
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    if normalized in {"linear", "line", "row", "single_row"}:
        return "linear"
    return "rectangular"


def _axis_name(value: object) -> str:
    if not isinstance(value, str):
        return "x"
    normalized = value.strip().lower()
    return "y" if normalized in {"y", "vertical", "column"} else "x"


def _orientation_angle(value: object) -> float:
    if isinstance(value, str):
        normalized = value.strip().lower().replace("-", "_")
        named_angles = {
            "x": 0.0,
            "horizontal": 0.0,
            "longitudinal": 0.0,
            "y": 90.0,
            "vertical": 90.0,
            "transverse": 90.0,
        }
        if normalized in named_angles:
            return named_angles[normalized]
    return _bounded_number(value, 0.0, -360_000.0, 360_000.0) % 180.0


def _slot_envelope(
    screw_type: object,
    hole_style: object,
    requested_length: object,
) -> _SlotEnvelope:
    """Derive every slot width and entry envelope from ``hardware.py``.

    The public hardware table remains the single source of fastener policy.
    Widened entry profiles keep the same screw-centre travel as the through
    slot, which means their end-to-end length grows with their diameter.
    """

    specification = get_fastener_spec(screw_type)
    style = normalize_hole_style(hole_style)
    dimensions = hole_dimensions(specification.screw_type, style)
    slot_width = dimensions["diameter"]
    minimum_length = slot_width + max(1.0, slot_width * 0.5)
    slot_length = _bounded_number(
        requested_length,
        max(16.0, minimum_length),
        minimum_length,
        120.0,
    )
    recess_width = dimensions.get(
        "recess_diameter",
        dimensions.get("entry_diameter", slot_width),
    )
    recess_length = slot_length + recess_width - slot_width

    if style == "heat_set":
        recess_depth = min(
            1.2,
            max(0.6, specification.heat_set_diameter * 0.2),
        )
    elif style == "counterbore":
        recess_depth = specification.counterbore_depth
    elif style == "countersink":
        recess_depth = (
            (specification.countersink_diameter - specification.clearance_diameter)
            / 2.0
            / tan(radians(specification.countersink_angle / 2.0))
        )
    else:
        recess_depth = 0.0

    return _SlotEnvelope(
        screw_type=specification.screw_type,
        hole_style=style,
        slot_width=slot_width,
        slot_length=slot_length,
        recess_width=recess_width,
        recess_length=recess_length,
        recess_depth=recess_depth,
    )


def _profile_extents(envelope: _SlotEnvelope, angle: float) -> tuple[float, float]:
    """Return axis-aligned half extents of the widest rounded-slot profile."""

    direction = radians(angle)
    half_centre_travel = (
        envelope.recess_length - envelope.recess_width
    ) / 2.0
    radius = envelope.recess_width / 2.0
    return (
        abs(cos(direction)) * half_centre_travel + radius,
        abs(sin(direction)) * half_centre_travel + radius,
    )


def _linear_positions(
    count: int,
    axis: str,
    pitch: float,
    opening_enabled: bool,
    opening_width: float,
    opening_height: float,
    x_extent: float,
    y_extent: float,
    ligament: float,
) -> list[tuple[float, float]]:
    span = (count - 1) * pitch
    offsets = [-span / 2.0 + index * pitch for index in range(count)]
    if axis == "y":
        x_offset = (
            opening_width / 2.0 + x_extent + ligament
            if opening_enabled
            else 0.0
        )
        return [(x_offset, offset) for offset in offsets]
    y_offset = (
        opening_height / 2.0 + y_extent + ligament
        if opening_enabled
        else 0.0
    )
    return [(offset, y_offset) for offset in offsets]


def _rectangular_positions(
    count: int,
    pitch_x: float,
    pitch_y: float,
) -> list[tuple[float, float]]:
    """Build two side columns, leaving a predictable central adapter window."""

    left_count = (count + 1) // 2
    right_count = count // 2

    def column(x_position: float, rows: int) -> list[tuple[float, float]]:
        span = (rows - 1) * pitch_y
        return [
            (x_position, -span / 2.0 + row * pitch_y)
            for row in range(rows)
        ]

    return column(-pitch_x / 2.0, left_count) + column(
        pitch_x / 2.0, right_count
    )


def _lofted_recess_cutter(
    position: tuple[float, float],
    envelope: _SlotEnvelope,
    angle: float,
    plate_thickness: float,
    recess_depth: float,
) -> cq.Workplane:
    """Create a tapered slot entry from shaft profile to head envelope."""

    x_position, y_position = position
    return (
        cq.Workplane(
            "XY",
            origin=(
                x_position,
                y_position,
                plate_thickness - recess_depth,
            ),
        )
        .slot2D(envelope.slot_length, envelope.slot_width, angle)
        .workplane(offset=recess_depth + _CUTTER_OVERSHOOT)
        .slot2D(envelope.recess_length, envelope.recess_width, angle)
        .loft(combine=True)
    )


def build_slotted_mounting_plate(
    plate_width: float = 80.0,
    plate_height: float = 52.0,
    plate_thickness: float = 4.0,
    corner_radius: float = 4.0,
    slot_count: int = 4,
    slot_layout: str = "rectangular",
    slot_orientation: str | float = "vertical",
    layout_axis: str = "x",
    slot_length: float = 16.0,
    slot_pitch: float = 34.0,
    row_pitch: float | None = 28.0,
    edge_margin: float = 4.0,
    screw_type: str = "M3",
    hole_style: str = "clearance",
    center_opening: bool = False,
    opening_width: float = 30.0,
    opening_height: float = 20.0,
    opening_corner_radius: float = 2.0,
) -> cq.Workplane:
    """Build a rounded adapter plate with linear or two-column adjustment slots.

    ``slot_orientation`` accepts X/Y names or an angle in degrees.  For a
    linear layout, ``layout_axis`` selects the array direction and
    ``slot_pitch`` is its centre pitch.  Rectangular layouts use
    ``slot_pitch`` between columns and ``row_pitch`` between rows.  Enabling a
    centre opening moves a linear row to one side; rectangular layouts widen
    their columns as needed.  These rules retain ligaments without dropping
    requested slots when inputs are cramped.
    """

    count = _bounded_count(slot_count)
    layout = _layout_name(slot_layout)
    axis = _axis_name(layout_axis)
    angle = _orientation_angle(slot_orientation)
    envelope = _slot_envelope(screw_type, hole_style, slot_length)

    thickness = _bounded_number(
        plate_thickness,
        4.0,
        max(_MIN_THICKNESS, envelope.recess_depth + 0.4),
        _MAX_THICKNESS,
    )
    width = _bounded_number(
        plate_width,
        80.0,
        _MIN_PLATE_DIMENSION,
        _MAX_PLATE_DIMENSION,
    )
    height = _bounded_number(
        plate_height,
        52.0,
        _MIN_PLATE_DIMENSION,
        _MAX_PLATE_DIMENSION,
    )
    radius = _bounded_number(corner_radius, 4.0, 0.0, 100.0)

    x_extent, y_extent = _profile_extents(envelope, angle)
    ligament = max(1.2, envelope.recess_width * 0.25)
    margin = max(
        ligament,
        radius,
        _bounded_number(edge_margin, 4.0, 0.0, 100.0),
    )

    opening_is_enabled = _enabled(center_opening)
    requested_opening_width = _bounded_number(
        opening_width,
        30.0,
        ligament * 2.0,
        600.0,
    )
    requested_opening_height = _bounded_number(
        opening_height,
        20.0,
        ligament * 2.0,
        600.0,
    )

    # Keep the growth policy inside the documented plate maximum even for
    # eight long slots, maximum margins, and oversized opening requests.
    if opening_is_enabled:
        if layout == "rectangular":
            maximum_opening_width = max(
                2.0 * ligament,
                _MAX_PLATE_DIMENSION
                - 4.0 * x_extent
                - 2.0 * ligament
                - 2.0 * margin,
            )
            requested_opening_width = min(
                requested_opening_width,
                maximum_opening_width,
            )
            requested_opening_height = min(
                requested_opening_height,
                _MAX_PLATE_DIMENSION - 2.0 * margin,
            )
        elif axis == "x":
            requested_opening_height = min(
                requested_opening_height,
                max(
                    2.0 * ligament,
                    _MAX_PLATE_DIMENSION
                    - 4.0 * y_extent
                    - 2.0 * ligament
                    - 2.0 * margin,
                ),
            )
        else:
            requested_opening_width = min(
                requested_opening_width,
                max(
                    2.0 * ligament,
                    _MAX_PLATE_DIMENSION
                    - 4.0 * x_extent
                    - 2.0 * ligament
                    - 2.0 * margin,
                ),
            )
    requested_pitch = _bounded_number(slot_pitch, 34.0, ligament, 200.0)
    requested_row_pitch = _bounded_number(
        requested_pitch if row_pitch is None else row_pitch,
        requested_pitch,
        ligament,
        200.0,
    )

    if layout == "rectangular":
        minimum_pitch_x = 2.0 * x_extent + ligament
        if opening_is_enabled:
            minimum_pitch_x = (
                2.0 * x_extent
                + requested_opening_width
                + 2.0 * ligament
            )
        maximum_pitch_x = max(
            minimum_pitch_x,
            _MAX_PLATE_DIMENSION - 2.0 * (x_extent + margin),
        )
        pitch_x = min(max(requested_pitch, minimum_pitch_x), maximum_pitch_x)
        minimum_pitch_y = 2.0 * y_extent + ligament
        maximum_rows = max((count + 1) // 2, 1)
        maximum_pitch_y = (
            (_MAX_PLATE_DIMENSION - 2.0 * (y_extent + margin))
            / (maximum_rows - 1)
            if maximum_rows > 1
            else _MAX_PLATE_DIMENSION
        )
        pitch_y = min(
            max(requested_row_pitch, minimum_pitch_y),
            max(minimum_pitch_y, maximum_pitch_y),
        )
        positions = _rectangular_positions(count, pitch_x, pitch_y)
    else:
        minimum_pitch = (
            2.0 * y_extent + ligament
            if axis == "y"
            else 2.0 * x_extent + ligament
        )
        array_extent = y_extent if axis == "y" else x_extent
        available_array_span = max(
            0.0,
            _MAX_PLATE_DIMENSION - 2.0 * (array_extent + margin),
        )
        maximum_safe_count = max(
            _MIN_SLOT_COUNT,
            int(available_array_span / minimum_pitch) + 1,
        )
        count = min(count, maximum_safe_count)
        maximum_pitch = available_array_span / (count - 1)
        pitch = min(
            max(requested_pitch, minimum_pitch),
            max(minimum_pitch, maximum_pitch),
        )
        positions = _linear_positions(
            count,
            axis,
            pitch,
            opening_is_enabled,
            requested_opening_width,
            requested_opening_height,
            x_extent,
            y_extent,
            ligament,
        )

    maximum_x = max(abs(x_position) + x_extent for x_position, _ in positions)
    maximum_y = max(abs(y_position) + y_extent for _, y_position in positions)
    opening_half_width = requested_opening_width / 2.0 if opening_is_enabled else 0.0
    opening_half_height = (
        requested_opening_height / 2.0 if opening_is_enabled else 0.0
    )
    width = max(width, 2.0 * (max(maximum_x, opening_half_width) + margin))
    height = max(height, 2.0 * (max(maximum_y, opening_half_height) + margin))

    # Keeping the corner radius within the protected edge margin guarantees
    # that every slot envelope stays inside the rounded plate outline.
    radius = min(radius, margin, width / 2.0 - 0.05, height / 2.0 - 0.05)
    plate = cq.Workplane("XY").box(
        width,
        height,
        thickness,
        centered=(True, True, False),
    )
    if radius > 0.01:
        plate = plate.edges("|Z").fillet(radius)

    # Tags are recorded before subtractive operations so the named selections
    # retain their semantic identity even when topological indices change.
    plate.edges("|Z").tag("adapter_outline")
    plate.faces(">Z").tag("mounting_face")

    if opening_is_enabled:
        safe_opening_width = min(
            requested_opening_width,
            width - 2.0 * margin,
        )
        safe_opening_height = min(
            requested_opening_height,
            height - 2.0 * margin,
        )
        if layout == "rectangular":
            inner_slot_edge = min(
                abs(x_position) - x_extent for x_position, _ in positions
            )
            safe_opening_width = min(
                safe_opening_width,
                2.0 * max(ligament, inner_slot_edge - ligament),
            )

        opening_radius = min(
            _bounded_number(opening_corner_radius, 2.0, 0.0, 100.0),
            safe_opening_width / 2.0 - 0.05,
            safe_opening_height / 2.0 - 0.05,
        )
        opening_cutter = cq.Workplane("XY").box(
            safe_opening_width,
            safe_opening_height,
            thickness + 2.0 * _CUTTER_OVERSHOOT,
            centered=(True, True, False),
        ).translate((0.0, 0.0, -_CUTTER_OVERSHOOT))
        if opening_radius > 0.01:
            opening_cutter = opening_cutter.edges("|Z").fillet(opening_radius)
        plate = plate.cut(opening_cutter)

    slot_profiles = (
        plate.faces(">Z")
        .workplane()
        .pushPoints(positions)
        .slot2D(envelope.slot_length, envelope.slot_width, angle)
    )
    slot_profiles.wires().tag("adjustment_slots")
    plate = slot_profiles.cutThruAll()

    if envelope.recess_width > envelope.slot_width + 1e-9:
        # Thickness was grown above, so the canonical recess depth is retained
        # with at least 0.4 mm of smaller-slot throat beneath it.
        recess_depth = envelope.recess_depth
        if envelope.hole_style == "counterbore":
            plate = (
                plate.faces(">Z")
                .workplane()
                .pushPoints(positions)
                .slot2D(envelope.recess_length, envelope.recess_width, angle)
                .cutBlind(-recess_depth)
            )
        else:
            for position in positions:
                plate = plate.cut(
                    _lofted_recess_cutter(
                        position,
                        envelope,
                        angle,
                        thickness,
                        recess_depth,
                    )
                )

    plate = plate.clean()
    plate.faces(">Z").tag("mounting_face")
    return plate


# Uniform recipe-loader entry point.
build = build_slotted_mounting_plate


__all__ = ["FEATURE_TAGS", "build", "build_slotted_mounting_plate"]
