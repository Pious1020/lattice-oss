"""Relation-derived whole-assembly closure verification.

The verifier is intentionally product-agnostic.  It compiles two obligation kinds
from declared relationships:

* a continuously bounded moving feature must remain separated from a declared
  static obstruction; and
* a functional mating feature must retain positive overlap throughout its
  declared motion range.

All geometry is expressed as conservative interval bounds in a named common
frame.  Producers may derive those bounds from exact BREP sweeps, analytic
kinematics, or another certified method, but undeclared or sampled-only motion is
not accepted as continuous evidence.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .provenance import EvidenceScope
from .verdicts import AssemblyVerdict, VerdictStatus, aggregate_status

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
CLOSURE_CONTRACT_VERSION = "lattice.relation-derived-closure/1"


def _finite(value: float) -> bool:
    return math.isfinite(float(value))


@dataclass(frozen=True, slots=True)
class ClosureFeatureReference:
    component_id: str
    feature_id: str

    def __post_init__(self) -> None:
        if not self.component_id or not self.feature_id:
            raise ValueError("closure feature reference fields must not be empty")


@dataclass(frozen=True, slots=True)
class RegionInterval:
    """Occupied interval in one coordinate; ``None`` denotes an unbounded side."""

    dimension_id: str
    lower_mm: float | None
    upper_mm: float | None

    def __post_init__(self) -> None:
        if not self.dimension_id:
            raise ValueError("region dimension id must not be empty")
        if self.lower_mm is None and self.upper_mm is None:
            raise ValueError("region interval must have at least one finite bound")
        if self.lower_mm is not None and not _finite(self.lower_mm):
            raise ValueError("region lower bound must be finite or absent")
        if self.upper_mm is not None and not _finite(self.upper_mm):
            raise ValueError("region upper bound must be finite or absent")
        if (
            self.lower_mm is not None
            and self.upper_mm is not None
            and self.lower_mm >= self.upper_mm
        ):
            raise ValueError("region interval lower bound must be below its upper bound")


@dataclass(frozen=True, slots=True)
class BoundedMotionInterval:
    """Continuous bounds for both ends of one moving occupied interval.

    For every admitted configuration, the occupied lower endpoint is in
    ``[lower_min_mm, lower_max_mm]`` and the upper endpoint is in
    ``[upper_min_mm, upper_max_mm]``. ``minimum_occupied_width_mm`` preserves
    endpoint correlation for travel longer than the moving feature itself. This
    supports conservative swept-volume and guaranteed-engagement calculations
    without knowing a product family.
    """

    dimension_id: str
    lower_min_mm: float
    lower_max_mm: float
    upper_min_mm: float
    upper_max_mm: float
    minimum_occupied_width_mm: float

    def __post_init__(self) -> None:
        values = (
            self.lower_min_mm,
            self.lower_max_mm,
            self.upper_min_mm,
            self.upper_max_mm,
            self.minimum_occupied_width_mm,
        )
        if not self.dimension_id or not all(_finite(value) for value in values):
            raise ValueError("motion interval fields must be finite and named")
        if self.lower_min_mm > self.lower_max_mm:
            raise ValueError("motion lower-end bounds are reversed")
        if self.upper_min_mm > self.upper_max_mm:
            raise ValueError("motion upper-end bounds are reversed")
        if self.minimum_occupied_width_mm <= 0.0:
            raise ValueError("motion must certify a positive occupied width")
        if self.lower_min_mm >= self.upper_max_mm:
            raise ValueError("motion swept bounds do not occupy a positive interval")

    @property
    def swept_interval(self) -> RegionInterval:
        return RegionInterval(self.dimension_id, self.lower_min_mm, self.upper_max_mm)


@dataclass(frozen=True, slots=True)
class StaticRegionRelationship:
    id: str
    feature_ref: ClosureFeatureReference
    artifact_sha256: str
    frame_id: str
    intervals: tuple[RegionInterval, ...]
    measurement_method: str

    def __post_init__(self) -> None:
        if not all((self.id, self.frame_id, self.measurement_method)):
            raise ValueError("static-region relationship fields must not be empty")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("static-region artifact SHA-256 is invalid")
        dimensions = [item.dimension_id for item in self.intervals]
        if not dimensions or len(dimensions) != len(set(dimensions)):
            raise ValueError("static-region dimensions must be unique and non-empty")


@dataclass(frozen=True, slots=True)
class MotionRelationship:
    id: str
    feature_ref: ClosureFeatureReference
    artifact_sha256: str
    frame_id: str
    configuration_variable: str
    configuration_range: tuple[float, float]
    intervals: tuple[BoundedMotionInterval, ...]
    bounds_method: str
    continuous_certified: bool

    def __post_init__(self) -> None:
        if not all(
            (
                self.id,
                self.frame_id,
                self.configuration_variable,
                self.bounds_method,
            )
        ):
            raise ValueError("motion relationship fields must not be empty")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("motion relationship artifact SHA-256 is invalid")
        if (
            len(self.configuration_range) != 2
            or not all(_finite(value) for value in self.configuration_range)
            or self.configuration_range[0] >= self.configuration_range[1]
        ):
            raise ValueError("motion configuration range must be finite and increasing")
        if not isinstance(self.continuous_certified, bool):
            raise ValueError("motion continuous-certification flag must be boolean")
        dimensions = [item.dimension_id for item in self.intervals]
        if not dimensions or len(dimensions) != len(set(dimensions)):
            raise ValueError("motion dimensions must be unique and non-empty")


@dataclass(frozen=True, slots=True)
class ObstructionRelationship:
    id: str
    motion_relationship_id: str
    static_region_relationship_id: str
    clearance_dimension_ids: tuple[str, ...]
    minimum_clearance_mm: float = 0.0

    def __post_init__(self) -> None:
        if not all(
            (self.id, self.motion_relationship_id, self.static_region_relationship_id)
        ):
            raise ValueError("obstruction relationship fields must not be empty")
        if (
            not self.clearance_dimension_ids
            or len(self.clearance_dimension_ids)
            != len(set(self.clearance_dimension_ids))
        ):
            raise ValueError("obstruction relationship dimensions must be unique and non-empty")
        if not _finite(self.minimum_clearance_mm) or self.minimum_clearance_mm < 0.0:
            raise ValueError("minimum obstruction clearance must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class MatingEngagementRelationship:
    id: str
    motion_relationship_id: str
    static_region_relationship_id: str
    functional_role: str
    engagement_dimension_id: str
    minimum_engagement_mm: float

    def __post_init__(self) -> None:
        if not all(
            (
                self.id,
                self.motion_relationship_id,
                self.static_region_relationship_id,
                self.functional_role,
                self.engagement_dimension_id,
            )
        ):
            raise ValueError("mating engagement relationship fields must not be empty")
        if not _finite(self.minimum_engagement_mm) or self.minimum_engagement_mm <= 0.0:
            raise ValueError("declared mating engagement must be finite and positive")


@dataclass(frozen=True, slots=True)
class ClosureDeclarationSet:
    static_regions: tuple[StaticRegionRelationship, ...]
    motions: tuple[MotionRelationship, ...]
    obstructions: tuple[ObstructionRelationship, ...]
    mating_engagements: tuple[MatingEngagementRelationship, ...]
    contract_version: str = CLOSURE_CONTRACT_VERSION

    def __post_init__(self) -> None:
        if self.contract_version != CLOSURE_CONTRACT_VERSION:
            raise ValueError("unsupported relation-derived closure contract version")
        for name, values in (
            ("static region", self.static_regions),
            ("motion", self.motions),
            ("obstruction", self.obstructions),
            ("mating engagement", self.mating_engagements),
        ):
            ids = [item.id for item in values]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{name} relationship ids must be unique")

    @property
    def canonical_sha256(self) -> str:
        return _canonical_sha256(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "static_regions": [_static_dict(item) for item in self.static_regions],
            "motions": [_motion_dict(item) for item in self.motions],
            "obstructions": [_obstruction_dict(item) for item in self.obstructions],
            "mating_engagements": [
                _engagement_dict(item) for item in self.mating_engagements
            ],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> ClosureDeclarationSet:
        return cls(
            contract_version=str(payload["contract_version"]),
            static_regions=tuple(
                _static_from_dict(item) for item in payload["static_regions"]
            ),
            motions=tuple(_motion_from_dict(item) for item in payload["motions"]),
            obstructions=tuple(
                _obstruction_from_dict(item) for item in payload["obstructions"]
            ),
            mating_engagements=tuple(
                _engagement_from_dict(item) for item in payload["mating_engagements"]
            ),
        )


@dataclass(frozen=True, slots=True)
class ClosureEvidence:
    source_evidence_sha256: str
    declaration_sha256: str | None
    artifact_sha256: Mapping[str, str]
    verdicts: tuple[AssemblyVerdict, ...]
    contract_version: str = CLOSURE_CONTRACT_VERSION

    def __post_init__(self) -> None:
        if self.contract_version != CLOSURE_CONTRACT_VERSION:
            raise ValueError("unsupported closure evidence contract version")
        if not _SHA256.fullmatch(self.source_evidence_sha256):
            raise ValueError("closure source-evidence SHA-256 is invalid")
        if self.declaration_sha256 is not None and not _SHA256.fullmatch(
            self.declaration_sha256
        ):
            raise ValueError("closure declaration SHA-256 is invalid")
        if any(
            not component_id or not _SHA256.fullmatch(digest)
            for component_id, digest in self.artifact_sha256.items()
        ):
            raise ValueError("closure artifact bindings are invalid")
        ids = [item.check_id for item in self.verdicts]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("closure evidence verdict ids must be unique and non-empty")

    @property
    def status(self) -> VerdictStatus:
        return aggregate_status(item.status for item in self.verdicts)

    @property
    def canonical_sha256(self) -> str:
        return _canonical_sha256(self._payload())

    def _payload(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "source_evidence_sha256": self.source_evidence_sha256,
            "declaration_sha256": self.declaration_sha256,
            "artifact_sha256": dict(sorted(self.artifact_sha256.items())),
            "status": self.status.value,
            "verdicts": [item.to_dict() for item in self.verdicts],
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self._payload()
        payload["canonical_sha256"] = self.canonical_sha256
        return payload


def verify_relation_derived_closure(
    declarations: ClosureDeclarationSet | Mapping[str, Any] | None,
    *,
    expected_artifact_sha256: Mapping[str, str],
    source_evidence_sha256: str,
) -> ClosureEvidence:
    """Compile and evaluate closure obligations from declared relationships.

    Missing relationship classes, stale artifact bindings, unresolved references,
    frame mismatches, and motion bounds without continuous certification all fail
    closed as ``not_verifiable``.  Witnessed geometric violations are
    ``verified_wrong``.
    """

    expected = dict(expected_artifact_sha256)
    if declarations is None:
        return _not_verifiable_evidence(
            source_evidence_sha256,
            expected,
            None,
            (
                "closure declarations are absent: static regions, continuous motion "
                "relationships, obstruction relationships, and mating engagement "
                "relationships are required"
            ),
        )
    try:
        declaration_set = (
            declarations
            if isinstance(declarations, ClosureDeclarationSet)
            else ClosureDeclarationSet.from_dict(declarations)
        )
    except (KeyError, TypeError, ValueError) as error:
        return _not_verifiable_evidence(
            source_evidence_sha256,
            expected,
            None,
            f"closure declarations are invalid: {error}",
        )

    missing = [
        name
        for name, values in (
            ("static regions", declaration_set.static_regions),
            ("continuous motion relationships", declaration_set.motions),
            ("obstruction relationships", declaration_set.obstructions),
            ("mating engagement relationships", declaration_set.mating_engagements),
        )
        if not values
    ]
    if missing:
        return _not_verifiable_evidence(
            source_evidence_sha256,
            expected,
            declaration_set.canonical_sha256,
            "closure declaration coverage is incomplete; missing " + ", ".join(missing),
        )

    static_by_id = {item.id: item for item in declaration_set.static_regions}
    motion_by_id = {item.id: item for item in declaration_set.motions}
    problems: list[str] = []
    for relation in (*declaration_set.static_regions, *declaration_set.motions):
        actual = expected.get(relation.feature_ref.component_id)
        if actual is None:
            problems.append(
                f"{relation.id}: component {relation.feature_ref.component_id!r} "
                "is absent from the artifact map"
            )
        elif actual != relation.artifact_sha256:
            problems.append(f"{relation.id}: feature-region evidence is stale")
    for motion in declaration_set.motions:
        if not motion.continuous_certified:
            problems.append(
                f"{motion.id}: motion bounds are not certified over the entire declared range"
            )
    for relation in declaration_set.obstructions:
        motion = motion_by_id.get(relation.motion_relationship_id)
        static = static_by_id.get(relation.static_region_relationship_id)
        if motion is None:
            problems.append(f"{relation.id}: referenced motion relationship is absent")
        if static is None:
            problems.append(f"{relation.id}: referenced static-region relationship is absent")
        if motion is not None and static is not None:
            problems.extend(_shared_geometry_problems(relation.id, motion, static))
            motion_dimensions = {item.dimension_id for item in motion.intervals}
            static_dimensions = {item.dimension_id for item in static.intervals}
            absent = set(relation.clearance_dimension_ids) - (
                motion_dimensions & static_dimensions
            )
            if absent:
                problems.append(
                    f"{relation.id}: clearance dimensions are absent from the common frame: "
                    f"{sorted(absent)}"
                )
    for relation in declaration_set.mating_engagements:
        motion = motion_by_id.get(relation.motion_relationship_id)
        static = static_by_id.get(relation.static_region_relationship_id)
        if motion is None:
            problems.append(f"{relation.id}: referenced motion relationship is absent")
        if static is None:
            problems.append(f"{relation.id}: referenced static-region relationship is absent")
        if motion is not None and static is not None:
            problems.extend(_shared_geometry_problems(relation.id, motion, static))
            motion_dimensions = {item.dimension_id for item in motion.intervals}
            static_dimensions = {item.dimension_id for item in static.intervals}
            if relation.engagement_dimension_id not in (
                motion_dimensions & static_dimensions
            ):
                problems.append(
                    f"{relation.id}: engagement dimension is absent from the common frame"
                )
    if problems:
        return _not_verifiable_evidence(
            source_evidence_sha256,
            expected,
            declaration_set.canonical_sha256,
            "; ".join(problems),
        )

    verdicts = tuple(
        [
            _verify_obstruction(item, motion_by_id, static_by_id)
            for item in declaration_set.obstructions
        ]
        + [
            _verify_engagement(item, motion_by_id, static_by_id)
            for item in declaration_set.mating_engagements
        ]
    )
    return ClosureEvidence(
        source_evidence_sha256=source_evidence_sha256,
        declaration_sha256=declaration_set.canonical_sha256,
        artifact_sha256=expected,
        verdicts=verdicts,
    )


def _shared_geometry_problems(
    relation_id: str,
    motion: MotionRelationship,
    static: StaticRegionRelationship,
) -> list[str]:
    problems = []
    if motion.frame_id != static.frame_id:
        problems.append(f"{relation_id}: moving and static regions do not share a frame")
    if motion.feature_ref.component_id == static.feature_ref.component_id:
        problems.append(f"{relation_id}: relationship must name two distinct bodies")
    return problems


def _verify_obstruction(
    relation: ObstructionRelationship,
    motions: Mapping[str, MotionRelationship],
    static_regions: Mapping[str, StaticRegionRelationship],
) -> AssemblyVerdict:
    motion = motions[relation.motion_relationship_id]
    static = static_regions[relation.static_region_relationship_id]
    moving_dimensions = {item.dimension_id: item.swept_interval for item in motion.intervals}
    static_dimensions = {item.dimension_id: item for item in static.intervals}
    observations: dict[str, dict[str, float | None]] = {}
    signed_clearances: list[float] = []
    for dimension_id in relation.clearance_dimension_ids:
        moving = moving_dimensions[dimension_id]
        stationary = static_dimensions[dimension_id]
        signed = _signed_interval_clearance(moving, stationary)
        signed_clearances.append(signed)
        observations[dimension_id] = {
            "moving_swept_lower_mm": moving.lower_mm,
            "moving_swept_upper_mm": moving.upper_mm,
            "static_lower_mm": stationary.lower_mm,
            "static_upper_mm": stationary.upper_mm,
            "signed_clearance_mm": signed,
            "overlap_depth_mm": max(0.0, -signed),
            "required_separation_mm": max(
                0.0, relation.minimum_clearance_mm - signed
            ),
        }
    # Axis-aligned occupied regions are disjoint when at least one declared
    # dimension supplies the required separation.
    achieved = max(signed_clearances)
    correct = achieved >= relation.minimum_clearance_mm
    status = (
        VerdictStatus.VERIFIED_CORRECT if correct else VerdictStatus.VERIFIED_WRONG
    )
    reason = (
        f"{relation.id}: swept moving region remains outside the declared static body "
        "over the entire certified motion range"
        if correct
        else f"{relation.id}: swept moving region intersects the declared static body"
    )
    return AssemblyVerdict(
        check_id=f"whole-set-closure:obstruction:{relation.id}",
        category="swept_volume_static_body_closure",
        status=status,
        reason=reason,
        pair=(motion.feature_ref.component_id, static.feature_ref.component_id),
        observed={
            "motion_relationship_id": motion.id,
            "static_region_relationship_id": static.id,
            "configuration_variable": motion.configuration_variable,
            "configuration_range": list(motion.configuration_range),
            "continuous_bounds_method": motion.bounds_method,
            "frame_id": motion.frame_id,
            "minimum_clearance_mm": relation.minimum_clearance_mm,
            "best_separating_dimension_clearance_mm": achieved,
            "minimum_required_displacement_mm": max(
                0.0, relation.minimum_clearance_mm - achieved
            ),
            "by_dimension": observations,
        },
        method_class="relation_derived_continuous_interval_closure",
        evidence_scope=EvidenceScope.KINEMATIC_MODEL,
    )


def _verify_engagement(
    relation: MatingEngagementRelationship,
    motions: Mapping[str, MotionRelationship],
    static_regions: Mapping[str, StaticRegionRelationship],
) -> AssemblyVerdict:
    motion = motions[relation.motion_relationship_id]
    static = static_regions[relation.static_region_relationship_id]
    moving = next(
        item
        for item in motion.intervals
        if item.dimension_id == relation.engagement_dimension_id
    )
    stationary = next(
        item
        for item in static.intervals
        if item.dimension_id == relation.engagement_dimension_id
    )
    if stationary.lower_mm is None or stationary.upper_mm is None:
        return AssemblyVerdict(
            check_id=f"whole-set-closure:engagement:{relation.id}",
            category="positive_mating_engagement_closure",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason=f"{relation.id}: engagement region is not bounded at both ends",
            pair=(motion.feature_ref.component_id, static.feature_ref.component_id),
            observed={"engagement_dimension_id": relation.engagement_dimension_id},
            method_class="relation_derived_continuous_interval_closure",
            evidence_scope=EvidenceScope.KINEMATIC_MODEL,
        )

    static_lower = stationary.lower_mm
    static_upper = stationary.upper_mm
    guaranteed_overlap = max(
        0.0,
        min(
            moving.minimum_occupied_width_mm,
            static_upper - static_lower,
            static_upper - moving.lower_max_mm,
            moving.upper_min_mm - static_lower,
        ),
    )
    entirely_above = moving.lower_min_mm >= static_upper
    entirely_below = moving.upper_max_mm <= static_lower
    disengaged_entire_range = entirely_above or entirely_below
    closest_separation = 0.0
    if entirely_above:
        closest_separation = moving.lower_min_mm - static_upper
    elif entirely_below:
        closest_separation = static_lower - moving.upper_max_mm
    correct = guaranteed_overlap >= relation.minimum_engagement_mm
    status = (
        VerdictStatus.VERIFIED_CORRECT if correct else VerdictStatus.VERIFIED_WRONG
    )
    if correct:
        reason = (
            f"{relation.id}: declared mating features retain positive engagement over "
            "the entire certified motion range"
        )
    elif disengaged_entire_range:
        reason = (
            f"{relation.id}: declared mating features are disengaged for the entire "
            "certified motion range"
        )
    else:
        reason = (
            f"{relation.id}: declared mating features lose required positive engagement "
            "within the certified motion range"
        )
    return AssemblyVerdict(
        check_id=f"whole-set-closure:engagement:{relation.id}",
        category="positive_mating_engagement_closure",
        status=status,
        reason=reason,
        pair=(motion.feature_ref.component_id, static.feature_ref.component_id),
        observed={
            "motion_relationship_id": motion.id,
            "static_region_relationship_id": static.id,
            "functional_role": relation.functional_role,
            "configuration_variable": motion.configuration_variable,
            "configuration_range": list(motion.configuration_range),
            "continuous_bounds_method": motion.bounds_method,
            "frame_id": motion.frame_id,
            "engagement_dimension_id": relation.engagement_dimension_id,
            "minimum_required_engagement_mm": relation.minimum_engagement_mm,
            "guaranteed_minimum_engagement_mm": guaranteed_overlap,
            "engagement_shortfall_mm": max(
                0.0, relation.minimum_engagement_mm - guaranteed_overlap
            ),
            "disengaged_entire_motion_range": disengaged_entire_range,
            "closest_separation_while_disengaged_mm": closest_separation,
            "moving_lower_bound_range_mm": [
                moving.lower_min_mm,
                moving.lower_max_mm,
            ],
            "moving_upper_bound_range_mm": [
                moving.upper_min_mm,
                moving.upper_max_mm,
            ],
            "static_interval_mm": [static_lower, static_upper],
        },
        method_class="relation_derived_continuous_interval_closure",
        evidence_scope=EvidenceScope.KINEMATIC_MODEL,
    )


def _signed_interval_clearance(
    left: RegionInterval,
    right: RegionInterval,
) -> float:
    if right.lower_mm is not None and left.upper_mm is not None:
        if left.upper_mm <= right.lower_mm:
            return right.lower_mm - left.upper_mm
    if left.lower_mm is not None and right.upper_mm is not None:
        if right.upper_mm <= left.lower_mm:
            return left.lower_mm - right.upper_mm
    separating_displacements: list[float] = []
    if right.lower_mm is not None and left.upper_mm is not None:
        separating_displacements.append(left.upper_mm - right.lower_mm)
    if left.lower_mm is not None and right.upper_mm is not None:
        separating_displacements.append(right.upper_mm - left.lower_mm)
    if not separating_displacements:
        raise ValueError("overlap displacement is unbounded and cannot be quantified")
    return -min(separating_displacements)


def _not_verifiable_evidence(
    source_evidence_sha256: str,
    artifact_sha256: Mapping[str, str],
    declaration_sha256: str | None,
    reason: str,
) -> ClosureEvidence:
    return ClosureEvidence(
        source_evidence_sha256=source_evidence_sha256,
        declaration_sha256=declaration_sha256,
        artifact_sha256=dict(artifact_sha256),
        verdicts=(
            AssemblyVerdict(
                check_id="whole-set-closure:declaration-coverage",
                category="relation_derived_closure",
                status=VerdictStatus.NOT_VERIFIABLE,
                reason=reason,
                observed={
                    "expected_artifact_sha256": dict(artifact_sha256),
                    "source_evidence_sha256": source_evidence_sha256,
                },
                method_class="relation_derived_continuous_interval_closure",
                evidence_scope=EvidenceScope.KINEMATIC_MODEL,
            ),
        ),
    )


def _reference_dict(reference: ClosureFeatureReference) -> dict[str, str]:
    return {
        "component_id": reference.component_id,
        "feature_id": reference.feature_id,
    }


def _reference_from_dict(payload: Mapping[str, Any]) -> ClosureFeatureReference:
    return ClosureFeatureReference(str(payload["component_id"]), str(payload["feature_id"]))


def _region_interval_dict(interval: RegionInterval) -> dict[str, Any]:
    return {
        "dimension_id": interval.dimension_id,
        "lower_mm": interval.lower_mm,
        "upper_mm": interval.upper_mm,
    }


def _region_interval_from_dict(payload: Mapping[str, Any]) -> RegionInterval:
    return RegionInterval(
        str(payload["dimension_id"]),
        None if payload["lower_mm"] is None else float(payload["lower_mm"]),
        None if payload["upper_mm"] is None else float(payload["upper_mm"]),
    )


def _motion_interval_dict(interval: BoundedMotionInterval) -> dict[str, Any]:
    return {
        "dimension_id": interval.dimension_id,
        "lower_min_mm": interval.lower_min_mm,
        "lower_max_mm": interval.lower_max_mm,
        "upper_min_mm": interval.upper_min_mm,
        "upper_max_mm": interval.upper_max_mm,
        "minimum_occupied_width_mm": interval.minimum_occupied_width_mm,
    }


def _motion_interval_from_dict(payload: Mapping[str, Any]) -> BoundedMotionInterval:
    return BoundedMotionInterval(
        str(payload["dimension_id"]),
        float(payload["lower_min_mm"]),
        float(payload["lower_max_mm"]),
        float(payload["upper_min_mm"]),
        float(payload["upper_max_mm"]),
        float(payload["minimum_occupied_width_mm"]),
    )


def _static_dict(relation: StaticRegionRelationship) -> dict[str, Any]:
    return {
        "id": relation.id,
        "feature_ref": _reference_dict(relation.feature_ref),
        "artifact_sha256": relation.artifact_sha256,
        "frame_id": relation.frame_id,
        "intervals": [_region_interval_dict(item) for item in relation.intervals],
        "measurement_method": relation.measurement_method,
    }


def _static_from_dict(payload: Mapping[str, Any]) -> StaticRegionRelationship:
    return StaticRegionRelationship(
        id=str(payload["id"]),
        feature_ref=_reference_from_dict(payload["feature_ref"]),
        artifact_sha256=str(payload["artifact_sha256"]),
        frame_id=str(payload["frame_id"]),
        intervals=tuple(
            _region_interval_from_dict(item) for item in payload["intervals"]
        ),
        measurement_method=str(payload["measurement_method"]),
    )


def _motion_dict(relation: MotionRelationship) -> dict[str, Any]:
    return {
        "id": relation.id,
        "feature_ref": _reference_dict(relation.feature_ref),
        "artifact_sha256": relation.artifact_sha256,
        "frame_id": relation.frame_id,
        "configuration_variable": relation.configuration_variable,
        "configuration_range": list(relation.configuration_range),
        "intervals": [_motion_interval_dict(item) for item in relation.intervals],
        "bounds_method": relation.bounds_method,
        "continuous_certified": relation.continuous_certified,
    }


def _motion_from_dict(payload: Mapping[str, Any]) -> MotionRelationship:
    return MotionRelationship(
        id=str(payload["id"]),
        feature_ref=_reference_from_dict(payload["feature_ref"]),
        artifact_sha256=str(payload["artifact_sha256"]),
        frame_id=str(payload["frame_id"]),
        configuration_variable=str(payload["configuration_variable"]),
        configuration_range=tuple(
            float(value) for value in payload["configuration_range"]
        ),  # type: ignore[arg-type]
        intervals=tuple(
            _motion_interval_from_dict(item) for item in payload["intervals"]
        ),
        bounds_method=str(payload["bounds_method"]),
        continuous_certified=payload["continuous_certified"],
    )


def _obstruction_dict(relation: ObstructionRelationship) -> dict[str, Any]:
    return {
        "id": relation.id,
        "motion_relationship_id": relation.motion_relationship_id,
        "static_region_relationship_id": relation.static_region_relationship_id,
        "clearance_dimension_ids": list(relation.clearance_dimension_ids),
        "minimum_clearance_mm": relation.minimum_clearance_mm,
    }


def _obstruction_from_dict(payload: Mapping[str, Any]) -> ObstructionRelationship:
    return ObstructionRelationship(
        id=str(payload["id"]),
        motion_relationship_id=str(payload["motion_relationship_id"]),
        static_region_relationship_id=str(payload["static_region_relationship_id"]),
        clearance_dimension_ids=tuple(
            str(value) for value in payload["clearance_dimension_ids"]
        ),
        minimum_clearance_mm=float(payload["minimum_clearance_mm"]),
    )


def _engagement_dict(relation: MatingEngagementRelationship) -> dict[str, Any]:
    return {
        "id": relation.id,
        "motion_relationship_id": relation.motion_relationship_id,
        "static_region_relationship_id": relation.static_region_relationship_id,
        "functional_role": relation.functional_role,
        "engagement_dimension_id": relation.engagement_dimension_id,
        "minimum_engagement_mm": relation.minimum_engagement_mm,
    }


def _engagement_from_dict(payload: Mapping[str, Any]) -> MatingEngagementRelationship:
    return MatingEngagementRelationship(
        id=str(payload["id"]),
        motion_relationship_id=str(payload["motion_relationship_id"]),
        static_region_relationship_id=str(payload["static_region_relationship_id"]),
        functional_role=str(payload["functional_role"]),
        engagement_dimension_id=str(payload["engagement_dimension_id"]),
        minimum_engagement_mm=float(payload["minimum_engagement_mm"]),
    )


def _canonical_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "BoundedMotionInterval",
    "CLOSURE_CONTRACT_VERSION",
    "ClosureDeclarationSet",
    "ClosureEvidence",
    "ClosureFeatureReference",
    "MatingEngagementRelationship",
    "MotionRelationship",
    "ObstructionRelationship",
    "RegionInterval",
    "StaticRegionRelationship",
    "verify_relation_derived_closure",
]
