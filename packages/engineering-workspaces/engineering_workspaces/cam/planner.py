"""Deterministic, kernel-free 2.5D toolpath planning.

The planner accepts only hash-bound, already measured regions.  It never guesses
feeds, speeds, tools, work offsets, or stock.  Geometry that this bounded planner
cannot compensate exactly is rejected instead of being silently approximated.
"""

from __future__ import annotations

import math
from dataclasses import asdict
from typing import Callable, Iterable

from .models import (
    MAX_MOTIONS,
    Adaptive2DOperation,
    BoreOperation,
    CamValidationError,
    CamWorkspace,
    ContourOperation,
    DrillOperation,
    FaceOperation,
    MachiningRegion,
    Motion,
    Operation,
    OperationRecord,
    Pocket2DOperation,
    ToolpathPlan,
    Vec2,
    Vec3,
    digest_data,
)

Checkpoint = Callable[[], None]


def _noop() -> None:
    return None


def _depths(top: float, bottom: float, stepdown: float) -> tuple[float, ...]:
    count = max(1, math.ceil((top - bottom) / stepdown))
    return tuple(max(bottom, top - stepdown * index) for index in range(1, count + 1))


def _cross(left: Vec3, right: Vec3) -> Vec3:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _uv_xy(region: MachiningRegion, point: Vec2) -> Vec2:
    """Map a region UV point to WCS XY for a +Z 2.5D machining plane."""

    nx, ny, nz = region.plane_normal
    if abs(nx) > 1e-9 or abs(ny) > 1e-9 or nz < 1.0 - 1e-9:
        raise CamValidationError("bounded 2.5D planning requires a +Z machining plane")
    y_axis = _cross(region.plane_normal, region.x_axis)
    origin = region.plane_origin_mm
    return (
        origin[0] + point[0] * region.x_axis[0] + point[1] * y_axis[0],
        origin[1] + point[0] * region.x_axis[1] + point[1] * y_axis[1],
    )


def _rectangle_loop(loop: tuple[Vec2, ...]) -> tuple[float, float, float, float]:
    """Return a loop's bounds only when it is exactly an axis-aligned rectangle."""

    if len(loop) == 5 and loop[0] == loop[-1]:
        loop = loop[:-1]
    if len(loop) != 4:
        raise CamValidationError("this strategy requires rectangular UV loops")
    xs = [point[0] for point in loop]
    ys = [point[1] for point in loop]
    low_x, low_y, high_x, high_y = min(xs), min(ys), max(xs), max(ys)
    corners = {(low_x, low_y), (low_x, high_y), (high_x, low_y), (high_x, high_y)}
    if set(loop) != corners:
        raise CamValidationError("this strategy requires an axis-aligned rectangular UV loop")
    return low_x, low_y, high_x, high_y


def _rectangle(
    region: MachiningRegion, *, allow_islands: bool = False
) -> tuple[float, float, float, float]:
    if region.island_loops_uv_mm and not allow_islands:
        raise CamValidationError("this strategy requires one island-free rectangular region")
    return _rectangle_loop(region.outer_loop_uv_mm)


def _point_in_loop(point: Vec2, loop: tuple[Vec2, ...]) -> bool:
    x, y = point
    inside = False
    previous = loop[-1]
    for current in loop:
        x1, y1 = previous
        x2, y2 = current
        if (y1 > y) != (y2 > y):
            cross_x = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < cross_x:
                inside = not inside
        previous = current
    return inside


def _distance_to_segment(point: Vec2, left: Vec2, right: Vec2) -> float:
    px, py = point
    ax, ay = left
    bx, by = right
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-24:
        return math.hypot(px - ax, py - ay)
    parameter = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + parameter * dx), py - (ay + parameter * dy))


def _inside_with_clearance(region: MachiningRegion, point: Vec2, clearance: float) -> bool:
    if not _point_in_loop(point, region.outer_loop_uv_mm):
        return False
    if any(_point_in_loop(point, island) for island in region.island_loops_uv_mm):
        return False
    loops = (region.outer_loop_uv_mm, *region.island_loops_uv_mm)
    distance = min(
        _distance_to_segment(point, left, right)
        for loop in loops
        for left, right in zip(loop, (*loop[1:], loop[0]), strict=True)
    )
    return distance + 1e-9 >= clearance


