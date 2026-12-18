"""Surface thickening, bounded patching, and topology-proven stitching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

from .geometry import (
    ConversionResult,
    Diagnostic,
    Mesh,
    Point3,
    TopologyReport,
    add,
    average,
    cross,
    distance,
    dot,
    mul,
    norm,
    normalized,
    point3,
    sub,
)

ThicknessSide = Literal["inward", "outward", "two-sided"]
Continuity = Literal["position", "tangent", "curvature", "G0", "G1", "G2"]


@dataclass(frozen=True, slots=True)
class Surface:
    mesh: Mesh
    name: str = "surface"
    diagnostics: tuple[Diagnostic, ...] = ()

    @property
    def topology(self) -> TopologyReport:
        return self.mesh.topology()


@dataclass(frozen=True, slots=True)
class PatchResult:
    surface: Surface
    planar: bool
    requested_continuity: str
    achieved_continuity: Literal["G0", "G1"]
    maximum_planarity_deviation: float
    diagnostics: tuple[Diagnostic, ...]


@dataclass(frozen=True, slots=True)
class ThickenResult:
    surface: Surface
    thickness: float
    side: ThicknessSide
    topology: TopologyReport
    conversion: ConversionResult
    diagnostics: tuple[Diagnostic, ...]


@dataclass(frozen=True, slots=True)
class StitchProof:
    tolerance: float
    merged_vertex_count: int
    free_edges: tuple[tuple[int, int], ...]
    gap_sizes: tuple[float, ...]
    orientation_conflicts: tuple[tuple[int, int], ...]
    nonmanifold_edges: tuple[tuple[int, int], ...]
    connected_components: int
    watertight: bool
    solid_status: Literal["brep_solid", "mesh_watertight", "open", "invalid"]


@dataclass(frozen=True, slots=True)
class StitchResult:
    surface: Surface
    proof: StitchProof
    conversion: ConversionResult
    diagnostics: tuple[Diagnostic, ...]


def patch_surface(
    boundary: Sequence[Sequence[float]],
    *,
    continuity: Continuity = "position",
    tolerance: float = 1e-6,
    adjacent_normals: Sequence[Sequence[float]] | None = None,
    name: str = "patch",
) -> PatchResult:
    """Fill a single polygonal boundary with an explicit continuity report.

    Planar loops use a planar triangle fan.  Non-planar loops use a discrete
    centroid fan and therefore only guarantee positional (G0) continuity.
    Tangency is reported only for a planar loop whose supplied adjacent normals
    agree with its plane normal.  Curvature continuity is not claimed.
    """
    if tolerance <= 0:
        raise ValueError("tolerance must be positive")
    points = tuple(point3(value) for value in boundary)
    if len(points) > 1 and distance(points[0], points[-1]) <= tolerance:
        points = points[:-1]
    if len(points) < 3:
        raise ValueError("a patch boundary requires at least three distinct points")
    if any(distance(points[index], points[(index + 1) % len(points)]) <= tolerance for index in range(len(points))):
        raise ValueError("patch boundary contains a zero-length edge")

    plane_origin, plane_normal = _boundary_plane(points, tolerance)
    deviations = tuple(abs(dot(sub(point, plane_origin), plane_normal)) for point in points)
    maximum_deviation = max(deviations)
    planar = maximum_deviation <= tolerance
    center = average(points)
    vertices = (*points, center)
    center_index = len(points)
    triangles = tuple((index, (index + 1) % len(points), center_index) for index in range(len(points)))
    diagnostics: list[Diagnostic] = []
    requested = _continuity_label(continuity)
    achieved: Literal["G0", "G1"] = "G0"
    if requested == "G1":
        if planar and adjacent_normals and len(adjacent_normals) == len(points):
            supplied = tuple(normalized(point3(value)) for value in adjacent_normals)
            if all(abs(abs(dot(item, plane_normal)) - 1.0) <= tolerance for item in supplied):
                achieved = "G1"
            else:
                diagnostics.append(
                    Diagnostic(
                        "continuity_downgraded",
                        "supplied neighboring normals do not agree with the planar patch normal; achieved G0",
                        "warning",
                    )
                )
        else:
            diagnostics.append(
                Diagnostic(
                    "continuity_downgraded",
                    "tangent continuity needs a planar boundary and one compatible adjacent normal per boundary point; achieved G0",
                    "warning",
                )
            )
    elif requested == "G2":
        diagnostics.append(
            Diagnostic(
                "continuity_unsupported",
                "curvature continuity is not supported by the discrete patch implementation; achieved G0",
                "warning",
            )
        )
    mesh = Mesh(vertices=vertices, triangles=triangles)
    surface = Surface(mesh, name, tuple(diagnostics))
    return PatchResult(surface, planar, requested, achieved, maximum_deviation, tuple(diagnostics))


def thicken_surface(
    surface: Surface | Mesh,
    thickness: float,
    *,
    side: ThicknessSide = "outward",
    tolerance: float = 1e-6,
    name: str = "thickened",
) -> ThickenResult:
    """Offset a triangulated open surface and close its boundary side walls."""
    if thickness <= 0:
        raise ValueError("thickness must be positive")
    if tolerance <= 0:
        raise ValueError("tolerance must be positive")
    if side not in ("inward", "outward", "two-sided"):
        raise ValueError(f"unknown thickness side: {side!r}")
    source = surface.mesh if isinstance(surface, Surface) else surface
    if not source.vertices or not source.triangles:
        raise ValueError("cannot thicken an empty surface")
    source_topology = source.topology(tolerance)
    diagnostics: list[Diagnostic] = []
    if source_topology.nonmanifold_edges:
        diagnostics.append(
            Diagnostic(
                "nonmanifold_source",
                "source contains nonmanifold edges; thickness result is not accepted as a solid",
                entity_ids=tuple(f"{left}:{right}" for left, right in source_topology.nonmanifold_edges),
            )
        )
    normals = _vertex_normals(source)
    if side == "outward":
        lower_distance, upper_distance = 0.0, thickness
    elif side == "inward":
        lower_distance, upper_distance = -thickness, 0.0
    else:
        lower_distance, upper_distance = -thickness / 2.0, thickness / 2.0
    lower = tuple(add(vertex, mul(normals[index], lower_distance)) for index, vertex in enumerate(source.vertices))
    upper = tuple(add(vertex, mul(normals[index], upper_distance)) for index, vertex in enumerate(source.vertices))
    offset = len(source.vertices)
    triangles: list[tuple[int, int, int]] = [(c, b, a) for a, b, c in source.triangles]
    triangles.extend((a + offset, b + offset, c + offset) for a, b, c in source.triangles)
    for left, right in _oriented_free_edges(source):
        triangles.append((left, right, right + offset))
        triangles.append((left, right + offset, left + offset))
    mesh = Mesh(vertices=(*lower, *upper), triangles=tuple(triangles))
    topology = mesh.topology(tolerance)
    if not topology.watertight:
        diagnostics.append(_topology_diagnostic(topology, "thickened result is not watertight"))
    conversion = _convert_closed_mesh(mesh, tolerance, topology.watertight)
    diagnostics.extend(conversion.diagnostics)
    result_surface = Surface(mesh, name, tuple(diagnostics))
    return ThickenResult(result_surface, thickness, side, topology, conversion, tuple(diagnostics))


def stitch_surfaces(
    surfaces: Sequence[Surface | Mesh],
    *,
    tolerance: float,
    name: str = "stitched",
) -> StitchResult:
    """Merge coincident vertices and return explicit post-stitch topology proof."""
    if tolerance <= 0:
        raise ValueError("tolerance must be positive")
    if not surfaces:
        raise ValueError("at least one surface is required")
    merged: list[Point3] = []
    triangles: list[tuple[int, int, int]] = []
    merged_count = 0
    diagnostics: list[Diagnostic] = []
    for item in surfaces:
        mesh = item.mesh if isinstance(item, Surface) else item
        remap: dict[int, int] = {}
        for old_index, vertex in enumerate(mesh.vertices):
            match = next((index for index, existing in enumerate(merged) if distance(vertex, existing) <= tolerance), None)
            if match is None:
                remap[old_index] = len(merged)
                merged.append(vertex)
            else:
                remap[old_index] = match
                merged_count += 1
        for triangle in mesh.triangles:
            remapped = tuple(remap[index] for index in triangle)
            if len(set(remapped)) < 3:
                diagnostics.append(
                    Diagnostic(
                        "collapsed_face",
                        "stitch tolerance collapsed a triangle",
                        "warning",
                    )
                )
            else:
                triangles.append(remapped)  # type: ignore[arg-type]
    mesh = Mesh(vertices=tuple(merged), triangles=tuple(triangles))
    topology = mesh.topology(tolerance)
    gaps = _remaining_gap_sizes(mesh, topology.free_edges)
    if topology.free_edges:
        diagnostics.append(_topology_diagnostic(topology, "stitch left free edges"))
    if topology.orientation_conflicts:
        diagnostics.append(
            Diagnostic(
                "orientation_conflict",
                "stitched faces use the same direction along a shared edge",
                entity_ids=tuple(f"{left}:{right}" for left, right in topology.orientation_conflicts),
            )
        )
    if topology.nonmanifold_edges:
        diagnostics.append(
            Diagnostic(
                "nonmanifold_stitch",
                "more than two stitched faces share an edge",
                entity_ids=tuple(f"{left}:{right}" for left, right in topology.nonmanifold_edges),
            )
        )
    conversion = _convert_closed_mesh(mesh, tolerance, topology.watertight)
    diagnostics.extend(conversion.diagnostics)
    if conversion.brep is not None and conversion.closed_valid:
        solid_status: Literal["brep_solid", "mesh_watertight", "open", "invalid"] = "brep_solid"
    elif topology.watertight:
        solid_status = "mesh_watertight"
    elif topology.nonmanifold_edges or topology.orientation_conflicts:
        solid_status = "invalid"
    else:
        solid_status = "open"
    proof = StitchProof(
        tolerance=tolerance,
        merged_vertex_count=merged_count,
        free_edges=topology.free_edges,
        gap_sizes=gaps,
        orientation_conflicts=topology.orientation_conflicts,
        nonmanifold_edges=topology.nonmanifold_edges,
        connected_components=topology.connected_components,
        watertight=topology.watertight,
        solid_status=solid_status,
    )
    result_surface = Surface(mesh, name, tuple(diagnostics))
    return StitchResult(result_surface, proof, conversion, tuple(diagnostics))


# Ergonomic tool aliases matching the user-facing operation names.
thicken = thicken_surface
patch = patch_surface
stitch = stitch_surfaces


def _boundary_plane(points: Sequence[Point3], tolerance: float) -> tuple[Point3, Point3]:
    origin = points[0]
    for left in range(1, len(points) - 1):
        for right in range(left + 1, len(points)):
            candidate = cross(sub(points[left], origin), sub(points[right], origin))
            if norm(candidate) > tolerance * tolerance:
                return origin, normalized(candidate)
    raise ValueError("patch boundary points are collinear")


def _continuity_label(value: Continuity) -> Literal["G0", "G1", "G2"]:
    labels = {"position": "G0", "tangent": "G1", "curvature": "G2", "G0": "G0", "G1": "G1", "G2": "G2"}
    try:
        return labels[value]  # type: ignore[return-value]
    except KeyError as exc:
        raise ValueError(f"unknown continuity: {value!r}") from exc


def _vertex_normals(mesh: Mesh) -> tuple[Point3, ...]:
    accumulated = [(0.0, 0.0, 0.0) for _ in mesh.vertices]
    for a, b, c in mesh.triangles:
        face_normal = cross(sub(mesh.vertices[b], mesh.vertices[a]), sub(mesh.vertices[c], mesh.vertices[a]))
        for index in (a, b, c):
            accumulated[index] = add(accumulated[index], face_normal)
    return tuple(normalized(value) for value in accumulated)


def _oriented_free_edges(mesh: Mesh) -> tuple[tuple[int, int], ...]:
    uses: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for a, b, c in mesh.triangles:
        for left, right in ((a, b), (b, c), (c, a)):
            uses.setdefault(tuple(sorted((left, right))), []).append((left, right))
    return tuple(value[0] for _, value in sorted(uses.items()) if len(value) == 1)


def _remaining_gap_sizes(mesh: Mesh, free_edges: Sequence[tuple[int, int]]) -> tuple[float, ...]:
    if len(free_edges) < 2:
        return tuple(distance(mesh.vertices[left], mesh.vertices[right]) for left, right in free_edges)
    gaps: list[float] = []
    for index, edge in enumerate(free_edges):
        candidates = free_edges[index + 1 :]
        if not candidates:
            continue
        first = (mesh.vertices[edge[0]], mesh.vertices[edge[1]])
        gap = min(
            min(
                max(distance(first[0], mesh.vertices[candidate[0]]), distance(first[1], mesh.vertices[candidate[1]])),
                max(distance(first[0], mesh.vertices[candidate[1]]), distance(first[1], mesh.vertices[candidate[0]])),
            )
            for candidate in candidates
        )
        gaps.append(gap)
    return tuple(sorted(gaps, reverse=True))


def _topology_diagnostic(topology: TopologyReport, message: str) -> Diagnostic:
    ids = tuple(
        f"{left}:{right}"
        for left, right in (*topology.free_edges, *topology.nonmanifold_edges, *topology.orientation_conflicts)
    )
    return Diagnostic("topology_not_watertight", message, entity_ids=ids)


def _convert_closed_mesh(mesh: Mesh, tolerance: float, closed_valid: bool) -> ConversionResult:
    if not closed_valid:
        return ConversionResult(
            mesh,
            None,
            None,
            tolerance,
            0.0,
            False,
            (Diagnostic("brep_requires_closed_manifold", "BREP conversion skipped because topology proof failed"),),
        )
    try:
        import cadquery as cq  # type: ignore[import-not-found]
    except ImportError:
        return ConversionResult(
            mesh,
            None,
            None,
            tolerance,
            0.0,
            True,
            (Diagnostic("cadquery_unavailable", "CadQuery is not installed; watertight mesh is available", "warning"),),
        )
    try:
        faces = []
        for triangle in mesh.triangles:
            points = [cq.Vector(*mesh.vertices[index]) for index in triangle]
            faces.append(cq.Face.makeFromWires(cq.Wire.makePolygon([*points, points[0]])))
        solid = cq.Solid.makeSolid(cq.Shell.makeShell(faces))
        if not solid.isValid():
            return ConversionResult(
                mesh,
                None,
                "CadQuery/OCP faceted shell",
                tolerance,
                0.0,
                False,
                (Diagnostic("cadquery_invalid_solid", "CadQuery rejected the stitched shell"),),
            )
        return ConversionResult(mesh, solid, "CadQuery/OCP faceted shell", tolerance, 0.0, True)
    except Exception as exc:  # Backend-specific OCP exceptions have no stable common base.
        return ConversionResult(
            mesh,
            None,
            "CadQuery/OCP faceted shell",
            tolerance,
            0.0,
            False,
            (Diagnostic("cadquery_conversion_failed", f"CadQuery conversion failed: {exc}"),),
        )


__all__ = [
    "PatchResult",
    "StitchProof",
    "StitchResult",
    "Surface",
    "ThickenResult",
    "patch",
    "patch_surface",
    "stitch",
    "stitch_surfaces",
    "thicken",
    "thicken_surface",
]
