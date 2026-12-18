"""Reference-only construction planes, axes, and points."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from .math3d import (
    EPSILON,
    Vec3,
    add,
    centroid,
    cross,
    distance,
    dot,
    midpoint,
    norm_squared,
    normalize,
    orthogonal_unit,
    project_to_axis,
    project_to_plane,
    rotate_about_axis,
    scale,
    subtract,
    vec3,
)


class ConstructionError(ValueError):
    """Raised when reference geometry is under-defined or inconsistent."""


@dataclass(frozen=True, slots=True)
class ConstructionPoint:
    id: str
    position: Vec3
    method: str
    references: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    is_reference: Literal[True] = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ConstructionAxis:
    id: str
    origin: Vec3
    direction: Vec3
    method: str
    references: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    is_reference: Literal[True] = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ConstructionPlane:
    id: str
    origin: Vec3
    normal: Vec3
    x_axis: Vec3
    y_axis: Vec3
    method: str
    references: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    is_reference: Literal[True] = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class CylindricalReference:
    id: str
    origin: Vec3
    axis: Vec3
    radius: float


@dataclass(frozen=True, slots=True)
class ConicalReference:
    id: str
    apex: Vec3
    axis: Vec3
    half_angle_degrees: float


def construct_plane(method: str, /, **arguments: Any) -> ConstructionPlane:
    """Construct a plane without creating model geometry.

    Supported methods are ``explicit``, ``offset``, ``angled``, ``three_point``,
    ``tangent``, and ``midplane``.
    """

    normalized = method.casefold().replace("-", "_")
    identifier = arguments.pop("id", None)
    if normalized == "explicit":
        origin = _point_position(arguments["origin"])
        normal = normalize(vec3(arguments["normal"]), label="plane normal")
        x_axis = _plane_x_axis(normal, arguments.get("x_axis"))
        references: tuple[str, ...] = ()
    elif normalized == "offset":
        base = _plane(arguments["plane"])
        offset = _finite(arguments["offset"], "offset")
        origin = add(base.origin, scale(base.normal, offset))
        normal = base.normal
        x_axis = base.x_axis
        references = (base.id,)
    elif normalized == "angled":
        base = _plane(arguments["plane"])
        axis = _axis(arguments["axis"])
        angle = math.radians(_finite(arguments["angle_degrees"], "angle_degrees"))
        origin = axis.origin
        normal = normalize(
            rotate_about_axis(base.normal, axis.direction, angle),
            label="angled plane normal",
        )
        rotated_x = rotate_about_axis(base.x_axis, axis.direction, angle)
        x_axis = _plane_x_axis(normal, rotated_x)
        references = (base.id, axis.id)
    elif normalized == "three_point":
        first = _point_position(arguments["first"])
        second = _point_position(arguments["second"])
        third = _point_position(arguments["third"])
        try:
            normal = normalize(
                cross(subtract(second, first), subtract(third, first)),
                label="three-point plane normal",
            )
        except ValueError as exc:
            raise ConstructionError(str(exc)) from exc
        origin = first
        x_axis = normalize(subtract(second, first), label="first-to-second direction")
        references = _reference_ids(
            arguments["first"], arguments["second"], arguments["third"]
        )
    elif normalized == "tangent":
        reference = arguments["reference"]
        point = _point_position(arguments["point"])
        origin, normal, x_axis, reference_id = _tangent_frame(reference, point)
        references = tuple(item for item in (reference_id,) if item)
    elif normalized == "midplane":
        first = _plane(arguments["first"])
        second = _plane(arguments["second"])
        alignment = dot(first.normal, second.normal)
        if abs(alignment) < 1.0 - 1.0e-7:
            raise ConstructionError("midplane inputs must be parallel")
        second_normal = second.normal if alignment >= 0.0 else scale(second.normal, -1.0)
        origin = midpoint(first.origin, second.origin)
        normal = normalize(add(first.normal, second_normal), label="midplane normal")
        x_axis = _plane_x_axis(normal, first.x_axis)
        references = (first.id, second.id)
    else:
        raise ConstructionError(f"unsupported plane construction method: {method}")

    y_axis = normalize(cross(normal, x_axis), label="plane y-axis")
    x_axis = normalize(cross(y_axis, normal), label="plane x-axis")
    payload = {
        "method": normalized,
        "origin": origin,
        "normal": normal,
        "x_axis": x_axis,
        "references": references,
    }
    return ConstructionPlane(
        id=identifier or _stable_id("plane", payload),
        origin=origin,
        normal=normal,
        x_axis=x_axis,
        y_axis=y_axis,
        method=normalized,
        references=references,
    )


def construct_axis(method: str, /, **arguments: Any) -> ConstructionAxis:
    """Construct an axis from explicit data, surfaces, points, or plane intersections."""

    normalized = method.casefold().replace("-", "_")
    identifier = arguments.pop("id", None)
    if normalized == "explicit":
        origin = _point_position(arguments["origin"])
        direction = normalize(vec3(arguments["direction"]), label="axis direction")
        references: tuple[str, ...] = ()
    elif normalized == "two_points":
        first = _point_position(arguments["first"])
        second = _point_position(arguments["second"])
        origin = first
        direction = normalize(subtract(second, first), label="two-point axis direction")
        references = _reference_ids(arguments["first"], arguments["second"])
    elif normalized in {"cylinder", "cone"}:
        reference = arguments["reference"]
        origin, direction, reference_id = _surface_axis(reference, normalized)
        references = tuple(item for item in (reference_id,) if item)
    elif normalized in {"intersection", "plane_intersection"}:
        first = _plane(arguments["first"])
        second = _plane(arguments["second"])
        direction = cross(first.normal, second.normal)
        denominator = norm_squared(direction)
        if denominator <= EPSILON:
            raise ConstructionError("parallel planes do not define a unique intersection axis")
        first_offset = dot(first.normal, first.origin)
        second_offset = dot(second.normal, second.origin)
        origin = scale(
            add(
                scale(cross(second.normal, direction), first_offset),
                scale(cross(direction, first.normal), second_offset),
            ),
            1.0 / denominator,
        )
        direction = normalize(direction, label="plane intersection direction")
        references = (first.id, second.id)
    else:
        raise ConstructionError(f"unsupported axis construction method: {method}")

    payload = {
        "method": normalized,
        "origin": origin,
        "direction": direction,
        "references": references,
    }
    return ConstructionAxis(
        id=identifier or _stable_id("axis", payload),
        origin=origin,
        direction=direction,
        method=normalized,
        references=references,
    )


def construct_point(method: str, /, **arguments: Any) -> ConstructionPoint:
    """Construct a coordinate, center, intersection, or projected reference point."""

    normalized = method.casefold().replace("-", "_")
    identifier = arguments.pop("id", None)
    if normalized in {"coordinates", "explicit"}:
        position = _point_position(arguments.get("position", arguments.get("coordinates")))
        references: tuple[str, ...] = ()
    elif normalized == "center":
        reference = arguments["reference"]
        position = _reference_center(reference)
        references = _reference_ids(reference)
    elif normalized == "intersection":
        first = arguments["first"]
        second = arguments["second"]
        position = _intersection_point(first, second, _finite(arguments.get("tolerance", 1e-8), "tolerance"))
        references = _reference_ids(first, second)
    elif normalized == "projection":
        source = _point_position(arguments["point"])
        target = arguments["target"]
        if _is_plane(target):
            plane = _plane(target)
            position = project_to_plane(source, plane.origin, plane.normal)
        else:
            axis = _axis(target)
            position = project_to_axis(source, axis.origin, axis.direction)
        references = _reference_ids(arguments["point"], target)
    else:
        raise ConstructionError(f"unsupported point construction method: {method}")

    payload = {"method": normalized, "position": position, "references": references}
    return ConstructionPoint(
        id=identifier or _stable_id("point", payload),
        position=position,
        method=normalized,
        references=references,
    )


def _plane(value: Any) -> ConstructionPlane:
    if isinstance(value, ConstructionPlane):
        return value
    if isinstance(value, Mapping):
        return construct_plane(
            "explicit",
            id=value.get("id"),
            origin=value["origin"],
            normal=value["normal"],
            x_axis=value.get("x_axis"),
        )
    if all(hasattr(value, name) for name in ("origin", "normal")):
        return construct_plane(
            "explicit",
            id=getattr(value, "id", None),
            origin=value.origin,
            normal=value.normal,
            x_axis=getattr(value, "x_axis", None),
        )
    raise ConstructionError("expected a construction plane or plane-like mapping")


def _axis(value: Any) -> ConstructionAxis:
    if isinstance(value, ConstructionAxis):
        return value
    if isinstance(value, Mapping):
        return construct_axis(
            "explicit",
            id=value.get("id"),
            origin=value["origin"],
            direction=value["direction"],
        )
    if all(hasattr(value, name) for name in ("origin", "direction")):
        return construct_axis(
            "explicit",
            id=getattr(value, "id", None),
            origin=value.origin,
            direction=value.direction,
        )
    raise ConstructionError("expected a construction axis or axis-like mapping")


def _point_position(value: Any) -> Vec3:
    if value is None:
        raise ConstructionError("point coordinates are required")
    if isinstance(value, ConstructionPoint):
        return value.position
    if isinstance(value, Mapping):
        candidate = value.get("position", value.get("coordinates", value.get("origin")))
        if candidate is None:
            raise ConstructionError("point mapping requires position coordinates")
        return vec3(candidate)
    if hasattr(value, "position"):
        return vec3(value.position)
    try:
        return vec3(value)
    except (TypeError, ValueError) as exc:
        raise ConstructionError("expected a point or three coordinates") from exc


def _plane_x_axis(normal: Vec3, candidate: Any) -> Vec3:
    if candidate is None:
        return orthogonal_unit(normal)
    raw = vec3(candidate)
    projected = subtract(raw, scale(normal, dot(raw, normal)))
    return normalize(projected, label="plane x-axis")


def _tangent_frame(reference: Any, point: Vec3) -> tuple[Vec3, Vec3, Vec3, str | None]:
    reference_id = _reference_id(reference)
    kind = _value(reference, "kind", "type", default="").casefold()
    center_value = _value(reference, "center", "origin")
    center = _point_position(center_value)
    if kind in {"sphere", "spherical"} or _has(reference, "sphere_radius"):
        normal = normalize(subtract(point, center), label="sphere tangent normal")
        x_axis = orthogonal_unit(normal)
        return point, normal, x_axis, reference_id
    axis_value = _value(reference, "axis", "direction")
    if axis_value is None:
        raise ConstructionError("tangent reference requires a sphere center or cylinder axis")
    axis = normalize(vec3(axis_value), label="cylinder axis")
    on_axis = project_to_axis(point, center, axis)
    normal = normalize(subtract(point, on_axis), label="cylinder tangent normal")
    return point, normal, axis, reference_id


def _surface_axis(reference: Any, kind: str) -> tuple[Vec3, Vec3, str | None]:
    if kind == "cone":
        origin_value = _value(reference, "apex", "origin")
    else:
        origin_value = _value(reference, "origin", "center")
    direction_value = _value(reference, "axis", "direction")
    if origin_value is None or direction_value is None:
        raise ConstructionError(f"{kind} reference requires origin and axis")
    return (
        _point_position(origin_value),
        normalize(vec3(direction_value), label=f"{kind} axis"),
        _reference_id(reference),
    )


def _reference_center(reference: Any) -> Vec3:
    for names in (("center",), ("centroid",), ("origin",)):
        candidate = _value(reference, *names)
        if candidate is not None:
            return _point_position(candidate)
    bounds = _value(reference, "bounding_box", "bounds")
    if callable(bounds):
        bounds = bounds()
    if bounds is not None:
        if isinstance(bounds, Mapping):
            minimum = vec3(bounds.get("min", bounds.get("minimum")))
            maximum = vec3(bounds.get("max", bounds.get("maximum")))
        elif hasattr(bounds, "minimum") and hasattr(bounds, "maximum"):
            minimum = vec3(bounds.minimum)
            maximum = vec3(bounds.maximum)
        else:
            minimum, maximum = bounds
            minimum, maximum = vec3(minimum), vec3(maximum)
        return midpoint(minimum, maximum)
    vertices = _value(reference, "vertices", "points")
    if isinstance(vertices, Mapping):
        vertices = tuple(vertices.values())
    if vertices:
        return centroid(tuple(_point_position(point) for point in vertices))
    raise ConstructionError("reference does not expose a deterministic center")


def _intersection_point(first: Any, second: Any, tolerance: float) -> Vec3:
    first_is_plane = _is_plane(first)
    second_is_plane = _is_plane(second)
    if first_is_plane and second_is_plane:
        raise ConstructionError("two planes intersect in an axis, not a unique point")
    if first_is_plane or second_is_plane:
        plane = _plane(first if first_is_plane else second)
        axis = _axis(second if first_is_plane else first)
        denominator = dot(plane.normal, axis.direction)
        if abs(denominator) <= EPSILON:
            raise ConstructionError("axis is parallel to the plane")
        parameter = dot(plane.normal, subtract(plane.origin, axis.origin)) / denominator
        return add(axis.origin, scale(axis.direction, parameter))

    first_axis, second_axis = _axis(first), _axis(second)
    cross_direction = cross(first_axis.direction, second_axis.direction)
    denominator = norm_squared(cross_direction)
    offset = subtract(second_axis.origin, first_axis.origin)
    if denominator <= EPSILON:
        if norm_squared(cross(offset, first_axis.direction)) <= tolerance * tolerance:
            raise ConstructionError("coincident axes do not define a unique point")
        raise ConstructionError("parallel axes do not intersect")
    first_parameter = dot(cross(offset, second_axis.direction), cross_direction) / denominator
    second_parameter = dot(cross(offset, first_axis.direction), cross_direction) / denominator
    first_point = add(first_axis.origin, scale(first_axis.direction, first_parameter))
    second_point = add(second_axis.origin, scale(second_axis.direction, second_parameter))
    if distance(first_point, second_point) > tolerance:
        raise ConstructionError("skew axes do not intersect within tolerance")
    return midpoint(first_point, second_point)


def _is_plane(value: Any) -> bool:
    return isinstance(value, ConstructionPlane) or (
        (_has(value, "normal") and _has(value, "origin")) and not _has(value, "direction")
    )


def _has(value: Any, name: str) -> bool:
    return name in value if isinstance(value, Mapping) else hasattr(value, name)


def _value(value: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(value, Mapping) and name in value:
            return value[name]
        if hasattr(value, name):
            return getattr(value, name)
    return default


def _reference_id(value: Any) -> str | None:
    candidate = _value(value, "id")
    return str(candidate) if candidate is not None else None


def _reference_ids(*values: Any) -> tuple[str, ...]:
    return tuple(identifier for value in values if (identifier := _reference_id(value)))


def _finite(value: Any, label: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ConstructionError(f"{label} must be finite")
    return number


def _stable_id(prefix: str, payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return f"{prefix}-{hashlib.sha256(encoded.encode()).hexdigest()[:12]}"
