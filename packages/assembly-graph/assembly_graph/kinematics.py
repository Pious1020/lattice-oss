"""Deterministic rigid-body assembly kinematics.

The original mate solver in :mod:`assembly_graph.mates` intentionally solves a
tree of fixed placements.  This module is the complementary motion model: it
keeps stable component/frame/interface identifiers, supports one-DOF joints,
and treats additional edges as closed-loop consistency checks.

Angles are degrees, distances are millimetres, and poses use the package-wide
``Pose`` convention (rotate, then translate).
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

from .transform import IDENTITY, Pose, quat_from_axis_angle, quat_normalize


class JointKind(str, Enum):
    """Supported joint motion families."""

    RIGID = "rigid"
    REVOLUTE = "revolute"
    PRISMATIC = "prismatic"


def _kind(value: JointKind | str) -> JointKind:
    aliases = {
        "fixed": JointKind.RIGID,
        "hinge": JointKind.REVOLUTE,
        "slider": JointKind.PRISMATIC,
    }
    if value in aliases:
        return aliases[value]
    try:
        return JointKind(value)
    except ValueError as exc:
        raise ValueError(f"unsupported joint kind {value!r}") from exc


def _axis_unit(axis: tuple[float, float, float]) -> tuple[float, float, float]:
    norm = math.sqrt(sum(value * value for value in axis))
    if norm <= 1e-15:
        raise ValueError("joint axis must be non-zero")
    return tuple(value / norm for value in axis)  # type: ignore[return-value]


@dataclass(frozen=True)
class ComponentDefinition:
    """A stable kinematic component and its current/reference world placement."""

    id: str
    initial_pose: Pose = IDENTITY
    name: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("component id must not be empty")


@dataclass(frozen=True)
class LocalFrame:
    """A named frame fixed in a component's local coordinate system."""

    id: str
    component_id: str
    pose: Pose = IDENTITY

    def __post_init__(self) -> None:
        if not self.id or not self.component_id:
            raise ValueError("frame id and component_id must not be empty")


@dataclass(frozen=True)
class JointInterface:
    """A stable joint attachment interface, optionally relative to a local frame."""

    id: str
    component_id: str
    frame_id: str | None = None
    pose: Pose = IDENTITY

    def __post_init__(self) -> None:
        if not self.id or not self.component_id:
            raise ValueError("interface id and component_id must not be empty")


@dataclass(frozen=True)
class JointLimits:
    """Inclusive joint limits in degrees (revolute) or mm (prismatic)."""

    lower: float | None = None
    upper: float | None = None

    def __post_init__(self) -> None:
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError("joint lower limit must not exceed upper limit")

    def contains(self, value: float, tolerance: float = 1e-12) -> bool:
        return not (
            (self.lower is not None and value < self.lower - tolerance)
            or (self.upper is not None and value > self.upper + tolerance)
        )

    def require(self, value: float, joint_id: str) -> None:
        if not math.isfinite(value):
            raise ValueError(f"{joint_id}: joint position must be finite")
        if not self.contains(value):
            raise ValueError(
                f"{joint_id}: position {value} outside limits "
                f"[{self.lower}, {self.upper}]"
            )


@dataclass(frozen=True)
class JointDefinition:
    """A directed relation placing ``child_component`` from ``parent_component``.

    For a normal joint, the parent and child interfaces coincide at
    ``reference_position``.  An as-built joint instead preserves the supplied
    component ``initial_pose`` values at ``initial_position`` and applies later
    motion about the parent interface.
    """

    id: str
    parent_component: str
    child_component: str
    kind: JointKind | str
    parent_interface: str | None = None
    child_interface: str | None = None
    axis: tuple[float, float, float] = (0.0, 0.0, 1.0)
    limits: JointLimits = field(default_factory=JointLimits)
    reference_position: float = 0.0
    initial_position: float = 0.0
    as_built: bool = False
    enabled: bool = True

    def __post_init__(self) -> None:
        if not self.id or not self.parent_component or not self.child_component:
            raise ValueError("joint id and component ids must not be empty")
        if self.parent_component == self.child_component:
            raise ValueError(f"{self.id}: a joint cannot connect a component to itself")
        object.__setattr__(self, "kind", _kind(self.kind))
        object.__setattr__(self, "axis", _axis_unit(tuple(self.axis)))
        self.limits.require(self.initial_position, self.id)
        self.limits.require(self.reference_position, self.id)

    @property
    def zero_position(self) -> float:
        """Coordinate value at the joint's declared reference/zero pose."""

        return self.reference_position

    @property
    def degrees_of_freedom(self) -> int:
        return 0 if self.kind is JointKind.RIGID else 1


