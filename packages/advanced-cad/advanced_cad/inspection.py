"""Measurement, section, and interference operations with inspection evidence."""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .math3d import (
    EPSILON,
    Vec3,
    add,
    cross,
    distance,
    dot,
    norm,
    norm_squared,
    normalize,
    orthogonal_unit,
    scale,
    subtract,
    vec3,
)

InspectionStatus = Literal["evaluated", "not_evaluated"]
InterferenceStatus = Literal["clear", "contact", "penetration", "not_evaluated"]


class InspectionError(ValueError):
    """Raised when an inspection request is invalid or under-defined."""


@dataclass(frozen=True, slots=True)
class Transform:
    """Rigid transform using a WXYZ unit quaternion and millimetre translation."""

    translation: Vec3 = (0.0, 0.0, 0.0)
    rotation: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)

    def __post_init__(self) -> None:
        translation = vec3(self.translation)
        quaternion = tuple(float(item) for item in self.rotation)
        if len(quaternion) != 4 or not all(math.isfinite(item) for item in quaternion):
            raise InspectionError("rotation must be a finite WXYZ quaternion")
        magnitude = math.sqrt(sum(item * item for item in quaternion))
        if magnitude <= EPSILON:
            raise InspectionError("rotation quaternion must have non-zero magnitude")
        object.__setattr__(self, "translation", translation)
        object.__setattr__(self, "rotation", tuple(item / magnitude for item in quaternion))

    def apply(self, point: Vec3 | Sequence[float]) -> Vec3:
        source = vec3(point)
        w, x, y, z = self.rotation
        vector = (x, y, z)
        twice_cross = scale(cross(vector, source), 2.0)
        rotated = add(source, add(scale(twice_cross, w), cross(vector, twice_cross)))
        return add(rotated, self.translation)

    def compose(self, other: Transform) -> Transform:
        """Return the transform that applies ``other`` and then ``self``."""

        left_w, left_x, left_y, left_z = self.rotation
        right_w, right_x, right_y, right_z = other.rotation
        rotation = (
            left_w * right_w - left_x * right_x - left_y * right_y - left_z * right_z,
            left_w * right_x + left_x * right_w + left_y * right_z - left_z * right_y,
            left_w * right_y - left_x * right_z + left_y * right_w + left_z * right_x,
            left_w * right_z + left_x * right_y - left_y * right_x + left_z * right_w,
        )
        return Transform(translation=self.apply(other.translation), rotation=rotation)

    @classmethod
    def from_value(cls, value: Any) -> Transform:
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls(
                translation=vec3(value.get("translation", value.get("t", (0, 0, 0)))),
                rotation=tuple(value.get("rotation", value.get("q", (1, 0, 0, 0)))),
            )
        return cls(
            translation=vec3(getattr(value, "translation", getattr(value, "t", (0, 0, 0)))),
            rotation=tuple(getattr(value, "rotation", getattr(value, "q", (1, 0, 0, 0)))),
        )


@dataclass(frozen=True, slots=True)
class PlaneFrame:
    origin: Vec3
    normal: Vec3
    x_axis: Vec3 | None = None
    id: str | None = None

    def __post_init__(self) -> None:
        origin = vec3(self.origin)
        normal = normalize(vec3(self.normal), label="section plane normal")
        if self.x_axis is None:
            x_axis = orthogonal_unit(normal)
        else:
            raw = vec3(self.x_axis)
            x_axis = normalize(
                subtract(raw, scale(normal, dot(raw, normal))),
                label="section plane x-axis",
            )
        object.__setattr__(self, "origin", origin)
        object.__setattr__(self, "normal", normal)
        object.__setattr__(self, "x_axis", x_axis)

    @property
    def y_axis(self) -> Vec3:
        assert self.x_axis is not None
        return normalize(cross(self.normal, self.x_axis), label="section plane y-axis")

    @classmethod
    def from_value(cls, value: Any) -> PlaneFrame:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                id=value.get("id"),
                origin=vec3(value["origin"]),
                normal=vec3(value["normal"]),
                x_axis=vec3(value["x_axis"]) if value.get("x_axis") is not None else None,
            )
        return cls(
            id=getattr(value, "id", None),
            origin=vec3(value.origin),
            normal=vec3(value.normal),
            x_axis=(vec3(value.x_axis) if getattr(value, "x_axis", None) is not None else None),
        )


@dataclass(frozen=True, slots=True)
class Edge:
    id: str
    start: Vec3
    end: Vec3
    points: tuple[Vec3, ...] = ()
    kind: str = "line"
    radius: float | None = None
    center: Vec3 | None = None
    angle_degrees: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", vec3(self.start))
        object.__setattr__(self, "end", vec3(self.end))
        object.__setattr__(self, "points", tuple(vec3(point) for point in self.points))
        if self.center is not None:
            object.__setattr__(self, "center", vec3(self.center))
        if self.radius is not None and (not math.isfinite(self.radius) or self.radius <= 0):
            raise InspectionError("edge radius must be finite and positive")

    @property
    def polyline(self) -> tuple[Vec3, ...]:
        return (self.start, *self.points, self.end)

    @classmethod
    def from_value(cls, value: Any, *, default_id: str = "edge") -> Edge:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                id=str(value.get("id", default_id)),
                start=vec3(value["start"]),
                end=vec3(value["end"]),
                points=tuple(vec3(point) for point in value.get("points", ())),
                kind=str(value.get("kind", "line")),
                radius=value.get("radius"),
                center=vec3(value["center"]) if value.get("center") is not None else None,
                angle_degrees=value.get("angle_degrees"),
            )
        return cls(
            id=str(getattr(value, "id", default_id)),
            start=vec3(value.start),
            end=vec3(value.end),
            points=tuple(vec3(point) for point in getattr(value, "points", ())),
            kind=str(getattr(value, "kind", "line")),
            radius=getattr(value, "radius", None),
            center=(vec3(value.center) if getattr(value, "center", None) is not None else None),
            angle_degrees=getattr(value, "angle_degrees", None),
        )


@dataclass(frozen=True, slots=True)
class Face:
    id: str
    vertices: tuple[Vec3, ...]
    triangles: tuple[tuple[int, int, int], ...] = ()
    kind: str = "planar"
    normal: Vec3 | None = None
    radius: float | None = None
    area_override: float | None = None

    def __post_init__(self) -> None:
        vertices = tuple(vec3(vertex) for vertex in self.vertices)
        if len(vertices) < 3:
            raise InspectionError("a face requires at least three vertices")
        object.__setattr__(self, "vertices", vertices)
        if self.normal is not None:
            object.__setattr__(self, "normal", normalize(vec3(self.normal), label="face normal"))
        if any(any(index < 0 or index >= len(vertices) for index in triangle) for triangle in self.triangles):
            raise InspectionError("face triangle index is out of range")

    @property
    def triangle_indices(self) -> tuple[tuple[int, int, int], ...]:
        if self.triangles:
            return self.triangles
        return tuple((0, index, index + 1) for index in range(1, len(self.vertices) - 1))

    @classmethod
    def from_value(cls, value: Any, *, default_id: str = "face") -> Face:
        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls(
                id=str(value.get("id", default_id)),
                vertices=tuple(vec3(vertex) for vertex in value["vertices"]),
                triangles=tuple(tuple(int(index) for index in tri) for tri in value.get("triangles", ())),
                kind=str(value.get("kind", "planar")),
                normal=vec3(value["normal"]) if value.get("normal") is not None else None,
                radius=value.get("radius"),
                area_override=value.get("area"),
            )
        return cls(
            id=str(getattr(value, "id", default_id)),
            vertices=tuple(vec3(vertex) for vertex in value.vertices),
            triangles=tuple(getattr(value, "triangles", ())),
            kind=str(getattr(value, "kind", "planar")),
            normal=(vec3(value.normal) if getattr(value, "normal", None) is not None else None),
            radius=getattr(value, "radius", None),
            area_override=getattr(value, "area_override", None),
        )


