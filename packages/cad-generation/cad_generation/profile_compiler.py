"""Compile stable parametric sketch entities into exact OpenCascade faces."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cad_ir import (
    ArcEntity,
    CircleEntity,
    LineEntity,
    Sketch,
    SplineEntity,
    validate_sketch,
)


PROFILE_COMPILER_ID = "lattice_profile_compiler_v1"


class ProfileCompilationError(RuntimeError):
    """Stable profile-compilation failure suitable for provider diagnostics."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.details = dict(details or {})
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class CompiledProfile:
    """A single material face and canonical evidence about its compilation."""

    workplane: Any
    face: Any
    report: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _OpenCurve:
    entity: LineEntity | ArcEntity | SplineEntity
    start: tuple[float, float]
    end: tuple[float, float]


@dataclass(frozen=True, slots=True)
class _Loop:
    wire: Any
    entity_ids: tuple[str, ...]
    face: Any
    area_mm2: float


def _point(value: Any) -> tuple[float, float]:
    return (float(value.x), float(value.y))


def _world(plane: Any, point: tuple[float, float]) -> Any:
    return plane.toWorldCoords((point[0], point[1], 0.0))


def _spline_points(entity: SplineEntity) -> tuple[tuple[float, float], ...]:
    points = entity.interpolation_points or entity.control_points
    return tuple(_point(point) for point in points)


def _spline_edge(cq: Any, entity: SplineEntity, plane: Any, tolerance: float) -> Any:
    points = [_world(plane, point) for point in _spline_points(entity)]
    if entity.continuity != "C2":
        raise ProfileCompilationError(
            "unsupported_spline_definition",
            "the exact profile compiler currently supports C2 splines only",
            details={"continuity": entity.continuity, "entity_ids": [entity.id]},
        )
    if entity.interpolation_points:
        try:
            from OCP.BRepAdaptor import BRepAdaptor_Curve

            edge = cq.Edge.makeSpline(points, periodic=entity.closed, tol=tolerance)
            actual_degree = int(BRepAdaptor_Curve(edge.wrapped).Degree())
        except Exception as exc:
            raise ProfileCompilationError(
                "invalid_spline",
                "OpenCascade could not interpolate the declared spline",
                details={"entity_ids": [entity.id]},
            ) from exc
        if actual_degree != entity.degree:
            raise ProfileCompilationError(
                "unsupported_spline_definition",
                "the requested interpolation-spline degree is not produced by CadQuery",
                details={
                    "actual_degree": actual_degree,
                    "entity_ids": [entity.id],
                    "requested_degree": entity.degree,
                },
            )
        return edge
    if entity.closed:
        raise ProfileCompilationError(
            "unsupported_spline_definition",
            "closed control-point splines require an explicit knot policy",
            details={"entity_ids": [entity.id]},
        )
    actual_degree = len(points) - 1
    if actual_degree != entity.degree:
        raise ProfileCompilationError(
            "unsupported_spline_definition",
            "control-point splines compile as exact Bezier curves and require degree = points - 1",
            details={
                "actual_degree": actual_degree,
                "entity_ids": [entity.id],
                "requested_degree": entity.degree,
            },
        )
    try:
        return cq.Edge.makeBezier(points)
    except Exception as exc:
        raise ProfileCompilationError(
            "invalid_spline",
            "OpenCascade could not build the declared control-point spline",
            details={"entity_ids": [entity.id]},
        ) from exc


def _validate_arc_intent(entity: ArcEntity, tolerance: float) -> None:
    if entity.source_mode == "three_points":
        if entity.through_point is None:
            raise ProfileCompilationError(
                "invalid_arc_intent",
                "three-point arcs require their authored through point",
                details={"entity_ids": [entity.id]},
            )
        if min(
            math.dist(_point(entity.through_point), _point(entity.start)),
            math.dist(_point(entity.through_point), _point(entity.end)),
        ) <= tolerance:
            raise ProfileCompilationError(
                "invalid_arc_intent",
                "three-point arc through point must be distinct from both endpoints",
                details={"entity_ids": [entity.id]},
            )
    if entity.source_mode != "tangent":
        return
    if entity.start_tangent is None:
        raise ProfileCompilationError(
            "invalid_arc_intent",
            "tangent arcs require their authored start tangent",
            details={"entity_ids": [entity.id]},
        )
    radial = (
        entity.start.x - entity.center.x,
        entity.start.y - entity.center.y,
    )
    expected = (
        (radial[1], -radial[0])
        if entity.clockwise
        else (-radial[1], radial[0])
    )
    tangent = _point(entity.start_tangent)
    expected_length = math.hypot(*expected)
    tangent_length = math.hypot(*tangent)
    agreement = sum(
        expected[index] * tangent[index] for index in range(2)
    ) / (expected_length * tangent_length)
    if agreement < 1.0 - 1.0e-8:
        raise ProfileCompilationError(
            "invalid_arc_intent",
            "authored start tangent contradicts the declared arc direction",
            details={"entity_ids": [entity.id]},
        )


