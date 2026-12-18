"""Small deterministic geometry primitives used by the advanced CAD tools.

The package deliberately keeps the subdivision representation independent from a
specific CAD kernel.  A :class:`Mesh` is always available for rendering and
inspection; optional BREP conversion is reported separately by the surface tools.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import sqrt
from typing import Iterable, Literal, Sequence

Point3 = tuple[float, float, float]
Triangle = tuple[int, int, int]
Severity = Literal["info", "warning", "error"]


def point3(value: Sequence[float]) -> Point3:
    if len(value) != 3:
        raise ValueError("a 3D point must contain exactly three coordinates")
    result = (float(value[0]), float(value[1]), float(value[2]))
    if not all(coordinate == coordinate and abs(coordinate) != float("inf") for coordinate in result):
        raise ValueError("point coordinates must be finite")
    return result


def add(a: Point3, b: Point3) -> Point3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def sub(a: Point3, b: Point3) -> Point3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def mul(a: Point3, scalar: float) -> Point3:
    return (a[0] * scalar, a[1] * scalar, a[2] * scalar)


def dot(a: Point3, b: Point3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Point3, b: Point3) -> Point3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def norm(a: Point3) -> float:
    return sqrt(dot(a, a))


def distance(a: Point3, b: Point3) -> float:
    return norm(sub(a, b))


def normalized(a: Point3, *, fallback: Point3 = (0.0, 0.0, 1.0)) -> Point3:
    length = norm(a)
    return fallback if length <= 1e-15 else mul(a, 1.0 / length)


def average(points: Iterable[Point3]) -> Point3:
    values = tuple(points)
    if not values:
        raise ValueError("cannot average an empty point set")
    return mul(
        (
            sum(point[0] for point in values),
            sum(point[1] for point in values),
            sum(point[2] for point in values),
        ),
        1.0 / len(values),
    )


@dataclass(frozen=True, slots=True)
class Diagnostic:
    code: str
    message: str
    severity: Severity = "error"
    entity_ids: tuple[str, ...] = ()
    value: float | None = None


@dataclass(frozen=True, slots=True)
class TopologyReport:
    """Kernel-independent proof of mesh closure and manifoldness."""

    free_edges: tuple[tuple[int, int], ...]
    nonmanifold_edges: tuple[tuple[int, int], ...]
    orientation_conflicts: tuple[tuple[int, int], ...]
    degenerate_faces: tuple[int, ...]
    connected_components: int

    @property
    def watertight(self) -> bool:
        return not (
            self.free_edges
            or self.nonmanifold_edges
            or self.orientation_conflicts
            or self.degenerate_faces
        ) and self.connected_components == 1


@dataclass(frozen=True, slots=True)
class Mesh:
    vertices: tuple[Point3, ...]
    triangles: tuple[Triangle, ...]
    vertex_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.vertex_ids and len(self.vertex_ids) != len(self.vertices):
            raise ValueError("vertex_ids must be empty or match the vertex count")
        count = len(self.vertices)
        for triangle in self.triangles:
            if len(set(triangle)) != 3 or min(triangle) < 0 or max(triangle) >= count:
                raise ValueError(f"invalid triangle indices: {triangle!r}")

    def topology(self, tolerance: float = 1e-9) -> TopologyReport:
        if tolerance <= 0:
            raise ValueError("tolerance must be positive")
        incidence: dict[tuple[int, int], list[tuple[int, int]]] = {}
        degenerate: list[int] = []
        face_neighbors: list[set[int]] = [set() for _ in self.triangles]
        for face_index, (a, b, c) in enumerate(self.triangles):
            normal = cross(sub(self.vertices[b], self.vertices[a]), sub(self.vertices[c], self.vertices[a]))
            if norm(normal) <= tolerance * tolerance:
                degenerate.append(face_index)
            for start, end in ((a, b), (b, c), (c, a)):
                incidence.setdefault(tuple(sorted((start, end))), []).append((face_index, 1 if start < end else -1))

        free: list[tuple[int, int]] = []
        nonmanifold: list[tuple[int, int]] = []
        orientation: list[tuple[int, int]] = []
        for edge, uses in incidence.items():
            if len(uses) == 1:
                free.append(edge)
            elif len(uses) > 2:
                nonmanifold.append(edge)
            elif uses[0][1] == uses[1][1]:
                orientation.append(edge)
            for left, _ in uses:
                for right, _ in uses:
                    if left != right:
                        face_neighbors[left].add(right)

        remaining = set(range(len(self.triangles)))
        components = 0
        while remaining:
            components += 1
            stack = [remaining.pop()]
            while stack:
                for neighbor in face_neighbors[stack.pop()]:
                    if neighbor in remaining:
                        remaining.remove(neighbor)
                        stack.append(neighbor)
        return TopologyReport(
            free_edges=tuple(sorted(free)),
            nonmanifold_edges=tuple(sorted(nonmanifold)),
            orientation_conflicts=tuple(sorted(orientation)),
            degenerate_faces=tuple(degenerate),
            connected_components=components,
        )

    def bounds(self) -> tuple[Point3, Point3]:
        if not self.vertices:
            raise ValueError("an empty mesh has no bounds")
        return (
            tuple(min(point[axis] for point in self.vertices) for axis in range(3)),  # type: ignore[return-value]
            tuple(max(point[axis] for point in self.vertices) for axis in range(3)),  # type: ignore[return-value]
        )


@dataclass(frozen=True, slots=True)
class ConversionResult:
    """An honest, capability-gated BREP approximation result."""

    mesh: Mesh
    brep: object | None
    kernel: str | None
    tolerance: float
    estimated_max_error: float
    closed_valid: bool
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def succeeded(self) -> bool:
        return self.brep is not None and self.closed_valid
