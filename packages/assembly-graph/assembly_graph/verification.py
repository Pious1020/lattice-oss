"""Verifier-owned assembly checks over posed, named body evidence."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from .kinematics import DOFReport, DriveResult, KinematicsResult
from .provenance import (
    EvidenceProvenance,
    EvidenceScope,
    drive_pose_state_sha256,
    pose_state_sha256,
    provenance_problem,
)
from .transform import Pose
from .verdicts import AssemblyVerdict, VerdictStatus

Vec3 = tuple[float, float, float]
Pair = tuple[str, str]


def _pair(pair: Pair) -> Pair:
    if len(pair) != 2 or pair[0] == pair[1]:
        raise ValueError("assembly evidence pair must name two different components")
    return pair


@dataclass(frozen=True, slots=True)
class PosedInterferenceEvidence:
    """Exact boolean-common evidence for two bodies after assembly placement."""

    pair: Pair
    common_volume_mm3: float
    location_mm: Vec3
    body_ids: Pair
    solid_count_pair: tuple[int, int]
    provenance: EvidenceProvenance
    method: str = "exact_boolean_common"

    def __post_init__(self) -> None:
        _pair(self.pair)
        if not math.isfinite(self.common_volume_mm3) or self.common_volume_mm3 < 0.0:
            raise ValueError("common volume must be finite and non-negative")
        if any(not math.isfinite(value) for value in self.location_mm):
            raise ValueError("interference location must be finite")
        if any(count < 1 for count in self.solid_count_pair):
            raise ValueError("interference evidence must include every body's solids")


@dataclass(frozen=True, slots=True)
class MinimumClearanceEvidence:
    pair: Pair
    clearance_mm: float
    location_mm: Vec3
    witness_points_mm: tuple[Vec3, Vec3]
    provenance: EvidenceProvenance
    method: str = "exact_minimum_distance"

    def __post_init__(self) -> None:
        _pair(self.pair)
        if not math.isfinite(self.clearance_mm) or self.clearance_mm < 0.0:
            raise ValueError("clearance must be finite and non-negative")
        if any(not math.isfinite(value) for point in self.witness_points_mm for value in point):
            raise ValueError("clearance witness points must be finite")


@dataclass(frozen=True, slots=True)
class SweptClearanceEvidence:
    pair: Pair
    minimum_clearance_mm: float
    minimum_location_mm: Vec3
    minimum_parameter_deg: float
    parameters_deg: tuple[float, ...]
    witness_points_mm: tuple[Vec3, Vec3]
    provenance: EvidenceProvenance
    method: str = "sampled_full_cycle_clearance"

    def __post_init__(self) -> None:
        _pair(self.pair)
        if not math.isfinite(self.minimum_clearance_mm) or self.minimum_clearance_mm < 0.0:
            raise ValueError("swept clearance must be finite and non-negative")
        if len(self.parameters_deg) < 2:
            raise ValueError("swept clearance requires at least two samples")
        if any(not math.isfinite(value) for value in self.parameters_deg):
            raise ValueError("sweep parameters must be finite")
        if any(right <= left for left, right in zip(self.parameters_deg, self.parameters_deg[1:])):
            raise ValueError("sweep parameters must be strictly increasing")


@dataclass(frozen=True, slots=True)
class RotationalPhaseSample:
    parameter: float
    driver_angle_deg: float
    follower_angle_deg: float

    def __post_init__(self) -> None:
        if any(
            not math.isfinite(value)
            for value in (self.parameter, self.driver_angle_deg, self.follower_angle_deg)
        ):
            raise ValueError("rotational phase samples must be finite")


@dataclass(frozen=True, slots=True)
class RotationalPhaseEvidence:
    driver_component: str
    follower_component: str
    samples: tuple[RotationalPhaseSample, ...]
    axis: Vec3
    reference_direction: Vec3
    provenance: EvidenceProvenance
    method: str = "measured_from_kinematic_pose_replay"

    def __post_init__(self) -> None:
        if not self.driver_component or not self.follower_component:
            raise ValueError("rotational phase component ids must not be empty")
        if self.driver_component == self.follower_component:
            raise ValueError("rotational phase requires two different components")
        if any(not math.isfinite(value) for value in (*self.axis, *self.reference_direction)):
            raise ValueError("rotational phase axes must be finite")


@dataclass(frozen=True, slots=True)
class ComponentMassProperties:
    component_id: str
    mass_kg: float
    center_of_mass_mm: Vec3
    provenance: EvidenceProvenance
    method: str = "exact_solid_volume_with_declared_density"

    def __post_init__(self) -> None:
        if not self.component_id:
            raise ValueError("mass-properties component id must not be empty")
        if not math.isfinite(self.mass_kg) or self.mass_kg <= 0.0:
            raise ValueError("component mass must be finite and positive")
        if any(not math.isfinite(value) for value in self.center_of_mass_mm):
            raise ValueError("component center of mass must be finite")


def _require_measurement_provenance(
    provenance: EvidenceProvenance,
    instance_ids: tuple[str, ...],
    scopes: tuple[EvidenceScope, ...],
    measured_pose_state_sha256: str,
) -> None:
    actual_ids = tuple(sorted(item.instance_id for item in provenance.instances))
    if actual_ids != tuple(sorted(instance_ids)):
        raise ValueError("measurement provenance does not cover its physical instances")
    if provenance.scope not in scopes:
        raise ValueError("measurement provenance has the wrong evidence scope")
    if provenance.pose_state_sha256 != measured_pose_state_sha256:
        raise ValueError("measurement provenance does not bind the measured poses")


def _evidence_provenance_problem(
    actual: EvidenceProvenance,
    expected: EvidenceProvenance | None,
    instance_ids: tuple[str, ...],
) -> str | None:
    if expected is None:
        return "current assembly provenance was not supplied for this evidence"
    return provenance_problem(actual, expected, instance_ids)


def _cadquery_shape(body: Any) -> tuple[Any, list[Any]]:
    """Accept a Workplane, Solid, or Compound without discarding compound bodies."""

    candidate = body.val() if hasattr(body, "val") else body
    if not hasattr(candidate, "wrapped") or not hasattr(candidate, "moved"):
        raise TypeError("posed-body measurement requires a CadQuery Workplane, Solid, or Compound")
    solids = candidate.Solids()
    if not solids:
        raise ValueError("posed-body measurement received no solid bodies")
    if any(not solid.isValid() for solid in solids):
        raise ValueError("posed-body measurement received an invalid solid")
    return candidate, solids


def _cadquery_location(pose: Any) -> Any:
    cq = import_module("cadquery")

    translation = tuple(getattr(pose, "t"))
    quaternion = tuple(getattr(pose, "q"))
    w, x, y, z = quaternion
    w = min(1.0, max(-1.0, w))
    scale = math.sqrt(max(0.0, 1.0 - w * w))
    axis = (1.0, 0.0, 0.0) if scale < 1e-12 else (x / scale, y / scale, z / scale)
    angle_deg = math.degrees(2.0 * math.acos(w))
    return cq.Location(cq.Vector(*translation), cq.Vector(*axis), angle_deg)


def measure_posed_interference(
    pair: Pair,
    body_a: Any,
    pose_a: Any,
    body_b: Any,
    pose_b: Any,
    *,
    provenance: EvidenceProvenance,
    body_ids: Pair | None = None,
) -> PosedInterferenceEvidence:
    """Measure exact boolean common volume for posed Solid or Compound inputs."""

    pair = _pair(pair)
    _require_measurement_provenance(
        provenance,
        pair,
        (EvidenceScope.IMPORTED_ARTIFACT,),
        pose_state_sha256({pair[0]: pose_a, pair[1]: pose_b}),
    )
    shape_a, solids_a = _cadquery_shape(body_a)
    shape_b, solids_b = _cadquery_shape(body_b)
    posed_a = shape_a.moved(_cadquery_location(pose_a))
    posed_b = shape_b.moved(_cadquery_location(pose_b))
    common = posed_a.intersect(posed_b)
    volume = float(common.Volume()) if common else 0.0
    if not math.isfinite(volume) or volume < 0.0:
        raise ValueError("posed-body boolean returned an invalid common volume")
    if volume > 1e-12:
        center = common.Center().toTuple()
        location: Vec3 = (float(center[0]), float(center[1]), float(center[2]))
    else:
        center_a = posed_a.Center().toTuple()
        center_b = posed_b.Center().toTuple()
        location = (
            float((center_a[0] + center_b[0]) / 2.0),
            float((center_a[1] + center_b[1]) / 2.0),
            float((center_a[2] + center_b[2]) / 2.0),
        )
    return PosedInterferenceEvidence(
        pair=pair,
        common_volume_mm3=volume,
        location_mm=location,
        body_ids=body_ids or (f"body-{pair[0]}", f"body-{pair[1]}"),
        solid_count_pair=(len(solids_a), len(solids_b)),
        provenance=provenance,
    )


def measure_minimum_clearance(
    pair: Pair,
    body_a: Any,
    pose_a: Any,
    body_b: Any,
    pose_b: Any,
    *,
    provenance: EvidenceProvenance,
) -> MinimumClearanceEvidence:
    """Measure exact closest points between posed Solid or Compound inputs."""

    distance_query = getattr(import_module("OCP.BRepExtrema"), "BRepExtrema_DistShapeShape")

    pair = _pair(pair)
    _require_measurement_provenance(
        provenance,
        pair,
        (EvidenceScope.IMPORTED_ARTIFACT,),
        pose_state_sha256({pair[0]: pose_a, pair[1]: pose_b}),
    )
    shape_a, _ = _cadquery_shape(body_a)
    shape_b, _ = _cadquery_shape(body_b)
    posed_a = shape_a.moved(_cadquery_location(pose_a))
    posed_b = shape_b.moved(_cadquery_location(pose_b))
    query = distance_query(posed_a.wrapped, posed_b.wrapped)
    query.Perform()
    if not query.IsDone() or query.NbSolution() < 1:
        raise ValueError("exact minimum-distance query produced no solution")
    distance = float(query.Value())
    point_a = query.PointOnShape1(1)
    point_b = query.PointOnShape2(1)
    witness_a = (float(point_a.X()), float(point_a.Y()), float(point_a.Z()))
    witness_b = (float(point_b.X()), float(point_b.Y()), float(point_b.Z()))
    location: Vec3 = (
        (witness_a[0] + witness_b[0]) / 2.0,
        (witness_a[1] + witness_b[1]) / 2.0,
        (witness_a[2] + witness_b[2]) / 2.0,
    )
    return MinimumClearanceEvidence(
        pair=pair,
        clearance_mm=distance,
        location_mm=location,
        witness_points_mm=(witness_a, witness_b),
        provenance=provenance,
    )


def verify_posed_interference(
    check_id: str,
    pair: Pair,
    evidence: PosedInterferenceEvidence | None,
    *,
    expected_provenance: EvidenceProvenance | None = None,
    maximum_common_volume_mm3: float = 1e-6,
    reason_if_not_attempted: str = "exact posed-body boolean intersection was not run",
) -> AssemblyVerdict:
    pair = _pair(pair)
    if evidence is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="posed_interference",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason=reason_if_not_attempted,
            pair=pair,
            method_class="exact_boolean_common",
            evidence_scope=EvidenceScope.IMPORTED_ARTIFACT,
        )
    if set(evidence.pair) != set(pair):
        return AssemblyVerdict(
            check_id=check_id,
            category="posed_interference",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=f"boolean evidence names pair {evidence.pair}, not requested pair {pair}",
            pair=pair,
            location_mm=evidence.location_mm,
            observed={"evidence_pair": list(evidence.pair)},
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    provenance_issue = _evidence_provenance_problem(
        evidence.provenance,
        expected_provenance,
        pair,
    )
    if provenance_issue is not None:
        return AssemblyVerdict(
            check_id=check_id,
            category="posed_interference",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=provenance_issue,
            pair=pair,
            location_mm=evidence.location_mm,
            observed={
                "evidence_provenance_sha256": evidence.provenance.canonical_sha256,
            },
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    wrong = evidence.common_volume_mm3 > maximum_common_volume_mm3
    return AssemblyVerdict(
        check_id=check_id,
        category="posed_interference",
        status=VerdictStatus.VERIFIED_WRONG if wrong else VerdictStatus.VERIFIED_CORRECT,
        reason=(
            f"posed bodies interfere by {evidence.common_volume_mm3:.6g} mm^3"
            if wrong
            else "exact posed-body boolean found no material interference"
        ),
        pair=pair,
        location_mm=evidence.location_mm,
        observed={
            "common_volume_mm3": evidence.common_volume_mm3,
            "maximum_common_volume_mm3": maximum_common_volume_mm3,
            "body_ids": list(evidence.body_ids),
            "solid_count_pair": list(evidence.solid_count_pair),
        },
        method_class=evidence.method,
        evidence_scope=evidence.provenance.scope,
    )


def verify_minimum_clearance(
    check_id: str,
    pair: Pair,
    required_clearance_mm: float,
    evidence: MinimumClearanceEvidence | None,
    *,
    expected_provenance: EvidenceProvenance | None = None,
    reason_if_not_attempted: str = "minimum distance between the named posed bodies was not measured",
) -> AssemblyVerdict:
    pair = _pair(pair)
    if required_clearance_mm < 0.0 or not math.isfinite(required_clearance_mm):
        raise ValueError("required clearance must be finite and non-negative")
    if evidence is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="minimum_clearance",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason=reason_if_not_attempted,
            pair=pair,
            method_class="exact_minimum_distance",
            evidence_scope=EvidenceScope.IMPORTED_ARTIFACT,
        )
    if set(evidence.pair) != set(pair):
        return AssemblyVerdict(
            check_id=check_id,
            category="minimum_clearance",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=f"clearance evidence names pair {evidence.pair}, not requested pair {pair}",
            pair=pair,
            location_mm=evidence.location_mm,
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    provenance_issue = _evidence_provenance_problem(
        evidence.provenance,
        expected_provenance,
        pair,
    )
    if provenance_issue is not None:
        return AssemblyVerdict(
            check_id=check_id,
            category="minimum_clearance",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=provenance_issue,
            pair=pair,
            location_mm=evidence.location_mm,
            observed={
                "evidence_provenance_sha256": evidence.provenance.canonical_sha256,
            },
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    wrong = evidence.clearance_mm < required_clearance_mm
    return AssemblyVerdict(
        check_id=check_id,
        category="minimum_clearance",
        status=VerdictStatus.VERIFIED_WRONG if wrong else VerdictStatus.VERIFIED_CORRECT,
        reason=(
            f"clearance {evidence.clearance_mm:.6g} mm is below required "
            f"{required_clearance_mm:.6g} mm"
            if wrong
            else "named posed-body pair meets its minimum clearance"
        ),
        pair=pair,
        location_mm=evidence.location_mm,
        observed={
            "clearance_mm": evidence.clearance_mm,
            "required_clearance_mm": required_clearance_mm,
            "witness_points_mm": [list(point) for point in evidence.witness_points_mm],
        },
        method_class=evidence.method,
        evidence_scope=evidence.provenance.scope,
    )


def verify_mobility(
    check_id: str,
    expected_dof: int,
    report: DOFReport | None,
    *,
    reason_if_not_attempted: str = "assembly constraint mobility was not evaluated",
) -> AssemblyVerdict:
    if expected_dof < 0:
        raise ValueError("expected DOF must be non-negative")
    if report is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="kinematic_mobility",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason=reason_if_not_attempted,
            method_class="instantaneous_constraint_jacobian",
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )
    if report.total is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="kinematic_mobility",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=report.detail or "constraint mobility has no evaluable configuration",
            observed={"closed_loop_edges": list(report.closed_loop_edges)},
            method_class=report.basis,
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )
    wrong = report.total != expected_dof
    return AssemblyVerdict(
        check_id=check_id,
        category="kinematic_mobility",
        status=VerdictStatus.VERIFIED_WRONG if wrong else VerdictStatus.VERIFIED_CORRECT,
        reason=(
            f"mobility is {report.total} DOF, expected {expected_dof}"
            if wrong
            else f"constraint Jacobian confirms {expected_dof} assembly DOF"
        ),
        observed={
            "dof": report.total,
            "expected_dof": expected_dof,
            "moving_components": list(report.moving_components),
            "closed_loop_edges": list(report.closed_loop_edges),
        },
        method_class=report.basis,
        evidence_scope=EvidenceScope.KINEMATIC_MODEL,
    )


def verify_swept_clearance(
    check_id: str,
    pair: Pair,
    required_clearance_mm: float,
    evidence: SweptClearanceEvidence | None,
    *,
    expected_provenance: EvidenceProvenance | None = None,
    required_cycle_deg: tuple[float, float] = (0.0, 360.0),
    maximum_sample_gap_deg: float = 5.0,
    reason_if_not_attempted: str = "swept-motion clearance was not sampled over the required cycle",
) -> AssemblyVerdict:
    pair = _pair(pair)
    if evidence is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="swept_motion_clearance",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason=reason_if_not_attempted,
            pair=pair,
            method_class="sampled_full_cycle_clearance",
            evidence_scope=EvidenceScope.UNCLASSIFIED,
        )
    provenance_issue = _evidence_provenance_problem(
        evidence.provenance,
        expected_provenance,
        pair,
    )
    if provenance_issue is not None:
        return AssemblyVerdict(
            check_id=check_id,
            category="swept_motion_clearance",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=provenance_issue,
            pair=pair,
            location_mm=evidence.minimum_location_mm,
            observed={
                "evidence_provenance_sha256": evidence.provenance.canonical_sha256,
            },
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    start, end = required_cycle_deg
    gaps = [
        right - left for left, right in zip(evidence.parameters_deg, evidence.parameters_deg[1:])
    ]
    coverage_ok = (
        abs(evidence.parameters_deg[0] - start) <= 1e-9
        and abs(evidence.parameters_deg[-1] - end) <= 1e-9
        and max(gaps) <= maximum_sample_gap_deg + 1e-9
    )
    if set(evidence.pair) != set(pair) or not coverage_ok:
        return AssemblyVerdict(
            check_id=check_id,
            category="swept_motion_clearance",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=(
                "swept evidence names another pair"
                if set(evidence.pair) != set(pair)
                else (
                    f"cycle sampling does not cover {start:g}..{end:g} deg with gaps "
                    f"at most {maximum_sample_gap_deg:g} deg"
                )
            ),
            pair=pair,
            location_mm=evidence.minimum_location_mm,
            observed={
                "sample_count": len(evidence.parameters_deg),
                "sample_range_deg": [evidence.parameters_deg[0], evidence.parameters_deg[-1]],
                "maximum_observed_gap_deg": max(gaps),
            },
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    wrong = evidence.minimum_clearance_mm < required_clearance_mm
    return AssemblyVerdict(
        check_id=check_id,
        category="swept_motion_clearance",
        status=VerdictStatus.VERIFIED_WRONG if wrong else VerdictStatus.VERIFIED_CORRECT,
        reason=(
            f"minimum swept clearance {evidence.minimum_clearance_mm:.6g} mm at "
            f"{evidence.minimum_parameter_deg:.6g} deg is below required "
            f"{required_clearance_mm:.6g} mm"
            if wrong
            else "full-cycle sampled sweep meets the declared minimum clearance"
        ),
        pair=pair,
        location_mm=evidence.minimum_location_mm,
        observed={
            "minimum_clearance_mm": evidence.minimum_clearance_mm,
            "required_clearance_mm": required_clearance_mm,
            "minimum_parameter_deg": evidence.minimum_parameter_deg,
            "sample_count": len(evidence.parameters_deg),
            "cycle_deg": [evidence.parameters_deg[0], evidence.parameters_deg[-1]],
            "maximum_sample_gap_deg": max(gaps),
            "witness_points_mm": [list(point) for point in evidence.witness_points_mm],
        },
        method_class=evidence.method,
        evidence_scope=evidence.provenance.scope,
    )


def verify_kinematic_loop_closure(
    check_id: str,
    result: KinematicsResult | None,
    *,
    position_tolerance_mm: float = 1e-6,
    rotation_tolerance_deg: float = 1e-6,
    reason_if_not_attempted: str = "closed-loop forward kinematics was not evaluated",
) -> AssemblyVerdict:
    """Decide whether every independently evaluated loop chord closes."""

    if position_tolerance_mm < 0.0 or not math.isfinite(position_tolerance_mm):
        raise ValueError("loop position tolerance must be finite and non-negative")
    if rotation_tolerance_deg < 0.0 or not math.isfinite(rotation_tolerance_deg):
        raise ValueError("loop rotation tolerance must be finite and non-negative")
    if result is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="kinematic_loop_closure",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason=reason_if_not_attempted,
            method_class="rigid_transform_cycle_residual",
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )
    checks = result.loop_closure_checks
    if not checks:
        return AssemblyVerdict(
            check_id=check_id,
            category="kinematic_loop_closure",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="the evaluated joint graph contains no closed-loop chord",
            observed={"evaluated_loop_count": 0},
            method_class="rigid_transform_cycle_residual",
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )
    failures = [
        item
        for item in checks
        if item.translation_error_mm > position_tolerance_mm
        or item.rotation_error_deg > rotation_tolerance_deg
    ]
    worst_translation = max(item.translation_error_mm for item in checks)
    worst_rotation = max(item.rotation_error_deg for item in checks)
    return AssemblyVerdict(
        check_id=check_id,
        category="kinematic_loop_closure",
        status=(
            VerdictStatus.VERIFIED_WRONG
            if failures
            else VerdictStatus.VERIFIED_CORRECT
        ),
        reason=(
            f"{len(failures)} of {len(checks)} kinematic loop closures exceed tolerance"
            if failures
            else f"all {len(checks)} independently evaluated kinematic loops close"
        ),
        observed={
            "evaluated_loop_count": len(checks),
            "position_tolerance_mm": position_tolerance_mm,
            "rotation_tolerance_deg": rotation_tolerance_deg,
            "maximum_translation_error_mm": worst_translation,
            "maximum_rotation_error_deg": worst_rotation,
            "loops": [
                {
                    "joint_id": item.joint_id,
                    "component_id": item.component_id,
                    "translation_error_mm": item.translation_error_mm,
                    "rotation_error_deg": item.rotation_error_deg,
                }
                for item in checks
            ],
        },
        method_class="rigid_transform_cycle_residual",
        evidence_scope=EvidenceScope.KINEMATIC_MODEL,
    )


def _unit_vector(vector: Vec3, label: str) -> Vec3:
    length = math.sqrt(sum(value * value for value in vector))
    if length <= 1e-12 or not math.isfinite(length):
        raise ValueError(f"{label} must be finite and non-zero")
    return tuple(value / length for value in vector)  # type: ignore[return-value]


def _dot_vector(left: Vec3, right: Vec3) -> float:
    return sum(a * b for a, b in zip(left, right))


def _cross_vector(left: Vec3, right: Vec3) -> Vec3:
    return (
        left[1] * right[2] - left[2] * right[1],
        left[2] * right[0] - left[0] * right[2],
        left[0] * right[1] - left[1] * right[0],
    )


def _rotation_about_axis_deg(pose: Pose, axis: Vec3, reference: Vec3) -> float:
    rotated = pose.rotate(reference)
    x = _dot_vector(rotated, reference)
    y = _dot_vector(rotated, _cross_vector(axis, reference))
    projection = math.hypot(x, y)
    if projection <= 1e-9:
        raise ValueError("posed reference direction is parallel to the rotation axis")
    return math.degrees(math.atan2(y, x))


def _unwrap_angles(values: Sequence[float]) -> tuple[float, ...]:
    if not values:
        return ()
    unwrapped = [values[0]]
    for value in values[1:]:
        delta = (value - unwrapped[-1] + 180.0) % 360.0 - 180.0
        unwrapped.append(unwrapped[-1] + delta)
    return tuple(unwrapped)


def measure_rotational_phase(
    drive: DriveResult,
    driver_component: str,
    follower_component: str,
    *,
    provenance: EvidenceProvenance,
    axis: Vec3 = (0.0, 0.0, 1.0),
    reference_direction: Vec3 = (1.0, 0.0, 0.0),
) -> RotationalPhaseEvidence:
    """Measure unwrapped component clocking from replayed world poses."""

    _require_measurement_provenance(
        provenance,
        (driver_component, follower_component),
        (EvidenceScope.KINEMATIC_MODEL,),
        drive_pose_state_sha256(drive.samples),
    )
    axis = _unit_vector(axis, "rotation axis")
    raw_reference = _unit_vector(reference_direction, "reference direction")
    projection = tuple(
        value - _dot_vector(raw_reference, axis) * axis_value
        for value, axis_value in zip(raw_reference, axis)
    )
    reference = _unit_vector(projection, "projected reference direction")
    driver_raw: list[float] = []
    follower_raw: list[float] = []
    parameters: list[float] = []
    for sample in drive:
        poses = sample.poses
        if driver_component not in poses or follower_component not in poses:
            raise KeyError("rotational phase replay is missing a named component pose")
        parameters.append(float(sample.parameter))
        driver_raw.append(
            _rotation_about_axis_deg(poses[driver_component], axis, reference)
        )
        follower_raw.append(
            _rotation_about_axis_deg(poses[follower_component], axis, reference)
        )
    driver_angles = _unwrap_angles(driver_raw)
    follower_angles = _unwrap_angles(follower_raw)
    return RotationalPhaseEvidence(
        driver_component=driver_component,
        follower_component=follower_component,
        samples=tuple(
            RotationalPhaseSample(parameter, driver, follower)
            for parameter, driver, follower in zip(
                parameters, driver_angles, follower_angles
            )
        ),
        axis=axis,
        reference_direction=reference,
        provenance=provenance,
    )


def _wrapped_error_deg(actual: float, expected: float, periodicity_deg: float) -> float:
    return (actual - expected + periodicity_deg / 2.0) % periodicity_deg - (
        periodicity_deg / 2.0
    )


def verify_rotational_phase(
    check_id: str,
    driver_component: str,
    follower_component: str,
    expected_ratio: float,
    expected_phase_deg: float,
    evidence: RotationalPhaseEvidence | None,
    *,
    expected_provenance: EvidenceProvenance | None = None,
    required_driver_span_deg: float,
    maximum_driver_sample_gap_deg: float = 5.0,
    angular_tolerance_deg: float = 0.1,
    periodicity_deg: float = 360.0,
) -> AssemblyVerdict:
    """Verify a geared, timed, or phased rotation over an adequately sampled span."""

    numeric = (
        expected_ratio,
        expected_phase_deg,
        required_driver_span_deg,
        maximum_driver_sample_gap_deg,
        angular_tolerance_deg,
        periodicity_deg,
    )
    if any(not math.isfinite(value) for value in numeric):
        raise ValueError("rotational phase requirements must be finite")
    if required_driver_span_deg <= 0.0 or maximum_driver_sample_gap_deg <= 0.0:
        raise ValueError("rotational phase coverage requirements must be positive")
    if angular_tolerance_deg < 0.0 or periodicity_deg <= 0.0:
        raise ValueError("rotational phase tolerance/periodicity is invalid")
    pair = _pair((driver_component, follower_component))
    if evidence is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="rotational_phase",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason="rotational phase was not measured from a kinematic replay",
            pair=pair,
            method_class="measured_from_kinematic_pose_replay",
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )
    if (evidence.driver_component, evidence.follower_component) != pair:
        return AssemblyVerdict(
            check_id=check_id,
            category="rotational_phase",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="rotational phase evidence names different driver/follower components",
            pair=pair,
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    provenance_issue = _evidence_provenance_problem(
        evidence.provenance,
        expected_provenance,
        pair,
    )
    if provenance_issue is not None:
        return AssemblyVerdict(
            check_id=check_id,
            category="rotational_phase",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=provenance_issue,
            pair=pair,
            observed={
                "evidence_provenance_sha256": evidence.provenance.canonical_sha256,
            },
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    driver = tuple(sample.driver_angle_deg for sample in evidence.samples)
    if len(driver) < 2:
        return AssemblyVerdict(
            check_id=check_id,
            category="rotational_phase",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="at least two distinct replay poses are required to verify a ratio",
            pair=pair,
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    deltas = tuple(right - left for left, right in zip(driver, driver[1:]))
    direction = 1.0 if deltas[0] > 0.0 else -1.0
    monotonic = all(delta * direction > 1e-12 for delta in deltas)
    span = abs(driver[-1] - driver[0])
    maximum_gap = max(abs(delta) for delta in deltas)
    coverage_ok = (
        monotonic
        and span >= required_driver_span_deg - 1e-9
        and maximum_gap <= maximum_driver_sample_gap_deg + 1e-9
        and maximum_gap * abs(expected_ratio) < 180.0
    )
    if not coverage_ok:
        return AssemblyVerdict(
            check_id=check_id,
            category="rotational_phase",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=(
                "phase replay does not provide monotonic, alias-safe driver coverage "
                f"of {required_driver_span_deg:g} deg"
            ),
            pair=pair,
            observed={
                "driver_span_deg": span,
                "maximum_driver_sample_gap_deg": maximum_gap,
                "sample_count": len(driver),
            },
            method_class=evidence.method,
            evidence_scope=evidence.provenance.scope,
        )
    residuals = tuple(
        _wrapped_error_deg(
            sample.follower_angle_deg,
            expected_ratio * sample.driver_angle_deg + expected_phase_deg,
            periodicity_deg,
        )
        for sample in evidence.samples
    )
    maximum_error = max(abs(value) for value in residuals)
    wrong = maximum_error > angular_tolerance_deg
    return AssemblyVerdict(
        check_id=check_id,
        category="rotational_phase",
        status=VerdictStatus.VERIFIED_WRONG if wrong else VerdictStatus.VERIFIED_CORRECT,
        reason=(
            f"maximum phase error {maximum_error:.6g} deg exceeds "
            f"{angular_tolerance_deg:.6g} deg"
            if wrong
            else "replayed rotation satisfies the declared ratio and phase"
        ),
        pair=pair,
        observed={
            "expected_ratio": expected_ratio,
            "expected_phase_deg": expected_phase_deg,
            "maximum_phase_error_deg": maximum_error,
            "angular_tolerance_deg": angular_tolerance_deg,
            "driver_span_deg": span,
            "maximum_driver_sample_gap_deg": maximum_gap,
            "sample_count": len(driver),
        },
        method_class=evidence.method,
        evidence_scope=evidence.provenance.scope,
    )


def measure_component_mass_properties(
    component_id: str,
    body: Any,
    pose: Pose,
    *,
    density_kg_per_mm3: float,
    provenance: EvidenceProvenance,
) -> ComponentMassProperties:
    """Measure exact solid volume/centroid and apply a material density."""

    if density_kg_per_mm3 <= 0.0 or not math.isfinite(density_kg_per_mm3):
        raise ValueError("material density must be finite and positive")
    _require_measurement_provenance(
        provenance,
        (component_id,),
        (EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,),
        pose_state_sha256({component_id: pose}),
    )
    shape, _ = _cadquery_shape(body)
    volume_mm3 = float(shape.Volume())
    if volume_mm3 <= 0.0 or not math.isfinite(volume_mm3):
        raise ValueError("solid mass-properties query returned an invalid volume")
    local_center = shape.Center().toTuple()
    world_center = pose.apply(
        (float(local_center[0]), float(local_center[1]), float(local_center[2]))
    )
    return ComponentMassProperties(
        component_id=component_id,
        mass_kg=volume_mm3 * density_kg_per_mm3,
        center_of_mass_mm=world_center,
        provenance=provenance,
    )


def verify_mass_properties(
    check_id: str,
    required_component_ids: Sequence[str],
    evidence: Sequence[ComponentMassProperties] | None,
    *,
    expected_provenance: Mapping[str, EvidenceProvenance] | None = None,
    maximum_mass_kg: float | None = None,
    center_of_mass_bounds_mm: tuple[Vec3, Vec3] | None = None,
    balance_axis: tuple[Vec3, Vec3] | None = None,
    maximum_static_unbalance_kg_mm: float | None = None,
) -> AssemblyVerdict:
    """Verify total mass, CG envelope, and/or static balance from exact solids."""

    required = tuple(sorted(required_component_ids))
    if not required or len(required) != len(set(required)):
        raise ValueError("required mass-properties component ids must be unique and non-empty")
    if maximum_mass_kg is not None and (
        maximum_mass_kg <= 0.0 or not math.isfinite(maximum_mass_kg)
    ):
        raise ValueError("maximum assembly mass must be finite and positive")
    if maximum_static_unbalance_kg_mm is not None and (
        maximum_static_unbalance_kg_mm < 0.0
        or not math.isfinite(maximum_static_unbalance_kg_mm)
    ):
        raise ValueError("maximum static unbalance must be finite and non-negative")
    if maximum_static_unbalance_kg_mm is not None and balance_axis is None:
        raise ValueError("a balance axis is required for a static-unbalance limit")
    if all(
        item is None
        for item in (
            maximum_mass_kg,
            center_of_mass_bounds_mm,
            maximum_static_unbalance_kg_mm,
        )
    ):
        raise ValueError("at least one mass-properties requirement is required")
    if center_of_mass_bounds_mm is not None:
        lower, upper = center_of_mass_bounds_mm
        if any(
            not math.isfinite(value) for value in (*lower, *upper)
        ) or any(low > high for low, high in zip(lower, upper)):
            raise ValueError("center-of-mass bounds are invalid")
    if evidence is None:
        return AssemblyVerdict(
            check_id=check_id,
            category="mass_properties",
            status=VerdictStatus.NOT_ATTEMPTED,
            reason="component solid mass properties were not measured",
            method_class="exact_solid_volume_with_declared_density",
            evidence_scope=EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
        )
    by_component = {item.component_id: item for item in evidence}
    supplied = tuple(sorted(by_component))
    if len(by_component) != len(evidence) or supplied != required:
        return AssemblyVerdict(
            check_id=check_id,
            category="mass_properties",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="mass-properties evidence does not cover exactly the required components",
            observed={
                "required_components": list(required),
                "supplied_components": list(supplied),
            },
            method_class="exact_solid_volume_with_declared_density",
            evidence_scope=EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
        )
    provenance_issues = []
    revisions = {item.provenance.assembly_revision_id for item in evidence}
    if len(revisions) != 1:
        provenance_issues.append(
            "mass-properties evidence does not share one assembly revision"
        )
    for item in evidence:
        expected = (
            expected_provenance.get(item.component_id)
            if expected_provenance is not None
            else None
        )
        problem = _evidence_provenance_problem(
            item.provenance,
            expected,
            (item.component_id,),
        )
        if problem is not None:
            provenance_issues.append(f"{item.component_id}: {problem}")
    if provenance_issues:
        return AssemblyVerdict(
            check_id=check_id,
            category="mass_properties",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="; ".join(provenance_issues),
            observed={
                "required_components": list(required),
                "supplied_components": list(supplied),
            },
            method_class="exact_solid_volume_with_declared_density",
            evidence_scope=EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
        )
    total_mass = sum(item.mass_kg for item in evidence)
    center: Vec3 = tuple(
        sum(item.mass_kg * item.center_of_mass_mm[index] for item in evidence)
        / total_mass
        for index in range(3)
    )  # type: ignore[assignment]
    failures: list[str] = []
    if maximum_mass_kg is not None and total_mass > maximum_mass_kg:
        failures.append(f"mass {total_mass:.6g} kg exceeds {maximum_mass_kg:.6g} kg")
    if center_of_mass_bounds_mm is not None:
        lower, upper = center_of_mass_bounds_mm
        if any(value < low or value > high for value, low, high in zip(center, lower, upper)):
            failures.append("assembly center of mass is outside its allowed envelope")
    static_unbalance: float | None = None
    if maximum_static_unbalance_kg_mm is not None:
        assert balance_axis is not None
        origin, raw_axis = balance_axis
        axis = _unit_vector(raw_axis, "balance axis")
        moment = [0.0, 0.0, 0.0]
        for item in evidence:
            radial = tuple(
                coordinate - base
                for coordinate, base in zip(item.center_of_mass_mm, origin)
            )
            axial = _dot_vector(radial, axis)
            perpendicular = tuple(
                value - axial * axis_value
                for value, axis_value in zip(radial, axis)
            )
            for index, value in enumerate(perpendicular):
                moment[index] += item.mass_kg * value
        static_unbalance = math.sqrt(sum(value * value for value in moment))
        if static_unbalance > maximum_static_unbalance_kg_mm:
            failures.append(
                f"static unbalance {static_unbalance:.6g} kg mm exceeds "
                f"{maximum_static_unbalance_kg_mm:.6g} kg mm"
            )
    return AssemblyVerdict(
        check_id=check_id,
        category="mass_properties",
        status=(VerdictStatus.VERIFIED_WRONG if failures else VerdictStatus.VERIFIED_CORRECT),
        reason="; ".join(failures) if failures else "assembly mass properties meet all limits",
        location_mm=center,
        observed={
            "total_mass_kg": total_mass,
            "center_of_mass_mm": list(center),
            "maximum_mass_kg": maximum_mass_kg,
            "static_unbalance_kg_mm": static_unbalance,
            "maximum_static_unbalance_kg_mm": maximum_static_unbalance_kg_mm,
            "components": [
                {
                    "component_id": item.component_id,
                    "mass_kg": item.mass_kg,
                    "center_of_mass_mm": list(item.center_of_mass_mm),
                }
                for item in sorted(evidence, key=lambda value: value.component_id)
            ],
        },
        method_class="exact_solid_volume_with_declared_density",
        evidence_scope=EvidenceScope.ARTIFACT_PLUS_DECLARED_MATERIAL,
    )


__all__ = [
    "ComponentMassProperties",
    "MinimumClearanceEvidence",
    "PosedInterferenceEvidence",
    "RotationalPhaseEvidence",
    "RotationalPhaseSample",
    "SweptClearanceEvidence",
    "measure_component_mass_properties",
    "measure_minimum_clearance",
    "measure_posed_interference",
    "measure_rotational_phase",
    "verify_kinematic_loop_closure",
    "verify_mass_properties",
    "verify_minimum_clearance",
    "verify_mobility",
    "verify_posed_interference",
    "verify_rotational_phase",
    "verify_swept_clearance",
]
