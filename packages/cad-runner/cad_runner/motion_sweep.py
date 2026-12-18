"""Fail-closed full-cycle interference verification for slider-crank mechanisms.

The verifier places hash-bound STEP solids in a common right-handed Z-up frame:
the cylinder travels on +Z, the crank and wrist-pin axes are +X, and the crank
centre is the origin.  Exact collision and distance operations are delegated to
:mod:`cad_runner.collision_inspector`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cad_runner.collision_inspector import (
    CollisionInspectionError,
    check_forbidden_zone_clashes,
    load_step_shape,
    shape_distance_mm,
)


Verdict = Literal[
    "verified_correct",
    "verified_wrong",
    "not_verifiable",
    "not_attempted",
]

CONTRACT_VERSION = "lattice.motion-sweep/1"
CYCLE_DEGREES = 720
STEP_DEGREES = 5
SAMPLE_COUNT = CYCLE_DEGREES // STEP_DEGREES + 1
WORST_CASE_ANGULAR_GAP_DEGREES = STEP_DEGREES / 2.0
VALVE_OVERLAP_STEP_DEGREES = 0.5
_REQUIRED_PART_IDS = frozenset(
    {"piston", "connecting_rod", "crankshaft_throw", "cylinder_liner", "wrist_pin"}
)
_VERDICT_PRECEDENCE: tuple[Verdict, ...] = (
    "verified_wrong",
    "not_attempted",
    "not_verifiable",
    "verified_correct",
)
_MAX_DIMENSION_MM = 1_000_000.0


@dataclass(frozen=True, slots=True)
class ValveTrainSweepConfig:
    """Cam-driven valve-head envelope and timing in the crank reference frame.

    This is explicitly a parametric collision envelope, not a generated poppet-
    valve solid.  Its cosine opening/closing flanks and nose dwell reproduce the
    governed ``camshaft_lobe`` recipe's radial-lift law.  The cam runs at half
    crank speed; ``cam_phase_degrees`` is its angle when the crank is at zero.
    """

    valve_lift_mm: float
    opening_flank_angle_deg: float
    closing_flank_angle_deg: float
    nose_dwell_angle_deg: float
    cam_phase_degrees: float
    valve_head_diameter_mm: float
    valve_head_thickness_mm: float
    closed_valve_face_z_mm: float
    valve_center_x_mm: float
    valve_center_y_mm: float
    minimum_valve_piston_clearance_mm: float
    overlap_center_crank_degrees: float
    overlap_window_degrees: float


@dataclass(frozen=True, slots=True)
class SliderCrankSweepConfig:
    """Host-owned dimensions needed to place the five generated part solids.

    ``cylinder_deck_z_mm`` locates the liner's uppermost face relative to the
    crank centre.  ``piston_pin_axis_height_mm`` is measured from the piston's
    open skirt end to its pin axis.  A declared valve train requires a complete
    lift, phase, overlap-window, and valve-head envelope contract.
    """

    crank_throw_mm: float
    rod_length_mm: float
    piston_pin_axis_height_mm: float
    cylinder_deck_z_mm: float
    minimum_deck_clearance_mm: float
    valve_train_present: bool = False
    valve_train: ValveTrainSweepConfig | None = None


def _aggregate_verdict(statuses: list[Verdict]) -> Verdict:
    if not statuses:
        return "not_verifiable"
    return next(verdict for verdict in _VERDICT_PRECEDENCE if verdict in statuses)


def _finite_positive(value: object, *, field: str, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    result = float(value)
    minimum_ok = result >= 0.0 if allow_zero else result > 0.0
    if not math.isfinite(result) or not minimum_ok or result > _MAX_DIMENSION_MM:
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field} must be a finite {qualifier} number")
    return result


def _finite_bounded(
    value: object,
    *,
    field: str,
    minimum: float,
    maximum: float,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or result < minimum or result > maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}")
    return result


def _validate_valve_train(config: object) -> ValveTrainSweepConfig:
    if not isinstance(config, ValveTrainSweepConfig):
        raise ValueError("valve_train must be a ValveTrainSweepConfig")
    lift = _finite_bounded(config.valve_lift_mm, field="valve_lift_mm", minimum=0.0, maximum=50.0)
    opening = _finite_bounded(
        config.opening_flank_angle_deg,
        field="opening_flank_angle_deg",
        minimum=1.0,
        maximum=180.0,
    )
    closing = _finite_bounded(
        config.closing_flank_angle_deg,
        field="closing_flank_angle_deg",
        minimum=1.0,
        maximum=180.0,
    )
    dwell = _finite_bounded(
        config.nose_dwell_angle_deg,
        field="nose_dwell_angle_deg",
        minimum=0.0,
        maximum=120.0,
    )
    if opening + closing + dwell >= 350.0:
        raise ValueError("cam lift profile must retain at least 10 degrees of base-circle dwell")
    phase = _finite_bounded(
        config.cam_phase_degrees,
        field="cam_phase_degrees",
        minimum=-3600.0,
        maximum=3600.0,
    )
    head_diameter = _finite_bounded(
        config.valve_head_diameter_mm,
        field="valve_head_diameter_mm",
        minimum=1.0,
        maximum=300.0,
    )
    head_thickness = _finite_bounded(
        config.valve_head_thickness_mm,
        field="valve_head_thickness_mm",
        minimum=0.1,
        maximum=100.0,
    )
    closed_face_z = _finite_bounded(
        config.closed_valve_face_z_mm,
        field="closed_valve_face_z_mm",
        minimum=-_MAX_DIMENSION_MM,
        maximum=_MAX_DIMENSION_MM,
    )
    center_x = _finite_bounded(
        config.valve_center_x_mm,
        field="valve_center_x_mm",
        minimum=-_MAX_DIMENSION_MM,
        maximum=_MAX_DIMENSION_MM,
    )
    center_y = _finite_bounded(
        config.valve_center_y_mm,
        field="valve_center_y_mm",
        minimum=-_MAX_DIMENSION_MM,
        maximum=_MAX_DIMENSION_MM,
    )
    minimum_clearance = _finite_bounded(
        config.minimum_valve_piston_clearance_mm,
        field="minimum_valve_piston_clearance_mm",
        minimum=0.0,
        maximum=100.0,
    )
    overlap_center = _finite_bounded(
        config.overlap_center_crank_degrees,
        field="overlap_center_crank_degrees",
        minimum=0.0,
        maximum=float(CYCLE_DEGREES),
    )
    overlap_window = _finite_bounded(
        config.overlap_window_degrees,
        field="overlap_window_degrees",
        minimum=VALVE_OVERLAP_STEP_DEGREES,
        maximum=180.0,
    )
    return ValveTrainSweepConfig(
        valve_lift_mm=lift,
        opening_flank_angle_deg=opening,
        closing_flank_angle_deg=closing,
        nose_dwell_angle_deg=dwell,
        cam_phase_degrees=phase,
        valve_head_diameter_mm=head_diameter,
        valve_head_thickness_mm=head_thickness,
        closed_valve_face_z_mm=closed_face_z,
        valve_center_x_mm=center_x,
        valve_center_y_mm=center_y,
        minimum_valve_piston_clearance_mm=minimum_clearance,
        overlap_center_crank_degrees=overlap_center,
        overlap_window_degrees=overlap_window,
    )


def _validate_config(config: object) -> SliderCrankSweepConfig:
    if not isinstance(config, SliderCrankSweepConfig):
        raise ValueError("config must be a SliderCrankSweepConfig")
    throw = _finite_positive(config.crank_throw_mm, field="crank_throw_mm")
    rod_length = _finite_positive(config.rod_length_mm, field="rod_length_mm")
    pin_height = _finite_positive(
        config.piston_pin_axis_height_mm,
        field="piston_pin_axis_height_mm",
    )
    deck_z = _finite_positive(config.cylinder_deck_z_mm, field="cylinder_deck_z_mm")
    deck_clearance = _finite_positive(
        config.minimum_deck_clearance_mm,
        field="minimum_deck_clearance_mm",
        allow_zero=True,
    )
    if rod_length <= throw:
        raise ValueError("rod_length_mm must exceed crank_throw_mm for every crank angle")
    if not isinstance(config.valve_train_present, bool):
        raise ValueError("valve_train_present must be boolean")
    if config.valve_train is not None and not config.valve_train_present:
        raise ValueError("valve_train requires valve_train_present=True")
    valve_train = (
        _validate_valve_train(config.valve_train)
        if config.valve_train is not None
        else None
    )
    return SliderCrankSweepConfig(
        crank_throw_mm=throw,
        rod_length_mm=rod_length,
        piston_pin_axis_height_mm=pin_height,
        cylinder_deck_z_mm=deck_z,
        minimum_deck_clearance_mm=deck_clearance,
        valve_train_present=config.valve_train_present,
        valve_train=valve_train,
    )


def _shape_copy(shape: object, *, part_id: str):
    copier = getattr(shape, "copy", None)
    if not callable(copier):
        raise CollisionInspectionError(f"{part_id} STEP solid cannot be copied for motion")
    try:
        return copier()
    except Exception as exc:
        raise CollisionInspectionError(f"{part_id} STEP solid cannot be copied for motion") from exc


def _center_axis_x(shape: object, *, part_id: str):
    try:
        bbox = shape.BoundingBox()
        centre_x = (float(bbox.xmin) + float(bbox.xmax)) / 2.0
        return shape.translate((-centre_x, 0.0, 0.0))
    except Exception as exc:
        raise CollisionInspectionError(f"{part_id} cannot be centred on its pin axis") from exc


def _base_shapes(shapes: Mapping[str, object], config: SliderCrankSweepConfig) -> dict[str, object]:
    """Orient source-recipe coordinates without applying crank-angle motion."""

    try:
        piston = _shape_copy(shapes["piston"], part_id="piston")
        rod = _shape_copy(shapes["connecting_rod"], part_id="connecting_rod")
        crank = _shape_copy(shapes["crankshaft_throw"], part_id="crankshaft_throw")
        liner = _shape_copy(shapes["cylinder_liner"], part_id="cylinder_liner")
        pin = _shape_copy(shapes["wrist_pin"], part_id="wrist_pin")

        # Recipe axes: rod/crank/pin bores are +Z.  The assembled pin axis is +X.
        rod = rod.rotate((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), -90.0)
        crank = crank.rotate((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), 90.0)
        pin = pin.rotate((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), 90.0)
        crank = _center_axis_x(crank, part_id="crankshaft_throw")
        pin = _center_axis_x(pin, part_id="wrist_pin")

        liner_box = liner.BoundingBox()
        liner = liner.translate((0.0, 0.0, config.cylinder_deck_z_mm - liner_box.zmax))
    except CollisionInspectionError:
        raise
    except Exception as exc:
        raise CollisionInspectionError("STEP solids cannot be oriented in the slider-crank frame") from exc
    return {
        "piston": piston,
        "connecting_rod": rod,
        "crankshaft_throw": crank,
        "cylinder_liner": liner,
        "wrist_pin": pin,
    }


def _slider_position_mm(angle_radians: float, *, throw: float, rod_length: float) -> float:
    sine = math.sin(angle_radians)
    radicand = rod_length * rod_length - throw * throw * sine * sine
    if radicand <= 0.0:
        raise CollisionInspectionError("slider-crank position is singular or non-real")
    return throw * math.cos(angle_radians) + math.sqrt(radicand)


def _pose_at(
    base: Mapping[str, object],
    config: SliderCrankSweepConfig,
    angle_degrees: int,
) -> dict[str, object]:
    angle_radians = math.radians(angle_degrees)
    throw = config.crank_throw_mm
    rod_length = config.rod_length_mm
    crank_y = throw * math.sin(angle_radians)
    crank_z = throw * math.cos(angle_radians)
    pin_z = _slider_position_mm(angle_radians, throw=throw, rod_length=rod_length)
    rod_angle_degrees = math.degrees(math.atan2(crank_y, pin_z - crank_z))

    try:
        crank = _shape_copy(base["crankshaft_throw"], part_id="crankshaft_throw").rotate(
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            float(angle_degrees),
        )
        rod = _shape_copy(base["connecting_rod"], part_id="connecting_rod").rotate(
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            rod_angle_degrees,
        )
        rod = rod.translate((0.0, crank_y, crank_z))
        piston_translation = pin_z - config.piston_pin_axis_height_mm
        piston = _shape_copy(base["piston"], part_id="piston").translate(
            (0.0, 0.0, piston_translation)
        )
        pin = _shape_copy(base["wrist_pin"], part_id="wrist_pin").translate(
            (0.0, 0.0, pin_z)
        )
    except Exception as exc:
        raise CollisionInspectionError(
            f"mechanism solids cannot be posed at {angle_degrees} degrees"
        ) from exc
    return {
        "piston": piston,
        "connecting_rod": rod,
        "crankshaft_throw": crank,
        "cylinder_liner": base["cylinder_liner"],
        "wrist_pin": pin,
    }


def _corner_radius(shape: object, *, origin_x: float, origin_y: float, origin_z: float) -> float:
    try:
        box = shape.BoundingBox()
        return max(
            math.sqrt((x - origin_x) ** 2 + (y - origin_y) ** 2 + (z - origin_z) ** 2)
            for x in (float(box.xmin), float(box.xmax))
            for y in (float(box.ymin), float(box.ymax))
            for z in (float(box.zmin), float(box.zmax))
        )
    except Exception as exc:
        raise CollisionInspectionError("motion radius cannot be bounded") from exc


def _motion_bounds(base: Mapping[str, object], config: SliderCrankSweepConfig) -> dict[str, float]:
    """Bound every point's travel from an arbitrary angle to its nearest sample."""

    delta = math.radians(WORST_CASE_ANGULAR_GAP_DEGREES)
    throw = config.crank_throw_mm
    rod_length = config.rod_length_mm
    denominator = math.sqrt(rod_length * rod_length - throw * throw)

    crank_box = base["crankshaft_throw"].BoundingBox()
    crank_radial_radius = max(
        math.hypot(y, z)
        for y in (float(crank_box.ymin), float(crank_box.ymax))
        for z in (float(crank_box.zmin), float(crank_box.zmax))
    )
    rod_radius_from_big = _corner_radius(
        base["connecting_rod"], origin_x=0.0, origin_y=0.0, origin_z=0.0
    )
    rod_radius_from_small = _corner_radius(
        base["connecting_rod"],
        origin_x=0.0,
        origin_y=0.0,
        origin_z=rod_length,
    )
    crankpin_travel = 2.0 * throw * math.sin(delta / 2.0)
    rod_angle_travel = (throw / denominator) * delta
    slider_speed_bound = throw + (throw * throw) / (2.0 * denominator)
    slider_travel = slider_speed_bound * delta
    return {
        "crankshaft_throw": 2.0 * crank_radial_radius * math.sin(delta / 2.0),
        "connecting_rod": crankpin_travel + rod_radius_from_big * rod_angle_travel,
        "piston": slider_travel,
        "wrist_pin": slider_travel,
        "cylinder_liner": 0.0,
        "rod_relative_to_piston": rod_radius_from_small * rod_angle_travel,
    }