def _entity_edge(
    cq: Any,
    entity: LineEntity | ArcEntity | SplineEntity,
    plane: Any,
    tolerance: float,
) -> Any:
    if isinstance(entity, LineEntity):
        return cq.Edge.makeLine(_world(plane, _point(entity.start)), _world(plane, _point(entity.end)))
    if isinstance(entity, ArcEntity):
        _validate_arc_intent(entity, tolerance)
        center = _point(entity.center)
        start = _point(entity.start)
        start_angle = math.atan2(start[1] - center[1], start[0] - center[0])
        sign = -1.0 if entity.clockwise else 1.0
        middle_angle = start_angle + sign * math.radians(entity.sweep_degrees) / 2.0
        middle = (
            center[0] + entity.radius_mm * math.cos(middle_angle),
            center[1] + entity.radius_mm * math.sin(middle_angle),
        )
        try:
            edge = cq.Edge.makeThreePointArc(
                _world(plane, start),
                _world(plane, middle),
                _world(plane, _point(entity.end)),
            )
        except Exception as exc:
            raise ProfileCompilationError(
                "invalid_arc",
                "OpenCascade could not build the declared arc",
                details={"entity_ids": [entity.id]},
            ) from exc
        expected_length = entity.radius_mm * math.radians(entity.sweep_degrees)
        if not math.isclose(edge.Length(), expected_length, rel_tol=1.0e-8, abs_tol=tolerance):
            raise ProfileCompilationError(
                "invalid_arc",
                "kernel arc does not preserve the declared direction and sweep",
                details={"entity_ids": [entity.id]},
            )
        return edge
    return _spline_edge(cq, entity, plane, tolerance)