def _scan_segments(
    region: MachiningRegion,
    *,
    clearance: float,
    spacing: float,
    tolerance: float,
    checkpoint: Checkpoint,
) -> tuple[tuple[Vec2, Vec2], ...]:
    """Conservatively rasterize a polygon into bounded horizontal segments."""

    low_x, low_y, high_x, high_y = region.bounds_uv_mm
    usable_x = high_x - low_x - 2.0 * clearance
    usable_y = high_y - low_y - 2.0 * clearance
    if usable_x <= tolerance or usable_y <= -tolerance:
        raise CamValidationError("tool does not fit within the selected region")
    sample = min(spacing / 4.0, max(tolerance, spacing / 16.0))
    x_count = math.ceil(usable_x / sample) + 1
    y_count = max(1, math.ceil(max(usable_y, 0.0) / spacing)) + 1
    if x_count * y_count > 200_000:
        raise CamValidationError("requested raster exceeds the deterministic planning bound")
    segments: list[tuple[Vec2, Vec2]] = []
    for row in range(y_count):
        if row % 32 == 0:
            checkpoint()
        y = min(high_y - clearance, low_y + clearance + row * spacing)
        run_start: float | None = None
        previous_x = low_x + clearance
        for column in range(x_count):
            x = min(high_x - clearance, low_x + clearance + column * sample)
            valid = _inside_with_clearance(region, (x, y), clearance)
            if valid and run_start is None:
                run_start = x
            if run_start is not None and (not valid or column == x_count - 1):
                end = previous_x if not valid else x
                if end - run_start > tolerance:
                    segments.append(((run_start, y), (end, y)))
                run_start = None
            previous_x = x
    if not segments:
        raise CamValidationError("no valid tool-center path exists in the selected region")
    return tuple(segments)


class _Builder:
    def __init__(self, workspace: CamWorkspace, operation: Operation, start_sequence: int) -> None:
        self.workspace = workspace
        self.operation = operation
        self.sequence = start_sequence
        self.current: Vec3 | None = None
        self.motions: list[Motion] = []

    def _append(
        self,
        kind: str,
        end: Vec3,
        *,
        feed: float | None = None,
        center: Vec3 | None = None,
        clockwise: bool | None = None,
        turns: float = 0.0,
        phase: str = "rough",
    ) -> None:
        if self.current is None:
            self.current = (end[0], end[1], self.workspace.heights.safe_z_mm)
        if self.sequence >= MAX_MOTIONS:
            raise CamValidationError("planned motions exceed the CAM bound")
        motion = Motion(
            sequence=self.sequence,
            kind=kind,  # type: ignore[arg-type]
            operation_id=self.operation.operation_id,
            tool_id=self.operation.tool_id,
            start_mm=self.current,
            end_mm=end,
            feed_mm_min=feed,
            center_mm=center,
            clockwise=clockwise,
            turns=turns,
            phase=phase,
        )
        self.motions.append(motion)
        self.current = end
        self.sequence += 1

    def rapid(self, end: Vec3) -> None:
        self._append("rapid", end)

    def feed(self, end: Vec3, *, plunge: bool = False, phase: str = "rough") -> None:
        rate = (
            self.operation.parameters.plunge_feed_mm_min
            if plunge
            else self.operation.parameters.cutting_feed_mm_min
        )
        self._append("plunge" if plunge else "feed", end, feed=rate, phase=phase)

    def helix(self, end: Vec3, center: Vec3, *, turns: float, phase: str = "rough") -> None:
        count = round(turns)
        if count < 1 or abs(turns - count) > 1e-9:
            raise CamValidationError("bounded helical entries require a whole number of turns")
        assert self.current is not None
        start_z = self.current[2]
        for index in range(1, count + 1):
            segment_end = (
                end[0],
                end[1],
                start_z + (end[2] - start_z) * index / count,
            )
            segment_center = (center[0], center[1], segment_end[2])
            self._append(
                "helix",
                segment_end,
                feed=self.operation.parameters.plunge_feed_mm_min,
                center=segment_center,
                clockwise=True,
                turns=1.0,
                phase=phase,
            )

    def arc(self, end: Vec3, center: Vec3, *, phase: str = "rough") -> None:
        self._append(
            "arc",
            end,
            feed=self.operation.parameters.cutting_feed_mm_min,
            center=center,
            clockwise=True,
            turns=1.0,
            phase=phase,
        )

    def approach(self, point: Vec2, z: float, *, ramp_from: Vec2 | None = None) -> None:
        safe = self.workspace.heights.safe_z_mm
        retract = self.workspace.heights.retract_z_mm
        if self.current is not None and self.current[2] < retract:
            self.rapid((self.current[0], self.current[1], retract))
        self.rapid((point[0], point[1], safe))
        self.rapid((point[0], point[1], retract))
        if ramp_from is None:
            self.feed((point[0], point[1], z), plunge=True)
        else:
            self.feed((ramp_from[0], ramp_from[1], z), plunge=True)

    def retract(self) -> None:
        if self.current is not None and self.current[2] < self.workspace.heights.retract_z_mm:
            self.rapid((self.current[0], self.current[1], self.workspace.heights.retract_z_mm))