def _aabb_separation_lower_bound_mm(left: object, right: object) -> float:
    """Cheap conservative broad phase; exact decisions remain inspector-owned."""

    left_box = left.BoundingBox()
    right_box = right.BoundingBox()

    def gap(left_min: float, left_max: float, right_min: float, right_max: float) -> float:
        return max(0.0, right_min - left_max, left_min - right_max)

    return math.sqrt(
        gap(left_box.xmin, left_box.xmax, right_box.xmin, right_box.xmax) ** 2
        + gap(left_box.ymin, left_box.ymax, right_box.ymin, right_box.ymax) ** 2
        + gap(left_box.zmin, left_box.zmax, right_box.zmin, right_box.zmax) ** 2
    )


def _inspect_pair(
    left: object,
    right: object,
    *,
    right_id: str,
    certification_bound_mm: float,
) -> dict[str, Any]:
    lower_bound = _aabb_separation_lower_bound_mm(left, right)
    if lower_bound > certification_bound_mm:
        return {
            "collision": False,
            "contact_only": False,
            "intersection_volume_mm3": 0.0,
            "minimum_distance_mm": lower_bound,
            "distance_evidence": "conservative_aabb_lower_bound",
        }

    distance = shape_distance_mm(left, right)
    if distance > 0.0:
        return {
            "collision": False,
            "contact_only": False,
            "intersection_volume_mm3": 0.0,
            "minimum_distance_mm": distance,
            "distance_evidence": "exact_shape_distance",
        }

    # Distance zero means contact or penetration.  Delegate that distinction and
    # the intersection-volume measurement to the shared collision inspector.
    inspection = check_forbidden_zone_clashes(left, {right_id: right})
    result = inspection["results"][0]
    collision = bool(result["intersection_volume_mm3"] > 0.0 or result["contact_only"])
    return {
        "collision": collision,
        "contact_only": bool(result["contact_only"]),
        "intersection_volume_mm3": float(result["intersection_volume_mm3"]),
        "minimum_distance_mm": 0.0,
        "distance_evidence": "exact_collision_inspector",
    }


