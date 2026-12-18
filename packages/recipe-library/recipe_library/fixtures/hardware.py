"""Canonical M2--M5 dimensions and CadQuery hole-cutting helpers.

Recipes should expose the canonical parameter names ``screw_type`` and
``hole_style`` and delegate their hole geometry to this module.  All dimensions
are millimetres.  The pending-workplane helpers retain forgiving normalization
for generated Track 9 recipes; the position-aware helpers provide strict
validation for Track 8 adapters and fail with custom exceptions.

Strict position-aware cutters operate on exactly one solid, enter through the
global top XY face, and cut toward negative Z.  Use :func:`cut_hole` for local
or rotated CadQuery workplanes.  Every ``diameter_offset`` is diametral (not
radial) process compensation.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import atan, cos, degrees, isclose, isfinite, radians, sin, sqrt, tan
from numbers import Real
from typing import Final

import cadquery as cq


DEFAULT_SCREW_TYPE: Final = "M3"
DEFAULT_HOLE_STYLE: Final = "clearance"
HOLE_STYLES: Final[tuple[str, ...]] = (
    "clearance",
    "tapped",
    "heat_set",
    "counterbore",
    "countersink",
)
STRICT_HOLE_STYLES: Final[tuple[str, ...]] = (
    *HOLE_STYLES,
    "slot",
    "nut_trap",
    "washer_recess",
)

# A small lead-in lets an insert self-centre without changing its exact pilot
# diameter.  It is used only at the entry face of ``heat_set`` holes.
HEAT_SET_ENTRY_ALLOWANCE: Final = 0.4
MIN_CUTTER_DEPTH: Final = 0.01
MAX_CUTTER_DEPTH: Final = 10_000.0
_UNSET: Final = object()


class HardwareValidationError(ValueError):
    """Base class for invalid hardware dimensions or cutter arguments."""


class UnsupportedFastenerSizeError(HardwareValidationError):
    """Raised when a strict lookup requests an unsupported fastener size."""


class UnsupportedClearanceFitError(HardwareValidationError):
    """Raised when a strict cutter requests an unsupported clearance fit."""


class UnsupportedHoleStyleError(HardwareValidationError):
    """Raised when the position-aware dispatcher receives an unknown style."""


class HolePositionError(HardwareValidationError):
    """Raised when a requested cutter is not fully contained by the stock."""


@dataclass(frozen=True, slots=True)
class FastenerSpec:
    """Track 9 compatibility dimensions for one metric screw type."""

    screw_type: str
    nominal_diameter: float
    clearance_diameter: float
    tapped_diameter: float
    heat_set_diameter: float
    counterbore_diameter: float
    counterbore_depth: float
    countersink_diameter: float
    countersink_angle: float = 90.0

    @property
    def heat_set_pilot_diameter(self) -> float:
        """Compatibility name for the cylindrical insert pilot."""

        return self.heat_set_diameter

    @property
    def heat_set_mouth_diameter(self) -> float:
        """Diameter at the wide end of the tapered insert lead-in."""

        return self.heat_set_diameter + HEAT_SET_ENTRY_ALLOWANCE


@dataclass(frozen=True, slots=True)
class FastenerDimensions:
    """Strict compatibility view of the canonical Track 9 fastener data.

    All linear values are millimetres and the countersink angle is included
    degrees.  Nut and washer fields extend the Track 9 hole contract without
    changing its clearance, tap, insert, counterbore, or countersink values.
    """

    nominal_diameter: float
    thread_pitch: float
    tapped_diameter: float
    clearance_close: float
    clearance_normal: float
    clearance_free: float
    socket_head_diameter: float
    socket_head_height: float
    counterbore_diameter: float
    counterbore_depth: float
    countersink_diameter: float
    countersink_angle: float
    heat_set_pilot_diameter: float
    heat_set_mouth_diameter: float
    heat_set_depth: float
    nut_width_across_flats: float
    nut_thickness: float
    washer_inner_diameter: float
    washer_outer_diameter: float
    washer_thickness: float

    def clearance_diameter(self, fit: str = "normal") -> float:
        """Return a close, normal, or free fit clearance diameter."""

        return {
            "close": self.clearance_close,
            "normal": self.clearance_normal,
            "free": self.clearance_free,
        }[_normalize_fit(fit)]


# This table intentionally mirrors Track 9 verbatim.  Its normal-clearance
# diameters follow ISO 273; the insert and recess values remain the library's
# manufacturing contract rather than additional ISO dimensions.
FASTENER_SPECS: Final[dict[str, FastenerSpec]] = {
    "M2": FastenerSpec(
        screw_type="M2",
        nominal_diameter=2.0,
        clearance_diameter=2.4,
        tapped_diameter=1.6,
        heat_set_diameter=3.2,
        counterbore_diameter=4.4,
        counterbore_depth=2.0,
        countersink_diameter=4.4,
    ),
    "M2.5": FastenerSpec(
        screw_type="M2.5",
        nominal_diameter=2.5,
        clearance_diameter=2.9,
        tapped_diameter=2.05,
        heat_set_diameter=3.6,
        counterbore_diameter=5.0,
        counterbore_depth=2.5,
        countersink_diameter=5.0,
    ),
    "M3": FastenerSpec(
        screw_type="M3",
        nominal_diameter=3.0,
        clearance_diameter=3.4,
        tapped_diameter=2.5,
        heat_set_diameter=4.6,
        counterbore_diameter=6.0,
        counterbore_depth=3.0,
        countersink_diameter=6.0,
    ),
    "M4": FastenerSpec(
        screw_type="M4",
        nominal_diameter=4.0,
        clearance_diameter=4.5,
        tapped_diameter=3.3,
        heat_set_diameter=6.3,
        counterbore_diameter=8.0,
        counterbore_depth=4.0,
        countersink_diameter=8.0,
    ),
    "M5": FastenerSpec(
        screw_type="M5",
        nominal_diameter=5.0,
        clearance_diameter=5.5,
        tapped_diameter=4.2,
        heat_set_diameter=7.9,
        counterbore_diameter=10.0,
        counterbore_depth=5.0,
        countersink_diameter=10.0,
    ),
}


# Clearance diameters are ISO 273 fine/medium/coarse series. Socket-head maximum
# diameters and nominal heights are ISO 4762 (dimensionally equivalent DIN 912).
# Counterbore, countersink, and heat-set values are Track 9 process defaults.
FASTENER_DIMENSIONS: Final[dict[str, FastenerDimensions]] = {
    "M2": FastenerDimensions(
        2.0,
        0.4,
        1.6,
        2.2,
        2.4,
        2.6,
        3.8,
        2.0,
        4.4,
        2.0,
        4.4,
        90.0,
        3.2,
        3.6,
        4.0,
        4.0,
        1.6,
        2.2,
        5.0,
        0.3,
    ),
    "M2.5": FastenerDimensions(
        2.5,
        0.45,
        2.05,
        2.7,
        2.9,
        3.1,
        4.5,
        2.5,
        5.0,
        2.5,
        5.0,
        90.0,
        3.6,
        4.0,
        5.7,
        5.0,
        2.0,
        2.7,
        6.0,
        0.5,
    ),
    "M3": FastenerDimensions(
        3.0,
        0.5,
        2.5,
        3.2,
        3.4,
        3.6,
        5.5,
        3.0,
        6.0,
        3.0,
        6.0,
        90.0,
        4.6,
        5.0,
        5.7,
        5.5,
        2.4,
        3.2,
        7.0,
        0.5,
    ),
    "M4": FastenerDimensions(
        4.0,
        0.7,
        3.3,
        4.3,
        4.5,
        4.8,
        7.0,
        4.0,
        8.0,
        4.0,
        8.0,
        90.0,
        6.3,
        6.7,
        8.1,
        7.0,
        3.2,
        4.3,
        9.0,
        0.8,
    ),
    "M5": FastenerDimensions(
        5.0,
        0.8,
        4.2,
        5.3,
        5.5,
        5.8,
        8.5,
        5.0,
        10.0,
        5.0,
        10.0,
        90.0,
        7.9,
        8.3,
        9.5,
        8.0,
        4.7,
        5.3,
        10.0,
        1.0,
    ),
}

_SUPPORTED_SIZES: Final[tuple[tuple[float, str], ...]] = tuple(
    (spec.nominal_diameter, screw_type)
    for screw_type, spec in FASTENER_SPECS.items()
)
_HOLE_STYLE_ALIASES: Final[dict[str, str]] = {
    "clearance": "clearance",
    "clear": "clearance",
    "through": "clearance",
    "through_hole": "clearance",
    "tapped": "tapped",
    "tap": "tapped",
    "threaded": "tapped",
    "heat_set": "heat_set",
    "heatset": "heat_set",
    "insert": "heat_set",
    "heat_set_insert": "heat_set",
    "counterbore": "counterbore",
    "counter_bore": "counterbore",
    "cbore": "counterbore",
    "countersink": "countersink",
    "counter_sink": "countersink",
    "csk": "countersink",
}
_STRICT_HOLE_STYLE_ALIASES: Final[dict[str, str]] = {
    **_HOLE_STYLE_ALIASES,
    "slot": "slot",
    "slotted": "slot",
    "slotted_hole": "slot",
    "nut": "nut_trap",
    "nut_trap": "nut_trap",
    "washer": "washer_recess",
    "washer_recess": "washer_recess",
}
_FIT_ALIASES: Final[dict[str, str]] = {
    "close": "close",
    "tight": "close",
    "normal": "normal",
    "standard": "normal",
    "free": "free",
    "loose": "free",
}


def _normalize_fit(fit: object) -> str:
    if not isinstance(fit, str):
        raise UnsupportedClearanceFitError(
            f"clearance fit must be a string, got {type(fit).__name__}"
        )
    normalized = fit.strip().lower()
    try:
        return _FIT_ALIASES[normalized]
    except KeyError as exc:
        raise UnsupportedClearanceFitError(
            f"unsupported clearance fit {fit!r}; expected close, normal, or free"
        ) from exc


def normalize_screw_type(screw_type: object = DEFAULT_SCREW_TYPE) -> str:
    """Return a supported canonical screw type, clamped to M2--M5.

    Canonical strings are returned unchanged.  Numeric inputs and common forms
    such as ``"m3"``, ``"3mm"``, and ``"M3x0.5"`` are snapped to the nearest
    supported size after clamping.  Unparseable values fall back to M3 rather
    than leaking ``ValueError`` into generated recipes.
    """

    if screw_type is None or isinstance(screw_type, bool):
        return DEFAULT_SCREW_TYPE

    raw = str(screw_type).strip().upper().replace(" ", "")
    if raw in FASTENER_SPECS:
        return raw

    if raw.startswith("METRIC"):
        raw = raw[len("METRIC") :]
    if raw.startswith("M"):
        raw = raw[1:]
    if "X" in raw:
        raw = raw.split("X", maxsplit=1)[0]
    if raw.endswith("MM"):
        raw = raw[:-2]

    try:
        numeric_size = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SCREW_TYPE
    if not isfinite(numeric_size):
        return DEFAULT_SCREW_TYPE

    minimum = _SUPPORTED_SIZES[0][0]
    maximum = _SUPPORTED_SIZES[-1][0]
    clamped = min(max(numeric_size, minimum), maximum)
    # Tuple ordering intentionally resolves exact midpoints toward the smaller
    # screw, which avoids silently removing excess material.
    return min(_SUPPORTED_SIZES, key=lambda item: (abs(item[0] - clamped), item[0]))[1]


def normalize_hole_style(hole_style: object = DEFAULT_HOLE_STYLE) -> str:
    """Return one of :data:`HOLE_STYLES`, defaulting safely to clearance."""

    if not isinstance(hole_style, str):
        return DEFAULT_HOLE_STYLE
    normalized = hole_style.strip().lower().replace("-", "_").replace(" ", "_")
    return _HOLE_STYLE_ALIASES.get(normalized, DEFAULT_HOLE_STYLE)


def get_fastener_spec(screw_type: object = DEFAULT_SCREW_TYPE) -> FastenerSpec:
    """Return the immutable dimensions for a normalized ``screw_type``."""

    return FASTENER_SPECS[normalize_screw_type(screw_type)]


def get_fastener_dimensions(size: str) -> FastenerDimensions:
    """Return dimensions for an exact M2--M5 size after case normalization.

    Unlike :func:`get_fastener_spec`, this adapter-facing lookup never clamps
    or silently falls back: malformed and unsupported sizes raise a custom
    validation error.
    """

    if not isinstance(size, str):
        raise UnsupportedFastenerSizeError(
            f"fastener size must be a string, got {type(size).__name__}"
        )
    normalized = size.strip().upper()
    try:
        return FASTENER_DIMENSIONS[normalized]
    except KeyError as exc:
        supported = ", ".join(FASTENER_DIMENSIONS)
        raise UnsupportedFastenerSizeError(
            f"unsupported fastener size {size!r}; expected one of: {supported}"
        ) from exc


def hole_dimensions(
    screw_type: object = DEFAULT_SCREW_TYPE,
    hole_style: object = DEFAULT_HOLE_STYLE,
) -> dict[str, float]:
    """Return the dimensions used by a canonical hole style."""

    spec = get_fastener_spec(screw_type)
    style = normalize_hole_style(hole_style)
    diameter = {
        "clearance": spec.clearance_diameter,
        "tapped": spec.tapped_diameter,
        "heat_set": spec.heat_set_diameter,
        "counterbore": spec.clearance_diameter,
        "countersink": spec.clearance_diameter,
    }[style]
    dimensions = {"diameter": diameter}
    if style == "heat_set":
        dimensions["entry_diameter"] = spec.heat_set_mouth_diameter
    elif style == "counterbore":
        dimensions["recess_diameter"] = spec.counterbore_diameter
        dimensions["recess_depth"] = spec.counterbore_depth
    elif style == "countersink":
        dimensions["recess_diameter"] = spec.countersink_diameter
        dimensions["angle"] = spec.countersink_angle
    return dimensions


def _normalized_depth(value: object, default: float) -> float:
    """Coerce a finite feature depth and clamp it to safe modelling limits."""

    try:
        depth = float(value)
    except (TypeError, ValueError):
        depth = default
    if not isfinite(depth):
        depth = default
    return min(max(depth, MIN_CUTTER_DEPTH), MAX_CUTTER_DEPTH)


def _heat_set_taper_depth(
    spec: FastenerSpec,
    depth: float,
    entry_taper_depth: object | None,
) -> float:
    default = min(1.2, max(0.6, spec.heat_set_diameter * 0.2))
    return min(_normalized_depth(entry_taper_depth, default), depth)


def _heat_set_taper_angle(spec: FastenerSpec, taper_depth: float) -> float:
    radius_change = HEAT_SET_ENTRY_ALLOWANCE / 2.0
    return degrees(2.0 * atan(radius_change / taper_depth))


def make_hole_cutter(
    screw_type: object = DEFAULT_SCREW_TYPE,
    hole_style: object = DEFAULT_HOLE_STYLE,
    depth: object = 10.0,
    entry_taper_depth: object | None = None,
) -> cq.Workplane:
    """Build a reusable cutter extending along +Z from the XY plane.

    The wide recess or tapered entry starts at ``z=0``.  Use this helper for
    boolean workflows; use :func:`cut_hole` when a recipe already has pending
    points on a selected CadQuery workplane.
    """

    spec = get_fastener_spec(screw_type)
    style = normalize_hole_style(hole_style)
    cutter_depth = _normalized_depth(depth, 10.0)
    dimensions = hole_dimensions(spec.screw_type, style)
    body_diameter = dimensions["diameter"]
    body = cq.Workplane("XY").circle(body_diameter / 2.0).extrude(cutter_depth)

    if style in {"clearance", "tapped"}:
        return body

    if style == "heat_set":
        taper_depth = _heat_set_taper_depth(spec, cutter_depth, entry_taper_depth)
        entry = (
            cq.Workplane("XY")
            .circle(spec.heat_set_mouth_diameter / 2.0)
            .workplane(offset=taper_depth)
            .circle(spec.heat_set_diameter / 2.0)
            .loft(combine=True)
        )
        return body.union(entry)

    if style == "counterbore":
        recess_depth = min(spec.counterbore_depth, cutter_depth)
        recess = (
            cq.Workplane("XY")
            .circle(spec.counterbore_diameter / 2.0)
            .extrude(recess_depth)
        )
        return body.union(recess)

    countersink_depth = (
        (spec.countersink_diameter - spec.clearance_diameter)
        / 2.0
        / tan(radians(spec.countersink_angle / 2.0))
    )
    countersink_depth = min(countersink_depth, cutter_depth)
    recess = (
        cq.Workplane("XY")
        .circle(spec.countersink_diameter / 2.0)
        .workplane(offset=countersink_depth)
        .circle(spec.clearance_diameter / 2.0)
        .loft(combine=True)
    )
    return body.union(recess)


def cut_hole(
    part: cq.Workplane,
    screw_type: object = DEFAULT_SCREW_TYPE,
    hole_style: object = DEFAULT_HOLE_STYLE,
    depth: object | None = None,
    entry_taper_depth: object | None = None,
) -> cq.Workplane:
    """Cut a standardized hole at every pending point on ``part``.

    This delegates to CadQuery's hole operations, so the current workplane and
    all points created by ``pushPoints`` are preserved.  It therefore works the
    same way on horizontal and vertical faces.  ``depth=None`` means through.
    """

    spec = get_fastener_spec(screw_type)
    style = normalize_hole_style(hole_style)
    cut_depth = None if depth is None else _normalized_depth(depth, 10.0)

    if style == "clearance":
        return part.hole(spec.clearance_diameter, depth=cut_depth)
    if style == "tapped":
        return part.hole(spec.tapped_diameter, depth=cut_depth)
    if style == "heat_set":
        resolved_depth = (
            _normalized_depth(depth, 10.0) if cut_depth is None else cut_depth
        )
        taper_depth = _heat_set_taper_depth(
            spec, resolved_depth, entry_taper_depth
        )
        return part.cskHole(
            spec.heat_set_diameter,
            spec.heat_set_mouth_diameter,
            _heat_set_taper_angle(spec, taper_depth),
            depth=cut_depth,
        )
    if style == "counterbore":
        return part.cboreHole(
            spec.clearance_diameter,
            spec.counterbore_diameter,
            spec.counterbore_depth,
            depth=cut_depth,
        )
    return part.cskHole(
        spec.clearance_diameter,
        spec.countersink_diameter,
        spec.countersink_angle,
        depth=cut_depth,
    )


def _finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise HardwareValidationError(f"{name} must be a finite number")
    result = float(value)
    if not isfinite(result):
        raise HardwareValidationError(f"{name} must be a finite number")
    return result


def _positive_number(value: object, name: str) -> float:
    result = _finite_number(value, name)
    if result < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            f"{name} must be at least {MIN_CUTTER_DEPTH:g} mm"
        )
    return result


def _modeling_dimension(value: float, name: str) -> float:
    if value < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            f"{name} must be at least {MIN_CUTTER_DEPTH:g} mm after compensation"
        )
    return value


def _position_xy(position: object) -> tuple[float, float]:
    if isinstance(position, (str, bytes)):
        raise HolePositionError("position must be a finite (x, y) pair")
    try:
        coordinates = tuple(position)  # type: ignore[arg-type]
    except TypeError as exc:
        raise HolePositionError("position must be a finite (x, y) pair") from exc
    if len(coordinates) != 2:
        raise HolePositionError("position must contain exactly two coordinates")
    try:
        return (
            _finite_number(coordinates[0], "position x"),
            _finite_number(coordinates[1], "position y"),
        )
    except HardwareValidationError as exc:
        raise HolePositionError(str(exc)) from exc


def _single_solid(shape: object) -> tuple[cq.Workplane, cq.Shape]:
    if not isinstance(shape, cq.Workplane):
        raise HardwareValidationError("shape must be a CadQuery Workplane")
    solids = shape.solids().vals()
    if len(solids) != 1:
        raise HardwareValidationError(
            f"shape must contain exactly one solid, found {len(solids)}"
        )
    return shape, solids[0]


def _resolved_depth(depth: object, stock_depth: float) -> float:
    if depth is None:
        return _modeling_dimension(stock_depth, "stock depth")
    result = _positive_number(depth, "depth")
    if result > stock_depth + 1e-9:
        raise HardwareValidationError(
            f"depth {result:g} exceeds stock depth {stock_depth:g}"
        )
    return min(result, stock_depth)


def _cylinder(
    position: tuple[float, float], diameter: float, depth: float, z_top: float
) -> cq.Solid:
    return cq.Solid.makeCylinder(
        diameter / 2.0,
        depth,
        cq.Vector(position[0], position[1], z_top),
        cq.Vector(0.0, 0.0, -1.0),
    )


def _frustum(
    position: tuple[float, float],
    bottom_diameter: float,
    top_diameter: float,
    depth: float,
    z_top: float,
) -> cq.Solid:
    return cq.Solid.makeCone(
        bottom_diameter / 2.0,
        top_diameter / 2.0,
        depth,
        cq.Vector(position[0], position[1], z_top - depth),
        cq.Vector(0.0, 0.0, 1.0),
    )


def _require_planar_margin(
    position: tuple[float, float], radius: float, bounds: cq.BoundBox
) -> None:
    x_position, y_position = position
    tolerance = 1e-9
    if (
        x_position - radius < bounds.xmin - tolerance
        or x_position + radius > bounds.xmax + tolerance
        or y_position - radius < bounds.ymin - tolerance
        or y_position + radius > bounds.ymax + tolerance
    ):
        raise HolePositionError(
            "hole entry profile extends outside the stock XY bounding box"
        )


def _require_cutter_bounds(cutter: cq.Shape, bounds: cq.BoundBox) -> None:
    cutter_bounds = cutter.BoundingBox()
    tolerance = 1e-9
    if (
        cutter_bounds.xmin < bounds.xmin - tolerance
        or cutter_bounds.xmax > bounds.xmax + tolerance
        or cutter_bounds.ymin < bounds.ymin - tolerance
        or cutter_bounds.ymax > bounds.ymax + tolerance
    ):
        raise HolePositionError("hole cutter extends outside the stock XY bounds")


def _cut_fully_contained(
    workplane: cq.Workplane,
    stock: cq.Shape,
    cutter: cq.Shape,
    *,
    description: str,
) -> cq.Workplane:
    cutter_volume = cutter.Volume()
    contained_volume = stock.intersect(cutter).Volume()
    if not isclose(contained_volume, cutter_volume, rel_tol=1e-7, abs_tol=1e-7):
        raise HolePositionError(
            f"{description} cutter is not fully contained by the stock"
        )

    result = stock.cut(cutter)
    removed_volume = stock.Volume() - result.Volume()
    if not isclose(removed_volume, cutter_volume, rel_tol=1e-7, abs_tol=1e-7):
        raise HolePositionError(
            f"{description} did not remove its full expected volume"
        )
    if not result.isValid():
        raise HardwareValidationError(
            f"{description} produced an invalid CadQuery solid"
        )
    return workplane.newObject([result])


def clearance_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    fit: str = "normal",
    *,
    depth: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a strict top-down cylindrical clearance hole from a single solid.

    This is the original adapter-facing API.  ``position`` is a world-space
    ``(x, y)`` pair, and the cutter starts at the stock's highest Z coordinate.
    New generated recipes should prefer :func:`cut_hole` for normalized inputs
    and current-workplane support.
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    diameter = _modeling_dimension(
        dimensions.clearance_diameter(fit)
        + _finite_number(diameter_offset, "diameter_offset"),
        "clearance diameter",
    )

    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    _require_planar_margin(resolved_position, diameter / 2.0, bounds)
    cutter = _cylinder(resolved_position, diameter, resolved_depth, bounds.zmax)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} clearance hole"
    )


def tapped_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    *,
    depth: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a top-down tap-drill preparation hole without modeled threads."""

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    diameter = _modeling_dimension(
        dimensions.tapped_diameter
        + _finite_number(diameter_offset, "diameter_offset"),
        "tapped diameter",
    )
    if dimensions.nominal_diameter - diameter < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            "tapped diameter must preserve measurable thread engagement"
        )
    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    _require_planar_margin(resolved_position, diameter / 2.0, bounds)
    cutter = _cylinder(resolved_position, diameter, resolved_depth, bounds.zmax)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} tapped hole"
    )