def _validate_common(workspace: CamWorkspace, operation: Operation, prior: ToolpathPlan | None) -> None:
    tool = workspace.tool(operation.tool_id)
    region = workspace.region(operation.region_id)
    if operation.kind not in tool.supported_operations:
        raise CamValidationError("selected tool does not declare support for this operation")
    if operation.parameters.spindle_rpm < workspace.machine.spindle_rpm_min or (
        operation.parameters.spindle_rpm > workspace.machine.spindle_rpm_max
    ):
        raise CamValidationError("operation spindle speed is outside machine limits")
    if max(
        operation.parameters.cutting_feed_mm_min,
        operation.parameters.plunge_feed_mm_min,
    ) > workspace.machine.max_feed_mm_min:
        raise CamValidationError("operation feed is outside machine limits")
    if operation.parameters.coolant not in workspace.machine.coolant_modes:
        raise CamValidationError("operation coolant mode is not supported by the machine")
    if operation.top_z_mm > workspace.heights.stock_top_z_mm + workspace.tolerances.path_tolerance_mm:
        raise CamValidationError("operation top is above the declared stock top")
    if operation.bottom_z_mm < workspace.stock.bounds_wcs_mm.minimum_mm[2]:
        raise CamValidationError("operation bottom is below the declared stock")
    if operation.top_z_mm - operation.bottom_z_mm > tool.flute_length_mm:
        raise CamValidationError("operation depth exceeds declared tool flute length")
    if region.source_sha256 != workspace.source_geometry.sha256:
        raise CamValidationError("region is not bound to the workspace source geometry")
    if prior is not None:
        if (
            prior.workspace_id != workspace.id
            or prior.workspace_digest != workspace.digest
            or prior.generation != workspace.generation
        ):
            raise CamValidationError("prior plan is stale or belongs to another workspace")
        if operation.operation_id in {item.id for item in prior.operations}:
            raise CamValidationError("operation id already exists in the prior plan")
    if isinstance(operation, Adaptive2DOperation):
        existing = set() if prior is None else {item.id for item in prior.operations}
        if not set(operation.rest_from_operation_ids).issubset(existing):
            raise CamValidationError("adaptive rest machining references an unavailable prior operation")


def _raster_operation(
    builder: _Builder,
    region: MachiningRegion,
    *,
    depths: Iterable[float],
    spacing: float,
    clearance: float,
    alternating: bool,
    checkpoint: Checkpoint,
    phase: str = "rough",
) -> None:
    segments = _scan_segments(
        region,
        clearance=clearance,
        spacing=spacing,
        tolerance=builder.workspace.tolerances.path_tolerance_mm,
        checkpoint=checkpoint,
    )
    for depth_index, depth in enumerate(depths):
        for index, (left_uv, right_uv) in enumerate(segments):
            if index % 64 == 0:
                checkpoint()
            left = _uv_xy(region, left_uv)
            right = _uv_xy(region, right_uv)
            if alternating and (index + depth_index) % 2:
                left, right = right, left
            builder.approach(left, depth)
            builder.feed((right[0], right[1], depth), phase=phase)
            builder.retract()