def _cam_valve_lift_mm(cam_angle_degrees: float, config: ValveTrainSweepConfig) -> float:
    """Evaluate the governed camshaft-lobe recipe's asymmetric lift law."""

    angle = cam_angle_degrees % 360.0
    base_angle = (
        360.0
        - config.opening_flank_angle_deg
        - config.closing_flank_angle_deg
        - config.nose_dwell_angle_deg
    )
    start_opening = base_angle / 2.0
    start_nose = start_opening + config.opening_flank_angle_deg
    end_nose = start_nose + config.nose_dwell_angle_deg
    end_closing = end_nose + config.closing_flank_angle_deg
    if angle < start_opening or angle > end_closing:
        return 0.0
    if angle <= start_nose:
        fraction = (angle - start_opening) / config.opening_flank_angle_deg
        return config.valve_lift_mm * (0.5 - 0.5 * math.cos(math.pi * fraction))
    if angle <= end_nose:
        return config.valve_lift_mm
    fraction = (angle - end_nose) / config.closing_flank_angle_deg
    return config.valve_lift_mm * (0.5 + 0.5 * math.cos(math.pi * fraction))


def _overlap_intervals(config: ValveTrainSweepConfig) -> tuple[tuple[float, float], ...]:
    center = config.overlap_center_crank_degrees % CYCLE_DEGREES
    half_width = config.overlap_window_degrees / 2.0
    low = center - half_width
    high = center + half_width
    if low < 0.0:
        return ((0.0, high), (CYCLE_DEGREES + low, float(CYCLE_DEGREES)))
    if high > CYCLE_DEGREES:
        return ((0.0, high - CYCLE_DEGREES), (low, float(CYCLE_DEGREES)))
    return ((low, high),)


