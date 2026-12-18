"""Deterministic two-dimensional parametric sketch geometry.

The records in this module are pure IR: they do not depend on CadQuery or an
OpenCascade process.  Operations consume stable entity IDs and return explicit
old-to-new mappings so downstream references can be updated or rejected instead
of accidentally following transient topology indexes.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import Field, field_validator, model_validator

from ._parametric_common import (
    DEFAULT_TOLERANCE,
    FrozenModel,
    UnitValue,
    canonical_data,
    finite_float,
    validate_stable_id,
)

__all__ = [
    "ArcEntity",
    "CircleEntity",
    "Constraint",
    "ConstraintKind",
    "Dimension",
    "DimensionKind",
    "EntityMapping",
    "GeometryError",
    "GeometryOperationResult",
    "LineEntity",
    "Point2D",
    "PointLike",
    "PointReference",
    "ProfileReport",
    "Sketch",
    "SketchDiagnostic",
    "SketchEntity",
    "SplineEntity",
    "arc_by_center_endpoints",
    "arc_by_three_points",
    "arc_tangent",
    "circle_by_diameter",
    "circle_by_radius",
    "create_line",
    "create_spline",
    "entity_intersections",
    "extend_entity",
    "mirror_entities",
    "offset_entities",
    "rectangle_by_center",
    "rectangle_by_corners",
    "trim_entity",
    "validate_sketch",
]


class GeometryError(ValueError):
    """Bounded, machine-readable geometry-operation failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        entity_ids: Iterable[str] = (),
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.entity_ids = tuple(entity_ids)
        self.details = canonical_data(details or {})


def _coerce_point(value: Any) -> Any:
    if isinstance(value, Point2D):
        return value
    if isinstance(value, Mapping):
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        if len(value) != 2:
            raise ValueError("a 2D point must contain exactly two coordinates")
        return {"x": value[0], "y": value[1]}
    return value


class Point2D(FrozenModel):
    x: float
    y: float

    @field_validator("x", "y", mode="before")
    @classmethod
    def _finite(cls, value: float) -> float:
        return finite_float(value, label="point coordinate")

    @classmethod
    def from_value(cls, value: "PointLike") -> "Point2D":
        return cls.model_validate(_coerce_point(value))

    def as_tuple(self) -> tuple[float, float]:
        return (self.x, self.y)


PointLike: TypeAlias = Point2D | tuple[float, float] | list[float]


class IdentifiedRecord(FrozenModel):
    id: str

    @field_validator("id")
    @classmethod
    def _stable_id(cls, value: str) -> str:
        return validate_stable_id(value)


class GeometryEntity(IdentifiedRecord):
    construction: bool = False


class LineEntity(GeometryEntity):
    kind: Literal["line"] = "line"
    start: Point2D
    end: Point2D

    @field_validator("start", "end", mode="before")
    @classmethod
    def _points(cls, value: Any) -> Any:
        return _coerce_point(value)

    @model_validator(mode="after")
    def _nonzero(self) -> "LineEntity":
        if distance(self.start, self.end) <= DEFAULT_TOLERANCE:
            raise ValueError("line geometry is zero-length")
        return self

    @property
    def length(self) -> float:
        return distance(self.start, self.end)


class CircleEntity(GeometryEntity):
    kind: Literal["circle"] = "circle"
    center: Point2D
    radius_mm: float = Field(gt=0)

    @field_validator("center", mode="before")
    @classmethod
    def _point(cls, value: Any) -> Any:
        return _coerce_point(value)

    @field_validator("radius_mm", mode="before")
    @classmethod
    def _radius(cls, value: float) -> float:
        result = finite_float(value, label="circle radius")
        if result <= DEFAULT_TOLERANCE:
            raise ValueError("circle radius must be greater than the geometry tolerance")
        return result

    @property
    def diameter_mm(self) -> float:
        return self.radius_mm * 2.0


class ArcEntity(GeometryEntity):
    kind: Literal["arc"] = "arc"
    center: Point2D
    radius_mm: float = Field(gt=0)
    start: Point2D
    end: Point2D
    clockwise: bool = False
    sweep_degrees: float = Field(gt=0, le=360)
    source_mode: Literal["three_points", "tangent", "center_endpoints"]
    through_point: Point2D | None = None
    start_tangent: Point2D | None = None

    @field_validator(
        "center", "start", "end", "through_point", "start_tangent", mode="before"
    )
    @classmethod
    def _points(cls, value: Any) -> Any:
        return None if value is None else _coerce_point(value)

    @field_validator("radius_mm", "sweep_degrees", mode="before")
    @classmethod
    def _finite_geometry(cls, value: float) -> float:
        return finite_float(value, label="arc geometry")

    @model_validator(mode="after")
    def _consistent_geometry(self) -> "ArcEntity":
        scale = max(1.0, self.radius_mm)
        tolerance = DEFAULT_TOLERANCE * scale * 10
        if self.radius_mm <= DEFAULT_TOLERANCE:
            raise ValueError("arc radius must be greater than the geometry tolerance")
        if abs(distance(self.center, self.start) - self.radius_mm) > tolerance:
            raise ValueError("arc start is not on its declared circle")
        if abs(distance(self.center, self.end) - self.radius_mm) > tolerance:
            raise ValueError("arc end is not on its declared circle")
        if self.sweep_degrees <= DEFAULT_TOLERANCE:
            raise ValueError("arc sweep must be non-zero")
        if self.sweep_degrees >= 360.0 - DEFAULT_TOLERANCE:
            raise ValueError("a full circle must use CircleEntity, not ArcEntity")
        if self.through_point is not None:
            if abs(distance(self.center, self.through_point) - self.radius_mm) > tolerance:
                raise ValueError("arc through-point is not on its declared circle")
            if not point_on_arc(self, self.through_point, tolerance=tolerance):
                raise ValueError("arc through-point is outside the declared sweep")
        if self.start_tangent is not None:
            tangent_length = math.hypot(self.start_tangent.x, self.start_tangent.y)
            if tangent_length <= DEFAULT_TOLERANCE:
                raise ValueError("arc start tangent must be non-zero")
            radial = subtract(self.start, self.center)
            dot = radial.x * self.start_tangent.x + radial.y * self.start_tangent.y
            if abs(dot) > tolerance * tangent_length:
                raise ValueError("arc start tangent must be perpendicular to its radius")
        return self


class SplineEntity(GeometryEntity):
    kind: Literal["spline"] = "spline"
    interpolation_points: tuple[Point2D, ...] = ()
    control_points: tuple[Point2D, ...] = ()
    degree: int = Field(default=3, ge=1, le=5)
    continuity: Literal["C0", "C1", "C2", "G1", "G2"] = "C2"
    closed: bool = False

    @field_validator("interpolation_points", "control_points", mode="before")
    @classmethod
    def _points(cls, value: Any) -> Any:
        if value is None:
            return ()
        return tuple(_coerce_point(point) for point in value)

    @model_validator(mode="after")
    def _valid_spline(self) -> "SplineEntity":
        points = self.interpolation_points or self.control_points
        if len(points) < 2:
            raise ValueError("spline requires at least two interpolation or control points")
        if self.control_points and len(self.control_points) <= self.degree:
            raise ValueError("spline degree must be less than its control-point count")
        for first, second in zip(points, points[1:], strict=False):
            if distance(first, second) <= DEFAULT_TOLERANCE:
                raise ValueError("spline contains consecutive duplicate points")
        if self.closed and distance(points[0], points[-1]) <= DEFAULT_TOLERANCE:
            # Closure is represented structurally, not by a duplicate terminal point.
            raise ValueError("closed spline must not duplicate its first point at the end")
        return self


SketchEntity = Annotated[
    LineEntity | CircleEntity | ArcEntity | SplineEntity,
    Field(discriminator="kind"),
]


class PointReference(FrozenModel):
    entity_id: str
    point: Literal["start", "end", "center", "mid", "entity"] = "entity"

    @field_validator("entity_id")
    @classmethod
    def _stable_entity_id(cls, value: str) -> str:
        return validate_stable_id(value, label="entity_id")