def slotted_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    fit: str = "normal",
    *,
    center_distance: float,
    angle: float = 0.0,
    depth: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a capsule slot whose rounded ends use a clearance-fit diameter.

    ``center_distance`` is the distance between the two semicircular end-cap
    centers, not the overall slot length.  ``angle`` rotates the long axis
    counter-clockwise in world XY degrees.  Total plan area is therefore
    ``center_distance * width + pi * width**2 / 4``.
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    width = _modeling_dimension(
        dimensions.clearance_diameter(fit)
        + _finite_number(diameter_offset, "diameter_offset"),
        "slot width",
    )
    resolved_center_distance = _positive_number(
        center_distance, "center_distance"
    )
    resolved_angle = _finite_number(angle, "angle") % 180.0
    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    angle_radians = radians(resolved_angle)
    x_delta = cos(angle_radians) * resolved_center_distance / 2.0
    y_delta = sin(angle_radians) * resolved_center_distance / 2.0
    first_center = (
        resolved_position[0] - x_delta,
        resolved_position[1] - y_delta,
    )
    second_center = (
        resolved_position[0] + x_delta,
        resolved_position[1] + y_delta,
    )
    first_end = _cylinder(first_center, width, resolved_depth, bounds.zmax)
    second_end = _cylinder(second_center, width, resolved_depth, bounds.zmax)
    bridge = cq.Solid.makeBox(
        resolved_center_distance,
        width,
        resolved_depth,
        cq.Vector(
            -resolved_center_distance / 2.0,
            -width / 2.0,
            bounds.zmax - resolved_depth,
        ),
    )
    bridge = bridge.rotate(
        cq.Vector(0.0, 0.0, 0.0),
        cq.Vector(0.0, 0.0, 1.0),
        resolved_angle,
    ).translate(cq.Vector(resolved_position[0], resolved_position[1], 0.0))
    cutter = first_end.fuse(second_end).fuse(bridge)
    _require_cutter_bounds(cutter, bounds)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} slotted hole"
    )