def _interval_samples(start: float, end: float) -> list[float]:
    count = int(math.floor((end - start) / VALVE_OVERLAP_STEP_DEGREES))
    samples = [start + index * VALVE_OVERLAP_STEP_DEGREES for index in range(count + 1)]
    if not math.isclose(samples[-1], end, rel_tol=0.0, abs_tol=1e-12):
        samples.append(end)
    return samples


def _valve_envelope_shape(config: ValveTrainSweepConfig, lift_mm: float):
    """Build the explicitly-labelled cylindrical valve-head collision envelope."""

    try:
        import cadquery as cq

        lower_face_z = config.closed_valve_face_z_mm - lift_mm
        return (
            cq.Workplane(
                "XY",
                origin=(config.valve_center_x_mm, config.valve_center_y_mm, lower_face_z),
            )
            .circle(config.valve_head_diameter_mm / 2.0)
            .extrude(config.valve_head_thickness_mm)
            .val()
        )
    except Exception as exc:
        raise CollisionInspectionError("parametric valve-head envelope cannot be built") from exc


def _slider_travel_bound_mm(
    config: SliderCrankSweepConfig,
    angular_gap_degrees: float,
) -> float:
    denominator = math.sqrt(config.rod_length_mm**2 - config.crank_throw_mm**2)
    speed_bound = config.crank_throw_mm + config.crank_throw_mm**2 / (2.0 * denominator)
    return speed_bound * math.radians(angular_gap_degrees)


