"""Parametric plate joining two independent rectangular bolt patterns.

The plate is intentionally forgiving at its public boundary.  Dimensions,
counts, spacings, offsets, and hardware names are normalized before any
CadQuery operation is attempted.  Pattern A is centred on the plate; pattern B
is centred on ``(pattern_offset_x, pattern_offset_y)`` after that offset is
clamped to the usable plate area.  The default two-by-two grids are ordinary
four-corner bolt patterns.

All screw holes are delegated to :mod:`.hardware`.  Validator-facing CadQuery
tags are attached to the final mounting face and outline and to the pending
point sets used to make the two hardware interfaces.
"""

from __future__ import annotations

from math import floor, hypot, isfinite, radians, tan
from typing import Final, Iterable

import cadquery as cq

from . import hardware


_DEFAULT_PLATE_WIDTH: Final = 80.0
_DEFAULT_PLATE_HEIGHT: Final = 60.0
_DEFAULT_PLATE_THICKNESS: Final = 4.0
_DEFAULT_CORNER_RADIUS: Final = 4.0
_DEFAULT_EDGE_MARGIN: Final = 2.0
_DEFAULT_MINIMUM_WEB: Final = 1.2
_MAX_PLATE_DIMENSION: Final = 1_000.0
_MAX_PLATE_THICKNESS: Final = 100.0
_MAX_EDGE_MARGIN: Final = 100.0
_MAX_PATTERN_COUNT: Final = 12
_MIN_PLATE_DIMENSION: Final = 8.0
_MIN_PLATE_THICKNESS: Final = 0.8
_MIN_EDGE_MARGIN: Final = 0.5
_MIN_WEB: Final = 0.2
_MIN_RETAINED_THROAT: Final = 0.4
_EPSILON: Final = 1.0e-6

Point = tuple[float, float]


def _finite(value: object, default: float) -> float:
    """Return a finite float without leaking conversion errors."""

    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if isfinite(result) else default


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(max(value, lower), upper)


def _positive(
    value: object,
    default: float,
    lower: float,
    upper: float,
) -> float:
    return _clamp(abs(_finite(value, default)), lower, upper)


def _count(value: object, default: int = 2) -> int:
    """Normalize a grid count while retaining a useful one-hole fallback."""

    numeric = _finite(value, float(default))
    return min(max(int(round(numeric)), 1), _MAX_PATTERN_COUNT)


def _hole_envelope_radius(screw_type: str, hole_style: str) -> float:
    """Return the largest top-face radius made by a hardware cutter."""

    dimensions = hardware.hole_dimensions(screw_type, hole_style)
    diameters = [dimensions["diameter"]]
    for key in ("entry_diameter", "recess_diameter"):
        if key in dimensions:
            diameters.append(dimensions[key])
    return max(diameters) / 2.0


def _minimum_hole_stock(screw_type: str, hole_style: str) -> float:
    """Return enough plate depth for the entry feature and a pilot throat.

    Through clearance and tap holes need only the printable plate minimum.
    Recessed styles retain a short section of their smaller pilot below the
    counterbore, countersink cone, or heat-set lead-in so a thin request cannot
    silently become one oversized through-hole.
    """

    dimensions = hardware.hole_dimensions(screw_type, hole_style)
    if hole_style == "counterbore":
        entry_depth = dimensions["recess_depth"]
    elif hole_style == "countersink":
        radial_delta = (
            dimensions["recess_diameter"] - dimensions["diameter"]
        ) / 2.0
        entry_depth = radial_delta / tan(radians(dimensions["angle"] / 2.0))
    elif hole_style == "heat_set":
        # Mirrors hardware.cut_hole's default tapered-entry depth.
        entry_depth = min(
            1.2,
            max(0.6, dimensions["diameter"] * 0.2),
        )
    else:
        return _MIN_PLATE_THICKNESS
    return max(
        _MIN_PLATE_THICKNESS,
        entry_depth + _MIN_RETAINED_THROAT,
    )


