"""Deterministic sketch constraint solving and independent diagnostics.

The implementation is deliberately kernel-independent.  It uses a bounded
Levenberg-Marquardt iteration over the explicit sketch coordinates, reports
rank-derived degrees of freedom, and independently checks every solved
dimension/constraint before a result can be accepted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from ._parametric_common import FrozenModel, finite_float
from .sketch import (
    ArcEntity,
    CircleEntity,
    Constraint,
    Dimension,
    GeometryError,
    LineEntity,
    Point2D,
    PointReference,
    Sketch,
    SketchEntity,
    SplineEntity,
    cross,
    distance,
    dot,
    entity_intersections,
    normalized,
    subtract,
    validate_sketch,
)

SolverStatus = Literal[
    "under_constrained", "fully_constrained", "over_constrained", "invalid"
]

__all__ = [
    "SolveResult",
    "SolverDiagnostic",
    "SolverStatus",
    "constraints_intersect",
    "solve_sketch",
    "validate_solved_sketch",
]


class SolverDiagnostic(FrozenModel):
    code: str
    message: str
    record_ids: tuple[str, ...] = ()
    residual: float | None = None
    tolerance: float | None = None


class SolveResult(FrozenModel):
    status: SolverStatus
    accepted: bool
    degrees_of_freedom: int = Field(ge=0)
    sketch: Sketch
    diagnostics: tuple[SolverDiagnostic, ...] = ()
    conflicting_record_ids: tuple[str, ...] = ()
    redundant_record_ids: tuple[str, ...] = ()
    iterations: int = Field(ge=0)
    tolerance: float = Field(gt=0)
    max_residual: float = Field(ge=0)
    independently_validated: bool = False

    @property
    def minimal_conflicting_constraint_set(self) -> tuple[str, ...]:
        return self.conflicting_record_ids


@dataclass(frozen=True)
class _VariableSpec:
    entity_id: str
    kind: str
    start: int
    stop: int
    point_count: int = 0
    uses_interpolation: bool = False


@dataclass(frozen=True)
class _Layout:
    specs: tuple[_VariableSpec, ...]
    initial: tuple[float, ...]
    templates: dict[str, SketchEntity]


@dataclass(frozen=True)
class _ResidualGroup:
    record_id: str
    residuals: tuple[float, ...]
    tolerance: float


def _build_layout(sketch: Sketch) -> _Layout:
    values: list[float] = []
    specs: list[_VariableSpec] = []
    templates: dict[str, SketchEntity] = {}
    for entity in sketch.entities:
        templates[entity.id] = entity
        start = len(values)
        if isinstance(entity, LineEntity):
            values.extend((entity.start.x, entity.start.y, entity.end.x, entity.end.y))
            kind = "line"
            point_count = 2
            uses_interpolation = False
        elif isinstance(entity, CircleEntity):
            values.extend((entity.center.x, entity.center.y, entity.radius_mm))
            kind = "circle"
            point_count = 1
            uses_interpolation = False
        elif isinstance(entity, ArcEntity):
            start_angle = math.atan2(
                entity.start.y - entity.center.y, entity.start.x - entity.center.x
            )
            values.extend(
                (
                    entity.center.x,
                    entity.center.y,
                    entity.radius_mm,
                    start_angle,
                    math.radians(entity.sweep_degrees),
                )
            )
            kind = "arc"
            point_count = 2
            uses_interpolation = False
        else:
            points = entity.interpolation_points or entity.control_points
            for point in points:
                values.extend((point.x, point.y))
            kind = "spline"
            point_count = len(points)
            uses_interpolation = bool(entity.interpolation_points)
        specs.append(
            _VariableSpec(
                entity_id=entity.id,
                kind=kind,
                start=start,
                stop=len(values),
                point_count=point_count,
                uses_interpolation=uses_interpolation,
            )
        )
    return _Layout(specs=tuple(specs), initial=tuple(values), templates=templates)


def _entities_from_vector(layout: _Layout, vector: list[float]) -> dict[str, SketchEntity]:
    entities: dict[str, SketchEntity] = {}
    for spec in layout.specs:
        template = layout.templates[spec.entity_id]
        values = vector[spec.start : spec.stop]
        if isinstance(template, LineEntity):
            entity: SketchEntity = LineEntity(
                id=template.id,
                start=Point2D(x=values[0], y=values[1]),
                end=Point2D(x=values[2], y=values[3]),
                construction=template.construction,
            )
        elif isinstance(template, CircleEntity):
            entity = CircleEntity(
                id=template.id,
                center=Point2D(x=values[0], y=values[1]),
                radius_mm=values[2],
                construction=template.construction,
            )
        elif isinstance(template, ArcEntity):
            center = Point2D(x=values[0], y=values[1])
            radius = values[2]
            start_angle = values[3]
            sweep = values[4]
            direction = -1.0 if template.clockwise else 1.0
            entity = ArcEntity(
                id=template.id,
                center=center,
                radius_mm=radius,
                start=Point2D(
                    x=center.x + radius * math.cos(start_angle),
                    y=center.y + radius * math.sin(start_angle),
                ),
                end=Point2D(
                    x=center.x + radius * math.cos(start_angle + direction * sweep),
                    y=center.y + radius * math.sin(start_angle + direction * sweep),
                ),
                clockwise=template.clockwise,
                sweep_degrees=math.degrees(sweep),
                source_mode="center_endpoints",
                construction=template.construction,
            )
        else:
            points = tuple(
                Point2D(x=values[index], y=values[index + 1])
                for index in range(0, len(values), 2)
            )
            updates = {
                "interpolation_points": points if spec.uses_interpolation else (),
                "control_points": () if spec.uses_interpolation else points,
            }
            entity = SplineEntity.model_validate(
                {**template.model_dump(mode="python"), **updates}
            )
        entities[entity.id] = entity
    return entities


def _reference_point(
    entities: dict[str, SketchEntity], reference: PointReference
) -> Point2D:
    entity = entities[reference.entity_id]
    if reference.point == "center":
        if isinstance(entity, (CircleEntity, ArcEntity)):
            return entity.center
        if isinstance(entity, LineEntity):
            return Point2D(
                x=(entity.start.x + entity.end.x) / 2,
                y=(entity.start.y + entity.end.y) / 2,
            )
    if isinstance(entity, (LineEntity, ArcEntity)):
        if reference.point == "start":
            return entity.start
        if reference.point == "end":
            return entity.end
        if reference.point in {"mid", "entity"}:
            if isinstance(entity, LineEntity):
                return Point2D(
                    x=(entity.start.x + entity.end.x) / 2,
                    y=(entity.start.y + entity.end.y) / 2,
                )
            start_angle = math.atan2(
                entity.start.y - entity.center.y, entity.start.x - entity.center.x
            )
            direction = -1.0 if entity.clockwise else 1.0
            mid_angle = start_angle + direction * math.radians(entity.sweep_degrees) / 2
            return Point2D(
                x=entity.center.x + entity.radius_mm * math.cos(mid_angle),
                y=entity.center.y + entity.radius_mm * math.sin(mid_angle),
            )
    if isinstance(entity, CircleEntity) and reference.point in {"center", "entity"}:
        return entity.center
    if isinstance(entity, SplineEntity):
        points = entity.interpolation_points or entity.control_points
        if reference.point == "start":
            return points[0]
        if reference.point == "end":
            return points[-1]
        if reference.point in {"mid", "entity"}:
            return points[len(points) // 2]
    raise GeometryError(
        "invalid_reference",
        f"point selector {reference.point!r} is invalid for {type(entity).__name__}",
        entity_ids=(entity.id,),
    )


def _curve_length(entity: SketchEntity) -> float:
    if isinstance(entity, LineEntity):
        return entity.length
    if isinstance(entity, ArcEntity):
        return entity.radius_mm * math.radians(entity.sweep_degrees)
    if isinstance(entity, CircleEntity):
        return 2.0 * math.pi * entity.radius_mm
    points = entity.interpolation_points or entity.control_points
    total = sum(distance(first, second) for first, second in zip(points, points[1:], strict=False))
    if entity.closed:
        total += distance(points[-1], points[0])
    return total


def _line_direction(entity: SketchEntity) -> Point2D:
    if not isinstance(entity, LineEntity):
        raise GeometryError(
            "invalid_constraint",
            "constraint requires line entities",
            entity_ids=(entity.id,),
        )
    return normalized(subtract(entity.end, entity.start))


def _radius(entity: SketchEntity) -> float:
    if not isinstance(entity, (CircleEntity, ArcEntity)):
        raise GeometryError(
            "invalid_constraint",
            "radius constraint requires a circle or arc",
            entity_ids=(entity.id,),
        )
    return entity.radius_mm


def _center(entity: SketchEntity) -> Point2D:
    if not isinstance(entity, (CircleEntity, ArcEntity)):
        raise GeometryError(
            "invalid_constraint",
            "concentric constraint requires circles or arcs",
            entity_ids=(entity.id,),
        )
    return entity.center


def _dimension_residual(
    dimension: Dimension, entities: dict[str, SketchEntity]
) -> tuple[float, ...]:
    target = dimension.value.value
    if dimension.kind == "length":
        return (_curve_length(entities[dimension.entity_ids[0]]) - target,)
    if dimension.kind in {
        "horizontal_distance",
        "vertical_distance",
        "point_distance",
    }:
        first = _reference_point(entities, dimension.references[0])
        second = _reference_point(entities, dimension.references[1])
        if dimension.kind == "horizontal_distance":
            return (second.x - first.x - target,)
        if dimension.kind == "vertical_distance":
            return (second.y - first.y - target,)
        return (distance(first, second) - target,)
    if dimension.kind == "angle":
        first = _line_direction(entities[dimension.entity_ids[0]])
        second = _line_direction(entities[dimension.entity_ids[1]])
        actual = math.atan2(abs(cross(first, second)), dot(first, second))
        return (actual - math.radians(target),)
    radius = _radius(entities[dimension.entity_ids[0]])
    actual = radius if dimension.kind == "radius" else radius * 2.0
    return (actual - target,)


def _distance_to_line(point: Point2D, line: LineEntity) -> float:
    direction = subtract(line.end, line.start)
    return abs(cross(direction, subtract(point, line.start))) / line.length


def _tangent_residual(first: SketchEntity, second: SketchEntity) -> float:
    if isinstance(first, LineEntity) and isinstance(second, (CircleEntity, ArcEntity)):
        return _distance_to_line(second.center, first) - second.radius_mm
    if isinstance(second, LineEntity) and isinstance(first, (CircleEntity, ArcEntity)):
        return _distance_to_line(first.center, second) - first.radius_mm
    if isinstance(first, (CircleEntity, ArcEntity)) and isinstance(
        second, (CircleEntity, ArcEntity)
    ):
        return distance(first.center, second.center) - first.radius_mm - second.radius_mm
    raise GeometryError(
        "invalid_constraint",
        "tangent constraint supports line-circle/arc or circle/arc pairs",
        entity_ids=(first.id, second.id),
    )


def _constraint_residual(
    constraint: Constraint,
    entities: dict[str, SketchEntity],
    layout: _Layout,
    vector: list[float],
) -> tuple[float, ...]:
    selected = [entities[entity_id] for entity_id in constraint.entity_ids]
    if constraint.kind == "horizontal":
        direction = _line_direction(selected[0])
        return (direction.y,)
    if constraint.kind == "vertical":
        direction = _line_direction(selected[0])
        return (direction.x,)
    if constraint.kind == "coincident":
        first = _reference_point(entities, constraint.references[0])
        second = _reference_point(entities, constraint.references[1])
        return (first.x - second.x, first.y - second.y)
    if constraint.kind == "tangent":
        return (_tangent_residual(selected[0], selected[1]),)
    if constraint.kind == "equal":
        first, second = selected
        if isinstance(first, LineEntity) and isinstance(second, LineEntity):
            return (first.length - second.length,)
        if isinstance(first, (CircleEntity, ArcEntity)) and isinstance(
            second, (CircleEntity, ArcEntity)
        ):
            return (first.radius_mm - second.radius_mm,)
        raise GeometryError(
            "invalid_constraint",
            "equal requires two lines or two circular curves",
            entity_ids=constraint.entity_ids,
        )
    if constraint.kind == "parallel":
        return (cross(_line_direction(selected[0]), _line_direction(selected[1])),)
    if constraint.kind == "perpendicular":
        return (dot(_line_direction(selected[0]), _line_direction(selected[1])),)
    if constraint.kind == "concentric":
        first = _center(selected[0])
        second = _center(selected[1])
        return (first.x - second.x, first.y - second.y)
    if constraint.kind == "fixed":
        residuals = []
        spec_by_id = {spec.entity_id: spec for spec in layout.specs}
        for entity_id in constraint.entity_ids:
            spec = spec_by_id[entity_id]
            residuals.extend(
                vector[index] - layout.initial[index]
                for index in range(spec.start, spec.stop)
            )
        return tuple(residuals)
    raise AssertionError(constraint.kind)


def _residual_groups(
    sketch: Sketch,
    layout: _Layout,
    vector: list[float],
    *,
    active_record_ids: set[str] | None = None,
) -> tuple[_ResidualGroup, ...]:
    entities = _entities_from_vector(layout, vector)
    groups: list[_ResidualGroup] = []
    for dimension in sketch.dimensions:
        if not dimension.driving:
            continue
        if active_record_ids is not None and dimension.id not in active_record_ids:
            continue
        tolerance = (
            math.radians(dimension.tolerance)
            if dimension.kind == "angle"
            else dimension.tolerance
        )
        groups.append(
            _ResidualGroup(
                record_id=dimension.id,
                residuals=_dimension_residual(dimension, entities),
                tolerance=tolerance,
            )
        )
    for constraint in sketch.constraints:
        if active_record_ids is not None and constraint.id not in active_record_ids:
            continue
        groups.append(
            _ResidualGroup(
                record_id=constraint.id,
                residuals=_constraint_residual(
                    constraint, entities, layout, vector
                ),
                tolerance=constraint.tolerance,
            )
        )
    return tuple(groups)


def _flatten(groups: tuple[_ResidualGroup, ...]) -> list[float]:
    return [residual for group in groups for residual in group.residuals]


def _normalized_max(groups: tuple[_ResidualGroup, ...]) -> float:
    return max(
        (
            abs(residual) / group.tolerance
            for group in groups
            for residual in group.residuals
        ),
        default=0.0,
    )


def _jacobian(
    sketch: Sketch,
    layout: _Layout,
    vector: list[float],
    *,
    active_record_ids: set[str] | None,
) -> tuple[list[list[float]], tuple[_ResidualGroup, ...]]:
    groups = _residual_groups(
        sketch, layout, vector, active_record_ids=active_record_ids
    )
    baseline = _flatten(groups)
    jacobian = [[0.0 for _ in vector] for _ in baseline]
    for column in range(len(vector)):
        step = 1e-6 * max(1.0, abs(vector[column]))
        perturbed = vector.copy()
        perturbed[column] += step
        try:
            values = _flatten(
                _residual_groups(
                    sketch,
                    layout,
                    perturbed,
                    active_record_ids=active_record_ids,
                )
            )
        except (ValueError, GeometryError):
            perturbed[column] = vector[column] - step
            values = _flatten(
                _residual_groups(
                    sketch,
                    layout,
                    perturbed,
                    active_record_ids=active_record_ids,
                )
            )
            step = -step
        for row, (current, base) in enumerate(zip(values, baseline, strict=True)):
            jacobian[row][column] = (current - base) / step
    return jacobian, groups


def _solve_linear(matrix: list[list[float]], values: list[float]) -> list[float] | None:
    size = len(values)
    augmented = [row.copy() + [values[index]] for index, row in enumerate(matrix)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) <= 1e-18:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        for item in range(column, size + 1):
            augmented[column][item] /= divisor
        for row in range(size):
            if row == column:
                continue
            factor = augmented[row][column]
            if factor == 0:
                continue
            for item in range(column, size + 1):
                augmented[row][item] -= factor * augmented[column][item]
    return [augmented[index][size] for index in range(size)]


def _rank(matrix: list[list[float]], *, tolerance: float = 1e-7) -> int:
    if not matrix:
        return 0
    work = [row.copy() for row in matrix]
    rows = len(work)
    columns = len(work[0])
    rank = 0
    for column in range(columns):
        pivot = max(range(rank, rows), key=lambda row: abs(work[row][column]))
        pivot_value = abs(work[pivot][column])
        column_scale = max(abs(work[row][column]) for row in range(rank, rows))
        if pivot_value <= tolerance * max(1.0, column_scale):
            continue
        work[rank], work[pivot] = work[pivot], work[rank]
        divisor = work[rank][column]
        for item in range(column, columns):
            work[rank][item] /= divisor
        for row in range(rows):
            if row == rank:
                continue
            factor = work[row][column]
            if abs(factor) <= tolerance:
                continue
            for item in range(column, columns):
                work[row][item] -= factor * work[rank][item]
        rank += 1
        if rank == rows:
            break
    return rank


def _iterate(
    sketch: Sketch,
    layout: _Layout,
    *,
    active_record_ids: set[str] | None = None,
    max_iterations: int = 80,
) -> tuple[list[float], tuple[_ResidualGroup, ...], int]:
    vector = list(layout.initial)
    damping = 1e-6
    groups = _residual_groups(
        sketch, layout, vector, active_record_ids=active_record_ids
    )
    if not groups:
        return vector, groups, 0
    for iteration in range(max_iterations):
        jacobian, groups = _jacobian(
            sketch,
            layout,
            vector,
            active_record_ids=active_record_ids,
        )
        residuals = _flatten(groups)
        if _normalized_max(groups) <= 1.0:
            return vector, groups, iteration
        variable_count = len(vector)
        normal = [[0.0 for _ in range(variable_count)] for _ in range(variable_count)]
        gradient = [0.0 for _ in range(variable_count)]
        for row_index, row in enumerate(jacobian):
            residual = residuals[row_index]
            for first in range(variable_count):
                gradient[first] += row[first] * residual
                for second in range(first, variable_count):
                    normal[first][second] += row[first] * row[second]
        for first in range(variable_count):
            for second in range(first):
                normal[first][second] = normal[second][first]
            normal[first][first] += damping
        delta = _solve_linear(normal, [-value for value in gradient])
        if delta is None:
            damping *= 10.0
            continue
        current_score = sum(value * value for value in residuals)
        accepted = False
        for factor in (1.0, 0.5, 0.25, 0.1, 0.05, 0.01):
            candidate = [
                value + factor * step for value, step in zip(vector, delta, strict=True)
            ]
            try:
                candidate_groups = _residual_groups(
                    sketch,
                    layout,
                    candidate,
                    active_record_ids=active_record_ids,
                )
            except (ValueError, GeometryError):
                continue
            score = sum(value * value for value in _flatten(candidate_groups))
            if score < current_score:
                vector = candidate
                groups = candidate_groups
                damping = max(1e-12, damping / 3.0)
                accepted = True
                break
        if not accepted:
            damping *= 10.0
            if max((abs(value) for value in delta), default=0.0) <= 1e-12:
                return vector, groups, iteration + 1
    return vector, groups, max_iterations


def _record_ids(sketch: Sketch) -> tuple[str, ...]:
    return tuple(
        sorted(
            dimension.id for dimension in sketch.dimensions if dimension.driving
        )
        + sorted(constraint.id for constraint in sketch.constraints)
    )


def _minimal_conflict(
    sketch: Sketch,
    layout: _Layout,
    record_ids: tuple[str, ...],
) -> tuple[str, ...]:
    if len(record_ids) > 32:
        return record_ids
    candidate = set(record_ids)
    for record_id in record_ids:
        trial = candidate - {record_id}
        if not trial:
            continue
        try:
            _, groups, _ = _iterate(
                sketch, layout, active_record_ids=trial, max_iterations=50
            )
        except (ValueError, GeometryError):
            candidate = trial
            continue
        if _normalized_max(groups) > 1.0:
            candidate = trial
    return tuple(sorted(candidate))


def _redundant_records(
    sketch: Sketch,
    layout: _Layout,
    vector: list[float],
    record_ids: tuple[str, ...],
    full_rank: int,
) -> tuple[str, ...]:
    redundant = []
    all_ids = set(record_ids)
    for record_id in record_ids:
        active = all_ids - {record_id}
        jacobian, _ = _jacobian(
            sketch, layout, vector, active_record_ids=active
        )
        if _rank(jacobian) == full_rank:
            redundant.append(record_id)
    return tuple(redundant)


def validate_solved_sketch(
    sketch: Sketch, *, tolerance: float | None = None
) -> tuple[SolverDiagnostic, ...]:
    """Re-evaluate solved coordinates without trusting stored solver status."""

    effective_tolerance = sketch.solver_tolerance if tolerance is None else finite_float(
        tolerance, label="validation tolerance"
    )
    layout = _build_layout(sketch)
    vector = list(layout.initial)
    diagnostics: list[SolverDiagnostic] = []
    try:
        groups = _residual_groups(sketch, layout, vector)
    except (ValueError, GeometryError) as exc:
        code = exc.code if isinstance(exc, GeometryError) else "invalid_geometry"
        return (SolverDiagnostic(code=code, message=str(exc)),)
    for group in groups:
        allowed = max(group.tolerance, effective_tolerance)
        residual = max((abs(value) for value in group.residuals), default=0.0)
        if residual > allowed:
            diagnostics.append(
                SolverDiagnostic(
                    code="constraint_residual",
                    message=f"{group.record_id} exceeds deterministic tolerance",
                    record_ids=(group.record_id,),
                    residual=residual,
                    tolerance=allowed,
                )
            )
    profile = validate_sketch(sketch, tolerance=effective_tolerance)
    diagnostics.extend(
        SolverDiagnostic(
            code=item.code,
            message=item.message,
            record_ids=item.entity_ids,
        )
        for item in profile.diagnostics
    )
    return tuple(
        sorted(diagnostics, key=lambda item: (item.code, item.record_ids, item.message))
    )


def solve_sketch(
    sketch: Sketch,
    *,
    tolerance: float = 1e-7,
    max_iterations: int = 80,
) -> SolveResult:
    """Solve and classify a sketch without silently accepting partial results."""

    tolerance = finite_float(tolerance, label="solver tolerance")
    if tolerance <= 0:
        raise ValueError("solver tolerance must be positive")
    if max_iterations <= 0:
        raise ValueError("max_iterations must be positive")
    layout = _build_layout(sketch)
    if not layout.initial:
        solved = Sketch.model_validate(
            {
                **sketch.model_dump(mode="python"),
                "solver_status": "fully_constrained",
                "degrees_of_freedom": 0,
                "solver_tolerance": tolerance,
            }
        )
        return SolveResult(
            status="fully_constrained",
            accepted=True,
            degrees_of_freedom=0,
            sketch=solved,
            iterations=0,
            tolerance=tolerance,
            max_residual=0.0,
            independently_validated=True,
        )
    try:
        vector, groups, iterations = _iterate(
            sketch, layout, max_iterations=max_iterations
        )
        jacobian, groups = _jacobian(
            sketch, layout, vector, active_record_ids=None
        )
        entities = _entities_from_vector(layout, vector)
    except (ValueError, GeometryError) as exc:
        code = exc.code if isinstance(exc, GeometryError) else "invalid_geometry"
        invalid = Sketch.model_validate(
            {
                **sketch.model_dump(mode="python"),
                "solver_status": "invalid",
                "degrees_of_freedom": len(layout.initial),
                "solver_tolerance": tolerance,
            }
        )
        return SolveResult(
            status="invalid",
            accepted=False,
            degrees_of_freedom=len(layout.initial),
            sketch=invalid,
            diagnostics=(SolverDiagnostic(code=code, message=str(exc)),),
            iterations=0,
            tolerance=tolerance,
            max_residual=1e308,
            independently_validated=False,
        )
    rank = _rank(jacobian)
    degrees_of_freedom = max(0, len(layout.initial) - rank)
    normalized_residual = _normalized_max(groups)
    max_residual = max(
        (abs(value) for group in groups for value in group.residuals), default=0.0
    )
    record_ids = _record_ids(sketch)
    conflicting: tuple[str, ...] = ()
    redundant: tuple[str, ...] = ()
    diagnostics: list[SolverDiagnostic] = []
    if normalized_residual > 1.0:
        status: SolverStatus = "over_constrained"
        conflicting = _minimal_conflict(sketch, layout, record_ids)
        diagnostics.append(
            SolverDiagnostic(
                code="conflicting_constraints",
                message="driving records cannot be satisfied simultaneously",
                record_ids=conflicting,
                residual=max_residual,
                tolerance=tolerance,
            )
        )
    else:
        redundant = _redundant_records(
            sketch, layout, vector, record_ids, rank
        )
        if redundant:
            status = "over_constrained"
            diagnostics.append(
                SolverDiagnostic(
                    code="redundant_constraints",
                    message="driving records contain redundant constraints",
                    record_ids=redundant,
                )
            )
        elif degrees_of_freedom:
            status = "under_constrained"
            diagnostics.append(
                SolverDiagnostic(
                    code="remaining_degrees_of_freedom",
                    message=f"sketch has {degrees_of_freedom} unconstrained degrees of freedom",
                )
            )
        else:
            status = "fully_constrained"
    solved_sketch = Sketch.model_validate(
        {
            **sketch.model_dump(mode="python"),
            "entities": tuple(entities.values()),
            "solver_status": status,
            "degrees_of_freedom": degrees_of_freedom,
            "solver_tolerance": tolerance,
        }
    )
    independent_diagnostics = validate_solved_sketch(
        solved_sketch, tolerance=tolerance
    )
    diagnostics.extend(independent_diagnostics)
    independently_validated = not independent_diagnostics
    accepted = status == "fully_constrained" and independently_validated
    if status == "fully_constrained" and not independently_validated:
        status = "invalid"
        solved_sketch = Sketch.model_validate(
            {
                **solved_sketch.model_dump(mode="python"),
                "solver_status": "invalid",
            }
        )
    return SolveResult(
        status=status,
        accepted=accepted,
        degrees_of_freedom=degrees_of_freedom,
        sketch=solved_sketch,
        diagnostics=tuple(
            sorted(diagnostics, key=lambda item: (item.code, item.record_ids, item.message))
        ),
        conflicting_record_ids=conflicting,
        redundant_record_ids=redundant,
        iterations=iterations,
        tolerance=tolerance,
        max_residual=max_residual,
        independently_validated=independently_validated,
    )


def constraints_intersect(
    first: SketchEntity,
    second: SketchEntity,
    *,
    tolerance: float = 1e-7,
) -> bool:
    """Small public predicate useful to independent validation adapters."""

    return bool(entity_intersections(first, second, tolerance=tolerance))
