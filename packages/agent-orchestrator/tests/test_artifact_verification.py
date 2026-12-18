from __future__ import annotations

import hashlib
from copy import deepcopy
from pathlib import Path

import cadquery as cq
import pytest

from agent_orchestrator.cad_verification import (
    ARTIFACT_WHOLE_FEATURE_ID,
    CADVerificationLoop,
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    ModelUsage,
    VerificationContractError,
    VisionInspection,
    derive_artifact_verification_requirements,
    derive_generated_verification_requirements,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
    ArtifactViewportCapture,
    TechnicalViewportCapture,
    validate_artifact_verification_model,
)
from virtual_cad.png_codec import PNG_SIGNATURE, decode_png


BRIEF = "Create a sculpted solid with an overall envelope of 20 x 10 x 3 mm."
CONNECTING_ROD_BRIEF = (
    "Create a one-piece connecting rod with 145 mm center-to-center distance "
    "between a 52 mm diameter big-end bore and a 22 mm diameter small-end bore. "
    "Join the ends with a symmetric I-beam shank whose web is at least 6 mm thick "
    "everywhere between the end transitions. Keep the rod geometry mirror-symmetric "
    "about the longitudinal plane through both bore axes. Machined from forged steel, "
    "overall 200 x 60 x 30 mm"
)


def _export_artifacts(
    root: Path,
    *,
    step_dimensions: tuple[float, float, float] = (20.0, 10.0, 3.0),
    stl_dimensions: tuple[float, float, float] | None = None,
) -> tuple[Path, Path]:
    step_shape = cq.Workplane("XY").box(*step_dimensions)
    stl_shape = (
        step_shape
        if stl_dimensions is None
        else cq.Workplane("XY").box(*stl_dimensions)
    )
    step_path = root / "generated.step"
    stl_path = root / "generated.stl"
    cq.exporters.export(step_shape, str(step_path))
    cq.exporters.export(stl_shape, str(stl_path))
    assert step_path.is_file() and stl_path.is_file()
    return step_path, stl_path


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _model(
    tmp_path: Path,
    *,
    brief: str = BRIEF,
    step_dimensions: tuple[float, float, float] = (20.0, 10.0, 3.0),
    stl_dimensions: tuple[float, float, float] | None = None,
) -> dict[str, object]:
    step_path, stl_path = _export_artifacts(
        tmp_path,
        step_dimensions=step_dimensions,
        stl_dimensions=stl_dimensions,
    )
    step_sha256, step_size = _identity(step_path)
    stl_sha256, stl_size = _identity(stl_path)
    requirements = derive_artifact_verification_requirements(brief)
    requirement = requirements.required_checks[0]
    construction_record_path = tmp_path / "construction-record.json"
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
        ],
    }


class _PassingInspector:
    def inspect(self, brief, required_feature_ids, views):
        assert brief == BRIEF
        assert tuple(required_feature_ids) == (ARTIFACT_WHOLE_FEATURE_ID,)
        assert tuple(item.view_id for item in views) == CANONICAL_VIEW_IDS
        return VisionInspection(
            features=(
                FeatureInspection(
                    feature_id=ARTIFACT_WHOLE_FEATURE_ID,
                    status="pass",
                    note="The whole artifact is visible in every canonical view.",
                ),
            ),
            usage=ModelUsage(
                provider="z.ai",
                model_id="fixture-vision",
                purpose="vision_inspection",
                input_tokens=10,
                output_tokens=5,
                input_usd_per_mtok=1.2,
                output_usd_per_mtok=4.1,
            ),
        )


def test_artifact_requirements_are_global_and_derived_from_explicit_envelope() -> None:
    requirements = derive_artifact_verification_requirements(BRIEF)

    assert requirements.required_feature_ids == (ARTIFACT_WHOLE_FEATURE_ID,)
    assert requirements.required_check_ids == ("overall_envelope",)
    assert requirements.required_checks[0].kind == "bounding_box"
    assert dict(requirements.required_checks[0].expected) == {
        "size_mm": [20.0, 10.0, 3.0],
        "tolerance_mm": 0.1,
    }