DimensionKind = Literal[
    "length",
    "horizontal_distance",
    "vertical_distance",
    "point_distance",
    "angle",
    "radius",
    "diameter",
]


class Dimension(IdentifiedRecord):
    kind: DimensionKind
    value: UnitValue
    entity_ids: tuple[str, ...] = ()
    references: tuple[PointReference, ...] = ()
    driving: bool = True
    tolerance: float = Field(default=1e-7, gt=0)

    @field_validator("entity_ids")
    @classmethod
    def _entity_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(validate_stable_id(value, label="entity_id") for value in values)

    @field_validator("tolerance", mode="before")
    @classmethod
    def _finite_tolerance(cls, value: float) -> float:
        return finite_float(value, label="dimension tolerance")

    @model_validator(mode="after")
    def _dimension_shape(self) -> "Dimension":
        expected_dimension = "angle" if self.kind == "angle" else "length"
        if self.value.dimension != expected_dimension:
            raise ValueError(
                f"{self.kind} dimension requires a {expected_dimension} UnitValue"
            )
        if self.kind in {"length", "radius", "diameter"} and len(self.entity_ids) != 1:
            raise ValueError(f"{self.kind} dimension requires exactly one entity")
        if self.kind == "angle" and len(self.entity_ids) != 2:
            raise ValueError("angle dimension requires exactly two entities")
        if self.kind in {"horizontal_distance", "vertical_distance", "point_distance"}:
            if len(self.references) != 2:
                raise ValueError(f"{self.kind} dimension requires exactly two point references")
        return self


ConstraintKind = Literal[
    "horizontal",
    "vertical",
    "coincident",
    "tangent",
    "equal",
    "parallel",
    "perpendicular",
    "concentric",
    "fixed",
]


class Constraint(IdentifiedRecord):
    kind: ConstraintKind
    entity_ids: tuple[str, ...] = ()
    references: tuple[PointReference, ...] = ()
    tolerance: float = Field(default=1e-7, gt=0)

    @field_validator("entity_ids")
    @classmethod
    def _entity_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(validate_stable_id(value, label="entity_id") for value in values)

    @field_validator("tolerance", mode="before")
    @classmethod
    def _finite_tolerance(cls, value: float) -> float:
        return finite_float(value, label="constraint tolerance")

    @model_validator(mode="after")
    def _constraint_shape(self) -> "Constraint":
        if self.kind in {"horizontal", "vertical"} and len(self.entity_ids) != 1:
            raise ValueError(f"{self.kind} constraint requires exactly one entity")
        if self.kind == "coincident" and len(self.references) != 2:
            raise ValueError("coincident constraint requires exactly two point references")
        if self.kind in {"tangent", "equal", "parallel", "perpendicular", "concentric"}:
            if len(self.entity_ids) != 2:
                raise ValueError(f"{self.kind} constraint requires exactly two entities")
        if self.kind == "fixed" and not self.entity_ids:
            raise ValueError("fixed constraint requires at least one entity")
        return self


