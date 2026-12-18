"""Contact sets and continuous contact queries for driven assemblies.

Collision bodies are intentionally lightweight analytic primitives.  Every
query first compares conservative world AABBs, then runs an exact primitive
test (oriented-box SAT, sphere/sphere, or sphere/oriented-box).  Driven queries
use swept tests for translating boxes plus bounded adaptive sampling and binary
refinement, so coarse animation samples do not silently tunnel through fixtures.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import combinations, product

from .kinematics import DriveSample, interpolate_pose
from .provenance import EvidenceScope
from .transform import IDENTITY, Pose

Vec3 = tuple[float, float, float]
Pair = tuple[str, str]


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Vec3, value: float) -> Vec3:
    return (a[0] * value, a[1] * value, a[2] * value)


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: Vec3) -> Vec3 | None:
    length = _norm(a)
    if length <= 1e-12:
        return None
    return _scale(a, 1.0 / length)


def _pair(a: str, b: str) -> Pair:
    if a == b:
        raise ValueError("contact pair must contain two different components")
    return (a, b) if a < b else (b, a)


@dataclass(frozen=True)
class AABB:
    """Axis-aligned box in a collision body's local coordinate system."""

    minimum: Vec3
    maximum: Vec3

    def __post_init__(self) -> None:
        if any(not math.isfinite(value) for value in (*self.minimum, *self.maximum)):
            raise ValueError("AABB coordinates must be finite")
        if any(low > high for low, high in zip(self.minimum, self.maximum)):
            raise ValueError("AABB minimum must not exceed maximum")

    @property
    def center(self) -> Vec3:
        return tuple((low + high) / 2.0 for low, high in zip(self.minimum, self.maximum))  # type: ignore[return-value]

    @property
    def half_extents(self) -> Vec3:
        return tuple((high - low) / 2.0 for low, high in zip(self.minimum, self.maximum))  # type: ignore[return-value]

    @property
    def smallest_extent(self) -> float:
        return min(high - low for low, high in zip(self.minimum, self.maximum))


@dataclass(frozen=True)
class Sphere:
    center: Vec3
    radius: float

    def __post_init__(self) -> None:
        if self.radius <= 0.0 or not math.isfinite(self.radius):
            raise ValueError("sphere radius must be finite and positive")
        if any(not math.isfinite(value) for value in self.center):
            raise ValueError("sphere center must be finite")

    @property
    def smallest_extent(self) -> float:
        return 2.0 * self.radius


@dataclass(frozen=True)
class CollisionShape:
    """An analytic collision primitive fixed to a component."""

    component_id: str
    shape: AABB | Sphere
    pose: Pose = IDENTITY
    id: str | None = None

    def __post_init__(self) -> None:
        if not self.component_id:
            raise ValueError("collision shape component_id must not be empty")
        if self.id is None:
            object.__setattr__(self, "id", f"collision-{self.component_id}")


@dataclass(frozen=True)
class ContactSet:
    """Named pair/group bindings with explicit exclusions.

    ``groups`` checks all pairs within each group. ``between_groups`` checks the
    Cartesian product of each left/right group pair.  With no bindings, all
    component pairs supplied to a detector are considered.
    """

    id: str
    pairs: tuple[Pair, ...] = ()
    groups: tuple[tuple[str, ...], ...] = ()
    between_groups: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    exclusions: tuple[Pair, ...] = ()

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("contact-set id must not be empty")
        object.__setattr__(self, "pairs", tuple(_pair(*item) for item in self.pairs))
        object.__setattr__(
            self, "exclusions", tuple(_pair(*item) for item in self.exclusions)
        )
        for group in self.groups:
            if len(set(group)) != len(group):
                raise ValueError("contact groups must not contain duplicate components")

    def candidate_pairs(self, available_components: Sequence[str] = ()) -> tuple[Pair, ...]:
        result = set(self.pairs)
        for group in self.groups:
            result.update(_pair(a, b) for a, b in combinations(sorted(group), 2))
        for left, right in self.between_groups:
            result.update(_pair(a, b) for a, b in product(sorted(left), sorted(right)) if a != b)
        if not result and available_components:
            result.update(
                _pair(a, b) for a, b in combinations(sorted(set(available_components)), 2)
            )
        result.difference_update(self.exclusions)
        return tuple(sorted(result))

    @property
    def excluded_pairs(self) -> tuple[Pair, ...]:
        return self.exclusions