def test_artifact_requirements_bind_only_the_labelled_overall_triplet() -> None:
    requirements = derive_artifact_verification_requirements(
        "Make a base 20 x 30 x 5 mm with an overall envelope of 100 x 60 x 20 mm."
    )

    assert dict(requirements.required_checks[0].expected) == {
        "size_mm": [100.0, 60.0, 20.0],
        "tolerance_mm": 0.1,
    }


def test_artifact_requirements_reject_conflicting_labelled_envelopes() -> None:
    with pytest.raises(VerificationContractError, match="unambiguous"):
        derive_artifact_verification_requirements(
            "Overall 100 x 60 x 20 mm, but envelope 90 x 60 x 20 mm."
        )


@pytest.mark.parametrize(
    "brief",
    [
        "Create a smooth abstract solid.",
        "Create a 20 x 10 x 3 mm cutout inside a larger sculpted solid.",
        (
            "Create a bracket with a 100 x 60 x 6 mm back plate and an "
            "80 x 30 x 6 mm shelf."
        ),
        "\x00overall envelope 20 x 10 x 3 mm",
    ],
)
def test_artifact_requirements_reject_absent_ambiguous_or_invalid_dimensions(
    brief: str,
) -> None:
    with pytest.raises(VerificationContractError):
        derive_artifact_verification_requirements(brief)


def test_strict_model_validator_normalizes_exact_content_addressed_contract(
    tmp_path: Path,
) -> None:
    model = _model(tmp_path)

    normalized = validate_artifact_verification_model(
        model,
        workspace_root=tmp_path,
    )

    assert normalized == model
    assert "build_plan" not in normalized
    assert normalized["verification_checks"] == [
        {
            "check_id": "overall_envelope",
            "expected": {
                "size_mm": [20.0, 10.0, 3.0],
                "tolerance_mm": 0.1,
            },
            "kind": "bounding_box",
            "parameters": {},
        }
    ]


def test_generated_hard_part_checks_share_the_adapter_contract(tmp_path: Path) -> None:
    model = _model(
        tmp_path,
        brief=CONNECTING_ROD_BRIEF,
        step_dimensions=(200.0, 60.0, 30.0),
    )
    required, structural = derive_generated_verification_requirements(
        CONNECTING_ROD_BRIEF
    )
    checks = (*required, *structural)
    model["verification_checks"] = [
        {
            "check_id": item.check_id,
            "expected": dict(item.expected),
            "kind": item.kind,
            "parameters": {},
        }
        for item in checks
    ]

    normalized = validate_artifact_verification_model(model, workspace_root=tmp_path)

    assert [item["check_id"] for item in normalized["verification_checks"]] == [
        "connecting_rod_metrology",
        "section_symmetry_metrology",
        "overall_envelope",
        "acknowledged_requirement_gaps",
        "artifact_integrity",
    ]
    incomplete = deepcopy(model)
    incomplete["verification_checks"] = incomplete["verification_checks"][:-1]
    with pytest.raises(
        VerificationContractError,
        match="checks do not match the original brief",
    ):
        validate_artifact_verification_model(incomplete, workspace_root=tmp_path)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda model: model.pop("step_sha256"), "fields"),
        (lambda model: model.pop("construction_record_sha256"), "fields"),
        (
            lambda model: model.__setitem__("construction_record_sha256", "0" * 64),
            "identity",
        ),
        (
            lambda model: model.__setitem__(
                "construction_witness_path",
                model["construction_record_path"],
            ),
            "both present",
        ),
        (lambda model: model.__setitem__("stl_sha256", "0" * 64), "identity"),
        (lambda model: model.__setitem__("step_size_bytes", 1), "identity"),
        (lambda model: model.__setitem__("unexpected", True), "fields"),
    ],
)
def test_strict_model_validator_rejects_missing_forged_or_unknown_identity_fields(
    tmp_path: Path,
    mutation,
    message: str,
) -> None:
    model = _model(tmp_path)
    mutation(model)

    with pytest.raises(VerificationContractError, match=message):
        validate_artifact_verification_model(model)


