"""Dependency-free integrity verification for exported STL meshes.

The verifier holds a no-follow descriptor for the complete read, accepts only
an exact binary STL layout or the standard ASCII facet grammar, and derives
volume from the triangles rather than trusting serialized normals.
"""

from __future__ import annotations

import math
import os
import stat
import struct
from dataclasses import dataclass
from typing import BinaryIO, Iterable, Iterator


_BINARY_HEADER_SIZE = 84
_BINARY_TRIANGLE_SIZE = 50
_BINARY_TRIANGLE = struct.Struct("<12fH")
_MAX_TRIANGLE_COUNT = 500_000
_MAX_BODY_COUNT = 4_096
_MAX_FILE_SIZE_BYTES = 512 * 1024 * 1024
_MAX_ASCII_LINE_BYTES = 64 * 1024
_READ_BUFFER_BYTES = 1024 * 1024

_Vertex = tuple[float, float, float]
_Triangle = tuple[_Vertex, _Vertex, _Vertex]
_Edge = tuple[_Vertex, _Vertex]
_OpenEdge = tuple[int, int]
_EdgeState = _OpenEdge | None


class StlVerificationError(RuntimeError):
    """An STL file could not be proven to be a sane closed-volume mesh."""


@dataclass(frozen=True, slots=True)
class StlMeshMeasurements:
    """Measurements derived from a successfully verified STL file."""

    format: str
    triangle_count: int
    manifold_edge_count: int
    volume_mm3: float
    volume_delta_fraction: float
    maximum_allowed_volume_delta_fraction: float
    # Exactly zero-area facets the kernel emitted at surface poles and seams.
    # ``triangle_count`` counts the surface triangles that were actually proven
    # closed and manifold, so this is reported separately rather than folded in:
    # a reader must be able to see that facets were discarded and how many.
    zero_area_facet_count: int = 0

    def as_metadata(self) -> dict[str, object]:
        return {
            "format": self.format,
            "manifold_edge_count": self.manifold_edge_count,
            "maximum_allowed_volume_delta_fraction": (
                self.maximum_allowed_volume_delta_fraction
            ),
            "triangle_count": self.triangle_count,
            "volume_delta_fraction": self.volume_delta_fraction,
            "volume_mm3": self.volume_mm3,
            "zero_area_facet_count": self.zero_area_facet_count,
        }


@dataclass(frozen=True, slots=True)
class StlBodySetMeasurements:
    """Aggregate evidence from strict, independent per-body STL checks."""

    expected_solid_count: int
    bodies: tuple[StlMeshMeasurements, ...]
    triangle_count: int
    manifold_edge_count: int
    volume_mm3: float
    volume_delta_fraction: float
    maximum_allowed_volume_delta_fraction: float
    zero_area_facet_count: int

    def as_metadata(self) -> dict[str, object]:
        return {
            "body_count": len(self.bodies),
            "body_meshes": [body.as_metadata() for body in self.bodies],
            "expected_solid_count": self.expected_solid_count,
            "manifold_edge_count": self.manifold_edge_count,
            "manifold_scope": "per_declared_body",
            "triangle_count": self.triangle_count,
            "volume_delta_fraction": self.volume_delta_fraction,
            "volume_mm3": self.volume_mm3,
            "maximum_allowed_volume_delta_fraction": (
                self.maximum_allowed_volume_delta_fraction
            ),
            "zero_area_facet_count": self.zero_area_facet_count,
        }