def _plan_face(builder: _Builder, operation: FaceOperation, checkpoint: Checkpoint) -> None:
    tool = builder.workspace.tool(operation.tool_id)
    region = builder.workspace.region(operation.region_id)
    if operation.stepover_mm > tool.diameter_mm:
        raise CamValidationError("face stepover cannot exceed tool diameter")
    depth = operation.bottom_z_mm + operation.stock_allowance_mm
    if depth >= operation.top_z_mm:
        raise CamValidationError("face stock allowance leaves no cutting depth")
    segments = _scan_segments(
        region,
        clearance=tool.radius_mm,
        spacing=operation.stepover_mm,
        tolerance=builder.workspace.tolerances.path_tolerance_mm,
        checkpoint=checkpoint,
    )
    for index, (left_uv, right_uv) in enumerate(segments):
        if index % 64 == 0:
            checkpoint()
        left = _uv_xy(region, left_uv)
        right = _uv_xy(region, right_uv)
        if operation.strategy == "zigzag" and index % 2:
            left, right = right, left
        length = math.dist(left, right)
        ux = (right[0] - left[0]) / length
        uy = (right[1] - left[1]) / length
        lead_start = (left[0] - ux * operation.lead_in_mm, left[1] - uy * operation.lead_in_mm)
        lead_end = (right[0] + ux * operation.lead_out_mm, right[1] + uy * operation.lead_out_mm)
        builder.approach(lead_start, depth)
        builder.feed((left[0], left[1], depth), phase="lead_in")
        builder.feed((right[0], right[1], depth))
        builder.feed((lead_end[0], lead_end[1], depth), phase="lead_out")
        builder.retract()


def _plan_adaptive(
    builder: _Builder, operation: Adaptive2DOperation, checkpoint: Checkpoint
) -> None:
    tool = builder.workspace.tool(operation.tool_id)
    engagement_bound = tool.diameter_mm * math.sin(
        math.radians(operation.maximum_engagement_degrees / 2.0)
    )
    if operation.optimal_load_mm > min(tool.radius_mm, engagement_bound) + 1e-12:
        raise CamValidationError("adaptive optimal load exceeds the bounded radial engagement")
    region = builder.workspace.region(operation.region_id)
    segments = _scan_segments(
        region,
        clearance=tool.radius_mm,
        spacing=operation.optimal_load_mm,
        tolerance=builder.workspace.tolerances.path_tolerance_mm,
        checkpoint=checkpoint,
    )
    for depth_index, depth in enumerate(_depths(operation.top_z_mm, operation.bottom_z_mm, operation.stepdown_mm)):
        for index, (left_uv, right_uv) in enumerate(segments):
            if index % 64 == 0:
                checkpoint()
            left = _uv_xy(region, left_uv)
            right = _uv_xy(region, right_uv)
            if (index + depth_index) % 2:
                left, right = right, left
            if operation.entry_strategy == "helix":
                radius = min(tool.radius_mm / 2.0, math.dist(left, right) / 4.0)
                if radius <= builder.workspace.tolerances.path_tolerance_mm:
                    raise CamValidationError("selected region is too small for a helical entry")
                start = (left[0] + radius, left[1])
                builder.approach(start, operation.top_z_mm)
                builder.helix(
                    (start[0], start[1], depth),
                    (left[0], left[1], depth),
                    turns=float(
                        max(1, math.ceil((operation.top_z_mm - depth) / operation.stepdown_mm))
                    ),
                )
                builder.feed((left[0], left[1], depth))
            else:
                ramp_length = min(math.dist(left, right) / 3.0, tool.diameter_mm * 2.0)
                vector_length = max(math.dist(left, right), 1e-12)
                ramp = (
                    left[0] + (right[0] - left[0]) * ramp_length / vector_length,
                    left[1] + (right[1] - left[1]) * ramp_length / vector_length,
                )
                builder.approach(left, depth, ramp_from=ramp)
                builder.feed((left[0], left[1], depth))
            builder.feed((right[0], right[1], depth))
            builder.retract()


