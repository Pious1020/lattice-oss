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
    STEPPED_PROFILE_CHECK_ID,
    VisionInspection,
    _evaluate_check,
    derive_artifact_verification_requirements,
    derive_verification_requirements,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    DEFAULT_MEASUREMENT_REGISTRY,
    ArtifactMeasurementRunner,
)
from cad_runner import verify_generated_step_artifact


PNG = b"\x89PNG\r\n\x1a\nstepped-profile-fixture"
BRIEF = (
    "Create a stepped hollow shaft: 90 mm total length, Ø20/Ø30/Ø16 sections "
    "over 30/40/20 mm lengths, Ø8 through bore, chamfered ends."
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
                    "The complete stepped shaft is visible in every canonical view.",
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


def _shaft(
    *,
    diameters_mm: tuple[float, ...] = (20.0, 30.0, 16.0),
    lengths_mm: tuple[float, ...] = (30.0, 40.0, 20.0),
    bore_diameter_mm: float | None = 8.0,
    chamfer_ends: bool = True,
) -> cq.Shape:
    assert len(diameters_mm) == len(lengths_mm)
    result = None
    axial = 0.0
    for diameter, length in zip(diameters_mm, lengths_mm, strict=True):
        section = (
            cq.Workplane("XY", origin=(0.0, 0.0, axial))
            .circle(diameter / 2.0)
            .extrude(length)
        )
        result = section if result is None else result.union(section)
        axial += length
    assert result is not None
    if bore_diameter_mm is not None:
        result = result.cut(
            cq.Workplane("XY", origin=(0.0, 0.0, -1.0))
            .circle(bore_diameter_mm / 2.0)
            .extrude(axial + 2.0)
        )
    if chamfer_ends:
        result = result.faces(">Z").edges("%CIRCLE").chamfer(1.0)
        result = result.faces("<Z").edges("%CIRCLE").chamfer(1.0)
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(
    tmp_path: Path,
    *,
    shape: cq.Shape,
    brief: str = BRIEF,
) -> dict[str, object]:
    root = tmp_path.resolve(strict=True)
    step_path = root / "stepped-shaft.step"
    stl_path = root / "stepped-shaft.stl"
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


def test_native_generic_floor_derives_stepped_profile_metrology() -> None:
    requirements = derive_verification_requirements(
        build_plan={
            "requested_features": [
                {
                    "id": "whole-part-solid",
                    "description": "requested whole-part solid",
                    "acceptable_kinds": ["solid.extrude"],
                    "minimum_count": 1,
                }
            ]
        },
        request=BRIEF,
        allow_structural_only=True,
    )

    assert requirements.required_feature_ids == ("whole-part-solid",)
    assert requirements.required_check_ids == (STEPPED_PROFILE_CHECK_ID,)
    assert dict(requirements.required_checks[0].expected) == {
        "step_diameters_mm": [20.0, 30.0, 16.0],
        "step_lengths_mm": [30.0, 40.0, 20.0],
        "total_length_mm": 90.0,
        "bore_diameter_mm": 8.0,
        "bore_through": True,
        "diameter_tolerance_mm": 0.1,
        "length_tolerance_mm": 0.1,
        "allow_reversed_order": True,
    }


def test_correct_stepped_shaft_is_verified(tmp_path: Path) -> None:
    shape = _shaft()
    report = _run(tmp_path, shape=shape)

    handler = DEFAULT_MEASUREMENT_REGISTRY[STEPPED_PROFILE_CHECK_ID]
    registered = handler(SimpleNamespace(shape=shape), SimpleNamespace())
    assert registered.actual["step_diameters_mm"] == pytest.approx([20.0, 30.0, 16.0])
    assert registered.actual["step_lengths_mm"] == pytest.approx([30.0, 40.0, 20.0])
    assert report.success
    check = report.measured_checks[0]
    assert check.status == "verified_correct"
    assert check.actual["total_length_mm"] == pytest.approx(90.0)
    assert check.actual["bore_diameter_mm"] == pytest.approx(8.0)
    assert check.actual["bore_through"] is True
    assert {
        name: assertion["status"]
        for name, assertion in check.actual["assertions"].items()
    } == {
        "step_diameters": "verified_correct",
        "step_lengths": "verified_correct",
        "total_length": "verified_correct",
        "bore_diameter": "verified_correct",
        "bore_throughness": "verified_correct",
    }
    payload = report.to_dict()
    assert payload["contract_version"] == "lattice.cad-verification/2"
    assert truthful_completion_report(payload).measured_checks[0].status == "verified_correct"


def test_wrong_middle_step_diameter_is_verified_wrong(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        shape=_shaft(diameters_mm=(20.0, 28.0, 16.0)),
    )

    assert not report.success
    check = report.measured_checks[0]
    assert check.status == "verified_wrong"
    assert check.actual["step_diameters_mm"] == pytest.approx([20.0, 28.0, 16.0])
    assert check.actual["step_lengths_mm"] == pytest.approx([30.0, 40.0, 20.0])
    assert check.actual["assertions"]["step_diameters"]["status"] == "verified_wrong"
    assert check.actual["assertions"]["step_lengths"]["status"] == "verified_correct"
    assert check.actual["assertions"]["bore_diameter"]["status"] == "verified_correct"


def test_no_cylindrical_axis_is_not_attempted(tmp_path: Path) -> None:
    model = _artifact_model(
        tmp_path,
        shape=cq.Workplane("XY").box(90.0, 30.0, 20.0).val(),
    )
    requirement = derive_artifact_verification_requirements(BRIEF).required_checks[0]
    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        model,
        STEPPED_PROFILE_CHECK_ID,
    )
    evaluated = _evaluate_check(requirement, result)

    assert result["implementation_status"] == "not_attempted"
    assert evaluated.status == "not_attempted"
    assert "axis" in evaluated.message


def test_reversed_axis_order_is_equivalent_without_an_end_datum() -> None:
    requirement = derive_artifact_verification_requirements(BRIEF).required_checks[0]
    evaluated = _evaluate_check(
        requirement,
        {
            "implementation_status": "implemented",
            "actual": {
                "step_diameters_mm": [16.0, 30.0, 20.0],
                "step_lengths_mm": [20.0, 40.0, 30.0],
                "total_length_mm": 90.0,
                "bore_present": True,
                "bore_diameter_mm": 8.0,
                "bore_through": True,
            },
            "method": "opencascade_axial_stepped_profile_metrology",
            "tool_id": STEPPED_PROFILE_CHECK_ID,
        },
    )

    assert evaluated.status == "verified_correct"
    assert (
        evaluated.actual["assertions"]["step_diameters"]["matched_orientation"]
        == "reversed"
    )
    assert (
        evaluated.actual["assertions"]["step_lengths"]["matched_orientation"]
        == "reversed"
    )