@dataclass(frozen=True, slots=True)
class BoundingBox:
    minimum: Vec3
    maximum: Vec3

    @property
    def size(self) -> Vec3:
        return subtract(self.maximum, self.minimum)

    @property
    def center(self) -> Vec3:
        return scale(add(self.minimum, self.maximum), 0.5)

    @property
    def volume(self) -> float:
        size = self.size
        return max(0.0, size[0]) * max(0.0, size[1]) * max(0.0, size[2])

    def to_dict(self) -> dict[str, Vec3]:
        return {"min": self.minimum, "max": self.maximum, "size": self.size, "center": self.center}


@dataclass(frozen=True, slots=True)
class Body:
    id: str
    vertices: tuple[Vec3, ...] = ()
    triangles: tuple[tuple[int, int, int], ...] = ()
    faces: tuple[Face, ...] = ()
    transform: Transform = field(default_factory=Transform)
    density_kg_m3: float | None = None
    solids: tuple[Body, ...] = ()
    closed: bool | None = None
    solid: Any = field(default=None, repr=False, compare=False)
    metadata: Mapping[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        vertices = tuple(vec3(vertex) for vertex in self.vertices)
        object.__setattr__(self, "vertices", vertices)
        object.__setattr__(self, "faces", tuple(Face.from_value(face) for face in self.faces))
        object.__setattr__(self, "transform", Transform.from_value(self.transform))
        object.__setattr__(self, "solids", tuple(coerce_body(body) for body in self.solids))
        if any(any(index < 0 or index >= len(vertices) for index in triangle) for triangle in self.triangles):
            raise InspectionError("body triangle index is out of range")
        if self.density_kg_m3 is not None and (
            not math.isfinite(self.density_kg_m3) or self.density_kg_m3 <= 0
        ):
            raise InspectionError("density_kg_m3 must be finite and positive")

    @property
    def world_vertices(self) -> tuple[Vec3, ...]:
        own = tuple(self.transform.apply(vertex) for vertex in self.vertices)
        children = tuple(
            self.transform.apply(vertex)
            for solid in self.solids
            for vertex in solid.world_vertices
        )
        return own + children

    @property
    def triangle_vertices(self) -> tuple[tuple[Vec3, Vec3, Vec3], ...]:
        transformed = tuple(self.transform.apply(vertex) for vertex in self.vertices)
        own = tuple(tuple(transformed[index] for index in tri) for tri in self.triangles)
        face_triangles: list[tuple[Vec3, Vec3, Vec3]] = []
        for face in self.faces:
            face_vertices = tuple(self.transform.apply(vertex) for vertex in face.vertices)
            face_triangles.extend(
                tuple(face_vertices[index] for index in triangle)
                for triangle in face.triangle_indices
            )
        children = tuple(
            tuple(self.transform.apply(vertex) for vertex in triangle)
            for solid in self.solids
            for triangle in solid.triangle_vertices
        )
        return own + tuple(face_triangles) + children

    @property
    def bounding_box(self) -> BoundingBox:
        vertices = self.world_vertices
        if not vertices:
            raise InspectionError(f"body {self.id} has no inspectable vertices")
        return BoundingBox(
            minimum=tuple(min(point[index] for point in vertices) for index in range(3)),
            maximum=tuple(max(point[index] for point in vertices) for index in range(3)),
        )

    @classmethod
    def box(
        cls,
        id: str,
        minimum: Sequence[float],
        maximum: Sequence[float],
        *,
        transform: Transform | Mapping[str, Any] | None = None,
        density_kg_m3: float | None = None,
    ) -> Body:
        low, high = vec3(minimum), vec3(maximum)
        if any(high[index] <= low[index] for index in range(3)):
            raise InspectionError("box maximum must exceed minimum on every axis")
        vertices = (
            (low[0], low[1], low[2]),
            (high[0], low[1], low[2]),
            (high[0], high[1], low[2]),
            (low[0], high[1], low[2]),
            (low[0], low[1], high[2]),
            (high[0], low[1], high[2]),
            (high[0], high[1], high[2]),
            (low[0], high[1], high[2]),
        )
        triangles = (
            (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
            (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7),
        )
        return cls(
            id=id,
            vertices=vertices,
            triangles=triangles,
            transform=Transform.from_value(transform),
            density_kg_m3=density_kg_m3,
            closed=True,
            metadata={"primitive": "box"},
        )

    @classmethod
    def from_value(cls, value: Any, *, default_id: str = "body") -> Body:
        return coerce_body(value, default_id=default_id)


@dataclass(frozen=True, slots=True)
class MeasurementResult:
    kind: str
    status: InspectionStatus
    value: Any
    unit: str | None
    method: str
    capability_tier: Literal["exact", "kernel_exact", "mesh_evidence", "not_evaluated"]
    witness: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SectionLoop:
    points: tuple[Vec3, ...]
    closed: bool
    perimeter_mm: float
    area_mm2: float | None


@dataclass(frozen=True, slots=True)
class SectionResult:
    status: InspectionStatus
    plane: PlaneFrame
    loops: tuple[SectionLoop, ...]
    open_paths: tuple[tuple[Vec3, ...], ...]
    cavity_visibility: Literal["visible", "none_detected", "not_evaluated"]
    local_wall_distances_mm: tuple[float, ...]
    artifact: Mapping[str, Any]
    method: str
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class InterferencePair:
    first_id: str
    second_id: str
    status: InterferenceStatus
    intersecting_volume_mm3: float | None
    clearance_mm: float | None
    witness_geometry: Mapping[str, Any]
    method: str
    exact: bool
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InterferenceResult:
    status: InterferenceStatus
    pairs: tuple[InterferencePair, ...]
    checked_pairs: int
    method: str = "broad_phase_then_exact"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def measure(kind: str, first: Any, second: Any = None, **arguments: Any) -> MeasurementResult:
    """Measure supported references and return method/evidence with every answer."""

    normalized = kind.casefold().replace("-", "_").replace(" ", "_")
    if normalized in {"distance", "minimum_distance"}:
        if second is None:
            raise InspectionError("distance requires two references")
        value, witness, method, tier = _distance_between(first, second)
        return MeasurementResult(normalized, "evaluated", value, "mm", method, tier, witness)
    if normalized in {"minimum_clearance", "clearance"}:
        if second is None:
            raise InspectionError("minimum clearance requires two bodies")
        pair = _interference_pair(coerce_body(first), coerce_body(second), float(arguments.get("tolerance", 1e-8)))
        value = 0.0 if pair.status in {"contact", "penetration"} else pair.clearance_mm
        return MeasurementResult(
            "minimum_clearance",
            "evaluated" if value is not None else "not_evaluated",
            value,
            "mm",
            pair.method,
            "exact" if pair.exact else "mesh_evidence",
            pair.witness_geometry,
            pair.diagnostics,
        )
    if normalized == "angle":
        if second is None:
            raise InspectionError("angle requires two directional references")
        first_direction = _reference_direction(first)
        second_direction = _reference_direction(second)
        cosine = max(-1.0, min(1.0, dot(first_direction, second_direction)))
        value = math.degrees(math.acos(cosine))
        return MeasurementResult("angle", "evaluated", value, "deg", "analytic_vectors", "exact")
    if normalized == "length":
        edge = Edge.from_value(first)
        value = sum(distance(a, b) for a, b in itertools.pairwise(edge.polyline))
        if edge.kind in {"circle", "arc"} and edge.radius is not None:
            angle = 360.0 if edge.kind == "circle" else edge.angle_degrees
            if angle is not None:
                value = 2.0 * math.pi * edge.radius * angle / 360.0
        return MeasurementResult("length", "evaluated", value, "mm", "analytic_edge", "exact")
    if normalized in {"radius", "diameter"}:
        radius = _reference_radius(first)
        value = radius if normalized == "radius" else radius * 2.0
        return MeasurementResult(normalized, "evaluated", value, "mm", "analytic_curvature", "exact")
    if normalized == "area":
        if _looks_like_body(first):
            body = coerce_body(first)
            value = sum(_triangle_area(*triangle) for triangle in body.triangle_vertices)
            return MeasurementResult("area", "evaluated", value, "mm^2", "triangulated_surface", "mesh_evidence")
        face = Face.from_value(first)
        value = face.area_override or sum(
            _triangle_area(*(face.vertices[index] for index in triangle))
            for triangle in face.triangle_indices
        )
        return MeasurementResult("area", "evaluated", value, "mm^2", "triangulated_face", "exact")
    if normalized == "volume":
        body = coerce_body(first)
        value, method, tier, diagnostics = _body_volume(body)
        return MeasurementResult(
            "volume",
            "evaluated" if value is not None else "not_evaluated",
            value,
            "mm^3",
            method,
            tier,
            diagnostics=diagnostics,
        )
    if normalized in {"center_of_mass", "centre_of_mass"}:
        body = coerce_body(first)
        value, witness, diagnostics = _center_of_mass(body)
        return MeasurementResult(
            "center_of_mass",
            "evaluated" if value is not None else "not_evaluated",
            value,
            "mm",
            "volume_weighted_homogeneous_solids" if value is not None else "not_evaluated",
            "mesh_evidence" if value is not None else "not_evaluated",
            witness,
            diagnostics,
        )
    if normalized in {"bounding_box", "bounds"}:
        body = coerce_body(first)
        return MeasurementResult(
            "bounding_box",
            "evaluated",
            body.bounding_box.to_dict(),
            "mm",
            "transformed_vertices",
            "exact" if body.metadata.get("primitive") == "box" else "mesh_evidence",
        )
    raise InspectionError(f"unsupported measurement kind: {kind}")


def section_analysis(
    bodies: Body | Mapping[str, Any] | Sequence[Body | Mapping[str, Any]],
    plane: PlaneFrame | Mapping[str, Any] | Any,
    *,
    tolerance: float = 1.0e-7,
) -> SectionResult:
    """Intersect transformed triangle evidence with a plane and assemble section loops."""

    if not math.isfinite(tolerance) or tolerance <= 0:
        raise InspectionError("section tolerance must be finite and positive")
    body_values = _body_sequence(bodies)
    frame = PlaneFrame.from_value(plane)
    segments: list[tuple[Vec3, Vec3]] = []
    diagnostics: list[str] = []
    for body in body_values:
        triangles = body.triangle_vertices
        if not triangles:
            diagnostics.append(f"body {body.id} has no triangle evidence")
            continue
        for triangle in triangles:
            segment = _triangle_plane_segment(triangle, frame, tolerance)
            if segment is not None and distance(*segment) > tolerance:
                segments.append(segment)
    paths = _connect_segments(segments, tolerance)
    loops: list[SectionLoop] = []
    open_paths: list[tuple[Vec3, ...]] = []
    for path in paths:
        closed = len(path) >= 4 and distance(path[0], path[-1]) <= tolerance
        points = path[:-1] if closed else path
        perimeter = sum(distance(a, b) for a, b in itertools.pairwise(path))
        area = abs(_signed_area_2d(points, frame)) if closed else None
        if closed:
            loops.append(SectionLoop(points=points, closed=True, perimeter_mm=perimeter, area_mm2=area))
        else:
            open_paths.append(points)

    nested_pairs = _nested_loop_pairs(tuple(loops), frame)
    wall_distances = tuple(
        _loop_clearance(loops[outer].points, loops[inner].points)
        for outer, inner in nested_pairs
    )
    all_closed = all(body.closed is True for body in body_values)
    if nested_pairs:
        cavity_visibility: Literal["visible", "none_detected", "not_evaluated"] = "visible"
    elif all_closed and not open_paths:
        cavity_visibility = "none_detected"
    else:
        cavity_visibility = "not_evaluated"
    if open_paths:
        diagnostics.append("section contains open paths; cavity absence is not proven")
    artifact = {
        "mime_type": "image/svg+xml",
        "content": _section_svg(tuple(loops), tuple(open_paths), frame),
        "coordinate_system": "plane_local_mm",
    }
    status: InspectionStatus = "evaluated" if segments else "not_evaluated"
    if not segments:
        diagnostics.append("plane did not intersect available triangle evidence")
    return SectionResult(
        status=status,
        plane=frame,
        loops=tuple(loops),
        open_paths=tuple(open_paths),
        cavity_visibility=cavity_visibility,
        local_wall_distances_mm=wall_distances,
        artifact=artifact,
        method="triangle_plane_intersection",
        diagnostics=tuple(diagnostics),
    )


def interference(
    bodies: Sequence[Body | Mapping[str, Any]] | Body | Mapping[str, Any],
    second: Body | Mapping[str, Any] | None = None,
    *,
    excluded_pairs: Iterable[tuple[str, str]] = (),
    tolerance: float = 1.0e-8,
) -> InterferenceResult:
    """Inspect one pair or all body pairs using broad phase plus exact supported checks."""

    if not math.isfinite(tolerance) or tolerance < 0:
        raise InspectionError("interference tolerance must be finite and non-negative")
    if second is not None:
        body_values = (coerce_body(bodies), coerce_body(second))
    else:
        body_values = _body_sequence(bodies)
    excluded = {tuple(sorted((str(a), str(b)))) for a, b in excluded_pairs}
    pairs: list[InterferencePair] = []
    for first, other in itertools.combinations(body_values, 2):
        if tuple(sorted((first.id, other.id))) in excluded:
            continue
        pairs.append(_interference_pair(first, other, tolerance))
    if any(pair.status == "penetration" for pair in pairs):
        status: InterferenceStatus = "penetration"
    elif any(pair.status == "contact" for pair in pairs):
        status = "contact"
    elif any(pair.status == "not_evaluated" for pair in pairs):
        status = "not_evaluated"
    else:
        status = "clear"
    return InterferenceResult(status=status, pairs=tuple(pairs), checked_pairs=len(pairs))


def coerce_body(value: Any, *, default_id: str = "body") -> Body:
    if isinstance(value, Body):
        return value
    if isinstance(value, Mapping):
        if "minimum" in value and "maximum" in value and "vertices" not in value:
            return Body.box(
                str(value.get("id", default_id)),
                value["minimum"],
                value["maximum"],
                transform=value.get("transform"),
                density_kg_m3=value.get("density_kg_m3"),
            )
        vertices_value = value.get("vertices", ())
        vertices, vertex_ids = _coerce_vertices(vertices_value)
        triangles = _coerce_triangles(value.get("triangles", ()), vertex_ids)
        faces = tuple(
            _coerce_face_from_mesh(face, vertices, vertex_ids, index)
            for index, face in enumerate(_mapping_values(value.get("faces", ())))
        )
        return Body(
            id=str(value.get("id", default_id)),
            vertices=vertices,
            triangles=triangles,
            faces=faces,
            transform=Transform.from_value(value.get("transform")),
            density_kg_m3=value.get("density_kg_m3", value.get("density")),
            solids=tuple(coerce_body(child) for child in value.get("solids", ())),
            closed=value.get("closed"),
            solid=value.get("solid"),
            metadata=value.get("metadata", {}),
        )
    vertices_value = getattr(value, "vertices", ())
    vertices, vertex_ids = _coerce_vertices(vertices_value)
    triangles = _coerce_triangles(getattr(value, "triangles", ()), vertex_ids)
    faces = tuple(
        _coerce_face_from_mesh(face, vertices, vertex_ids, index)
        for index, face in enumerate(_mapping_values(getattr(value, "faces", ())))
    )
    return Body(
        id=str(getattr(value, "id", default_id)),
        vertices=vertices,
        triangles=triangles,
        faces=faces,
        transform=Transform.from_value(getattr(value, "transform", None)),
        density_kg_m3=getattr(value, "density_kg_m3", getattr(value, "density", None)),
        solids=tuple(coerce_body(child) for child in getattr(value, "solids", ())),
        closed=getattr(value, "closed", None),
        solid=getattr(value, "solid", getattr(value, "brep", None)),
        metadata=getattr(value, "metadata", {}),
    )


def _distance_between(first: Any, second: Any) -> tuple[float, Mapping[str, Any], str, Any]:
    first_kind = _reference_kind(first)
    second_kind = _reference_kind(second)
    if first_kind == "point" and second_kind == "point":
        first_point, second_point = _point(first), _point(second)
        return distance(first_point, second_point), {"points": (first_point, second_point)}, "analytic_points", "exact"
    if first_kind == "point" and second_kind == "edge":
        return _point_edge_distance(_point(first), Edge.from_value(second))
    if first_kind == "edge" and second_kind == "point":
        value, witness, method, tier = _point_edge_distance(_point(second), Edge.from_value(first))
        return value, {"points": tuple(reversed(witness["points"]))}, method, tier
    if first_kind == "edge" and second_kind == "edge":
        value, first_point, second_point = _polyline_distance(Edge.from_value(first), Edge.from_value(second))
        return value, {"points": (first_point, second_point)}, "analytic_segments", "exact"
    if first_kind == "point" and second_kind == "face":
        return _point_face_distance(_point(first), Face.from_value(second))
    if first_kind == "face" and second_kind == "point":
        value, witness, method, tier = _point_face_distance(_point(second), Face.from_value(first))
        return value, {"points": tuple(reversed(witness["points"]))}, method, tier
    if first_kind == "body" and second_kind == "body":
        first_body, second_body = coerce_body(first), coerce_body(second)
        pair = _interference_pair(first_body, second_body, 1e-9)
        value = 0.0 if pair.status in {"contact", "penetration"} else pair.clearance_mm
        if value is None:
            raise InspectionError("body distance is not evaluable from available evidence")
        tier = "exact" if pair.exact else "mesh_evidence"
        return value, pair.witness_geometry, pair.method, tier
    if first_kind == "point" and second_kind == "body":
        return _point_body_distance(_point(first), coerce_body(second))
    if first_kind == "body" and second_kind == "point":
        value, witness, method, tier = _point_body_distance(_point(second), coerce_body(first))
        return value, {"points": tuple(reversed(witness["points"]))}, method, tier
    raise InspectionError(f"distance is unsupported for {first_kind} to {second_kind}")


def _interference_pair(first: Body, second: Body, tolerance: float) -> InterferencePair:
    if first.solids or second.solids:
        return _aggregate_solid_interference(first, second, tolerance)
    first_box, second_box = first.bounding_box, second.bounding_box
    gaps = tuple(
        max(first_box.minimum[index] - second_box.maximum[index], second_box.minimum[index] - first_box.maximum[index], 0.0)
        for index in range(3)
    )
    broad_clearance = math.sqrt(sum(gap * gap for gap in gaps))
    if broad_clearance > tolerance:
        clearance, witness = _body_mesh_distance(first, second)
        return InterferencePair(
            first.id,
            second.id,
            "clear",
            0.0,
            clearance,
            witness,
            "aabb_broad_phase_mesh_distance",
            first.metadata.get("primitive") == second.metadata.get("primitive") == "box",
        )

    kernel = _kernel_intersection(first, second, tolerance)
    if kernel is not None:
        status, volume, witness, clearance = kernel
        return InterferencePair(first.id, second.id, status, volume, clearance, witness, "occ_boolean", True)

    if _axis_aligned_box(first) and _axis_aligned_box(second):
        overlap_min = tuple(max(first_box.minimum[i], second_box.minimum[i]) for i in range(3))
        overlap_max = tuple(min(first_box.maximum[i], second_box.maximum[i]) for i in range(3))
        extents = tuple(overlap_max[i] - overlap_min[i] for i in range(3))
        volume = math.prod(max(0.0, extent) for extent in extents)
        if volume > tolerance**3:
            status: InterferenceStatus = "penetration"
            clearance = 0.0
        elif all(extent >= -tolerance for extent in extents):
            status = "contact"
            clearance = 0.0
            volume = 0.0
        else:
            status = "clear"
            clearance = broad_clearance
        witness = {"intersection_aabb": {"min": overlap_min, "max": overlap_max, "size": extents}}
        return InterferencePair(first.id, second.id, status, volume, clearance, witness, "exact_axis_aligned_boxes", True)

    intersects, witness = _mesh_intersection(first, second, tolerance)
    if intersects:
        return InterferencePair(
            first.id,
            second.id,
            "not_evaluated",
            None,
            0.0,
            witness,
            "mesh_surface_intersection",
            False,
            ("surface intersection found but enclosed intersecting volume requires a BREP kernel",),
        )
    clearance, distance_witness = _body_mesh_distance(first, second)
    if clearance <= tolerance:
        return InterferencePair(first.id, second.id, "contact", 0.0, 0.0, distance_witness, "mesh_contact", False)
    return InterferencePair(first.id, second.id, "clear", 0.0, clearance, distance_witness, "mesh_distance", False)


def _kernel_intersection(
    first: Body, second: Body, tolerance: float
) -> tuple[InterferenceStatus, float | None, Mapping[str, Any], float | None] | None:
    if first.solid is None or second.solid is None:
        return None
    try:
        first_shape = _transform_kernel_shape(first.solid, first.transform)
        second_shape = _transform_kernel_shape(second.solid, second.transform)
        common = first_shape.intersect(second_shape)
        volume = float(common.Volume())
        if volume > tolerance**3:
            box = common.BoundingBox()
            return (
                "penetration",
                volume,
                {"intersection_aabb": {"min": (box.xmin, box.ymin, box.zmin), "max": (box.xmax, box.ymax, box.zmax)}},
                0.0,
            )
        distance_value = float(first_shape.distance(second_shape))
        if distance_value <= tolerance:
            return "contact", 0.0, {"kernel_distance_mm": distance_value}, 0.0
        return "clear", 0.0, {"kernel_distance_mm": distance_value}, distance_value
    except Exception:
        return None


def _transform_kernel_shape(shape: Any, transform: Transform) -> Any:
    result = shape
    w, x, y, z = transform.rotation
    angle = 2.0 * math.acos(max(-1.0, min(1.0, w)))
    sine = math.sqrt(max(0.0, 1.0 - w * w))
    if angle > 1e-12 and sine > 1e-12:
        axis = (x / sine, y / sine, z / sine)
        result = result.rotate((0, 0, 0), axis, math.degrees(angle))
    if norm(transform.translation) > 0:
        result = result.translate(transform.translation)
    return result


def _body_volume(body: Body) -> tuple[float | None, str, Any, tuple[str, ...]]:
    if body.solids:
        results = [_body_volume(solid) for solid in body.solids]
        if any(value is None for value, *_ in results):
            return None, "not_evaluated", "not_evaluated", ("one or more child solids lack closed volume evidence",)
        return sum(value or 0.0 for value, *_ in results), "summed_solid_volumes", "mesh_evidence", ()
    if body.solid is not None:
        try:
            return float(body.solid.Volume()), "occ_volume", "kernel_exact", ()
        except Exception:
            pass
    triangles = body.triangle_vertices
    if not triangles:
        return None, "not_evaluated", "not_evaluated", ("no triangle evidence",)
    if body.closed is False:
        return None, "not_evaluated", "not_evaluated", ("body is explicitly open",)
    topology_valid, topology_diagnostics = _closed_mesh_topology(body)
    if not topology_valid:
        return None, "not_evaluated", "not_evaluated", topology_diagnostics
    signed = sum(dot(first, cross(second, third)) / 6.0 for first, second, third in triangles)
    if abs(signed) <= EPSILON:
        return None, "not_evaluated", "not_evaluated", (
            "topology is closed but signed mesh volume is not positive within tolerance",
        )
    return abs(signed), "topology_checked_signed_tetrahedral_mesh", "mesh_evidence", ()


def _closed_mesh_topology(
    body: Body, tolerance: float = 1.0e-8
) -> tuple[bool, tuple[str, ...]]:
    """Prove one closed, oriented, two-manifold triangle component."""

    points: list[Vec3] = []

    def vertex_index(point: Vec3) -> int:
        for index, existing in enumerate(points):
            if distance(point, existing) <= tolerance:
                return index
        points.append(point)
        return len(points) - 1

    indexed: list[tuple[int, int, int]] = []
    degenerate = 0
    for triangle in body.triangle_vertices:
        indices = tuple(vertex_index(point) for point in triangle)
        if len(set(indices)) < 3 or _triangle_area(*triangle) <= tolerance * tolerance:
            degenerate += 1
        else:
            indexed.append(indices)
    if not indexed:
        return False, ("no nondegenerate triangle topology is available",)
    incidence: dict[tuple[int, int], list[tuple[int, int]]] = {}
    neighbors: list[set[int]] = [set() for _ in indexed]
    for face_index, (first, second, third) in enumerate(indexed):
        for start, end in ((first, second), (second, third), (third, first)):
            edge = tuple(sorted((start, end)))
            incidence.setdefault(edge, []).append(
                (face_index, 1 if (start, end) == edge else -1)
            )
    free_edges = tuple(edge for edge, uses in incidence.items() if len(uses) == 1)
    nonmanifold = tuple(edge for edge, uses in incidence.items() if len(uses) > 2)
    orientation = tuple(
        edge
        for edge, uses in incidence.items()
        if len(uses) == 2 and uses[0][1] == uses[1][1]
    )
    for uses in incidence.values():
        for left, _ in uses:
            for right, _ in uses:
                if left != right:
                    neighbors[left].add(right)
    remaining = set(range(len(indexed)))
    components = 0
    while remaining:
        components += 1
        stack = [remaining.pop()]
        while stack:
            for neighbor in neighbors[stack.pop()]:
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    stack.append(neighbor)
    diagnostics: list[str] = []
    if degenerate:
        diagnostics.append(f"mesh has {degenerate} degenerate triangles")
    if free_edges:
        diagnostics.append(f"mesh has {len(free_edges)} free edges")
    if nonmanifold:
        diagnostics.append(f"mesh has {len(nonmanifold)} nonmanifold edges")
    if orientation:
        diagnostics.append(f"mesh has {len(orientation)} orientation conflicts")
    if components != 1:
        diagnostics.append(f"mesh has {components} disconnected triangle components")
    if diagnostics:
        return False, tuple(diagnostics)
    return True, ()


def _center_of_mass(body: Body) -> tuple[Vec3 | None, Mapping[str, Any], tuple[str, ...]]:
    leaves = _leaf_bodies(body)
    weighted: list[tuple[Vec3, float, float]] = []
    for solid in leaves:
        if solid.density_kg_m3 is None:
            return None, {}, (f"density is missing for {solid.id}",)
        volume, *_ = _body_volume(solid)
        if volume is None or volume <= 0:
            return None, {}, (f"closed positive volume is not proven for {solid.id}",)
        center = _mesh_volume_centroid(solid)
        mass_kg = volume * 1.0e-9 * solid.density_kg_m3
        weighted.append((center, mass_kg, volume))
    total_mass = sum(item[1] for item in weighted)
    if total_mass <= 0:
        return None, {}, ("computed mass is not positive",)
    result = tuple(sum(center[index] * mass for center, mass, _ in weighted) / total_mass for index in range(3))
    return result, {"mass_kg": total_mass, "density_evidence": "provided"}, ()


def _mesh_volume_centroid(body: Body) -> Vec3:
    triangles = body.triangle_vertices
    weighted = (0.0, 0.0, 0.0)
    signed_volume = 0.0
    for first, second, third in triangles:
        tetra_volume = dot(first, cross(second, third)) / 6.0
        tetra_center = scale(add(add(first, second), third), 0.25)
        weighted = add(weighted, scale(tetra_center, tetra_volume))
        signed_volume += tetra_volume
    if abs(signed_volume) <= EPSILON:
        return body.bounding_box.center
    return scale(weighted, 1.0 / signed_volume)


def _body_mesh_distance(first: Body, second: Body) -> tuple[float, Mapping[str, Any]]:
    first_triangles, second_triangles = first.triangle_vertices, second.triangle_vertices
    best = math.inf
    witness: tuple[Vec3, Vec3] | None = None
    for point in first.world_vertices:
        for triangle in second_triangles:
            candidate, closest = _point_triangle_distance(point, *triangle)
            if candidate < best:
                best, witness = candidate, (point, closest)
    for point in second.world_vertices:
        for triangle in first_triangles:
            candidate, closest = _point_triangle_distance(point, *triangle)
            if candidate < best:
                best, witness = candidate, (closest, point)
    for first_triangle in first_triangles:
        for second_triangle in second_triangles:
            for first_edge in _triangle_edges(first_triangle):
                for second_edge in _triangle_edges(second_triangle):
                    candidate, first_point, second_point = _segment_distance(*first_edge, *second_edge)
                    if candidate < best:
                        best, witness = candidate, (first_point, second_point)
    if witness is None:
        first_box, second_box = first.bounding_box, second.bounding_box
        gaps = tuple(max(first_box.minimum[i] - second_box.maximum[i], second_box.minimum[i] - first_box.maximum[i], 0.0) for i in range(3))
        best = norm(gaps)
        witness = (first_box.center, second_box.center)
    return best, {"points": witness}


def _mesh_intersection(first: Body, second: Body, tolerance: float) -> tuple[bool, Mapping[str, Any]]:
    for first_triangle in first.triangle_vertices:
        for second_triangle in second.triangle_vertices:
            for edge in _triangle_edges(first_triangle):
                hit = _segment_triangle_intersection(*edge, *second_triangle, tolerance)
                if hit is not None:
                    return True, {"point": hit, "triangles": (first_triangle, second_triangle)}
            for edge in _triangle_edges(second_triangle):
                hit = _segment_triangle_intersection(*edge, *first_triangle, tolerance)
                if hit is not None:
                    return True, {"point": hit, "triangles": (first_triangle, second_triangle)}
    return False, {}


def _triangle_plane_segment(
    triangle: tuple[Vec3, Vec3, Vec3], plane: PlaneFrame, tolerance: float
) -> tuple[Vec3, Vec3] | None:
    distances = tuple(dot(subtract(point, plane.origin), plane.normal) for point in triangle)
    points: list[Vec3] = []
    for index, (first, second) in enumerate(_triangle_edges(triangle)):
        first_distance = distances[index]
        second_distance = distances[(index + 1) % 3]
        if abs(first_distance) <= tolerance:
            _append_unique(points, first, tolerance)
        if first_distance * second_distance < -(tolerance * tolerance):
            parameter = first_distance / (first_distance - second_distance)
            _append_unique(points, add(first, scale(subtract(second, first), parameter)), tolerance)
        elif abs(second_distance) <= tolerance:
            _append_unique(points, second, tolerance)
    if len(points) < 2:
        return None
    if len(points) > 2:
        farthest = max(itertools.combinations(points, 2), key=lambda pair: distance(*pair))
        return farthest
    return points[0], points[1]


def _connect_segments(segments: Sequence[tuple[Vec3, Vec3]], tolerance: float) -> tuple[tuple[Vec3, ...], ...]:
    remaining = list(segments)
    paths: list[tuple[Vec3, ...]] = []
    while remaining:
        first, second = remaining.pop(0)
        path = [first, second]
        changed = True
        while changed:
            changed = False
            for index, (start, end) in enumerate(remaining):
                if distance(path[-1], start) <= tolerance:
                    path.append(end)
                elif distance(path[-1], end) <= tolerance:
                    path.append(start)
                elif distance(path[0], end) <= tolerance:
                    path.insert(0, start)
                elif distance(path[0], start) <= tolerance:
                    path.insert(0, end)
                else:
                    continue
                remaining.pop(index)
                changed = True
                break
        if distance(path[0], path[-1]) <= tolerance:
            path[-1] = path[0]
        paths.append(tuple(path))
    return tuple(paths)


def _nested_loop_pairs(loops: tuple[SectionLoop, ...], frame: PlaneFrame) -> tuple[tuple[int, int], ...]:
    coordinates = [tuple(_to_plane(point, frame) for point in loop.points) for loop in loops]
    pairs: list[tuple[int, int]] = []
    for outer_index, outer in enumerate(coordinates):
        for inner_index, inner in enumerate(coordinates):
            if outer_index == inner_index or not inner:
                continue
            if _point_in_polygon(inner[0], outer):
                pairs.append((outer_index, inner_index))
    return tuple(
        pair for pair in pairs if not any(other[1] == pair[1] and other[0] != pair[0] and abs(loops[other[0]].area_mm2 or 0) < abs(loops[pair[0]].area_mm2 or 0) for other in pairs)
    )


def _section_svg(
    loops: tuple[SectionLoop, ...], open_paths: tuple[tuple[Vec3, ...], ...], frame: PlaneFrame
) -> str:
    paths = [loop.points + (loop.points[0],) for loop in loops if loop.points] + list(open_paths)
    coordinates = [[_to_plane(point, frame) for point in path] for path in paths]
    flattened = [point for path in coordinates for point in path]
    if not flattened:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" />'
    minimum_x = min(point[0] for point in flattened)
    maximum_x = max(point[0] for point in flattened)
    minimum_y = min(point[1] for point in flattened)
    maximum_y = max(point[1] for point in flattened)
    width = max(maximum_x - minimum_x, 1.0)
    height = max(maximum_y - minimum_y, 1.0)
    margin = 0.05 * max(width, height)
    elements = []
    for index, path in enumerate(coordinates):
        points = " ".join(f"{x:.6g},{-y:.6g}" for x, y in path)
        closed = index < len(loops)
        elements.append(f'<polyline points="{points}" fill="none" stroke="#2563eb" stroke-width="{max(width, height) / 300:.6g}" data-closed="{str(closed).lower()}"/>')
    view_y = -maximum_y - margin
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="{minimum_x - margin:.6g} {view_y:.6g} {width + 2 * margin:.6g} {height + 2 * margin:.6g}">'
        + "".join(elements)
        + "</svg>"
    )


def _reference_kind(value: Any) -> str:
    if isinstance(value, Face) or (isinstance(value, Mapping) and "vertices" in value and value.get("kind") in {"face", "planar", "cylinder", "cone", "sphere"}):
        return "face"
    if isinstance(value, Edge) or (isinstance(value, Mapping) and "start" in value and "end" in value):
        return "edge"
    if _looks_like_body(value):
        return "body"
    try:
        _point(value)
        return "point"
    except (InspectionError, TypeError, ValueError):
        return "unknown"


def _looks_like_body(value: Any) -> bool:
    if isinstance(value, Body):
        return True
    if isinstance(value, Mapping):
        return "triangles" in value or "solids" in value or ("minimum" in value and "maximum" in value)
    return hasattr(value, "triangles") or hasattr(value, "solids") or hasattr(value, "bounding_box")


def _point(value: Any) -> Vec3:
    if isinstance(value, Mapping):
        candidate = value.get("position", value.get("point", value.get("coordinates")))
        if candidate is None:
            raise InspectionError("point mapping requires coordinates")
        return vec3(candidate)
    if hasattr(value, "position"):
        return vec3(value.position)
    try:
        return vec3(value)
    except (TypeError, ValueError) as exc:
        raise InspectionError("expected a 3D point") from exc


def _reference_direction(value: Any) -> Vec3:
    if isinstance(value, Edge) or (isinstance(value, Mapping) and "start" in value):
        edge = Edge.from_value(value)
        return normalize(subtract(edge.end, edge.start), label="edge direction")
    for name in ("direction", "normal", "axis"):
        candidate = value.get(name) if isinstance(value, Mapping) else getattr(value, name, None)
        if candidate is not None:
            return normalize(vec3(candidate), label=f"{name} direction")
    raise InspectionError("reference has no measurable direction or normal")


def _reference_radius(value: Any) -> float:
    candidate = value.get("radius") if isinstance(value, Mapping) else getattr(value, "radius", None)
    if candidate is None:
        raise InspectionError("reference has no radius evidence")
    radius = float(candidate)
    if not math.isfinite(radius) or radius <= 0:
        raise InspectionError("radius must be finite and positive")
    return radius


def _point_edge_distance(point: Vec3, edge: Edge) -> tuple[float, Mapping[str, Any], str, Any]:
    best = math.inf
    closest = edge.start
    for first, second in itertools.pairwise(edge.polyline):
        candidate, witness = _point_segment_distance(point, first, second)
        if candidate < best:
            best, closest = candidate, witness
    return best, {"points": (point, closest)}, "analytic_polyline", "exact"


def _point_face_distance(point: Vec3, face: Face) -> tuple[float, Mapping[str, Any], str, Any]:
    best = math.inf
    closest = face.vertices[0]
    for triangle in face.triangle_indices:
        candidate, witness = _point_triangle_distance(point, *(face.vertices[index] for index in triangle))
        if candidate < best:
            best, closest = candidate, witness
    return best, {"points": (point, closest)}, "triangulated_face", "mesh_evidence"


def _point_body_distance(point: Vec3, body: Body) -> tuple[float, Mapping[str, Any], str, Any]:
    best = math.inf
    closest = body.bounding_box.center
    for triangle in body.triangle_vertices:
        candidate, witness = _point_triangle_distance(point, *triangle)
        if candidate < best:
            best, closest = candidate, witness
    return best, {"points": (point, closest)}, "triangulated_body", "mesh_evidence"


def _point_segment_distance(point: Vec3, start: Vec3, end: Vec3) -> tuple[float, Vec3]:
    direction = subtract(end, start)
    denominator = norm_squared(direction)
    if denominator <= EPSILON:
        return distance(point, start), start
    parameter = max(0.0, min(1.0, dot(subtract(point, start), direction) / denominator))
    closest = add(start, scale(direction, parameter))
    return distance(point, closest), closest


def _polyline_distance(first: Edge, second: Edge) -> tuple[float, Vec3, Vec3]:
    best = math.inf
    witness = (first.start, second.start)
    for first_segment in itertools.pairwise(first.polyline):
        for second_segment in itertools.pairwise(second.polyline):
            candidate, first_point, second_point = _segment_distance(*first_segment, *second_segment)
            if candidate < best:
                best, witness = candidate, (first_point, second_point)
    return best, *witness


def _segment_distance(first_start: Vec3, first_end: Vec3, second_start: Vec3, second_end: Vec3) -> tuple[float, Vec3, Vec3]:
    first_direction = subtract(first_end, first_start)
    second_direction = subtract(second_end, second_start)
    offset = subtract(first_start, second_start)
    a = dot(first_direction, first_direction)
    e = dot(second_direction, second_direction)
    f = dot(second_direction, offset)
    if a <= EPSILON and e <= EPSILON:
        return distance(first_start, second_start), first_start, second_start
    if a <= EPSILON:
        first_parameter = 0.0
        second_parameter = max(0.0, min(1.0, f / e))
    else:
        c = dot(first_direction, offset)
        if e <= EPSILON:
            second_parameter = 0.0
            first_parameter = max(0.0, min(1.0, -c / a))
        else:
            b = dot(first_direction, second_direction)
            denominator = a * e - b * b
            first_parameter = max(0.0, min(1.0, (b * f - c * e) / denominator)) if abs(denominator) > EPSILON else 0.0
            second_parameter = (b * first_parameter + f) / e
            if second_parameter < 0.0:
                second_parameter = 0.0
                first_parameter = max(0.0, min(1.0, -c / a))
            elif second_parameter > 1.0:
                second_parameter = 1.0
                first_parameter = max(0.0, min(1.0, (b - c) / a))
    first_point = add(first_start, scale(first_direction, first_parameter))
    second_point = add(second_start, scale(second_direction, second_parameter))
    return distance(first_point, second_point), first_point, second_point


def _point_triangle_distance(point: Vec3, first: Vec3, second: Vec3, third: Vec3) -> tuple[float, Vec3]:
    # Closest-point regions from Real-Time Collision Detection (Christer Ericson).
    first_second = subtract(second, first)
    first_third = subtract(third, first)
    first_point = subtract(point, first)
    d1, d2 = dot(first_second, first_point), dot(first_third, first_point)
    if d1 <= 0.0 and d2 <= 0.0:
        return distance(point, first), first
    second_point = subtract(point, second)
    d3, d4 = dot(first_second, second_point), dot(first_third, second_point)
    if d3 >= 0.0 and d4 <= d3:
        return distance(point, second), second
    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        parameter = d1 / (d1 - d3)
        closest = add(first, scale(first_second, parameter))
        return distance(point, closest), closest
    third_point = subtract(point, third)
    d5, d6 = dot(first_second, third_point), dot(first_third, third_point)
    if d6 >= 0.0 and d5 <= d6:
        return distance(point, third), third
    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        parameter = d2 / (d2 - d6)
        closest = add(first, scale(first_third, parameter))
        return distance(point, closest), closest
    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        parameter = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        closest = add(second, scale(subtract(third, second), parameter))
        return distance(point, closest), closest
    denominator = 1.0 / (va + vb + vc)
    v, w = vb * denominator, vc * denominator
    closest = add(first, add(scale(first_second, v), scale(first_third, w)))
    return distance(point, closest), closest


def _segment_triangle_intersection(start: Vec3, end: Vec3, first: Vec3, second: Vec3, third: Vec3, tolerance: float) -> Vec3 | None:
    direction = subtract(end, start)
    edge_one = subtract(second, first)
    edge_two = subtract(third, first)
    h = cross(direction, edge_two)
    determinant = dot(edge_one, h)
    if abs(determinant) <= tolerance:
        return None
    inverse = 1.0 / determinant
    offset = subtract(start, first)
    u = inverse * dot(offset, h)
    if u < -tolerance or u > 1.0 + tolerance:
        return None
    q = cross(offset, edge_one)
    v = inverse * dot(direction, q)
    if v < -tolerance or u + v > 1.0 + tolerance:
        return None
    parameter = inverse * dot(edge_two, q)
    if parameter < -tolerance or parameter > 1.0 + tolerance:
        return None
    return add(start, scale(direction, parameter))


def _triangle_area(first: Vec3, second: Vec3, third: Vec3) -> float:
    return 0.5 * norm(cross(subtract(second, first), subtract(third, first)))


def _triangle_edges(triangle: tuple[Vec3, Vec3, Vec3]) -> tuple[tuple[Vec3, Vec3], ...]:
    return ((triangle[0], triangle[1]), (triangle[1], triangle[2]), (triangle[2], triangle[0]))


def _append_unique(points: list[Vec3], point: Vec3, tolerance: float) -> None:
    if not any(distance(point, existing) <= tolerance for existing in points):
        points.append(point)


def _signed_area_2d(points: Sequence[Vec3], frame: PlaneFrame) -> float:
    coordinates = tuple(_to_plane(point, frame) for point in points)
    return 0.5 * sum(
        first[0] * second[1] - second[0] * first[1]
        for first, second in zip(coordinates, coordinates[1:] + coordinates[:1], strict=True)
    )


def _to_plane(point: Vec3, frame: PlaneFrame) -> tuple[float, float]:
    offset = subtract(point, frame.origin)
    assert frame.x_axis is not None
    return dot(offset, frame.x_axis), dot(offset, frame.y_axis)


def _point_in_polygon(point: tuple[float, float], polygon: Sequence[tuple[float, float]]) -> bool:
    inside = False
    previous = polygon[-1]
    for current in polygon:
        if (current[1] > point[1]) != (previous[1] > point[1]):
            denominator = previous[1] - current[1]
            intersection_x = (previous[0] - current[0]) * (point[1] - current[1]) / denominator + current[0]
            if point[0] < intersection_x:
                inside = not inside
        previous = current
    return inside


def _loop_clearance(first: Sequence[Vec3], second: Sequence[Vec3]) -> float:
    first_edge = Edge("first", first[0], first[0], tuple(first[1:]))
    second_edge = Edge("second", second[0], second[0], tuple(second[1:]))
    value, *_ = _polyline_distance(first_edge, second_edge)
    return value


def _axis_aligned_box(body: Body) -> bool:
    w, x, y, z = body.transform.rotation
    identity_rotation = abs(abs(w) - 1.0) <= 1e-12 and max(abs(x), abs(y), abs(z)) <= 1e-12
    return body.metadata.get("primitive") == "box" and identity_rotation


def _aggregate_solid_interference(
    first: Body, second: Body, tolerance: float
) -> InterferencePair:
    child_pairs = tuple(
        _interference_pair(first_leaf, second_leaf, tolerance)
        for first_leaf in _leaf_bodies(first)
        for second_leaf in _leaf_bodies(second)
    )
    if not child_pairs:
        return InterferencePair(
            first.id,
            second.id,
            "not_evaluated",
            None,
            None,
            {},
            "decomposed_solids",
            False,
            ("multi-solid component has no inspectable leaf solids",),
        )
    penetrating = tuple(pair for pair in child_pairs if pair.status == "penetration")
    contacts = tuple(pair for pair in child_pairs if pair.status == "contact")
    unknown = tuple(pair for pair in child_pairs if pair.status == "not_evaluated")
    if penetrating:
        status: InterferenceStatus = "penetration"
        volumes = tuple(pair.intersecting_volume_mm3 for pair in penetrating)
        volume = sum(value for value in volumes if value is not None) if all(
            value is not None for value in volumes
        ) else None
        clearance = 0.0
    elif contacts:
        status = "contact"
        volume = 0.0
        clearance = 0.0
    elif unknown:
        status = "not_evaluated"
        volume = None
        clearance = min(
            (pair.clearance_mm for pair in child_pairs if pair.clearance_mm is not None),
            default=None,
        )
    else:
        status = "clear"
        volume = 0.0
        clearance = min(
            (pair.clearance_mm for pair in child_pairs if pair.clearance_mm is not None),
            default=None,
        )
    diagnostics = tuple(
        diagnostic for pair in child_pairs for diagnostic in pair.diagnostics
    )
    if penetrating and volume is None:
        diagnostics += ("one or more penetrating solid-pair volumes were not evaluable",)
    return InterferencePair(
        first.id,
        second.id,
        status,
        volume,
        clearance,
        {"solid_pairs": tuple(asdict(pair) for pair in child_pairs)},
        "decomposed_solid_pairs",
        all(pair.exact for pair in child_pairs),
        diagnostics,
    )


def _leaf_bodies(body: Body, parent: Transform | None = None) -> tuple[Body, ...]:
    inherited = parent or Transform()
    combined = inherited.compose(body.transform)
    leaves: list[Body] = []
    if body.vertices or body.faces or body.triangles or body.solid is not None:
        leaves.append(
            Body(
                id=body.id,
                vertices=body.vertices,
                triangles=body.triangles,
                faces=body.faces,
                transform=combined,
                density_kg_m3=body.density_kg_m3,
                closed=body.closed,
                solid=body.solid,
                metadata=body.metadata,
            )
        )
    for child in body.solids:
        leaves.extend(_leaf_bodies(child, combined))
    return tuple(leaves)


def _body_sequence(values: Any) -> tuple[Body, ...]:
    if isinstance(values, Body) or isinstance(values, Mapping):
        return (coerce_body(values),)
    return tuple(coerce_body(value, default_id=f"body-{index + 1}") for index, value in enumerate(values))


def _mapping_values(value: Any) -> tuple[Any, ...]:
    if isinstance(value, Mapping):
        return tuple(value.values())
    return tuple(value or ())


def _coerce_vertices(value: Any) -> tuple[tuple[Vec3, ...], Mapping[str, int]]:
    if isinstance(value, Mapping):
        identifiers = tuple(str(identifier) for identifier in value)
        vertices = tuple(_vertex_position(vertex) for vertex in value.values())
        return vertices, {identifier: index for index, identifier in enumerate(identifiers)}
    vertices = tuple(_vertex_position(vertex) for vertex in value or ())
    identifiers = {
        str(getattr(vertex, "id", index)): index for index, vertex in enumerate(value or ())
    }
    return vertices, identifiers


def _vertex_position(value: Any) -> Vec3:
    if isinstance(value, Mapping):
        return vec3(value.get("position", value.get("point", value.get("coordinates"))))
    if hasattr(value, "position"):
        return vec3(value.position)
    return vec3(value)


def _coerce_triangles(value: Any, vertex_ids: Mapping[str, int]) -> tuple[tuple[int, int, int], ...]:
    triangles: list[tuple[int, int, int]] = []
    for triangle in _mapping_values(value):
        raw = triangle.get("vertices", triangle.get("indices")) if isinstance(triangle, Mapping) else getattr(triangle, "vertices", triangle)
        indices = tuple(vertex_ids.get(str(item), int(item) if isinstance(item, int) else -1) for item in raw)
        if len(indices) == 3:
            triangles.append(indices)
    return tuple(triangles)


def _coerce_face_from_mesh(value: Any, vertices: tuple[Vec3, ...], vertex_ids: Mapping[str, int], index: int) -> Face:
    if isinstance(value, Face):
        return value
    if isinstance(value, Mapping):
        raw = value.get("vertices", value.get("vertex_ids"))
        identifier = value.get("id", f"face-{index}")
    else:
        raw = getattr(value, "vertices", getattr(value, "vertex_ids", None))
        identifier = getattr(value, "id", f"face-{index}")
    if raw is None:
        return Face.from_value(value, default_id=str(identifier))
    face_vertices = tuple(vertices[vertex_ids.get(str(item), item if isinstance(item, int) else -1)] for item in raw)
    return Face(str(identifier), face_vertices)
