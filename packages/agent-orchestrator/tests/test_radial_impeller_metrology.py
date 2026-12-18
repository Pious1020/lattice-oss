from __future__ import annotations

import hashlib
import math
import runpy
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
    RADIAL_IMPELLER_CHECK_ID,
    VisionInspection,
    _evaluate_check,
    derive_artifact_verification_requirements,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
)
from cad_runner import verify_generated_step_artifact


PNG = b"\x89PNG\r\n\x1a\nradial-impeller-metrology-fixture"
BRIEF = (
    "Create a single 12-blade radial impeller. Use a 60 mm outside-diameter by "
    "6 mm thick back plate, a central hub 20 mm outside diameter and 18 mm tall "
    "measured from the back plate rear face, and an 8 mm diameter through-bore on "
    "the axis. Add exactly 12 straight radial blades on the front face, equally "
    "spaced by 30 degrees. Each blade is 2 mm thick, extends radially from 12 mm "
    "to 28 mm radius, and rises 10 mm above the front face of the back plate."
)
REFERENCE_BRIEF = (
    "Create a 40 mm diameter radial impeller as one continuous solid with 12 blades "
    "swept back 25 degrees for clockwise rotation when viewed from +Z, a 5 mm "
    "through bore, 6 mm blade height, and a 3 mm thick backplate."
)
REFERENCE_FIXTURE = Path(__file__).with_name("reference_impeller_fixture.py")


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
                    "The complete radial impeller is visible in every canonical view.",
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


def _authoritative_impeller(
    *,
    blade_height_mm: float = 10.0,
    blind_bore: bool = False,
) -> cq.Shape:
    result = cq.Workplane("XY").circle(30.0).extrude(6.0)
    result = result.union(cq.Workplane("XY").circle(10.0).extrude(18.0))
    for blade_index in range(12):
        blade = (
            cq.Workplane("XY")
            .moveTo(12.0, -1.0)
            .lineTo(28.0, -1.0)
            .lineTo(28.0, 1.0)
            .lineTo(12.0, 1.0)
            .close()
            .extrude(blade_height_mm)
            .translate((0.0, 0.0, 6.0))
            .rotate(
                (0.0, 0.0, 0.0),
                (0.0, 0.0, 1.0),
                blade_index * 30.0,
            )
        )
        result = result.union(blade)
    if blind_bore:
        bore = (
            cq.Workplane("XY", origin=(0.0, 0.0, 15.0))
            .circle(4.0)
            .extrude(4.0)
        )
    else:
        bore = (
            cq.Workplane("XY", origin=(0.0, 0.0, -1.0))
            .circle(4.0)
            .extrude(20.0)
        )
    result = result.cut(bore).clean()
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _star_polygon_failure() -> cq.Shape:
    points = [
        (
            (28.0 if index % 2 == 0 else 12.0) * math.cos(index * math.tau / 24.0),
            (28.0 if index % 2 == 0 else 12.0) * math.sin(index * math.tau / 24.0),
        )
        for index in range(24)
    ]
    result = cq.Workplane("XY").polyline(points).close().extrude(6.0)
    result = result.cut(
        cq.Workplane("XY", origin=(0.0, 0.0, -1.0)).circle(4.0).extrude(8.0)
    )
    return result.val()


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(
    tmp_path: Path,
    *,
    shape: object,
    brief: str = BRIEF,
) -> dict[str, object]:
    root = tmp_path.resolve(strict=True)
    step_path = root / "radial-impeller.step"
    stl_path = root / "radial-impeller.stl"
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


def _check(report, check_id: str):
    return next(item for item in report.measured_checks if item.check_id == check_id)


def test_authoritative_brief_derives_radial_and_impeller_checks() -> None:
    requirements = derive_artifact_verification_requirements(BRIEF)

    assert requirements.required_check_ids == (
        RADIAL_BLADE_PATTERN_CHECK_ID,
        RADIAL_IMPELLER_CHECK_ID,
    )
    assert dict(requirements.required_checks[1].expected) == {
        "outside_diameter_mm": 60.0,
        "back_plate_thickness_mm": 6.0,
        "hub_diameter_mm": 20.0,
        "hub_height_mm": 18.0,
        "bore_diameter_mm": 8.0,
        "angular_spacing_deg": 30.0,
        "blade_thickness_mm": 2.0,
        "inner_radius_mm": 12.0,
        "outer_radius_mm": 28.0,
        "blade_height_mm": 10.0,
        "blade_count": 12,
        "bore_through": True,
        "blades_on_front_face": True,
        "tolerance_mm": 0.1,
        "angular_tolerance_deg": 2.0,
    }


