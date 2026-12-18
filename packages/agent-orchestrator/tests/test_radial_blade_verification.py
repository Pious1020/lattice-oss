from __future__ import annotations

import hashlib
import math
from pathlib import Path

import cadquery as cq
import pytest

from agent_orchestrator.cad_verification import (
    ARTIFACT_WHOLE_FEATURE_ID,
    CADVerificationLoop,
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    ModelUsage,
    RADIAL_BLADE_PATTERN_CHECK_ID,
    VisionInspection,
    _evaluate_check,
    derive_artifact_verification_requirements,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
    _radial_blade_observation,
)
from cad_runner import verify_generated_step_artifact


PNG = b"\x89PNG\r\n\x1a\nradial-blade-fixture"
BAD_BRIEF = (
    "Create a 12-blade radial impeller as a single continuous solid: 80 mm outer "
    "diameter, 10 mm central bore, 6 mm blade height, blades with a sweep angle "
    "of 25 degrees from radial, on a 4 mm thick backplate."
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
                    "The complete impeller is visible in every canonical view.",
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


def _blade_polygon(*, base_angle: float, sweep_deg: float) -> list[tuple[float, float]]:
    hub_radius = 10.0
    tip_radius = 38.0
    half_thickness = 1.5
    centers = []
    for index in range(24):
        radius = hub_radius + (tip_radius - hub_radius) * index / 23.0
        angle = base_angle + math.tan(math.radians(sweep_deg)) * math.log(
            radius / hub_radius
        )
        centers.append((radius * math.cos(angle), radius * math.sin(angle)))
    left = []
    right = []
    for index, (x_value, y_value) in enumerate(centers):
        previous = centers[max(0, index - 1)]
        following = centers[min(len(centers) - 1, index + 1)]
        delta_x = following[0] - previous[0]
        delta_y = following[1] - previous[1]
        length = math.hypot(delta_x, delta_y)
        normal_x = -delta_y / length
        normal_y = delta_x / length
        left.append(
            (x_value + half_thickness * normal_x, y_value + half_thickness * normal_y)
        )
        right.append(
            (x_value - half_thickness * normal_x, y_value - half_thickness * normal_y)
        )
    return left + list(reversed(right))


def _impeller(*, sweep_deg: float) -> cq.Shape:
    result = cq.Workplane("XY").circle(40.0).circle(5.0).extrude(4.0)
    for index in range(12):
        blade = (
            cq.Workplane("XY")
            .polyline(
                _blade_polygon(
                    base_angle=index * math.tau / 12.0,
                    sweep_deg=sweep_deg,
                )
            )
            .close()
            .extrude(6.0)
            .translate((0.0, 0.0, 4.0))
        )
        result = result.union(blade)
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(
    tmp_path: Path,
    *,
    brief: str,
    sweep_deg: float = 0.0,
    shape: cq.Shape | None = None,
) -> dict[str, object]:
    root = tmp_path.resolve(strict=True)
    step_path = root / "impeller.step"
    stl_path = root / "impeller.stl"
    cq.exporters.export(
        _impeller(sweep_deg=sweep_deg) if shape is None else shape,
        str(step_path),
    )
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


def _run(tmp_path: Path, *, sweep_deg: float, brief: str):
    model = _artifact_model(tmp_path, sweep_deg=sweep_deg, brief=brief)
    requirements = derive_artifact_verification_requirements(brief)
    report = CADVerificationLoop(
        capture=_Capture(),
        inspector=_Inspector(),
        measurements=ArtifactMeasurementRunner(workspace_root=tmp_path),
        max_iterations=1,
    ).run(
        brief=brief,
        model=model,
        required_feature_ids=requirements.required_feature_ids,
        required_checks=requirements.required_checks,
    )
    return report


def test_flat_radial_blades_prove_count_but_fail_requested_sweep(tmp_path: Path) -> None:
    report = _run(tmp_path, sweep_deg=0.0, brief=BAD_BRIEF)

    assert not report.success
    assert report.missing_or_failed == (
        "check:radial_blade_pattern:verified_wrong",
    )
    check = report.measured_checks[0]
    assert check.status == "verified_wrong"
    assert check.actual["blade_count"] == 12
    assert check.actual["median_sweep_deg"] == pytest.approx(0.0, abs=0.25)
    assert check.actual["assertions"]["blade_count"] == {
        "expected": 12,
        "measured": 12,
        "status": "verified_correct",
    }
    assert check.actual["assertions"]["sweep_magnitude"]["status"] == "verified_wrong"
    assert check.actual["assertions"]["sweep_magnitude"]["tolerance_deg"] == 2.0
    payload = report.to_dict()
    assert payload["contract_version"] == "lattice.cad-verification/2"
    assert truthful_completion_report(payload).measured_checks[0].status == "verified_wrong"


def test_correct_radial_blades_verify_count_and_sweep(tmp_path: Path) -> None:
    report = _run(tmp_path, sweep_deg=25.0, brief=BAD_BRIEF)

    assert report.success
    check = report.measured_checks[0]
    assert check.status == "verified_correct"
    assert check.actual["blade_count"] == 12
    assert check.actual["median_sweep_deg"] == pytest.approx(25.0, abs=1.0)
    assert check.actual["assertions"]["blade_count"]["status"] == "verified_correct"
    assert check.actual["assertions"]["sweep_magnitude"]["status"] == "verified_correct"
    assert len(check.actual["per_blade_sweep_deg"]) == 12


def test_missing_or_ambiguous_central_bore_axis_is_not_attempted(
    tmp_path: Path,
) -> None:
    without_bore = cq.Workplane("XY").circle(40.0).extrude(4.0).val()
    model = _artifact_model(tmp_path, brief=BAD_BRIEF, shape=without_bore)
    requirement = derive_artifact_verification_requirements(BAD_BRIEF).required_checks[0]
    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        model,
        RADIAL_BLADE_PATTERN_CHECK_ID,
    )
    evaluated = _evaluate_check(requirement, result)
    assert result["implementation_status"] == "not_attempted"
    assert evaluated.status == "not_attempted"
    assert "axis is absent" in evaluated.message

    ambiguous = (
        cq.Workplane("XY")
        .circle(40.0)
        .extrude(4.0)
        .faces(">Z")
        .workplane()
        .pushPoints([(-0.6, 0.0), (0.6, 0.0)])
        .hole(0.4)
        .val()
    )
    with pytest.raises(RuntimeError, match="axis is ambiguous"):
        _radial_blade_observation(
            ambiguous,
            cancel_probe=None,
            deadline=None,
        )