def _safe_half_extents(
    width: float,
    height: float,
    corner_radius: float,
    profile_radius: float,
    edge_margin: float,
) -> tuple[float, float]:
    """Return a conservative rectangle inside the eroded plate outline.

    Eroding a rounded rectangle by a circular hole envelope yields another
    rounded rectangle.  The central rectangle returned here lies wholly
    inside that shape, so every Cartesian grid corner is safe without relying
    on a fragile post-build edge query.
    """

    clearance = profile_radius + edge_margin
    outer_x = max(width / 2.0 - clearance, 0.0)
    outer_y = max(height / 2.0 - clearance, 0.0)
    inner_corner = max(corner_radius - clearance, 0.0)
    return (
        max(outer_x - inner_corner, 0.0),
        max(outer_y - inner_corner, 0.0),
    )


def _fit_axis(
    requested_count: object,
    requested_spacing: object,
    default_spacing: float,
    half_extent: float,
    minimum_pitch: float,
) -> tuple[tuple[float, ...], float]:
    """Fit one centred grid axis by reducing count, then clamping pitch."""

    count = _count(requested_count)
    if half_extent <= _EPSILON:
        return ((0.0,), 0.0)

    maximum_count = int(floor((2.0 * half_extent) / minimum_pitch)) + 1
    count = min(count, max(maximum_count, 1))
    if count <= 1:
        return ((0.0,), 0.0)

    maximum_spacing = (2.0 * half_extent) / (count - 1)
    spacing = abs(_finite(requested_spacing, default_spacing))
    spacing = _clamp(spacing, minimum_pitch, maximum_spacing)
    centre = (count - 1) / 2.0
    return (
        tuple((index - centre) * spacing for index in range(count)),
        spacing,
    )


def _grid_points(
    x_coordinates: Iterable[float],
    y_coordinates: Iterable[float],
    offset: Point = (0.0, 0.0),
) -> tuple[Point, ...]:
    return tuple(
        (x + offset[0], y + offset[1])
        for y in y_coordinates
        for x in x_coordinates
    )


def _unique(values: Iterable[float]) -> tuple[float, ...]:
    result: list[float] = []
    for value in values:
        if not any(abs(value - existing) <= _EPSILON for existing in result):
            result.append(value)
    return tuple(result)


def _offset_candidates(requested: float, limit: float) -> tuple[float, ...]:
    """Return deterministic offset samples, keeping the request first."""

    requested = _clamp(requested, -limit, limit)
    if limit <= _EPSILON:
        return (0.0,)
    samples = tuple(-limit + 2.0 * limit * index / 10.0 for index in range(11))
    return _unique((requested, 0.0, -limit, limit, *samples))


def _partial_overlap_score(
    pattern_a: Iterable[Point],
    pattern_b: Iterable[Point],
    minimum_distance: float,
) -> tuple[int, float]:
    """Score only destructive overlaps; coincident holes are shared."""

    collisions = 0
    overlap = 0.0
    for point_b in pattern_b:
        for point_a in pattern_a:
            distance = hypot(point_b[0] - point_a[0], point_b[1] - point_a[1])
            if 0.0 < distance < minimum_distance:
                collisions += 1
                overlap += minimum_distance - distance
    return collisions, overlap


def _place_pattern_b(
    pattern_a: tuple[Point, ...],
    local_pattern_b: tuple[Point, ...],
    requested_offset: Point,
    offset_limits: Point,
    minimum_distance: float,
) -> tuple[Point, ...]:
    """Clamp and, when useful, shift pattern B away from partial overlaps."""

    requested_x = _clamp(requested_offset[0], -offset_limits[0], offset_limits[0])
    requested_y = _clamp(requested_offset[1], -offset_limits[1], offset_limits[1])
    best_points = tuple(
        (point[0] + requested_x, point[1] + requested_y)
        for point in local_pattern_b
    )
    best_key: tuple[int, float, float] | None = None

    for offset_x in _offset_candidates(requested_x, offset_limits[0]):
        for offset_y in _offset_candidates(requested_y, offset_limits[1]):
            points = tuple(
                (point[0] + offset_x, point[1] + offset_y)
                for point in local_pattern_b
            )
            collisions, overlap = _partial_overlap_score(
                pattern_a, points, minimum_distance
            )
            request_error = hypot(offset_x - requested_x, offset_y - requested_y)
            key = (collisions, overlap, request_error)
            if best_key is None or key < best_key:
                best_key = key
                best_points = points
    return best_points