def counterbore_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    fit: str = "normal",
    *,
    depth: float | None = None,
    counterbore_diameter: float | None = None,
    counterbore_depth: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a strict top-down socket-head hole with a cylindrical recess.

    Table defaults seat the documented socket head.  Explicit recess overrides
    intentionally permit supplier-specific stepped pockets, so the caller is
    responsible for checking that an overridden profile seats its fastener.
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    offset = _finite_number(diameter_offset, "diameter_offset")
    shaft_diameter = dimensions.clearance_diameter(fit) + offset
    recess_diameter = (
        dimensions.counterbore_diameter
        if counterbore_diameter is None
        else _positive_number(counterbore_diameter, "counterbore_diameter")
    ) + offset
    recess_depth = (
        dimensions.counterbore_depth
        if counterbore_depth is None
        else _positive_number(counterbore_depth, "counterbore_depth")
    )
    _modeling_dimension(shaft_diameter, "counterbore shaft diameter")
    _modeling_dimension(recess_diameter, "counterbore recess diameter")
    if recess_diameter - shaft_diameter < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            "counterbore diameter must measurably exceed the clearance diameter"
        )

    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    if recess_depth > resolved_depth + 1e-9:
        raise HardwareValidationError(
            "counterbore_depth must not exceed the shaft hole depth"
        )
    recess_depth = min(recess_depth, resolved_depth)
    _require_planar_margin(resolved_position, recess_diameter / 2.0, bounds)

    shaft = _cylinder(
        resolved_position, shaft_diameter, resolved_depth, bounds.zmax
    )
    recess = _cylinder(
        resolved_position, recess_diameter, recess_depth, bounds.zmax
    )
    cutter = shaft.fuse(recess)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} counterbore hole"
    )