@dataclass(frozen=True)
class LoopInconsistency:
    joint_id: str
    component_id: str
    translation_error_mm: float
    rotation_error_deg: float
    existing_pose: Pose
    expected_pose: Pose


class ClosedLoopError(ValueError):
    """Raised when a loop predicts conflicting poses for one component."""

    def __init__(self, inconsistencies: Sequence[LoopInconsistency]):
        self.inconsistencies = tuple(inconsistencies)
        details = ", ".join(
            f"{item.joint_id}: {item.translation_error_mm:.6g} mm/"
            f"{item.rotation_error_deg:.6g} deg"
            for item in self.inconsistencies
        )
        super().__init__(f"closed-loop kinematic inconsistency ({details})")


@dataclass(frozen=True)
class KinematicsResult:
    poses: Mapping[str, Pose]
    joint_positions: Mapping[str, float]
    loop_inconsistencies: tuple[LoopInconsistency, ...] = ()
    loop_closure_checks: tuple[LoopInconsistency, ...] = ()


@dataclass(frozen=True)
class DependencyState:
    revision: int
    dirty_components: tuple[str, ...]
    joint_positions: Mapping[str, float]


@dataclass(frozen=True)
class DOFReport:
    """Instantaneous mobility at the assembly's current joint positions.

    ``total`` is deliberately optional: an inconsistent current closure has no
    single configuration at which a constraint rank can be evaluated, so
    reporting an integer there would invent mobility evidence.
    """

    total: int | None
    by_joint: Mapping[str, int]
    fixed_components: tuple[str, ...]
    moving_components: tuple[str, ...]
    closed_loop_edges: tuple[str, ...]
    status: Literal["evaluated", "not_evaluated"] = "evaluated"
    basis: Literal["instantaneous_constraint_jacobian", "not_evaluated"] = (
        "instantaneous_constraint_jacobian"
    )
    detail: str | None = None


@dataclass(frozen=True)
class DriveSample:
    index: int
    time_s: float
    parameter: float
    joint_positions: Mapping[str, float]
    poses: Mapping[str, Pose]

    @property
    def time(self) -> float:
        return self.time_s


@dataclass(frozen=True)
class DriveResult(Sequence[DriveSample]):
    joint_id: str
    samples: tuple[DriveSample, ...]
    duration_s: float

    def __getitem__(self, index: int | slice) -> DriveSample | tuple[DriveSample, ...]:
        return self.samples[index]

    def __len__(self) -> int:
        return len(self.samples)

    def __iter__(self) -> Iterator[DriveSample]:
        return iter(self.samples)

    @property
    def animation_data(self) -> tuple[Mapping[str, object], ...]:
        """Renderer-friendly deterministic keyframes without losing typed samples."""

        return tuple(
            {
                "index": sample.index,
                "time_s": sample.time_s,
                "parameter": sample.parameter,
                "joint_positions": dict(sample.joint_positions),
                "poses": dict(sample.poses),
            }
            for sample in self.samples
        )


def interpolate_pose(a: Pose, b: Pose, fraction: float) -> Pose:
    """Deterministic normalized-linear pose interpolation for contact refinement."""

    if not 0.0 <= fraction <= 1.0:
        raise ValueError("interpolation fraction must be in [0, 1]")
    translation = tuple(
        left + (right - left) * fraction for left, right in zip(a.t, b.t)
    )
    dot = sum(left * right for left, right in zip(a.q, b.q))
    right_q = b.q if dot >= 0.0 else tuple(-value for value in b.q)
    quaternion = quat_normalize(
        tuple(
            left + (right - left) * fraction for left, right in zip(a.q, right_q)
        )
    )
    return Pose(t=translation, q=quaternion)  # type: ignore[arg-type]


def _rotation_error_deg(a: Pose, b: Pose) -> float:
    dot = abs(sum(left * right for left, right in zip(a.q, b.q)))
    return math.degrees(2.0 * math.acos(min(1.0, max(-1.0, dot))))


