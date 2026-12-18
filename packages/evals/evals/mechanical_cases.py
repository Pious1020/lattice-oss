"""Immutable registry for the ten deterministic Goal 5 mechanical cases.

This registry describes geometry that can be built without a model or network
call.  CAD construction is deliberately kept in :mod:`evals.fixtures` and is
loaded lazily so reporting and contract inspection do not import CadQuery.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

from .contracts import LIFECYCLE_STAGE_ORDER, LifecycleStage
from .taxonomy import FAILURE_TAXONOMY_VERSION, FailureCode

MECHANICAL_SUITE_ID = "goal5-mechanical-v1"
FIXTURE_SCHEMA_VERSION = "mechanical-fixtures.v1"


@dataclass(frozen=True)
class ParameterSpec:
    name: str
    value: float
    unit: str = "mm"
    tolerance: float | None = None


@dataclass(frozen=True)
class MeasurementSpec:
    id: str
    kind: str
    target: str
    expected: tuple[float | str, ...]
    unit: str
    tolerance: float | None = None


@dataclass(frozen=True)
class MutationSpec:
    id: str
    description: str
    expected_failure: FailureCode


@dataclass(frozen=True)
class StageApplicability:
    stage: LifecycleStage
    applicable: bool
    reason: str


@dataclass(frozen=True)
class MechanicalCase:
    id: str
    family: str
    title: str
    builder: str
    parameters: tuple[ParameterSpec, ...]
    measurements: tuple[MeasurementSpec, ...]
    expected_part_names: tuple[str, ...]
    expected_solid_count: int
    intended_assembly_pair_count: int
    lifecycle: tuple[StageApplicability, ...]
    mutations: tuple[MutationSpec, ...]
    enabled: bool = True
    disabled_reason: str | None = None
    fixture_schema_version: str = FIXTURE_SCHEMA_VERSION
    taxonomy_version: str = FAILURE_TAXONOMY_VERSION

    def __post_init__(self) -> None:
        if not self.id or self.id.strip() != self.id:
            raise ValueError("mechanical case id must be a non-empty canonical string")
        if self.expected_solid_count < 1:
            raise ValueError(f"{self.id}: expected_solid_count must be positive")
        if self.intended_assembly_pair_count < 0:
            raise ValueError(f"{self.id}: assembly pair count cannot be negative")
        stages = tuple(item.stage for item in self.lifecycle)
        if stages != LIFECYCLE_STAGE_ORDER:
            raise ValueError(f"{self.id}: lifecycle must list every stage in canonical order")
        if self.enabled and self.disabled_reason is not None:
            raise ValueError(f"{self.id}: enabled case cannot have disabled_reason")
        if not self.enabled and not (self.disabled_reason or "").strip():
            raise ValueError(f"{self.id}: disabled case requires disabled_reason")
        if len({item.id for item in self.measurements}) != len(self.measurements):
            raise ValueError(f"{self.id}: duplicate measurement id")
        if not self.mutations or len({item.id for item in self.mutations}) != len(self.mutations):
            raise ValueError(f"{self.id}: mutation ids must be non-empty and unique")

    def is_applicable(self, stage: LifecycleStage) -> bool:
        return next(item.applicable for item in self.lifecycle if item.stage is stage)

    @property
    def spec_sha256(self) -> str:
        """Stable digest of the source fixture contract, not exporter bytes."""

        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _lifecycle(*, assembly: bool) -> tuple[StageApplicability, ...]:
    return (
        StageApplicability(LifecycleStage.EXECUTABLE, True, "fixture source is executable"),
        StageApplicability(LifecycleStage.MEASURED, True, "canonical geometry measurements required"),
        StageApplicability(LifecycleStage.MECHANICAL, True, "part-level conditions required"),
        StageApplicability(
            LifecycleStage.ASSEMBLY,
            assembly,
            "posed multi-part checks required" if assembly else "single-part fixture",
        ),
        StageApplicability(LifecycleStage.PACKAGED, True, "verified package receipt required"),
        StageApplicability(LifecycleStage.PHYSICAL, True, "physical evidence may be imported"),
        StageApplicability(LifecycleStage.RELEASED, True, "explicit release decision required"),
    )


MECHANICAL_CASES: tuple[MechanicalCase, ...] = (
    MechanicalCase(
        id="clamp",
        family="clamp",
        title="Split clamp with pinch fastener",
        builder="clamp",
        parameters=(
            ParameterSpec("body_x", 36.0, tolerance=0.05),
            ParameterSpec("body_y", 30.0, tolerance=0.05),
            ParameterSpec("body_z", 18.0, tolerance=0.05),
            ParameterSpec("main_bore_diameter", 12.0, tolerance=0.05),
            ParameterSpec("slit_width", 2.0, tolerance=0.05),
            ParameterSpec("pinch_hole_diameter", 4.5, tolerance=0.05),
            ParameterSpec("minimum_wall", 3.0),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb", "clamp", (36.0, 30.0, 18.0), "mm", 0.05),
            MeasurementSpec("main-bore", "cylinder", "clamp", (12.0, "through", "open"), "mm", 0.05),
            MeasurementSpec("pinch-hole", "cylinder", "clamp", (4.5, "through"), "mm", 0.05),
            MeasurementSpec("critical-wall", "wall_thickness", "main-bore", (3.0, "minimum"), "mm", 0.05),
        ),
        expected_part_names=("clamp",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "undersize-main-bore",
                "build the main bore at 11.5 mm instead of 12.0 mm",
                FailureCode.BORE_DIAMETER_OUT_OF_TOLERANCE,
            ),
        ),
    ),
    MechanicalCase(
        id="bracket",
        family="bracket",
        title="Orthogonal L bracket",
        builder="bracket",
        parameters=(
            ParameterSpec("base_x", 50.0, tolerance=0.05),
            ParameterSpec("base_y", 30.0, tolerance=0.05),
            ParameterSpec("leg_height", 35.0, tolerance=0.05),
            ParameterSpec("wall", 5.0, tolerance=0.05),
            ParameterSpec("hole_diameter", 4.5, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb_obb", "bracket", (50.0, 30.0, 35.0), "mm", 0.05),
            MeasurementSpec("base-hole", "cylinder", "base-leg", (4.5, "axis-z"), "mm", 0.05),
            MeasurementSpec("upright-hole", "cylinder", "upright-leg", (4.5, "axis-y"), "mm", 0.05),
        ),
        expected_part_names=("bracket",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "shift-base-hole",
                "shift the base-hole center by 1.0 mm",
                FailureCode.BORE_AXIS_OUT_OF_TOLERANCE,
            ),
        ),
    ),
    MechanicalCase(
        id="standoff",
        family="standoff",
        title="Through-bored cylindrical standoff",
        builder="standoff",
        parameters=(
            ParameterSpec("outer_diameter", 8.0, tolerance=0.05),
            ParameterSpec("height", 15.0, tolerance=0.05),
            ParameterSpec("bore_diameter", 3.4, tolerance=0.05),
            ParameterSpec("radial_wall", 2.3, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb", "standoff", (8.0, 8.0, 15.0), "mm", 0.05),
            MeasurementSpec("coaxial-bore", "cylinder", "standoff", (3.4, 15.0, "through", "axis-z"), "mm", 0.05),
            MeasurementSpec("radial-wall", "wall_thickness", "standoff", (2.3, "minimum"), "mm", 0.05),
        ),
        expected_part_names=("standoff",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "blind-bore",
                "leave a 3.0 mm floor below the nominal through bore",
                FailureCode.BORE_NOT_THROUGH,
            ),
        ),
    ),
    MechanicalCase(
        id="enclosure",
        family="enclosure",
        title="Open electronics enclosure base",
        builder="enclosure",
        parameters=(
            ParameterSpec("outer_x", 80.0, tolerance=0.05),
            ParameterSpec("outer_y", 60.0, tolerance=0.05),
            ParameterSpec("outer_z", 24.0, tolerance=0.05),
            ParameterSpec("wall", 2.0, tolerance=0.05),
            ParameterSpec("floor", 2.0, tolerance=0.05),
            ParameterSpec("boss_bore_diameter", 4.0, tolerance=0.05),
            ParameterSpec("connector_width", 12.0, tolerance=0.05),
            ParameterSpec("connector_height", 6.0, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb_obb", "enclosure", (80.0, 60.0, 24.0), "mm", 0.05),
            MeasurementSpec("shell-wall", "wall_thickness", "critical-shell-zones", (2.0, "minimum"), "mm", 0.05),
            MeasurementSpec("boss-pattern", "cylinder_pattern", "four-bosses", (4.0, 4.0, "exact-count"), "mm", 0.05),
            MeasurementSpec("connector-opening", "opening", "+x-wall", (12.0, 6.0, "open"), "mm", 0.05),
        ),
        expected_part_names=("enclosure",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "blocked-connector",
                "omit the connector-wall cutout",
                FailureCode.CLEARANCE_OBSTRUCTED,
            ),
        ),
    ),
    MechanicalCase(
        id="adapter",
        family="adapter",
        title="Dual-pattern adapter plate",
        builder="adapter",
        parameters=(
            ParameterSpec("plate_x", 60.0, tolerance=0.05),
            ParameterSpec("plate_y", 60.0, tolerance=0.05),
            ParameterSpec("plate_z", 5.0, tolerance=0.05),
            ParameterSpec("pilot_diameter", 22.0, tolerance=0.05),
            ParameterSpec("nema_pitch", 31.0, tolerance=0.05),
            ParameterSpec("nema_hole_diameter", 3.4, tolerance=0.05),
            ParameterSpec("target_pitch", 20.0, tolerance=0.05),
            ParameterSpec("target_hole_diameter", 2.9, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb_obb", "adapter", (60.0, 60.0, 5.0), "mm", 0.05),
            MeasurementSpec("pilot", "cylinder", "adapter", (22.0, "through"), "mm", 0.05),
            MeasurementSpec("nema-pattern", "cylinder_pattern", "adapter", (4.0, 31.0, 3.4, "exact-count"), "mm", 0.05),
            MeasurementSpec("target-pattern", "cylinder_pattern", "adapter", (4.0, 20.0, 2.9, "exact-count"), "mm", 0.05),
        ),
        expected_part_names=("adapter",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "shift-target-pattern",
                "shift one target-pattern bore by 0.5 mm",
                FailureCode.BORE_AXIS_OUT_OF_TOLERANCE,
            ),
        ),
    ),
    MechanicalCase(
        id="shaft-hub",
        family="shaft/hub",
        title="Shaft hub with radial set-screw pilot",
        builder="shaft-hub",
        parameters=(
            ParameterSpec("hub_diameter", 30.0, tolerance=0.05),
            ParameterSpec("hub_height", 20.0, tolerance=0.05),
            ParameterSpec("shaft_bore_diameter", 10.0, tolerance=0.05),
            ParameterSpec("radial_pilot_diameter", 3.3, tolerance=0.05),
            ParameterSpec("keyway_width", 3.0, tolerance=0.05),
            ParameterSpec("keyway_depth", 1.5, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb", "hub", (30.0, 30.0, 20.0), "mm", 0.05),
            MeasurementSpec("shaft-fit", "cylinder", "hub", (10.0, "close-fit", "axis-z"), "mm", 0.05),
            MeasurementSpec("set-screw-pilot", "cylinder", "hub", (3.3, "axis-x", "intersects-shaft-bore"), "mm", 0.05),
            MeasurementSpec("keyway", "slot", "shaft-bore", (3.0, 1.5), "mm", 0.05),
        ),
        expected_part_names=("shaft-hub",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "loose-shaft-fit",
                "build the shaft bore at 10.8 mm instead of 10.0 mm",
                FailureCode.FASTENER_FIT_MISMATCH,
            ),
        ),
    ),
    MechanicalCase(
        id="manifold",
        family="manifold",
        title="Intersecting-port manifold",
        builder="manifold",
        parameters=(
            ParameterSpec("body_x", 60.0, tolerance=0.05),
            ParameterSpec("body_y", 30.0, tolerance=0.05),
            ParameterSpec("body_z", 20.0, tolerance=0.05),
            ParameterSpec("main_bore_diameter", 8.0, tolerance=0.05),
            ParameterSpec("port_diameter", 5.0, tolerance=0.05),
            ParameterSpec("port_count", 3.0, unit="count"),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb_obb", "manifold", (60.0, 30.0, 20.0), "mm", 0.05),
            MeasurementSpec("main-passage", "cylinder", "manifold", (8.0, "axis-x", "through"), "mm", 0.05),
            MeasurementSpec("cross-ports", "bore_network", "manifold", (3.0, 5.0, "all-connected"), "mixed", 0.05),
            MeasurementSpec("port-wall", "wall_thickness", "critical-port-zones", (2.0, "minimum"), "mm", 0.05),
        ),
        expected_part_names=("manifold",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "disconnected-port",
                "stop one cross-port 1.0 mm before the main passage",
                FailureCode.BORE_OBSTRUCTED,
            ),
        ),
    ),
    MechanicalCase(
        id="hinge",
        family="hinge",
        title="Three-part alternating-knuckle hinge",
        builder="hinge",
        parameters=(
            ParameterSpec("leaf_length", 40.0, tolerance=0.05),
            ParameterSpec("leaf_width", 16.0, tolerance=0.05),
            ParameterSpec("leaf_thickness", 2.0, tolerance=0.05),
            ParameterSpec("knuckle_outer_diameter", 6.0, tolerance=0.05),
            ParameterSpec("knuckle_bore_diameter", 3.4, tolerance=0.05),
            ParameterSpec("pin_diameter", 3.0, tolerance=0.05),
            ParameterSpec("radial_clearance", 0.2, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("leaf-a-axis", "coaxial_cylinders", "leaf-a", (3.4, "axis-x"), "mm", 0.05),
            MeasurementSpec("leaf-b-axis", "coaxial_cylinders", "leaf-b", (3.4, "axis-x"), "mm", 0.05),
            MeasurementSpec("pin-clearance", "clearance", "posed-hinge", (0.2, "radial-minimum"), "mm", 0.05),
            MeasurementSpec("pair-matrix", "assembly_pairs", "all-intended-bodies", (3.0, "exact-count", "no-interference"), "count", None),
        ),
        expected_part_names=("leaf-a", "leaf-b", "pin"),
        expected_solid_count=3,
        intended_assembly_pair_count=3,
        lifecycle=_lifecycle(assembly=True),
        mutations=(
            MutationSpec(
                "offset-knuckle-axis",
                "offset leaf-b's knuckle axis by 0.4 mm",
                FailureCode.ASSEMBLY_INTERFERENCE,
            ),
        ),
    ),
    MechanicalCase(
        id="threaded-cap",
        family="threaded cap",
        title="Internally threaded cylindrical cap",
        builder="threaded-cap",
        parameters=(
            ParameterSpec("outer_diameter", 32.0, tolerance=0.05),
            ParameterSpec("height", 18.0, tolerance=0.05),
            ParameterSpec("thread_major_diameter", 24.0, tolerance=0.10),
            ParameterSpec("thread_pitch", 2.0, tolerance=0.05),
            ParameterSpec("thread_depth", 12.0, tolerance=0.10),
            ParameterSpec("thread_handedness", 1.0, unit="right-hand"),
        ),
        measurements=(
            MeasurementSpec("bounds", "aabb", "threaded-cap", (32.0, 32.0, 18.0), "mm", 0.05),
            MeasurementSpec("thread-envelope", "helical_surface", "internal-thread", (24.0, 2.0, 12.0, "right-hand"), "mixed", 0.10),
            MeasurementSpec("cap-floor", "wall_thickness", "cap-floor", (4.0, "minimum"), "mm", 0.05),
        ),
        expected_part_names=("threaded-cap",),
        expected_solid_count=1,
        intended_assembly_pair_count=0,
        lifecycle=_lifecycle(assembly=False),
        mutations=(
            MutationSpec(
                "wrong-thread-pitch",
                "build a right-hand 2.5 mm pitch groove",
                FailureCode.BORE_PROFILE_MISMATCH,
            ),
        ),
    ),
    MechanicalCase(
        id="multi-solid-reference-assembly",
        family="multi-solid reference assembly",
        title="Nested three-solid reference assembly",
        builder="multi-solid-reference-assembly",
        parameters=(
            ParameterSpec("board_x", 40.0, tolerance=0.05),
            ParameterSpec("board_y", 30.0, tolerance=0.05),
            ParameterSpec("board_z", 2.0, tolerance=0.05),
            ParameterSpec("connector_x", 10.0, tolerance=0.05),
            ParameterSpec("connector_y", 10.0, tolerance=0.05),
            ParameterSpec("connector_z", 8.0, tolerance=0.05),
            ParameterSpec("sensor_x", 8.0, tolerance=0.05),
            ParameterSpec("sensor_y", 8.0, tolerance=0.05),
            ParameterSpec("sensor_z", 5.0, tolerance=0.05),
        ),
        measurements=(
            MeasurementSpec("solid-identity", "topology_inventory", "nested-compound", (3.0, "stable-ids", "transforms-preserved"), "count", None),
            MeasurementSpec("per-solid-bounds", "aabb_obb", "all-solids", (3.0, "complete"), "count", None),
            MeasurementSpec("pair-matrix", "assembly_pairs", "all-solids", (3.0, "exact-count", "no-interference"), "count", None),
        ),
        expected_part_names=("reference-assembly",),
        expected_solid_count=3,
        intended_assembly_pair_count=3,
        lifecycle=_lifecycle(assembly=True),
        mutations=(
            MutationSpec(
                "duplicate-solid",
                "insert a coincident duplicate of the connector solid",
                FailureCode.TOPOLOGY_DUPLICATE_SOLID,
            ),
        ),
    ),
)

MECHANICAL_CASE_IDS = tuple(case.id for case in MECHANICAL_CASES)
_MECHANICAL_CASE_BY_ID = {case.id: case for case in MECHANICAL_CASES}

if (
    len(MECHANICAL_CASES) != 10
    or len(_MECHANICAL_CASE_BY_ID) != 10
    or len({case.family for case in MECHANICAL_CASES}) != 10
):
    raise RuntimeError("Goal 5 mechanical registry must contain exactly ten unique cases")


def mechanical_case(case_id: str) -> MechanicalCase:
    """Return a canonical case by id."""

    try:
        return _MECHANICAL_CASE_BY_ID[case_id]
    except KeyError as exc:
        raise KeyError(f"unknown mechanical case {case_id!r}") from exc
