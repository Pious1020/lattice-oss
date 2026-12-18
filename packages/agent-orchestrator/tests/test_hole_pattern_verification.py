from __future__ import annotations

import hashlib
import math
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
import pytest

from agent_orchestrator.cad_verification import (
    ARTIFACT_WHOLE_FEATURE_ID,
    CADVerificationLoop,
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    HOLE_PATTERN_CHECK_ID,
    ModelUsage,
    VerificationContractError,
    VisionInspection,
    _evaluate_check,
    derive_artifact_verification_requirements,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    DEFAULT_MEASUREMENT_REGISTRY,
    ArtifactMeasurementRunner,
    _hole_pattern_observation,
)
from cad_runner import verify_generated_step_artifact


PNG = b"\x89PNG\r\n\x1a\nhole-pattern-fixture"
RECTANGULAR_BRIEF = (
    "Create a plate with four 8 mm through-holes on a 90 x 50 mm centered "
    "hole pattern."
)


class _Capture:
    def capture(self, _model: object, view_id: str) -> bytes:
        assert view_id in CANONICAL_VIEW_IDS
        return PNG + view_id.encode("ascii")


class _Inspector:
    def inspect(self, _brief, required_feature_ids, views):
        assert tuple(required_feature_ids) == (ARTIFACT_WHOLE_FEATURE_ID,)
        assert tuple(item.view_id for item in views) == CANONICAL_VIEW_IDS
        return VisionInspection(
            features=(
                FeatureInspection(
                    ARTIFACT_WHOLE_FEATURE_ID,
                    "pass",
                    "The complete hole-pattern plate is visible in every view.",
                ),
            ),
            usage=ModelUsage(
                provider="fixture",
                model_id="fixture-vision",
                purpose="vision_inspection",
                input_tokens=1,
                output_tokens=1,
                input_usd_per_mtok=0.0,
                output_usd_per_mtok=0.0,
            ),
        )


def _plate(
    holes: list[tuple[float, float, float]],
) -> cq.Shape:
    result = cq.Workplane("XY").box(120.0, 80.0, 8.0)
    for x_value, y_value, diameter in holes:
        cutter = (
            cq.Workplane("XY")
            .center(x_value, y_value)
            .circle(diameter / 2.0)
            .extrude(20.0)
            .translate((0.0, 0.0, -10.0))
        )
        result = result.cut(cutter)
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _flange(holes: list[tuple[float, float, float]]) -> cq.Shape:
    result = cq.Workplane("XY").circle(65.0).extrude(8.0)
    for x_value, y_value, diameter in holes:
        cutter = (
            cq.Workplane("XY")
            .center(x_value, y_value)
            .circle(diameter / 2.0)
            .extrude(20.0)
            .translate((0.0, 0.0, -5.0))
        )
        result = result.cut(cutter)
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _rectangular_holes(*, count: int = 4) -> list[tuple[float, float, float]]:
    return [
        (-45.0, -25.0, 8.0),
        (-45.0, 25.0, 8.0),
        (45.0, -25.0, 8.0),
        (45.0, 25.0, 8.0),
    ][:count]


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(
    tmp_path: Path,
    *,
    shape: cq.Shape,
    brief: str = RECTANGULAR_BRIEF,
) -> dict[str, object]:
    root = tmp_path.resolve(strict=True)
    step_path = root / "hole-pattern.step"
    stl_path = root / "hole-pattern.stl"
    cq.exporters.export(shape, str(step_path))
    step_sha256, step_size = _identity(step_path)
    canonical = verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=stl_path,
    )
    assert canonical.ok, canonical
    stl_sha256, stl_size = _identity(stl_path)
    requirements = derive_artifact_verification_requirements(brief)
    construction_record_path = root / "construction-record.json"
    construction_record_path.write_bytes(b"{}\n")
    construction_record_sha256, _ = _identity(construction_record_path)
    return {
        "construction_record_path": str(construction_record_path),
        "construction_record_sha256": construction_record_sha256,
        "construction_witness_path": None,
        "construction_witness_sha256": None,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        "original_brief": brief,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": step_size,
        "stl_path": str(stl_path),
        "stl_sha256": stl_sha256,
        "stl_size_bytes": stl_size,
        "verification_checks": [
            {
                "check_id": requirement.check_id,
                "expected": dict(requirement.expected),
                "kind": requirement.kind,
                "parameters": {},
            }
            for requirement in requirements.required_checks
        ],
    }


def _run(tmp_path: Path, *, shape: cq.Shape):
    model = _artifact_model(tmp_path, shape=shape)
    requirements = derive_artifact_verification_requirements(RECTANGULAR_BRIEF)
    return CADVerificationLoop(
        capture=_Capture(),
        inspector=_Inspector(),
        measurements=ArtifactMeasurementRunner(workspace_root=tmp_path),
        max_iterations=1,
    ).run(
        brief=RECTANGULAR_BRIEF,
        model=model,
        required_feature_ids=requirements.required_feature_ids,
        required_checks=requirements.required_checks,
    )


