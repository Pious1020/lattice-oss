"""Parametric enclosure faceplate with standardized mounting hardware."""

from __future__ import annotations

import math
from collections.abc import Sequence

import cadquery as cq

from .hardware import (
    cut_hole,
    hole_dimensions,
    normalize_hole_style,
    normalize_screw_type,
)


_EPSILON = 0.05
_MIN_LIGAMENT = 1.2
_PACKING_CLEARANCE = _MIN_LIGAMENT + _EPSILON
_FLOATING_REL_TOLERANCE = 1.0e-12
_FLOATING_ABS_TOLERANCE = 1.0e-9
_MAX_GRID_COUNT = 12
_MAX_CIRCULAR_OPENINGS = 16


def _bounded(
    value: object,
    minimum: float,
    maximum: float,
    default: float,
) -> float:
    """Coerce a finite number and clamp it to an inclusive interval."""

    maximum = max(minimum, maximum)
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    if not math.isfinite(number):
        if number == math.inf:
            number = maximum
        elif number == -math.inf:
            number = minimum
        else:
            number = default
    return min(max(number, minimum), maximum)


def _bounded_count(value: object) -> int:
    """Keep a perimeter grid large enough to retain corner mounting holes."""

    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        count = 2
    return min(max(count, 2), _MAX_GRID_COUNT)


def _as_bool(value: object, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"false", "no", "off", "0"}:
            return False
        if normalized in {"true", "yes", "on", "1"}:
            return True
    if value is None:
        return default
    return bool(value)


