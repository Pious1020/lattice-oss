"""Conservative insertion-path and captured-bore assemblability verification.

The verifier delegates every distance and overlap decision to
:mod:`cad_runner.collision_inspector`.  It proves straight-line and fixed-axis
rotational paths continuously using a displacement bound between exact samples.
Paths that cannot be certified at the configured subdivision depth remain
``not_verifiable``.  A separate geometry-witnessed captured-bore check can prove
that a one-piece ring cannot be installed over a journal trapped between two
one-piece blocking webs.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import cadquery as cq

from cad_runner.collision_inspector import (
    CollisionInspectionError,
    check_forbidden_zone_clashes,
    load_step_shape,
)
from cad_runner.motion_sweep import Verdict

CONTRACT_VERSION = "lattice.assemblability/1"
PathVerdict = Literal["verified_correct", "verified_wrong", "not_verifiable"]
_MAX_PARTS = 64
_MAX_PATHS_PER_UNIT = 32
_MAX_SUBDIVISION_DEPTH = 16
_DEFAULT_SUBDIVISION_DEPTH = 10
_DEFAULT_VOLUME_TOLERANCE_MM3 = 1.0e-7
_DEFAULT_LINEAR_TOLERANCE_MM = 1.0e-6


class AssemblabilityError(ValueError):
    """The assemblability contract or bound geometry is invalid."""


def _finite_number(
    value: object,
    *,
    field: str,
    minimum: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AssemblabilityError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise AssemblabilityError(f"{field} must be a finite number")
    if minimum is not None and result < minimum:
        raise AssemblabilityError(f"{field} must be at least {minimum:g}")
    if strictly_positive and result <= 0.0:
        raise AssemblabilityError(f"{field} must be greater than zero")
    return result


def _vector(value: object, *, field: str) -> tuple[float, float, float]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 3:
        raise AssemblabilityError(f"{field} must have three components")
    return tuple(
        _finite_number(item, field=f"{field}[{index}]") for index, item in enumerate(value)
    )


def _unit(value: object, *, field: str) -> tuple[float, float, float]:
    vector = _vector(value, field=field)
    magnitude = math.sqrt(sum(item * item for item in vector))
    if magnitude <= 1.0e-12:
        raise AssemblabilityError(f"{field} must be non-zero")
    return tuple(item / magnitude for item in vector)


def _identifier(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128 or "\x00" in value:
        raise AssemblabilityError(f"{field} must be a non-empty bounded string")
    return value


def _copy_shape(shape: object, *, field: str):
    copier = getattr(shape, "copy", None)
    if not callable(copier):
        raise AssemblabilityError(f"{field} cannot be copied")
    try:
        return copier()
    except Exception as exc:
        raise AssemblabilityError(f"{field} cannot be copied") from exc


def _pose_shape(shape: object, pose: object, *, field: str):
    if pose is None:
        return _copy_shape(shape, field=field)
    if not isinstance(pose, Mapping):
        raise AssemblabilityError(f"{field} must be a mapping")
    result = _copy_shape(shape, field=field)
    rotations = pose.get("rotations", ())
    if not isinstance(rotations, Sequence) or isinstance(rotations, (str, bytes)):
        raise AssemblabilityError(f"{field}.rotations must be a sequence")
    try:
        for index, rotation in enumerate(rotations):
            if not isinstance(rotation, Mapping):
                raise AssemblabilityError(f"{field}.rotations[{index}] must be a mapping")
            origin = _vector(
                rotation.get("origin_mm", (0.0, 0.0, 0.0)),
                field=f"{field}.rotations[{index}].origin_mm",
            )
            axis = _unit(
                rotation.get("axis", (0.0, 0.0, 1.0)),
                field=f"{field}.rotations[{index}].axis",
            )
            angle = _finite_number(
                rotation.get("angle_deg"),
                field=f"{field}.rotations[{index}].angle_deg",
            )
            result = result.rotate(
                origin, tuple(a + b for a, b in zip(origin, axis, strict=True)), angle
            )
        translation = _vector(
            pose.get("translation_mm", (0.0, 0.0, 0.0)),
            field=f"{field}.translation_mm",
        )
        return result.translate(translation)
    except AssemblabilityError:
        raise
    except Exception as exc:
        raise AssemblabilityError(f"{field} cannot be applied to geometry") from exc


def _path_shape(final_shape: object, path: Mapping[str, Any], t: float, *, field: str):
    result = _copy_shape(final_shape, field=field)
    kind = path["kind"]
    try:
        if kind == "linear":
            offset = path["start_offset_mm"]
            return result.translate(tuple((1.0 - t) * item for item in offset))
        angle = (1.0 - t) * path["start_angle_deg"]
        origin = path["axis_point_mm"]
        axis = path["axis_direction"]
        return result.rotate(origin, tuple(a + b for a, b in zip(origin, axis, strict=True)), angle)
    except Exception as exc:
        raise AssemblabilityError(f"{field} cannot transform geometry") from exc


def _axis_radius_mm(shape: object, point: Sequence[float], direction: Sequence[float]) -> float:
    try:
        box = shape.BoundingBox()
        radius = 0.0
        for x in (float(box.xmin), float(box.xmax)):
            for y in (float(box.ymin), float(box.ymax)):
                for z in (float(box.zmin), float(box.zmax)):
                    relative = (x - point[0], y - point[1], z - point[2])
                    projection = sum(a * b for a, b in zip(relative, direction, strict=True))
                    radial = tuple(
                        value - projection * axis
                        for value, axis in zip(relative, direction, strict=True)
                    )
                    radius = max(radius, math.sqrt(sum(value * value for value in radial)))
        return radius
    except Exception as exc:
        raise AssemblabilityError("rotational path radius cannot be bounded") from exc


def _path_motion_bound_mm(
    final_shapes: Mapping[str, object],
    path: Mapping[str, Any],
    t0: float,
    t1: float,
) -> float:
    if path["kind"] == "linear":
        length = math.sqrt(sum(item * item for item in path["start_offset_mm"]))
        return length * (t1 - t0) / 2.0
    angle = abs(path["start_angle_deg"]) * (t1 - t0) / 2.0
    radius = max(
        _axis_radius_mm(shape, path["axis_point_mm"], path["axis_direction"])
        for shape in final_shapes.values()
    )
    return 2.0 * radius * math.sin(math.radians(angle) / 2.0)


def _normalise_path(value: object, *, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise AssemblabilityError(f"{field} must be a mapping")
    path_id = _identifier(value.get("id"), field=f"{field}.id")
    raw_contacts = value.get("allowed_final_contacts", ())
    if not isinstance(raw_contacts, Sequence) or isinstance(raw_contacts, (str, bytes)):
        raise AssemblabilityError(f"{field}.allowed_final_contacts must be a sequence")
    allowed_contacts = []
    for index, raw_contact in enumerate(raw_contacts):
        if isinstance(raw_contact, Mapping):
            moving_id = raw_contact.get("moving_part_id")
            obstacle_id = raw_contact.get("obstacle_part_id")
        elif (
            isinstance(raw_contact, Sequence)
            and not isinstance(raw_contact, (str, bytes))
            and len(raw_contact) == 2
        ):
            moving_id, obstacle_id = raw_contact
        else:
            raise AssemblabilityError(
                f"{field}.allowed_final_contacts[{index}] must identify two parts"
            )
        allowed_contacts.append(
            (
                _identifier(
                    moving_id,
                    field=f"{field}.allowed_final_contacts[{index}].moving_part_id",
                ),
                _identifier(
                    obstacle_id,
                    field=f"{field}.allowed_final_contacts[{index}].obstacle_part_id",
                ),
            )
        )
    if len(set(allowed_contacts)) != len(allowed_contacts):
        raise AssemblabilityError(f"{field}.allowed_final_contacts contains duplicates")
    kind = str(value.get("kind", ""))
    if kind == "linear":
        offset = _vector(value.get("start_offset_mm"), field=f"{field}.start_offset_mm")
        if math.sqrt(sum(item * item for item in offset)) <= 1.0e-12:
            raise AssemblabilityError(f"{field}.start_offset_mm must be non-zero")
        return {
            "id": path_id,
            "kind": kind,
            "start_offset_mm": offset,
            "allowed_final_contacts": tuple(allowed_contacts),
        }
    if kind == "rotation":
        if allowed_contacts:
            raise AssemblabilityError(
                f"{field}.allowed_final_contacts is supported only for linear paths"
            )
        angle = _finite_number(value.get("start_angle_deg"), field=f"{field}.start_angle_deg")
        if abs(angle) <= 1.0e-12 or abs(angle) > 360.0:
            raise AssemblabilityError(f"{field}.start_angle_deg must be non-zero and at most 360")
        return {
            "id": path_id,
            "kind": kind,
            "start_angle_deg": angle,
            "axis_point_mm": _vector(
                value.get("axis_point_mm", (0.0, 0.0, 0.0)),
                field=f"{field}.axis_point_mm",
            ),
            "axis_direction": _unit(value.get("axis_direction"), field=f"{field}.axis_direction"),
        }
    raise AssemblabilityError(f"{field}.kind must be linear or rotation")


def _inspect_pose(
    moving: Mapping[str, object],
    obstacles: Mapping[str, object],
    *,
    volume_tolerance_mm3: float,
    ignored_pairs: frozenset[tuple[str, str]] = frozenset(),
) -> dict[str, Any]:
    collisions: list[dict[str, Any]] = []
    minimum_distance = math.inf
    pair_count = 0
    for moving_id, moving_shape in sorted(moving.items()):
        checked_obstacles = {
            obstacle_id: obstacle
            for obstacle_id, obstacle in obstacles.items()
            if (moving_id, obstacle_id) not in ignored_pairs
        }
        if not checked_obstacles:
            continue
        inspection = check_forbidden_zone_clashes(
            moving_shape,
            checked_obstacles,
            volume_tolerance_mm3=volume_tolerance_mm3,
        )
        for result in inspection["results"]:
            pair_count += 1
            distance = result["minimum_distance_mm"]
            if distance is None:
                distance = result["aabb_separation_lower_bound_mm"]
            minimum_distance = min(minimum_distance, float(distance))
            if result["intersection_volume_mm3"] > volume_tolerance_mm3 or result["contact_only"]:
                collisions.append(
                    {
                        "moving_part_id": moving_id,
                        "obstacle_part_id": result["zone_id"],
                        "intersection_volume_mm3": result["intersection_volume_mm3"],
                        "contact_only": result["contact_only"],
                    }
                )
    return {
        "collision": bool(collisions),
        "collisions": collisions,
        "minimum_distance_mm": (None if math.isinf(minimum_distance) else minimum_distance),
        "pair_count": pair_count,
    }


def _bbox_projection_bounds(shape: object, direction: Sequence[float]) -> tuple[float, float]:
    try:
        box = shape.BoundingBox()
        values = [
            x * direction[0] + y * direction[1] + z * direction[2]
            for x in (float(box.xmin), float(box.xmax))
            for y in (float(box.ymin), float(box.ymax))
            for z in (float(box.zmin), float(box.zmax))
        ]
        return min(values), max(values)
    except Exception as exc:
        raise AssemblabilityError("contact-separation bounds cannot be measured") from exc


def _certified_final_contact_pairs(
    final_shapes: Mapping[str, object],
    obstacles: Mapping[str, object],
    path: Mapping[str, Any],
    *,
    volume_tolerance_mm3: float,
    linear_tolerance_mm: float,
) -> tuple[frozenset[tuple[str, str]], list[dict[str, Any]]]:
    pairs = path.get("allowed_final_contacts", ())
    if not pairs:
        return frozenset(), []
    offset = path["start_offset_mm"]
    length = math.sqrt(sum(value * value for value in offset))
    insertion_direction = tuple(-value / length for value in offset)
    certified: set[tuple[str, str]] = set()
    evidence: list[dict[str, Any]] = []
    for moving_id, obstacle_id in pairs:
        if moving_id not in final_shapes or obstacle_id not in obstacles:
            raise AssemblabilityError(
                f"allowed final contact {moving_id!r}/{obstacle_id!r} is not in this path state"
            )
        moving = final_shapes[moving_id]
        obstacle = obstacles[obstacle_id]
        final_result = check_forbidden_zone_clashes(
            moving,
            {obstacle_id: obstacle},
            volume_tolerance_mm3=volume_tolerance_mm3,
        )["results"][0]
        moving_min, moving_max = _bbox_projection_bounds(moving, insertion_direction)
        obstacle_min, _obstacle_max = _bbox_projection_bounds(obstacle, insertion_direction)
        gap = obstacle_min - moving_max
        halfspace_separates = gap >= -linear_tolerance_mm
        no_penetration = final_result["intersection_volume_mm3"] <= volume_tolerance_mm3
        is_certified = halfspace_separates and no_penetration
        if is_certified:
            certified.add((moving_id, obstacle_id))
        evidence.append(
            {
                "moving_part_id": moving_id,
                "obstacle_part_id": obstacle_id,
                "status": "verified_correct" if is_certified else "not_verifiable",
                "final_intersection_volume_mm3": final_result["intersection_volume_mm3"],
                "final_contact_only": final_result["contact_only"],
                "separating_halfspace_gap_mm": gap,
                "proof": (
                    "final shapes occupy separated projection halfspaces and the "
                    "linear start offset moves the contact pair farther apart"
                ),
            }
        )
    return frozenset(certified), evidence


def verify_insertion_path(
    final_shapes: Mapping[str, object],
    obstacles: Mapping[str, object],
    path: Mapping[str, Any],
    *,
    max_subdivision_depth: int = _DEFAULT_SUBDIVISION_DEPTH,
    volume_tolerance_mm3: float = _DEFAULT_VOLUME_TOLERANCE_MM3,
    linear_tolerance_mm: float = _DEFAULT_LINEAR_TOLERANCE_MM,
) -> dict[str, Any]:
    """Continuously certify one translation or fixed-axis rotation insertion path."""

    if not final_shapes:
        raise AssemblabilityError("final_shapes must not be empty")
    if isinstance(max_subdivision_depth, bool) or not isinstance(max_subdivision_depth, int):
        raise AssemblabilityError("max_subdivision_depth must be an integer")
    if not 0 <= max_subdivision_depth <= _MAX_SUBDIVISION_DEPTH:
        raise AssemblabilityError(
            f"max_subdivision_depth must be between 0 and {_MAX_SUBDIVISION_DEPTH}"
        )
    normalised = _normalise_path(path, field="path")
    tolerance = _finite_number(
        volume_tolerance_mm3,
        field="volume_tolerance_mm3",
        minimum=0.0,
    )
    linear_tolerance = _finite_number(
        linear_tolerance_mm,
        field="linear_tolerance_mm",
        minimum=0.0,
    )
    ignored_pairs, final_contact_evidence = _certified_final_contact_pairs(
        final_shapes,
        obstacles,
        normalised,
        volume_tolerance_mm3=tolerance,
        linear_tolerance_mm=linear_tolerance,
    )
    sample_count = 0
    minimum_distance = math.inf
    collision_witness: dict[str, Any] | None = None
    unresolved: list[dict[str, float]] = []

    def evaluate(t: float) -> dict[str, Any]:
        nonlocal sample_count, minimum_distance, collision_witness
        moving = {
            part_id: _path_shape(shape, normalised, t, field=f"path part {part_id!r}")
            for part_id, shape in final_shapes.items()
        }
        result = _inspect_pose(
            moving,
            obstacles,
            volume_tolerance_mm3=tolerance,
            ignored_pairs=ignored_pairs,
        )
        sample_count += 1
        if result["minimum_distance_mm"] is not None:
            minimum_distance = min(minimum_distance, result["minimum_distance_mm"])
        if result["collision"] and collision_witness is None:
            collision_witness = {"path_parameter": t, **result}
        return result

    start = evaluate(0.0)
    final = evaluate(1.0)
    if start["collision"] or final["collision"]:
        return {
            "path_id": normalised["id"],
            "path_kind": normalised["kind"],
            "status": "verified_wrong",
            "reason": "an exact endpoint pose collides with an installed obstacle",
            "sample_count": sample_count,
            "collision_witness": collision_witness,
            "minimum_sampled_distance_mm": (
                None if math.isinf(minimum_distance) else minimum_distance
            ),
            "continuous_certification": "exact_collision_inspector",
            "allowed_final_contact_evidence": final_contact_evidence,
        }

    def certify(t0: float, t1: float, depth: int) -> bool:
        midpoint = (t0 + t1) / 2.0
        result = evaluate(midpoint)
        if result["collision"]:
            return False
        bound = _path_motion_bound_mm(final_shapes, normalised, t0, t1)
        distance = result["minimum_distance_mm"]
        if distance is None or distance > bound + linear_tolerance:
            return True
        if depth >= max_subdivision_depth:
            unresolved.append(
                {
                    "start_parameter": t0,
                    "end_parameter": t1,
                    "midpoint_distance_mm": distance,
                    "motion_bound_mm": bound,
                }
            )
            return False
        left = certify(t0, midpoint, depth + 1)
        right = certify(midpoint, t1, depth + 1)
        return left and right

    certified = certify(0.0, 1.0, 0)
    if collision_witness is not None:
        status: PathVerdict = "verified_wrong"
        reason = "an exact sampled pose collides with an installed obstacle"
    elif certified:
        status = "verified_correct"
        reason = "every interval has an exact-distance margin greater than its motion bound"
    else:
        status = "not_verifiable"
        reason = "one or more between-sample intervals could not be continuously certified"
    return {
        "path_id": normalised["id"],
        "path_kind": normalised["kind"],
        "status": status,
        "reason": reason,
        "sample_count": sample_count,
        "collision_witness": collision_witness,
        "minimum_sampled_distance_mm": (None if math.isinf(minimum_distance) else minimum_distance),
        "unresolved_intervals": unresolved[:32],
        "continuous_certification": ("exact_collision_inspector_plus_rigid_motion_lipschitz_bound"),
        "allowed_final_contact_evidence": final_contact_evidence,
    }


def _probe_cylinder(
    *,
    axis_point: Sequence[float],
    axis_direction: Sequence[float],
    start_offset_mm: float,
    length_mm: float,
    outer_radius_mm: float,
    inner_radius_mm: float = 0.0,
):
    origin = tuple(
        point + start_offset_mm * axis
        for point, axis in zip(axis_point, axis_direction, strict=True)
    )
    plane = cq.Plane(origin=origin, normal=axis_direction)
    workplane = cq.Workplane(plane).circle(outer_radius_mm)
    if inner_radius_mm > 0.0:
        workplane = workplane.circle(inner_radius_mm)
    return workplane.extrude(length_mm, combine=False).val()


def _contained_probe_evidence(
    probe: object,
    target: object,
    *,
    volume_tolerance_mm3: float,
) -> dict[str, Any]:
    probe_volume = float(probe.Volume())
    result = check_forbidden_zone_clashes(
        probe,
        {"target": target},
        volume_tolerance_mm3=volume_tolerance_mm3,
    )["results"][0]
    intersection = float(result["intersection_volume_mm3"])
    missing = max(0.0, probe_volume - intersection)
    return {
        "probe_volume_mm3": probe_volume,
        "contained_volume_mm3": intersection,
        "missing_volume_mm3": missing,
        "fully_contained": missing <= volume_tolerance_mm3,
    }


def verify_closed_bore_capture(
    final_shapes: Mapping[str, object],
    constraint: Mapping[str, Any],
    *,
    volume_tolerance_mm3: float = _DEFAULT_VOLUME_TOLERANCE_MM3,
) -> dict[str, Any]:
    """Prove a one-piece closed ring is topologically trapped on a one-piece shaft."""

    if not isinstance(constraint, Mapping):
        raise AssemblabilityError("capture constraint must be a mapping")
    constraint_id = _identifier(constraint.get("id"), field="capture.id")
    ring_id = _identifier(constraint.get("ring_part_id"), field="capture.ring_part_id")
    shaft_id = _identifier(constraint.get("shaft_part_id"), field="capture.shaft_part_id")
    if ring_id not in final_shapes or shaft_id not in final_shapes:
        raise AssemblabilityError(f"capture {constraint_id!r} references an unknown part")
    ring = final_shapes[ring_id]
    shaft = final_shapes[shaft_id]
    axis_point = _vector(constraint.get("axis_point_mm"), field="capture.axis_point_mm")
    axis = _unit(constraint.get("axis_direction"), field="capture.axis_direction")
    bore_diameter = _finite_number(
        constraint.get("bore_diameter_mm"),
        field="capture.bore_diameter_mm",
        strictly_positive=True,
    )
    closure_outer = _finite_number(
        constraint.get("closure_outer_diameter_mm"),
        field="capture.closure_outer_diameter_mm",
        strictly_positive=True,
    )
    blocker_outer = _finite_number(
        constraint.get("blocker_outer_diameter_mm"),
        field="capture.blocker_outer_diameter_mm",
        strictly_positive=True,
    )
    journal_probe = _finite_number(
        constraint.get("journal_probe_diameter_mm"),
        field="capture.journal_probe_diameter_mm",
        strictly_positive=True,
    )
    closure_thickness = _finite_number(
        constraint.get("closure_probe_thickness_mm", 0.5),
        field="capture.closure_probe_thickness_mm",
        strictly_positive=True,
    )
    blocker_thickness = _finite_number(
        constraint.get("blocker_probe_thickness_mm", 0.5),
        field="capture.blocker_probe_thickness_mm",
        strictly_positive=True,
    )
    blocker_offsets_raw = constraint.get("blocker_offsets_mm")
    journal_span_raw = constraint.get("journal_span_offsets_mm")
    if (
        not isinstance(blocker_offsets_raw, Sequence)
        or isinstance(blocker_offsets_raw, (str, bytes))
        or len(blocker_offsets_raw) != 2
    ):
        raise AssemblabilityError("capture.blocker_offsets_mm must contain two values")
    if (
        not isinstance(journal_span_raw, Sequence)
        or isinstance(journal_span_raw, (str, bytes))
        or len(journal_span_raw) != 2
    ):
        raise AssemblabilityError("capture.journal_span_offsets_mm must contain two values")
    blocker_offsets = tuple(
        _finite_number(value, field=f"capture.blocker_offsets_mm[{index}]")
        for index, value in enumerate(blocker_offsets_raw)
    )
    journal_span = tuple(
        _finite_number(value, field=f"capture.journal_span_offsets_mm[{index}]")
        for index, value in enumerate(journal_span_raw)
    )
    if not blocker_offsets[0] < journal_span[0] < journal_span[1] < blocker_offsets[1]:
        raise AssemblabilityError(
            "capture offsets must order left blocker, journal span, right blocker"
        )
    if not bore_diameter < closure_outer or not bore_diameter < blocker_outer:
        raise AssemblabilityError("capture annular probe diameters must exceed the bore")
    if journal_probe >= bore_diameter:
        raise AssemblabilityError("capture journal probe must fit inside the bore")
    tolerance = _finite_number(
        volume_tolerance_mm3,
        field="volume_tolerance_mm3",
        minimum=0.0,
    )

    closure = _probe_cylinder(
        axis_point=axis_point,
        axis_direction=axis,
        start_offset_mm=-closure_thickness / 2.0,
        length_mm=closure_thickness,
        inner_radius_mm=bore_diameter / 2.0,
        outer_radius_mm=closure_outer / 2.0,
    )
    closure_evidence = _contained_probe_evidence(
        closure,
        ring,
        volume_tolerance_mm3=tolerance,
    )
    blockers = []
    for offset in blocker_offsets:
        probe = _probe_cylinder(
            axis_point=axis_point,
            axis_direction=axis,
            start_offset_mm=offset - blocker_thickness / 2.0,
            length_mm=blocker_thickness,
            inner_radius_mm=bore_diameter / 2.0,
            outer_radius_mm=blocker_outer / 2.0,
        )
        blockers.append(
            {
                "axis_offset_mm": offset,
                **_contained_probe_evidence(
                    probe,
                    shaft,
                    volume_tolerance_mm3=tolerance,
                ),
            }
        )
    journal_core = _probe_cylinder(
        axis_point=axis_point,
        axis_direction=axis,
        start_offset_mm=journal_span[0],
        length_mm=journal_span[1] - journal_span[0],
        outer_radius_mm=journal_probe / 2.0,
    )
    journal_evidence = _contained_probe_evidence(
        journal_core,
        shaft,
        volume_tolerance_mm3=tolerance,
    )
    ring_solid_count = len(ring.Solids())
    shaft_solid_count = len(shaft.Solids())
    captured = (
        ring_solid_count == 1
        and shaft_solid_count == 1
        and closure_evidence["fully_contained"]
        and journal_evidence["fully_contained"]
        and all(item["fully_contained"] for item in blockers)
    )
    return {
        "constraint_id": constraint_id,
        "status": "verified_wrong" if captured else "not_verifiable",
        "reason": (
            "a one-piece closed annular band encircles a continuous one-piece journal "
            "whose two ends have full annular blockers larger than the bore"
            if captured
            else "the required closed-ring and two-blocker topology was not fully witnessed"
        ),
        "ring_part_id": ring_id,
        "shaft_part_id": shaft_id,
        "ring_solid_count": ring_solid_count,
        "shaft_solid_count": shaft_solid_count,
        "closure_band": closure_evidence,
        "journal_core": journal_evidence,
        "blocking_bands": blockers,
        "proof_scope": "rigid one-piece parts; separation requires material intersection",
    }


def _normalise_units(plan: Mapping[str, Any], part_ids: set[str]) -> list[dict[str, Any]]:
    raw_units = plan.get("install_units", ())
    if not isinstance(raw_units, Sequence) or isinstance(raw_units, (str, bytes)):
        raise AssemblabilityError("plan.install_units must be a sequence")
    units: list[dict[str, Any]] = []
    seen_units: set[str] = set()
    assigned_parts: set[str] = set()
    for index, raw in enumerate(raw_units):
        if not isinstance(raw, Mapping):
            raise AssemblabilityError(f"plan.install_units[{index}] must be a mapping")
        unit_id = _identifier(raw.get("id"), field=f"plan.install_units[{index}].id")
        if unit_id in seen_units:
            raise AssemblabilityError(f"duplicate install unit {unit_id!r}")
        seen_units.add(unit_id)
        raw_part_ids = raw.get("part_ids")
        if not isinstance(raw_part_ids, Sequence) or isinstance(raw_part_ids, (str, bytes)):
            raise AssemblabilityError(f"install unit {unit_id!r} part_ids must be a sequence")
        unit_parts = tuple(
            _identifier(value, field=f"install unit {unit_id!r} part_ids") for value in raw_part_ids
        )
        if not unit_parts or len(set(unit_parts)) != len(unit_parts):
            raise AssemblabilityError(
                f"install unit {unit_id!r} part_ids must be unique and non-empty"
            )
        unknown = set(unit_parts) - part_ids
        overlap = set(unit_parts) & assigned_parts
        if unknown:
            raise AssemblabilityError(
                f"install unit {unit_id!r} references unknown parts {sorted(unknown)}"
            )
        if overlap:
            raise AssemblabilityError(
                f"parts assigned to multiple install units: {sorted(overlap)}"
            )
        assigned_parts.update(unit_parts)
        raw_paths = raw.get("candidate_paths", ())
        if (
            not isinstance(raw_paths, Sequence)
            or isinstance(raw_paths, (str, bytes))
            or len(raw_paths) > _MAX_PATHS_PER_UNIT
        ):
            raise AssemblabilityError(f"install unit {unit_id!r} candidate_paths is invalid")
        paths = [
            _normalise_path(value, field=f"install unit {unit_id!r} path[{path_index}]")
            for path_index, value in enumerate(raw_paths)
        ]
        raw_requires = raw.get("requires", ())
        if not isinstance(raw_requires, Sequence) or isinstance(raw_requires, (str, bytes)):
            raise AssemblabilityError(f"install unit {unit_id!r} requires must be a sequence")
        units.append(
            {
                "id": unit_id,
                "part_ids": unit_parts,
                "candidate_paths": paths,
                "requires": tuple(
                    _identifier(value, field=f"install unit {unit_id!r} requires")
                    for value in raw_requires
                ),
            }
        )
    for unit in units:
        unknown = set(unit["requires"]) - seen_units
        if unknown:
            raise AssemblabilityError(
                f"install unit {unit['id']!r} requires unknown units {sorted(unknown)}"
            )
    return units


def verify_assemblability(
    shapes: Mapping[str, object],
    plan: Mapping[str, Any],
) -> dict[str, Any]:
    """Verify captured interfaces and search supplied insertion paths for an order."""

    if not isinstance(shapes, Mapping) or not shapes or len(shapes) > _MAX_PARTS:
        raise AssemblabilityError(f"shapes must contain between 1 and {_MAX_PARTS} parts")
    if not isinstance(plan, Mapping):
        raise AssemblabilityError("plan must be a mapping")
    part_ids = {_identifier(key, field="shape id") for key in shapes}
    poses = plan.get("final_poses", {})
    if not isinstance(poses, Mapping):
        raise AssemblabilityError("plan.final_poses must be a mapping")
    unknown_poses = set(poses) - part_ids
    if unknown_poses:
        raise AssemblabilityError(
            f"plan.final_poses references unknown parts {sorted(unknown_poses)}"
        )
    final_shapes = {
        part_id: _pose_shape(shape, poses.get(part_id), field=f"final pose {part_id!r}")
        for part_id, shape in shapes.items()
    }
    initial_raw = plan.get("initially_installed", ())
    if not isinstance(initial_raw, Sequence) or isinstance(initial_raw, (str, bytes)):
        raise AssemblabilityError("plan.initially_installed must be a sequence")
    initially_installed = {
        _identifier(value, field="plan.initially_installed") for value in initial_raw
    }
    if not initially_installed <= part_ids:
        raise AssemblabilityError("plan.initially_installed references unknown parts")
    units = _normalise_units(plan, part_ids)
    unit_by_id = {unit["id"]: unit for unit in units}
    assigned_parts = {part_id for unit in units for part_id in unit["part_ids"]}
    duplicated_initial = assigned_parts & initially_installed
    if duplicated_initial:
        raise AssemblabilityError(
            f"initially installed parts cannot also be install units: {sorted(duplicated_initial)}"
        )
    unplanned_parts = part_ids - initially_installed - assigned_parts
    if unplanned_parts:
        raise AssemblabilityError(
            f"every non-initial part requires an install unit: {sorted(unplanned_parts)}"
        )
    max_depth = plan.get("max_subdivision_depth", _DEFAULT_SUBDIVISION_DEPTH)
    if isinstance(max_depth, bool) or not isinstance(max_depth, int):
        raise AssemblabilityError("plan.max_subdivision_depth must be an integer")
    volume_tolerance = _finite_number(
        plan.get("volume_tolerance_mm3", _DEFAULT_VOLUME_TOLERANCE_MM3),
        field="plan.volume_tolerance_mm3",
        minimum=0.0,
    )

    capture_results = []
    raw_constraints = plan.get("capture_constraints", ())
    if not isinstance(raw_constraints, Sequence) or isinstance(raw_constraints, (str, bytes)):
        raise AssemblabilityError("plan.capture_constraints must be a sequence")
    for constraint in raw_constraints:
        capture_results.append(
            verify_closed_bore_capture(
                final_shapes,
                constraint,
                volume_tolerance_mm3=volume_tolerance,
            )
        )

    path_cache: dict[tuple[str, str, tuple[str, ...]], dict[str, Any]] = {}
    successful_sequences: list[list[dict[str, str]]] = []
    unresolved_seen = False

    def installed_part_ids(installed_units: frozenset[str]) -> set[str]:
        result = set(initially_installed)
        for unit_id in installed_units:
            result.update(unit_by_id[unit_id]["part_ids"])
        return result

    def search(installed_units: frozenset[str], sequence: list[dict[str, str]]) -> None:
        nonlocal unresolved_seen
        if len(successful_sequences) >= 64:
            return
        if len(installed_units) == len(units):
            successful_sequences.append(list(sequence))
            return
        obstacles_ids = installed_part_ids(installed_units)
        for unit in units:
            if unit["id"] in installed_units or not set(unit["requires"]) <= installed_units:
                continue
            moving_ids = set(unit["part_ids"])
            obstacles = {
                part_id: final_shapes[part_id] for part_id in sorted(obstacles_ids - moving_ids)
            }
            moving = {part_id: final_shapes[part_id] for part_id in unit["part_ids"]}
            if not unit["candidate_paths"]:
                unresolved_seen = True
                continue
            for path in unit["candidate_paths"]:
                cache_key = (unit["id"], path["id"], tuple(sorted(obstacles)))
                result = path_cache.get(cache_key)
                if result is None:
                    result = {
                        **verify_insertion_path(
                            moving,
                            obstacles,
                            path,
                            max_subdivision_depth=max_depth,
                            volume_tolerance_mm3=volume_tolerance,
                        ),
                        "unit_id": unit["id"],
                        "moving_part_ids": sorted(moving),
                        "obstacle_part_ids": sorted(obstacles),
                    }
                    path_cache[cache_key] = result
                if result["status"] == "not_verifiable":
                    unresolved_seen = True
                if result["status"] == "verified_correct":
                    search(
                        installed_units | {unit["id"]},
                        [*sequence, {"unit_id": unit["id"], "path_id": path["id"]}],
                    )

    search(frozenset(), [])
    captured_wrong = [item for item in capture_results if item["status"] == "verified_wrong"]
    if captured_wrong:
        verdict: Verdict = "verified_wrong"
        reason = "one or more geometry-witnessed interfaces are topologically captured"
    elif successful_sequences:
        verdict = "verified_correct"
        reason = "at least one continuously certified insertion sequence exists"
    else:
        verdict = "not_verifiable"
        reason = (
            "no supplied sequence was certified; sampled path failures do not exclude "
            "an undeclared complex path"
        )

    order_constraints: list[dict[str, str]] = []
    if successful_sequences and len(successful_sequences) < 64:
        unit_ids = sorted(unit_by_id)
        for before in unit_ids:
            for after in unit_ids:
                if before == after:
                    continue
                if all(
                    next(i for i, item in enumerate(sequence) if item["unit_id"] == before)
                    < next(i for i, item in enumerate(sequence) if item["unit_id"] == after)
                    for sequence in successful_sequences
                ):
                    order_constraints.append({"before": before, "after": after})

    path_results = [path_cache[key] for key in sorted(path_cache)]
    raw_coverage = plan.get("coverage_requirements", ())
    if not isinstance(raw_coverage, Sequence) or isinstance(raw_coverage, (str, bytes)):
        raise AssemblabilityError("plan.coverage_requirements must be a sequence")
    coverage_results: list[dict[str, Any]] = []
    seen_coverage: set[str] = set()
    for index, raw_requirement in enumerate(raw_coverage):
        if not isinstance(raw_requirement, Mapping):
            raise AssemblabilityError(f"plan.coverage_requirements[{index}] must be a mapping")
        requirement_id = _identifier(
            raw_requirement.get("id"),
            field=f"plan.coverage_requirements[{index}].id",
        )
        if requirement_id in seen_coverage:
            raise AssemblabilityError(f"duplicate coverage requirement {requirement_id!r}")
        seen_coverage.add(requirement_id)
        raw_required_parts = raw_requirement.get("required_part_ids", ())
        if not isinstance(raw_required_parts, Sequence) or isinstance(
            raw_required_parts, (str, bytes)
        ):
            raise AssemblabilityError(
                f"coverage requirement {requirement_id!r} required_part_ids is invalid"
            )
        required_parts = {
            _identifier(value, field=f"coverage requirement {requirement_id!r} part")
            for value in raw_required_parts
        }
        if not required_parts:
            raise AssemblabilityError(
                f"coverage requirement {requirement_id!r} requires at least one part"
            )
        missing = sorted(required_parts - part_ids)
        capture_matches = [
            item
            for item in capture_results
            if {item["ring_part_id"], item["shaft_part_id"]} <= required_parts
        ]
        relevant_units = [unit for unit in units if set(unit["part_ids"]) & required_parts]
        relevant_unit_ids = {unit["id"] for unit in relevant_units}
        relevant_paths = [item for item in path_results if item["unit_id"] in relevant_unit_ids]
        if missing:
            status: Verdict = "not_verifiable"
            coverage_reason = f"required STEP parts are absent: {missing}"
        elif any(item["status"] == "verified_wrong" for item in capture_matches):
            status = "verified_wrong"
            coverage_reason = "a geometry-witnessed captured interface prevents installation"
        elif successful_sequences and all(
            part in initially_installed
            or any(
                part in unit_by_id[item["unit_id"]]["part_ids"] for item in successful_sequences[0]
            )
            for part in required_parts
        ):
            status = "verified_correct"
            coverage_reason = "the parts occur in a complete certified assembly sequence"
        elif any(item["status"] == "verified_correct" for item in relevant_paths):
            status = "verified_correct"
            coverage_reason = "a continuously certified insertion path exists for the checked unit"
        elif relevant_paths or capture_matches:
            status = "not_verifiable"
            coverage_reason = "checked simple paths did not establish a complete installation"
        else:
            status = "not_attempted"
            coverage_reason = "no path or capture check is configured for these available parts"
        coverage_results.append(
            {
                "case_id": requirement_id,
                "status": status,
                "reason": coverage_reason,
                "required_part_ids": sorted(required_parts),
                "missing_part_ids": missing,
                "capture_constraint_ids": [item["constraint_id"] for item in capture_matches],
                "install_unit_ids": sorted(relevant_unit_ids),
            }
        )

    return {
        "contract_version": CONTRACT_VERSION,
        "verdict": verdict,
        "ok": verdict == "verified_correct",
        "reason": reason,
        "part_ids": sorted(part_ids),
        "initially_installed": sorted(initially_installed),
        "capture_checks": capture_results,
        "path_checks": path_results,
        "coverage_results": coverage_results,
        "successful_sequence_count": len(successful_sequences),
        "assembly_sequence": successful_sequences[0] if successful_sequences else None,
        "required_order_relations": order_constraints,
        "order_search_complete": len(successful_sequences) < 64,
        "unresolved_paths_seen": unresolved_seen,
        "method": (
            "shared exact collision inspector; adaptive continuous rigid-motion bounds; "
            "geometry-contained annular capture witnesses"
        ),
    }


def _sha256_file(path: Path) -> tuple[str, int]:
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest(), len(content)


def verify_assemblability_step_files(
    step_paths: Mapping[str, str | Path | Mapping[str, Any]],
    plan: Mapping[str, Any],
) -> dict[str, Any]:
    """Hash-bind and import STEP files before running :func:`verify_assemblability`.

    A mapping value may contain ``path`` and ``solid_index`` to address one
    independently installable solid from a compound STEP, such as a split rod
    body and cap retained in one artifact.
    """

    if not isinstance(step_paths, Mapping) or not step_paths:
        raise AssemblabilityError("step_paths must be a non-empty mapping")
    expected = plan.get("artifact_sha256", {}) if isinstance(plan, Mapping) else {}
    if not isinstance(expected, Mapping):
        raise AssemblabilityError("plan.artifact_sha256 must be a mapping")
    shapes: dict[str, object] = {}
    bindings: dict[str, dict[str, Any]] = {}
    loaded: dict[Path, tuple[object, str, int]] = {}
    for raw_id, raw_binding in sorted(step_paths.items()):
        part_id = _identifier(raw_id, field="step_paths id")
        solid_index: int | None = None
        if isinstance(raw_binding, Mapping):
            raw_path = raw_binding.get("path")
            solid_index = raw_binding.get("solid_index")
            if isinstance(solid_index, bool) or not isinstance(solid_index, int) or solid_index < 0:
                raise AssemblabilityError(
                    f"step_paths[{part_id!r}].solid_index must be a non-negative integer"
                )
        else:
            raw_path = raw_binding
        if not isinstance(raw_path, (str, Path)):
            raise AssemblabilityError(f"step_paths[{part_id!r}] path is invalid")
        path = Path(raw_path).expanduser().resolve(strict=True)
        if path not in loaded:
            digest, size = _sha256_file(path)
            try:
                loaded[path] = (load_step_shape(path), digest, size)
            except CollisionInspectionError as exc:
                raise AssemblabilityError(
                    f"STEP import failed for part {part_id!r}: {exc}"
                ) from exc
        imported, digest, size = loaded[path]
        declared = expected.get(part_id)
        if declared is not None and declared != digest:
            raise AssemblabilityError(f"STEP digest mismatch for part {part_id!r}")
        source_solids = list(imported.Solids())
        if solid_index is None:
            shapes[part_id] = imported
        elif solid_index >= len(source_solids):
            raise AssemblabilityError(
                f"STEP solid_index {solid_index} is out of range for part {part_id!r}"
            )
        else:
            shapes[part_id] = source_solids[solid_index]
        bindings[part_id] = {
            "path": str(path),
            "sha256": digest,
            "size_bytes": size,
            "solid_index": solid_index,
            "source_solid_count": len(source_solids),
        }
    report = verify_assemblability(shapes, plan)
    return {**report, "artifact_bindings": bindings}


__all__ = [
    "AssemblabilityError",
    "CONTRACT_VERSION",
    "verify_assemblability",
    "verify_assemblability_step_files",
    "verify_closed_bore_capture",
    "verify_insertion_path",
]
