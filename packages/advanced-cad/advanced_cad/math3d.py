"""Small deterministic 3D math helpers shared by advanced CAD operations."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import TypeAlias

Vec3: TypeAlias = tuple[float, float, float]

EPSILON = 1.0e-12


def vec3(value: Sequence[float] | Iterable[float]) -> Vec3:
    """Coerce exactly three finite coordinates into a stable tuple."""

    items = tuple(float(item) for item in value)
    if len(items) != 3:
        raise ValueError("a 3D vector requires exactly three coordinates")
    if not all(math.isfinite(item) for item in items):
        raise ValueError("3D vector coordinates must be finite")
    return items  # type: ignore[return-value]


def add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def subtract(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def scale(value: Vec3, factor: float) -> Vec3:
    return (value[0] * factor, value[1] * factor, value[2] * factor)


def dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def norm_squared(value: Vec3) -> float:
    return dot(value, value)


def norm(value: Vec3) -> float:
    return math.sqrt(norm_squared(value))


def normalize(value: Vec3, *, label: str = "vector") -> Vec3:
    length = norm(value)
    if length <= EPSILON:
        raise ValueError(f"{label} must have non-zero length")
    return scale(value, 1.0 / length)


def distance(a: Vec3, b: Vec3) -> float:
    return norm(subtract(a, b))


def midpoint(a: Vec3, b: Vec3) -> Vec3:
    return scale(add(a, b), 0.5)


def centroid(points: Sequence[Vec3]) -> Vec3:
    if not points:
        raise ValueError("at least one point is required")
    count = float(len(points))
    return (
        sum(point[0] for point in points) / count,
        sum(point[1] for point in points) / count,
        sum(point[2] for point in points) / count,
    )


def project_to_axis(point: Vec3, origin: Vec3, direction: Vec3) -> Vec3:
    unit = normalize(direction, label="axis direction")
    return add(origin, scale(unit, dot(subtract(point, origin), unit)))


def project_to_plane(point: Vec3, origin: Vec3, normal: Vec3) -> Vec3:
    unit = normalize(normal, label="plane normal")
    return subtract(point, scale(unit, dot(subtract(point, origin), unit)))


def rotate_about_axis(value: Vec3, axis: Vec3, angle_radians: float) -> Vec3:
    """Rotate a direction with Rodrigues' formula."""

    unit = normalize(axis, label="rotation axis")
    cosine = math.cos(angle_radians)
    sine = math.sin(angle_radians)
    return add(
        add(scale(value, cosine), scale(cross(unit, value), sine)),
        scale(unit, dot(unit, value) * (1.0 - cosine)),
    )


def orthogonal_unit(normal: Vec3) -> Vec3:
    """Return a deterministic unit direction perpendicular to ``normal``."""

    unit = normalize(normal, label="normal")
    candidate = (1.0, 0.0, 0.0) if abs(unit[0]) < 0.9 else (0.0, 1.0, 0.0)
    return normalize(cross(candidate, unit), label="orthogonal direction")


def almost_equal(a: Vec3, b: Vec3, tolerance: float = 1.0e-9) -> bool:
    return distance(a, b) <= tolerance
