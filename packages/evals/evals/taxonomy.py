"""Stable, versioned failure codes for model-free mechanical evaluations.

Messages are intentionally not part of the aggregation contract.  They may
be improved for humans without splitting historical KPI buckets; these codes
may only change behind a new ``FAILURE_TAXONOMY_VERSION``.
"""

from __future__ import annotations

from enum import StrEnum

FAILURE_TAXONOMY_VERSION = "mechanical-failures.v1"


class FailureCode(StrEnum):
    """Machine-stable reasons that an evaluation did not pass."""

    INTAKE_DISABLED = "intake.disabled"
    FIXTURE_BUILD_ERROR = "fixture.build_error"
    EXECUTION_ERROR = "execution.error"
    EXECUTION_TIMEOUT = "execution.timeout"
    CONTAINMENT_UNAVAILABLE = "execution.containment_unavailable"
    MUTATION_NOT_DETECTED = "mutation.not_detected"

    ARTIFACT_MISSING = "artifact.missing"
    ARTIFACT_HASH_MISMATCH = "artifact.hash_mismatch"
    ARTIFACT_INVALID_STEP = "artifact.invalid_step"

    MEASUREMENT_MISSING = "measurement.missing"
    MEASUREMENT_ERROR = "measurement.error"
    MEASUREMENT_INADEQUATE_COVERAGE = "measurement.inadequate_coverage"
    MEASUREMENT_UNIT_MISSING = "measurement.unit_missing"
    MEASUREMENT_UNIT_MISMATCH = "measurement.unit_mismatch"
    MEASUREMENT_UNCERTAIN = "measurement.uncertain"

    TOPOLOGY_INVALID = "topology.invalid"
    TOPOLOGY_SOLID_COUNT_MISMATCH = "topology.solid_count_mismatch"
    TOPOLOGY_DUPLICATE_SOLID = "topology.duplicate_solid"

    BORE_MISSING = "bore.missing"
    BORE_OBSTRUCTED = "bore.obstructed"
    BORE_NOT_THROUGH = "bore.not_through"
    BORE_DIAMETER_OUT_OF_TOLERANCE = "bore.diameter_out_of_tolerance"
    BORE_AXIS_OUT_OF_TOLERANCE = "bore.axis_out_of_tolerance"
    BORE_DEPTH_OUT_OF_TOLERANCE = "bore.depth_out_of_tolerance"
    BORE_PROFILE_MISMATCH = "bore.profile_mismatch"

    BOUNDS_AABB_OUT_OF_TOLERANCE = "bounds.aabb_out_of_tolerance"
    BOUNDS_OBB_OUT_OF_TOLERANCE = "bounds.obb_out_of_tolerance"
    WALL_BELOW_MINIMUM = "wall.below_min"
    CLEARANCE_BELOW_MINIMUM = "clearance.below_min"
    CLEARANCE_OBSTRUCTED = "clearance.obstructed"

    FASTENER_UNSUPPORTED_STANDARD = "fastener.unsupported_standard"
    FASTENER_UNSUPPORTED_SIZE = "fastener.unsupported_size"
    FASTENER_FIT_MISMATCH = "fastener.fit_mismatch"
    FASTENER_ENGAGEMENT_OUT_OF_RANGE = "fastener.engagement_out_of_range"
    FASTENER_DRIVER_ACCESS_NOT_EVALUATED = "fastener.driver_access_not_evaluated"

    ASSEMBLY_SUBSET_UNRESOLVED = "assembly.subset_unresolved"
    ASSEMBLY_PAIR_COVERAGE_INCOMPLETE = "assembly.pair_coverage_incomplete"
    ASSEMBLY_INTERFERENCE = "assembly.interference"
    ASSEMBLY_TRANSFORM_INVALID = "assembly.transform_invalid"

    PACKAGING_INCOMPLETE = "packaging.incomplete"
    PACKAGING_HASH_MISMATCH = "packaging.hash_mismatch"
    PACKAGING_VERIFY_ERROR = "packaging.verify_error"

    PHYSICAL_INVALID_EVIDENCE = "physical.invalid_evidence"
    PHYSICAL_FAILED = "physical.failed"
    RELEASE_REJECTED = "release.rejected"


def failure_code(value: str | FailureCode) -> FailureCode:
    """Return the canonical enum member or raise for an unregistered code."""

    return value if isinstance(value, FailureCode) else FailureCode(value)