def _finite_number(value: object, *, name: str, positive: bool) -> float:
    if isinstance(value, bool):
        qualifier = "positive" if positive else "non-negative"
        raise StlVerificationError(f"{name} must be a finite {qualifier} number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        qualifier = "positive" if positive else "non-negative"
        raise StlVerificationError(
            f"{name} must be a finite {qualifier} number"
        ) from exc
    if not math.isfinite(number) or (number <= 0.0 if positive else number < 0.0):
        qualifier = "positive" if positive else "non-negative"
        raise StlVerificationError(f"{name} must be a finite {qualifier} number")
    return number


def _stat_identity(info: os.stat_result) -> tuple[int, ...]:
    """Return stable identity and mutation fields, excluding access time."""

    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _path_basename(path: str | bytes) -> str:
    """Return a diagnostic filename without disclosing its parent directory."""

    try:
        decoded = os.fsdecode(path)
    except (TypeError, ValueError, UnicodeError):
        return "<invalid-path>"
    name = os.path.basename(decoded.rstrip(os.sep))
    return name or "<unnamed-stl>"


def _safe_error_kind(exc: BaseException) -> str:
    """Describe an OS-facing failure without echoing a path-bearing message."""

    kind = type(exc).__name__
    error_number = getattr(exc, "errno", None)
    if isinstance(error_number, int):
        return f"{kind}(errno={error_number})"
    return kind


def _sanitized_cause(exc: BaseException) -> BaseException:
    """Retain useful exception taxonomy without retaining a pathname."""

    kind = _safe_error_kind(exc)
    error_number = getattr(exc, "errno", None)
    if isinstance(exc, FileNotFoundError):
        if isinstance(error_number, int):
            return FileNotFoundError(error_number, kind)
        return FileNotFoundError(kind)
    if isinstance(exc, PermissionError):
        if isinstance(error_number, int):
            return PermissionError(error_number, kind)
        return PermissionError(kind)
    if isinstance(exc, ValueError):
        return ValueError(kind)
    if isinstance(exc, OSError):
        if isinstance(error_number, int):
            return OSError(error_number, kind)
        return OSError(kind)
    if isinstance(exc, struct.error):
        return struct.error(kind)
    return RuntimeError(kind)


def _secure_open(path: str | bytes) -> int:
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise StlVerificationError(
            "secure STL verification requires POSIX O_NOFOLLOW support"
        )
    flags = (
        os.O_RDONLY
        | os.O_NOFOLLOW
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except (OSError, ValueError) as exc:
        failure = (
            "cannot securely open STL file "
            f"{_path_basename(path)!r}: {_safe_error_kind(exc)}",
            _sanitized_cause(exc),
        )
    else:
        return descriptor
    message, cause = failure
    raise StlVerificationError(message) from cause


def _path_stat(path: str | bytes, *, action: str) -> os.stat_result:
    try:
        info = os.stat(path, follow_symlinks=False)
    except (OSError, ValueError) as exc:
        failure = (
            "STL file path "
            f"{action} verification: {_path_basename(path)!r}: "
            f"{_safe_error_kind(exc)}",
            _sanitized_cause(exc),
        )
    else:
        return info
    message, cause = failure
    raise StlVerificationError(message) from cause


def _descriptor_stat(descriptor: int, *, action: str) -> os.stat_result:
    try:
        return os.fstat(descriptor)
    except OSError as exc:
        raise StlVerificationError(
            f"cannot inspect STL file {action} verification"
        ) from exc


def _require_initial_file_identity(
    descriptor: int, path: str | bytes
) -> os.stat_result:
    opened = _descriptor_stat(descriptor, action="before")
    entry = _path_stat(path, action="changed before")
    if not stat.S_ISREG(opened.st_mode):
        raise StlVerificationError("STL input must be a regular file")
    if opened.st_size <= 0:
        raise StlVerificationError("STL input must be non-empty")
    if opened.st_size > _MAX_FILE_SIZE_BYTES:
        raise StlVerificationError(
            f"STL input exceeds the {_MAX_FILE_SIZE_BYTES}-byte safety limit"
        )
    if _stat_identity(opened) != _stat_identity(entry):
        raise StlVerificationError("STL file changed before verification")
    return opened


def _require_final_file_identity(
    descriptor: int, path: str | bytes, initial: os.stat_result
) -> None:
    after = _descriptor_stat(descriptor, action="after")
    entry = _path_stat(path, action="changed during")
    expected = _stat_identity(initial)
    if (
        not stat.S_ISREG(after.st_mode)
        or expected != _stat_identity(after)
        or expected != _stat_identity(entry)
    ):
        raise StlVerificationError("STL file changed during verification")


def _reader(descriptor: int) -> BinaryIO:
    duplicate: int | None = None
    try:
        duplicate = os.dup(descriptor)
        return os.fdopen(duplicate, "rb", buffering=_READ_BUFFER_BYTES)
    except (OSError, ValueError) as exc:
        if duplicate is not None:
            try:
                os.close(duplicate)
            except OSError:
                pass
        raise StlVerificationError("cannot create a stable STL reader") from exc


def _binary_triangles(stream: BinaryIO, count: int) -> Iterator[_Triangle]:
    stream.seek(_BINARY_HEADER_SIZE)
    for index in range(count):
        record = stream.read(_BINARY_TRIANGLE_SIZE)
        if len(record) != _BINARY_TRIANGLE_SIZE:
            raise StlVerificationError(
                f"binary STL triangle {index} is truncated"
            )
        try:
            values = _BINARY_TRIANGLE.unpack(record)
        except struct.error as exc:
            raise StlVerificationError(
                f"binary STL triangle {index} is malformed"
            ) from exc
        if any(not math.isfinite(value) for value in values[:3]):
            raise StlVerificationError(
                f"binary STL triangle {index} has a non-finite stored normal"
            )
        yield (
            (values[3], values[4], values[5]),
            (values[6], values[7], values[8]),
            (values[9], values[10], values[11]),
        )


def _ascii_number(token: str, *, line_number: int, role: str) -> float:
    try:
        value = float(token)
    except (ValueError, OverflowError) as exc:
        raise StlVerificationError(
            f"ASCII STL {role} on line {line_number} is not numeric"
        ) from exc
    if not math.isfinite(value):
        raise StlVerificationError(
            f"ASCII STL {role} on line {line_number} is not finite"
        )
    return 0.0 if value == 0.0 else value


def _ascii_lines(stream: BinaryIO) -> Iterator[tuple[int, str]]:
    line_number = 0
    while True:
        try:
            raw = stream.readline(_MAX_ASCII_LINE_BYTES + 1)
        except OSError as exc:
            raise StlVerificationError("cannot read ASCII STL data") from exc
        if not raw:
            return
        line_number += 1
        if len(raw) > _MAX_ASCII_LINE_BYTES:
            raise StlVerificationError(
                f"ASCII STL line {line_number} exceeds the safety limit"
            )
        try:
            line = raw.decode("ascii")
        except UnicodeDecodeError as exc:
            raise StlVerificationError(
                f"STL is neither exact binary nor ASCII at line {line_number}"
            ) from exc
        yield line_number, line.strip()


def _ascii_triangles(stream: BinaryIO) -> Iterator[_Triangle]:
    stream.seek(0)
    state = "solid"
    started = False
    ended = False
    vertices: list[_Vertex] = []

    for line_number, line in _ascii_lines(stream):
        if not line:
            continue
        tokens = line.split()
        keyword = tokens[0].lower()

        if state == "solid":
            if keyword != "solid":
                raise StlVerificationError(
                    f"ASCII STL must begin with solid (line {line_number})"
                )
            started = True
            state = "facet"
            continue

        if state == "done":
            raise StlVerificationError(
                f"ASCII STL has content after endsolid on line {line_number}"
            )

        if state == "facet":
            if keyword == "endsolid":
                ended = True
                state = "done"
                continue
            if (
                len(tokens) != 5
                or keyword != "facet"
                or tokens[1].lower() != "normal"
            ):
                raise StlVerificationError(
                    f"ASCII STL expected facet normal on line {line_number}"
                )
            for component in tokens[2:]:
                _ascii_number(
                    component, line_number=line_number, role="facet normal"
                )
            vertices = []
            state = "outer"
            continue

        if state == "outer":
            if len(tokens) != 2 or keyword != "outer" or tokens[1].lower() != "loop":
                raise StlVerificationError(
                    f"ASCII STL expected outer loop on line {line_number}"
                )
            state = "vertex"
            continue

        if state == "vertex":
            if len(tokens) != 4 or keyword != "vertex":
                expected = "vertex" if len(vertices) < 3 else "endloop"
                raise StlVerificationError(
                    f"ASCII STL expected {expected} on line {line_number}"
                )
            if len(vertices) >= 3:
                raise StlVerificationError(
                    f"ASCII STL facet has more than three vertices on line {line_number}"
                )
            vertices.append(
                (
                    _ascii_number(
                        tokens[1], line_number=line_number, role="vertex"
                    ),
                    _ascii_number(
                        tokens[2], line_number=line_number, role="vertex"
                    ),
                    _ascii_number(
                        tokens[3], line_number=line_number, role="vertex"
                    ),
                )
            )
            if len(vertices) == 3:
                state = "endloop"
            continue

        if state == "endloop":
            if len(tokens) != 1 or keyword != "endloop":
                raise StlVerificationError(
                    f"ASCII STL expected endloop on line {line_number}"
                )
            state = "endfacet"
            continue

        if state == "endfacet":
            if len(tokens) != 1 or keyword != "endfacet":
                raise StlVerificationError(
                    f"ASCII STL expected endfacet on line {line_number}"
                )
            yield (vertices[0], vertices[1], vertices[2])
            state = "facet"
            continue

        raise StlVerificationError("ASCII STL parser reached an invalid state")

    if not started:
        raise StlVerificationError("ASCII STL is empty")
    if not ended or state != "done":
        raise StlVerificationError("ASCII STL is truncated before endsolid")


# ONE POINT WRITTEN TWICE IS STILL ONE POINT.
#
# Edges are matched by an exact vertex key, so two triangles share an edge only if their
# coordinates are bit-identical. A tessellated hole does not oblige: the circle seam,
# where the cylindrical wall's parameterisation closes on itself, arrives from the wall as
# `r * sin(2*pi)` and from the planar face it meets as an exact zero. Measured on the desk
# leg that failed twice in the 2026-08-03 live run, one seam point arrived as both
# `(-2.5, -6.123233998228043e-16, 362.5)` and `(-2.5, 0.0, 362.5)`, and another as
# `(2.5, -8.881784197001252e-15, 362.5)` and `(2.5, -8.575622444150291e-15, 362.5)`.
# Geometrically one point each; numerically four, so eight edges lost their mate and a
# solid whose `isValid()` was True was refused as not closed.
#
# The rounding below is a WELD, not a tolerance. At 1e-9 mm it sits six orders above the
# femtometre noise it exists to collapse and six orders below the finest feature any
# process in this system can name, so it cannot merge two points a real solid
# distinguishes. It replaces the exact `-0.0` normalisation, which had the same intent and
# reached only a value that was exactly zero rather than merely near it.
#
# Measured across the retained runs: 14 refusals with this message, every count a multiple
# of eight. Tightening `tolerance` and `angularTolerance`, and re-meshing the whole shape
# with `BRepMesh_IncrementalMesh` after `BRepTools.Clean`, each returned the identical 8
# edges, so this is not a deflection setting.
_VERTEX_WELD_DECIMALS = 9


def _validated_vertex(vertex: _Vertex, *, triangle_index: int) -> _Vertex:
    if len(vertex) != 3 or any(not math.isfinite(value) for value in vertex):
        raise StlVerificationError(
            f"STL triangle {triangle_index} contains a non-finite vertex"
        )
    welded = tuple(round(value, _VERTEX_WELD_DECIMALS) for value in vertex)
    return tuple(0.0 if value == 0.0 else value for value in welded)  # type: ignore[return-value]


def _repeats_a_vertex(a: _Vertex, b: _Vertex, c: _Vertex) -> bool:
    """Report an exactly zero-area facet: two of its corners are one point.

    Kernels emit these where a triangle fan closes on a surface pole or axis --
    a sphere apex, the seam of a revolve, the end of a cylindrical bore.  The
    facet has no area and describes no surface; its three edges are one self
    loop plus the same undirected edge traversed twice, so it is invisible to a
    closure test once removed.  Dropping it is therefore not a relaxation: the
    surviving mesh still has to prove closure, 2-manifoldness, consistent
    orientation and a positive volume, and the removal makes those proofs
    *possible* for a valid solid rather than masking a defect in an invalid one.

    A merely thin facet -- three distinct but near-collinear corners -- is a
    different animal and is NOT dropped.  Its three edges are all real, so
    deleting it would tear an actual hole in the surface.  That case keeps
    failing closed below.
    """

    return a == b or b == c or c == a


def _require_nondegenerate(
    a: _Vertex, b: _Vertex, c: _Vertex, *, triangle_index: int
) -> None:
    if _repeats_a_vertex(a, b, c):
        raise StlVerificationError(
            f"STL triangle {triangle_index} repeats a vertex"
        )
    ab = tuple(right - left for left, right in zip(a, b))
    ac = tuple(right - left for left, right in zip(a, c))
    if any(not math.isfinite(value) for value in (*ab, *ac)):
        raise StlVerificationError(
            f"STL triangle {triangle_index} has an unsupported coordinate range"
        )
    scale = max(abs(value) for value in (*ab, *ac))
    if scale == 0.0:
        raise StlVerificationError(f"STL triangle {triangle_index} is degenerate")
    ab_scaled = tuple(value / scale for value in ab)
    ac_scaled = tuple(value / scale for value in ac)
    cross = (
        ab_scaled[1] * ac_scaled[2] - ab_scaled[2] * ac_scaled[1],
        ab_scaled[2] * ac_scaled[0] - ab_scaled[0] * ac_scaled[2],
        ab_scaled[0] * ac_scaled[1] - ab_scaled[1] * ac_scaled[0],
    )
    cross_magnitude = math.hypot(*cross)
    ab_magnitude = math.hypot(*ab_scaled)
    ac_magnitude = math.hypot(*ac_scaled)
    degeneracy_limit = (
        64.0 * math.ulp(1.0) * ab_magnitude * ac_magnitude
    )
    if (
        not math.isfinite(cross_magnitude)
        or cross_magnitude <= degeneracy_limit
    ):
        raise StlVerificationError(f"STL triangle {triangle_index} is degenerate")


def _find_component(parents: list[int], index: int) -> int:
    root = index
    while parents[root] != root:
        root = parents[root]
    while parents[index] != index:
        parent = parents[index]
        parents[index] = root
        index = parent
    return root


def _union_components(
    parents: list[int], ranks: list[int], left: int, right: int
) -> None:
    left_root = _find_component(parents, left)
    right_root = _find_component(parents, right)
    if left_root == right_root:
        return
    if ranks[left_root] < ranks[right_root]:
        left_root, right_root = right_root, left_root
    parents[right_root] = left_root
    if ranks[left_root] == ranks[right_root]:
        ranks[left_root] += 1


def _record_edge(
    edges: dict[_Edge, _EdgeState],
    parents: list[int],
    ranks: list[int],
    start: _Vertex,
    end: _Vertex,
    *,
    triangle_index: int,
) -> None:
    if start < end:
        edge = (start, end)
        direction = 1
    else:
        edge = (end, start)
        direction = -1
    previous = edges.get(edge)
    if edge not in edges:
        edges[edge] = (direction, triangle_index)
    elif previous is None:
        raise StlVerificationError(
            f"STL edge is shared by more than two triangles at triangle {triangle_index}"
        )
    elif previous[0] == direction:
        raise StlVerificationError(
            f"STL edge has duplicate winding direction at triangle {triangle_index}"
        )
    else:
        _union_components(
            parents,
            ranks,
            previous[1] - 1,
            triangle_index - 1,
        )
        edges[edge] = None


def _signed_six_volume(
    a: _Vertex, b: _Vertex, c: _Vertex, reference: _Vertex, *, triangle_index: int
) -> float:
    ar = tuple(value - origin for value, origin in zip(a, reference))
    br = tuple(value - origin for value, origin in zip(b, reference))
    cr = tuple(value - origin for value, origin in zip(c, reference))
    if any(not math.isfinite(value) for value in (*ar, *br, *cr)):
        raise StlVerificationError(
            f"STL triangle {triangle_index} has an unsupported coordinate range"
        )
    products = (
        ar[0] * br[1] * cr[2],
        ar[1] * br[2] * cr[0],
        ar[2] * br[0] * cr[1],
        -(ar[2] * br[1] * cr[0]),
        -(ar[1] * br[0] * cr[2]),
        -(ar[0] * br[2] * cr[1]),
    )
    if any(not math.isfinite(value) for value in products):
        raise StlVerificationError(
            f"STL triangle {triangle_index} produces non-finite volume"
        )
    try:
        value = math.fsum(products)
    except (OverflowError, ValueError) as exc:
        raise StlVerificationError(
            f"STL triangle {triangle_index} produces non-finite volume"
        ) from exc
    if not math.isfinite(value):
        raise StlVerificationError(
            f"STL triangle {triangle_index} produces non-finite volume"
        )
    return value


def _measure_topology(
    triangles: Iterable[_Triangle],
) -> tuple[int, int, list[int], int]:
    edges: dict[_Edge, _EdgeState] = {}
    parents: list[int] = []
    ranks: list[int] = []
    triangle_count = 0
    surface_count = 0
    zero_area_count = 0

    for raw_triangle in triangles:
        triangle_count += 1
        if triangle_count > _MAX_TRIANGLE_COUNT:
            raise StlVerificationError(
                f"STL exceeds the {_MAX_TRIANGLE_COUNT}-triangle safety limit"
            )
        a, b, c = (
            _validated_vertex(vertex, triangle_index=triangle_count)
            for vertex in raw_triangle
        )
        if _repeats_a_vertex(a, b, c):
            zero_area_count += 1
            continue
        surface_count += 1
        parents.append(surface_count - 1)
        ranks.append(0)
        _require_nondegenerate(a, b, c, triangle_index=triangle_count)
        _record_edge(
            edges,
            parents,
            ranks,
            a,
            b,
            triangle_index=surface_count,
        )
        _record_edge(
            edges,
            parents,
            ranks,
            b,
            c,
            triangle_index=surface_count,
        )
        _record_edge(
            edges,
            parents,
            ranks,
            c,
            a,
            triangle_index=surface_count,
        )

    if surface_count == 0:
        raise StlVerificationError("STL mesh contains no triangles")
    unmatched_edges = sum(state is not None for state in edges.values())
    if unmatched_edges:
        raise StlVerificationError(
            f"STL mesh is not closed: {unmatched_edges} edges lack an opposite mate"
        )

    dense_component_by_root: dict[int, int] = {}
    component_by_triangle: list[int] = []
    for triangle_index in range(surface_count):
        root = _find_component(parents, triangle_index)
        component = dense_component_by_root.setdefault(
            root, len(dense_component_by_root)
        )
        component_by_triangle.append(component)
    return surface_count, len(edges), component_by_triangle, zero_area_count


def _compensated_add(
    total: float, correction: float, value: float, *, component: int
) -> tuple[float, float]:
    updated = total + value
    if not math.isfinite(updated):
        raise StlVerificationError(
            f"STL component {component + 1} volume is non-finite"
        )
    if abs(total) >= abs(value):
        adjustment = (total - updated) + value
    else:
        adjustment = (value - updated) + total
    correction += adjustment
    if not math.isfinite(correction):
        raise StlVerificationError(
            f"STL component {component + 1} volume is non-finite"
        )
    return updated, correction


def _measure_component_volumes(
    triangles: Iterable[_Triangle], component_by_triangle: list[int]
) -> float:
    component_count = max(component_by_triangle) + 1
    references: list[_Vertex | None] = [None] * component_count
    totals = [0.0] * component_count
    corrections = [0.0] * component_count
    reparsed_triangle_count = 0

    for raw_triangle in triangles:
        a, b, c = (
            _validated_vertex(vertex, triangle_index=reparsed_triangle_count + 1)
            for vertex in raw_triangle
        )
        # Skip on exactly the rule the topology pass used, so the two passes
        # index the same surface triangles.  Any divergence would silently
        # attribute a facet to the wrong component; the count check below still
        # fails closed if the file changed underneath us between passes.
        if _repeats_a_vertex(a, b, c):
            continue
        reparsed_triangle_count += 1
        if reparsed_triangle_count > len(component_by_triangle):
            raise StlVerificationError(
                "STL triangle count changed while reparsing component volumes"
            )
        _require_nondegenerate(a, b, c, triangle_index=reparsed_triangle_count)
        component = component_by_triangle[reparsed_triangle_count - 1]
        reference = references[component]
        if reference is None:
            reference = a
            references[component] = reference
        contribution = _signed_six_volume(
            a,
            b,
            c,
            reference,
            triangle_index=reparsed_triangle_count,
        )
        totals[component], corrections[component] = _compensated_add(
            totals[component],
            corrections[component],
            contribution,
            component=component,
        )

    if reparsed_triangle_count != len(component_by_triangle):
        raise StlVerificationError(
            "STL triangle count changed while reparsing component volumes"
        )

    signed_component_volumes: list[float] = []
    for component, (total, correction) in enumerate(zip(totals, corrections)):
        try:
            signed_six_volume = math.fsum((total, correction))
        except (OverflowError, ValueError) as exc:
            raise StlVerificationError(
                f"STL component {component + 1} volume is non-finite"
            ) from exc
        if not math.isfinite(signed_six_volume) or signed_six_volume == 0.0:
            raise StlVerificationError(
                f"STL component {component + 1} volume must be finite and non-zero"
            )
        signed_component_volumes.append(signed_six_volume / 6.0)

    try:
        volume = abs(math.fsum(signed_component_volumes))
    except (OverflowError, ValueError) as exc:
        raise StlVerificationError("STL mesh volume is non-finite") from exc
    if not math.isfinite(volume) or volume <= 0.0:
        raise StlVerificationError("STL mesh volume must be finite and positive")
    return volume


def verify_stl_mesh(
    path: str | os.PathLike[str],
    *,
    expected_volume_mm3: float,
    maximum_volume_delta_fraction: float = 0.05,
) -> StlMeshMeasurements:
    """Verify one stable STL mesh and compare its closed volume to geometry."""

    expected_volume = _finite_number(
        expected_volume_mm3, name="expected_volume_mm3", positive=True
    )
    maximum_delta = _finite_number(
        maximum_volume_delta_fraction,
        name="maximum_volume_delta_fraction",
        positive=False,
    )
    try:
        raw_path = os.fspath(path)
    except TypeError as exc:
        raise StlVerificationError("STL path must be path-like") from exc

    descriptor = _secure_open(raw_path)
    try:
        initial = _require_initial_file_identity(descriptor, raw_path)
        parse_failure: tuple[str, BaseException] | None = None
        try:
            with _reader(descriptor) as stream:
                prefix = stream.read(_BINARY_HEADER_SIZE)
                if len(prefix) != min(initial.st_size, _BINARY_HEADER_SIZE):
                    raise StlVerificationError(
                        "STL file changed during format detection"
                    )
                binary_count: int | None = None
                if initial.st_size >= _BINARY_HEADER_SIZE:
                    candidate_count = struct.unpack_from("<I", prefix, 80)[0]
                    expected_size = (
                        _BINARY_HEADER_SIZE
                        + _BINARY_TRIANGLE_SIZE * candidate_count
                    )
                    if initial.st_size == expected_size:
                        binary_count = candidate_count

                if binary_count is not None:
                    if binary_count > _MAX_TRIANGLE_COUNT:
                        raise StlVerificationError(
                            f"STL exceeds the {_MAX_TRIANGLE_COUNT}-triangle safety limit"
                        )
                    format_name = "binary"
                    triangles = _binary_triangles(stream, binary_count)
                else:
                    format_name = "ascii"
                    triangles = _ascii_triangles(stream)
                (
                    triangle_count,
                    manifold_edge_count,
                    components,
                    zero_area_facet_count,
                ) = _measure_topology(triangles)
                if binary_count is not None:
                    reparsed_triangles = _binary_triangles(stream, binary_count)
                else:
                    reparsed_triangles = _ascii_triangles(stream)
                volume = _measure_component_volumes(
                    reparsed_triangles, components
                )
        except StlVerificationError:
            raise
        except (OSError, ValueError, struct.error) as exc:
            parse_failure = (
                "cannot parse STL file "
                f"{_path_basename(raw_path)!r}: {_safe_error_kind(exc)}",
                _sanitized_cause(exc),
            )
        if parse_failure is not None:
            message, cause = parse_failure
            raise StlVerificationError(message) from cause

        _require_final_file_identity(descriptor, raw_path, initial)
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass

    if volume >= expected_volume:
        volume_delta = volume / expected_volume - 1.0
    else:
        volume_delta = (expected_volume - volume) / expected_volume
    if not math.isfinite(volume_delta) or volume_delta > maximum_delta:
        raise StlVerificationError(
            "STL mesh volume differs from expected geometry: "
            f"measured_volume_mm3={volume:.17g}, "
            f"expected_volume_mm3={expected_volume:.17g}, "
            f"delta_fraction={volume_delta:.17g}, "
            f"maximum_delta={maximum_delta:.17g}"
        )

    return StlMeshMeasurements(
        format=format_name,
        triangle_count=triangle_count,
        manifold_edge_count=manifold_edge_count,
        volume_mm3=volume,
        volume_delta_fraction=volume_delta,
        maximum_allowed_volume_delta_fraction=maximum_delta,
        zero_area_facet_count=zero_area_facet_count,
    )


def verify_stl_body_meshes(
    body_meshes: Iterable[tuple[str | os.PathLike[str], float]],
    *,
    expected_solid_count: int,
    expected_total_volume_mm3: float,
    maximum_volume_delta_fraction: float = 0.05,
) -> StlBodySetMeasurements:
    """Strictly verify one independently exported STL per declared solid body."""

    if (
        isinstance(expected_solid_count, bool)
        or not isinstance(expected_solid_count, int)
        or not 1 <= expected_solid_count <= _MAX_BODY_COUNT
    ):
        raise StlVerificationError("expected_solid_count is outside its bound")
    expected_total_volume = _finite_number(
        expected_total_volume_mm3,
        name="expected_total_volume_mm3",
        positive=True,
    )
    maximum_delta = _finite_number(
        maximum_volume_delta_fraction,
        name="maximum_volume_delta_fraction",
        positive=False,
    )
    bounded_meshes: list[tuple[str | os.PathLike[str], float]] = []
    for body_mesh in body_meshes:
        if len(bounded_meshes) >= expected_solid_count:
            raise StlVerificationError(
                "per-body STL count exceeds declared expected_solid_count"
            )
        if not isinstance(body_mesh, tuple) or len(body_mesh) != 2:
            raise StlVerificationError(
                "per-body STL entries must contain path and expected volume"
            )
        bounded_meshes.append(body_mesh)
    if len(bounded_meshes) != expected_solid_count:
        raise StlVerificationError(
            "per-body STL count does not match declared expected_solid_count"
        )

    bodies = tuple(
        verify_stl_mesh(
            path,
            expected_volume_mm3=expected_volume,
            maximum_volume_delta_fraction=maximum_delta,
        )
        for path, expected_volume in bounded_meshes
    )
    total_volume = math.fsum(body.volume_mm3 for body in bodies)
    if total_volume >= expected_total_volume:
        total_delta = total_volume / expected_total_volume - 1.0
    else:
        total_delta = (expected_total_volume - total_volume) / expected_total_volume
    if not math.isfinite(total_delta) or total_delta > maximum_delta:
        raise StlVerificationError(
            "per-body STL volume differs from expected geometry: "
            f"measured_volume_mm3={total_volume:.17g}, "
            f"expected_volume_mm3={expected_total_volume:.17g}, "
            f"delta_fraction={total_delta:.17g}, "
            f"maximum_delta={maximum_delta:.17g}"
        )
    return StlBodySetMeasurements(
        expected_solid_count=expected_solid_count,
        bodies=bodies,
        triangle_count=sum(body.triangle_count for body in bodies),
        manifold_edge_count=sum(body.manifold_edge_count for body in bodies),
        volume_mm3=total_volume,
        volume_delta_fraction=total_delta,
        maximum_allowed_volume_delta_fraction=maximum_delta,
        zero_area_facet_count=sum(body.zero_area_facet_count for body in bodies),
    )


__all__ = [
    "StlBodySetMeasurements",
    "StlMeshMeasurements",
    "StlVerificationError",
    "verify_stl_body_meshes",
    "verify_stl_mesh",
]