def _rect_loop(bounds: tuple[float, float, float, float], inset: float) -> tuple[Vec2, ...]:
    low_x, low_y, high_x, high_y = bounds
    if low_x + inset >= high_x - inset or low_y + inset >= high_y - inset:
        return ()
    return (
        (low_x + inset, low_y + inset),
        (high_x - inset, low_y + inset),
        (high_x - inset, high_y - inset),
        (low_x + inset, high_y - inset),
        (low_x + inset, low_y + inset),
    )


def _cut_loop(
    builder: _Builder,
    region: MachiningRegion,
    loop: tuple[Vec2, ...],
    depth: float,
    *,
    phase: str = "rough",
) -> None:
    points = tuple(_uv_xy(region, point) for point in loop)
    builder.approach(points[0], depth)
    for point in points[1:]:
        builder.feed((point[0], point[1], depth), phase=phase)
    builder.retract()


def _plan_pocket(builder: _Builder, operation: Pocket2DOperation, checkpoint: Checkpoint) -> None:
    tool = builder.workspace.tool(operation.tool_id)
    if operation.stepover_mm > tool.diameter_mm:
        raise CamValidationError("pocket stepover cannot exceed tool diameter")
    region = builder.workspace.region(operation.region_id)
    depths = _depths(operation.top_z_mm, operation.bottom_z_mm, operation.stepdown_mm)
    if operation.pattern == "offset":
        # Successive parallel passes are explicit offsets from the UV boundary;
        # polygon and island clearance is checked at the tool-center radius.
        _raster_operation(
            builder,
            region,
            depths=depths,
            spacing=operation.stepover_mm,
            clearance=tool.radius_mm + operation.finish_allowance_mm,
            alternating=True,
            checkpoint=checkpoint,
        )
    else:
        bounds = _rectangle(region)
        maximum_inset = min(bounds[2] - bounds[0], bounds[3] - bounds[1]) / 2.0
        base = tool.radius_mm + operation.finish_allowance_mm
        for depth in depths:
            insets: list[float] = []
            inset = base
            while inset < maximum_inset:
                insets.append(inset)
                inset += operation.stepover_mm
            insets.reverse()
            for index, current in enumerate(insets):
                if index % 32 == 0:
                    checkpoint()
                loop = _rect_loop(bounds, current)
                if loop:
                    _cut_loop(builder, region, loop, depth)
    if operation.finish_pass:
        outer = _rect_loop(_rectangle(region, allow_islands=True), tool.radius_mm)
        if outer:
            _cut_loop(builder, region, outer, operation.bottom_z_mm, phase="finish")
        for island in region.island_loops_uv_mm:
            island_finish = _rect_loop(_rectangle_loop(island), -tool.radius_mm)
            if island_finish:
                _cut_loop(builder, region, island_finish, operation.bottom_z_mm, phase="finish")


def _point_along_loop(points: tuple[Vec2, ...], distances: tuple[float, ...], value: float) -> Vec2:
    perimeter = distances[-1]
    normalized = value % perimeter
    for index, end in enumerate(distances[1:]):
        if normalized <= end + 1e-12:
            start_distance = distances[index]
            span = end - start_distance
            fraction = 0.0 if span <= 1e-12 else (normalized - start_distance) / span
            left = points[index]
            right = points[index + 1]
            return (
                left[0] + (right[0] - left[0]) * fraction,
                left[1] + (right[1] - left[1]) * fraction,
            )
    return points[0]


def _tab_intervals(operation: ContourOperation, perimeter: float) -> tuple[tuple[float, float, float], ...]:
    intervals: list[tuple[float, float, float]] = []
    depth = operation.top_z_mm - operation.bottom_z_mm
    for tab in operation.tabs:
        if tab.height_mm >= depth:
            raise CamValidationError("tab height must be below the contour top")
        if tab.width_mm >= perimeter:
            raise CamValidationError("tab width must be smaller than the compensated perimeter")
        center = tab.fraction * perimeter
        start = center - tab.width_mm / 2.0
        end = center + tab.width_mm / 2.0
        if start < 0.0:
            intervals.append((start + perimeter, perimeter, tab.height_mm))
            intervals.append((0.0, end, tab.height_mm))
        elif end > perimeter:
            intervals.append((start, perimeter, tab.height_mm))
            intervals.append((0.0, end - perimeter, tab.height_mm))
        else:
            intervals.append((start, end, tab.height_mm))
    return tuple(intervals)