def countersink_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    fit: str = "normal",
    *,
    depth: float | None = None,
    countersink_diameter: float | None = None,
    countersink_angle: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a strict clearance shaft with a conical flat-head entry.

    The table defaults describe 90-degree metric flat-head screws.  Sink depth
    is derived from the entry diameter and included angle, and is rejected if
    it cannot fit inside the requested shaft depth.

    Example::

        panel = cq.Workplane("XY").box(40, 30, 3)
        flush = countersink_hole(panel, (10, 0), "M3")
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    offset = _finite_number(diameter_offset, "diameter_offset")
    shaft_diameter = dimensions.clearance_diameter(fit) + offset
    entry_diameter = (
        dimensions.countersink_diameter
        if countersink_diameter is None
        else _positive_number(countersink_diameter, "countersink_diameter")
    ) + offset
    included_angle = (
        dimensions.countersink_angle
        if countersink_angle is None
        else _finite_number(countersink_angle, "countersink_angle")
    )
    _modeling_dimension(shaft_diameter, "countersink shaft diameter")
    _modeling_dimension(entry_diameter, "countersink entry diameter")
    if entry_diameter <= shaft_diameter:
        raise HardwareValidationError(
            "countersink_diameter must exceed the clearance diameter"
        )
    if not 0.0 < included_angle < 180.0:
        raise HardwareValidationError(
            "countersink_angle must be between 0 and 180 degrees"
        )

    sink_depth = (entry_diameter - shaft_diameter) / (
        2.0 * tan(radians(included_angle) / 2.0)
    )
    sink_depth = _positive_number(sink_depth, "derived countersink depth")
    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    if sink_depth > resolved_depth + 1e-9:
        raise HardwareValidationError(
            "derived countersink depth exceeds the shaft hole depth"
        )
    sink_depth = min(sink_depth, resolved_depth)
    _require_planar_margin(resolved_position, entry_diameter / 2.0, bounds)

    shaft = _cylinder(
        resolved_position, shaft_diameter, resolved_depth, bounds.zmax
    )
    sink = _frustum(
        resolved_position,
        shaft_diameter,
        entry_diameter,
        sink_depth,
        bounds.zmax,
    )
    cutter = shaft.fuse(sink)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} countersink hole"
    )