def _verify_valve_overlap(
    base: Mapping[str, object],
    config: SliderCrankSweepConfig,
) -> dict[str, Any]:
    if not config.valve_train_present:
        return {
            "check_id": "valve_vs_piston_at_overlap",
            "required": False,
            "status": "not_attempted",
            "reason": "mechanism declares no valve train",
            "geometry_basis": None,
        }
    valve = config.valve_train
    if valve is None:
        return {
            "check_id": "valve_vs_piston_at_overlap",
            "required": True,
            "status": "not_verifiable",
            "reason": "valve train lacks the required lift, phase, and envelope contract",
            "geometry_basis": "no valve geometry evaluated",
        }

    intervals = _overlap_intervals(valve)
    interval_samples = [_interval_samples(start, end) for start, end in intervals]
    maximum_adjacent_gap = max(
        right - left
        for samples in interval_samples
        for left, right in zip(samples, samples[1:], strict=False)
    )
    nearest_sample_gap = maximum_adjacent_gap / 2.0
    piston_travel_bound = _slider_travel_bound_mm(config, nearest_sample_gap)
    minimum_flank_radians = math.radians(
        min(valve.opening_flank_angle_deg, valve.closing_flank_angle_deg)
    )
    maximum_lift_slope_per_crank_radian = (
        valve.valve_lift_mm * math.pi / (4.0 * minimum_flank_radians)
    )
    valve_travel_bound = maximum_lift_slope_per_crank_radian * math.radians(
        nearest_sample_gap
    )
    relative_motion_bound = piston_travel_bound + valve_travel_bound

    sampled_collision_count = 0
    sampled_clearance_violation_count = 0
    first_collision_angle: float | None = None
    first_clearance_violation_angle: float | None = None
    minimum_clearance = math.inf
    maximum_intersection_volume = 0.0
    evaluated = 0
    try:
        for angle_degrees in (angle for samples in interval_samples for angle in samples):
            angle_radians = math.radians(angle_degrees)
            pin_z = _slider_position_mm(
                angle_radians,
                throw=config.crank_throw_mm,
                rod_length=config.rod_length_mm,
            )
            piston = _shape_copy(base["piston"], part_id="piston").translate(
                (0.0, 0.0, pin_z - config.piston_pin_axis_height_mm)
            )
            cam_angle = angle_degrees / 2.0 + valve.cam_phase_degrees
            lift = _cam_valve_lift_mm(cam_angle, valve)
            valve_head = _valve_envelope_shape(valve, lift)
            measured = _inspect_pair(
                piston,
                valve_head,
                right_id="parametric_valve_head_envelope",
                certification_bound_mm=(
                    valve.minimum_valve_piston_clearance_mm + relative_motion_bound
                ),
            )
            evaluated += 1
            clearance = measured["minimum_distance_mm"]
            minimum_clearance = min(minimum_clearance, clearance)
            maximum_intersection_volume = max(
                maximum_intersection_volume,
                measured["intersection_volume_mm3"],
            )
            if measured["collision"]:
                sampled_collision_count += 1
                if first_collision_angle is None:
                    first_collision_angle = angle_degrees
            elif clearance < valve.minimum_valve_piston_clearance_mm:
                sampled_clearance_violation_count += 1
                if first_clearance_violation_angle is None:
                    first_clearance_violation_angle = angle_degrees
    except (CollisionInspectionError, RuntimeError, TypeError, ValueError) as exc:
        return {
            "check_id": "valve_vs_piston_at_overlap",
            "required": True,
            "status": "not_verifiable",
            "reason": f"valve overlap sweep could not be evaluated: {exc}",
            "geometry_basis": "parametric_valve_head_envelope_not_poppet_valve_step",
            "evaluated_sample_count": evaluated,
        }

    continuous_margin = (
        minimum_clearance
        - valve.minimum_valve_piston_clearance_mm
        - relative_motion_bound
    )
    if sampled_collision_count or sampled_clearance_violation_count:
        status: Verdict = "verified_wrong"
    elif continuous_margin <= 0.0:
        status = "not_verifiable"
    else:
        status = "verified_correct"
    return {
        "check_id": "valve_vs_piston_at_overlap",
        "required": True,
        "status": status,
        "geometry_basis": "parametric_valve_head_envelope_not_poppet_valve_step",
        "geometry_disclosure": (
            "Cylindrical valve-head envelope; not a generated poppet-valve solid"
        ),
        "cam_profile_basis": "recipe_library.camshaft_lobe asymmetric cosine flanks",
        "cam_to_crank_speed_ratio": 0.5,
        "cam_phase_degrees_at_crank_zero": valve.cam_phase_degrees,
        "overlap_intervals_crank_degrees": [list(interval) for interval in intervals],
        "adaptive_step_degrees": VALVE_OVERLAP_STEP_DEGREES,
        "worst_case_angular_gap_degrees": nearest_sample_gap,
        "evaluated_sample_count": evaluated,
        "minimum_sampled_clearance_mm": minimum_clearance,
        "minimum_required_clearance_mm": valve.minimum_valve_piston_clearance_mm,
        "between_sample_relative_motion_bound_mm": relative_motion_bound,
        "minimum_continuous_margin_mm": continuous_margin,
        "sampled_collision_count": sampled_collision_count,
        "sampled_clearance_violation_count": sampled_clearance_violation_count,
        "first_collision_angle_degrees": first_collision_angle,
        "first_clearance_violation_angle_degrees": first_clearance_violation_angle,
        "maximum_intersection_volume_mm3": maximum_intersection_volume,
    }