def _finite_or_none(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _axis_positions(
    dimension: float,
    requested_count: object,
    edge_margin: float,
    requested_spacing: object | None,
    minimum_pitch: float,
) -> list[float]:
    """Resolve a centered mounting axis from count and optional pitch."""

    available_span = max(0.0, dimension - 2.0 * edge_margin)
    # A heavily rounded or deliberately tiny panel can leave room for only one
    # safe centre on an axis.  Collapsing that axis is preferable to forcing
    # two overlapping corner holes.
    pitch_ratio = available_span / minimum_pitch
    nearest_interval_count = round(pitch_ratio)
    if math.isclose(
        pitch_ratio,
        nearest_interval_count,
        rel_tol=_FLOATING_REL_TOLERANCE,
        abs_tol=_FLOATING_ABS_TOLERANCE,
    ):
        pitch_ratio = float(nearest_interval_count)
    maximum_count = max(1, int(math.floor(pitch_ratio)) + 1)
    count = min(_bounded_count(requested_count), maximum_count)
    if count <= 1:
        return [0.0]

    maximum_pitch = available_span / (count - 1)
    if math.isclose(
        maximum_pitch,
        minimum_pitch,
        rel_tol=_FLOATING_REL_TOLERANCE,
        abs_tol=_FLOATING_ABS_TOLERANCE,
    ):
        maximum_pitch = minimum_pitch
    spacing = _finite_or_none(requested_spacing)
    pitch = maximum_pitch
    if spacing is not None:
        pitch = min(max(spacing, minimum_pitch), maximum_pitch)

    occupied_span = pitch * (count - 1)
    start = -occupied_span / 2.0
    return [start + index * pitch for index in range(count)]


def _perimeter_points(
    x_positions: Sequence[float],
    y_positions: Sequence[float],
) -> list[tuple[float, float]]:
    """Return only the boundary of a row/column grid, without duplicates."""

    points: list[tuple[float, float]] = []
    seen: set[tuple[float, float]] = set()
    last_column = len(x_positions) - 1
    last_row = len(y_positions) - 1
    for row, y_position in enumerate(y_positions):
        for column, x_position in enumerate(x_positions):
            if row not in {0, last_row} and column not in {0, last_column}:
                continue
            key = (round(x_position, 9), round(y_position, 9))
            if key not in seen:
                seen.add(key)
                points.append((x_position, y_position))
    return points


def _circular_diameters(
    values: object,
    maximum_diameter: float,
) -> list[float]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raw_values = [values]
    else:
        raw_values = list(values[:_MAX_CIRCULAR_OPENINGS])
    return [
        _bounded(value, 1.0, maximum_diameter, min(10.0, maximum_diameter))
        for value in raw_values
    ]


def _circular_positions(values: object) -> list[tuple[float, float] | None]:
    if values is None or isinstance(values, (str, bytes)):
        return []
    try:
        raw_positions = list(values)[:_MAX_CIRCULAR_OPENINGS]  # type: ignore[arg-type]
    except TypeError:
        return []

    positions: list[tuple[float, float] | None] = []
    for raw_position in raw_positions:
        if isinstance(raw_position, (str, bytes)):
            positions.append(None)
            continue
        try:
            coordinates = list(raw_position)  # type: ignore[arg-type]
        except TypeError:
            positions.append(None)
            continue
        if len(coordinates) < 2:
            positions.append(None)
            continue
        x_position = _finite_or_none(coordinates[0])
        y_position = _finite_or_none(coordinates[1])
        positions.append(
            None
            if x_position is None or y_position is None
            else (x_position, y_position)
        )
    return positions


def _automatic_circle_position(
    index: int,
    count: int,
    half_width: float,
    radius: float,
) -> tuple[float, float]:
    if count <= 1:
        return (0.0, 0.0)
    usable_span = max(0.0, 2.0 * (half_width - radius))
    return (-usable_span / 2.0 + index * usable_span / (count - 1), 0.0)


def _circle_position_is_safe(
    position: tuple[float, float],
    radius: float,
    half_width: float,
    half_height: float,
    placed_circles: Sequence[tuple[float, float, float]],
    rectangular_bounds: tuple[float, float, float, float] | None,
) -> bool:
    """Return whether one cutter preserves every required ligament."""

    center_x, center_y = position
    minimum_x = -half_width + radius
    maximum_x = half_width - radius
    minimum_y = -half_height + radius
    maximum_y = half_height - radius
    tolerance = _FLOATING_ABS_TOLERANCE
    if (
        minimum_x > maximum_x + tolerance
        or minimum_y > maximum_y + tolerance
        or center_x < minimum_x - tolerance
        or center_x > maximum_x + tolerance
        or center_y < minimum_y - tolerance
        or center_y > maximum_y + tolerance
    ):
        return False

    if rectangular_bounds is not None:
        left, right, bottom, top = rectangular_bounds
        closest_x = min(max(center_x, left), right)
        closest_y = min(max(center_y, bottom), top)
        distance = math.hypot(center_x - closest_x, center_y - closest_y)
        if distance + tolerance < radius + _PACKING_CLEARANCE:
            return False

    for other_x, other_y, other_radius in placed_circles:
        minimum_distance = radius + other_radius + _PACKING_CLEARANCE
        if (
            math.hypot(center_x - other_x, center_y - other_y) + tolerance
            < minimum_distance
        ):
            return False
    return True


def _circle_candidate_positions(
    preferred_position: tuple[float, float],
    radius: float,
    half_width: float,
    half_height: float,
    placed_circles: Sequence[tuple[float, float, float]],
    rectangular_bounds: tuple[float, float, float, float] | None,
) -> list[tuple[float, float]]:
    """Build a deterministic finite search around geometric constraints."""

    minimum_x = -half_width + radius
    maximum_x = half_width - radius
    minimum_y = -half_height + radius
    maximum_y = half_height - radius
    if minimum_x > maximum_x or minimum_y > maximum_y:
        return []

    preferred_x = min(max(preferred_position[0], minimum_x), maximum_x)
    preferred_y = min(max(preferred_position[1], minimum_y), maximum_y)
    x_values = [
        minimum_x,
        maximum_x,
        preferred_x,
        min(max(0.0, minimum_x), maximum_x),
    ]
    y_values = [
        minimum_y,
        maximum_y,
        preferred_y,
        min(max(0.0, minimum_y), maximum_y),
    ]

    # A modest uniform lattice handles open areas, while exact tangent/event
    # coordinates below make narrow corridors useful without a fine global mesh.
    lattice_intervals = 2 * _MAX_CIRCULAR_OPENINGS
    if maximum_x > minimum_x:
        x_values.extend(
            minimum_x
            + index * (maximum_x - minimum_x) / lattice_intervals
            for index in range(lattice_intervals + 1)
        )
    if maximum_y > minimum_y:
        y_values.extend(
            minimum_y
            + index * (maximum_y - minimum_y) / lattice_intervals
            for index in range(lattice_intervals + 1)
        )

    if rectangular_bounds is not None:
        left, right, bottom, top = rectangular_bounds
        rectangle_clearance = radius + _PACKING_CLEARANCE
        x_values.extend((left - rectangle_clearance, right + rectangle_clearance))
        y_values.extend((bottom - rectangle_clearance, top + rectangle_clearance))

    for other_x, other_y, other_radius in placed_circles:
        circle_clearance = radius + other_radius + _PACKING_CLEARANCE
        x_values.extend(
            (other_x, other_x - circle_clearance, other_x + circle_clearance)
        )
        y_values.extend(
            (other_y, other_y - circle_clearance, other_y + circle_clearance)
        )

    x_values = [min(max(value, minimum_x), maximum_x) for value in x_values]
    y_values = [min(max(value, minimum_y), maximum_y) for value in y_values]

    candidates: dict[tuple[float, float], tuple[float, float]] = {}

    def add_candidate(candidate_x: float, candidate_y: float) -> None:
        if (
            candidate_x < minimum_x - _FLOATING_ABS_TOLERANCE
            or candidate_x > maximum_x + _FLOATING_ABS_TOLERANCE
            or candidate_y < minimum_y - _FLOATING_ABS_TOLERANCE
            or candidate_y > maximum_y + _FLOATING_ABS_TOLERANCE
        ):
            return
        key = (round(candidate_x, 9), round(candidate_y, 9))
        candidates.setdefault(key, (candidate_x, candidate_y))

    for candidate_x in x_values:
        for candidate_y in y_values:
            add_candidate(candidate_x, candidate_y)

    # Radial events cover useful diagonal tangencies between circles and at
    # rectangular corners that a Cartesian event lattice can otherwise miss.
    for other_x, other_y, other_radius in placed_circles:
        circle_clearance = radius + other_radius + _PACKING_CLEARANCE
        for angle_index in range(24):
            angle = math.tau * angle_index / 24.0
            add_candidate(
                other_x + circle_clearance * math.cos(angle),
                other_y + circle_clearance * math.sin(angle),
            )
    if rectangular_bounds is not None:
        left, right, bottom, top = rectangular_bounds
        rectangle_clearance = radius + _PACKING_CLEARANCE
        for corner_x, corner_y in (
            (left, bottom),
            (left, top),
            (right, bottom),
            (right, top),
        ):
            for angle_index in range(24):
                angle = math.tau * angle_index / 24.0
                add_candidate(
                    corner_x + rectangle_clearance * math.cos(angle),
                    corner_y + rectangle_clearance * math.sin(angle),
                )

    return sorted(
        candidates.values(),
        key=lambda candidate: (
            (candidate[0] - preferred_x) ** 2
            + (candidate[1] - preferred_y) ** 2,
            abs(candidate[1] - preferred_y),
            abs(candidate[0] - preferred_x),
            candidate[1],
            candidate[0],
        ),
    )


def _resolve_circular_openings(
    diameters: Sequence[float],
    requested_positions: Sequence[tuple[float, float] | None],
    half_width: float,
    half_height: float,
    rectangular_bounds: tuple[float, float, float, float] | None,
) -> list[tuple[float, float, float]]:
    """Relocate unsafe circles and omit only candidates that cannot be packed."""

    placed_circles: list[tuple[float, float, float]] = []
    for index, diameter in enumerate(diameters):
        radius = diameter / 2.0
        requested_position = (
            requested_positions[index]
            if index < len(requested_positions)
            else None
        )
        preferred_position = requested_position or _automatic_circle_position(
            index,
            len(diameters),
            half_width,
            radius,
        )
        for candidate in _circle_candidate_positions(
            preferred_position,
            radius,
            half_width,
            half_height,
            placed_circles,
            rectangular_bounds,
        ):
            if _circle_position_is_safe(
                candidate,
                radius,
                half_width,
                half_height,
                placed_circles,
                rectangular_bounds,
            ):
                placed_circles.append((candidate[0], candidate[1], radius))
                break
    return placed_circles


def _tag_validator_faces(
    panel: cq.Workplane,
    width: float,
    height: float,
) -> cq.Workplane:
    """Attach stable semantic tags after all booleans and cleanup."""

    panel = panel.faces(">Z").tag("mounting_face").end()
    panel = panel.faces("<Z").tag("enclosure_interface").end()

    # Internal vertical planar, cylindrical, and conical faces are opening
    # walls.  Bounding-box containment excludes the straight and rounded outer
    # perimeter without relying on a particular opening count or topology.
    half_width = width / 2.0
    half_height = height / 2.0
    opening_faces: list[cq.Face] = []
    for face in panel.faces().vals():
        geometry = face.geomType()
        if geometry == "PLANE":
            if abs(face.normalAt().z) > _EPSILON:
                continue
        elif geometry not in {"CYLINDER", "CONE"}:
            continue
        bounds = face.BoundingBox()
        if (
            bounds.xmin > -half_width + _EPSILON
            and bounds.xmax < half_width - _EPSILON
            and bounds.ymin > -half_height + _EPSILON
            and bounds.ymax < half_height - _EPSILON
        ):
            opening_faces.append(face)
    if opening_faces:
        panel = panel.newObject(opening_faces).tag("panel_openings").end()
    return panel


def build_panel_faceplate(
    panel_width: float = 120.0,
    panel_height: float = 80.0,
    panel_thickness: float = 3.0,
    corner_radius: float = 4.0,
    *,
    mounting_rows: int = 2,
    mounting_columns: int = 2,
    mounting_edge_margin: float = 8.0,
    mounting_spacing_x: float | None = None,
    mounting_spacing_y: float | None = None,
    screw_type: str = "M3",
    hole_style: str = "clearance",
    include_rectangular_opening: bool = True,
    rectangular_opening_width: float = 55.0,
    rectangular_opening_height: float = 28.0,
    rectangular_opening_center_x: float = -15.0,
    rectangular_opening_center_y: float = 0.0,
    rectangular_opening_corner_radius: float = 2.0,
    circular_opening_diameters: Sequence[float] | None = (10.0, 10.0),
    circular_opening_positions: Sequence[Sequence[float]] | None = (
        (35.0, -12.0),
        (35.0, 12.0),
    ),
    opening_edge_margin: float = 2.0,
) -> cq.Workplane:
    """Build a rounded enclosure faceplate with hardware-safe openings.

    ``mounting_rows`` and ``mounting_columns`` describe a perimeter grid; the
    default 2-by-2 grid yields the usual four corner holes.  Optional spacing
    values are centre-to-centre pitch and are clamped to prevent overlaps.
    Rectangular and circular openings are constrained to the interior side of
    the mounting-hole band so extreme values remain enclosed by printable
    ligaments.
    """

    screw_type = normalize_screw_type(screw_type)
    hole_style = normalize_hole_style(hole_style)
    dimensions = hole_dimensions(screw_type, hole_style)
    feature_diameter = max(
        value for name, value in dimensions.items() if "diameter" in name
    )
    feature_radius = feature_diameter / 2.0
    minimum_center_margin = feature_radius + _MIN_LIGAMENT
    minimum_pitch = feature_diameter + _MIN_LIGAMENT
    minimum_panel_dimension = max(
        16.0,
        2.0 * minimum_center_margin + minimum_pitch,
    )

    width = _bounded(
        panel_width,
        minimum_panel_dimension,
        1000.0,
        max(120.0, minimum_panel_dimension),
    )
    height = _bounded(
        panel_height,
        minimum_panel_dimension,
        1000.0,
        max(80.0, minimum_panel_dimension),
    )

    minimum_thickness = 1.0
    if hole_style == "counterbore":
        minimum_thickness = dimensions["recess_depth"] + 0.6
    elif hole_style == "countersink":
        minimum_thickness = (
            dimensions["recess_diameter"] - dimensions["diameter"]
        ) / 2.0 + 0.6
    elif hole_style == "heat_set":
        minimum_thickness = max(1.5, feature_diameter * 0.4)
    thickness = _bounded(
        panel_thickness,
        minimum_thickness,
        30.0,
        max(3.0, minimum_thickness),
    )

    maximum_corner_radius = max(
        0.0,
        min(width, height) / 2.0 - 2.0 * minimum_center_margin,
    )
    radius = _bounded(corner_radius, 0.0, maximum_corner_radius, 4.0)
    rounded_center_margin = max(
        minimum_center_margin,
        radius + minimum_center_margin,
    )
    margin_x = _bounded(
        mounting_edge_margin,
        rounded_center_margin,
        width / 2.0 - minimum_pitch / 2.0,
        max(8.0, rounded_center_margin),
    )
    margin_y = _bounded(
        mounting_edge_margin,
        rounded_center_margin,
        height / 2.0 - minimum_pitch / 2.0,
        max(8.0, rounded_center_margin),
    )

    x_positions = _axis_positions(
        width,
        mounting_columns,
        margin_x,
        mounting_spacing_x,
        minimum_pitch,
    )
    y_positions = _axis_positions(
        height,
        mounting_rows,
        margin_y,
        mounting_spacing_y,
        minimum_pitch,
    )
    mounting_points = _perimeter_points(x_positions, y_positions)

    panel = cq.Workplane("XY").box(
        width,
        height,
        thickness,
        centered=(True, True, False),
    )
    if radius > _EPSILON:
        panel = panel.edges("|Z").fillet(radius)

    mounting_workplane = panel.faces(">Z").workplane().pushPoints(mounting_points)
    panel = cut_hole(
        mounting_workplane,
        screw_type=screw_type,
        hole_style=hole_style,
        depth=thickness + 2.0 * _EPSILON,
    )

    requested_opening_margin = _bounded(
        opening_edge_margin,
        _MIN_LIGAMENT,
        min(width, height) / 4.0,
        2.0,
    )
    half_opening_width = width / 2.0 - requested_opening_margin
    half_opening_height = height / 2.0 - requested_opening_margin
    if len(x_positions) > 1:
        half_opening_width = min(
            half_opening_width,
            max(abs(position) for position in x_positions)
            - feature_radius
            - _MIN_LIGAMENT,
        )
    if len(y_positions) > 1:
        half_opening_height = min(
            half_opening_height,
            max(abs(position) for position in y_positions)
            - feature_radius
            - _MIN_LIGAMENT,
        )
    half_opening_width = max(0.0, half_opening_width)
    half_opening_height = max(0.0, half_opening_height)

    rectangular_bounds: tuple[float, float, float, float] | None = None
    if (
        _as_bool(include_rectangular_opening)
        and half_opening_width >= 0.5
        and half_opening_height >= 0.5
    ):
        opening_width = _bounded(
            rectangular_opening_width,
            1.0,
            2.0 * half_opening_width,
            min(55.0, 2.0 * half_opening_width),
        )
        opening_height = _bounded(
            rectangular_opening_height,
            1.0,
            2.0 * half_opening_height,
            min(28.0, 2.0 * half_opening_height),
        )
        center_x = _bounded(
            rectangular_opening_center_x,
            -half_opening_width + opening_width / 2.0,
            half_opening_width - opening_width / 2.0,
            0.0,
        )
        center_y = _bounded(
            rectangular_opening_center_y,
            -half_opening_height + opening_height / 2.0,
            half_opening_height - opening_height / 2.0,
            0.0,
        )
        opening_radius = _bounded(
            rectangular_opening_corner_radius,
            0.0,
            max(0.0, min(opening_width, opening_height) / 2.0 - _EPSILON),
            2.0,
        )
        rectangular_cutter = cq.Workplane("XY").box(
            opening_width,
            opening_height,
            thickness + 2.0 * _EPSILON,
            centered=(True, True, False),
        )
        if opening_radius > _EPSILON:
            rectangular_cutter = rectangular_cutter.edges("|Z").fillet(
                opening_radius
            )
        rectangular_cutter = rectangular_cutter.translate(
            (center_x, center_y, -_EPSILON)
        )
        panel = panel.cut(rectangular_cutter)
        rectangular_bounds = (
            center_x - opening_width / 2.0,
            center_x + opening_width / 2.0,
            center_y - opening_height / 2.0,
            center_y + opening_height / 2.0,
        )

    maximum_circular_diameter = 2.0 * min(
        half_opening_width,
        half_opening_height,
    )
    circular_diameters = (
        _circular_diameters(
            circular_opening_diameters,
            maximum_circular_diameter,
        )
        if maximum_circular_diameter >= 1.0
        else []
    )
    requested_positions = _circular_positions(circular_opening_positions)
    resolved_circles = _resolve_circular_openings(
        circular_diameters,
        requested_positions,
        half_opening_width,
        half_opening_height,
        rectangular_bounds,
    )
    for center_x, center_y, circular_radius in resolved_circles:
        circular_cutter = (
            cq.Workplane("XY")
            .circle(circular_radius)
            .extrude(thickness + 2.0 * _EPSILON)
            .translate((center_x, center_y, -_EPSILON))
        )
        panel = panel.cut(circular_cutter)

    panel = panel.clean()
    return _tag_validator_faces(panel, width, height)


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point."""

    return build_panel_faceplate(**parameters)


__all__ = ["build", "build_panel_faceplate"]