def heat_set_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    *,
    depth: float | None = None,
    pilot_diameter: float | None = None,
    mouth_diameter: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a strict blind tapered pocket for a heat-set insert.

    The mouth diameter is at the stock's top face and the pilot diameter is at
    the pocket bottom.  ``depth=None`` uses the size table's generic print
    default rather than making a through hole.  Because inserts and polymers
    vary by supplier and process, all three dimensions can be overridden.

    Example::

        boss = cq.Workplane("XY").box(15, 15, 8)
        pocketed = heat_set_hole(boss, (0, 0), "M3")
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    offset = _finite_number(diameter_offset, "diameter_offset")
    resolved_pilot = (
        dimensions.heat_set_pilot_diameter
        if pilot_diameter is None
        else _positive_number(pilot_diameter, "pilot_diameter")
    ) + offset
    resolved_mouth = (
        dimensions.heat_set_mouth_diameter
        if mouth_diameter is None
        else _positive_number(mouth_diameter, "mouth_diameter")
    ) + offset
    _modeling_dimension(resolved_pilot, "heat-set pilot diameter")
    _modeling_dimension(resolved_mouth, "heat-set mouth diameter")
    if resolved_mouth - resolved_pilot < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            "mouth diameter must measurably exceed pilot diameter for a taper"
        )

    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    requested_depth = dimensions.heat_set_depth if depth is None else depth
    resolved_depth = _resolved_depth(requested_depth, bounds.zlen)
    _require_planar_margin(resolved_position, resolved_mouth / 2.0, bounds)
    cutter = _frustum(
        resolved_position,
        resolved_pilot,
        resolved_mouth,
        resolved_depth,
        bounds.zmax,
    )
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} heat-set hole"
    )