def _cut_contour(
    builder: _Builder,
    region: MachiningRegion,
    operation: ContourOperation,
    loop_uv: tuple[Vec2, ...],
    depth: float,
    *,
    phase: str = "rough",
) -> None:
    points = tuple(_uv_xy(region, point) for point in loop_uv)
    segment_lengths = tuple(
        math.dist(left, right) for left, right in zip(points[:-1], points[1:], strict=True)
    )
    cumulative = [0.0]
    for length in segment_lengths:
        cumulative.append(cumulative[-1] + length)
    distances = tuple(cumulative)
    perimeter = distances[-1]
    intervals = _tab_intervals(operation, perimeter) if phase == "rough" else ()
    boundaries = {0.0, perimeter, *distances[1:-1]}
    for start, end, _height in intervals:
        boundaries.update((start, end))
    ordered = tuple(sorted(boundaries))
    first = points[0]
    first_segment = segment_lengths[0]
    first_unit = (
        (points[1][0] - first[0]) / first_segment,
        (points[1][1] - first[1]) / first_segment,
    )
    lead_start = (
        first[0] - first_unit[0] * operation.lead_in_mm,
        first[1] - first_unit[1] * operation.lead_in_mm,
    )
    builder.approach(lead_start, depth)
    builder.feed((first[0], first[1], depth), phase="lead_in")
    for left_distance, right_distance in zip(ordered[:-1], ordered[1:], strict=True):
        midpoint = (left_distance + right_distance) / 2.0
        tab_height = max(
            (height for start, end, height in intervals if start <= midpoint <= end),
            default=0.0,
        )
        segment_z = max(depth, operation.bottom_z_mm + tab_height)
        left = _point_along_loop(points, distances, left_distance)
        right = _point_along_loop(points, distances, right_distance)
        if builder.current is not None and abs(builder.current[2] - segment_z) > 1e-12:
            builder.feed((left[0], left[1], segment_z), phase="tab")
        builder.feed(
            (right[0], right[1], segment_z),
            phase="tab" if segment_z > depth else phase,
        )
    last_segment = segment_lengths[-1]
    last_unit = (
        (points[-1][0] - points[-2][0]) / last_segment,
        (points[-1][1] - points[-2][1]) / last_segment,
    )
    lead_end = (
        points[-1][0] + last_unit[0] * operation.lead_out_mm,
        points[-1][1] + last_unit[1] * operation.lead_out_mm,
    )
    assert builder.current is not None
    builder.feed((lead_end[0], lead_end[1], builder.current[2]), phase="lead_out")
    builder.retract()


def _plan_contour(builder: _Builder, operation: ContourOperation, checkpoint: Checkpoint) -> None:
    if operation.compensation != "computer":
        raise CamValidationError("bounded neutral planning does not emit controller compensation")
    tool = builder.workspace.tool(operation.tool_id)
    region = builder.workspace.region(operation.region_id)
    bounds = _rectangle(region, allow_islands=True)
    signed = tool.radius_mm + operation.finish_allowance_mm
    inset = signed if operation.side == "inside" else -signed
    for index, depth in enumerate(_depths(operation.top_z_mm, operation.bottom_z_mm, operation.stepdown_mm)):
        if index % 16 == 0:
            checkpoint()
        loop = _rect_loop(bounds, inset)
        if not loop:
            raise CamValidationError("contour compensation collapses the selected region")
        _cut_contour(builder, region, operation, loop, depth)
    if operation.finish_pass and operation.finish_allowance_mm > 0.0:
        finish_inset = tool.radius_mm if operation.side == "inside" else -tool.radius_mm
        loop = _rect_loop(bounds, finish_inset)
        if loop:
            _cut_contour(
                builder,
                region,
                operation,
                loop,
                operation.bottom_z_mm,
                phase="finish",
            )


def _validate_hole(region: MachiningRegion, point: Vec2, radius: float) -> Vec2:
    if not _inside_with_clearance(region, point, radius):
        raise CamValidationError("hole center or compensated bore is outside the selected region")
    return _uv_xy(region, point)