def _has_partial_overlap(
    point: Point,
    pattern_a: Iterable[Point],
    minimum_distance: float,
) -> bool:
    return any(
        0.0
        < hypot(point[0] - other[0], point[1] - other[1])
        < minimum_distance
        for other in pattern_a
    )


def _resolve_pattern_interactions(
    pattern_a: tuple[Point, ...],
    pattern_b: tuple[Point, ...],
    safe_half_extents: Point,
    minimum_distance: float,
) -> tuple[tuple[Point, ...], tuple[Point, ...]]:
    """Return A/B point sets with no destructive cross-pattern overlaps.

    Usually the offset search keeps the complete rectangular grid.  If an
    extremely crowded plate still has conflicts, unaffected B interfaces are
    retained.  When every B point conflicts, an already-safe coincident A
    interface is preferred, followed by a deterministic single-point search.

    If no separate or neighbor-safe shared location exists, both patterns are
    normalized around the shared A point that preserves the most independent A
    interfaces.  Conflicting A neighbors are removed *before* either cutter is
    built, so the combined shared interface cannot silently consume them.
    Coincidence deliberately represents one physical hole shared by both
    patterns.
    """

    retained = tuple(
        point
        for point in pattern_b
        if not _has_partial_overlap(point, pattern_a, minimum_distance)
    )
    if retained:
        return pattern_a, retained

    safe_x, safe_y = safe_half_extents
    shared_candidates = tuple(
        point
        for point in pattern_a
        if abs(point[0]) <= safe_x + _EPSILON
        and abs(point[1]) <= safe_y + _EPSILON
    )
    neighbor_safe_shared = tuple(
        point
        for point in shared_candidates
        if not _has_partial_overlap(point, pattern_a, minimum_distance)
    )
    if neighbor_safe_shared:
        shared_point = min(
            neighbor_safe_shared,
            key=lambda point: (hypot(point[0], point[1]), point[0], point[1]),
        )
        return pattern_a, (shared_point,)

    for y_index in range(11):
        y_position = -safe_y + 2.0 * safe_y * y_index / 10.0
        for x_index in range(11):
            x_position = -safe_x + 2.0 * safe_x * x_index / 10.0
            candidate = (x_position, y_position)
            if not _has_partial_overlap(
                candidate, pattern_a, minimum_distance
            ):
                return pattern_a, (candidate,)

    def shared_key(point: Point) -> tuple[int, float, float, float]:
        conflicts = sum(
            0.0
            < hypot(point[0] - other[0], point[1] - other[1])
            < minimum_distance
            for other in pattern_a
        )
        return (conflicts, hypot(point[0], point[1]), point[0], point[1])

    if shared_candidates:
        shared_point = min(shared_candidates, key=shared_key)
        resolved_a = tuple(
            point
            for point in pattern_a
            if not _has_partial_overlap(
                point,
                (shared_point,),
                minimum_distance,
            )
        )
        return resolved_a, (shared_point,)

    # The plate minimums normally keep at least one A point inside B's safe
    # rectangle.  This defensive fallback still preserves one interface for
    # each pattern without emitting any non-coincident pair.
    return ((0.0, 0.0),), ((0.0, 0.0),)


def _opening_radius(
    requested_diameter: object,
    width: float,
    height: float,
    edge_margin: float,
    minimum_web: float,
    pattern_a: Iterable[Point],
    radius_a: float,
    pattern_b: Iterable[Point],
    radius_b: float,
) -> float:
    """Shrink a centred opening before it can meet an edge or screw hole."""

    requested_radius = max(_finite(requested_diameter, 0.0), 0.0) / 2.0
    if requested_radius <= _EPSILON:
        return 0.0

    maximum = max(min(width, height) / 2.0 - edge_margin, 0.0)
    for point in pattern_a:
        maximum = min(
            maximum,
            hypot(point[0], point[1]) - radius_a - minimum_web,
        )
    for point in pattern_b:
        maximum = min(
            maximum,
            hypot(point[0], point[1]) - radius_b - minimum_web,
        )
    return min(requested_radius, max(maximum, 0.0))


