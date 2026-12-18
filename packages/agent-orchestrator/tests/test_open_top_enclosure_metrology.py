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
    OPEN_TOP_ENCLOSURE_CHECK_ID,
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


PNG = b"\x89PNG\r\n\x1a\nopen-top-enclosure-fixture"
BRIEF = (
    "Create a single-piece open-top rectangular electronics enclosure. The outside "
    "dimensions are 100 mm long, 70 mm wide, and 40 mm high. Use 3 mm wall "
    "thickness and a 3 mm bottom thickness, with a fully open top. Add four "
    "internal cylindrical mounting bosses rising from the inside floor, each 8 mm "
    "outside diameter and 8 mm tall above the floor, with a 3 mm diameter blind "
    "pilot hole 6 mm deep. Place the boss axes 10 mm from their two nearest inside "
    "walls."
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
                    "The complete enclosure is visible in every canonical view.",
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


def _enclosure(
    *,
    pilot_depth_mm: float = 6.0,
    closed_top: bool = False,
    through_pilots: bool = False,
    cavity_x_offset_mm: float = 0.0,
) -> cq.Shape:
    outer = cq.Workplane("XY").box(
        100.0,
        70.0,
        40.0,
        centered=(True, True, False),
    )
    cavity_height = 34.0 if closed_top else 39.0
    cavity = cq.Workplane(
        "XY",
        origin=(cavity_x_offset_mm, 0.0, 3.0),
    ).box(
        94.0,
        64.0,
        cavity_height,
        centered=(True, True, False),
    )
    result = outer.cut(cavity)
    centers = [
        (-37.0, -22.0),
        (-37.0, 22.0),
        (37.0, -22.0),
        (37.0, 22.0),
    ]
    for x_value, y_value in centers:
        result = result.union(
            cq.Workplane("XY", origin=(x_value, y_value, 3.0))
            .circle(4.0)
            .extrude(8.0)
        )
    for x_value, y_value in centers:
        if through_pilots:
            cutter = (
                cq.Workplane("XY", origin=(x_value, y_value, -1.0))
                .circle(1.5)
                .extrude(13.0)
            )
        else:
            cutter = (
                cq.Workplane(
                    "XY",
                    origin=(x_value, y_value, 11.0 - pilot_depth_mm),
                )
                .circle(1.5)
                .extrude(pilot_depth_mm)
            )
        result = result.cut(cutter)
    solids = result.solids().vals()
    assert len(solids) == 1
    return solids[0]


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(tmp_path: Path, *, shape: cq.Shape) -> dict[str, object]:
    root = tmp_path.resolve(strict=True)
    step_path = root / "open-top-enclosure.step"
    stl_path = root / "open-top-enclosure.stl"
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


def test_enclosure_brief_derives_typed_gap_assertions() -> None:
    requirements = derive_artifact_verification_requirements(BRIEF)

    assert requirements.required_check_ids == (OPEN_TOP_ENCLOSURE_CHECK_ID,)
    assert dict(requirements.required_checks[0].expected) == {
        "wall_thickness_mm": 3.0,
        "bottom_thickness_mm": 3.0,
        "boss_diameter_mm": 8.0,
        "boss_height_mm": 8.0,
        "pilot_diameter_mm": 3.0,
        "pilot_depth_mm": 6.0,
        "boss_count": 4,
        "open_top": True,
        "pilot_blind": True,
        "tolerance_mm": 0.1,
    }


def test_correct_enclosure_verifies_measured_values(tmp_path: Path) -> None:
    shape = _enclosure()
    report = _run(tmp_path, shape=shape)

    handler = DEFAULT_MEASUREMENT_REGISTRY[OPEN_TOP_ENCLOSURE_CHECK_ID]
    registered = handler(SimpleNamespace(shape=shape), SimpleNamespace())
    assert registered.actual["side_thicknesses_mm"] == pytest.approx([3.0] * 4)
    assert registered.actual["pilot_depths_mm"] == pytest.approx([6.0] * 4)
    assert report.success
    check = report.measured_checks[0]
    assert check.status == "verified_correct"
    assert check.actual["side_thicknesses_mm"] == pytest.approx([3.0] * 4)
    assert check.actual["bottom_thickness_mm"] == pytest.approx(3.0)
    assert check.actual["open_top"] is True
    assert check.actual["topology_evidence"] == {
        "aperture_sample_count": 25,
        "aperture_material_sample_count": 0,
        "exterior_sample_count": 25,
        "exterior_material_sample_count": 0,
        "rim_sample_count": 4,
        "rim_material_sample_count": 4,
        "top_coordinate_mm": 40.0,
    }
    assert check.actual["boss_count"] == 4
    assert check.actual["boss_diameters_mm"] == pytest.approx([8.0] * 4)
    assert check.actual["boss_heights_mm"] == pytest.approx([8.0] * 4)
    assert check.actual["pilot_count"] == 4
    assert check.actual["pilot_diameters_mm"] == pytest.approx([3.0] * 4)
    assert check.actual["pilot_depths_mm"] == pytest.approx([6.0] * 4)
    assert check.actual["pilot_blind"] == [True] * 4
    assert check.actual["boss_centers_mm"] == [
        [-37.0, -22.0, 7.0],
        [-37.0, 22.0, 7.0],
        [37.0, -22.0, 7.0],
        [37.0, 22.0, 7.0],
    ]
    assert {
        assertion_id: assertion["status"]
        for assertion_id, assertion in check.actual["assertions"].items()
    } == {
        "wall_thickness": "verified_correct",
        "bottom_thickness": "verified_correct",
        "open_top": "verified_correct",
        "boss_count": "verified_correct",
        "boss_diameter": "verified_correct",
        "boss_height": "verified_correct",
        "pilot_diameter": "verified_correct",
        "pilot_depth": "verified_correct",
    }
    payload = report.to_dict()
    assert payload["contract_version"] == "lattice.cad-verification/2"
    assert truthful_completion_report(payload).measured_checks[0].status == "verified_correct"


def test_wrong_pilot_depth_only_marks_pilot_depth_wrong(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_enclosure(pilot_depth_mm=5.0))

    assert not report.success
    check = report.measured_checks[0]
    assert check.actual["pilot_depths_mm"] == pytest.approx([5.0] * 4)
    statuses = {
        assertion_id: assertion["status"]
        for assertion_id, assertion in check.actual["assertions"].items()
    }
    assert statuses.pop("pilot_depth") == "verified_wrong"
    assert set(statuses.values()) == {"verified_correct"}


def test_nonuniform_side_wall_only_marks_wall_thickness_wrong(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_enclosure(cavity_x_offset_mm=1.0))

    assert not report.success
    check = report.measured_checks[0]
    assert check.actual["side_thicknesses_mm"] == pytest.approx([4.0, 2.0, 3.0, 3.0])
    statuses = {
        assertion_id: assertion["status"]
        for assertion_id, assertion in check.actual["assertions"].items()
    }
    assert statuses.pop("wall_thickness") == "verified_wrong"
    assert set(statuses.values()) == {"verified_correct"}


def test_closed_top_is_geometrically_verified_wrong(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_enclosure(closed_top=True))

    assert not report.success
    check = report.measured_checks[0]
    assert check.actual["open_top"] is False
    assert check.actual["topology_evidence"]["aperture_material_sample_count"] == 25
    statuses = {
        assertion_id: assertion["status"]
        for assertion_id, assertion in check.actual["assertions"].items()
    }
    assert statuses.pop("open_top") == "verified_wrong"
    assert set(statuses.values()) == {"verified_correct"}


def test_through_pilots_do_not_pass_as_blind(tmp_path: Path) -> None:
    report = _run(tmp_path, shape=_enclosure(through_pilots=True))

    assert not report.success
    check = report.measured_checks[0]
    assert check.actual["pilot_blind"] == [False] * 4
    pilot_assertion = check.actual["assertions"]["pilot_depth"]
    assert pilot_assertion["status"] == "verified_wrong"
    assert pilot_assertion["component_statuses"]["blind_topology"] == "verified_wrong"


def test_unmeasurable_box_is_not_attempted_with_reason(tmp_path: Path) -> None:
    model = _artifact_model(
        tmp_path,
        shape=cq.Workplane("XY").box(100.0, 70.0, 40.0).val(),
    )
    requirement = derive_artifact_verification_requirements(BRIEF).required_checks[0]
    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        model,
        OPEN_TOP_ENCLOSURE_CHECK_ID,
    )
    evaluated = _evaluate_check(requirement, result)

    assert result["implementation_status"] == "not_attempted"
    assert evaluated.status == "not_attempted"
    assert "boss-and-pilot" in evaluated.message
    assert evaluated.actual["reason"] == evaluated.message