def _plan_bore(builder: _Builder, operation: BoreOperation, checkpoint: Checkpoint) -> None:
    tool = builder.workspace.tool(operation.tool_id)
    if tool.kind != "flat_end_mill":
        raise CamValidationError("bore interpolation requires a declared flat end mill")
    final_radius = (operation.final_diameter_mm - tool.diameter_mm) / 2.0
    rough_radius = final_radius - operation.finish_allowance_mm
    if final_radius <= builder.workspace.tolerances.path_tolerance_mm:
        raise CamValidationError("bore final diameter must exceed the selected tool diameter")
    if rough_radius <= builder.workspace.tolerances.path_tolerance_mm:
        raise CamValidationError("bore finish allowance leaves no valid roughing radius")
    region = builder.workspace.region(operation.region_id)
    for index, hole in enumerate(operation.holes):
        if index % 32 == 0:
            checkpoint()
        center = _validate_hole(region, hole.center_uv_mm, final_radius + tool.radius_mm)
        start = (center[0] + rough_radius, center[1])
        builder.approach(start, operation.top_z_mm)
        if operation.interpolation == "helical":
            turns = max(1.0, math.ceil((operation.top_z_mm - operation.bottom_z_mm) / operation.pitch_mm))
            builder.helix(
                (start[0], start[1], operation.bottom_z_mm),
                (center[0], center[1], operation.bottom_z_mm),
                turns=turns,
            )
        else:
            builder.feed((start[0], start[1], operation.bottom_z_mm), plunge=True)
            builder.arc(
                (start[0], start[1], operation.bottom_z_mm),
                (center[0], center[1], operation.bottom_z_mm),
            )
        if operation.finish_pass:
            finish_start = (center[0] + final_radius, center[1])
            if finish_start != start:
                builder.feed((finish_start[0], finish_start[1], operation.bottom_z_mm))
            builder.arc(
                (finish_start[0], finish_start[1], operation.bottom_z_mm),
                (center[0], center[1], operation.bottom_z_mm),
                phase="finish",
            )
        builder.retract()


def _ordered_holes(operation: DrillOperation) -> tuple:
    if operation.ordering == "input":
        return operation.holes
    if operation.ordering == "lexicographic":
        return tuple(sorted(operation.holes, key=lambda item: (*item.center_uv_mm, item.id)))
    remaining = list(operation.holes)
    ordered = []
    point = (0.0, 0.0)
    while remaining:
        nearest = min(remaining, key=lambda item: (math.dist(point, item.center_uv_mm), item.id))
        ordered.append(nearest)
        remaining.remove(nearest)
        point = nearest.center_uv_mm
    return tuple(ordered)


def _plan_drill(builder: _Builder, operation: DrillOperation, checkpoint: Checkpoint) -> None:
    tool = builder.workspace.tool(operation.tool_id)
    expected_kinds = {
        "spot": {"spot_drill"},
        "drill": {"drill"},
        "peck": {"drill"},
        "tap": {"tap"},
        "ream": {"reamer"},
    }
    if tool.kind not in expected_kinds[operation.cycle]:
        raise CamValidationError("drilling cycle and selected tool kind are incompatible")
    if operation.cycle not in builder.workspace.machine.supported_cycles:
        raise CamValidationError("drilling cycle is unsupported by the selected machine")
    if operation.cycle not in builder.workspace.postprocessor.supported_cycles:
        raise CamValidationError("drilling cycle is unsupported by the selected postprocessor")
    region = builder.workspace.region(operation.region_id)
    for index, hole in enumerate(_ordered_holes(operation)):
        if index % 32 == 0:
            checkpoint()
        center = _validate_hole(region, hole.center_uv_mm, tool.radius_mm)
        builder.approach(center, operation.top_z_mm)
        if operation.cycle == "peck":
            assert operation.peck_depth_mm is not None
            depths = _depths(operation.top_z_mm, operation.bottom_z_mm, operation.peck_depth_mm)
            for depth in depths:
                builder.feed((center[0], center[1], depth), plunge=True)
                retract = (
                    builder.workspace.heights.retract_z_mm
                    if operation.full_retract_each_peck
                    else min(operation.top_z_mm, depth + operation.peck_depth_mm / 2.0)
                )
                builder.rapid((center[0], center[1], retract))
        else:
            builder.feed((center[0], center[1], operation.bottom_z_mm), plunge=True)
        builder.retract()