def _cross(
    a: tuple[float, float, float], b: tuple[float, float, float]
) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _perpendicular_basis(
    axis: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Return a stable orthonormal basis for the plane normal to ``axis``."""

    references = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    reference = min(references, key=lambda item: abs(sum(a * b for a, b in zip(axis, item))))
    first = _axis_unit(_cross(axis, reference))
    second = _axis_unit(_cross(axis, first))
    return first, second


def _matrix_rank(rows: Sequence[Sequence[float]], column_count: int) -> int:
    """Deterministic numeric rank for the small pure-Python constraint matrix."""

    matrix: list[list[float]] = []
    for source in rows:
        scale = max((abs(value) for value in source), default=0.0)
        if scale > 0.0:
            matrix.append([value / scale for value in source])
    rank = 0
    tolerance = 1e-10
    for column in range(column_count):
        pivot = max(range(rank, len(matrix)), key=lambda row: abs(matrix[row][column]), default=None)
        if pivot is None or abs(matrix[pivot][column]) <= tolerance:
            continue
        matrix[rank], matrix[pivot] = matrix[pivot], matrix[rank]
        pivot_value = matrix[rank][column]
        matrix[rank] = [value / pivot_value for value in matrix[rank]]
        for row in range(len(matrix)):
            if row == rank:
                continue
            factor = matrix[row][column]
            if abs(factor) <= tolerance:
                continue
            matrix[row] = [
                value - factor * pivot_value
                for value, pivot_value in zip(matrix[row], matrix[rank])
            ]
        rank += 1
        if rank == len(matrix):
            break
    return rank


class AssemblyKinematics:
    """Typed, deterministic forward-kinematics model."""

    def __init__(
        self,
        components: Sequence[ComponentDefinition],
        joints: Sequence[JointDefinition],
        *,
        frames: Sequence[LocalFrame] = (),
        interfaces: Sequence[JointInterface] = (),
        position_tolerance_mm: float = 1e-6,
        rotation_tolerance_deg: float = 1e-6,
    ) -> None:
        self.components = self._index_unique(components, "component")
        self.frames = self._index_unique(frames, "frame")
        self.interfaces = self._index_unique(interfaces, "interface")
        self.joints = self._index_unique(joints, "joint")
        self.position_tolerance_mm = position_tolerance_mm
        self.rotation_tolerance_deg = rotation_tolerance_deg
        if position_tolerance_mm < 0.0 or rotation_tolerance_deg < 0.0:
            raise ValueError("kinematic tolerances must be non-negative")
        self._validate_references()
        self._as_built_relations = {
            joint.id: self.components[joint.parent_component]
            .initial_pose.inverse()
            .compose(self.components[joint.child_component].initial_pose)
            for joint in joints
            if joint.as_built
        }
        self._positions: dict[str, float] = {
            joint.id: joint.initial_position for joint in joints if joint.enabled
        }
        self._revision = 0
        self._dirty: set[str] = set(self.components)
        self.last_result: KinematicsResult | None = None

    @staticmethod
    def _index_unique(items: Sequence[object], label: str) -> dict[str, object]:
        result: dict[str, object] = {}
        for item in items:
            item_id = getattr(item, "id")
            if item_id in result:
                raise ValueError(f"duplicate {label} id {item_id!r}")
            result[item_id] = item
        return result

    def _validate_references(self) -> None:
        for frame in self.frames.values():
            if frame.component_id not in self.components:
                raise KeyError(f"{frame.id}: unknown component {frame.component_id!r}")
        for interface in self.interfaces.values():
            if interface.component_id not in self.components:
                raise KeyError(
                    f"{interface.id}: unknown component {interface.component_id!r}"
                )
            if interface.frame_id is not None:
                frame = self.frames.get(interface.frame_id)
                if frame is None:
                    raise KeyError(f"{interface.id}: unknown frame {interface.frame_id!r}")
                if frame.component_id != interface.component_id:
                    raise ValueError(f"{interface.id}: frame belongs to another component")
        for joint in self.joints.values():
            if joint.parent_component not in self.components:
                raise KeyError(f"{joint.id}: unknown parent component")
            if joint.child_component not in self.components:
                raise KeyError(f"{joint.id}: unknown child component")
            self._validate_joint_interface(joint, joint.parent_interface, True)
            self._validate_joint_interface(joint, joint.child_interface, False)

    def _validate_joint_interface(
        self, joint: JointDefinition, interface_id: str | None, parent: bool
    ) -> None:
        if interface_id is None:
            return
        interface = self.interfaces.get(interface_id)
        if interface is None:
            raise KeyError(f"{joint.id}: unknown interface {interface_id!r}")
        expected = joint.parent_component if parent else joint.child_component
        if interface.component_id != expected:
            raise ValueError(f"{joint.id}: interface {interface_id!r} belongs to another component")

    @property
    def dependency_state(self) -> DependencyState:
        return DependencyState(
            revision=self._revision,
            dirty_components=tuple(sorted(self._dirty)),
            joint_positions=dict(sorted(self._positions.items())),
        )

    @property
    def joint_positions(self) -> Mapping[str, float]:
        return dict(sorted(self._positions.items()))

    def interface_pose(self, interface_id: str) -> Pose:
        interface = self.interfaces[interface_id]
        if interface.frame_id is None:
            return interface.pose
        return self.frames[interface.frame_id].pose.compose(interface.pose)

    def set_joint_position(self, joint_id: str, value: float) -> DependencyState:
        joint = self.joints[joint_id]
        if not joint.enabled:
            raise ValueError(f"{joint_id}: joint is disabled")
        joint.limits.require(value, joint_id)
        self._positions[joint_id] = value
        self._revision += 1
        self._dirty.update(self._descendants(joint.child_component))
        self.last_result = None
        return self.dependency_state

    def _descendants(self, component_id: str) -> set[str]:
        descendants = {component_id}
        changed = True
        while changed:
            changed = False
            for joint in self.joints.values():
                if (
                    joint.enabled
                    and joint.parent_component in descendants
                    and joint.child_component not in descendants
                ):
                    descendants.add(joint.child_component)
                    changed = True
        return descendants

    def _motion(self, joint: JointDefinition, position: float, *, as_built: bool) -> Pose:
        if joint.kind is JointKind.RIGID:
            return IDENTITY
        origin = joint.initial_position if as_built else joint.reference_position
        delta = position - origin
        if joint.kind is JointKind.REVOLUTE:
            return Pose(q=quat_from_axis_angle(joint.axis, delta))
        return Pose(t=tuple(value * delta for value in joint.axis))  # type: ignore[arg-type]

    def _joint_relation(self, joint: JointDefinition, position: float) -> Pose:
        parent_interface = (
            self.interface_pose(joint.parent_interface)
            if joint.parent_interface is not None
            else IDENTITY
        )
        motion = self._motion(joint, position, as_built=joint.as_built)
        if joint.as_built:
            rest = self._as_built_relations[joint.id]
            return parent_interface.compose(motion).compose(parent_interface.inverse()).compose(rest)
        child_interface = (
            self.interface_pose(joint.child_interface)
            if joint.child_interface is not None
            else IDENTITY
        )
        return parent_interface.compose(motion).compose(child_interface.inverse())

    def solve(
        self,
        positions: Mapping[str, float] | None = None,
        *,
        strict: bool = True,
    ) -> KinematicsResult:
        values = dict(self._positions)
        if positions is not None:
            unknown = set(positions) - set(self.joints)
            if unknown:
                raise KeyError(f"unknown joint positions: {sorted(unknown)}")
            values.update(positions)
        enabled = [joint for joint in self.joints.values() if joint.enabled]
        for joint in enabled:
            joint.limits.require(values[joint.id], joint.id)

        child_ids = {joint.child_component for joint in enabled}
        root_ids = sorted(set(self.components) - child_ids)
        if not root_ids and self.components:
            root_ids = [min(self.components)]
        poses: dict[str, Pose] = {
            component_id: self.components[component_id].initial_pose for component_id in root_ids
        }
        inconsistencies: list[LoopInconsistency] = []
        closure_checks: list[LoopInconsistency] = []
        unresolved = sorted(enabled, key=lambda item: item.id)
        while unresolved:
            progress = False
            for joint in unresolved[:]:
                relation = self._joint_relation(joint, values[joint.id])
                parent_pose = poses.get(joint.parent_component)
                child_pose = poses.get(joint.child_component)
                if parent_pose is None and child_pose is None:
                    continue
                if parent_pose is None:
                    poses[joint.parent_component] = child_pose.compose(relation.inverse())
                elif child_pose is None:
                    poses[joint.child_component] = parent_pose.compose(relation)
                else:
                    expected = parent_pose.compose(relation)
                    error_vector = tuple(
                        actual - target for actual, target in zip(child_pose.t, expected.t)
                    )
                    check = LoopInconsistency(
                        joint_id=joint.id,
                        component_id=joint.child_component,
                        translation_error_mm=math.sqrt(
                            sum(value * value for value in error_vector)
                        ),
                        rotation_error_deg=_rotation_error_deg(child_pose, expected),
                        existing_pose=child_pose,
                        expected_pose=expected,
                    )
                    closure_checks.append(check)
                    if not child_pose.almost_equal(
                        expected,
                        tol_pos=self.position_tolerance_mm,
                        tol_rot=math.sin(math.radians(self.rotation_tolerance_deg) / 4.0),
                    ):
                        inconsistencies.append(check)
                unresolved.remove(joint)
                progress = True
            if not progress:
                seed = min(
                    {joint.parent_component for joint in unresolved}
                    | {joint.child_component for joint in unresolved}
                )
                poses[seed] = self.components[seed].initial_pose

        for component_id, component in self.components.items():
            poses.setdefault(component_id, component.initial_pose)
        ordered_poses = dict(sorted(poses.items()))
        result = KinematicsResult(
            poses=ordered_poses,
            joint_positions=dict(sorted(values.items())),
            loop_inconsistencies=tuple(inconsistencies),
            loop_closure_checks=tuple(closure_checks),
        )
        self.last_result = result
        if positions is None:
            self._dirty.clear()
        if strict and inconsistencies:
            raise ClosedLoopError(inconsistencies)
        return result

    def forward_kinematics(
        self,
        positions: Mapping[str, float] | None = None,
        *,
        raise_on_inconsistency: bool = True,
    ) -> Mapping[str, Pose]:
        """Return component world poses, raising on an inconsistent loop by default."""

        return self.solve(positions, strict=raise_on_inconsistency).poses

    def degrees_of_freedom(self) -> DOFReport:
        enabled = sorted(
            (joint for joint in self.joints.values() if joint.enabled), key=lambda item: item.id
        )
        by_joint = {joint.id: joint.degrees_of_freedom for joint in enabled}
        loop_edges = self._closed_loop_edges(enabled)
        result = self.solve(dict(self._positions), strict=False)
        if result.loop_inconsistencies:
            return DOFReport(
                total=None,
                by_joint=by_joint,
                fixed_components=(),
                moving_components=(),
                closed_loop_edges=loop_edges,
                status="not_evaluated",
                basis="not_evaluated",
                detail="current joint positions have an inconsistent closed-loop closure",
            )

        rows, column_count, free_components = self._constraint_jacobian(
            enabled, result.poses
        )
        total = column_count - _matrix_rank(rows, column_count)
        motion_candidates = {
            component
            for joint in enabled
            if joint.degrees_of_freedom
            for component in self._descendants(joint.child_component)
        }
        moving = tuple(sorted(motion_candidates & free_components)) if total else ()
        return DOFReport(
            total=total,
            by_joint=by_joint,
            fixed_components=tuple(sorted(set(self.components) - set(moving))),
            moving_components=moving,
            closed_loop_edges=loop_edges,
            detail="first-order rigid-body mobility at the current joint positions",
        )

    def _closed_loop_edges(self, enabled: Sequence[JointDefinition]) -> tuple[str, ...]:
        """Return every non-bridge edge, not an ID-selected spanning-tree remainder."""

        def connected_without(candidate: JointDefinition) -> bool:
            reached = {candidate.parent_component}
            changed = True
            while changed:
                changed = False
                for joint in enabled:
                    if joint is candidate:
                        continue
                    if joint.parent_component in reached and joint.child_component not in reached:
                        reached.add(joint.child_component)
                        changed = True
                    if joint.child_component in reached and joint.parent_component not in reached:
                        reached.add(joint.parent_component)
                        changed = True
            return candidate.child_component in reached

        return tuple(joint.id for joint in enabled if connected_without(joint))

    def _constraint_jacobian(
        self,
        enabled: Sequence[JointDefinition],
        poses: Mapping[str, Pose],
    ) -> tuple[list[list[float]], int, set[str]]:
        """Build joint velocity constraints with one grounded body per component."""

        adjacency: dict[str, set[str]] = {component_id: set() for component_id in self.components}
        for joint in enabled:
            adjacency[joint.parent_component].add(joint.child_component)
            adjacency[joint.child_component].add(joint.parent_component)

        free_components: set[str] = set()
        remaining = set(self.components)
        while remaining:
            anchor = min(remaining)
            connected = {anchor}
            pending = [anchor]
            while pending:
                component = pending.pop()
                for neighbor in sorted(adjacency[component]):
                    if neighbor not in connected:
                        connected.add(neighbor)
                        pending.append(neighbor)
            free_components.update(connected - {anchor})
            remaining -= connected

        offsets = {
            component_id: index * 6
            for index, component_id in enumerate(sorted(free_components))
        }
        column_count = len(offsets) * 6
        rows: list[list[float]] = []

        def add_coefficients(
            row: list[float],
            component_id: str,
            linear: tuple[float, float, float],
            angular: tuple[float, float, float],
            sign: float,
        ) -> None:
            offset = offsets.get(component_id)
            if offset is None:
                return
            for index, value in enumerate((*linear, *angular)):
                row[offset + index] += sign * value

        def add_linear_constraint(
            joint: JointDefinition,
            point: tuple[float, float, float],
            direction: tuple[float, float, float],
        ) -> None:
            row = [0.0] * column_count
            for component_id, sign in (
                (joint.parent_component, -1.0),
                (joint.child_component, 1.0),
            ):
                arm = tuple(
                    coordinate - origin
                    for coordinate, origin in zip(point, poses[component_id].t)
                )
                add_coefficients(
                    row,
                    component_id,
                    direction,
                    _cross(arm, direction),
                    sign,
                )
            rows.append(row)

        def add_angular_constraint(
            joint: JointDefinition, direction: tuple[float, float, float]
        ) -> None:
            row = [0.0] * column_count
            add_coefficients(row, joint.parent_component, (0.0, 0.0, 0.0), direction, -1.0)
            add_coefficients(row, joint.child_component, (0.0, 0.0, 0.0), direction, 1.0)
            rows.append(row)

        cartesian = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        for joint in enabled:
            parent_interface = (
                self.interface_pose(joint.parent_interface)
                if joint.parent_interface is not None
                else IDENTITY
            )
            joint_frame = poses[joint.parent_component].compose(parent_interface)
            axis = _axis_unit(joint_frame.rotate(joint.axis))
            perpendicular = _perpendicular_basis(axis)
            linear_directions = perpendicular if joint.kind is JointKind.PRISMATIC else cartesian
            angular_directions = perpendicular if joint.kind is JointKind.REVOLUTE else cartesian
            for direction in linear_directions:
                add_linear_constraint(joint, joint_frame.t, direction)
            for direction in angular_directions:
                add_angular_constraint(joint, direction)
        return rows, column_count, free_components

    def drive_joint(
        self,
        joint_id: str,
        start: float,
        end: float,
        *,
        steps: int = 21,
        duration_s: float = 1.0,
    ) -> DriveResult:
        """Sample inclusive animation poses without mutating assembly state."""

        if steps < 2:
            raise ValueError("drive requires at least two samples")
        if duration_s < 0.0 or not math.isfinite(duration_s):
            raise ValueError("drive duration must be finite and non-negative")
        joint = self.joints[joint_id]
        joint.limits.require(start, joint_id)
        joint.limits.require(end, joint_id)
        base_positions = dict(self._positions)
        samples: list[DriveSample] = []
        for index in range(steps):
            fraction = index / (steps - 1)
            parameter = start + (end - start) * fraction
            positions = {**base_positions, joint_id: parameter}
            result = self.solve(positions, strict=True)
            samples.append(
                DriveSample(
                    index=index,
                    time_s=duration_s * fraction,
                    parameter=parameter,
                    joint_positions=result.joint_positions,
                    poses=result.poses,
                )
            )
        return DriveResult(joint_id=joint_id, samples=tuple(samples), duration_s=duration_s)


# Short aliases keep call sites readable while the explicit names remain clear in schemas.
KinematicComponent = ComponentDefinition
InterfaceDefinition = JointInterface
Joint = JointDefinition
KinematicAssembly = AssemblyKinematics
AsBuiltJointDefinition = JointDefinition


__all__ = [
    "AsBuiltJointDefinition",
    "AssemblyKinematics",
    "ClosedLoopError",
    "ComponentDefinition",
    "DOFReport",
    "DependencyState",
    "DriveResult",
    "DriveSample",
    "InterfaceDefinition",
    "Joint",
    "JointDefinition",
    "JointInterface",
    "JointKind",
    "JointLimits",
    "KinematicAssembly",
    "KinematicComponent",
    "KinematicsResult",
    "LocalFrame",
    "LoopInconsistency",
    "interpolate_pose",
]