def _cluster_endpoints(
    curves: Sequence[_OpenCurve],
    tolerance: float,
) -> tuple[list[int], dict[int, list[tuple[int, int]]]]:
    endpoints = [
        point
        for curve in curves
        for point in (curve.start, curve.end)
    ]
    parents = list(range(len(endpoints)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left: int, right: int) -> None:
        first = find(left)
        second = find(right)
        if first != second:
            parents[max(first, second)] = min(first, second)

    for left, first in enumerate(endpoints):
        for right in range(left + 1, len(endpoints)):
            if math.dist(first, endpoints[right]) <= tolerance:
                union(left, right)
    roots = [find(index) for index in range(len(endpoints))]
    clusters: dict[int, list[int]] = defaultdict(list)
    for index, root in enumerate(roots):
        clusters[root].append(index)
    for members in clusters.values():
        if any(
            math.dist(endpoints[left], endpoints[right]) > tolerance
            for position, left in enumerate(members)
            for right in members[position + 1 :]
        ):
            raise ProfileCompilationError(
                "ambiguous_profile_endpoints",
                "transitive endpoint clustering exceeds the sketch tolerance",
            )
    normalized_roots = {
        root: index
        for index, root in enumerate(
            sorted(
                clusters,
                key=lambda item: (
                    min(endpoints[index][0] for index in clusters[item]),
                    min(endpoints[index][1] for index in clusters[item]),
                    item,
                ),
            )
        )
    }
    nodes = [normalized_roots[root] for root in roots]
    adjacency: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for curve_index in range(len(curves)):
        adjacency[nodes[curve_index * 2]].append((curve_index, 0))
        adjacency[nodes[curve_index * 2 + 1]].append((curve_index, 1))
    return nodes, adjacency


def _open_curve_loops(
    cq: Any,
    curves: Sequence[_OpenCurve],
    plane: Any,
    tolerance: float,
) -> list[tuple[Any, tuple[str, ...]]]:
    if not curves:
        return []
    nodes, adjacency = _cluster_endpoints(curves, tolerance)
    bad_nodes = sorted(node for node, edges in adjacency.items() if len(edges) != 2)
    if bad_nodes:
        degrees = {str(node): len(adjacency[node]) for node in bad_nodes}
        code = "non_manifold_profile" if any(value > 2 for value in degrees.values()) else "open_profile"
        raise ProfileCompilationError(
            code,
            "profile endpoint graph must have degree two at every node",
            details={"endpoint_degrees": degrees},
        )

    unused = set(range(len(curves)))
    loops: list[tuple[Any, tuple[str, ...]]] = []
    while unused:
        seed = min(unused, key=lambda index: curves[index].entity.id)
        seed_nodes = (nodes[seed * 2], nodes[seed * 2 + 1])
        current = min(seed_nodes)
        start = current
        ordered: list[tuple[int, bool]] = []
        while True:
            candidates = sorted(
                (item for item in adjacency[current] if item[0] in unused),
                key=lambda item: (curves[item[0]].entity.id, item[1]),
            )
            if not candidates:
                if current == start:
                    break
                raise ProfileCompilationError("open_profile", "profile traversal ended before closure")
            curve_index, endpoint_index = candidates[0]
            unused.remove(curve_index)
            reverse = endpoint_index == 1
            ordered.append((curve_index, reverse))
            current = nodes[curve_index * 2 + (0 if reverse else 1)]
            if current == start:
                break
        edges = []
        for curve_index, reverse in ordered:
            edge = _entity_edge(cq, curves[curve_index].entity, plane, tolerance)
            edges.append(edge.reverse() if reverse else edge)
        try:
            connected = cq.Wire.combine(edges, tol=tolerance)
        except Exception as exc:
            raise ProfileCompilationError(
                "invalid_profile_wire",
                "OpenCascade could not assemble a profile wire",
                details={"entity_ids": sorted(curves[index].entity.id for index, _ in ordered)},
            ) from exc
        if len(connected) != 1:
            raise ProfileCompilationError(
                "endpoint_gap",
                "profile endpoints could not be connected within the sketch tolerance",
                details={"entity_ids": sorted(curves[index].entity.id for index, _ in ordered)},
            )
        wire = connected[0]
        entity_ids = tuple(sorted(curves[index].entity.id for index, _ in ordered))
        if not wire.IsClosed() or not wire.isValid():
            raise ProfileCompilationError(
                "invalid_profile_wire",
                "assembled profile wire is not closed and valid",
                details={"entity_ids": list(entity_ids)},
            )
        loops.append((wire, entity_ids))
    return loops


def _loop_face(cq: Any, wire: Any, entity_ids: Sequence[str]) -> _Loop:
    try:
        face = cq.Face.makeFromWires(wire)
        area = abs(float(face.Area()))
    except Exception as exc:
        raise ProfileCompilationError(
            "invalid_profile_region",
            "OpenCascade could not make a planar face from a profile loop",
            details={"entity_ids": sorted(entity_ids)},
        ) from exc
    if not face.isValid() or area <= 1.0e-12:
        raise ProfileCompilationError(
            "self_intersection",
            "profile loop does not bound one valid positive-area planar region",
            details={"entity_ids": sorted(entity_ids)},
        )
    return _Loop(wire=wire, entity_ids=tuple(sorted(entity_ids)), face=face, area_mm2=area)


def _material_face(cq: Any, loops: Sequence[_Loop], tolerance: float) -> tuple[Any, int]:
    try:
        from OCP.BRepClass import BRepClass_FaceClassifier
        from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    except ImportError as exc:
        raise ProfileCompilationError(
            "capability_missing", "OpenCascade face classification is unavailable"
        ) from exc

    depths: list[int] = []
    for index, loop in enumerate(loops):
        point = loop.wire.Vertices()[0].Center().toPnt()
        depth = 0
        for other_index, other in enumerate(loops):
            if other_index == index:
                continue
            state = BRepClass_FaceClassifier(other.face.wrapped, point, tolerance).State()
            if state == TopAbs_ON:
                raise ProfileCompilationError(
                    "touching_profile_loops",
                    "profile loops touch within the sketch tolerance",
                    details={
                        "entity_ids": sorted((*loop.entity_ids, *other.entity_ids)),
                    },
                )
            if state == TopAbs_IN:
                depth += 1
        depths.append(depth)

    material_regions = [index for index, depth in enumerate(depths) if depth % 2 == 0]
    if len(material_regions) != 1 or depths[material_regions[0]] != 0:
        code = "unsupported_nested_profile" if any(depth >= 2 for depth in depths) else "unsupported_disjoint_profile"
        raise ProfileCompilationError(
            code,
            "solid profile requires exactly one outer material region without nested islands",
            details={"loop_depths": sorted(depths)},
        )
    outer_index = material_regions[0]
    holes = [
        loop.wire
        for index, loop in enumerate(loops)
        if index != outer_index and depths[index] == 1
    ]
    try:
        face = cq.Face.makeFromWires(loops[outer_index].wire, holes)
    except Exception as exc:
        raise ProfileCompilationError(
            "invalid_profile_region", "OpenCascade could not build the material profile face"
        ) from exc
    if not face.isValid() or face.Area() <= 1.0e-12:
        raise ProfileCompilationError(
            "invalid_profile_region", "compiled material profile face is not valid"
        )
    return face, len(holes)


def compile_sketch_profile(cq: Any, spec: Mapping[str, Any], plane: Any) -> CompiledProfile:
    """Compile one persisted sketch into a validated exact material face."""

    try:
        sketch = Sketch.model_validate(spec)
    except Exception as exc:
        raise ProfileCompilationError(
            "invalid_profile", "sketch profile does not match the ParametricDocument sketch schema"
        ) from exc
    tolerance = float(sketch.solver_tolerance)
    report = validate_sketch(sketch, tolerance=tolerance)
    if report.diagnostics:
        diagnostic = report.diagnostics[0]
        raise ProfileCompilationError(
            diagnostic.code,
            diagnostic.message,
            details={"entity_ids": list(diagnostic.entity_ids)},
        )
    if report.state == "empty":
        raise ProfileCompilationError("empty_profile", "sketch has no non-construction geometry")
    active = [entity for entity in sketch.entities if not entity.construction]
    construction = [entity for entity in sketch.entities if entity.construction]
    open_curves: list[_OpenCurve] = []
    raw_loops: list[tuple[Any, tuple[str, ...]]] = []
    spline_modes: Counter[str] = Counter()
    for entity in active:
        if isinstance(entity, CircleEntity):
            try:
                wire = cq.Wire.makeCircle(
                    entity.radius_mm,
                    _world(plane, _point(entity.center)),
                    plane.zDir,
                )
            except Exception as exc:
                raise ProfileCompilationError(
                    "invalid_circle",
                    "OpenCascade could not build the declared profile circle",
                    details={"entity_ids": [entity.id]},
                ) from exc
            raw_loops.append((wire, (entity.id,)))
            continue
        if isinstance(entity, SplineEntity):
            spline_modes["interpolation" if entity.interpolation_points else "control_bezier"] += 1
            if entity.closed:
                edge = _spline_edge(cq, entity, plane, tolerance)
                wire = cq.Wire.assembleEdges([edge])
                if not wire.IsClosed() or not wire.isValid():
                    raise ProfileCompilationError(
                        "invalid_spline",
                        "closed spline did not produce a valid closed profile wire",
                        details={"entity_ids": [entity.id]},
                    )
                raw_loops.append((wire, (entity.id,)))
                continue
            points = _spline_points(entity)
            open_curves.append(_OpenCurve(entity, points[0], points[-1]))
            continue
        open_curves.append(_OpenCurve(entity, _point(entity.start), _point(entity.end)))
    raw_loops.extend(_open_curve_loops(cq, open_curves, plane, tolerance))
    loops = [_loop_face(cq, wire, entity_ids) for wire, entity_ids in raw_loops]
    loops.sort(key=lambda item: (-item.area_mm2, item.entity_ids))
    face, hole_count = _material_face(cq, loops, tolerance)
    counts = Counter(entity.kind for entity in active)
    compiled_report = {
        "active_entity_ids": sorted(entity.id for entity in active),
        "construction_entity_count": len(construction),
        "curve_counts": {key: counts[key] for key in sorted(counts)},
        "exact_kernel": True,
        "hole_count": hole_count,
        "loop_count": len(loops),
        "outer_region_count": 1,
        "profile_area_mm2": float(face.Area()),
        "profile_id": sketch.id,
        "schema_version": 1,
        "spline_modes": {key: spline_modes[key] for key in sorted(spline_modes)},
        "tolerance_mm": tolerance,
    }
    return CompiledProfile(
        workplane=cq.Workplane(plane).newObject([face]),
        face=face,
        report=compiled_report,
    )


__all__ = [
    "PROFILE_COMPILER_ID",
    "CompiledProfile",
    "ProfileCompilationError",
    "compile_sketch_profile",
]