def test_correct_authoritative_impeller_verifies_measured_values(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_authoritative_impeller())

    assert report.success
    radial = _check(report, RADIAL_BLADE_PATTERN_CHECK_ID)
    assert radial.status == "verified_correct"
    assert radial.actual["blade_count"] == 12
    assert radial.actual["sweep_measurement_status"] == "not_attempted"
    impeller = _check(report, RADIAL_IMPELLER_CHECK_ID)
    assert impeller.status == "verified_correct"
    assert impeller.actual["back_plate_outside_diameter_mm"] == pytest.approx(60.0)
    assert impeller.actual["back_plate_thickness_mm"] == pytest.approx(6.0)
    assert impeller.actual["hub_diameter_mm"] == pytest.approx(20.0)
    assert impeller.actual["hub_height_mm"] == pytest.approx(18.0)
    assert impeller.actual["bore_diameter_mm"] == pytest.approx(8.0)
    assert impeller.actual["bore_through"] is True
    assert impeller.actual["blade_count"] == 12
    assert impeller.actual["angular_spacings_deg"] == pytest.approx([30.0] * 12)
    assert impeller.actual["blade_thicknesses_mm"] == pytest.approx([2.0] * 12)
    assert impeller.actual["inner_radii_mm"] == pytest.approx([12.0] * 12)
    assert impeller.actual["outer_radii_mm"] == pytest.approx([28.0] * 12)
    assert impeller.actual["blade_height_mm"] == pytest.approx(10.0)
    assert impeller.actual["blades_on_front_face"] is True
    assert impeller.actual["axial_composition_mm"] == {
        "back_plate_rear": 0.0,
        "back_plate_front": 6.0,
        "blade_base": 6.0,
        "blade_top": 16.0,
        "hub_top": 18.0,
    }
    assert {
        assertion_id: assertion["status"]
        for assertion_id, assertion in impeller.actual["assertions"].items()
    } == {
        "outside_diameter": "verified_correct",
        "thickness": "verified_correct",
        "hub_diameter": "verified_correct",
        "hub_height": "verified_correct",
        "bore_diameter": "verified_correct",
        "blade_count": "verified_correct",
        "angular_spacing": "verified_correct",
        "blade_thickness": "verified_correct",
        "radial_span": "verified_correct",
        "blade_height": "verified_correct",
    }
    payload = report.to_dict()
    assert payload["contract_version"] == "lattice.cad-verification/2"
    reparsed = truthful_completion_report(payload)
    assert _check(reparsed, RADIAL_IMPELLER_CHECK_ID).status == "verified_correct"


def test_wrong_blade_height_only_marks_blade_height_wrong(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_authoritative_impeller(blade_height_mm=9.0))

    assert not report.success
    impeller = _check(report, RADIAL_IMPELLER_CHECK_ID)
    assert impeller.actual["blade_height_mm"] == pytest.approx(9.0)
    statuses = {
        assertion_id: assertion["status"]
        for assertion_id, assertion in impeller.actual["assertions"].items()
    }
    assert statuses.pop("blade_height") == "verified_wrong"
    assert set(statuses.values()) == {"verified_correct"}


def test_blind_axis_bore_does_not_pass_as_through(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_authoritative_impeller(blind_bore=True))

    assert not report.success
    impeller = _check(report, RADIAL_IMPELLER_CHECK_ID)
    assert impeller.actual["bore_diameter_mm"] == pytest.approx(8.0)
    assert impeller.actual["bore_through"] is False
    bore_assertion = impeller.actual["assertions"]["bore_diameter"]
    assert bore_assertion["status"] == "verified_wrong"
    assert bore_assertion["component_statuses"] == {
        "diameter": "verified_correct",
        "through_topology": "verified_wrong",
    }


def test_single_star_polygon_is_not_axially_composed_impeller(tmp_path: Path) -> None:
    model = _artifact_model(tmp_path, shape=_star_polygon_failure())
    requirement = derive_artifact_verification_requirements(BRIEF).required_checks[1]
    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        model,
        RADIAL_IMPELLER_CHECK_ID,
    )
    evaluated = _evaluate_check(requirement, result)

    assert result["implementation_status"] == "not_attempted"
    assert evaluated.status == "not_attempted"
    assert "back-plate and hub cylinders" in evaluated.message
    assert evaluated.actual["reason"] == evaluated.message


def test_committed_swept_reference_keeps_existing_radial_contract(tmp_path: Path) -> None:
    build = runpy.run_path(REFERENCE_FIXTURE)["build"]
    shape = build({})
    model = _artifact_model(tmp_path, shape=shape, brief=REFERENCE_BRIEF)
    requirement = derive_artifact_verification_requirements(
        REFERENCE_BRIEF
    ).required_checks[0]
    measured = _evaluate_check(
        requirement,
        ArtifactMeasurementRunner(workspace_root=tmp_path).run(
            model,
            RADIAL_BLADE_PATTERN_CHECK_ID,
        ),
    )

    assert measured.status == "verified_correct"
    assert measured.actual["blade_count"] == 12
    assert measured.actual["median_sweep_deg"] == pytest.approx(25.22851, abs=0.05)
    assert measured.actual["axis"]["bore_diameter_mm"] == pytest.approx(5.0)
    assert measured.actual["axial_extent_mm"] == {
        "minimum": 3.0,
        "maximum": 9.0,
        "section": 6.0,
    }