@pytest.mark.parametrize(
    "mutate_check",
    [
        lambda check: check.__setitem__("check_id", "wall_thickness"),
        lambda check: check.__setitem__("kind", "surface_area"),
        lambda check: check.__setitem__("parameters", {"feature_id": "easy-region"}),
        lambda check: check["expected"].__setitem__("feature_id", "easy-region"),
        lambda check: check["expected"].__setitem__("tolerance_mm", 50.0),
        lambda check: check["expected"].__setitem__("size_mm", [1.0, 1.0, 1.0]),
    ],
)
def test_strict_model_validator_rejects_unknown_scoped_or_self_claimed_checks(
    tmp_path: Path,
    mutate_check,
) -> None:
    model = _model(tmp_path)
    checks = model["verification_checks"]
    assert isinstance(checks, list)
    mutate_check(checks[0])

    with pytest.raises(VerificationContractError):
        validate_artifact_verification_model(model)


def test_artifact_identity_is_rechecked_after_publication(tmp_path: Path) -> None:
    model = _model(tmp_path)
    stl_path = Path(str(model["stl_path"]))
    stl_path.write_bytes(stl_path.read_bytes() + b"tamper")

    with pytest.raises(VerificationContractError, match="identity"):
        validate_artifact_verification_model(model)
    with pytest.raises(VerificationContractError, match="identity"):
        ArtifactViewportCapture().capture(model, "iso")
    with pytest.raises(VerificationContractError, match="identity"):
        ArtifactMeasurementRunner().run(model, "overall_envelope")


def test_artifact_paths_must_be_regular_absolute_unlinked_files(
    tmp_path: Path,
) -> None:
    model = _model(tmp_path)
    step_path = Path(str(model["step_path"]))
    link = tmp_path / "linked.step"
    link.symlink_to(step_path)
    model["step_path"] = str(link)

    with pytest.raises(VerificationContractError, match="symlink"):
        validate_artifact_verification_model(model)