def _cut_pattern(
    plate: cq.Workplane,
    points: tuple[Point, ...],
    screw_type: str,
    hole_style: str,
    tag_name: str,
) -> cq.Workplane:
    """Tag a hardware interface and cut it through the canonical helper."""

    pending = (
        plate.faces(">Z")
        .workplane()
        .pushPoints(list(points))
        .tag(tag_name)
    )
    return hardware.cut_hole(
        pending,
        screw_type=screw_type,
        hole_style=hole_style,
        depth=None,
    )


def build_universal_adapter_plate(
    plate_width: float = _DEFAULT_PLATE_WIDTH,
    plate_height: float = _DEFAULT_PLATE_HEIGHT,
    plate_thickness: float = _DEFAULT_PLATE_THICKNESS,
    corner_radius: float = _DEFAULT_CORNER_RADIUS,
    pattern_a_spacing_x: float = 50.0,
    pattern_a_spacing_y: float = 40.0,
    pattern_a_count_x: int = 2,
    pattern_a_count_y: int = 2,
    screw_type_a: str = "M3",
    hole_style_a: str = "clearance",
    pattern_b_spacing_x: float = 30.0,
    pattern_b_spacing_y: float = 20.0,
    pattern_b_count_x: int = 2,
    pattern_b_count_y: int = 2,
    screw_type_b: str = "M3",
    hole_style_b: str = "clearance",
    pattern_offset_x: float = 0.0,
    pattern_offset_y: float = 0.0,
    center_opening_diameter: float = 0.0,
    edge_margin: float = _DEFAULT_EDGE_MARGIN,
    minimum_web: float = _DEFAULT_MINIMUM_WEB,
) -> cq.Workplane:
    """Build a rounded plate joining rectangular hardware patterns A and B.

    ``screw_type_a``/``hole_style_a`` and
    ``screw_type_b``/``hole_style_b`` are the standardized hardware
    nomenclature.  Invalid values normalize through :mod:`.hardware`; hole
    cutters are also produced there.  Counts may reduce and spacings, pattern
    B's relative offset, and the optional centred opening may clamp when the
    requested combination would breach an edge or leave overlapping cutters.
    """

    normalized_screw_a = hardware.normalize_screw_type(screw_type_a)
    normalized_style_a = hardware.normalize_hole_style(hole_style_a)
    normalized_screw_b = hardware.normalize_screw_type(screw_type_b)
    normalized_style_b = hardware.normalize_hole_style(hole_style_b)
    radius_a = _hole_envelope_radius(normalized_screw_a, normalized_style_a)
    radius_b = _hole_envelope_radius(normalized_screw_b, normalized_style_b)

    resolved_edge = _positive(
        edge_margin,
        _DEFAULT_EDGE_MARGIN,
        _MIN_EDGE_MARGIN,
        _MAX_EDGE_MARGIN,
    )
    resolved_web = _positive(
        minimum_web,
        _DEFAULT_MINIMUM_WEB,
        _MIN_WEB,
        _MAX_EDGE_MARGIN,
    )
    # Besides fitting the largest entry profile, this minimum leaves enough
    # width for one A and one B interface to be separated if they cannot share.
    minimum_width = max(
        _MIN_PLATE_DIMENSION,
        2.0 * (radius_a + 2.0 * radius_b + resolved_edge + resolved_web),
    )
    minimum_height = max(
        _MIN_PLATE_DIMENSION,
        2.0 * (max(radius_a, radius_b) + resolved_edge + resolved_web),
    )
    width = _positive(
        plate_width,
        _DEFAULT_PLATE_WIDTH,
        minimum_width,
        _MAX_PLATE_DIMENSION,
    )
    height = _positive(
        plate_height,
        _DEFAULT_PLATE_HEIGHT,
        minimum_height,
        _MAX_PLATE_DIMENSION,
    )
    minimum_thickness = max(
        _MIN_PLATE_THICKNESS,
        _minimum_hole_stock(normalized_screw_a, normalized_style_a),
        _minimum_hole_stock(normalized_screw_b, normalized_style_b),
    )
    thickness = _positive(
        plate_thickness,
        _DEFAULT_PLATE_THICKNESS,
        minimum_thickness,
        _MAX_PLATE_THICKNESS,
    )
    maximum_corner = max(min(width, height) / 2.0 - _EPSILON, 0.0)
    resolved_corner = _clamp(
        abs(_finite(corner_radius, _DEFAULT_CORNER_RADIUS)),
        0.0,
        maximum_corner,
    )

    safe_a_x, safe_a_y = _safe_half_extents(
        width,
        height,
        resolved_corner,
        radius_a,
        resolved_edge,
    )
    safe_b_x, safe_b_y = _safe_half_extents(
        width,
        height,
        resolved_corner,
        radius_b,
        resolved_edge,
    )
    pitch_a = 2.0 * radius_a + resolved_web
    pitch_b = 2.0 * radius_b + resolved_web
    axis_a_x, _ = _fit_axis(
        pattern_a_count_x,
        pattern_a_spacing_x,
        50.0,
        safe_a_x,
        pitch_a,
    )
    axis_a_y, _ = _fit_axis(
        pattern_a_count_y,
        pattern_a_spacing_y,
        40.0,
        safe_a_y,
        pitch_a,
    )
    axis_b_x, _ = _fit_axis(
        pattern_b_count_x,
        pattern_b_spacing_x,
        30.0,
        safe_b_x,
        pitch_b,
    )
    axis_b_y, _ = _fit_axis(
        pattern_b_count_y,
        pattern_b_spacing_y,
        20.0,
        safe_b_y,
        pitch_b,
    )
    pattern_a = _grid_points(axis_a_x, axis_a_y)
    local_pattern_b = _grid_points(axis_b_x, axis_b_y)
    b_half_span_x = max((abs(point[0]) for point in local_pattern_b), default=0.0)
    b_half_span_y = max((abs(point[1]) for point in local_pattern_b), default=0.0)
    offset_limits = (
        max(safe_b_x - b_half_span_x, 0.0),
        max(safe_b_y - b_half_span_y, 0.0),
    )
    requested_offset = (
        _finite(pattern_offset_x, 0.0),
        _finite(pattern_offset_y, 0.0),
    )
    pattern_b = _place_pattern_b(
        pattern_a,
        local_pattern_b,
        requested_offset,
        offset_limits,
        radius_a + radius_b + resolved_web,
    )
    pattern_a, pattern_b = _resolve_pattern_interactions(
        pattern_a,
        pattern_b,
        (safe_b_x, safe_b_y),
        radius_a + radius_b + resolved_web,
    )

    plate = cq.Workplane("XY").rect(width, height).extrude(thickness)
    if resolved_corner > _EPSILON:
        plate = plate.edges("|Z").fillet(resolved_corner)

    plate = _cut_pattern(
        plate,
        pattern_a,
        normalized_screw_a,
        normalized_style_a,
        "pattern_a_interfaces",
    )
    plate = _cut_pattern(
        plate,
        pattern_b,
        normalized_screw_b,
        normalized_style_b,
        "pattern_b_interfaces",
    )

    opening_radius = _opening_radius(
        center_opening_diameter,
        width,
        height,
        resolved_edge,
        resolved_web,
        pattern_a,
        radius_a,
        pattern_b,
        radius_b,
    )
    if opening_radius > _EPSILON:
        plate = (
            plate.faces(">Z")
            .workplane()
            .circle(opening_radius)
            .cutThruAll()
        )

    # Final validator classifications.  The point-set tags above remain in the
    # shared CadQuery context through the booleans; these two tags deliberately
    # reference final topology.
    plate = plate.clean()
    plate = plate.faces(">Z").tag("mounting_face").end()
    return plate.tag("adapter_outline")


def build(**parameters: object) -> cq.Workplane:
    """Recipe-library entry point forwarding to the descriptive builder."""

    return build_universal_adapter_plate(**parameters)


__all__ = ["build", "build_universal_adapter_plate"]
