"""Model-free execution of the Goal 5 mechanical fixture registry.

The registry alone is not proof.  This module materializes each CadQuery
fixture, independently re-imports and measures its STEP artifacts, evaluates
the declared conditions, verifies all-solid assembly policies where
applicable, and publishes a hash-closed deterministic fixture package only
for passing baselines.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import EvaluationMode, LIFECYCLE_STAGE_ORDER, LifecycleStage, Outcome
from .fixtures import BuiltMechanicalFixture, build_mechanical_fixture
from .lifecycle import CaseEvaluation, StageResult
from .mechanical_cases import MechanicalCase, MeasurementSpec, mechanical_case
from .taxonomy import FailureCode

MECHANICAL_OBSERVATION_SCHEMA_VERSION = "mechanical-observation.v1"
MECHANICAL_FIXTURE_PACKAGE_SCHEMA_VERSION = "mechanical-fixture-package.v1"
_BREP_UNCERTAINTY_MM = 1e-7


@dataclass(frozen=True)
class MeasurementObservation:
    """One actual, hash-bound condition result from an exported fixture."""

    measurement_id: str
    condition_stage: LifecycleStage
    outcome: Outcome
    method: str
    expected: tuple[float | str | bool, ...]
    observed: tuple[float | str | bool, ...]
    unit: str
    tolerance: float | None
    uncertainty_mm: float | None
    artifact_sha256: tuple[str, ...]
    topology_refs: tuple[str, ...] = ()
    failure_code: FailureCode | None = None

    def __post_init__(self) -> None:
        if self.condition_stage not in {
            LifecycleStage.MECHANICAL,
            LifecycleStage.ASSEMBLY,
        }:
            raise ValueError("measurement condition stage must be mechanical or assembly")
        if self.outcome is Outcome.PASS and self.failure_code is not None:
            raise ValueError("passing observation cannot carry a failure code")
        if self.outcome in {Outcome.FAIL, Outcome.ERROR} and self.failure_code is None:
            raise ValueError("failed observation requires a failure code")
        if self.outcome is Outcome.NOT_EVALUATED:
            raise ValueError("executed fixture observations cannot be not_evaluated")
        if not self.artifact_sha256:
            raise ValueError("observation must bind at least one artifact hash")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": MECHANICAL_OBSERVATION_SCHEMA_VERSION,
            "measurement_id": self.measurement_id,
            "condition_stage": self.condition_stage.value,
            "outcome": self.outcome.value,
            "method": self.method,
            "expected": list(self.expected),
            "observed": list(self.observed),
            "unit": self.unit,
            "tolerance": self.tolerance,
            "uncertainty_mm": self.uncertainty_mm,
            "artifact_sha256": list(self.artifact_sha256),
            "topology_refs": list(self.topology_refs),
            "failure_code": self.failure_code.value if self.failure_code else None,
        }


@dataclass(frozen=True)
class ExecutedMechanicalEvaluation:
    """Fixture artifacts, actual observations, and denominator-safe result."""

    fixture: BuiltMechanicalFixture
    observations: tuple[MeasurementObservation, ...]
    evaluation: CaseEvaluation
    package_path: Path | None = None
    package_sha256: str | None = None

    def __post_init__(self) -> None:
        if (self.package_path is None) != (self.package_sha256 is None):
            raise ValueError("package path and SHA must be present together")

    def to_dict(self) -> dict[str, object]:
        return {
            "fixture": self.fixture.to_dict(),
            "observations": [observation.to_dict() for observation in self.observations],
            "evaluation": self.evaluation.to_dict(),
            "package": (
                None
                if self.package_path is None
                else {
                    "path": str(self.package_path),
                    "sha256": self.package_sha256,
                    "schema_version": MECHANICAL_FIXTURE_PACKAGE_SCHEMA_VERSION,
                }
            ),
        }


def _spec(case: MechanicalCase, measurement_id: str) -> MeasurementSpec:
    return next(item for item in case.measurements if item.id == measurement_id)


def _hashes(fixture: BuiltMechanicalFixture) -> tuple[str, ...]:
    return tuple(part.step_sha256 for part in fixture.parts)


def _refs(feature: dict[str, Any]) -> tuple[str, ...]:
    refs = feature.get("topology_refs", [])
    return tuple(
        f"{feature.get('artifact_sha256')}:{ref.get('solid_id')}:{ref.get('kind')}:{ref.get('index')}"
        for ref in refs
        if isinstance(ref, dict)
    )


def _observation(
    fixture: BuiltMechanicalFixture,
    spec: MeasurementSpec,
    *,
    stage: LifecycleStage = LifecycleStage.MECHANICAL,
    passed: bool,
    method: str,
    observed: tuple[float | str | bool, ...],
    failure_code: FailureCode,
    uncertainty_mm: float | None = _BREP_UNCERTAINTY_MM,
    topology_refs: tuple[str, ...] = (),
) -> MeasurementObservation:
    return MeasurementObservation(
        measurement_id=spec.id,
        condition_stage=stage,
        outcome=Outcome.PASS if passed else Outcome.FAIL,
        method=method,
        expected=spec.expected,
        observed=observed,
        unit=spec.unit,
        tolerance=spec.tolerance,
        uncertainty_mm=uncertainty_mm,
        artifact_sha256=_hashes(fixture),
        topology_refs=topology_refs,
        failure_code=None if passed else failure_code,
    )


def _measure_parts(fixture: BuiltMechanicalFixture, case: MechanicalCase) -> dict[str, dict[str, Any]]:
    try:
        from cad_runner.step_measurements import measure_step_file
    except ImportError as exc:  # pragma: no cover - only a broken workspace install
        raise RuntimeError("lattice-cad-runner is required to execute mechanical evals") from exc

    wall_probes: dict[str, list[dict[str, object]]] = {}
    if case.id == "clamp":
        wall_probes["clamp"] = [
            {
                "id": "main-bore-radial-section",
                "point_mm": [0.0, -15.0, 0.0],
                "normal": [0.0, -1.0, 0.0],
                "max_distance_mm": 20.0,
                "critical_zone_id": "main-bore-radial-section",
                "sample_spacing_mm": 0.25,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            }
        ]
    elif case.id == "enclosure":
        wall_probes["enclosure"] = [
            {
                "id": "negative-x-shell",
                "point_mm": [-40.0, 0.0, 12.0],
                "normal": [-1.0, 0.0, 0.0],
                "max_distance_mm": 5.0,
                "critical_zone_id": "negative-x-shell",
                "sample_spacing_mm": 0.5,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            },
            {
                "id": "negative-y-shell",
                "point_mm": [0.0, -30.0, 12.0],
                "normal": [0.0, -1.0, 0.0],
                "max_distance_mm": 5.0,
                "critical_zone_id": "negative-y-shell",
                "sample_spacing_mm": 0.5,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            },
            {
                "id": "floor",
                "point_mm": [0.0, 0.0, 0.0],
                "normal": [0.0, 0.0, -1.0],
                "max_distance_mm": 5.0,
                "critical_zone_id": "floor",
                "sample_spacing_mm": 0.5,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            },
        ]
    elif case.id == "manifold":
        wall_probes["manifold"] = [
            {
                "id": "right-port-outer-web",
                "point_mm": [30.0, 0.0, 17.0],
                "normal": [1.0, 0.0, 0.0],
                "max_distance_mm": 12.0,
                "critical_zone_id": "right-port-outer-web",
                "sample_spacing_mm": 0.5,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            }
        ]
    elif case.id == "threaded-cap":
        wall_probes["threaded-cap"] = [
            {
                "id": "cap-floor-axis",
                "point_mm": [0.0, 0.0, 0.0],
                "normal": [0.0, 0.0, -1.0],
                "max_distance_mm": 6.0,
                "critical_zone_id": "cap-floor-axis",
                "sample_spacing_mm": 0.25,
                "coverage_fraction": 1.0,
                "required_coverage_fraction": 1.0,
            }
        ]

    measured: dict[str, dict[str, Any]] = {}
    for part in fixture.parts:
        result = measure_step_file(
            part.step_path,
            expected_sha256=part.step_sha256,
            wall_probes=wall_probes.get(part.name, ()),
        )
        if result.get("status") != "ok" or not isinstance(result.get("facts"), dict):
            raise RuntimeError(
                f"{fixture.case_id}:{part.name} STEP measurement failed: {result.get('error')}"
            )
        measured[part.name] = result["facts"]
    return measured


def _axis_matches(actual: list[float], expected: tuple[float, float, float]) -> bool:
    return abs(sum(a * b for a, b in zip(actual, expected, strict=True))) >= 1.0 - 1e-6


def _radial_error(
    center: list[float], expected_center: tuple[float, float, float], axis: tuple[float, float, float]
) -> float:
    delta = [center[index] - expected_center[index] for index in range(3)]
    axial = sum(delta[index] * axis[index] for index in range(3))
    radial = [delta[index] - axial * axis[index] for index in range(3)]
    return math.sqrt(sum(value * value for value in radial))


def _nearest_surface(
    facts: dict[str, Any],
    *,
    expected_diameter: float,
    axis: tuple[float, float, float],
    center: tuple[float, float, float],
) -> tuple[dict[str, Any] | None, float]:
    candidates = [
        item
        for item in facts["cylindrical_surfaces"]
        if _axis_matches(item["axis"], axis)
    ]
    if not candidates:
        return None, math.inf
    selected = min(
        candidates,
        key=lambda item: (
            _radial_error(item["center_mm"], center, axis)
            + abs(float(item["diameter_mm"]) - expected_diameter),
            item["face_index"],
        ),
    )
    return selected, _radial_error(selected["center_mm"], center, axis)


def _bounds_observation(
    fixture: BuiltMechanicalFixture,
    case: MechanicalCase,
    facts: dict[str, Any],
) -> MeasurementObservation:
    spec = _spec(case, "bounds")
    expected = tuple(float(value) for value in spec.expected[:3])
    aabb = tuple(
        float(facts["bounding_box_mm"][key])
        for key in ("x_size", "y_size", "z_size")
    )
    tolerance = float(spec.tolerance or 0.0)
    aabb_ok = all(abs(actual - target) <= tolerance for actual, target in zip(aabb, expected, strict=True))
    observed: tuple[float | str | bool, ...] = aabb
    passed = aabb_ok
    method = "OpenCascade axis-aligned bound"
    failure = FailureCode.BOUNDS_AABB_OUT_OF_TOLERANCE
    if spec.kind == "aabb_obb":
        obb = tuple(float(value) for value in facts["oriented_bounding_box_mm"]["size_mm"])
        observed = (*aabb, "obb", *obb)
        # This fixture contract declares dimensions in the canonical XYZ
        # frame, so AABB is the conformance basis.  OBB remains actual evidence
        # but is not compared to an undeclared orientation expectation.
        method = "OpenCascade axis-aligned conformance bound plus measured oriented bound"
    return _observation(
        fixture,
        spec,
        passed=passed,
        method=method,
        observed=observed,
        failure_code=failure,
    )


def _surface_observation(
    fixture: BuiltMechanicalFixture,
    spec: MeasurementSpec,
    facts: dict[str, Any],
    *,
    expected_diameter: float,
    axis: tuple[float, float, float],
    center: tuple[float, float, float],
    require_through: bool | None,
    diameter_failure: FailureCode = FailureCode.BORE_DIAMETER_OUT_OF_TOLERANCE,
    require_complete_profile: bool | None = None,
    expected_depth: float | None = None,
) -> MeasurementObservation:
    feature, center_error = _nearest_surface(
        facts,
        expected_diameter=expected_diameter,
        axis=axis,
        center=center,
    )
    tolerance = float(spec.tolerance or 0.0)
    if feature is None:
        return _observation(
            fixture,
            spec,
            passed=False,
            method="OpenCascade cylindrical-surface inventory",
            observed=("missing",),
            failure_code=FailureCode.BORE_MISSING,
        )
    diameter_ok = abs(float(feature["diameter_mm"]) - expected_diameter) <= tolerance
    axis_ok = center_error <= tolerance
    through_ok = require_through is None or feature["through"] is require_through
    profile_ok = (
        require_complete_profile is None
        or feature["circumferential_coverage_complete"] is require_complete_profile
    )
    depth_ok = expected_depth is None or abs(float(feature["depth_mm"]) - expected_depth) <= tolerance
    if not through_ok:
        failure = FailureCode.BORE_NOT_THROUGH if require_through else FailureCode.BORE_PROFILE_MISMATCH
    elif not diameter_ok:
        failure = diameter_failure
    elif not axis_ok:
        failure = FailureCode.BORE_AXIS_OUT_OF_TOLERANCE
    elif not depth_ok:
        failure = FailureCode.BORE_DEPTH_OUT_OF_TOLERANCE
    else:
        failure = FailureCode.BORE_PROFILE_MISMATCH
    return _observation(
        fixture,
        spec,
        passed=diameter_ok and axis_ok and through_ok and profile_ok and depth_ok,
        method="OpenCascade BREP cylindrical surface, axis, depth, and end openness",
        observed=(
            float(feature["diameter_mm"]),
            *tuple(float(value) for value in feature["axis"]),
            center_error,
            float(feature["depth_mm"]),
            bool(feature["through"]),
            bool(feature["circumferential_coverage_complete"]),
        ),
        failure_code=failure,
        uncertainty_mm=float(feature.get("uncertainty_mm", _BREP_UNCERTAINTY_MM)),
        topology_refs=_refs(feature),
    )


def _pattern_observation(
    fixture: BuiltMechanicalFixture,
    spec: MeasurementSpec,
    facts: dict[str, Any],
    *,
    expected_centers: tuple[tuple[float, float, float], ...],
    expected_diameter: float,
    axis: tuple[float, float, float],
) -> MeasurementObservation:
    tolerance = float(spec.tolerance or 0.0)
    candidates = [
        item
        for item in facts["cylindrical_surfaces"]
        if _axis_matches(item["axis"], axis)
        and abs(float(item["diameter_mm"]) - expected_diameter) <= max(tolerance, 0.2)
    ]
    remaining = list(candidates)
    selected: list[tuple[dict[str, Any], float]] = []
    for center in expected_centers:
        if not remaining:
            break
        feature = min(
            remaining,
            key=lambda item: _radial_error(item["center_mm"], center, axis),
        )
        remaining.remove(feature)
        selected.append((feature, _radial_error(feature["center_mm"], center, axis)))
    center_errors = [error for _feature, error in selected]
    diameter_errors = [
        abs(float(feature["diameter_mm"]) - expected_diameter)
        for feature, _error in selected
    ]
    count_ok = len(selected) == len(expected_centers) == len(candidates)
    center_ok = bool(center_errors) and max(center_errors) <= tolerance
    diameter_ok = bool(diameter_errors) and max(diameter_errors) <= tolerance
    through_ok = bool(selected) and all(feature["through"] is True for feature, _ in selected)
    passed = count_ok and center_ok and diameter_ok and through_ok
    failure = (
        FailureCode.BORE_AXIS_OUT_OF_TOLERANCE
        if center_errors and max(center_errors) > tolerance
        else FailureCode.BORE_DIAMETER_OUT_OF_TOLERANCE
        if diameter_errors and max(diameter_errors) > tolerance
        else FailureCode.BORE_NOT_THROUGH
        if selected and not through_ok
        else FailureCode.BORE_MISSING
    )
    refs = tuple(ref for feature, _ in selected for ref in _refs(feature))
    return _observation(
        fixture,
        spec,
        passed=passed,
        method="maximum-cardinality BREP cylindrical-pattern matching",
        observed=(
            len(candidates),
            max(center_errors, default=math.inf),
            max(diameter_errors, default=math.inf),
            through_ok,
        ),
        failure_code=failure,
        topology_refs=refs,
    )


def _wall_observation(
    fixture: BuiltMechanicalFixture,
    spec: MeasurementSpec,
    facts: dict[str, Any],
) -> MeasurementObservation:
    expected_minimum = float(spec.expected[0])
    measured = facts.get("minimum_wall_thickness_mm")
    complete = facts.get("wall_thickness_evidence_complete") is True
    summaries = facts.get("wall_thickness_solid_summaries", [])
    uncertainty = max(
        (
            float(summary.get("uncertainty_mm", 0.0))
            for summary in summaries
            if isinstance(summary, dict)
        ),
        default=0.0,
    )
    numeric = isinstance(measured, (int, float)) and not isinstance(measured, bool) and math.isfinite(measured)
    tolerance = float(spec.tolerance or 0.0)
    passed = (
        complete
        and numeric
        and float(measured) + tolerance - uncertainty >= expected_minimum
    )
    failure = FailureCode.WALL_BELOW_MINIMUM if numeric and float(measured) < expected_minimum else FailureCode.MEASUREMENT_INADEQUATE_COVERAGE
    return _observation(
        fixture,
        spec,
        passed=passed,
        method="exact BREP critical-zone ray intersections with declared bounded spacing",
        observed=(
            float(measured) if numeric else "missing",
            str(facts.get("wall_thickness_scope")),
            complete,
        ),
        failure_code=failure,
        uncertainty_mm=uncertainty,
        topology_refs=tuple(
            f"{fixture.parts[0].step_sha256}:{probe.get('solid_id')}:{probe.get('id')}"
            for probe in facts.get("wall_thickness_probes", [])
            if isinstance(probe, dict)
        ),
    )


def _load_shape(part_path: Path) -> Any:
    try:
        import cadquery as cq
    except ImportError as exc:  # pragma: no cover - only a broken workspace install
        raise RuntimeError("CadQuery is required to execute mechanical evals") from exc
    return cq.importers.importStep(str(part_path)).val()


def _material_at(shape: Any, point: tuple[float, float, float]) -> bool:
    import cadquery as cq

    result = shape.isInside(cq.Vector(*point), tolerance=_BREP_UNCERTAINTY_MM)
    if type(result) is not bool:
        raise RuntimeError("OpenCascade returned a non-boolean material classification")
    return result


def _keyway_dimensions(shape: Any, nominal_radius: float) -> tuple[float, float, tuple[str, ...]]:
    side_x: list[float] = []
    outer_y: list[float] = []
    refs: list[str] = []
    for index, face in enumerate(shape.Faces()):
        if face.geomType() != "PLANE":
            continue
        vertices = [vertex.Center().toTuple() for vertex in face.Vertices()]
        if not vertices:
            continue
        xs = [point[0] for point in vertices]
        ys = [point[1] for point in vertices]
        zs = [point[2] for point in vertices]
        if max(zs) - min(zs) < 19.9:
            continue
        if max(xs) - min(xs) <= 1e-6 and max(ys) > nominal_radius:
            side_x.append(sum(xs) / len(xs))
            refs.append(f"face:{index}")
        if max(ys) - min(ys) <= 1e-6 and max(xs) - min(xs) >= 2.9:
            outer_y.append(sum(ys) / len(ys))
            refs.append(f"face:{index}")
    if len(side_x) < 2 or not outer_y:
        raise RuntimeError("keyway BREP faces could not be resolved")
    return max(side_x) - min(side_x), max(outer_y) - nominal_radius, tuple(refs)


def _thread_groove_centers(shape: Any, *, angle: float, resolution_mm: float) -> list[float]:
    import cadquery as cq

    radius = 12.25
    samples = []
    for index in range(round((16.5 - 4.5) / resolution_mm) + 1):
        z = 4.5 + index * resolution_mm
        material = shape.isInside(
            cq.Vector(radius * math.cos(angle), radius * math.sin(angle), z),
            tolerance=_BREP_UNCERTAINTY_MM,
        )
        if type(material) is not bool:
            raise RuntimeError("thread sampling returned a non-boolean state")
        samples.append((z, material))
    runs: list[tuple[float, float]] = []
    start = None
    for z, material in samples:
        if not material and start is None:
            start = z
        elif material and start is not None:
            runs.append((start, z - resolution_mm))
            start = None
    if start is not None:
        runs.append((start, samples[-1][0]))
    return [
        (start_z + end_z) / 2.0
        for start_z, end_z in runs
        if end_z - start_z >= resolution_mm * 2.0
    ]


def _thread_profile(shape: Any) -> tuple[float, str, float]:
    resolution = 0.05
    zero = _thread_groove_centers(shape, angle=0.0, resolution_mm=resolution)
    quarter = _thread_groove_centers(
        shape, angle=math.pi / 2.0, resolution_mm=resolution
    )
    if len(zero) < 3 or len(quarter) < 3:
        raise RuntimeError("bounded thread sampling did not resolve enough groove turns")
    pitches = [right - left for left, right in zip(zero, zero[1:])]
    pitch = statistics.median(pitches)
    if max(abs(value - pitch) for value in pitches) > resolution * 2.0:
        raise RuntimeError("bounded thread sampling produced inconsistent pitch")
    shifts = [min(quarter, key=lambda value: abs(value - center)) - center for center in zero]
    phase_shift = statistics.median(shifts)
    handedness = "right-hand" if phase_shift > 0.0 else "left-hand"
    return pitch, handedness, resolution


def _intersection_matrix(shapes: list[Any]) -> tuple[list[float], int]:
    volumes = []
    for left_index in range(len(shapes)):
        for right_index in range(left_index + 1, len(shapes)):
            volume = float(shapes[left_index].intersect(shapes[right_index]).Volume())
            volumes.append(max(0.0, volume))
    return volumes, len(volumes)


def _evaluate_conditions(
    fixture: BuiltMechanicalFixture,
    case: MechanicalCase,
    measured: dict[str, dict[str, Any]],
) -> tuple[MeasurementObservation, ...]:
    observations: list[MeasurementObservation] = []

    if case.id == "clamp":
        facts = measured["clamp"]
        observations.append(_bounds_observation(fixture, case, facts))
        observations.append(
            _surface_observation(
                fixture,
                _spec(case, "main-bore"),
                facts,
                expected_diameter=12.0,
                axis=(0.0, 0.0, 1.0),
                center=(0.0, 0.0, 0.0),
                require_through=True,
                require_complete_profile=False,
            )
        )
        pinch = [
            item
            for item in facts["cylindrical_surfaces"]
            if _axis_matches(item["axis"], (1.0, 0.0, 0.0))
            and _radial_error(item["center_mm"], (0.0, 10.0, 0.0), (1.0, 0.0, 0.0)) <= 0.05
        ]
        pinch_ok = (
            len(pinch) == 2
            and all(abs(float(item["diameter_mm"]) - 4.5) <= 0.05 for item in pinch)
            and all(item["through"] is True for item in pinch)
        )
        observations.append(
            _observation(
                fixture,
                _spec(case, "pinch-hole"),
                passed=pinch_ok,
                method="coaxial BREP surface-set measurement across the clamp split",
                observed=(len(pinch), *(float(item["diameter_mm"]) for item in pinch)),
                failure_code=FailureCode.BORE_PROFILE_MISMATCH,
                topology_refs=tuple(ref for item in pinch for ref in _refs(item)),
            )
        )
        observations.append(_wall_observation(fixture, _spec(case, "critical-wall"), facts))

    elif case.id == "bracket":
        facts = measured["bracket"]
        observations.extend(
            (
                _bounds_observation(fixture, case, facts),
                _surface_observation(
                    fixture,
                    _spec(case, "base-hole"),
                    facts,
                    expected_diameter=4.5,
                    axis=(0.0, 0.0, 1.0),
                    center=(15.0, 5.0, 0.0),
                    require_through=True,
                ),
                _surface_observation(
                    fixture,
                    _spec(case, "upright-hole"),
                    facts,
                    expected_diameter=4.5,
                    axis=(0.0, 1.0, 0.0),
                    center=(-15.0, 0.0, 20.0),
                    require_through=True,
                ),
            )
        )

    elif case.id == "standoff":
        facts = measured["standoff"]
        observations.append(_bounds_observation(fixture, case, facts))
        bore = _surface_observation(
            fixture,
            _spec(case, "coaxial-bore"),
            facts,
            expected_diameter=3.4,
            axis=(0.0, 0.0, 1.0),
            center=(0.0, 0.0, 7.5),
            require_through=True,
            expected_depth=15.0,
        )
        observations.append(bore)
        surface, _error = _nearest_surface(
            facts,
            expected_diameter=3.4,
            axis=(0.0, 0.0, 1.0),
            center=(0.0, 0.0, 7.5),
        )
        radial_wall = (
            (float(facts["bounding_box_mm"]["x_size"]) - float(surface["diameter_mm"])) / 2.0
            if surface is not None
            else math.nan
        )
        observations.append(
            _observation(
                fixture,
                _spec(case, "radial-wall"),
                passed=math.isfinite(radial_wall) and radial_wall >= 2.3 - 0.05,
                method="exact coaxial outer/bore BREP radius difference",
                observed=(radial_wall,),
                failure_code=FailureCode.WALL_BELOW_MINIMUM,
                topology_refs=() if surface is None else _refs(surface),
            )
        )

    elif case.id == "enclosure":
        facts = measured["enclosure"]
        observations.extend(
            (
                _bounds_observation(fixture, case, facts),
                _wall_observation(fixture, _spec(case, "shell-wall"), facts),
                _pattern_observation(
                    fixture,
                    _spec(case, "boss-pattern"),
                    facts,
                    expected_centers=tuple(
                        (x, y, 4.0)
                        for x, y in ((-30.0, -20.0), (-30.0, 20.0), (30.0, -20.0), (30.0, 20.0))
                    ),
                    expected_diameter=4.0,
                    axis=(0.0, 0.0, 1.0),
                ),
            )
        )
        material = _material_at(_load_shape(fixture.parts[0].step_path), (39.0, 0.0, 10.0))
        observations.append(
            _observation(
                fixture,
                _spec(case, "connector-opening"),
                passed=not material,
                method="exact OpenCascade solid classifier inside required opening envelope",
                observed=("material" if material else "open", 39.0, 0.0, 10.0),
                failure_code=FailureCode.CLEARANCE_OBSTRUCTED,
            )
        )

    elif case.id == "adapter":
        facts = measured["adapter"]
        observations.extend(
            (
                _bounds_observation(fixture, case, facts),
                _surface_observation(
                    fixture,
                    _spec(case, "pilot"),
                    facts,
                    expected_diameter=22.0,
                    axis=(0.0, 0.0, 1.0),
                    center=(0.0, 0.0, 2.5),
                    require_through=True,
                ),
                _pattern_observation(
                    fixture,
                    _spec(case, "nema-pattern"),
                    facts,
                    expected_centers=tuple((x, y, 2.5) for x in (-15.5, 15.5) for y in (-15.5, 15.5)),
                    expected_diameter=3.4,
                    axis=(0.0, 0.0, 1.0),
                ),
                _pattern_observation(
                    fixture,
                    _spec(case, "target-pattern"),
                    facts,
                    expected_centers=tuple((x, y, 2.5) for x in (-10.0, 10.0) for y in (-10.0, 10.0)),
                    expected_diameter=2.9,
                    axis=(0.0, 0.0, 1.0),
                ),
            )
        )

    elif case.id == "shaft-hub":
        facts = measured["shaft-hub"]
        observations.append(_bounds_observation(fixture, case, facts))
        observations.append(
            _surface_observation(
                fixture,
                _spec(case, "shaft-fit"),
                facts,
                expected_diameter=10.0,
                axis=(0.0, 0.0, 1.0),
                center=(0.0, 0.0, 10.0),
                require_through=True,
                diameter_failure=FailureCode.FASTENER_FIT_MISMATCH,
                require_complete_profile=False,
            )
        )
        observations.append(
            _surface_observation(
                fixture,
                _spec(case, "set-screw-pilot"),
                facts,
                expected_diameter=3.3,
                axis=(1.0, 0.0, 0.0),
                center=(10.0, 0.0, 12.0),
                require_through=True,
            )
        )
        width, depth, refs = _keyway_dimensions(_load_shape(fixture.parts[0].step_path), 5.0)
        observations.append(
            _observation(
                fixture,
                _spec(case, "keyway"),
                passed=abs(width - 3.0) <= 0.05 and abs(depth - 1.5) <= 0.05,
                method="exact BREP keyway side-face and outer-floor separation",
                observed=(width, depth),
                failure_code=FailureCode.BORE_PROFILE_MISMATCH,
                topology_refs=refs,
            )
        )

    elif case.id == "manifold":
        facts = measured["manifold"]
        observations.extend(
            (
                _bounds_observation(fixture, case, facts),
                _surface_observation(
                    fixture,
                    _spec(case, "main-passage"),
                    facts,
                    expected_diameter=8.0,
                    axis=(1.0, 0.0, 0.0),
                    center=(0.0, 0.0, 10.0),
                    require_through=True,
                    require_complete_profile=False,
                ),
            )
        )
        port_spec = _spec(case, "cross-ports")
        port_obs = _pattern_observation(
            fixture,
            port_spec,
            facts,
            expected_centers=tuple((x, 0.0, 17.0) for x in (-20.0, 0.0, 20.0)),
            expected_diameter=5.0,
            axis=(0.0, 0.0, 1.0),
        )
        shape = _load_shape(fixture.parts[0].step_path)
        connected = tuple(not _material_at(shape, (x, 0.0, 14.5)) for x in (-20.0, 0.0, 20.0))
        observations.append(
            _observation(
                fixture,
                port_spec,
                passed=port_obs.outcome is Outcome.PASS and all(connected),
                method="BREP cylindrical pattern plus exact passage-intersection material probes",
                observed=(*port_obs.observed, *connected),
                failure_code=FailureCode.BORE_OBSTRUCTED if not all(connected) else port_obs.failure_code or FailureCode.BORE_MISSING,
                topology_refs=port_obs.topology_refs,
            )
        )
        observations.append(_wall_observation(fixture, _spec(case, "port-wall"), facts))

    elif case.id == "hinge":
        leaf_a = measured["leaf-a"]
        leaf_b = measured["leaf-b"]
        leaf_a_surfaces = [
            item
            for item in leaf_a["cylindrical_surfaces"]
            if _axis_matches(item["axis"], (1.0, 0.0, 0.0))
            and abs(float(item["diameter_mm"]) - 3.4) <= 0.05
        ]
        leaf_b_surface, leaf_b_error = _nearest_surface(
            leaf_b,
            expected_diameter=3.4,
            axis=(1.0, 0.0, 0.0),
            center=(0.0, 0.0, 0.0),
        )
        observations.append(
            _observation(
                fixture,
                _spec(case, "leaf-a-axis"),
                stage=LifecycleStage.ASSEMBLY,
                passed=len(leaf_a_surfaces) == 2
                and all(_radial_error(item["center_mm"], (0.0, 0.0, 0.0), (1.0, 0.0, 0.0)) <= 0.05 for item in leaf_a_surfaces),
                method="all-knuckle BREP coaxial cylindrical-surface inventory",
                observed=(len(leaf_a_surfaces),),
                failure_code=FailureCode.BORE_AXIS_OUT_OF_TOLERANCE,
                topology_refs=tuple(ref for item in leaf_a_surfaces for ref in _refs(item)),
            )
        )
        observations.append(
            _observation(
                fixture,
                _spec(case, "leaf-b-axis"),
                stage=LifecycleStage.ASSEMBLY,
                passed=leaf_b_surface is not None
                and abs(float(leaf_b_surface["diameter_mm"]) - 3.4) <= 0.05
                and leaf_b_error <= 0.05,
                method="BREP leaf-b knuckle axis relative to assembly datum",
                observed=(
                    "missing" if leaf_b_surface is None else float(leaf_b_surface["diameter_mm"]),
                    leaf_b_error,
                ),
                failure_code=FailureCode.BORE_AXIS_OUT_OF_TOLERANCE,
                topology_refs=() if leaf_b_surface is None else _refs(leaf_b_surface),
            )
        )
        pin_facts = measured["pin"]
        pin_diameter = min(
            float(pin_facts["bounding_box_mm"]["y_size"]),
            float(pin_facts["bounding_box_mm"]["z_size"]),
        )
        bore_diameter = float(leaf_b_surface["diameter_mm"]) if leaf_b_surface else math.nan
        clearance = (bore_diameter - pin_diameter) / 2.0 - leaf_b_error
        observations.append(
            _observation(
                fixture,
                _spec(case, "pin-clearance"),
                stage=LifecycleStage.ASSEMBLY,
                passed=math.isfinite(clearance) and clearance >= 0.2 - 0.05,
                method="measured bore/pin radial difference minus measured axis offset",
                observed=(clearance,),
                failure_code=FailureCode.CLEARANCE_BELOW_MINIMUM,
            )
        )
        shapes = [_load_shape(part.step_path) for part in fixture.parts]
        volumes, pair_count = _intersection_matrix(shapes)
        interference = max(volumes, default=0.0)
        observations.append(
            _observation(
                fixture,
                _spec(case, "pair-matrix"),
                stage=LifecycleStage.ASSEMBLY,
                passed=pair_count == 3 and interference <= 1e-9,
                method="complete all-solid OpenCascade pairwise common-volume matrix",
                observed=(pair_count, interference),
                failure_code=FailureCode.ASSEMBLY_INTERFERENCE,
            )
        )

    elif case.id == "threaded-cap":
        facts = measured["threaded-cap"]
        observations.append(_bounds_observation(fixture, case, facts))
        surface, _error = _nearest_surface(
            facts,
            expected_diameter=24.0,
            axis=(0.0, 0.0, 1.0),
            center=(0.0, 0.0, 11.0),
        )
        pitch, handedness, resolution = _thread_profile(_load_shape(fixture.parts[0].step_path))
        envelope_ok = surface is not None and abs(float(surface["diameter_mm"]) - 24.0) <= 0.1
        observations.append(
            _observation(
                fixture,
                _spec(case, "thread-envelope"),
                passed=envelope_ok and abs(pitch - 2.0) <= 0.05 and handedness == "right-hand",
                method="BREP cylindrical envelope plus bounded two-phase helical void sampling",
                observed=(
                    "missing" if surface is None else float(surface["diameter_mm"]),
                    pitch,
                    handedness,
                    resolution,
                ),
                failure_code=FailureCode.BORE_PROFILE_MISMATCH,
                uncertainty_mm=resolution,
                topology_refs=() if surface is None else _refs(surface),
            )
        )
        observations.append(_wall_observation(fixture, _spec(case, "cap-floor"), facts))

    elif case.id == "multi-solid-reference-assembly":
        facts = measured["reference-assembly"]
        solids = facts["solids"]
        duplicate_groups = facts["topology_duplicate_groups"]
        identities_ok = (
            len(solids) == 3
            and len({solid["solid_id"] for solid in solids}) == 3
            and all(isinstance(solid.get("source_transform", {}).get("matrix_3x4"), list) for solid in solids)
            and not any(group.get("coincident") is True for group in duplicate_groups)
        )
        observations.append(
            _observation(
                fixture,
                _spec(case, "solid-identity"),
                stage=LifecycleStage.ASSEMBLY,
                passed=identities_ok,
                method="recursive all-solid STEP topology inventory with stable hash/path IDs",
                observed=(len(solids), len(duplicate_groups), len({solid["solid_id"] for solid in solids})),
                failure_code=FailureCode.TOPOLOGY_DUPLICATE_SOLID if duplicate_groups else FailureCode.TOPOLOGY_SOLID_COUNT_MISMATCH,
                topology_refs=tuple(solid["solid_id"] for solid in solids),
            )
        )
        bounds_complete = all(
            all(float(solid["aabb_mm"][key]) > 0.0 for key in ("x_size", "y_size", "z_size"))
            and len(solid["obb_mm"]["size_mm"]) == 3
            for solid in solids
        )
        observations.append(
            _observation(
                fixture,
                _spec(case, "per-solid-bounds"),
                stage=LifecycleStage.ASSEMBLY,
                passed=len(solids) == 3 and bounds_complete,
                method="complete per-solid OpenCascade AABB and OBB inventory",
                observed=(len(solids), bounds_complete),
                failure_code=FailureCode.TOPOLOGY_SOLID_COUNT_MISMATCH,
                topology_refs=tuple(solid["solid_id"] for solid in solids),
            )
        )
        loaded = _load_shape(fixture.parts[0].step_path)
        shapes = loaded.Solids()
        volumes, pair_count = _intersection_matrix(shapes)
        interference = max(volumes, default=0.0)
        observations.append(
            _observation(
                fixture,
                _spec(case, "pair-matrix"),
                stage=LifecycleStage.ASSEMBLY,
                passed=pair_count == 3 and interference <= 1e-9,
                method="complete all-solid OpenCascade pairwise common-volume matrix",
                observed=(pair_count, interference),
                failure_code=FailureCode.ASSEMBLY_INTERFERENCE,
            )
        )
    else:  # pragma: no cover - registry import-time invariant
        raise RuntimeError(f"no evaluator for mechanical case {case.id!r}")

    actual_ids = tuple(observation.measurement_id for observation in observations)
    expected_ids = tuple(spec.id for spec in case.measurements)
    if actual_ids != expected_ids:
        raise RuntimeError(
            f"{case.id}: evaluator emitted measurement order {actual_ids!r}, expected {expected_ids!r}"
        )
    return tuple(observations)


def _package_manifest(fixture: BuiltMechanicalFixture) -> dict[str, object]:
    return {
        "schema_version": MECHANICAL_FIXTURE_PACKAGE_SCHEMA_VERSION,
        "case_id": fixture.case_id,
        "fixture_schema_version": fixture.fixture_schema_version,
        "source_spec_sha256": fixture.source_spec_sha256,
        "parts": [
            {
                "name": part.name,
                "member": f"geometry/{part.step_path.name}",
                "sha256": part.step_sha256,
                "size_bytes": part.step_path.stat().st_size,
                "solid_count": part.solid_count,
            }
            for part in fixture.parts
        ],
    }


def _verify_fixture_package(path: Path, expected_manifest: dict[str, object]) -> str:
    package_bytes = path.read_bytes()
    if not package_bytes:
        raise RuntimeError("mechanical fixture package is empty")
    with zipfile.ZipFile(path, "r") as archive:
        expected_members = {"manifest.json"} | {
            str(part["member"]) for part in expected_manifest["parts"]
        }
        if set(archive.namelist()) != expected_members:
            raise RuntimeError("mechanical fixture package member set is not closed")
        decoded = json.loads(archive.read("manifest.json"))
        if decoded != expected_manifest:
            raise RuntimeError("mechanical fixture package manifest mismatch")
        for part in expected_manifest["parts"]:
            content = archive.read(str(part["member"]))
            if len(content) != part["size_bytes"] or hashlib.sha256(content).hexdigest() != part["sha256"]:
                raise RuntimeError(f"mechanical fixture package hash mismatch: {part['member']}")
    return hashlib.sha256(package_bytes).hexdigest()


def _publish_fixture_package(
    fixture: BuiltMechanicalFixture, output_dir: Path
) -> tuple[Path, str]:
    final_path = output_dir / "verified-fixture-package.zip"
    if final_path.exists():
        raise FileExistsError(f"refusing to overwrite fixture package: {final_path}")
    manifest = _package_manifest(fixture)
    manifest_bytes = json.dumps(
        manifest, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    with tempfile.NamedTemporaryFile(
        prefix=".fixture-package-", suffix=".zip", dir=output_dir, delete=False
    ) as temporary:
        staged_path = Path(temporary.name)
    try:
        with zipfile.ZipFile(staged_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for member, content in [
                ("manifest.json", manifest_bytes),
                *[
                    (f"geometry/{part.step_path.name}", part.step_path.read_bytes())
                    for part in fixture.parts
                ],
            ]:
                info = zipfile.ZipInfo(member, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = 0o100444 << 16
                archive.writestr(info, content)
        with staged_path.open("rb") as stream:
            os.fsync(stream.fileno())
        digest = _verify_fixture_package(staged_path, manifest)
        os.link(staged_path, final_path)
        directory_fd = os.open(output_dir, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        if _verify_fixture_package(final_path, manifest) != digest:
            final_path.unlink(missing_ok=True)
            raise RuntimeError("published fixture package changed after verified link")
        return final_path, digest
    finally:
        staged_path.unlink(missing_ok=True)


def _unique_failure_codes(
    observations: tuple[MeasurementObservation, ...],
) -> tuple[FailureCode, ...]:
    result: list[FailureCode] = []
    for observation in observations:
        if observation.failure_code is not None and observation.failure_code not in result:
            result.append(observation.failure_code)
    return tuple(result)


def _stage_vector(
    case: MechanicalCase,
    observations: tuple[MeasurementObservation, ...],
    *,
    package_sha256: str | None,
) -> tuple[StageResult, ...]:
    artifact_refs = tuple(f"sha256:{digest}" for digest in _hashes_from_observations(observations))
    rows = []
    for stage in LIFECYCLE_STAGE_ORDER:
        applicable = case.is_applicable(stage)
        if not applicable or stage in {LifecycleStage.PHYSICAL, LifecycleStage.RELEASED}:
            rows.append(StageResult(stage, applicable, Outcome.NOT_EVALUATED))
            continue
        if stage is LifecycleStage.EXECUTABLE:
            rows.append(StageResult(stage, True, Outcome.PASS, evidence_refs=artifact_refs))
            continue
        if stage is LifecycleStage.MEASURED:
            rows.append(StageResult(stage, True, Outcome.PASS, evidence_refs=artifact_refs))
            continue
        if stage in {LifecycleStage.MECHANICAL, LifecycleStage.ASSEMBLY}:
            stage_observations = [
                observation
                for observation in observations
                if observation.condition_stage is stage
            ]
            failed = [
                observation
                for observation in stage_observations
                if observation.outcome is not Outcome.PASS
            ]
            rows.append(
                StageResult(
                    stage,
                    True,
                    Outcome.FAIL if failed else Outcome.PASS,
                    failed[0].failure_code if failed else None,
                    evidence_refs=artifact_refs,
                )
            )
            continue
        if stage is LifecycleStage.PACKAGED:
            rows.append(
                StageResult(
                    stage,
                    True,
                    Outcome.PASS if package_sha256 is not None else Outcome.NOT_EVALUATED,
                    evidence_refs=(f"sha256:{package_sha256}",) if package_sha256 else (),
                )
            )
            continue
        raise RuntimeError(f"unhandled lifecycle stage {stage}")
    return tuple(rows)


def _hashes_from_observations(
    observations: tuple[MeasurementObservation, ...],
) -> tuple[str, ...]:
    hashes: list[str] = []
    for observation in observations:
        for digest in observation.artifact_sha256:
            if digest not in hashes:
                hashes.append(digest)
    return tuple(hashes)


def execute_mechanical_evaluation(
    case_id: str,
    output_dir: Path,
    *,
    mutation_id: str | None = None,
) -> ExecutedMechanicalEvaluation:
    """Build and actually evaluate one baseline or negative mutation.

    Mutation success means the declared real geometry defect was detected; the
    failing product lifecycle stage remains visible and is never converted to
    a mechanical pass.
    """

    started = time.perf_counter()
    case = mechanical_case(case_id)
    output_dir = Path(output_dir)
    fixture = build_mechanical_fixture(
        case_id,
        output_dir,
        mutation_id=mutation_id,
    )
    measured = _measure_parts(fixture, case)
    observations = _evaluate_conditions(fixture, case, measured)
    failures = _unique_failure_codes(observations)
    package_path = None
    package_sha256 = None
    if mutation_id is None and not failures:
        package_path, package_sha256 = _publish_fixture_package(fixture, output_dir)
    stages = _stage_vector(case, observations, package_sha256=package_sha256)

    if mutation_id is None:
        outcome = Outcome.PASS if not failures and package_sha256 else Outcome.FAIL
        evaluation_failures = failures or (
            () if package_sha256 else (FailureCode.PACKAGING_INCOMPLETE,)
        )
        mode = EvaluationMode.BASELINE
    else:
        expected = next(
            mutation.expected_failure
            for mutation in case.mutations
            if mutation.id == mutation_id
        )
        detected = expected in failures
        outcome = Outcome.PASS if detected else Outcome.FAIL
        evaluation_failures = failures if detected else (*failures, FailureCode.MUTATION_NOT_DETECTED)
        mode = EvaluationMode.MUTATION

    evaluation = CaseEvaluation(
        case_id=case.id,
        mode=mode,
        variant_id=mutation_id,
        outcome=outcome,
        stages=stages,
        failure_codes=evaluation_failures,
        elapsed_s=time.perf_counter() - started,
    )
    return ExecutedMechanicalEvaluation(
        fixture=fixture,
        observations=observations,
        evaluation=evaluation,
        package_path=package_path,
        package_sha256=package_sha256,
    )


__all__ = [
    "ExecutedMechanicalEvaluation",
    "MECHANICAL_FIXTURE_PACKAGE_SCHEMA_VERSION",
    "MECHANICAL_OBSERVATION_SCHEMA_VERSION",
    "MeasurementObservation",
    "execute_mechanical_evaluation",
]
