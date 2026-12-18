"""Persistent control-cage sculpting and transactional form editing.

This is a Catmull--Clark style subdivision implementation, not a T-Spline
compatibility layer.  The control cage remains the source of truth and all
derived mesh/BREP artifacts report their approximation tolerance.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from math import cos, exp, pi, sin
from typing import Literal, Mapping, Sequence

from .geometry import (
    ConversionResult,
    Diagnostic,
    Mesh,
    Point3,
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

SelectionKind = Literal["vertex", "edge", "face", "region"]
FalloffKind = Literal["none", "linear", "smooth", "gaussian"]


@dataclass(frozen=True, slots=True)
class CageVertex:
    id: str
    position: Point3


@dataclass(frozen=True, slots=True)
class CageEdge:
    id: str
    vertices: tuple[str, str]
    crease_weight: float = 0.0
    boundary_weight: float = 0.0

    def __post_init__(self) -> None:
        if self.vertices[0] == self.vertices[1]:
            raise ValueError("an edge must have two distinct vertices")
        if not 0.0 <= self.crease_weight <= 1.0:
            raise ValueError("crease_weight must be in [0, 1]")
        if not 0.0 <= self.boundary_weight <= 1.0:
            raise ValueError("boundary_weight must be in [0, 1]")


@dataclass(frozen=True, slots=True)
class CageFace:
    id: str
    vertices: tuple[str, ...]

    def __post_init__(self) -> None:
        if len(self.vertices) < 3 or len(set(self.vertices)) != len(self.vertices):
            raise ValueError("a face requires at least three distinct vertices")


@dataclass(frozen=True, slots=True)
class Symmetry:
    axis: Literal["x", "y", "z"]
    origin: float = 0.0
    tolerance: float = 1e-7

    @property
    def axis_index(self) -> int:
        return {"x": 0, "y": 1, "z": 2}[self.axis]

    def mirror(self, position: Point3) -> Point3:
        values = list(position)
        axis = self.axis_index
        values[axis] = 2.0 * self.origin - values[axis]
        return point3(values)


@dataclass(frozen=True, slots=True)
class Selection:
    kind: SelectionKind
    ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.ids:
            raise ValueError("selection cannot be empty")


@dataclass(frozen=True, slots=True)
class EditResult:
    applied: bool
    rolled_back: bool
    transaction_id: str
    affected_vertex_ids: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]


@dataclass(slots=True)
class ControlCage:
    vertices: dict[str, CageVertex]
    edges: dict[str, CageEdge]
    faces: dict[str, CageFace]
    closed: bool
    subdivision_level: int = 2
    symmetry: Symmetry | None = None
    _undo: list[str] = field(default_factory=list, repr=False)
    _transaction_counter: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        if self.subdivision_level < 0 or self.subdivision_level > 6:
            raise ValueError("subdivision_level must be between 0 and 6")
        missing = {
            vertex_id
            for face in self.faces.values()
            for vertex_id in face.vertices
            if vertex_id not in self.vertices
        }
        if missing:
            raise ValueError(f"faces reference missing vertices: {sorted(missing)!r}")
        for edge in self.edges.values():
            if any(vertex_id not in self.vertices for vertex_id in edge.vertices):
                raise ValueError(f"edge {edge.id!r} references a missing vertex")

    @classmethod
    def from_faces(
        cls,
        positions: Sequence[Sequence[float]],
        faces: Sequence[Sequence[int]],
        *,
        closed: bool | None = None,
        subdivision_level: int = 2,
        symmetry: Symmetry | None = None,
        vertex_ids: Sequence[str] | None = None,
        crease_edges: Mapping[tuple[int, int], float] | None = None,
        boundary_weight: float = 1.0,
    ) -> ControlCage:
        ids = tuple(vertex_ids or (f"v{index:04d}" for index in range(len(positions))))
        if len(ids) != len(positions) or len(set(ids)) != len(ids):
            raise ValueError("vertex_ids must be unique and match positions")
        vertices = {
            vertex_id: CageVertex(vertex_id, point3(position))
            for vertex_id, position in zip(ids, positions, strict=True)
        }
        cage_faces: dict[str, CageFace] = {}
        edge_uses: dict[tuple[int, int], int] = {}
        for face_index, indices in enumerate(faces):
            if len(indices) < 3 or min(indices) < 0 or max(indices) >= len(ids):
                raise ValueError(f"invalid face indices: {tuple(indices)!r}")
            cage_faces[f"f{face_index:04d}"] = CageFace(
                f"f{face_index:04d}", tuple(ids[index] for index in indices)
            )
            for left, right in zip(indices, (*indices[1:], indices[0]), strict=True):
                key = tuple(sorted((left, right)))
                edge_uses[key] = edge_uses.get(key, 0) + 1
        cage_edges: dict[str, CageEdge] = {}
        for left, right in sorted(edge_uses):
            pair = (ids[left], ids[right])
            edge_id = _edge_id(*pair)
            crease = float((crease_edges or {}).get((left, right), (crease_edges or {}).get((right, left), 0.0)))
            cage_edges[edge_id] = CageEdge(
                edge_id,
                tuple(sorted(pair)),
                crease,
                boundary_weight if edge_uses[(left, right)] == 1 else 0.0,
            )
        inferred_closed = bool(edge_uses) and all(count == 2 for count in edge_uses.values())
        if closed is True and not inferred_closed:
            raise ValueError("closed=True requires every cage edge to have exactly two incident faces")
        return cls(
            vertices=vertices,
            edges=cage_edges,
            faces=cage_faces,
            closed=inferred_closed if closed is None else closed,
            subdivision_level=subdivision_level,
            symmetry=symmetry,
        )

    def serialize(self) -> str:
        """Return canonical JSON; ordering is independent of dict insertion order."""
        payload = {
            "closed": self.closed,
            "subdivision_level": self.subdivision_level,
            "symmetry": (
                None
                if self.symmetry is None
                else {
                    "axis": self.symmetry.axis,
                    "origin": self.symmetry.origin,
                    "tolerance": self.symmetry.tolerance,
                }
            ),
            "vertices": [
                {"id": item.id, "position": list(item.position)}
                for item in sorted(self.vertices.values(), key=lambda item: item.id)
            ],
            "edges": [
                {
                    "id": item.id,
                    "vertices": list(item.vertices),
                    "crease_weight": item.crease_weight,
                    "boundary_weight": item.boundary_weight,
                }
                for item in sorted(self.edges.values(), key=lambda item: item.id)
            ],
            "faces": [
                {"id": item.id, "vertices": list(item.vertices)}
                for item in sorted(self.faces.values(), key=lambda item: item.id)
            ],
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)

    @classmethod
    def deserialize(cls, payload: str) -> ControlCage:
        raw = json.loads(payload)
        symmetry = None if raw["symmetry"] is None else Symmetry(**raw["symmetry"])
        return cls(
            vertices={
                item["id"]: CageVertex(item["id"], point3(item["position"]))
                for item in raw["vertices"]
            },
            edges={
                item["id"]: CageEdge(
                    item["id"],
                    tuple(item["vertices"]),
                    item["crease_weight"],
                    item["boundary_weight"],
                )
                for item in raw["edges"]
            },
            faces={
                item["id"]: CageFace(item["id"], tuple(item["vertices"]))
                for item in raw["faces"]
            },
            closed=raw["closed"],
            subdivision_level=raw["subdivision_level"],
            symmetry=symmetry,
        )

    def clone(self) -> ControlCage:
        return self.deserialize(self.serialize())

    def _edge_faces(self) -> dict[str, tuple[str, ...]]:
        edge_faces: dict[str, list[str]] = {edge_id: [] for edge_id in self.edges}
        for face in self.faces.values():
            for left, right in _face_pairs(face.vertices):
                edge_id = _edge_id(left, right)
                if edge_id in edge_faces:
                    edge_faces[edge_id].append(face.id)
        return {key: tuple(value) for key, value in edge_faces.items()}

    def refine_once(self, level: int = 1) -> ControlCage:
        """Apply one deterministic Catmull--Clark-style refinement step."""
        edge_faces = self._edge_faces()
        face_points = {
            face.id: average(self.vertices[vertex_id].position for vertex_id in face.vertices)
            for face in self.faces.values()
        }
        edge_points: dict[str, Point3] = {}
        for edge in self.edges.values():
            endpoints = tuple(self.vertices[vertex_id].position for vertex_id in edge.vertices)
            midpoint = average(endpoints)
            adjacent = edge_faces[edge.id]
            if len(adjacent) == 2:
                smooth = average((*endpoints, *(face_points[face_id] for face_id in adjacent)))
            else:
                smooth = midpoint
            sharpness = max(edge.crease_weight, edge.boundary_weight if len(adjacent) == 1 else 0.0)
            edge_points[edge.id] = add(mul(smooth, 1.0 - sharpness), mul(midpoint, sharpness))

        vertex_faces: dict[str, list[str]] = {vertex_id: [] for vertex_id in self.vertices}
        vertex_edges: dict[str, list[CageEdge]] = {vertex_id: [] for vertex_id in self.vertices}
        for face in self.faces.values():
            for vertex_id in face.vertices:
                vertex_faces[vertex_id].append(face.id)
        for edge in self.edges.values():
            for vertex_id in edge.vertices:
                vertex_edges[vertex_id].append(edge)

        vertex_points: dict[str, Point3] = {}
        for vertex_id, vertex in self.vertices.items():
            incident_edges = vertex_edges[vertex_id]
            sharp_neighbors = [
                self.vertices[next(item for item in edge.vertices if item != vertex_id)].position
                for edge in incident_edges
                if edge.crease_weight >= 0.5 or len(edge_faces[edge.id]) == 1
            ]
            if len(sharp_neighbors) >= 2:
                crease_point = add(mul(vertex.position, 0.75), mul(average(sharp_neighbors[:2]), 0.25))
            else:
                crease_point = vertex.position
            count = len(incident_edges)
            if count and vertex_faces[vertex_id]:
                face_average = average(face_points[face_id] for face_id in vertex_faces[vertex_id])
                edge_mid_average = average(
                    average(self.vertices[item].position for item in edge.vertices)
                    for edge in incident_edges
                )
                smooth = mul(
                    add(add(face_average, mul(edge_mid_average, 2.0)), mul(vertex.position, count - 3.0)),
                    1.0 / count,
                )
            else:
                smooth = vertex.position
            sharpness = max(
                (max(edge.crease_weight, edge.boundary_weight) for edge in incident_edges),
                default=0.0,
            )
            vertex_points[vertex_id] = add(mul(smooth, 1.0 - sharpness), mul(crease_point, sharpness))

        new_positions: list[Point3] = []
        new_ids: list[str] = []
        for vertex_id in sorted(vertex_points):
            new_ids.append(f"r{level}:v:{vertex_id}")
            new_positions.append(vertex_points[vertex_id])
        for edge_id in sorted(edge_points):
            new_ids.append(f"r{level}:e:{edge_id}")
            new_positions.append(edge_points[edge_id])
        for face_id in sorted(face_points):
            new_ids.append(f"r{level}:f:{face_id}")
            new_positions.append(face_points[face_id])
        index = {vertex_id: position for position, vertex_id in enumerate(new_ids)}
        new_faces: list[tuple[int, int, int, int]] = []
        crease_edges: dict[tuple[int, int], float] = {}
        for face in sorted(self.faces.values(), key=lambda item: item.id):
            pairs = _face_pairs(face.vertices)
            for corner, vertex_id in enumerate(face.vertices):
                previous_edge = _edge_id(*pairs[corner - 1])
                next_edge = _edge_id(*pairs[corner])
                quad = (
                    index[f"r{level}:v:{vertex_id}"],
                    index[f"r{level}:e:{next_edge}"],
                    index[f"r{level}:f:{face.id}"],
                    index[f"r{level}:e:{previous_edge}"],
                )
                new_faces.append(quad)
                for refined_edge, source_edge in ((quad[:2], next_edge), ((quad[3], quad[0]), previous_edge)):
                    source = self.edges[source_edge]
                    if source.crease_weight:
                        crease_edges[tuple(refined_edge)] = source.crease_weight
        return ControlCage.from_faces(
            new_positions,
            new_faces,
            closed=self.closed,
            subdivision_level=0,
            symmetry=None,
            vertex_ids=new_ids,
            crease_edges=crease_edges,
            boundary_weight=1.0,
        )

    def refined(self, level: int | None = None) -> ControlCage:
        count = self.subdivision_level if level is None else level
        if count < 0 or count > 6:
            raise ValueError("refinement level must be between 0 and 6")
        result = self.clone()
        result.subdivision_level = 0
        for current_level in range(1, count + 1):
            result = result.refine_once(current_level)
        return result

    def to_mesh(self, level: int | None = None) -> Mesh:
        cage = self.refined(level)
        ordered_vertices = sorted(cage.vertices.values(), key=lambda item: item.id)
        indices = {vertex.id: index for index, vertex in enumerate(ordered_vertices)}
        triangles: list[tuple[int, int, int]] = []
        for face in sorted(cage.faces.values(), key=lambda item: item.id):
            root = indices[face.vertices[0]]
            for offset in range(1, len(face.vertices) - 1):
                triangles.append((root, indices[face.vertices[offset]], indices[face.vertices[offset + 1]]))
        return Mesh(
            vertices=tuple(vertex.position for vertex in ordered_vertices),
            triangles=tuple(triangles),
            vertex_ids=tuple(vertex.id for vertex in ordered_vertices),
        )

    def convert(self, *, tolerance: float = 1e-3, level: int | None = None) -> ConversionResult:
        if tolerance <= 0:
            raise ValueError("tolerance must be positive")
        actual_level = self.subdivision_level if level is None else level
        mesh = self.to_mesh(actual_level)
        topology = mesh.topology(tolerance)
        diagnostics: list[Diagnostic] = []
        if not self.closed or not topology.watertight:
            diagnostics.append(
                Diagnostic(
                    "brep_requires_closed_manifold",
                    "BREP solid conversion requires a closed, consistently oriented manifold mesh",
                    entity_ids=tuple(f"{left}:{right}" for left, right in topology.free_edges),
                )
            )
            return ConversionResult(mesh, None, None, tolerance, _approximation_error(mesh, actual_level), False, tuple(diagnostics))
        try:
            import cadquery as cq  # type: ignore[import-not-found]
        except ImportError:
            diagnostics.append(
                Diagnostic("cadquery_unavailable", "CadQuery is not installed; renderable mesh is available", "warning")
            )
            return ConversionResult(mesh, None, None, tolerance, _approximation_error(mesh, actual_level), True, tuple(diagnostics))
        try:
            faces = []
            for triangle in mesh.triangles:
                points = [cq.Vector(*mesh.vertices[index]) for index in triangle]
                wire = cq.Wire.makePolygon([*points, points[0]])
                faces.append(cq.Face.makeFromWires(wire))
            shell = cq.Shell.makeShell(faces)
            solid = cq.Solid.makeSolid(shell)
            valid = bool(solid.isValid())
            if not valid:
                diagnostics.append(Diagnostic("cadquery_invalid_solid", "CadQuery rejected the faceted shell as an invalid solid"))
                solid = None
            return ConversionResult(
                mesh,
                solid,
                "CadQuery/OCP faceted shell",
                tolerance,
                _approximation_error(mesh, actual_level),
                valid,
                tuple(diagnostics),
            )
        except Exception as exc:  # CAD kernels can raise several backend-specific types.
            diagnostics.append(Diagnostic("cadquery_conversion_failed", f"CadQuery conversion failed: {exc}"))
            return ConversionResult(mesh, None, "CadQuery/OCP faceted shell", tolerance, _approximation_error(mesh, actual_level), False, tuple(diagnostics))

    def diagnose(self, *, tolerance: float = 1e-8) -> tuple[Diagnostic, ...]:
        diagnostics: list[Diagnostic] = []
        edge_faces = self._edge_faces()
        for edge_id, adjacent in edge_faces.items():
            if len(adjacent) > 2:
                diagnostics.append(Diagnostic("nonmanifold_edge", "More than two faces share an edge", entity_ids=(edge_id,)))
        mesh = self.to_mesh(0)
        for face_index in mesh.topology(tolerance).degenerate_faces:
            diagnostics.append(Diagnostic("degenerate_face", "Face has near-zero area", entity_ids=(f"face:{face_index}",)))
        intersecting = _self_intersections(mesh, tolerance)
        for first, second in intersecting:
            diagnostics.append(
                Diagnostic(
                    "self_intersection",
                    "Non-adjacent cage faces intersect",
                    entity_ids=(f"triangle:{first}", f"triangle:{second}"),
                )
            )
        return tuple(diagnostics)

    def undo(self) -> bool:
        if not self._undo:
            return False
        restored = self.deserialize(self._undo.pop())
        self.vertices = restored.vertices
        self.edges = restored.edges
        self.faces = restored.faces
        self.closed = restored.closed
        self.subdivision_level = restored.subdivision_level
        self.symmetry = restored.symmetry
        return True


def form_sculpt(
    positions: Sequence[Sequence[float]],
    faces: Sequence[Sequence[int]],
    **kwargs: object,
) -> ControlCage:
    """Create a persistent subdivision control cage from indexed polygons."""
    return ControlCage.from_faces(positions, faces, **kwargs)


def edit_form(
    cage: ControlCage,
    selection: Selection,
    *,
    translation: Sequence[float] | None = None,
    rotation_degrees: float | None = None,
    rotation_axis: Sequence[float] = (0.0, 0.0, 1.0),
    origin: Sequence[float] = (0.0, 0.0, 0.0),
    scale: float | Sequence[float] | None = None,
    crease_weight: float | None = None,
    falloff: FalloffKind = "none",
    falloff_steps: int = 0,
    rollback_on_invalid: bool = True,
) -> EditResult:
    """Apply one undoable edit transaction and validate before accepting it."""
    snapshot = cage.serialize()
    symmetry_pairs = _symmetry_pairs(cage)
    cage._transaction_counter += 1
    transaction_id = f"edit-{cage._transaction_counter:06d}"
    selected = _selection_vertices(cage, selection)
    weights = _falloff_weights(cage, selected, falloff, falloff_steps)
    if translation is None and rotation_degrees is None and scale is None and crease_weight is None:
        raise ValueError("an edit must specify a transform or crease_weight")
    pivot = point3(origin)
    translation_vector = point3(translation) if translation is not None else None
    axis = normalized(point3(rotation_axis))
    if isinstance(scale, Sequence) and not isinstance(scale, (str, bytes)):
        scale_vector = point3(scale)
    elif scale is not None:
        scale_vector = (float(scale), float(scale), float(scale))
    else:
        scale_vector = None

    for vertex_id, weight in weights.items():
        position = cage.vertices[vertex_id].position
        transformed = position
        if scale_vector is not None:
            relative = sub(transformed, pivot)
            target = add(pivot, tuple(relative[index] * scale_vector[index] for index in range(3)))  # type: ignore[arg-type]
            transformed = add(position, mul(sub(target, position), weight))
        if rotation_degrees is not None:
            target = add(pivot, _rotate(sub(transformed, pivot), axis, rotation_degrees * pi / 180.0))
            transformed = add(transformed, mul(sub(target, transformed), weight))
        if translation_vector is not None:
            transformed = add(transformed, mul(translation_vector, weight))
        cage.vertices[vertex_id] = CageVertex(vertex_id, transformed)

    if cage.symmetry is not None:
        _enforce_symmetry(cage, selected, symmetry_pairs)
    if crease_weight is not None:
        if not 0.0 <= crease_weight <= 1.0:
            raise ValueError("crease_weight must be in [0, 1]")
        edge_ids = _selection_edges(cage, selection)
        for edge_id in edge_ids:
            edge = cage.edges[edge_id]
            cage.edges[edge_id] = CageEdge(edge.id, edge.vertices, crease_weight, edge.boundary_weight)

    diagnostics = cage.diagnose()
    invalid = any(item.severity == "error" for item in diagnostics)
    if invalid and rollback_on_invalid:
        restored = cage.deserialize(snapshot)
        cage.vertices = restored.vertices
        cage.edges = restored.edges
        cage.faces = restored.faces
        cage.closed = restored.closed
        cage.subdivision_level = restored.subdivision_level
        cage.symmetry = restored.symmetry
        return EditResult(False, True, transaction_id, tuple(sorted(weights)), diagnostics)
    cage._undo.append(snapshot)
    return EditResult(True, False, transaction_id, tuple(sorted(weights)), diagnostics)


def _edge_id(left: str, right: str) -> str:
    first, second = sorted((left, right))
    return f"e:{first}|{second}"


def _face_pairs(vertices: Sequence[str]) -> tuple[tuple[str, str], ...]:
    return tuple(zip(vertices, (*vertices[1:], vertices[0]), strict=True))


def _selection_vertices(cage: ControlCage, selection: Selection) -> set[str]:
    if selection.kind == "vertex":
        result = set(selection.ids)
        unknown = result - cage.vertices.keys()
    elif selection.kind == "edge":
        unknown = set(selection.ids) - cage.edges.keys()
        result = {vertex_id for edge_id in selection.ids if edge_id in cage.edges for vertex_id in cage.edges[edge_id].vertices}
    else:
        unknown = set(selection.ids) - cage.faces.keys()
        face_ids = set(selection.ids)
        if selection.kind == "region":
            face_ids = _face_region(cage, face_ids)
        result = {vertex_id for face_id in face_ids if face_id in cage.faces for vertex_id in cage.faces[face_id].vertices}
    if unknown:
        raise KeyError(f"unknown {selection.kind} IDs: {sorted(unknown)!r}")
    return result


def _selection_edges(cage: ControlCage, selection: Selection) -> set[str]:
    if selection.kind == "edge":
        unknown = set(selection.ids) - cage.edges.keys()
        if unknown:
            raise KeyError(f"unknown edge IDs: {sorted(unknown)!r}")
        return set(selection.ids)
    vertices = _selection_vertices(cage, selection)
    return {edge_id for edge_id, edge in cage.edges.items() if set(edge.vertices) <= vertices}


def _face_region(cage: ControlCage, seeds: set[str]) -> set[str]:
    edge_faces = cage._edge_faces()
    neighbors: dict[str, set[str]] = {face_id: set() for face_id in cage.faces}
    for edge_id, face_ids in edge_faces.items():
        if cage.edges[edge_id].crease_weight > 0.0:
            continue
        for left in face_ids:
            neighbors[left].update(right for right in face_ids if right != left)
    reached = set(seeds)
    queue = deque(seeds)
    while queue:
        for neighbor in neighbors[queue.popleft()] - reached:
            reached.add(neighbor)
            queue.append(neighbor)
    return reached


def _falloff_weights(
    cage: ControlCage,
    selected: set[str],
    kind: FalloffKind,
    steps: int,
) -> dict[str, float]:
    if steps < 0:
        raise ValueError("falloff_steps cannot be negative")
    weights = {vertex_id: 1.0 for vertex_id in selected}
    if kind == "none" or steps == 0:
        return weights
    adjacency: dict[str, set[str]] = {vertex_id: set() for vertex_id in cage.vertices}
    for edge in cage.edges.values():
        left, right = edge.vertices
        adjacency[left].add(right)
        adjacency[right].add(left)
    distances = {vertex_id: 0 for vertex_id in selected}
    queue = deque(selected)
    while queue:
        current = queue.popleft()
        if distances[current] >= steps:
            continue
        for neighbor in adjacency[current]:
            if neighbor not in distances:
                distances[neighbor] = distances[current] + 1
                queue.append(neighbor)
    for vertex_id, step in distances.items():
        ratio = step / (steps + 1.0)
        if kind == "linear":
            weights[vertex_id] = 1.0 - ratio
        elif kind == "smooth":
            weights[vertex_id] = 1.0 - (ratio * ratio * (3.0 - 2.0 * ratio))
        elif kind == "gaussian":
            weights[vertex_id] = exp(-4.0 * ratio * ratio)
        else:
            raise ValueError(f"unknown falloff kind: {kind!r}")
    return weights


def _rotate(vector: Point3, axis: Point3, radians: float) -> Point3:
    return add(
        add(mul(vector, cos(radians)), mul(cross(axis, vector), sin(radians))),
        mul(axis, dot(axis, vector) * (1.0 - cos(radians))),
    )


def _symmetry_pairs(cage: ControlCage) -> dict[str, str]:
    if cage.symmetry is None:
        return {}
    symmetry = cage.symmetry
    result: dict[str, str] = {}
    vertices = tuple(cage.vertices.values())
    for vertex in vertices:
        expected = symmetry.mirror(vertex.position)
        candidates = [
            candidate
            for candidate in vertices
            if candidate.id != vertex.id
            and distance(candidate.position, expected) <= symmetry.tolerance
        ]
        if candidates:
            result[vertex.id] = min(candidates, key=lambda item: item.id).id
    return result


def _enforce_symmetry(
    cage: ControlCage,
    selected: set[str],
    pairs: Mapping[str, str],
) -> None:
    assert cage.symmetry is not None
    symmetry = cage.symmetry
    original = list(cage.vertices.values())
    handled: set[str] = set()
    for vertex in sorted(original, key=lambda item: item.id):
        if vertex.id in handled:
            continue
        position = cage.vertices[vertex.id].position
        if abs(position[symmetry.axis_index] - symmetry.origin) <= symmetry.tolerance:
            values = list(position)
            values[symmetry.axis_index] = symmetry.origin
            cage.vertices[vertex.id] = CageVertex(vertex.id, point3(values))
            handled.add(vertex.id)
            continue
        partner_id = pairs.get(vertex.id)
        if partner_id is None:
            continue
        source_id, target_id = (vertex.id, partner_id)
        if partner_id in selected and vertex.id not in selected:
            source_id, target_id = partner_id, vertex.id
        cage.vertices[target_id] = CageVertex(target_id, symmetry.mirror(cage.vertices[source_id].position))
        handled.update((vertex.id, partner_id))


def _approximation_error(mesh: Mesh, level: int) -> float:
    if not mesh.vertices:
        return 0.0
    lower, upper = mesh.bounds()
    # Conservative scale indicator, not a kernel-certified Hausdorff bound.
    return norm(sub(upper, lower)) / (2.0 ** max(level + 1, 1))


def _self_intersections(mesh: Mesh, tolerance: float) -> tuple[tuple[int, int], ...]:
    intersections: list[tuple[int, int]] = []
    for first_index, first in enumerate(mesh.triangles):
        first_points = tuple(mesh.vertices[index] for index in first)
        first_bounds = _triangle_bounds(first_points)
        for second_index in range(first_index + 1, len(mesh.triangles)):
            second = mesh.triangles[second_index]
            if set(first) & set(second):
                continue
            second_points = tuple(mesh.vertices[index] for index in second)
            if not _bounds_overlap(first_bounds, _triangle_bounds(second_points), tolerance):
                continue
            if any(
                _segment_triangle(start, end, second_points, tolerance)
                for start, end in zip(first_points, (*first_points[1:], first_points[0]), strict=True)
            ) or any(
                _segment_triangle(start, end, first_points, tolerance)
                for start, end in zip(second_points, (*second_points[1:], second_points[0]), strict=True)
            ):
                intersections.append((first_index, second_index))
    return tuple(intersections)


def _triangle_bounds(points: Sequence[Point3]) -> tuple[Point3, Point3]:
    return (
        tuple(min(point[axis] for point in points) for axis in range(3)),  # type: ignore[return-value]
        tuple(max(point[axis] for point in points) for axis in range(3)),  # type: ignore[return-value]
    )


def _bounds_overlap(
    first: tuple[Point3, Point3], second: tuple[Point3, Point3], tolerance: float
) -> bool:
    return all(first[0][axis] <= second[1][axis] + tolerance and second[0][axis] <= first[1][axis] + tolerance for axis in range(3))


def _segment_triangle(
    start: Point3,
    end: Point3,
    triangle: Sequence[Point3],
    tolerance: float,
) -> bool:
    direction = sub(end, start)
    edge_one = sub(triangle[1], triangle[0])
    edge_two = sub(triangle[2], triangle[0])
    normal_cross = cross(direction, edge_two)
    determinant = dot(edge_one, normal_cross)
    if abs(determinant) <= tolerance:
        return False
    inverse = 1.0 / determinant
    offset = sub(start, triangle[0])
    u = inverse * dot(offset, normal_cross)
    if u < -tolerance or u > 1.0 + tolerance:
        return False
    q = cross(offset, edge_one)
    v = inverse * dot(direction, q)
    if v < -tolerance or u + v > 1.0 + tolerance:
        return False
    parameter = inverse * dot(edge_two, q)
    return tolerance < parameter < 1.0 - tolerance


__all__ = [
    "CageEdge",
    "CageFace",
    "CageVertex",
    "ControlCage",
    "EditResult",
    "Selection",
    "Symmetry",
    "edit_form",
    "form_sculpt",
]