def _hex_prism(
    position: tuple[float, float],
    width_across_flats: float,
    depth: float,
    z_top: float,
    rotation: float,
) -> cq.Shape:
    circumdiameter = 2.0 * width_across_flats / sqrt(3.0)
    prism = (
        cq.Workplane("XY", origin=(0.0, 0.0, z_top - depth))
        .polygon(6, circumdiameter)
        .extrude(depth)
        .val()
    )
    return prism.rotate(
        cq.Vector(0.0, 0.0, 0.0),
        cq.Vector(0.0, 0.0, 1.0),
        rotation,
    ).translate(cq.Vector(position[0], position[1], 0.0))


def nut_trap_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    fit: str = "normal",
    *,
    depth: float | None = None,
    nut_width_across_flats: float | None = None,
    nut_trap_depth: float | None = None,
    rotation: float = 0.0,
    diameter_offset: float = 0.0,
    across_flats_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a clearance shaft with a top ISO 4032 style-1 hex nut trap.

    ``rotation=0`` places a vertex on +X and horizontal top/bottom flats;
    positive angles rotate counter-clockwise and are periodic modulo 60
    degrees.  Offsets apply once to the full shaft diameter or full across-flat
    width after selecting the table value or explicit override.
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    shaft_diameter = _modeling_dimension(
        dimensions.clearance_diameter(fit)
        + _finite_number(diameter_offset, "diameter_offset"),
        "nut-trap shaft diameter",
    )
    across_flats = _modeling_dimension(
        (
            dimensions.nut_width_across_flats
            if nut_width_across_flats is None
            else _positive_number(
                nut_width_across_flats, "nut_width_across_flats"
            )
        )
        + _finite_number(across_flats_offset, "across_flats_offset"),
        "nut width across flats",
    )
    if across_flats - shaft_diameter < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            "nut width across flats must measurably exceed the shaft diameter"
        )
    resolved_rotation = _finite_number(rotation, "rotation") % 60.0
    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    trap_depth = _positive_number(
        dimensions.nut_thickness if nut_trap_depth is None else nut_trap_depth,
        "nut_trap_depth",
    )
    if trap_depth > resolved_depth + 1e-9:
        raise HardwareValidationError(
            "nut_trap_depth must not exceed the shaft hole depth"
        )
    trap_depth = min(trap_depth, resolved_depth)

    shaft = _cylinder(
        resolved_position, shaft_diameter, resolved_depth, bounds.zmax
    )
    trap = _hex_prism(
        resolved_position,
        across_flats,
        trap_depth,
        bounds.zmax,
        resolved_rotation,
    )
    cutter = shaft.fuse(trap)
    _require_cutter_bounds(cutter, bounds)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} nut-trap hole"
    )