def _failure_report(reason: str, *, valve_train_present: bool | None = None) -> dict[str, Any]:
    checks: list[dict[str, Any]] = [
        {
            "check_id": "full_cycle_swept_interference",
            "required": True,
            "status": "not_verifiable",
            "reason": reason,
        }
    ]
    if valve_train_present is not None:
        checks.append(
            {
                "check_id": "valve_vs_piston_at_overlap",
                "required": valve_train_present,
                "status": "not_verifiable" if valve_train_present else "not_attempted",
                "reason": (
                    "valve train declared but its lift/phase/envelope contract is unavailable"
                    if valve_train_present
                    else "mechanism declares no valve train"
                ),
            }
        )
    return {
        "contract_version": CONTRACT_VERSION,
        "kind": "slider_crank_motion_sweep",
        "verdict": "not_verifiable",
        "ok": False,
        "cycle_degrees": CYCLE_DEGREES,
        "step_degrees": STEP_DEGREES,
        "sample_count": SAMPLE_COUNT,
        "evaluated_sample_count": 0,
        "sample_interval_degrees": STEP_DEGREES,
        "worst_case_angular_gap_degrees": WORST_CASE_ANGULAR_GAP_DEGREES,
        "checks": checks,
        "pair_results": [],
    }


def verify_slider_crank_step_files(
    step_paths: Mapping[str, str | Path],
    config: SliderCrankSweepConfig,
) -> dict[str, Any]:
    """Sweep five generated STEP solids through exactly 720 degrees.

    Samples are five degrees apart, including both endpoints (145 samples).  A
    sample alone is not accepted as a continuous proof: every collision pair's
    exact distance or conservative sampled clearance lower bound must exceed a
    point-displacement bound
    over the 2.5-degree distance to the nearest sample.  A sampled strike is
    ``verified_wrong``; an unresolved between-sample interval is
    ``not_verifiable`` rather than a fabricated clear result.
    """

    raw_valve_declared = getattr(config, "valve_train_present", None)
    valve_declared = raw_valve_declared if isinstance(raw_valve_declared, bool) else None
    try:
        validated_config = _validate_config(config)
        if not isinstance(step_paths, Mapping) or set(step_paths) != _REQUIRED_PART_IDS:
            raise ValueError(
                "step_paths must contain exactly piston, connecting_rod, crankshaft_throw, "
                "cylinder_liner, and wrist_pin"
            )
        shapes = {part_id: load_step_shape(path) for part_id, path in step_paths.items()}
        base = _base_shapes(shapes, validated_config)
        motion_bounds = _motion_bounds(base, validated_config)
    except (CollisionInspectionError, OSError, TypeError, ValueError) as exc:
        return _failure_report(str(exc), valve_train_present=valve_declared)

    pair_specs = (
        ("piston", "cylinder_liner", "piston_vs_cylinder_liner"),
        ("connecting_rod", "cylinder_liner", "rod_shank_vs_cylinder_skirt"),
        ("crankshaft_throw", "cylinder_liner", "crankshaft_vs_cylinder_skirt"),
        ("wrist_pin", "cylinder_liner", "wrist_pin_vs_cylinder_liner"),
        ("connecting_rod", "piston", "rod_shank_vs_piston_skirt"),
        ("crankshaft_throw", "piston", "crankshaft_vs_piston"),
        ("crankshaft_throw", "wrist_pin", "crankshaft_vs_wrist_pin"),
    )
    pair_state: dict[str, dict[str, Any]] = {}
    for left_id, right_id, pair_id in pair_specs:
        relative_bound = (
            motion_bounds["rod_relative_to_piston"]
            if pair_id == "rod_shank_vs_piston_skirt"
            else motion_bounds[left_id] + motion_bounds[right_id]
        )
        pair_state[pair_id] = {
            "pair_id": pair_id,
            "left_part_id": left_id,
            "right_part_id": right_id,
            "sampled_collision_count": 0,
            "first_collision_angle_degrees": None,
            "minimum_sampled_clearance_mm": math.inf,
            "minimum_continuous_margin_mm": math.inf,
            "between_sample_relative_motion_bound_mm": relative_bound,
            "maximum_intersection_volume_mm3": 0.0,
        }

    phase_cache: dict[int, dict[str, dict[str, Any]]] = {}
    evaluated_samples = 0
    maximum_rod_closure_residual_mm = 0.0
    minimum_pin_z_mm = math.inf
    maximum_pin_z_mm = -math.inf
    try:
        for angle_degrees in range(0, CYCLE_DEGREES + 1, STEP_DEGREES):
            angle_radians = math.radians(angle_degrees)
            crank_y = validated_config.crank_throw_mm * math.sin(angle_radians)
            crank_z = validated_config.crank_throw_mm * math.cos(angle_radians)
            pin_z = _slider_position_mm(
                angle_radians,
                throw=validated_config.crank_throw_mm,
                rod_length=validated_config.rod_length_mm,
            )
            rod_span = math.hypot(crank_y, pin_z - crank_z)
            maximum_rod_closure_residual_mm = max(
                maximum_rod_closure_residual_mm,
                abs(rod_span - validated_config.rod_length_mm),
            )
            minimum_pin_z_mm = min(minimum_pin_z_mm, pin_z)
            maximum_pin_z_mm = max(maximum_pin_z_mm, pin_z)
            phase = angle_degrees % 360
            if phase not in phase_cache:
                posed = _pose_at(base, validated_config, phase)
                phase_cache[phase] = {
                    pair_id: _inspect_pair(
                        posed[left_id],
                        posed[right_id],
                        right_id=right_id,
                        certification_bound_mm=pair_state[pair_id][
                            "between_sample_relative_motion_bound_mm"
                        ],
                    )
                    for left_id, right_id, pair_id in pair_specs
                }
            evaluated_samples += 1
            for _left_id, _right_id, pair_id in pair_specs:
                measured = phase_cache[phase][pair_id]
                state = pair_state[pair_id]
                clearance = measured["minimum_distance_mm"]
                state["minimum_sampled_clearance_mm"] = min(
                    state["minimum_sampled_clearance_mm"], clearance
                )
                state["minimum_continuous_margin_mm"] = min(
                    state["minimum_continuous_margin_mm"],
                    clearance - state["between_sample_relative_motion_bound_mm"],
                )
                state["maximum_intersection_volume_mm3"] = max(
                    state["maximum_intersection_volume_mm3"],
                    measured["intersection_volume_mm3"],
                )
                if measured["collision"]:
                    state["sampled_collision_count"] += 1
                    if state["first_collision_angle_degrees"] is None:
                        state["first_collision_angle_degrees"] = angle_degrees
    except (CollisionInspectionError, OSError, RuntimeError, TypeError, ValueError) as exc:
        report = _failure_report(
            f"collision kernel could not complete the full cycle: {exc}",
            valve_train_present=validated_config.valve_train_present,
        )
        report["evaluated_sample_count"] = evaluated_samples
        return report

    pair_results = []
    sampled_collision = False
    unresolved_interval = False
    for _left_id, _right_id, pair_id in pair_specs:
        state = pair_state[pair_id]
        if state["sampled_collision_count"]:
            status: Verdict = "verified_wrong"
            sampled_collision = True
        elif state["minimum_continuous_margin_mm"] <= 0.0:
            status = "not_verifiable"
            unresolved_interval = True
        else:
            status = "verified_correct"
        state["status"] = status
        pair_results.append(state)

    piston_box = base["piston"].BoundingBox()
    crown_offset_from_pin = float(piston_box.zmax) - validated_config.piston_pin_axis_height_mm
    tdc_pin_z = validated_config.crank_throw_mm + validated_config.rod_length_mm
    crown_z_at_tdc = tdc_pin_z + crown_offset_from_pin
    measured_deck_clearance = validated_config.cylinder_deck_z_mm - crown_z_at_tdc
    deck_ok = measured_deck_clearance >= validated_config.minimum_deck_clearance_mm
    deck_check: dict[str, Any] = {
        "check_id": "piston_crown_vs_cylinder_deck_at_tdc",
        "required": True,
        "status": "verified_correct" if deck_ok else "verified_wrong",
        "tdc_angles_degrees": [0, 360, 720],
        "piston_crown_z_mm": crown_z_at_tdc,
        "cylinder_deck_z_mm": validated_config.cylinder_deck_z_mm,
        "measured_deck_clearance_mm": measured_deck_clearance,
        "minimum_deck_clearance_mm": validated_config.minimum_deck_clearance_mm,
        "margin_mm": measured_deck_clearance - validated_config.minimum_deck_clearance_mm,
        "extremum_basis": "analytic slider maximum occurs at crank angles 0, 360, and 720 degrees",
    }
    sweep_status: Verdict
    if sampled_collision:
        sweep_status = "verified_wrong"
    elif unresolved_interval:
        sweep_status = "not_verifiable"
    else:
        sweep_status = "verified_correct"
    closure_tolerance_mm = 1e-9
    kinematics_ok = maximum_rod_closure_residual_mm <= closure_tolerance_mm
    kinematics_check: dict[str, Any] = {
        "check_id": "slider_crank_kinematic_closure",
        "required": True,
        "status": "verified_correct" if kinematics_ok else "not_verifiable",
        "crank_revolutions": CYCLE_DEGREES / 360.0,
        "crank_throw_mm": validated_config.crank_throw_mm,
        "rod_length_mm": validated_config.rod_length_mm,
        "wrist_pin_min_z_mm": minimum_pin_z_mm,
        "wrist_pin_max_z_mm": maximum_pin_z_mm,
        "piston_stroke_mm": maximum_pin_z_mm - minimum_pin_z_mm,
        "maximum_rod_length_closure_residual_mm": maximum_rod_closure_residual_mm,
        "closure_tolerance_mm": closure_tolerance_mm,
        "motion": (
            "crank and rod big-end rotate about +X; rod small-end, wrist pin, and piston "
            "translate on the Z-axis"
        ),
    }
    sweep_check = {
        "check_id": "full_cycle_swept_interference",
        "required": True,
        "status": sweep_status,
        "evaluated_sample_count": evaluated_samples,
        "unique_periodic_pose_count": len(phase_cache),
        "pair_count": len(pair_results),
        "continuous_certificate": (
            "sampled clearance lower bound minus rigid-body point-displacement bound"
        ),
    }
    valve_check = _verify_valve_overlap(base, validated_config)
    checks = [kinematics_check, sweep_check, deck_check, valve_check]
    required_statuses = [check["status"] for check in checks if check["required"]]
    verdict = _aggregate_verdict(required_statuses)
    return {
        "contract_version": CONTRACT_VERSION,
        "kind": "slider_crank_motion_sweep",
        "verdict": verdict,
        "ok": verdict == "verified_correct",
        "cycle_degrees": CYCLE_DEGREES,
        "step_degrees": STEP_DEGREES,
        "sample_count": SAMPLE_COUNT,
        "evaluated_sample_count": evaluated_samples,
        "sample_interval_degrees": STEP_DEGREES,
        "worst_case_angular_gap_degrees": WORST_CASE_ANGULAR_GAP_DEGREES,
        "angular_coverage": {
            "start_degrees": 0,
            "end_degrees": CYCLE_DEGREES,
            "endpoint_inclusive": True,
        },
        "resolution_justification": (
            "Five-degree samples cap the nearest-sample angular gap at 2.5 degrees; "
            "clear is certified only when every exact distance or conservative sampled "
            "clearance lower bound exceeds a motion bound across that gap."
        ),
        "motion_bounds_mm": motion_bounds,
        "checks": checks,
        "pair_results": pair_results,
    }


__all__ = [
    "CONTRACT_VERSION",
    "CYCLE_DEGREES",
    "SAMPLE_COUNT",
    "STEP_DEGREES",
    "VALVE_OVERLAP_STEP_DEGREES",
    "WORST_CASE_ANGULAR_GAP_DEGREES",
    "SliderCrankSweepConfig",
    "ValveTrainSweepConfig",
    "Verdict",
    "verify_slider_crank_step_files",
]