class Sketch(IdentifiedRecord):
    frame_id: str
    body_id: str | None = None
    entities: tuple[SketchEntity, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    constraints: tuple[Constraint, ...] = ()
    solver_status: Literal[
        "not_requested",
        "under_constrained",
        "fully_constrained",
        "over_constrained",
        "invalid",
    ] = "not_requested"
    degrees_of_freedom: int | None = Field(default=None, ge=0)
    solver_tolerance: float = Field(default=1e-7, gt=0)

    @field_validator("frame_id", "body_id")
    @classmethod
    def _stable_refs(cls, value: str | None) -> str | None:
        return None if value is None else validate_stable_id(value)

    @field_validator("solver_tolerance", mode="before")
    @classmethod
    def _solver_tolerance(cls, value: float) -> float:
        return finite_float(value, label="solver tolerance")

    @model_validator(mode="after")
    def _references_and_order(self) -> "Sketch":
        entity_ids = [entity.id for entity in self.entities]
        if len(entity_ids) != len(set(entity_ids)):
            raise ValueError("sketch entity IDs must be unique")
        dimension_ids = [dimension.id for dimension in self.dimensions]
        constraint_ids = [constraint.id for constraint in self.constraints]
        all_record_ids = entity_ids + dimension_ids + constraint_ids
        if len(all_record_ids) != len(set(all_record_ids)):
            raise ValueError("entity, dimension, and constraint IDs must be unique")
        entity_id_set = set(entity_ids)
        for record in (*self.dimensions, *self.constraints):
            references = set(record.entity_ids)
            references.update(reference.entity_id for reference in record.references)
            missing = sorted(references - entity_id_set)
            if missing:
                raise ValueError(f"{record.id} references missing entities: {missing}")
        if self.solver_status == "not_requested" and self.degrees_of_freedom is not None:
            raise ValueError("an unsolved sketch cannot declare degrees of freedom")
        if self.solver_status != "not_requested" and self.degrees_of_freedom is None:
            raise ValueError("a solved sketch must declare degrees of freedom")
        object.__setattr__(self, "entities", tuple(sorted(self.entities, key=lambda item: item.id)))
        object.__setattr__(
            self, "dimensions", tuple(sorted(self.dimensions, key=lambda item: item.id))
        )
        object.__setattr__(
            self, "constraints", tuple(sorted(self.constraints, key=lambda item: item.id))
        )
        return self

    def entity(self, entity_id: str) -> SketchEntity:
        for entity in self.entities:
            if entity.id == entity_id:
                return entity
        raise KeyError(entity_id)

    def with_entities(self, entities: Iterable[SketchEntity]) -> "Sketch":
        return self.model_copy(update={"entities": tuple(entities)})


class EntityMapping(FrozenModel):
    operation_id: str
    source_to_outputs: dict[str, tuple[str, ...]]
    output_to_sources: dict[str, tuple[str, ...]]

    @field_validator("operation_id")
    @classmethod
    def _operation_id(cls, value: str) -> str:
        return validate_stable_id(value, label="operation_id")

    @model_validator(mode="after")
    def _consistent(self) -> "EntityMapping":
        for source, outputs in self.source_to_outputs.items():
            validate_stable_id(source, label="source entity ID")
            if not outputs:
                raise ValueError(f"mapping for {source!r} has no outputs")
            for output in outputs:
                validate_stable_id(output, label="output entity ID")
                if source not in self.output_to_sources.get(output, ()):
                    raise ValueError("entity mapping is not bidirectionally consistent")
        for output, sources in self.output_to_sources.items():
            validate_stable_id(output, label="output entity ID")
            if not sources:
                raise ValueError(f"mapping for {output!r} has no sources")
            for source in sources:
                if output not in self.source_to_outputs.get(source, ()):
                    raise ValueError("entity mapping is not bidirectionally consistent")
        return self


class GeometryOperationResult(FrozenModel):
    entities: tuple[SketchEntity, ...]
    mapping: EntityMapping
    warnings: tuple[str, ...] = ()


class SketchDiagnostic(FrozenModel):
    code: str
    message: str
    entity_ids: tuple[str, ...] = ()
    severity: Literal["warning", "error"] = "error"


class ProfileReport(FrozenModel):
    state: Literal["empty", "open", "closed", "multiple_closed", "mixed", "invalid"]
    closed_loop_count: int = Field(ge=0)
    open_endpoints: tuple[Point2D, ...] = ()
    diagnostics: tuple[SketchDiagnostic, ...] = ()


def add(first: Point2D, second: Point2D) -> Point2D:
    return Point2D(x=first.x + second.x, y=first.y + second.y)


def subtract(first: Point2D, second: Point2D) -> Point2D:
    return Point2D(x=first.x - second.x, y=first.y - second.y)


def scale(point: Point2D, factor: float) -> Point2D:
    return Point2D(x=point.x * factor, y=point.y * factor)


def distance(first: Point2D, second: Point2D) -> float:
    return math.hypot(first.x - second.x, first.y - second.y)


def dot(first: Point2D, second: Point2D) -> float:
    return first.x * second.x + first.y * second.y


def cross(first: Point2D, second: Point2D) -> float:
    return first.x * second.y - first.y * second.x


def normalized(vector: Point2D) -> Point2D:
    length = math.hypot(vector.x, vector.y)
    if length <= DEFAULT_TOLERANCE:
        raise GeometryError("zero_length_geometry", "cannot normalize a zero-length vector")
    return Point2D(x=vector.x / length, y=vector.y / length)


def left_normal(vector: Point2D) -> Point2D:
    unit = normalized(vector)
    return Point2D(x=-unit.y, y=unit.x)


def _angle(center: Point2D, point: Point2D) -> float:
    return math.degrees(math.atan2(point.y - center.y, point.x - center.x)) % 360.0


def _directed_sweep(start_angle: float, end_angle: float, *, clockwise: bool) -> float:
    if clockwise:
        return (start_angle - end_angle) % 360.0
    return (end_angle - start_angle) % 360.0


def point_on_arc(arc: ArcEntity, point: Point2D, *, tolerance: float = 1e-7) -> bool:
    if abs(distance(arc.center, point) - arc.radius_mm) > tolerance:
        return False
    point_sweep = _directed_sweep(
        _angle(arc.center, arc.start),
        _angle(arc.center, point),
        clockwise=arc.clockwise,
    )
    return point_sweep <= arc.sweep_degrees + tolerance


def create_line(
    entity_id: str,
    start: PointLike,
    end: PointLike,
    *,
    construction: bool = False,
) -> LineEntity:
    return LineEntity(
        id=entity_id,
        start=Point2D.from_value(start),
        end=Point2D.from_value(end),
        construction=construction,
    )


def _mapping(operation_id: str, pairs: Mapping[str, Sequence[str]]) -> EntityMapping:
    source_to_outputs = {
        source: tuple(outputs) for source, outputs in sorted(pairs.items())
    }
    reverse: dict[str, list[str]] = defaultdict(list)
    for source, outputs in source_to_outputs.items():
        for output in outputs:
            reverse[output].append(source)
    return EntityMapping(
        operation_id=operation_id,
        source_to_outputs=source_to_outputs,
        output_to_sources={
            output: tuple(sorted(sources)) for output, sources in sorted(reverse.items())
        },
    )


def rectangle_by_corners(
    operation_id: str,
    first_corner: PointLike,
    opposite_corner: PointLike,
    *,
    construction: bool = False,
) -> GeometryOperationResult:
    first = Point2D.from_value(first_corner)
    opposite = Point2D.from_value(opposite_corner)
    min_x, max_x = sorted((first.x, opposite.x))
    min_y, max_y = sorted((first.y, opposite.y))
    if max_x - min_x <= DEFAULT_TOLERANCE or max_y - min_y <= DEFAULT_TOLERANCE:
        raise GeometryError(
            "zero_length_geometry",
            "rectangle width and height must both be non-zero",
        )
    corners = (
        Point2D(x=min_x, y=min_y),
        Point2D(x=max_x, y=min_y),
        Point2D(x=max_x, y=max_y),
        Point2D(x=min_x, y=max_y),
    )
    entities = tuple(
        create_line(
            f"{operation_id}.edge-{index + 1}",
            corners[index],
            corners[(index + 1) % 4],
            construction=construction,
        )
        for index in range(4)
    )
    return GeometryOperationResult(
        entities=entities,
        mapping=_mapping(operation_id, {operation_id: [entity.id for entity in entities]}),
    )


def rectangle_by_center(
    operation_id: str,
    center: PointLike,
    width: float,
    height: float,
    *,
    construction: bool = False,
) -> GeometryOperationResult:
    center_point = Point2D.from_value(center)
    width_value = finite_float(width, label="rectangle width")
    height_value = finite_float(height, label="rectangle height")
    if width_value <= DEFAULT_TOLERANCE or height_value <= DEFAULT_TOLERANCE:
        raise GeometryError(
            "zero_length_geometry", "rectangle width and height must both be positive"
        )
    return rectangle_by_corners(
        operation_id,
        (center_point.x - width_value / 2, center_point.y - height_value / 2),
        (center_point.x + width_value / 2, center_point.y + height_value / 2),
        construction=construction,
    )


def circle_by_radius(
    entity_id: str,
    center: PointLike,
    radius: float,
    *,
    unit: str = "mm",
    construction: bool = False,
) -> CircleEntity:
    radius_value = UnitValue.length(radius, unit).value
    return CircleEntity(
        id=entity_id,
        center=Point2D.from_value(center),
        radius_mm=radius_value,
        construction=construction,
    )


def circle_by_diameter(
    entity_id: str,
    center: PointLike,
    diameter: float,
    *,
    unit: str = "mm",
    construction: bool = False,
) -> CircleEntity:
    diameter_value = UnitValue.length(diameter, unit).value
    if diameter_value <= DEFAULT_TOLERANCE:
        raise GeometryError("invalid_radius", "circle diameter must be positive")
    return circle_by_radius(
        entity_id,
        center,
        diameter_value / 2,
        construction=construction,
    )


def arc_by_three_points(
    entity_id: str,
    start: PointLike,
    through: PointLike,
    end: PointLike,
    *,
    construction: bool = False,
) -> ArcEntity:
    first = Point2D.from_value(start)
    middle = Point2D.from_value(through)
    last = Point2D.from_value(end)
    if min(distance(first, middle), distance(middle, last), distance(first, last)) <= DEFAULT_TOLERANCE:
        raise GeometryError(
            "zero_length_geometry", "three-point arc requires three distinct points"
        )
    determinant = 2.0 * (
        first.x * (middle.y - last.y)
        + middle.x * (last.y - first.y)
        + last.x * (first.y - middle.y)
    )
    scale_value = max(
        1.0,
        abs(first.x),
        abs(first.y),
        abs(middle.x),
        abs(middle.y),
        abs(last.x),
        abs(last.y),
    )
    if abs(determinant) <= DEFAULT_TOLERANCE * scale_value * scale_value:
        raise GeometryError("collinear_points", "three-point arc points are collinear")
    first_sq = first.x * first.x + first.y * first.y
    middle_sq = middle.x * middle.x + middle.y * middle.y
    last_sq = last.x * last.x + last.y * last.y
    center = Point2D(
        x=(
            first_sq * (middle.y - last.y)
            + middle_sq * (last.y - first.y)
            + last_sq * (first.y - middle.y)
        )
        / determinant,
        y=(
            first_sq * (last.x - middle.x)
            + middle_sq * (first.x - last.x)
            + last_sq * (middle.x - first.x)
        )
        / determinant,
    )
    clockwise = cross(subtract(middle, first), subtract(last, middle)) < 0
    start_angle = _angle(center, first)
    middle_sweep = _directed_sweep(
        start_angle, _angle(center, middle), clockwise=clockwise
    )
    full_sweep = _directed_sweep(start_angle, _angle(center, last), clockwise=clockwise)
    if middle_sweep > full_sweep + DEFAULT_TOLERANCE:
        clockwise = not clockwise
        full_sweep = _directed_sweep(
            start_angle, _angle(center, last), clockwise=clockwise
        )
    return ArcEntity(
        id=entity_id,
        center=center,
        radius_mm=distance(center, first),
        start=first,
        end=last,
        clockwise=clockwise,
        sweep_degrees=full_sweep,
        source_mode="three_points",
        through_point=middle,
        construction=construction,
    )


def arc_tangent(
    entity_id: str,
    start: PointLike,
    end: PointLike,
    start_tangent: PointLike,
    *,
    construction: bool = False,
) -> ArcEntity:
    first = Point2D.from_value(start)
    last = Point2D.from_value(end)
    tangent = normalized(Point2D.from_value(start_tangent))
    chord = subtract(last, first)
    if math.hypot(chord.x, chord.y) <= DEFAULT_TOLERANCE:
        raise GeometryError("zero_length_geometry", "tangent arc endpoints must differ")
    normal = left_normal(tangent)
    projection = dot(chord, normal)
    if abs(projection) <= DEFAULT_TOLERANCE:
        raise GeometryError(
            "invalid_tangent_arc",
            "the tangent is collinear with the endpoint chord; no finite-radius arc exists",
        )
    signed_radius = dot(chord, chord) / (2.0 * projection)
    center = add(first, scale(normal, signed_radius))
    clockwise = signed_radius < 0
    sweep = _directed_sweep(
        _angle(center, first), _angle(center, last), clockwise=clockwise
    )
    return ArcEntity(
        id=entity_id,
        center=center,
        radius_mm=abs(signed_radius),
        start=first,
        end=last,
        clockwise=clockwise,
        sweep_degrees=sweep,
        source_mode="tangent",
        start_tangent=tangent,
        construction=construction,
    )


def arc_by_center_endpoints(
    entity_id: str,
    center: PointLike,
    start: PointLike,
    end: PointLike,
    *,
    clockwise: bool = False,
    major: bool = False,
    construction: bool = False,
) -> ArcEntity:
    center_point = Point2D.from_value(center)
    first = Point2D.from_value(start)
    last = Point2D.from_value(end)
    radius = distance(center_point, first)
    if radius <= DEFAULT_TOLERANCE:
        raise GeometryError("invalid_radius", "arc start cannot equal its center")
    if abs(distance(center_point, last) - radius) > DEFAULT_TOLERANCE * max(1.0, radius):
        raise GeometryError(
            "invalid_radius", "center/endpoints arc requires equal endpoint radii"
        )
    sweep = _directed_sweep(
        _angle(center_point, first), _angle(center_point, last), clockwise=clockwise
    )
    if sweep <= DEFAULT_TOLERANCE:
        raise GeometryError(
            "zero_length_geometry", "coincident arc endpoints require a circle"
        )
    if major != (sweep > 180.0):
        clockwise = not clockwise
        sweep = 360.0 - sweep
    return ArcEntity(
        id=entity_id,
        center=center_point,
        radius_mm=radius,
        start=first,
        end=last,
        clockwise=clockwise,
        sweep_degrees=sweep,
        source_mode="center_endpoints",
        construction=construction,
    )


def create_spline(
    entity_id: str,
    *,
    interpolation_points: Sequence[PointLike] = (),
    control_points: Sequence[PointLike] = (),
    degree: int = 3,
    continuity: Literal["C0", "C1", "C2", "G1", "G2"] = "C2",
    closed: bool = False,
    construction: bool = False,
) -> SplineEntity:
    return SplineEntity(
        id=entity_id,
        interpolation_points=tuple(Point2D.from_value(point) for point in interpolation_points),
        control_points=tuple(Point2D.from_value(point) for point in control_points),
        degree=degree,
        continuity=continuity,
        closed=closed,
        construction=construction,
    )


def _point_parameter(line: LineEntity, point: Point2D) -> float:
    direction = subtract(line.end, line.start)
    denominator = dot(direction, direction)
    return dot(subtract(point, line.start), direction) / denominator


def _line_line_intersection(
    first: LineEntity,
    second: LineEntity,
    *,
    bounded_first: bool = True,
    bounded_second: bool = True,
    tolerance: float = 1e-9,
) -> tuple[Point2D, float, float] | None:
    first_direction = subtract(first.end, first.start)
    second_direction = subtract(second.end, second.start)
    denominator = cross(first_direction, second_direction)
    delta = subtract(second.start, first.start)
    if abs(denominator) <= tolerance:
        return None
    first_parameter = cross(delta, second_direction) / denominator
    second_parameter = cross(delta, first_direction) / denominator
    if bounded_first and not -tolerance <= first_parameter <= 1.0 + tolerance:
        return None
    if bounded_second and not -tolerance <= second_parameter <= 1.0 + tolerance:
        return None
    point = add(first.start, scale(first_direction, first_parameter))
    return point, first_parameter, second_parameter


def _line_circle_intersections(
    line: LineEntity,
    circle: CircleEntity | ArcEntity,
    *,
    bounded_line: bool = True,
    bounded_curve: bool = True,
    tolerance: float = 1e-9,
) -> list[tuple[Point2D, float]]:
    direction = subtract(line.end, line.start)
    offset = subtract(line.start, circle.center)
    a = dot(direction, direction)
    b = 2.0 * dot(offset, direction)
    c = dot(offset, offset) - circle.radius_mm * circle.radius_mm
    discriminant = b * b - 4.0 * a * c
    if discriminant < -tolerance:
        return []
    roots = [(-b) / (2.0 * a)]
    if discriminant > tolerance:
        root = math.sqrt(max(0.0, discriminant))
        roots = [(-b - root) / (2.0 * a), (-b + root) / (2.0 * a)]
    intersections: list[tuple[Point2D, float]] = []
    for parameter in roots:
        if bounded_line and not -tolerance <= parameter <= 1.0 + tolerance:
            continue
        point = add(line.start, scale(direction, parameter))
        if isinstance(circle, ArcEntity) and bounded_curve:
            if not point_on_arc(circle, point, tolerance=tolerance * 10):
                continue
        intersections.append((point, parameter))
    return intersections


def _circle_circle_intersections(
    first: CircleEntity | ArcEntity,
    second: CircleEntity | ArcEntity,
    *,
    bounded_first: bool = True,
    bounded_second: bool = True,
    tolerance: float = 1e-9,
) -> list[Point2D]:
    center_distance = distance(first.center, second.center)
    if center_distance <= tolerance:
        if abs(first.radius_mm - second.radius_mm) <= tolerance:
            raise GeometryError(
                "ambiguous_intersection",
                "coincident circular curves have infinitely many intersections",
                entity_ids=(first.id, second.id),
            )
        return []
    if center_distance > first.radius_mm + second.radius_mm + tolerance:
        return []
    if center_distance < abs(first.radius_mm - second.radius_mm) - tolerance:
        return []
    along = (
        first.radius_mm * first.radius_mm
        - second.radius_mm * second.radius_mm
        + center_distance * center_distance
    ) / (2.0 * center_distance)
    height_squared = first.radius_mm * first.radius_mm - along * along
    if height_squared < -tolerance:
        return []
    unit = scale(subtract(second.center, first.center), 1.0 / center_distance)
    base = add(first.center, scale(unit, along))
    height = math.sqrt(max(0.0, height_squared))
    perpendicular = Point2D(x=-unit.y, y=unit.x)
    candidates = [add(base, scale(perpendicular, height))]
    if height > tolerance:
        candidates.append(add(base, scale(perpendicular, -height)))
    result = []
    for point in candidates:
        if isinstance(first, ArcEntity) and bounded_first:
            if not point_on_arc(first, point, tolerance=tolerance * 10):
                continue
        if isinstance(second, ArcEntity) and bounded_second:
            if not point_on_arc(second, point, tolerance=tolerance * 10):
                continue
        result.append(point)
    return result


def _sample_spline(spline: SplineEntity, *, segments: int = 64) -> tuple[Point2D, ...]:
    if spline.control_points:
        controls = spline.control_points
        degree = len(controls) - 1
        sampled = []
        for step in range(segments + 1):
            parameter = step / segments
            x = 0.0
            y = 0.0
            for index, point in enumerate(controls):
                basis = (
                    math.comb(degree, index)
                    * (1.0 - parameter) ** (degree - index)
                    * parameter**index
                )
                x += point.x * basis
                y += point.y * basis
            sampled.append(Point2D(x=x, y=y))
        return tuple(sampled)
    points = list(spline.interpolation_points)
    if spline.closed:
        points.append(points[0])
    return tuple(points)


def _entity_segments(entity: SketchEntity) -> tuple[LineEntity, ...]:
    if isinstance(entity, LineEntity):
        return (entity,)
    if isinstance(entity, SplineEntity):
        points = _sample_spline(entity)
        return tuple(
            LineEntity(id=f"segment-{index + 1}", start=first, end=second)
            for index, (first, second) in enumerate(zip(points, points[1:], strict=False))
            if distance(first, second) > DEFAULT_TOLERANCE
        )
    if isinstance(entity, ArcEntity):
        count = max(8, math.ceil(entity.sweep_degrees / 5.0))
        start_angle = _angle(entity.center, entity.start)
        direction = -1.0 if entity.clockwise else 1.0
        points = tuple(
            Point2D(
                x=entity.center.x
                + entity.radius_mm
                * math.cos(math.radians(start_angle + direction * entity.sweep_degrees * i / count)),
                y=entity.center.y
                + entity.radius_mm
                * math.sin(math.radians(start_angle + direction * entity.sweep_degrees * i / count)),
            )
            for i in range(count + 1)
        )
        return tuple(
            LineEntity(id=f"segment-{index + 1}", start=first, end=second)
            for index, (first, second) in enumerate(zip(points, points[1:], strict=False))
        )
    return ()


def entity_intersections(
    first: SketchEntity,
    second: SketchEntity,
    *,
    bounded_first: bool = True,
    bounded_second: bool = True,
    tolerance: float = 1e-9,
) -> tuple[Point2D, ...]:
    """Return deterministic, de-duplicated intersections for supported curves."""

    points: list[Point2D] = []
    if isinstance(first, LineEntity) and isinstance(second, LineEntity):
        result = _line_line_intersection(
            first,
            second,
            bounded_first=bounded_first,
            bounded_second=bounded_second,
            tolerance=tolerance,
        )
        if result is not None:
            points.append(result[0])
    elif isinstance(first, LineEntity) and isinstance(second, (CircleEntity, ArcEntity)):
        points.extend(
            point
            for point, _ in _line_circle_intersections(
                first,
                second,
                bounded_line=bounded_first,
                bounded_curve=bounded_second,
                tolerance=tolerance,
            )
        )
    elif isinstance(second, LineEntity) and isinstance(first, (CircleEntity, ArcEntity)):
        points.extend(
            point
            for point, _ in _line_circle_intersections(
                second,
                first,
                bounded_line=bounded_second,
                bounded_curve=bounded_first,
                tolerance=tolerance,
            )
        )
    elif isinstance(first, (CircleEntity, ArcEntity)) and isinstance(
        second, (CircleEntity, ArcEntity)
    ):
        points.extend(
            _circle_circle_intersections(
                first,
                second,
                bounded_first=bounded_first,
                bounded_second=bounded_second,
                tolerance=tolerance,
            )
        )
    else:
        first_segments = _entity_segments(first)
        second_segments = _entity_segments(second)
        for first_segment in first_segments:
            for second_segment in second_segments:
                result = _line_line_intersection(
                    first_segment,
                    second_segment,
                    tolerance=tolerance,
                )
                if result is not None:
                    points.append(result[0])
    unique: list[Point2D] = []
    for point in sorted(points, key=lambda item: (item.x, item.y)):
        if not any(distance(point, existing) <= tolerance for existing in unique):
            unique.append(point)
    return tuple(unique)


def _replace_entities(
    sketch: Sketch,
    source_ids: set[str],
    replacements: Sequence[SketchEntity],
) -> tuple[SketchEntity, ...]:
    untouched = [entity for entity in sketch.entities if entity.id not in source_ids]
    return tuple(sorted((*untouched, *replacements), key=lambda entity: entity.id))


def _offset_line(line: LineEntity, offset: float, output_id: str) -> LineEntity:
    displacement = scale(left_normal(subtract(line.end, line.start)), offset)
    return LineEntity(
        id=output_id,
        start=add(line.start, displacement),
        end=add(line.end, displacement),
        construction=line.construction,
    )


def _ordered_line_loop(
    lines: Sequence[LineEntity], *, tolerance: float
) -> tuple[LineEntity, ...] | None:
    if len(lines) < 3:
        return None
    remaining = {line.id: line for line in lines}
    first = remaining.pop(min(remaining))
    ordered = [first]
    while remaining:
        endpoint = ordered[-1].end
        matches: list[tuple[str, bool]] = []
        for candidate_id, candidate in remaining.items():
            if distance(endpoint, candidate.start) <= tolerance:
                matches.append((candidate_id, False))
            elif distance(endpoint, candidate.end) <= tolerance:
                matches.append((candidate_id, True))
        if len(matches) != 1:
            return None
        candidate_id, reverse = matches[0]
        candidate = remaining.pop(candidate_id)
        if reverse:
            candidate = candidate.model_copy(
                update={"start": candidate.end, "end": candidate.start}
            )
        ordered.append(candidate)
    if distance(ordered[-1].end, ordered[0].start) > tolerance:
        return None
    return tuple(ordered)


def _offset_spline_points(points: Sequence[Point2D], offset: float) -> tuple[Point2D, ...]:
    shifted = []
    for index, point in enumerate(points):
        if index == 0:
            tangent = subtract(points[1], point)
        elif index == len(points) - 1:
            tangent = subtract(point, points[index - 1])
        else:
            tangent = subtract(points[index + 1], points[index - 1])
        shifted.append(add(point, scale(left_normal(tangent), offset)))
    return tuple(shifted)


def offset_entities(
    sketch: Sketch,
    entity_ids: Sequence[str],
    distance_mm: float,
    operation_id: str,
    *,
    tolerance: float = 1e-7,
) -> GeometryOperationResult:
    """Offset curves to their left (positive) or right (negative).

    Closed line loops receive deterministic mitered corners.  Circular curves
    interpret positive distance as outward; arc distance follows the curve's
    left-hand normal so clockwise and counter-clockwise arcs remain coherent.
    """

    validate_stable_id(operation_id, label="operation_id")
    offset = finite_float(distance_mm, label="offset distance")
    tolerance = finite_float(tolerance, label="offset tolerance")
    if abs(offset) <= tolerance:
        raise GeometryError("zero_length_geometry", "offset distance must be non-zero")
    if not entity_ids or len(entity_ids) != len(set(entity_ids)):
        raise GeometryError(
            "invalid_entity_selection", "offset requires unique source entity IDs"
        )
    selected = [sketch.entity(entity_id) for entity_id in entity_ids]
    id_by_source = {
        source_id: f"{operation_id}.entity-{index + 1}"
        for index, source_id in enumerate(sorted(entity_ids))
    }
    outputs: list[SketchEntity] = []
    if all(isinstance(entity, LineEntity) for entity in selected):
        lines = [entity for entity in selected if isinstance(entity, LineEntity)]
        ordered_loop = _ordered_line_loop(lines, tolerance=tolerance)
        if ordered_loop is not None:
            raw = [
                _offset_line(line, offset, id_by_source[line.id]) for line in ordered_loop
            ]
            corners: list[Point2D] = []
            for previous, current in zip(raw[-1:] + raw[:-1], raw, strict=True):
                intersection = _line_line_intersection(
                    previous,
                    current,
                    bounded_first=False,
                    bounded_second=False,
                    tolerance=tolerance,
                )
                if intersection is None:
                    raise GeometryError(
                        "ambiguous_intersection",
                        "adjacent offset edges are parallel and cannot form a miter",
                        entity_ids=(previous.id, current.id),
                    )
                corners.append(intersection[0])
            outputs = [
                raw[index].model_copy(
                    update={
                        "start": corners[index],
                        "end": corners[(index + 1) % len(corners)],
                    }
                )
                for index in range(len(raw))
            ]
        else:
            outputs = [
                _offset_line(line, offset, id_by_source[line.id]) for line in lines
            ]
    else:
        for entity in selected:
            output_id = id_by_source[entity.id]
            if isinstance(entity, LineEntity):
                outputs.append(_offset_line(entity, offset, output_id))
            elif isinstance(entity, CircleEntity):
                radius = entity.radius_mm + offset
                if radius <= tolerance:
                    raise GeometryError(
                        "invalid_radius",
                        "circle offset collapses or reverses its radius",
                        entity_ids=(entity.id,),
                    )
                outputs.append(entity.model_copy(update={"id": output_id, "radius_mm": radius}))
            elif isinstance(entity, ArcEntity):
                radial_offset = offset if entity.clockwise else -offset
                radius = entity.radius_mm + radial_offset
                if radius <= tolerance:
                    raise GeometryError(
                        "invalid_radius",
                        "arc offset collapses or reverses its radius",
                        entity_ids=(entity.id,),
                    )
                start_direction = normalized(subtract(entity.start, entity.center))
                end_direction = normalized(subtract(entity.end, entity.center))
                through = None
                if entity.through_point is not None:
                    through_direction = normalized(
                        subtract(entity.through_point, entity.center)
                    )
                    through = add(entity.center, scale(through_direction, radius))
                outputs.append(
                    entity.model_copy(
                        update={
                            "id": output_id,
                            "radius_mm": radius,
                            "start": add(entity.center, scale(start_direction, radius)),
                            "end": add(entity.center, scale(end_direction, radius)),
                            "through_point": through,
                        }
                    )
                )
            elif isinstance(entity, SplineEntity):
                interpolation = (
                    _offset_spline_points(entity.interpolation_points, offset)
                    if entity.interpolation_points
                    else ()
                )
                controls = (
                    _offset_spline_points(entity.control_points, offset)
                    if entity.control_points
                    else ()
                )
                outputs.append(
                    entity.model_copy(
                        update={
                            "id": output_id,
                            "interpolation_points": interpolation,
                            "control_points": controls,
                        }
                    )
                )
    output_sketch = Sketch(
        id=f"{operation_id}.validation",
        frame_id=sketch.frame_id,
        body_id=sketch.body_id,
        entities=tuple(outputs),
    )
    report = validate_sketch(output_sketch, tolerance=tolerance)
    hard_errors = [
        diagnostic
        for diagnostic in report.diagnostics
        if diagnostic.severity == "error" and diagnostic.code == "self_intersection"
    ]
    if hard_errors:
        raise GeometryError(
            "self_intersection",
            "offset result self-intersects",
            entity_ids=tuple(sorted({item for error in hard_errors for item in error.entity_ids})),
        )
    pairs = {entity_id: (id_by_source[entity_id],) for entity_id in entity_ids}
    return GeometryOperationResult(
        entities=_replace_entities(sketch, set(entity_ids), outputs),
        mapping=_mapping(operation_id, pairs),
    )


def _mirror_point(point: Point2D, axis_start: Point2D, axis_unit: Point2D) -> Point2D:
    relative = subtract(point, axis_start)
    projected = add(axis_start, scale(axis_unit, dot(relative, axis_unit)))
    return subtract(scale(projected, 2.0), point)


def mirror_entities(
    sketch: Sketch,
    entity_ids: Sequence[str],
    axis_start: PointLike,
    axis_end: PointLike,
    operation_id: str,
) -> GeometryOperationResult:
    """Mirror selected entities around an explicit workplane-space axis."""

    validate_stable_id(operation_id, label="operation_id")
    first = Point2D.from_value(axis_start)
    last = Point2D.from_value(axis_end)
    axis = normalized(subtract(last, first))
    if not entity_ids or len(entity_ids) != len(set(entity_ids)):
        raise GeometryError(
            "invalid_entity_selection", "mirror requires unique source entity IDs"
        )
    id_by_source = {
        source_id: f"{operation_id}.entity-{index + 1}"
        for index, source_id in enumerate(sorted(entity_ids))
    }
    outputs: list[SketchEntity] = []
    for entity_id in entity_ids:
        entity = sketch.entity(entity_id)
        output_id = id_by_source[entity_id]
        if isinstance(entity, LineEntity):
            output = entity.model_copy(
                update={
                    "id": output_id,
                    "start": _mirror_point(entity.start, first, axis),
                    "end": _mirror_point(entity.end, first, axis),
                }
            )
        elif isinstance(entity, CircleEntity):
            output = entity.model_copy(
                update={"id": output_id, "center": _mirror_point(entity.center, first, axis)}
            )
        elif isinstance(entity, ArcEntity):
            output = entity.model_copy(
                update={
                    "id": output_id,
                    "center": _mirror_point(entity.center, first, axis),
                    "start": _mirror_point(entity.start, first, axis),
                    "end": _mirror_point(entity.end, first, axis),
                    "through_point": (
                        None
                        if entity.through_point is None
                        else _mirror_point(entity.through_point, first, axis)
                    ),
                    "start_tangent": (
                        None
                        if entity.start_tangent is None
                        else subtract(
                            _mirror_point(add(first, entity.start_tangent), first, axis),
                            first,
                        )
                    ),
                    "clockwise": not entity.clockwise,
                }
            )
        else:
            output = entity.model_copy(
                update={
                    "id": output_id,
                    "interpolation_points": tuple(
                        _mirror_point(point, first, axis)
                        for point in entity.interpolation_points
                    ),
                    "control_points": tuple(
                        _mirror_point(point, first, axis) for point in entity.control_points
                    ),
                }
            )
        outputs.append(output)
    return GeometryOperationResult(
        entities=_replace_entities(sketch, set(entity_ids), outputs),
        mapping=_mapping(
            operation_id,
            {entity_id: (id_by_source[entity_id],) for entity_id in entity_ids},
        ),
    )


def _curve_parameter(entity: LineEntity | ArcEntity, point: Point2D) -> float:
    if isinstance(entity, LineEntity):
        return _point_parameter(entity, point)
    sweep = _directed_sweep(
        _angle(entity.center, entity.start),
        _angle(entity.center, point),
        clockwise=entity.clockwise,
    )
    return sweep / entity.sweep_degrees


def _point_on_line_parameter(line: LineEntity, parameter: float) -> Point2D:
    return add(line.start, scale(subtract(line.end, line.start), parameter))


def _point_on_arc_parameter(arc: ArcEntity, parameter: float) -> Point2D:
    start_angle = _angle(arc.center, arc.start)
    direction = -1.0 if arc.clockwise else 1.0
    angle = math.radians(start_angle + direction * arc.sweep_degrees * parameter)
    return Point2D(
        x=arc.center.x + arc.radius_mm * math.cos(angle),
        y=arc.center.y + arc.radius_mm * math.sin(angle),
    )


def _trim_intervals(
    parameters: Sequence[float], pick_parameter: float, *, tolerance: float
) -> list[tuple[float, float]]:
    boundaries = [0.0]
    boundaries.extend(
        parameter
        for parameter in sorted(parameters)
        if tolerance < parameter < 1.0 - tolerance
    )
    boundaries.append(1.0)
    boundaries = [
        value
        for index, value in enumerate(boundaries)
        if index == 0 or value - boundaries[index - 1] > tolerance
    ]
    if len(boundaries) <= 2:
        raise GeometryError(
            "no_intersection", "trim cutters do not intersect the target interior"
        )
    if any(abs(pick_parameter - boundary) <= tolerance for boundary in boundaries[1:-1]):
        raise GeometryError(
            "ambiguous_intersection", "trim pick lies on an intersection boundary"
        )
    removed_index = None
    for index, (lower, upper) in enumerate(zip(boundaries, boundaries[1:], strict=False)):
        if lower - tolerance <= pick_parameter <= upper + tolerance:
            removed_index = index
            break
    if removed_index is None:
        raise GeometryError("invalid_pick", "trim pick does not lie on the target curve")
    return [
        (lower, upper)
        for index, (lower, upper) in enumerate(zip(boundaries, boundaries[1:], strict=False))
        if index != removed_index and upper - lower > tolerance
    ]


def trim_entity(
    sketch: Sketch,
    target_id: str,
    cutter_ids: Sequence[str],
    pick_point: PointLike,
    operation_id: str,
    *,
    tolerance: float = 1e-7,
) -> GeometryOperationResult:
    """Remove the target segment containing ``pick_point``.

    Multiple intersections are handled only when the pick identifies exactly
    one bounded interval.  Coincident curves and boundary picks fail with the
    explicit ``ambiguous_intersection`` code.
    """

    validate_stable_id(operation_id, label="operation_id")
    target = sketch.entity(target_id)
    if not cutter_ids or len(cutter_ids) != len(set(cutter_ids)):
        raise GeometryError(
            "invalid_entity_selection", "trim requires unique cutter entity IDs"
        )
    if target_id in cutter_ids:
        raise GeometryError("invalid_entity_selection", "target cannot trim itself")
    pick = Point2D.from_value(pick_point)
    intersections: list[Point2D] = []
    for cutter_id in cutter_ids:
        cutter = sketch.entity(cutter_id)
        intersections.extend(
            entity_intersections(target, cutter, tolerance=tolerance)
        )
    unique: list[Point2D] = []
    for point in sorted(intersections, key=lambda item: (item.x, item.y)):
        if not any(distance(point, existing) <= tolerance for existing in unique):
            unique.append(point)
    if isinstance(target, LineEntity):
        pick_parameter = _point_parameter(target, pick)
        projected_pick = _point_on_line_parameter(target, pick_parameter)
        if (
            pick_parameter < -tolerance
            or pick_parameter > 1.0 + tolerance
            or distance(projected_pick, pick) > tolerance
        ):
            raise GeometryError("invalid_pick", "trim pick is not on the target line")
        intervals = _trim_intervals(
            [_point_parameter(target, point) for point in unique],
            pick_parameter,
            tolerance=tolerance,
        )
        outputs: list[SketchEntity] = [
            LineEntity(
                id=f"{operation_id}.segment-{index + 1}",
                start=_point_on_line_parameter(target, lower),
                end=_point_on_line_parameter(target, upper),
                construction=target.construction,
            )
            for index, (lower, upper) in enumerate(intervals)
        ]
    elif isinstance(target, ArcEntity):
        if not point_on_arc(target, pick, tolerance=tolerance):
            raise GeometryError("invalid_pick", "trim pick is not on the target arc")
        pick_parameter = _curve_parameter(target, pick)
        intervals = _trim_intervals(
            [_curve_parameter(target, point) for point in unique],
            pick_parameter,
            tolerance=tolerance,
        )
        outputs = [
            ArcEntity(
                id=f"{operation_id}.segment-{index + 1}",
                center=target.center,
                radius_mm=target.radius_mm,
                start=_point_on_arc_parameter(target, lower),
                end=_point_on_arc_parameter(target, upper),
                clockwise=target.clockwise,
                sweep_degrees=target.sweep_degrees * (upper - lower),
                source_mode="center_endpoints",
                construction=target.construction,
            )
            for index, (lower, upper) in enumerate(intervals)
        ]
    elif isinstance(target, CircleEntity):
        if abs(distance(target.center, pick) - target.radius_mm) > tolerance:
            raise GeometryError("invalid_pick", "trim pick is not on the target circle")
        if len(unique) < 2:
            raise GeometryError(
                "ambiguous_intersection",
                "trimming a circle requires at least two distinct intersections",
                entity_ids=(target_id, *cutter_ids),
            )
        angles = sorted(_angle(target.center, point) for point in unique)
        pick_angle = _angle(target.center, pick)
        boundaries = angles + [angles[0] + 360.0]
        removed_index = None
        adjusted_pick = pick_angle if pick_angle >= angles[0] else pick_angle + 360.0
        for index, (lower, upper) in enumerate(zip(boundaries, boundaries[1:], strict=False)):
            if lower + tolerance < adjusted_pick < upper - tolerance:
                removed_index = index
                break
            if abs(adjusted_pick - lower) <= tolerance or abs(adjusted_pick - upper) <= tolerance:
                raise GeometryError(
                    "ambiguous_intersection", "trim pick lies on an intersection boundary"
                )
        if removed_index is None:
            raise GeometryError("invalid_pick", "trim pick cannot be classified")
        output_arcs: list[SketchEntity] = []
        for index, (lower, upper) in enumerate(
            zip(boundaries, boundaries[1:], strict=False)
        ):
            if index == removed_index:
                continue
            start_angle = math.radians(lower % 360.0)
            end_angle = math.radians(upper % 360.0)
            output_arcs.append(
                ArcEntity(
                    id=f"{operation_id}.segment-{len(output_arcs) + 1}",
                    center=target.center,
                    radius_mm=target.radius_mm,
                    start=Point2D(
                        x=target.center.x + target.radius_mm * math.cos(start_angle),
                        y=target.center.y + target.radius_mm * math.sin(start_angle),
                    ),
                    end=Point2D(
                        x=target.center.x + target.radius_mm * math.cos(end_angle),
                        y=target.center.y + target.radius_mm * math.sin(end_angle),
                    ),
                    clockwise=False,
                    sweep_degrees=upper - lower,
                    source_mode="center_endpoints",
                    construction=target.construction,
                )
            )
        outputs = output_arcs
    else:
        raise GeometryError(
            "unsupported_geometry",
            "spline trimming requires an exact curve kernel and is intentionally rejected",
            entity_ids=(target_id,),
        )
    if not outputs:
        raise GeometryError("zero_length_geometry", "trim removed the complete target")
    output_ids = tuple(output.id for output in outputs)
    return GeometryOperationResult(
        entities=_replace_entities(sketch, {target_id}, outputs),
        mapping=_mapping(operation_id, {target_id: output_ids}),
    )


def extend_entity(
    sketch: Sketch,
    target_id: str,
    cutter_ids: Sequence[str],
    end: Literal["start", "end"],
    operation_id: str,
    *,
    tolerance: float = 1e-7,
) -> GeometryOperationResult:
    """Extend one target endpoint to the nearest unambiguous cutter."""

    validate_stable_id(operation_id, label="operation_id")
    target = sketch.entity(target_id)
    if not cutter_ids or len(cutter_ids) != len(set(cutter_ids)):
        raise GeometryError(
            "invalid_entity_selection", "extend requires unique cutter entity IDs"
        )
    if target_id in cutter_ids:
        raise GeometryError("invalid_entity_selection", "target cannot extend to itself")
    candidates: list[tuple[float, Point2D, str]] = []
    if isinstance(target, LineEntity):
        for cutter_id in cutter_ids:
            cutter = sketch.entity(cutter_id)
            if isinstance(cutter, LineEntity):
                result = _line_line_intersection(
                    target,
                    cutter,
                    bounded_first=False,
                    bounded_second=True,
                    tolerance=tolerance,
                )
                points = [] if result is None else [(result[0], result[1])]
            elif isinstance(cutter, (CircleEntity, ArcEntity)):
                points = _line_circle_intersections(
                    target,
                    cutter,
                    bounded_line=False,
                    bounded_curve=True,
                    tolerance=tolerance,
                )
            else:
                points = []
                for segment in _entity_segments(cutter):
                    result = _line_line_intersection(
                        target,
                        segment,
                        bounded_first=False,
                        bounded_second=True,
                        tolerance=tolerance,
                    )
                    if result is not None:
                        points.append((result[0], result[1]))
            for point, parameter in points:
                extension = -parameter if end == "start" else parameter - 1.0
                if extension > tolerance:
                    candidates.append((extension, point, cutter_id))
        if not candidates:
            raise GeometryError(
                "no_intersection",
                f"no cutter intersects the target beyond its {end} endpoint",
                entity_ids=(target_id, *cutter_ids),
            )
        candidates.sort(key=lambda item: (item[0], item[2], item[1].x, item[1].y))
        best_distance = candidates[0][0]
        tied = [item for item in candidates if abs(item[0] - best_distance) <= tolerance]
        unique_tied = []
        for item in tied:
            if not any(distance(item[1], existing[1]) <= tolerance for existing in unique_tied):
                unique_tied.append(item)
        if len(unique_tied) > 1:
            raise GeometryError(
                "ambiguous_intersection",
                "multiple equally-near extension intersections exist",
                entity_ids=(target_id, *(item[2] for item in unique_tied)),
            )
        point = candidates[0][1]
        output = target.model_copy(
            update={
                "id": f"{operation_id}.extended",
                "start" if end == "start" else "end": point,
            }
        )
    elif isinstance(target, ArcEntity):
        start_angle = _angle(target.center, target.start)
        for cutter_id in cutter_ids:
            cutter = sketch.entity(cutter_id)
            full_circle = CircleEntity(
                id=f"{operation_id}.probe",
                center=target.center,
                radius_mm=target.radius_mm,
            )
            for point in entity_intersections(
                full_circle, cutter, tolerance=tolerance
            ):
                parameter_sweep = _directed_sweep(
                    start_angle,
                    _angle(target.center, point),
                    clockwise=target.clockwise,
                )
                if end == "end":
                    extension = parameter_sweep - target.sweep_degrees
                else:
                    reverse_sweep = _directed_sweep(
                        _angle(target.center, point),
                        start_angle,
                        clockwise=target.clockwise,
                    )
                    extension = reverse_sweep
                if extension > tolerance and target.sweep_degrees + extension < 360.0 - tolerance:
                    candidates.append((extension, point, cutter_id))
        if not candidates:
            raise GeometryError(
                "no_intersection", f"no cutter intersects the extended arc at its {end}"
            )
        candidates.sort(key=lambda item: (item[0], item[2], item[1].x, item[1].y))
        best_distance = candidates[0][0]
        tied = [item for item in candidates if abs(item[0] - best_distance) <= tolerance]
        if len({(round(item[1].x, 9), round(item[1].y, 9)) for item in tied}) > 1:
            raise GeometryError(
                "ambiguous_intersection",
                "multiple equally-near arc extension intersections exist",
            )
        point = candidates[0][1]
        output = target.model_copy(
            update={
                "id": f"{operation_id}.extended",
                "start" if end == "start" else "end": point,
                "sweep_degrees": target.sweep_degrees + best_distance,
            }
        )
    else:
        raise GeometryError(
            "unsupported_geometry",
            "only line and arc entities can be extended",
            entity_ids=(target_id,),
        )
    return GeometryOperationResult(
        entities=_replace_entities(sketch, {target_id}, (output,)),
        mapping=_mapping(operation_id, {target_id: (output.id,)}),
    )


def _endpoint_pair(entity: SketchEntity) -> tuple[Point2D, Point2D] | None:
    if isinstance(entity, (LineEntity, ArcEntity)):
        return (entity.start, entity.end)
    if isinstance(entity, SplineEntity) and not entity.closed:
        points = entity.interpolation_points or entity.control_points
        return (points[0], points[-1])
    return None


def _point_key(point: Point2D, tolerance: float) -> tuple[int, int]:
    return (round(point.x / tolerance), round(point.y / tolerance))


def validate_sketch(sketch: Sketch, *, tolerance: float = 1e-7) -> ProfileReport:
    """Independently validate curve geometry and classify profile closure."""

    tolerance = finite_float(tolerance, label="sketch validation tolerance")
    if tolerance <= 0:
        raise ValueError("sketch validation tolerance must be positive")
    entities = [entity for entity in sketch.entities if not entity.construction]
    if not entities:
        return ProfileReport(state="empty", closed_loop_count=0)
    diagnostics: list[SketchDiagnostic] = []
    for entity in entities:
        if isinstance(entity, LineEntity) and entity.length <= tolerance:
            diagnostics.append(
                SketchDiagnostic(
                    code="zero_length_geometry",
                    message="line length is at or below tolerance",
                    entity_ids=(entity.id,),
                )
            )
        if isinstance(entity, (CircleEntity, ArcEntity)) and entity.radius_mm <= tolerance:
            diagnostics.append(
                SketchDiagnostic(
                    code="invalid_radius",
                    message="curve radius is at or below tolerance",
                    entity_ids=(entity.id,),
                )
            )
        if isinstance(entity, SplineEntity):
            segments = _entity_segments(entity)
            for first_index, first in enumerate(segments):
                for second_index in range(first_index + 2, len(segments)):
                    if entity.closed and first_index == 0 and second_index == len(segments) - 1:
                        continue
                    result = _line_line_intersection(
                        first, segments[second_index], tolerance=tolerance
                    )
                    if result is not None:
                        diagnostics.append(
                            SketchDiagnostic(
                                code="self_intersection",
                                message="spline crosses itself",
                                entity_ids=(entity.id,),
                            )
                        )
                        break
                if diagnostics and diagnostics[-1].entity_ids == (entity.id,):
                    break
    # Pairwise interior intersections are invalid for a profile.  Shared curve
    # endpoints are allowed and form the connectivity graph below.
    for first_index, first in enumerate(entities):
        for second in entities[first_index + 1 :]:
            try:
                intersections = entity_intersections(first, second, tolerance=tolerance)
            except GeometryError as exc:
                diagnostics.append(
                    SketchDiagnostic(
                        code=exc.code,
                        message=str(exc),
                        entity_ids=tuple(sorted((first.id, second.id))),
                    )
                )
                continue
            first_endpoints = _endpoint_pair(first) or ()
            second_endpoints = _endpoint_pair(second) or ()
            for intersection in intersections:
                shared_endpoint = any(
                    distance(intersection, endpoint) <= tolerance
                    for endpoint in first_endpoints
                ) and any(
                    distance(intersection, endpoint) <= tolerance
                    for endpoint in second_endpoints
                )
                if not shared_endpoint:
                    diagnostics.append(
                        SketchDiagnostic(
                            code="self_intersection",
                            message="profile entities intersect away from shared endpoints",
                            entity_ids=tuple(sorted((first.id, second.id))),
                        )
                    )
    endpoint_counts: dict[tuple[int, int], int] = defaultdict(int)
    endpoint_values: dict[tuple[int, int], Point2D] = {}
    graph: dict[tuple[int, int], set[tuple[int, int]]] = defaultdict(set)
    inherently_closed = 0
    for entity in entities:
        endpoints = _endpoint_pair(entity)
        if endpoints is None:
            inherently_closed += 1
            continue
        start_key = _point_key(endpoints[0], tolerance)
        end_key = _point_key(endpoints[1], tolerance)
        endpoint_counts[start_key] += 1
        endpoint_counts[end_key] += 1
        endpoint_values.setdefault(start_key, endpoints[0])
        endpoint_values.setdefault(end_key, endpoints[1])
        graph[start_key].add(end_key)
        graph[end_key].add(start_key)
    open_keys = sorted(key for key, count in endpoint_counts.items() if count != 2)
    closed_components = 0
    visited: set[tuple[int, int]] = set()
    for node in sorted(graph):
        if node in visited:
            continue
        stack = [node]
        component: set[tuple[int, int]] = set()
        while stack:
            current = stack.pop()
            if current in component:
                continue
            component.add(current)
            stack.extend(graph[current] - component)
        visited.update(component)
        if all(endpoint_counts[item] == 2 for item in component):
            closed_components += 1
    closed_loop_count = inherently_closed + closed_components
    has_hard_error = any(item.severity == "error" for item in diagnostics)
    if has_hard_error:
        state = "invalid"
    elif not endpoint_counts:
        state = "closed" if closed_loop_count == 1 else "multiple_closed"
    elif open_keys and closed_loop_count:
        state = "mixed"
    elif open_keys:
        state = "open"
    elif closed_loop_count == 1:
        state = "closed"
    else:
        state = "multiple_closed"
    return ProfileReport(
        state=state,
        closed_loop_count=closed_loop_count,
        open_endpoints=tuple(endpoint_values[key] for key in open_keys),
        diagnostics=tuple(
            sorted(diagnostics, key=lambda item: (item.code, item.entity_ids, item.message))
        ),
    )