@dataclass(frozen=True)
class ContactObservation:
    component_a: str
    component_b: str
    status: str
    clearance_mm: float
    penetration_mm: float
    witness_a: Vec3
    witness_b: Vec3
    broad_phase_passed: bool
    exact_method: str
    evidence_scope: EvidenceScope = EvidenceScope.DECLARED_COLLISION_PROXY
    parameter: float | None = None
    time_s: float | None = None
    pose_a: Pose | None = None
    pose_b: Pose | None = None

    @property
    def is_contact(self) -> bool:
        return self.status in {"touching", "interference"}


@dataclass(frozen=True)
class MotionContactResult:
    contact_set_id: str
    observation: ContactObservation
    poses: Mapping[str, Pose]
    segment: tuple[int, int]
    refined: bool

    @property
    def parameter(self) -> float:
        assert self.observation.parameter is not None
        return self.observation.parameter

    @property
    def time_s(self) -> float:
        assert self.observation.time_s is not None
        return self.observation.time_s

    @property
    def clearance_mm(self) -> float:
        return self.observation.clearance_mm

    @property
    def penetration_mm(self) -> float:
        return self.observation.penetration_mm


@dataclass(frozen=True)
class _WorldAABB:
    minimum: Vec3
    maximum: Vec3

    def overlaps(self, other: _WorldAABB, tolerance: float) -> bool:
        return all(
            left_min <= right_max + tolerance and right_min <= left_max + tolerance
            for left_min, left_max, right_min, right_max in zip(
                self.minimum, self.maximum, other.minimum, other.maximum
            )
        )

    def union(self, other: _WorldAABB) -> _WorldAABB:
        return _WorldAABB(
            minimum=tuple(min(a, b) for a, b in zip(self.minimum, other.minimum)),  # type: ignore[arg-type]
            maximum=tuple(max(a, b) for a, b in zip(self.maximum, other.maximum)),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class _WorldBox:
    center: Vec3
    half_extents: Vec3
    axes: tuple[Vec3, Vec3, Vec3]
    bounds: _WorldAABB


@dataclass(frozen=True)
class _WorldSphere:
    center: Vec3
    radius: float
    bounds: _WorldAABB


_WorldShape = _WorldBox | _WorldSphere


def _world_shape(body: CollisionShape, component_pose: Pose) -> _WorldShape:
    pose = component_pose.compose(body.pose)
    if isinstance(body.shape, Sphere):
        center = pose.apply(body.shape.center)
        radius = body.shape.radius
        return _WorldSphere(
            center=center,
            radius=radius,
            bounds=_WorldAABB(
                minimum=tuple(value - radius for value in center),  # type: ignore[arg-type]
                maximum=tuple(value + radius for value in center),  # type: ignore[arg-type]
            ),
        )
    center = pose.apply(body.shape.center)
    half = body.shape.half_extents
    axes = (
        pose.rotate((1.0, 0.0, 0.0)),
        pose.rotate((0.0, 1.0, 0.0)),
        pose.rotate((0.0, 0.0, 1.0)),
    )
    world_half = tuple(
        sum(abs(axes[index][world_axis]) * half[index] for index in range(3))
        for world_axis in range(3)
    )
    return _WorldBox(
        center=center,
        half_extents=half,
        axes=axes,
        bounds=_WorldAABB(
            minimum=tuple(value - extent for value, extent in zip(center, world_half)),  # type: ignore[arg-type]
            maximum=tuple(value + extent for value, extent in zip(center, world_half)),  # type: ignore[arg-type]
        ),
    )


def _component_radius(body: CollisionShape) -> float:
    """Conservative radius about the component origin for any body orientation."""

    if isinstance(body.shape, Sphere):
        center = body.pose.apply(body.shape.center)
        return _norm(center) + body.shape.radius
    corners = product(
        (body.shape.minimum[0], body.shape.maximum[0]),
        (body.shape.minimum[1], body.shape.maximum[1]),
        (body.shape.minimum[2], body.shape.maximum[2]),
    )
    return max(_norm(body.pose.apply(corner)) for corner in corners)


def _quaternion_angle(left: Pose, right: Pose) -> float:
    dot = abs(sum(a * b for a, b in zip(left.q, right.q)))
    return 2.0 * math.acos(min(1.0, max(-1.0, dot)))


def _swept_bounds(body: CollisionShape, left: Pose, right: Pose) -> _WorldAABB:
    endpoint_bounds = _world_shape(body, left).bounds.union(_world_shape(body, right).bounds)
    if _quaternion_angle(left, right) <= 1e-12:
        return endpoint_bounds
    radius = _component_radius(body)
    rotational_bounds = _WorldAABB(
        minimum=tuple(min(a, b) - radius for a, b in zip(left.t, right.t)),  # type: ignore[arg-type]
        maximum=tuple(max(a, b) + radius for a, b in zip(left.t, right.t)),  # type: ignore[arg-type]
    )
    return endpoint_bounds.union(rotational_bounds)


def _status(clearance: float, penetration: float, tolerance: float) -> str:
    if clearance > tolerance:
        return "separated"
    if penetration > tolerance:
        return "interference"
    return "touching"


def _box_box(
    a: _WorldBox, b: _WorldBox, tolerance: float
) -> tuple[str, float, float, Vec3, Vec3, str]:
    candidate_axes: list[Vec3] = [*a.axes, *b.axes]
    candidate_axes.extend(_cross(left, right) for left in a.axes for right in b.axes)
    delta = _sub(b.center, a.center)
    separations: list[tuple[float, Vec3]] = []
    overlaps: list[tuple[float, Vec3]] = []
    for raw_axis in candidate_axes:
        axis = _unit(raw_axis)
        if axis is None:
            continue
        distance = abs(_dot(delta, axis))
        radius_a = sum(
            extent * abs(_dot(local_axis, axis))
            for extent, local_axis in zip(a.half_extents, a.axes)
        )
        radius_b = sum(
            extent * abs(_dot(local_axis, axis))
            for extent, local_axis in zip(b.half_extents, b.axes)
        )
        signed = distance - radius_a - radius_b
        direction = axis if _dot(delta, axis) >= 0.0 else _scale(axis, -1.0)
        if signed > 0.0:
            separations.append((signed, direction))
        else:
            overlaps.append((-signed, direction))
    if separations:
        clearance, direction = max(separations, key=lambda item: item[0])
        witness_a = _add(a.center, _scale(direction, _support_radius(a, direction)))
        witness_b = _add(b.center, _scale(direction, -_support_radius(b, direction)))
        state = _status(clearance, 0.0, tolerance)
        return (
            state,
            clearance if state == "separated" else 0.0,
            0.0,
            witness_a,
            witness_b,
            "obb_sat",
        )
    penetration, direction = min(overlaps, key=lambda item: item[0])
    witness_a = _add(a.center, _scale(direction, _support_radius(a, direction)))
    witness_b = _add(b.center, _scale(direction, -_support_radius(b, direction)))
    state = _status(0.0, penetration, tolerance)
    return state, 0.0, penetration if state == "interference" else 0.0, witness_a, witness_b, "obb_sat"


def _support_radius(box: _WorldBox, axis: Vec3) -> float:
    return sum(
        extent * abs(_dot(local_axis, axis))
        for extent, local_axis in zip(box.half_extents, box.axes)
    )


def _sphere_sphere(
    a: _WorldSphere, b: _WorldSphere, tolerance: float
) -> tuple[str, float, float, Vec3, Vec3, str]:
    delta = _sub(b.center, a.center)
    distance = _norm(delta)
    direction = _unit(delta) or (1.0, 0.0, 0.0)
    signed = distance - a.radius - b.radius
    clearance = max(0.0, signed)
    penetration = max(0.0, -signed)
    state = _status(clearance, penetration, tolerance)
    if state == "touching":
        clearance = penetration = 0.0
    return (
        state,
        clearance,
        penetration,
        _add(a.center, _scale(direction, a.radius)),
        _add(b.center, _scale(direction, -b.radius)),
        "sphere_sphere",
    )


def _sphere_box(
    sphere: _WorldSphere, box: _WorldBox, tolerance: float
) -> tuple[str, float, float, Vec3, Vec3, str]:
    delta = _sub(sphere.center, box.center)
    local = tuple(_dot(delta, axis) for axis in box.axes)
    closest_local = tuple(
        min(max(value, -extent), extent) for value, extent in zip(local, box.half_extents)
    )
    closest = box.center
    for value, axis in zip(closest_local, box.axes):
        closest = _add(closest, _scale(axis, value))
    outward = _sub(sphere.center, closest)
    distance = _norm(outward)
    if distance > 1e-12:
        direction = _scale(outward, 1.0 / distance)
        signed = distance - sphere.radius
        clearance = max(0.0, signed)
        penetration = max(0.0, -signed)
        sphere_witness = _add(sphere.center, _scale(direction, -sphere.radius))
        box_witness = closest
    else:
        face_distances = [
            (extent - abs(value), index) for index, (value, extent) in enumerate(
                zip(local, box.half_extents)
            )
        ]
        face_distance, index = min(face_distances)
        sign = 1.0 if local[index] >= 0.0 else -1.0
        direction = _scale(box.axes[index], sign)
        box_witness = _add(sphere.center, _scale(direction, face_distance))
        sphere_witness = _add(sphere.center, _scale(direction, sphere.radius))
        clearance = 0.0
        penetration = sphere.radius + face_distance
    state = _status(clearance, penetration, tolerance)
    if state == "touching":
        clearance = penetration = 0.0
    return state, clearance, penetration, sphere_witness, box_witness, "sphere_obb"


def _observe_world_pair(
    component_a: str,
    component_b: str,
    shape_a: _WorldShape,
    shape_b: _WorldShape,
    tolerance: float,
) -> ContactObservation:
    broad = shape_a.bounds.overlaps(shape_b.bounds, tolerance)
    if not broad:
        clearance, witness_a, witness_b = _broad_phase_clearance(
            shape_a.bounds, shape_b.bounds
        )
        return ContactObservation(
            component_a=component_a,
            component_b=component_b,
            status="separated",
            clearance_mm=clearance,
            penetration_mm=0.0,
            witness_a=witness_a,
            witness_b=witness_b,
            broad_phase_passed=False,
            exact_method="world_aabb_broad_phase",
        )
    if isinstance(shape_a, _WorldBox) and isinstance(shape_b, _WorldBox):
        values = _box_box(shape_a, shape_b, tolerance)
    elif isinstance(shape_a, _WorldSphere) and isinstance(shape_b, _WorldSphere):
        values = _sphere_sphere(shape_a, shape_b, tolerance)
    elif isinstance(shape_a, _WorldSphere):
        values = _sphere_box(shape_a, shape_b, tolerance)
    else:
        state, clearance, penetration, witness_b, witness_a, method = _sphere_box(
            shape_b, shape_a, tolerance
        )
        values = state, clearance, penetration, witness_a, witness_b, method
    state, clearance, penetration, witness_a, witness_b, method = values
    return ContactObservation(
        component_a=component_a,
        component_b=component_b,
        status=state,
        clearance_mm=clearance,
        penetration_mm=penetration,
        witness_a=witness_a,
        witness_b=witness_b,
        broad_phase_passed=broad,
        exact_method=method,
    )


def _broad_phase_clearance(a: _WorldAABB, b: _WorldAABB) -> tuple[float, Vec3, Vec3]:
    witness_a: list[float] = []
    witness_b: list[float] = []
    for a_min, a_max, b_min, b_max in zip(a.minimum, a.maximum, b.minimum, b.maximum):
        if a_max < b_min:
            witness_a.append(a_max)
            witness_b.append(b_min)
        elif b_max < a_min:
            witness_a.append(a_min)
            witness_b.append(b_max)
        else:
            common = (max(a_min, b_min) + min(a_max, b_max)) / 2.0
            witness_a.append(common)
            witness_b.append(common)
    a_point: Vec3 = tuple(witness_a)  # type: ignore[assignment]
    b_point: Vec3 = tuple(witness_b)  # type: ignore[assignment]
    return _norm(_sub(b_point, a_point)), a_point, b_point


class ContactDetector:
    """Evaluate static or driven contact for registered component shapes."""

    def __init__(self, shapes: Sequence[CollisionShape], *, tolerance_mm: float = 1e-6):
        if tolerance_mm < 0.0:
            raise ValueError("contact tolerance must be non-negative")
        self.shapes = tuple(shapes)
        self.tolerance_mm = tolerance_mm
        self._by_component: dict[str, list[CollisionShape]] = {}
        seen_ids: set[str] = set()
        for shape in self.shapes:
            if shape.id in seen_ids:
                raise ValueError(f"duplicate collision shape id {shape.id!r}")
            seen_ids.add(shape.id)
            self._by_component.setdefault(shape.component_id, []).append(shape)

    def observe_pair(self, pair: Pair, poses: Mapping[str, Pose]) -> ContactObservation:
        component_a, component_b = _pair(*pair)
        try:
            bodies_a = self._by_component[component_a]
            bodies_b = self._by_component[component_b]
            pose_a = poses[component_a]
            pose_b = poses[component_b]
        except KeyError as exc:
            raise KeyError(f"missing collision body or pose for {exc.args[0]!r}") from exc
        observations = [
            _observe_world_pair(
                component_a,
                component_b,
                _world_shape(body_a, pose_a),
                _world_shape(body_b, pose_b),
                self.tolerance_mm,
            )
            for body_a in bodies_a
            for body_b in bodies_b
        ]
        contacts = [item for item in observations if item.is_contact]
        if contacts:
            return max(contacts, key=lambda item: item.penetration_mm)
        return min(observations, key=lambda item: item.clearance_mm)

    def observe(
        self, contact_set: ContactSet, poses: Mapping[str, Pose]
    ) -> tuple[ContactObservation, ...]:
        pairs = contact_set.candidate_pairs(tuple(self._by_component))
        return tuple(self.observe_pair(pair, poses) for pair in pairs)

    def first_contact(
        self,
        contact_set: ContactSet,
        samples: Sequence[DriveSample],
        *,
        parameter_tolerance: float = 1e-6,
        max_substeps: int = 2048,
    ) -> MotionContactResult | None:
        if not samples:
            return None
        if parameter_tolerance <= 0.0:
            raise ValueError("parameter_tolerance must be positive")
        if max_substeps < 2:
            raise ValueError("max_substeps must be at least two")
        pairs = contact_set.candidate_pairs(tuple(self._by_component))
        first = self._first_at_sample(contact_set, pairs, samples[0], (0, 0))
        if first is not None:
            return first
        for left_index, (left, right) in enumerate(zip(samples, samples[1:])):
            candidate = self._first_in_segment(
                contact_set,
                pairs,
                left,
                right,
                (left_index, left_index + 1),
                parameter_tolerance,
                max_substeps,
            )
            if candidate is not None:
                return candidate
        return None

    def _first_at_sample(
        self,
        contact_set: ContactSet,
        pairs: Sequence[Pair],
        sample: DriveSample,
        segment: tuple[int, int],
    ) -> MotionContactResult | None:
        contacts = [
            self._at_parameter(pair, sample.poses, sample.parameter, sample.time_s)
            for pair in pairs
        ]
        contacts = [item for item in contacts if item.is_contact]
        if not contacts:
            return None
        observation = max(contacts, key=lambda item: item.penetration_mm)
        return MotionContactResult(
            contact_set_id=contact_set.id,
            observation=observation,
            poses=dict(sample.poses),
            segment=segment,
            refined=False,
        )

    def _at_parameter(
        self,
        pair: Pair,
        poses: Mapping[str, Pose],
        parameter: float,
        time_s: float,
    ) -> ContactObservation:
        observation = self.observe_pair(pair, poses)
        return replace(
            observation,
            parameter=parameter,
            time_s=time_s,
            pose_a=poses[observation.component_a],
            pose_b=poses[observation.component_b],
        )

    def _first_in_segment(
        self,
        contact_set: ContactSet,
        pairs: Sequence[Pair],
        left: DriveSample,
        right: DriveSample,
        segment: tuple[int, int],
        parameter_tolerance: float,
        max_substeps: int,
    ) -> MotionContactResult | None:
        best: tuple[float, ContactObservation, Mapping[str, Pose], bool] | None = None
        for pair in pairs:
            if not self._swept_broad_phase(pair, left.poses, right.poses):
                continue
            fractions = self._candidate_fractions(pair, left.poses, right.poses, max_substeps)
            prior_fraction = 0.0
            for fraction in fractions:
                poses = _interpolate_poses(left.poses, right.poses, fraction)
                parameter = _lerp(left.parameter, right.parameter, fraction)
                time_s = _lerp(left.time_s, right.time_s, fraction)
                observation = self._at_parameter(pair, poses, parameter, time_s)
                if observation.is_contact:
                    refined_fraction, refined_observation, refined_poses = self._refine(
                        pair,
                        left,
                        right,
                        prior_fraction,
                        fraction,
                        parameter_tolerance,
                    )
                    value = (
                        refined_fraction,
                        refined_observation,
                        refined_poses,
                        fraction != prior_fraction,
                    )
                    if best is None or value[0] < best[0]:
                        best = value
                    break
                prior_fraction = fraction
        if best is None:
            return None
        _, observation, poses, refined = best
        return MotionContactResult(
            contact_set_id=contact_set.id,
            observation=observation,
            poses=poses,
            segment=segment,
            refined=refined,
        )

    def _swept_broad_phase(
        self, pair: Pair, left: Mapping[str, Pose], right: Mapping[str, Pose]
    ) -> bool:
        component_a, component_b = pair
        for shape_a in self._by_component[component_a]:
            for shape_b in self._by_component[component_b]:
                bounds_a = _swept_bounds(
                    shape_a, left[component_a], right[component_a]
                )
                bounds_b = _swept_bounds(
                    shape_b, left[component_b], right[component_b]
                )
                if bounds_a.overlaps(bounds_b, self.tolerance_mm):
                    return True
        return False

    def _candidate_fractions(
        self,
        pair: Pair,
        left: Mapping[str, Pose],
        right: Mapping[str, Pose],
        max_substeps: int,
    ) -> tuple[float, ...]:
        exact = self._translation_toi(pair, left, right)
        minimum_extent = min(
            shape.shape.smallest_extent
            for component in pair
            for shape in self._by_component[component]
        )
        travel = sum(
            _norm(_sub(right[component].t, left[component].t)) for component in pair
        )
        for component in pair:
            angle = _quaternion_angle(left[component], right[component])
            radius = max(
                _component_radius(shape) for shape in self._by_component[component]
            )
            travel += angle * radius
        steps = max(16, math.ceil(travel / max(minimum_extent * 0.25, 1e-9)))
        steps = min(max_substeps, steps)
        fractions = {index / steps for index in range(1, steps + 1)}
        if exact is not None:
            fractions.add(exact)
            fractions.add(min(1.0, exact + 1e-9))
        return tuple(sorted(fractions))

    def _translation_toi(
        self, pair: Pair, left: Mapping[str, Pose], right: Mapping[str, Pose]
    ) -> float | None:
        """Exact slab TOI for a single pair of non-rotating local AABBs."""

        component_a, component_b = pair
        if len(self._by_component[component_a]) != 1 or len(self._by_component[component_b]) != 1:
            return None
        body_a = self._by_component[component_a][0]
        body_b = self._by_component[component_b][0]
        if not isinstance(body_a.shape, AABB) or not isinstance(body_b.shape, AABB):
            return None
        if not left[component_a].almost_equal(
            Pose(t=left[component_a].t, q=right[component_a].q), tol_pos=0.0, tol_rot=1e-12
        ):
            return None
        if not left[component_b].almost_equal(
            Pose(t=left[component_b].t, q=right[component_b].q), tol_pos=0.0, tol_rot=1e-12
        ):
            return None
        a0 = _world_shape(body_a, left[component_a]).bounds
        b0 = _world_shape(body_b, left[component_b]).bounds
        velocity_a = _sub(right[component_a].t, left[component_a].t)
        velocity_b = _sub(right[component_b].t, left[component_b].t)
        velocity = _sub(velocity_b, velocity_a)
        enter, exit_ = 0.0, 1.0
        for index in range(3):
            if abs(velocity[index]) <= 1e-15:
                if b0.maximum[index] < a0.minimum[index] or b0.minimum[index] > a0.maximum[index]:
                    return None
                continue
            first = (a0.minimum[index] - b0.maximum[index]) / velocity[index]
            second = (a0.maximum[index] - b0.minimum[index]) / velocity[index]
            axis_enter, axis_exit = sorted((first, second))
            enter = max(enter, axis_enter)
            exit_ = min(exit_, axis_exit)
            if enter > exit_:
                return None
        return min(1.0, max(0.0, enter)) if exit_ >= 0.0 and enter <= 1.0 else None

    def _refine(
        self,
        pair: Pair,
        left: DriveSample,
        right: DriveSample,
        separated_fraction: float,
        contact_fraction: float,
        parameter_tolerance: float,
    ) -> tuple[float, ContactObservation, Mapping[str, Pose]]:
        low, high = separated_fraction, contact_fraction
        while abs(_lerp(left.parameter, right.parameter, high) - _lerp(
            left.parameter, right.parameter, low
        )) > parameter_tolerance:
            middle = (low + high) / 2.0
            poses = _interpolate_poses(left.poses, right.poses, middle)
            observation = self.observe_pair(pair, poses)
            if observation.is_contact:
                high = middle
            else:
                low = middle
        poses = _interpolate_poses(left.poses, right.poses, high)
        parameter = _lerp(left.parameter, right.parameter, high)
        time_s = _lerp(left.time_s, right.time_s, high)
        return high, self._at_parameter(pair, poses, parameter, time_s), poses


def _lerp(left: float, right: float, fraction: float) -> float:
    return left + (right - left) * fraction


def _interpolate_poses(
    left: Mapping[str, Pose], right: Mapping[str, Pose], fraction: float
) -> Mapping[str, Pose]:
    if set(left) != set(right):
        raise ValueError("drive samples must contain the same component poses")
    return {
        component: interpolate_pose(left[component], right[component], fraction)
        for component in sorted(left)
    }


def detect_contact(
    shape_a: CollisionShape,
    shape_b: CollisionShape,
    poses: Mapping[str, Pose],
    *,
    tolerance_mm: float = 1e-6,
) -> ContactObservation:
    """Convenience wrapper for a single static pair."""

    return ContactDetector((shape_a, shape_b), tolerance_mm=tolerance_mm).observe_pair(
        (shape_a.component_id, shape_b.component_id), poses
    )


def first_contact_during_drive(
    samples: Sequence[DriveSample],
    shapes: Sequence[CollisionShape],
    contact_set: ContactSet,
    *,
    tolerance_mm: float = 1e-6,
    parameter_tolerance: float = 1e-6,
) -> MotionContactResult | None:
    """Convenience wrapper for continuous contact over drive animation samples."""

    return ContactDetector(shapes, tolerance_mm=tolerance_mm).first_contact(
        contact_set, samples, parameter_tolerance=parameter_tolerance
    )


CollisionBody = CollisionShape


__all__ = [
    "AABB",
    "CollisionBody",
    "CollisionShape",
    "ContactDetector",
    "ContactObservation",
    "ContactSet",
    "MotionContactResult",
    "Sphere",
    "detect_contact",
    "first_contact_during_drive",
]