def washer_recess_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: str,
    fit: str = "normal",
    *,
    depth: float | None = None,
    washer_recess_diameter: float | None = None,
    washer_recess_depth: float | None = None,
    diameter_offset: float = 0.0,
) -> cq.Workplane:
    """Cut a clearance shaft with a top ISO 7089 normal-washer recess.

    Washer inner diameter remains lookup metadata; the shaft always uses the
    requested screw clearance fit.  ``diameter_offset`` applies once to both
    the shaft and recess diameters, matching :func:`counterbore_hole`.
    """

    workplane, stock = _single_solid(shape)
    dimensions = get_fastener_dimensions(size)
    offset = _finite_number(diameter_offset, "diameter_offset")
    shaft_diameter = _modeling_dimension(
        dimensions.clearance_diameter(fit) + offset,
        "washer-recess shaft diameter",
    )
    recess_diameter = _modeling_dimension(
        (
            dimensions.washer_outer_diameter
            if washer_recess_diameter is None
            else _positive_number(
                washer_recess_diameter, "washer_recess_diameter"
            )
        )
        + offset,
        "washer recess diameter",
    )
    if recess_diameter - shaft_diameter < MIN_CUTTER_DEPTH:
        raise HardwareValidationError(
            "washer recess diameter must measurably exceed the shaft diameter"
        )
    bounds = stock.BoundingBox()
    resolved_position = _position_xy(position)
    resolved_depth = _resolved_depth(depth, bounds.zlen)
    recess_depth = _positive_number(
        (
            dimensions.washer_thickness
            if washer_recess_depth is None
            else washer_recess_depth
        ),
        "washer_recess_depth",
    )
    if recess_depth > resolved_depth + 1e-9:
        raise HardwareValidationError(
            "washer_recess_depth must not exceed the shaft hole depth"
        )
    recess_depth = min(recess_depth, resolved_depth)

    shaft = _cylinder(
        resolved_position, shaft_diameter, resolved_depth, bounds.zmax
    )
    recess = _cylinder(
        resolved_position, recess_diameter, recess_depth, bounds.zmax
    )
    cutter = shaft.fuse(recess)
    _require_planar_margin(resolved_position, recess_diameter / 2.0, bounds)
    return _cut_fully_contained(
        workplane, stock, cutter, description=f"{size} washer-recess hole"
    )


