"""Bounded STL ingestion for deterministic technical rendering."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass


MAX_STL_BYTES = 64 * 1024 * 1024
MAX_TRIANGLES = 250_000
Vector3 = tuple[float, float, float]


class StlSceneError(ValueError):
    """An STL is malformed, degenerate, non-finite, or outside scene bounds."""


@dataclass(frozen=True)
class Triangle:
    vertices: tuple[Vector3, Vector3, Vector3]


@dataclass(frozen=True)
class StlMesh:
    triangles: tuple[Triangle, ...]
    minimum: Vector3
    maximum: Vector3


def parse_stl(data: bytes) -> StlMesh:
    if not isinstance(data, bytes) or not data or len(data) > MAX_STL_BYTES:
        raise StlSceneError("STL violates its byte bound")
    binary_count = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else -1
    # A VALID binary STL that is merely too detailed must say so. Without this it
    # fails the bound check, falls through to the ASCII parser, fails that too, and is
    # reported as "neither bounded binary nor ASCII" -- telling the caller their file
    # is malformed when it is well-formed and simply large.
    #
    # Measured 2026-07-31: a smooth-merged manifold fixture tessellated to 366,496
    # triangles against this 250,000 bound, and diagnosing it meant unwrapping three
    # layers of exception and re-deriving the triangle count by hand from the file
    # size. The size arithmetic below is what proves it IS binary, so the count is
    # trustworthy enough to name.
    if len(data) == 84 + 50 * binary_count and binary_count > MAX_TRIANGLES:
        raise StlSceneError(
            f"STL is well-formed binary with {binary_count:,} triangles, which "
            f"exceeds the {MAX_TRIANGLES:,}-triangle bound; it is too detailed, not "
            "malformed. Export it with a coarser angular tolerance."
        )
    if 0 <= binary_count <= MAX_TRIANGLES and len(data) == 84 + 50 * binary_count:
        triangles = _parse_binary(data, binary_count)
    else:
        triangles = _parse_ascii(data)
    if not triangles:
        raise StlSceneError("STL contains no triangles")
    coordinates = [value for triangle in triangles for vertex in triangle.vertices for value in vertex]
    return StlMesh(
        triangles=tuple(triangles),
        minimum=(min(coordinates[0::3]), min(coordinates[1::3]), min(coordinates[2::3])),
        maximum=(max(coordinates[0::3]), max(coordinates[1::3]), max(coordinates[2::3])),
    )


def _parse_binary(data: bytes, count: int) -> list[Triangle]:
    if count <= 0:
        raise StlSceneError("binary STL has no triangles")
    result = []
    for index in range(count):
        record = struct.unpack_from("<12fH", data, 84 + index * 50)
        vertices = (
            (float(record[3]), float(record[4]), float(record[5])),
            (float(record[6]), float(record[7]), float(record[8])),
            (float(record[9]), float(record[10]), float(record[11])),
        )
        _validate_triangle(vertices)
        result.append(Triangle(vertices))
    return result


def _parse_ascii(data: bytes) -> list[Triangle]:
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError as exc:
        raise StlSceneError("STL is neither bounded binary nor ASCII") from exc
    result: list[Triangle] = []
    vertices: list[Vector3] = []
    for line in text.splitlines():
        fields = line.strip().split()
        if not fields or fields[0].casefold() != "vertex":
            continue
        if len(fields) != 4:
            raise StlSceneError("ASCII STL vertex record is malformed")
        try:
            vertex = tuple(float(item) for item in fields[1:])
        except ValueError as exc:
            raise StlSceneError("ASCII STL vertex is not numeric") from exc
        vertices.append((vertex[0], vertex[1], vertex[2]))
        if len(vertices) == 3:
            triangle = (vertices[0], vertices[1], vertices[2])
            _validate_triangle(triangle)
            result.append(Triangle(triangle))
            vertices = []
            if len(result) > MAX_TRIANGLES:
                raise StlSceneError("STL triangle count exceeds its bound")
    if vertices:
        raise StlSceneError("ASCII STL has an incomplete triangle")
    return result


def _validate_triangle(vertices: tuple[Vector3, Vector3, Vector3]) -> None:
    if any(not math.isfinite(value) or abs(value) > 1e12 for vertex in vertices for value in vertex):
        raise StlSceneError("STL contains a non-finite or unbounded coordinate")
    a, b, c = vertices
    ab = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    ac = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    cross = (
        ab[1] * ac[2] - ab[2] * ac[1],
        ab[2] * ac[0] - ab[0] * ac[2],
        ab[0] * ac[1] - ab[1] * ac[0],
    )
    if sum(item * item for item in cross) <= 1e-30:
        raise StlSceneError("STL contains a degenerate triangle")