def test_artifact_workspace_root_is_enforced(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    inside = tmp_path / "inside"
    outside.mkdir()
    inside.mkdir()
    model = _model(outside)

    with pytest.raises(VerificationContractError, match="outside"):
        validate_artifact_verification_model(model, workspace_root=inside)


def test_artifact_measurement_imports_step_and_returns_global_envelope(
    tmp_path: Path,
) -> None:
    model = _model(tmp_path)

    measured = ArtifactMeasurementRunner().run(model, "overall_envelope")

    assert measured["implementation_status"] == "implemented"
    assert measured["tool_id"] == "overall_envelope"
    assert measured["check_kind"] == "bounding_box"
    assert measured["method"] == "opencascade_independent_step_bounding_box"
    assert measured["actual"]["size_mm"] == pytest.approx([20.0, 10.0, 3.0])
    assert measured["actual"]["solid_count"] == 1


def test_artifact_runner_rejects_unknown_or_feature_scoped_measurements(
    tmp_path: Path,
) -> None:
    model = _model(tmp_path)

    with pytest.raises(VerificationContractError, match="only overall_envelope"):
        ArtifactMeasurementRunner().run(model, "wall_thickness")


def test_same_volume_different_shape_step_and_stl_pair_is_rejected(
    tmp_path: Path,
) -> None:
    # Both boxes have 600 mm^3 volume, so the closed-mesh volume proof passes.
    # The canonical STL is re-tessellated from the exact STEP and must match the
    # published STL byte-for-byte, so a substituted-shape STL is exposed at that
    # binding gate before any envelope measurement is even attempted.
    model = _model(tmp_path, stl_dimensions=(30.0, 10.0, 2.0))

    assert validate_artifact_verification_model(model)
    with pytest.raises(VerificationContractError, match="bound to its STL"):
        ArtifactMeasurementRunner().run(model, "overall_envelope")
    with pytest.raises(VerificationContractError, match="bound to its STL"):
        ArtifactViewportCapture().capture(model, "iso")


def test_artifact_viewport_renders_all_seven_canonical_views(tmp_path: Path) -> None:
    model = _model(tmp_path)
    capture = ArtifactViewportCapture(workspace_root=tmp_path)

    images = [capture.capture(model, view_id) for view_id in CANONICAL_VIEW_IDS]

    assert len(images) == 7
    assert all(image.startswith(PNG_SIGNATURE) for image in images)
    assert all(decode_png(image).width == 256 for image in images)
    assert len({hashlib.sha256(image).hexdigest() for image in images}) == 7


def test_artifact_verification_loop_preserves_truth_recomputation(
    tmp_path: Path,
) -> None:
    model = _model(tmp_path)
    requirements = derive_artifact_verification_requirements(BRIEF)
    loop = CADVerificationLoop(
        capture=ArtifactViewportCapture(workspace_root=tmp_path),
        inspector=_PassingInspector(),
        measurements=ArtifactMeasurementRunner(workspace_root=tmp_path),
        max_iterations=1,
    )

    report = loop.run(
        brief=BRIEF,
        model=model,
        required_feature_ids=requirements.required_feature_ids,
        required_checks=requirements.required_checks,
    )

    assert report.success is True
    assert report.required_feature_ids == (ARTIFACT_WHOLE_FEATURE_ID,)
    assert report.required_check_ids == ("overall_envelope",)
    assert truthful_completion_report(report.to_dict()).success is True

    tampered = report.to_dict()
    tampered["measured_checks"][0]["actual"]["x_mm"] = 2.0
    tampered["measured_checks"][0]["actual"]["size_mm"] = [2.0, 10.0, 3.0]
    with pytest.raises(VerificationContractError, match="contradicts kernel values"):
        truthful_completion_report(tampered)


def test_wrong_generated_envelope_fails_the_existing_completion_gate(
    tmp_path: Path,
) -> None:
    brief = "Create a solid with an overall envelope of 21 x 10 x 3 mm."
    model = _model(tmp_path, brief=brief)
    requirements = derive_artifact_verification_requirements(brief)

    class Inspector(_PassingInspector):
        def inspect(self, _brief, required_feature_ids, views):
            return super().inspect(BRIEF, required_feature_ids, views)

    report = CADVerificationLoop(
        capture=ArtifactViewportCapture(),
        inspector=Inspector(),
        measurements=ArtifactMeasurementRunner(),
        max_iterations=1,
    ).run(
        brief=brief,
        model=model,
        required_feature_ids=requirements.required_feature_ids,
        required_checks=requirements.required_checks,
    )

    assert report.success is False
    assert report.measured_checks[0].status == "fail"
    assert report.missing_or_failed == ("check:overall_envelope:fail",)


def test_build_plan_and_artifact_adapters_remain_separate(tmp_path: Path) -> None:
    artifact_model = _model(tmp_path)
    legacy_model = {
        "stl_path": artifact_model["stl_path"],
        "step_path": artifact_model["step_path"],
        "build_plan": {"features": []},
    }

    with pytest.raises(VerificationContractError, match="build_plan"):
        TechnicalViewportCapture().capture(artifact_model, "iso")
    with pytest.raises(VerificationContractError, match="fields"):
        ArtifactViewportCapture().capture(legacy_model, "iso")


def test_model_check_descriptor_is_not_mutated_by_validation(tmp_path: Path) -> None:
    model = _model(tmp_path)
    original = deepcopy(model)

    validate_artifact_verification_model(model)

    assert model == original