def _reject_fixture_sweeps(
    workspace: CamWorkspace,
    motions: Iterable[Motion],
    checkpoint: Checkpoint,
) -> None:
    """Reject a path whose declared cutter or holder sweep reaches a fixture."""

    if not workspace.fixtures:
        return
    # The replay helpers are geometry-only and do not depend on the planner.
    from .simulation import _cylinder_box_intersects, _samples

    for motion_index, motion in enumerate(motions):
        if motion_index % 16 == 0:
            checkpoint()
        tool = workspace.tool(motion.tool_id)
        spacing = max(workspace.tolerances.path_tolerance_mm, tool.radius_mm / 2.0)
        for point in _samples(motion, spacing):
            for fixture in workspace.fixtures:
                if _cylinder_box_intersects(
                    point,
                    tool.radius_mm,
                    0.0,
                    tool.flute_length_mm,
                    fixture.bounds_wcs_mm,
                ):
                    raise CamValidationError(
                        f"planned cutter sweep intersects declared fixture {fixture.id!r}"
                    )
                if any(
                    _cylinder_box_intersects(
                        point,
                        section.diameter_mm / 2.0,
                        section.offset_from_tip_mm,
                        section.offset_from_tip_mm + section.length_mm,
                        fixture.bounds_wcs_mm,
                    )
                    for section in tool.holder_sections
                ):
                    raise CamValidationError(
                        f"planned holder sweep intersects declared fixture {fixture.id!r}"
                    )


def plan_operation(
    workspace: CamWorkspace,
    operation: Operation,
    prior_plan: ToolpathPlan | None = None,
    *,
    checkpoint: Checkpoint | None = None,
) -> ToolpathPlan:
    """Append one typed operation to immutable neutral TPIR."""

    check = checkpoint or _noop
    check()
    _validate_common(workspace, operation, prior_plan)
    operations = () if prior_plan is None else prior_plan.operations
    motions = () if prior_plan is None else prior_plan.motions
    builder = _Builder(workspace, operation, len(motions))
    planners = {
        "face": _plan_face,
        "adaptive_2d": _plan_adaptive,
        "pocket_2d": _plan_pocket,
        "contour": _plan_contour,
        "bore": _plan_bore,
        "drill": _plan_drill,
    }
    planners[operation.kind](builder, operation, check)  # type: ignore[arg-type]
    check()
    _reject_fixture_sweeps(workspace, builder.motions, check)
    check()
    parameters = asdict(operation)
    record = OperationRecord(
        id=operation.operation_id,
        kind=operation.kind,
        tool_id=operation.tool_id,
        region_id=operation.region_id,
        order=len(operations),
        digest=digest_data(parameters),
        parameters=parameters,
    )
    source_digests = tuple(
        sorted(
            {
                *(() if prior_plan is None else prior_plan.source_digests),
                workspace.source_geometry.sha256,
                workspace.machine.digest,
                workspace.stock.digest,
                workspace.material.digest,
                workspace.postprocessor.digest,
                workspace.region(operation.region_id).measurement_digest,
                workspace.tool(operation.tool_id).digest,
                *(fixture.digest for fixture in workspace.fixtures),
                *(() if workspace.target is None else (workspace.target.digest,)),
            }
        )
    )
    prior_assumptions = () if prior_plan is None else prior_plan.assumptions
    assumptions = tuple(
        dict.fromkeys(
            (
                *prior_assumptions,
                "Measured regions and explicit frames are treated as authoritative inputs.",
                "Toolpaths are neutral, unapproved, and require independent simulation and human review.",
                "Nominal cutting parameters are caller-supplied facts, not inferred recommendations.",
            )
        )
    )
    return ToolpathPlan(
        schema_version=1,
        workspace_id=workspace.id,
        workspace_digest=workspace.digest,
        generation=workspace.generation,
        operations=(*operations, record),
        motions=(*motions, *builder.motions),
        source_digests=source_digests,
        assumptions=assumptions,
    )
