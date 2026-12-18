from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
import pytest

from agent_orchestrator.cad_verification import (
    ARTIFACT_WHOLE_FEATURE_ID,
    CADVerificationLoop,
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    ModelUsage,
    ORTHOGONAL_BRACKET_CHECK_ID,
    VisionInspection,
    _evaluate_check,
    derive_artifact_verification_requirements,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    DEFAULT_MEASUREMENT_REGISTRY,
    ArtifactMeasurementRunner,
)
from cad_runner import verify_generated_step_artifact


PNG = b"\x89PNG\r\n\x1a\northogonal-bracket-fixture"
BRIEF = (
    "Create a one-piece right-angle mounting bracket with uniform 6 mm thickness. "
    "The horizontal base is 80 mm long by 50 mm wide. The vertical flange rises "
    "60 mm from one 50 mm-wide end of the base and is 50 mm wide. Add two 8 mm "
    "diameter through-holes through the base on its centerline, 50 mm apart and "
    "symmetric about the base center. Add two 8 mm diameter through-holes through "
    "the vertical flange, 30 mm apart horizontally and centered 30 mm above the "
    "base top face."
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
                    "The complete orthogonal bracket is visible in every view.",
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


def _bracket(*, flange_hole_spacing_mm: float = 30.0) -> cq.Shape:
    base = cq.Workplane("XY").box(
        80.0,
        50.0,
        6.0,
        centered=(True, True, False),
    )
    flange = cq.Workplane("YZ", origin=(-40.0, 0.0, 6.0)).box(
        50.0,
        60.0,
        6.0,
        centered=(True, False, False),
    )
    result = base.union(flange)
    for x_value in (-25.0, 25.0):
        result = result.cut(
            cq.Solid.makeCylinder(
                4.0,
                8.0,
                cq.Vector(x_value, 0.0, -1.0),
                cq.Vector(0.0, 0.0, 1.0),
            )
        )
    for y_value in (-flange_hole_spacing_mm / 2.0, flange_hole_spacing_mm / 2.0):
        result = result.cut(
            cq.Solid.makeCylinder(
                4.0,
                8.0,
                cq.Vector(-41.0, y_value, 36.0),
                cq.Vector(1.0, 0.0, 0.0),
            )
        )
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(tmp_path: Path, *, shape: cq.Shape) -> dict[str, object]:
    root = tmp_path.resolve(strict=True)
    step_path = root / "orthogonal-bracket.step"
    stl_path = root / "orthogonal-bracket.stl"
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
    requirements = derive_artifact_verification_requirements(BRIEF)
    construction_record_path = root / "construction-record.json"
    construction_record_path.write_bytes(b"{}\n")
    construction_record_sha256, _ = _identity(construction_record_path)
    return {
        "construction_record_path": str(construction_record_path),
        "construction_record_sha256": construction_record_sha256,
        "construction_witness_path": None,
        "construction_witness_sha256": None,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        "original_brief": BRIEF,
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
    requirements = derive_artifact_verification_requirements(BRIEF)
    return CADVerificationLoop(
        capture=_Capture(),
        inspector=_Inspector(),
        measurements=ArtifactMeasurementRunner(workspace_root=tmp_path),
        max_iterations=1,
    ).run(
        brief=BRIEF,
        model=model,
        required_feature_ids=requirements.required_feature_ids,
        required_checks=requirements.required_checks,
    )


def test_bracket_brief_derives_one_typed_plane_scoped_check() -> None:
    requirements = derive_artifact_verification_requirements(BRIEF)

    assert requirements.required_check_ids == (ORTHOGONAL_BRACKET_CHECK_ID,)
    assert dict(requirements.required_checks[0].expected) == {
        "base": {"length_mm": 80.0, "width_mm": 50.0, "thickness_mm": 6.0},
        "flange": {"width_mm": 50.0, "height_mm": 60.0, "thickness_mm": 6.0},
        "base_holes": {
            "hole_count": 2,
            "hole_diameter_mm": 8.0,
            "spacing_mm": 50.0,
        },
        "flange_holes": {
            "hole_count": 2,
            "hole_diameter_mm": 8.0,
            "spacing_mm": 30.0,
        },
        "joint": {"one_piece": True, "angle_deg": 90.0},
        "dimension_tolerance_mm": 0.1,
        "angle_tolerance_deg": 2.0,
    }


def test_correct_bracket_verifies_measured_geometry_and_plane_scoped_holes(
    tmp_path: Path,
) -> None:
    shape = _bracket()
    report = _run(tmp_path, shape=shape)

    handler = DEFAULT_MEASUREMENT_REGISTRY[ORTHOGONAL_BRACKET_CHECK_ID]
    registered = handler(SimpleNamespace(shape=shape), SimpleNamespace())
    assert registered.actual["base"]["length_mm"] == pytest.approx(80.0)
    assert registered.actual["flange"]["height_mm"] == pytest.approx(60.0)
    assert report.success
    check = report.measured_checks[0]
    assert check.status == "verified_correct"
    assert check.actual["base"] == {
        "length_mm": 80.0,
        "width_mm": 50.0,
        "thickness_mm": 6.0,
        "normal": [0.0, 0.0, 1.0],
        "thickness_interval_mm": [0.0, 6.0],
    }
    assert check.actual["flange"] == {
        "width_mm": 50.0,
        "height_mm": 60.0,
        "thickness_mm": 6.0,
        "normal": [1.0, 0.0, 0.0],
        "thickness_interval_mm": [-40.0, -34.0],
    }
    assert check.actual["joint"] == {
        "solid_count": 1,
        "one_piece": True,
        "angle_deg": 90.0,
    }
    assert check.actual["base_holes"]["hole_count"] == 2
    assert check.actual["base_holes"]["diameters_mm"] == pytest.approx([8.0, 8.0])
    assert check.actual["base_holes"]["spacing_mm"] == pytest.approx(50.0)
    assert check.actual["base_holes"]["centers_mm"] == [
        [-25.0, 0.0, 3.0],
        [25.0, 0.0, 3.0],
    ]
    assert check.actual["base_holes"]["plane"] == {
        "normal": [0.0, 0.0, 1.0],
        "origin_mm": [0.0, 0.0, 3.0],
        "pierced_thickness_interval_mm": [0.0, 6.0],
    }
    assert check.actual["flange_holes"]["hole_count"] == 2
    assert check.actual["flange_holes"]["diameters_mm"] == pytest.approx([8.0, 8.0])
    assert check.actual["flange_holes"]["spacing_mm"] == pytest.approx(30.0)
    assert check.actual["flange_holes"]["plane"] == {
        "normal": [1.0, 0.0, 0.0],
        "origin_mm": [-37.0, 0.0, 36.0],
        "pierced_thickness_interval_mm": [-40.0, -34.0],
    }
    assert {
        assertion_id: assertion["status"]
        for assertion_id, assertion in check.actual["assertions"].items()
    } == {
        "base_geometry": "verified_correct",
        "flange_geometry": "verified_correct",
        "joint": "verified_correct",
        "base_hole_pattern": "verified_correct",
        "flange_hole_pattern": "verified_correct",
    }
    payload = report.to_dict()
    assert payload["contract_version"] == "lattice.cad-verification/2"
    assert truthful_completion_report(payload).measured_checks[0].status == "verified_correct"


def test_wrong_flange_spacing_only_marks_flange_hole_assertion_wrong(
    tmp_path: Path,
) -> None:
    report = _run(tmp_path, shape=_bracket(flange_hole_spacing_mm=40.0))

    assert not report.success
    check = report.measured_checks[0]
    assert check.status == "verified_wrong"
    assert check.actual["base_holes"]["spacing_mm"] == pytest.approx(50.0)
    assert check.actual["flange_holes"]["spacing_mm"] == pytest.approx(40.0)
    assert {
        assertion_id: assertion["status"]
        for assertion_id, assertion in check.actual["assertions"].items()
    } == {
        "base_geometry": "verified_correct",
        "flange_geometry": "verified_correct",
        "joint": "verified_correct",
        "base_hole_pattern": "verified_correct",
        "flange_hole_pattern": "verified_wrong",
    }
    assert (
        check.actual["assertions"]["flange_hole_pattern"]["component_statuses"]
        == {
            "hole_count": "verified_correct",
            "hole_diameter": "verified_correct",
            "linear_spacing": "verified_wrong",
        }
    )


def test_unmeasurable_non_bracket_is_not_attempted_with_reason(tmp_path: Path) -> None:
    model = _artifact_model(
        tmp_path,
        shape=cq.Workplane("XY").box(80.0, 50.0, 6.0).val(),
    )
    requirement = derive_artifact_verification_requirements(BRIEF).required_checks[0]
    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        model,
        ORTHOGONAL_BRACKET_CHECK_ID,
    )
    evaluated = _evaluate_check(requirement, result)

    assert result["implementation_status"] == "not_attempted"
    assert evaluated.status == "not_attempted"
    assert "two thin plate-normal directions" in evaluated.message
    assert evaluated.actual["reason"] == evaluated.message