def _strict_hole_style(style: object) -> str:
    if not isinstance(style, str):
        raise UnsupportedHoleStyleError(
            f"hole style must be a string, got {type(style).__name__}"
        )
    normalized = style.strip().lower().replace("-", "_").replace(" ", "_")
    try:
        return _STRICT_HOLE_STYLE_ALIASES[normalized]
    except KeyError as exc:
        supported = ", ".join(STRICT_HOLE_STYLES)
        raise UnsupportedHoleStyleError(
            f"unsupported hole style {style!r}; expected one of: {supported}"
        ) from exc


def add_screw_hole(
    shape: cq.Workplane,
    position: tuple[float, float],
    size: object = _UNSET,
    style: object = DEFAULT_HOLE_STYLE,
    *,
    screw_size: object = _UNSET,
    screw_type: object = _UNSET,
    hole_style: object = _UNSET,
    **style_options: object,
) -> cq.Workplane:
    """Dispatch a strict position-aware hole style for Track 8/9 callers.

    ``hole_style`` is accepted as the canonical adapter keyword; ``style`` is
    retained for the positional interface described by Track 11.  Passing both
    with different meanings is rejected rather than silently choosing one.

    Example::

        base = cq.Workplane("XY").box(30, 30, 8)
        ready = add_screw_hole(
            base, (0, 0), "M3", hole_style="counterbore"
        )
    """

    size_inputs = [
        value for value in (size, screw_size, screw_type) if value is not _UNSET
    ]
    if not size_inputs:
        raise UnsupportedFastenerSizeError(
            "one of size, screw_size, or screw_type is required"
        )
    normalized_sizes = []
    for value in size_inputs:
        get_fastener_dimensions(value)  # type: ignore[arg-type]
        normalized_sizes.append(str(value).strip().upper())
    if len(set(normalized_sizes)) != 1:
        raise UnsupportedFastenerSizeError(
            "size, screw_size, and screw_type specify different fasteners"
        )
    resolved_size = normalized_sizes[0]

    selected_style = style
    if hole_style is not _UNSET:
        if (
            style != DEFAULT_HOLE_STYLE
            and _strict_hole_style(style) != _strict_hole_style(hole_style)
        ):
            raise UnsupportedHoleStyleError(
                "style and hole_style specify different cutter types"
            )
        selected_style = hole_style
    normalized = _strict_hole_style(selected_style)
    cutters = {
        "clearance": clearance_hole,
        "tapped": tapped_hole,
        "heat_set": heat_set_hole,
        "counterbore": counterbore_hole,
        "countersink": countersink_hole,
        "slot": slotted_hole,
        "nut_trap": nut_trap_hole,
        "washer_recess": washer_recess_hole,
    }
    allowed_options = {
        "clearance": {"fit", "depth", "diameter_offset"},
        "tapped": {"depth", "diameter_offset"},
        "heat_set": {
            "depth",
            "pilot_diameter",
            "mouth_diameter",
            "diameter_offset",
        },
        "counterbore": {
            "fit",
            "depth",
            "counterbore_diameter",
            "counterbore_depth",
            "diameter_offset",
        },
        "countersink": {
            "fit",
            "depth",
            "countersink_diameter",
            "countersink_angle",
            "diameter_offset",
        },
        "slot": {
            "fit",
            "center_distance",
            "angle",
            "depth",
            "diameter_offset",
        },
        "nut_trap": {
            "fit",
            "depth",
            "nut_width_across_flats",
            "nut_trap_depth",
            "rotation",
            "diameter_offset",
            "across_flats_offset",
        },
        "washer_recess": {
            "fit",
            "depth",
            "washer_recess_diameter",
            "washer_recess_depth",
            "diameter_offset",
        },
    }
    unexpected = sorted(set(style_options) - allowed_options[normalized])
    if unexpected:
        names = ", ".join(unexpected)
        raise HardwareValidationError(
            f"unsupported option(s) for {normalized}: {names}"
        )
    if normalized == "slot" and "center_distance" not in style_options:
        raise HardwareValidationError(
            "center_distance is required for a slotted hole"
        )
    cutter = cutters[normalized]
    return cutter(shape, position, resolved_size, **style_options)


__all__ = [
    "DEFAULT_HOLE_STYLE",
    "DEFAULT_SCREW_TYPE",
    "FASTENER_DIMENSIONS",
    "FASTENER_SPECS",
    "FastenerDimensions",
    "FastenerSpec",
    "HEAT_SET_ENTRY_ALLOWANCE",
    "HOLE_STYLES",
    "STRICT_HOLE_STYLES",
    "HardwareValidationError",
    "HolePositionError",
    "UnsupportedClearanceFitError",
    "UnsupportedFastenerSizeError",
    "UnsupportedHoleStyleError",
    "add_screw_hole",
    "clearance_hole",
    "counterbore_hole",
    "countersink_hole",
    "cut_hole",
    "get_fastener_dimensions",
    "get_fastener_spec",
    "heat_set_hole",
    "hole_dimensions",
    "make_hole_cutter",
    "normalize_hole_style",
    "normalize_screw_type",
    "nut_trap_hole",
    "slotted_hole",
    "tapped_hole",
    "washer_recess_hole",
]