def test_correct_rectangular_hole_pattern_is_verified(tmp_path: Path) -> None:
    shape = _plate(_rectangular_holes())
    report = _run(tmp_path, shape=shape)

    handler = DEFAULT_MEASUREMENT_REGISTRY[HOLE_PATTERN_CHECK_ID]
    registered_measurement = handler(SimpleNamespace(shape=shape), SimpleNamespace())
    assert registered_measurement.actual["hole_count"] == 4
    assert registered_measurement.actual["rectangular_spacing_mm"] == pytest.approx(
        [90.0, 50.0]
    )
    assert report.success
    check = report.measured_checks[0]
    assert check.check_id == HOLE_PATTERN_CHECK_ID
    assert check.status == "verified_correct"
    assert check.actual["hole_count"] == 4
    assert check.actual["diameters_mm"] == pytest.approx([8.0] * 4)
    assert check.actual["rectangular_spacing_mm"] == pytest.approx([90.0, 50.0])
    assert check.actual["assertions"]["hole_count"]["status"] == "verified_correct"
    assert check.actual["assertions"]["hole_diameter"]["status"] == "verified_correct"
    assert (
        check.actual["assertions"]["rectangular_spacing"]["status"]
        == "verified_correct"
    )
    payload = report.to_dict()
    assert payload["contract_version"] == "lattice.cad-verification/2"
    assert truthful_completion_report(payload).measured_checks[0].status == "verified_correct"


def test_wrong_hole_count_is_verified_wrong(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_plate(_rectangular_holes(count=3)))

    assert not report.success
    check = report.measured_checks[0]
    assert check.status == "verified_wrong"
    assert check.actual["hole_count"] == 3
    assert check.actual["diameters_mm"] == pytest.approx([8.0] * 3)
    assert check.actual["rectangular_spacing_mm"] == pytest.approx([90.0, 50.0])
    assert check.actual["assertions"]["hole_count"] == {
        "expected": 4,
        "measured": 3,
        "status": "verified_wrong",
    }


def test_ambiguous_hole_sets_are_not_attempted(tmp_path: Path) -> None:
    ambiguous = _plate(
        [
            (-45.0, -25.0, 8.0),
            (-45.0, 25.0, 8.0),
            (45.0, -25.0, 10.0),
            (45.0, 25.0, 10.0),
        ]
    )
    model = _artifact_model(tmp_path, shape=ambiguous)
    requirement = derive_artifact_verification_requirements(
        RECTANGULAR_BRIEF
    ).required_checks[0]
    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        model,
        HOLE_PATTERN_CHECK_ID,
    )
    evaluated = _evaluate_check(requirement, result)

    assert result["implementation_status"] == "not_attempted"
    assert evaluated.status == "not_attempted"
    assert "ambiguous" in evaluated.message


def test_even_spacing_without_count_is_not_verifiable() -> None:
    with pytest.raises(VerificationContractError):
        derive_artifact_verification_requirements(
            "Create six reinforcement ribs evenly spaced around the hub."
        )

    brief = (
        "Create a flange with 8 mm through-holes evenly spaced on a 100 mm "
        "bolt circle."
    )
    requirement = derive_artifact_verification_requirements(brief).required_checks[0]
    evaluated = _evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "actual": {
                "hole_count": 6,
                "diameters_mm": [8.0] * 6,
                "bolt_circle_diameter_mm": 100.0,
                "maximum_bolt_radius_deviation_mm": 0.0,
                "maximum_angular_spacing_deviation_deg": 0.0,
            },
            "method": "opencascade_hole_pattern_metrology",
            "tool_id": HOLE_PATTERN_CHECK_ID,
        },
    )

    assert evaluated.status == "not_verifiable"
    assert evaluated.actual["assertions"]["hole_count"]["status"] == "not_verifiable"
    assert (
        evaluated.actual["assertions"]["pattern_evenness"]["status"]
        == "not_verifiable"
    )


def test_bolt_circle_geometry_is_measured() -> None:
    holes = [
        (
            50.0 * math.cos(index * math.tau / 6.0),
            50.0 * math.sin(index * math.tau / 6.0),
            8.0,
        )
        for index in range(6)
    ]
    shape = _flange(holes)
    observation = _hole_pattern_observation(shape)
    brief = (
        "Create a flange with six 8 mm through-holes evenly spaced on a 100 mm "
        "bolt circle."
    )
    requirement = derive_artifact_verification_requirements(brief).required_checks[0]
    evaluated = _evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "actual": observation,
            "method": "opencascade_hole_pattern_metrology",
            "tool_id": HOLE_PATTERN_CHECK_ID,
        },
    )

    assert observation["hole_count"] == 6
    assert observation["bolt_circle_diameter_mm"] == pytest.approx(100.0, abs=1.0e-6)
    assert observation["maximum_bolt_radius_deviation_mm"] == pytest.approx(0.0)
    assert observation["maximum_angular_spacing_deviation_deg"] == pytest.approx(0.0)
    assert evaluated.status == "verified_correct"
