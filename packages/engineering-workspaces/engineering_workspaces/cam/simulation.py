"""Bounded deterministic voxel replay for neutral CAM plans."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator

from .models import (
    MAX_VOXELS,
    Bounds3D,
    CamValidationError,
    CamWorkspace,
    CuttingTool,
    Motion,
    SimulationIssue,
    SimulationReport,
    ToolpathPlan,
    Vec3,
    digest_data,
)

Checkpoint = Callable[[], None]
MAX_ISSUES = 256
ALGORITHM_VERSION = "bounded-voxel-replay-v1"


def _noop() -> None:
    return None


def _distance(left: Vec3, right: Vec3) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right, strict=True)))


def _arc_delta(motion: Motion) -> float:
    assert motion.center_mm is not None
    start = math.atan2(
        motion.start_mm[1] - motion.center_mm[1],
        motion.start_mm[0] - motion.center_mm[0],
    )
    end = math.atan2(
        motion.end_mm[1] - motion.center_mm[1],
        motion.end_mm[0] - motion.center_mm[0],
    )
    if motion.clockwise:
        delta = end - start
        while delta >= 0.0:
            delta -= 2.0 * math.pi
    else:
        delta = end - start
        while delta <= 0.0:
            delta += 2.0 * math.pi
    complete = max(1, math.ceil(motion.turns))
    if complete > 1:
        delta += (-1.0 if motion.clockwise else 1.0) * 2.0 * math.pi * (complete - 1)
    if motion.start_mm[:2] == motion.end_mm[:2]:
        delta = (-1.0 if motion.clockwise else 1.0) * 2.0 * math.pi * motion.turns
    return delta


def motion_length(motion: Motion) -> float:
    if motion.center_mm is None:
        return _distance(motion.start_mm, motion.end_mm)
    radius = math.hypot(
        motion.start_mm[0] - motion.center_mm[0],
        motion.start_mm[1] - motion.center_mm[1],
    )
    planar = abs(_arc_delta(motion)) * radius
    return math.hypot(planar, motion.end_mm[2] - motion.start_mm[2])


def _samples(motion: Motion, spacing: float) -> Iterator[Vec3]:
    length = motion_length(motion)
    count = max(1, math.ceil(length / spacing))
    if count > 1_000_000:
        raise CamValidationError("one motion exceeds the replay sampling bound")
    if motion.center_mm is None:
        for index in range(count + 1):
            fraction = index / count
            yield tuple(
                start + (end - start) * fraction
                for start, end in zip(motion.start_mm, motion.end_mm, strict=True)
            )  # type: ignore[misc]
        return
    center = motion.center_mm
    start_angle = math.atan2(motion.start_mm[1] - center[1], motion.start_mm[0] - center[0])
    delta = _arc_delta(motion)
    radius_start = math.hypot(motion.start_mm[0] - center[0], motion.start_mm[1] - center[1])
    radius_end = math.hypot(motion.end_mm[0] - center[0], motion.end_mm[1] - center[1])
    for index in range(count + 1):
        fraction = index / count
        angle = start_angle + delta * fraction
        radius = radius_start + (radius_end - radius_start) * fraction
        yield (
            center[0] + math.cos(angle) * radius,
            center[1] + math.sin(angle) * radius,
            motion.start_mm[2] + (motion.end_mm[2] - motion.start_mm[2]) * fraction,
        )


def _quat_rotate(quaternion: tuple[float, float, float, float], point: Vec3) -> Vec3:
    w, x, y, z = quaternion
    px, py, pz = point
    # Unit-quaternion rotation without constructing temporary quaternion objects.
    tx = 2.0 * (y * pz - z * py)
    ty = 2.0 * (z * px - x * pz)
    tz = 2.0 * (x * py - y * px)
    return (
        px + w * tx + (y * tz - z * ty),
        py + w * ty + (z * tx - x * tz),
        pz + w * tz + (x * ty - y * tx),
    )


def _machine_point(workspace: CamWorkspace, point: Vec3) -> Vec3:
    rotated = _quat_rotate(workspace.wcs.rotation_quat_wxyz, point)
    return tuple(
        value + offset for value, offset in zip(rotated, workspace.wcs.translation_mm, strict=True)
    )  # type: ignore[return-value]


def _circle_box_intersects(x: float, y: float, radius: float, bounds: Bounds3D) -> bool:
    nearest_x = max(bounds.minimum_mm[0], min(x, bounds.maximum_mm[0]))
    nearest_y = max(bounds.minimum_mm[1], min(y, bounds.maximum_mm[1]))
    return (x - nearest_x) ** 2 + (y - nearest_y) ** 2 <= radius * radius


def _cylinder_box_intersects(
    point: Vec3, radius: float, low_offset: float, high_offset: float, bounds: Bounds3D
) -> bool:
    low_z = point[2] + low_offset
    high_z = point[2] + high_offset
    return (
        high_z >= bounds.minimum_mm[2]
        and low_z <= bounds.maximum_mm[2]
        and _circle_box_intersects(point[0], point[1], radius, bounds)
    )


def _point_in_boxes(point: Vec3, boxes: Iterable[Bounds3D]) -> bool:
    return any(box.contains(point) for box in boxes)


@dataclass(slots=True)
class _Grid:
    bounds: Bounds3D
    resolution: float
    dimensions: tuple[int, int, int]
    occupied: bytearray

    @classmethod
    def create(cls, bounds: Bounds3D, resolution: float) -> "_Grid":
        dimensions = tuple(max(1, math.ceil(item / resolution)) for item in bounds.dimensions_mm)
        count = math.prod(dimensions)
        if count > MAX_VOXELS:
            raise CamValidationError(
                f"simulation grid requires {count} voxels, above the {MAX_VOXELS} bound"
            )
        return cls(bounds, resolution, dimensions, bytearray(b"\x01") * count)

    def index(self, x: int, y: int, z: int) -> int:
        nx, ny, _ = self.dimensions
        return x + nx * (y + ny * z)

    def center(self, x: int, y: int, z: int) -> Vec3:
        low = self.bounds.minimum_mm
        return (
            low[0] + (x + 0.5) * self.resolution,
            low[1] + (y + 0.5) * self.resolution,
            low[2] + (z + 0.5) * self.resolution,
        )

    def _range(self, low: float, high: float, axis: int) -> range:
        base = self.bounds.minimum_mm[axis]
        size = self.dimensions[axis]
        first = max(0, math.floor((low - base) / self.resolution))
        last = min(size - 1, math.floor((high - base) / self.resolution))
        return range(first, last + 1) if first <= last else range(0)

    def remove_cylinder(self, point: Vec3, tool: CuttingTool) -> int:
        removed = 0
        # A voxel is removed whenever its closed cell can intersect the cutter.
        # Expanding by half the XY cell diagonal is conservative and keeps tools
        # smaller than the declared resolution visible in the evidence model.
        radius = tool.radius_mm + self.resolution / math.sqrt(2.0)
        for z_index in self._range(
            point[2] - self.resolution / 2.0,
            point[2] + tool.flute_length_mm + self.resolution / 2.0,
            2,
        ):
            for y_index in self._range(point[1] - radius, point[1] + radius, 1):
                for x_index in self._range(point[0] - radius, point[0] + radius, 0):
                    x, y, z = self.center(x_index, y_index, z_index)
                    if (x - point[0]) ** 2 + (y - point[1]) ** 2 > radius * radius:
                        continue
                    index = self.index(x_index, y_index, z_index)
                    if self.occupied[index]:
                        self.occupied[index] = 0
                        removed += 1
        return removed


class _Issues:
    def __init__(self) -> None:
        self.items: list[SimulationIssue] = []
        self.keys: set[tuple[str, int | None, str | None]] = set()
        self.truncated = False

    def add(
        self,
        code: str,
        severity: str,
        message: str,
        *,
        motion: Motion | None = None,
        entity_id: str | None = None,
        position: Vec3 | None = None,
    ) -> None:
        key = (code, None if motion is None else motion.sequence, entity_id)
        if key in self.keys:
            return
        if len(self.items) >= MAX_ISSUES:
            self.truncated = True
            return
        self.keys.add(key)
        self.items.append(
            SimulationIssue(
                code=code,
                severity=severity,  # type: ignore[arg-type]
                message=message,
                motion_sequence=None if motion is None else motion.sequence,
                entity_id=entity_id,
                position_mm=position,
            )
        )

    def finalize(self) -> None:
        if not self.truncated:
            return
        marker = SimulationIssue(
            code="issue_limit_reached",
            severity="unknown",
            message="Simulation issue reporting reached its deterministic bound.",
        )
        if len(self.items) >= MAX_ISSUES:
            self.items[-1] = marker
        else:
            self.items.append(marker)


def _check_envelope(
    workspace: CamWorkspace,
    tool: CuttingTool,
    point: Vec3,
    motion: Motion,
    issues: _Issues,
) -> None:
    machine = _machine_point(workspace, point)
    envelope = workspace.machine.axis_limits_mm
    radial = max(
        (tool.radius_mm, tool.shank_diameter_mm / 2.0),
        default=tool.radius_mm,
    )
    radial = max(radial, *(section.diameter_mm / 2.0 for section in tool.holder_sections))
    low = (machine[0] - radial, machine[1] - radial, machine[2])
    high = (machine[0] + radial, machine[1] + radial, machine[2] + tool.overall_length_mm)
    if any(
        value < bound
        for value, bound in zip(low, envelope.minimum_mm, strict=True)
    ) or any(value > bound for value, bound in zip(high, envelope.maximum_mm, strict=True)):
        issues.add(
            "machine_envelope_exceeded",
            "hard",
            "Swept tool assembly exceeds the declared machine-axis envelope.",
            motion=motion,
            entity_id=workspace.machine.id,
            position=point,
        )


def _check_collisions(
    workspace: CamWorkspace,
    tool: CuttingTool,
    point: Vec3,
    motion: Motion,
    issues: _Issues,
) -> None:
    for fixture in workspace.fixtures:
        if _cylinder_box_intersects(point, tool.radius_mm, 0.0, tool.flute_length_mm, fixture.bounds_wcs_mm):
            issues.add(
                "cutter_fixture_collision",
                "hard",
                "Swept cutting envelope intersects a declared fixture.",
                motion=motion,
                entity_id=fixture.id,
                position=point,
            )
        for section in tool.holder_sections:
            if _cylinder_box_intersects(
                point,
                section.diameter_mm / 2.0,
                section.offset_from_tip_mm,
                section.offset_from_tip_mm + section.length_mm,
                fixture.bounds_wcs_mm,
            ):
                issues.add(
                    "holder_fixture_collision",
                    "hard",
                    "Swept holder envelope intersects a declared fixture.",
                    motion=motion,
                    entity_id=fixture.id,
                    position=point,
                )
    stock = workspace.stock.bounds_wcs_mm
    for section in tool.holder_sections:
        if _cylinder_box_intersects(
            point,
            section.diameter_mm / 2.0,
            section.offset_from_tip_mm,
            section.offset_from_tip_mm + section.length_mm,
            stock,
        ):
            issues.add(
                "holder_stock_collision",
                "hard",
                "Swept holder envelope intersects the declared stock envelope.",
                motion=motion,
                entity_id=workspace.stock.id,
                position=point,
            )


def _target_mask(grid: _Grid, workspace: CamWorkspace, checkpoint: Checkpoint) -> bytearray | None:
    if workspace.target is None:
        return None
    target = bytearray(len(grid.occupied))
    for z in range(grid.dimensions[2]):
        if z % 16 == 0:
            checkpoint()
        for y in range(grid.dimensions[1]):
            for x in range(grid.dimensions[0]):
                point = grid.center(x, y, z)
                occupied = _point_in_boxes(point, workspace.target.occupied_boxes_wcs_mm)
                void = _point_in_boxes(point, workspace.target.void_boxes_wcs_mm)
                target[grid.index(x, y, z)] = int(occupied and not void)
    return target


def simulate_plan(
    workspace: CamWorkspace,
    plan: ToolpathPlan,
    *,
    resolution_mm: float | None = None,
    checkpoint: Checkpoint | None = None,
) -> SimulationReport:
    """Replay TPIR into a bounded stock grid and return evidence, never approval."""

    check = checkpoint or _noop
    check()
    if (
        plan.workspace_id != workspace.id
        or plan.workspace_digest != workspace.digest
        or plan.generation != workspace.generation
    ):
        raise CamValidationError("simulation plan is stale or belongs to another workspace")
    resolution = (
        workspace.tolerances.simulation_resolution_mm
        if resolution_mm is None
        else float(resolution_mm)
    )
    if not math.isfinite(resolution) or resolution <= 0.0:
        raise CamValidationError("simulation resolution must be finite and positive")
    grid = _Grid.create(workspace.stock.bounds_wcs_mm, resolution)
    target = _target_mask(grid, workspace, check)
    issues = _Issues()
    if target is None:
        issues.add(
            "target_unavailable",
            "unknown",
            "Remaining-stock and gouge evaluation were not evaluated because no target was supplied.",
        )
    removed = 0
    rapid_path = 0.0
    feed_path = 0.0
    plunge_path = 0.0
    time_minutes = 0.0
    sample_spacing = resolution / 2.0
    for motion_index, motion in enumerate(plan.motions):
        if motion_index % 16 == 0:
            check()
        length = motion_length(motion)
        if motion.kind == "rapid":
            rapid_path += length
            time_minutes += length / workspace.machine.rapid_mm_min
            if (
                math.dist(motion.start_mm[:2], motion.end_mm[:2]) > workspace.tolerances.path_tolerance_mm
                and min(motion.start_mm[2], motion.end_mm[2])
                < workspace.heights.retract_z_mm - workspace.tolerances.path_tolerance_mm
            ):
                issues.add(
                    "unsafe_retract",
                    "hard",
                    "A traversing rapid occurs below the declared retract height.",
                    motion=motion,
                )
        elif motion.kind == "plunge":
            plunge_path += length
            assert motion.feed_mm_min is not None
            time_minutes += length / motion.feed_mm_min
        else:
            feed_path += length
            assert motion.feed_mm_min is not None
            time_minutes += length / motion.feed_mm_min
        tool = workspace.tool(motion.tool_id)
        for sample_index, point in enumerate(_samples(motion, sample_spacing)):
            if sample_index and sample_index % 4_096 == 0:
                check()
            _check_envelope(workspace, tool, point, motion, issues)
            _check_collisions(workspace, tool, point, motion, issues)
            if motion.kind == "rapid" and _cylinder_box_intersects(
                point,
                tool.radius_mm,
                0.0,
                tool.flute_length_mm,
                workspace.stock.bounds_wcs_mm,
            ):
                issues.add(
                    "rapid_stock_collision",
                    "hard",
                    "A rapid cutting envelope intersects declared stock.",
                    motion=motion,
                    entity_id=workspace.stock.id,
                    position=point,
                )
            if motion.kind != "rapid":
                removed += grid.remove_cylinder(point, tool)
    check()
    remaining: int | None = None
    gouged: int | None = None
    if target is not None:
        remaining = sum(1 for stock, intended in zip(grid.occupied, target, strict=True) if stock and not intended)
        gouged = sum(1 for stock, intended in zip(grid.occupied, target, strict=True) if not stock and intended)
        if gouged:
            issues.add(
                "target_gouge",
                "hard",
                "Replay removed voxels declared occupied by the supplied target.",
                entity_id=workspace.target.id if workspace.target else None,
            )
        if remaining:
            issues.add(
                "remaining_stock",
                "warning",
                "Replay left stock voxels outside the supplied target.",
                entity_id=workspace.target.id if workspace.target else None,
            )
    issues.finalize()
    replay_digest = digest_data(
        {
            "algorithm": ALGORITHM_VERSION,
            "workspace_digest": workspace.digest,
            "plan_sha256": plan.sha256,
            "resolution_mm": resolution,
            "grid_dimensions": grid.dimensions,
            "final_stock_sha256": digest_data(list(grid.occupied)),
        }
    )
    voxel_volume = resolution**3
    report = SimulationReport(
        schema_version=1,
        workspace_id=workspace.id,
        workspace_digest=workspace.digest,
        plan_sha256=plan.sha256,
        generation=workspace.generation,
        resolution_mm=resolution,
        grid_dimensions=grid.dimensions,
        initial_stock_voxels=len(grid.occupied),
        removed_voxels=removed,
        remaining_stock_voxels=remaining,
        gouged_target_voxels=gouged,
        volume_error_bound_mm3=removed * voxel_volume,
        rapid_path_mm=rapid_path,
        feed_path_mm=feed_path,
        plunge_path_mm=plunge_path,
        estimated_motion_time_s=time_minutes * 60.0,
        assumptions=(
            "Stock and targets are voxelized from caller-supplied axis-aligned boxes.",
            "Cutters are conservatively replayed as flat cylinders over their declared flute length.",
            "Holder, fixture, retract, envelope, and stock checks use declared nominal geometry only.",
            "Motion time excludes acceleration, tool changes, dwell, spindle ramp, and operator time.",
        ),
        issues=tuple(issues.items),
        replay_digest=replay_digest,
    )
    check()
    return report