def test_backward_sense_without_rotation_direction_is_not_verifiable() -> None:
    brief = BAD_BRIEF.replace(
        "blades with a sweep angle of 25 degrees",
        "blades swept back 25 degrees",
    )
    requirement = derive_artifact_verification_requirements(brief).required_checks[0]

    assert requirement.check_id == RADIAL_BLADE_PATTERN_CHECK_ID
    assert requirement.expected["rotation_sense"] == "backward"
    assert requirement.expected["rotation_direction"] is None
    evaluated = _evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "actual": {
                "blade_count": 12,
                "median_sweep_deg": 25.0,
                "per_blade_sweep_deg": [25.0] * 12,
            },
            "method": "opencascade_radial_section_tracking",
            "tool_id": RADIAL_BLADE_PATTERN_CHECK_ID,
        },
    )
    assert evaluated.status == "not_verifiable"
    assert evaluated.actual["assertions"]["rotation_sense"]["status"] == "not_verifiable"

    directed = derive_artifact_verification_requirements(
        brief + " Rotation is clockwise when viewed along the measured axis."
    ).required_checks[0]
    directed_evaluation = _evaluate_check(
        directed,
        {
            "implementation_status": "implemented",
            "actual": {
                "blade_count": 12,
                "median_sweep_deg": 25.0,
                "per_blade_sweep_deg": [25.0] * 12,
            },
            "method": "opencascade_radial_section_tracking",
            "tool_id": RADIAL_BLADE_PATTERN_CHECK_ID,
        },
    )
    assert directed_evaluation.status == "verified_correct"
