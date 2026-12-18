"""Strict Gmsh MSH2 tetrahedral parser and boundary/quality calculations."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .artifacts import EngineeringBoundaryError
from .contracts import SurfaceSelector


MAX_MESH_BYTES = 64 * 1024 * 1024
MAX_MESH_NODES = 2_000_000
MAX_MESH_ELEMENTS = 4_000_000


class MeshError(EngineeringBoundaryError):
    """A mesh is malformed, degenerate, unbounded, or unsuitable for C3D4."""


Vector3 = tuple[float, float, float]
Face = tuple[int, int, int]


@dataclass(frozen=True)
class Tet:
    element_id: int
    nodes: tuple[int, int, int, int]


@dataclass(frozen=True)
class BoundaryFace:
    nodes: Face
    element_id: int
    area_mm2: float
    outward_normal: Vector3
    centroid_mm: Vector3


@dataclass(frozen=True)
class MeshStats:
    node_count: int
    element_count: int
    boundary_face_count: int
    minimum_tet_volume_mm3: float
    maximum_tet_volume_mm3: float
    minimum_quality: float
    average_quality: float

    def as_mapping(self) -> dict[str, int | float]:
        return {
            "node_count": self.node_count,
            "element_count": self.element_count,
            "boundary_face_count": self.boundary_face_count,
            "minimum_tet_volume_mm3": self.minimum_tet_volume_mm3,
            "maximum_tet_volume_mm3": self.maximum_tet_volume_mm3,
            "minimum_quality": self.minimum_quality,
            "average_quality": self.average_quality,
        }


@dataclass(frozen=True)
class TetraMesh:
    nodes: dict[int, Vector3]
    elements: tuple[Tet, ...]
    boundary_faces: tuple[BoundaryFace, ...]
    stats: MeshStats

    def select_faces(self, selector: SurfaceSelector, *, label: str) -> tuple[BoundaryFace, ...]:
        faces = tuple(
            face
            for face in self.boundary_faces
            if all(selector.matches(self.nodes[node_id]) for node_id in face.nodes)
        )
        if not selector.expected_min_faces <= len(faces) <= selector.expected_max_faces:
            raise MeshError(
                f"{label} selected {len(faces)} faces; expected "
                f"{selector.expected_min_faces}..{selector.expected_max_faces}"
            )
        return faces


def parse_msh2(path: Path, *, maximum_nodes: int) -> TetraMesh:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise MeshError("mesh output is missing") from exc
    if size <= 0 or size > MAX_MESH_BYTES:
        raise MeshError("mesh output violates its byte bound")
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise MeshError("mesh must be bounded ASCII MSH2") from exc
    sections = _sections(lines)
    mesh_format = sections.get("MeshFormat")
    if mesh_format != ["2.2 0 8"]:
        raise MeshError("only Gmsh 2.2 ASCII meshes are supported")
    nodes = _parse_nodes(sections.get("Nodes"), maximum_nodes=maximum_nodes)
    elements = _parse_elements(sections.get("Elements"), nodes)
    boundary_faces = _derive_boundary_faces(nodes, elements)
    volumes = [_signed_tet_volume(nodes, element.nodes) for element in elements]
    qualities = [_tet_quality(nodes, element.nodes, volume) for element, volume in zip(elements, volumes)]
    stats = MeshStats(
        node_count=len(nodes),
        element_count=len(elements),
        boundary_face_count=len(boundary_faces),
        minimum_tet_volume_mm3=min(volumes),
        maximum_tet_volume_mm3=max(volumes),
        minimum_quality=min(qualities),
        average_quality=sum(qualities) / len(qualities),
    )
    return TetraMesh(
        nodes=nodes,
        elements=tuple(elements),
        boundary_faces=tuple(boundary_faces),
        stats=stats,
    )


def _sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            index += 1
            continue
        if not line.startswith("$") or line.startswith("$End"):
            raise MeshError("mesh contains text outside a declared section")
        name = line[1:]
        if name in sections:
            raise MeshError("mesh contains a duplicate section")
        end_marker = f"$End{name}"
        try:
            end = next(
                position
                for position in range(index + 1, len(lines))
                if lines[position].strip() == end_marker
            )
        except StopIteration as exc:
            raise MeshError(f"mesh section {name} is unterminated") from exc
        sections[name] = [item.strip() for item in lines[index + 1 : end]]
        index = end + 1
    required = {"MeshFormat", "Nodes", "Elements"}
    if not required.issubset(sections):
        raise MeshError("mesh is missing a required MSH2 section")
    return sections


def _bounded_count(value: str, *, maximum: int, label: str) -> int:
    try:
        count = int(value)
    except ValueError as exc:
        raise MeshError(f"{label} count is invalid") from exc
    if not 1 <= count <= maximum:
        raise MeshError(f"{label} count violates its bound")
    return count


def _parse_nodes(section: list[str] | None, *, maximum_nodes: int) -> dict[int, Vector3]:
    if not section:
        raise MeshError("mesh node section is empty")
    maximum = min(maximum_nodes, MAX_MESH_NODES)
    count = _bounded_count(section[0], maximum=maximum, label="node")
    if len(section) != count + 1:
        raise MeshError("mesh node count does not match its records")
    nodes: dict[int, Vector3] = {}
    for line in section[1:]:
        fields = line.split()
        if len(fields) != 4:
            raise MeshError("mesh node record must have four fields")
        try:
            node_id = int(fields[0])
            point = tuple(float(item) for item in fields[1:])
        except ValueError as exc:
            raise MeshError("mesh node record is not numeric") from exc
        if node_id <= 0 or node_id in nodes or any(not math.isfinite(item) for item in point):
            raise MeshError("mesh node ID or coordinate is invalid")
        nodes[node_id] = point[0], point[1], point[2]
    return nodes


def _parse_elements(section: list[str] | None, nodes: dict[int, Vector3]) -> list[Tet]:
    if not section:
        raise MeshError("mesh element section is empty")
    count = _bounded_count(section[0], maximum=MAX_MESH_ELEMENTS, label="element")
    if len(section) != count + 1:
        raise MeshError("mesh element count does not match its records")
    elements: list[Tet] = []
    element_ids: set[int] = set()
    for line in section[1:]:
        fields = line.split()
        if len(fields) < 3:
            raise MeshError("mesh element record is incomplete")
        try:
            element_id, element_type, tag_count = map(int, fields[:3])
        except ValueError as exc:
            raise MeshError("mesh element header is not numeric") from exc
        if element_id <= 0 or element_id in element_ids or tag_count < 0:
            raise MeshError("mesh element ID or tag count is invalid")
        element_ids.add(element_id)
        node_fields = fields[3 + tag_count :]
        if len(fields) != 3 + tag_count + len(node_fields):
            raise MeshError("mesh element record is malformed")
        if element_type != 4:
            continue
        if len(node_fields) != 4:
            raise MeshError("tetrahedral element is not first-order C3D4")
        try:
            node_ids = tuple(int(item) for item in node_fields)
        except ValueError as exc:
            raise MeshError("tetrahedral connectivity is not numeric") from exc
        if len(set(node_ids)) != 4 or any(node_id not in nodes for node_id in node_ids):
            raise MeshError("tetrahedral connectivity is invalid")
        oriented = node_ids
        volume = _signed_tet_volume(nodes, oriented)
        if abs(volume) <= 1e-18:
            raise MeshError("mesh contains a degenerate tetrahedron")
        if volume < 0.0:
            oriented = (node_ids[1], node_ids[0], node_ids[2], node_ids[3])
        elements.append(Tet(element_id=element_id, nodes=oriented))
    if not elements:
        raise MeshError("mesh contains no first-order tetrahedra")
    return elements


def _sub(a: Vector3, b: Vector3) -> Vector3:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _cross(a: Vector3, b: Vector3) -> Vector3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(value: Vector3) -> float:
    return math.sqrt(_dot(value, value))


def _signed_tet_volume(nodes: dict[int, Vector3], connectivity: tuple[int, ...]) -> float:
    a, b, c, d = (nodes[node_id] for node_id in connectivity)
    return _dot(_sub(b, a), _cross(_sub(c, a), _sub(d, a))) / 6.0


def _tet_quality(
    nodes: dict[int, Vector3], connectivity: tuple[int, ...], volume: float
) -> float:
    points = [nodes[node_id] for node_id in connectivity]
    edge_squared = sum(
        _dot(_sub(points[right], points[left]), _sub(points[right], points[left]))
        for left, right in ((0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3))
    )
    return 12.0 * (3.0 * volume) ** (2.0 / 3.0) / edge_squared


def _derive_boundary_faces(
    nodes: dict[int, Vector3], elements: list[Tet]
) -> list[BoundaryFace]:
    occurrences: Counter[tuple[int, int, int]] = Counter()
    records: dict[tuple[int, int, int], tuple[Face, int, int]] = {}
    for element in elements:
        n1, n2, n3, n4 = element.nodes
        for face, opposite in (
            ((n2, n3, n4), n1),
            ((n1, n4, n3), n2),
            ((n1, n2, n4), n3),
            ((n1, n3, n2), n4),
        ):
            key = tuple(sorted(face))
            occurrences[key] += 1
            records[key] = (face, opposite, element.element_id)
    if any(count > 2 for count in occurrences.values()):
        raise MeshError("mesh contains a non-manifold tetrahedral face")
    result = []
    for key in sorted(occurrences):
        if occurrences[key] != 1:
            continue
        face, opposite, element_id = records[key]
        a, b, c = (nodes[node_id] for node_id in face)
        normal = _cross(_sub(b, a), _sub(c, a))
        magnitude = _norm(normal)
        if magnitude <= 1e-18:
            raise MeshError("mesh contains a degenerate boundary face")
        unit = tuple(item / magnitude for item in normal)
        centroid = tuple((a[index] + b[index] + c[index]) / 3.0 for index in range(3))
        if _dot(unit, _sub(nodes[opposite], centroid)) > 0.0:
            face = (face[0], face[2], face[1])
            unit = (-unit[0], -unit[1], -unit[2])
        result.append(
            BoundaryFace(
                nodes=face,
                element_id=element_id,
                area_mm2=magnitude / 2.0,
                outward_normal=unit,
                centroid_mm=centroid,
            )
        )
    if not result:
        raise MeshError("mesh has no exterior boundary")
    return result
