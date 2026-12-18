from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_orchestrator import verification_adapters
from agent_orchestrator.cad_verification import (
    CADVerificationLoop,
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    ModelUsage,
    VerificationContractError,
    VisionInspection,
    truthful_completion_report,
)
from agent_orchestrator.verification_adapters import (
    KernelMeasurementRunner,
    TechnicalViewportCapture,
    build_vision_inspector,
)
from cad_generation import execute_feature_plan
from cad_ir import PortCutoutNode
from virtual_cad.png_codec import PNG_SIGNATURE, decode_png


_BODY_KEYED_KERNEL = "body_id" in PortCutoutNode.model_fields


ASYMMETRIC_PLATE_PLAN: dict[str, object] = {
    "document_id": "verification-adapter-asymmetric-plate",
    "features": [
        {
            "id": "plate",
            "kind": "extrude",
            "operation": "new",
            "parameters": {
                "distance_mm": 7.0,
                "profile": {
                    "type": "rectangle",
                    "width_mm": 52.0,
                    "height_mm": 37.0,
                },
            },
        },
        {
            "id": "left-m3-hole",
            "kind": "hole",
            "operation": "subtract",
            "parameters": {
                "axis": [0.0, 0.0, -1.0],
                "center_mm": [-17.0, -6.0, 7.0],
                "diameter_mm": 3.0,
                "hole_type": "drilled",
                "termination": "through",
            },
        },
        {
            "id": "right-m3-hole",
            "kind": "hole",
            "operation": "subtract",
            "parameters": {
                "axis": [0.0, 0.0, -1.0],
                "center_mm": [15.0, -6.0, 7.0],
                "diameter_mm": 3.0,
                "hole_type": "drilled",
                "termination": "through",
            },
        },
    ],
}


def _plate_feature(
    *,
    z: float = 0.0,
    width: float = 60.0,
    height: float = 40.0,
    thickness: float = 5.0,
) -> dict[str, object]:
    return {
        "id": "plate",
        "kind": "extrude",
        "operation": "new",
        "parameters": {
            "origin_mm": [0.0, 0.0, z],
            "distance_mm": thickness,
            "profile": {
                "type": "rectangle",
                "width_mm": width,
                "height_mm": height,
            },
        },
    }


def _hole_feature(
    feature_id: str,
    x: float,
    y: float,
    z: float,
    diameter: float = 3.0,
) -> dict[str, object]:
    return {
        "id": feature_id,
        "kind": "hole",
        "operation": "subtract",
        "parameters": {
            "axis": [0.0, 0.0, -1.0],
            "center_mm": [x, y, z],
            "diameter_mm": diameter,
            "hole_type": "drilled",
            "termination": "through",
        },
    }


def _boss_feature(feature_id: str, x: float, z: float) -> dict[str, object]:
    return {
        "id": feature_id,
        "kind": "boss",
        "operation": "add",
        "parameters": {
            "center_mm": [x, 0.0, z],
            "outer_diameter_mm": 8.0,
            "height_mm": 3.0,
            "fastener_diameter_mm": 3.0,
            "radial_clearance_mm": 0.2,
            "pocket_depth_mm": "through",
        },
    }


def _execute_model(
    tmp_path: Path,
    plan: dict[str, object],
    generation: str,
) -> dict[str, object]:
    result = execute_feature_plan(
        plan,
        workspace=tmp_path,
        generation=generation,
    )
    assert result.status == "success", [
        diagnostic.as_mapping() for diagnostic in result.diagnostics
    ]
    artifacts = {
        str(artifact["artifact_type"]): Path(str(artifact["path"]))
        for artifact in result.artifacts
    }
    assert artifacts["stl"].is_file()
    assert artifacts["step"].is_file()
    return {
        "stl_path": str(artifacts["stl"]),
        "step_path": str(artifacts["step"]),
        "build_plan": plan,
    }


def _with_body(feature: dict[str, object], body_id: str) -> dict[str, object]:
    if _BODY_KEYED_KERNEL:
        feature["body_id"] = body_id
    return feature


def _shell_body_features(
    name: str,
    *,
    x_mm: float,
    thin_wall: bool = False,
) -> list[dict[str, object]]:
    body_id = f"{name}-body"
    blank_id = f"{name}-blank"
    shell_id = f"{name}-shell"
    lip_id = f"{name}-lip"
    features: list[dict[str, object]] = [
        {
            "id": blank_id,
            "kind": "extrude",
            "operation": "new",
            "body_id": body_id,
            "parameters": {
                "origin_mm": [x_mm, 0.0, 0.0],
                "distance_mm": 15.0,
                "profile": {
                    "type": "rectangle",
                    "width_mm": 40.0,
                    "height_mm": 30.0,
                },
            },
        },
        {
            "id": shell_id,
            "kind": "shell",
            "body_id": body_id,
            "dependencies": [blank_id],
            "parameters": {
                "direction": "inward",
                "thickness_mm": 2.5,
            },
        },
        {
            "id": lip_id,
            "kind": "tongue_groove_lip",
            "operation": "add",
            "body_id": body_id,
            "dependencies": [shell_id],
            "parameters": {
                "center_mm": [x_mm, 0.0, 15.0],
                "outer_width_mm": 39.0,
                "outer_depth_mm": 29.0,
                "lip_width_mm": 0.5,
                "height_mm": 0.5,
                "role": "tongue",
                "radial_clearance_mm": 0.15,
            },
        },
    ]
    if thin_wall:
        features.append(
            {
                "id": f"{name}-wall-notch",
                "kind": "port_cutout",
                "operation": "subtract",
                "body_id": body_id,
                "dependencies": [lip_id],
                "parameters": {
                    "center_mm": [x_mm, 14.5, 7.5],
                    "width_mm": 10.0,
                    "height_mm": 5.0,
                    "depth_mm": 1.0,
                    "axis": "+y",
                    "corner_radius_mm": 0.0,
                },
            }
        )
    return features


def _with_scoped_wall_check(
    model: dict[str, object],
    feature_ids: list[str],
) -> dict[str, object]:
    model["verification_checks"] = {
        "selected-shell-wall": {
            "kind": "wall_thickness",
            "expected": {"minimum_mm": 2.5},
            "parameters": {
                "minimum_mm": 2.5,
                "feature_ids": feature_ids,
            },
        }
    }
    return model


def test_technical_capture_renders_seven_distinct_bounded_canonical_pngs(
    tmp_path: Path,
) -> None:
    model = _execute_model(tmp_path, ASYMMETRIC_PLATE_PLAN, "canonical-capture")
    capture = TechnicalViewportCapture()

    images = {
        view_id: capture.capture(model, view_id)
        for view_id in CANONICAL_VIEW_IDS
    }

    assert all(image.startswith(PNG_SIGNATURE) for image in images.values())
    assert {(
        decode_png(image).width,
        decode_png(image).height,
    ) for image in images.values()} == {(256, 256)}
    assert len({hashlib.sha256(image).hexdigest() for image in images.values()}) == 7
    assert capture.capture(model, "iso") == images["iso"]


def test_technical_capture_rejects_contract_violations_before_rendering(
    tmp_path: Path,
) -> None:
    model = _execute_model(tmp_path, ASYMMETRIC_PLATE_PLAN, "capture-contract")
    capture = TechnicalViewportCapture()

    with pytest.raises(VerificationContractError, match="viewport ID"):
        capture.capture(model, "perspective")
    with pytest.raises(VerificationContractError, match="build_plan"):
        capture.capture({**model, "build_plan": []}, "iso")
    with pytest.raises(VerificationContractError, match="step_path"):
        capture.capture({"stl_path": model["stl_path"], "build_plan": {}}, "iso")


def test_technical_capture_propagates_checkpoints_and_enforces_workspace_root(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    model = _execute_model(workspace, ASYMMETRIC_PLATE_PLAN, "rooted-capture")
    checkpoints = 0

    def checkpoint() -> None:
        nonlocal checkpoints
        checkpoints += 1

    image = TechnicalViewportCapture(
        workspace_root=workspace,
        checkpoint=checkpoint,
    ).capture(model, "iso")

    assert image.startswith(PNG_SIGNATURE)
    assert checkpoints > 4

    outside = tmp_path / "outside.stl"
    outside.write_bytes(Path(str(model["stl_path"])).read_bytes())
    escaped = workspace / "escaped.stl"
    escaped.symlink_to(outside)
    with pytest.raises(VerificationContractError, match="symlink"):
        TechnicalViewportCapture(workspace_root=workspace).capture(
            {**model, "stl_path": str(escaped)},
            "iso",
        )


def test_technical_capture_rejects_post_validation_symlink_swap(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    model = _execute_model(workspace, ASYMMETRIC_PLATE_PLAN, "capture-swap")
    stl_path = Path(str(model["stl_path"]))
    outside = tmp_path / "outside.stl"
    outside.write_bytes(stl_path.read_bytes())
    checkpoints = 0

    def swap_after_validation() -> None:
        nonlocal checkpoints
        checkpoints += 1
        if checkpoints == 2:
            stl_path.unlink()
            stl_path.symlink_to(outside)

    with pytest.raises(VerificationContractError):
        TechnicalViewportCapture(
            workspace_root=workspace,
            checkpoint=swap_after_validation,
        ).capture(model, "iso")


class _ScriptedPassingInspector:
    def inspect(self, brief, required_feature_ids, views):
        assert brief == "Build an asymmetric plate with two M3 mounting holes."
        assert tuple(view.view_id for view in views) == CANONICAL_VIEW_IDS
        return VisionInspection(
            features=tuple(
                FeatureInspection(
                    feature_id=feature_id,
                    status="pass",
                    note=f"{feature_id} is visible in the canonical renders.",
                )
                for feature_id in required_feature_ids
            ),
            usage=ModelUsage(
                provider="fixture",
                model_id="scripted-vision",
                purpose="vision_inspection",
                input_tokens=7,
                output_tokens=3,
                input_usd_per_mtok=0.0,
                output_usd_per_mtok=0.0,
            ),
        )


def test_real_adapters_pass_truthful_round_trip_for_asymmetric_plate(
    tmp_path: Path,
) -> None:
    model = _execute_model(tmp_path, ASYMMETRIC_PLATE_PLAN, "asymmetric-plate")
    report = CADVerificationLoop(
        capture=TechnicalViewportCapture(),
        inspector=_ScriptedPassingInspector(),
        measurements=KernelMeasurementRunner(),
        max_iterations=1,
    ).run(
        brief="Build an asymmetric plate with two M3 mounting holes.",
        model=model,
        required_feature_ids=("plate", "left-m3-hole", "right-m3-hole"),
        required_check_ids=("m3_hole_spacing",),
    )

    assert report.success is True
    assert report.missing_or_failed == ()
    assert tuple(view.view_id for view in report.rendered_views) == CANONICAL_VIEW_IDS
    assert all(view.media_type == "image/png" for view in report.rendered_views)
    assert all(
        view.content.startswith(PNG_SIGNATURE)
        and view.byte_count == len(view.content)
        and view.sha256 == hashlib.sha256(view.content).hexdigest()
        for view in report.rendered_views
    )
    assert len({view.sha256 for view in report.rendered_views}) == 7

    check = report.measured_checks[0]
    assert check.check_id == check.tool_id == "m3_hole_spacing"
    assert check.status == "pass"
    assert check.method == "cadquery_brep_measurement"
    assert check.actual["diameter_mm"] == pytest.approx(3.0)
    assert check.actual["spacing_mm"] == pytest.approx(32.0)
    assert check.actual["centers_mm"][0] == pytest.approx([-17.0, -6.0, 3.5])
    assert check.actual["centers_mm"][1] == pytest.approx([15.0, -6.0, 3.5])

    payload = json.loads(json.dumps(report.to_dict()))
    round_trip = truthful_completion_report(payload)
    assert round_trip.success is True
    assert round_trip.to_dict() == payload


def test_kernel_runner_supports_arbitrary_registered_ids_and_preserves_expected(
    tmp_path: Path,
) -> None:
    model = _execute_model(tmp_path, ASYMMETRIC_PLATE_PLAN, "generic-measurement")
    expected = {"area_mm2": 1.0, "nested": {"source": "request"}}
    build_plan = deepcopy(model["build_plan"])
    assert isinstance(build_plan, dict)
    build_plan["metadata"] = {
        "verification_checks": [
            {
                "check_id": "actual-surface-area",
                "kind": "area",
                "check_kind": "area",
                "parameters": {},
                "expected": expected,
            },
            {
                "check_id": "actual-volume",
                "kind": "custom_volume",
                "check_kind": "custom_volume",
                "parameters": {"scope": "all_solids"},
                "expected": {"volume_mm3": 1.0},
            },
        ]
    }
    model["build_plan"] = build_plan

    measured = KernelMeasurementRunner().run(model, "actual-surface-area")

    assert measured["implementation_status"] == "implemented", measured
    assert measured["tool_id"] == "actual-surface-area"
    assert measured["check_kind"] == "area"
    assert measured["expected"] == expected
    assert measured["actual"]["area_mm2"] > 1.0
    assert measured["method"] == "opencascade_brep_surface_area"

    def custom_volume(execution, request):
        assert request.parameters == {"scope": "all_solids"}
        assert execution.shape is not None
        return {
            "actual": {"volume_mm3": float(execution.shape.Volume())},
            "method": "opencascade_brep_volume",
        }

    custom_volume.generated_cad_cache_identity = {  # type: ignore[attr-defined]
        "handler": "fixture-custom-volume",
        "version": 1,
    }
    custom = KernelMeasurementRunner(
        {"custom_volume": custom_volume}
    ).run(model, "actual-volume")
    assert custom["implementation_status"] == "implemented"
    assert custom["expected"] == {"volume_mm3": 1.0}
    assert custom["actual"]["volume_mm3"] > 1.0
    assert custom["method"] == "opencascade_brep_volume"

    unknown = KernelMeasurementRunner().run(model, "unknown-check")
    assert unknown["implementation_status"] == "unimplemented"
    assert "not registered" in unknown["message"]


def test_kernel_runner_rejects_opaque_custom_handler_cache_identity() -> None:
    def handler_factory(enabled: bool):
        def custom_handler(_execution, _request):
            return {
                "actual": {"enabled": enabled},
                "method": "fixture",
            }

        return custom_handler

    runner = KernelMeasurementRunner(
        {"opaque_custom": handler_factory(True)}
    )

    with pytest.raises(
        TypeError,
        match="custom measurement handlers must declare",
    ):
        runner.generated_cad_cache_identity()


def test_kernel_runner_binds_artifacts_to_replay_and_cache_key(tmp_path: Path) -> None:
    artifact_plan = deepcopy(ASYMMETRIC_PLATE_PLAN)
    artifact_plan["document_id"] = "different-valid-artifact"
    features = artifact_plan["features"]
    assert isinstance(features, list)
    for feature, center in zip(features[1:], (-10.0, 10.0), strict=True):
        parameters = feature["parameters"]
        assert isinstance(parameters, dict)
        parameters.update(center_mm=[center, -6.0, 7.0], diameter_mm=5.0)

    plan_model = _execute_model(tmp_path, ASYMMETRIC_PLATE_PLAN, "plan-artifact")
    other_model = _execute_model(tmp_path, artifact_plan, "other-artifact")
    mismatch = {**other_model, "build_plan": ASYMMETRIC_PLATE_PLAN}

    with pytest.raises(VerificationContractError, match="replayed BuildPlan"):
        TechnicalViewportCapture().capture(mismatch, "iso")

    fresh = KernelMeasurementRunner().run(mismatch, "m3_hole_spacing")
    assert fresh["implementation_status"] == "unimplemented"
    assert "replayed BuildPlan" in fresh["message"]

    runner = KernelMeasurementRunner()
    assert (
        runner.run(plan_model, "m3_hole_spacing")["implementation_status"]
        == "implemented"
    )
    cached_mismatch = runner.run(mismatch, "m3_hole_spacing")
    assert cached_mismatch["implementation_status"] == "unimplemented"
    assert "actual" not in cached_mismatch


def test_capture_rejects_buildplans_with_silently_unexecuted_nodes(
    tmp_path: Path,
) -> None:
    artifact_plan: dict[str, object] = {
        "document_id": "unsupported-binding-plan",
        "features": [_plate_feature()],
    }
    model = _execute_model(tmp_path, artifact_plan, "unsupported-binding")
    model["build_plan"] = {
        "id": "unsupported-binding-plan",
        "schema_version": 1,
        "object_type": "generic_part",
        "request_sha256": hashlib.sha256(b"plate plus future feature").hexdigest(),
        "nodes": [
            {
                "id": "plate",
                "kind": "solid.extrude",
                "operation": "new",
                "parameters": {
                    "origin_mm": [0.0, 0.0, 0.0],
                    "distance_mm": 5.0,
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 60.0,
                        "height_mm": 40.0,
                    },
                },
            },
            {
                "id": "unexecuted-future-feature",
                "kind": "future.secret_feature",
                "dependencies": ["plate"],
                "parameters": {},
            },
        ],
        "requested_features": [],
        "checklist": [],
        "unmet_requirements": [],
        "referenced_objects": [],
        "output_targets": ["step", "stl"],
        "metadata": {},
    }

    with pytest.raises(VerificationContractError, match="unsupported feature"):
        TechnicalViewportCapture().capture(model, "iso")


def test_kernel_runner_rejects_axially_distant_selected_hole_decoys(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "axially-distant-hole-decoys",
        "features": [
            _plate_feature(z=10.0),
            _hole_feature("decoy-left", -16.0, 0.0, 15.0),
            _hole_feature("decoy-right", 16.0, 0.0, 15.0),
            _hole_feature("target-left", -16.0, 0.0, 0.0),
            _hole_feature("target-right", 16.0, 0.0, 0.0),
        ],
    }
    model = _execute_model(tmp_path, plan, "axial-hole-decoys")
    model["verification_checks"] = {
        "target-spacing": {
            "kind": "hole_spacing",
            "parameters": {"node_ids": ["target-left", "target-right"]},
            "expected": {"diameter_mm": 3.0, "spacing_mm": 32.0},
        }
    }

    measured = KernelMeasurementRunner().run(model, "target-spacing")

    assert measured["implementation_status"] == "unimplemented"
    assert "requested hole feature" in measured["message"]


def test_kernel_runner_honors_hole_id_and_four_center_pattern_policy(
    tmp_path: Path,
) -> None:
    diameter_plan: dict[str, object] = {
        "document_id": "diameter-node-selection",
        "features": [
            _plate_feature(),
            _hole_feature("small-hole", -10.0, 0.0, 5.0, 3.0),
            _hole_feature("large-hole", 10.0, 0.0, 5.0, 5.0),
        ],
    }
    diameter_model = _execute_model(tmp_path, diameter_plan, "diameter-selection")
    diameter_model["verification_checks"] = {
        "large-diameter": {
            "kind": "hole_diameter",
            "parameters": {"node_id": "large-hole"},
            "expected": {"diameter_mm": 5.0},
        }
    }
    diameter = KernelMeasurementRunner().run(diameter_model, "large-diameter")

    assert diameter["implementation_status"] == "implemented"
    assert diameter["actual"]["diameter_mm"] == pytest.approx(5.0)
    assert diameter["actual"]["center_mm"] == pytest.approx([10.0, 0.0, 2.5])

    pattern_plan: dict[str, object] = {
        "document_id": "four-center-m3-pattern",
        "features": [
            _plate_feature(width=60.0, height=60.0),
            {
                "id": "m3-holes",
                "kind": "hole",
                "operation": "subtract",
                "parameters": {
                    "axis": [0.0, 0.0, -1.0],
                    "centers_mm": [
                        [-16.0, -16.0, 5.0],
                        [16.0, -16.0, 5.0],
                        [-16.0, 16.0, 5.0],
                        [16.0, 16.0, 5.0],
                    ],
                    "diameter_mm": 3.0,
                    "termination": "through",
                },
            },
        ],
    }
    pattern_model = _execute_model(tmp_path, pattern_plan, "four-m3")
    pattern = KernelMeasurementRunner().run(pattern_model, "m3_hole_spacing")

    assert pattern["implementation_status"] == "implemented"
    assert pattern["actual"]["diameter_mm"] == pytest.approx(3.0)
    assert pattern["actual"]["spacing_mm"] == pytest.approx(32.0)
    assert pattern["actual"]["hole_count"] == 4
    assert len(pattern["actual"]["centers_mm"]) == 2
    assert math.dist(*pattern["actual"]["centers_mm"]) == pytest.approx(32.0)


def test_kernel_runner_fails_cleanly_when_selected_hole_is_absent(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "one-of-two-holes",
        "features": [
            _plate_feature(),
            {
                "id": "m3-holes",
                "kind": "hole",
                "operation": "subtract",
                "parameters": {
                    "axis": [0.0, 0.0, -1.0],
                    "centers_mm": [[-16.0, 0.0, 5.0], [1_000.0, 0.0, 5.0]],
                    "diameter_mm": 3.0,
                    "termination": "through",
                },
            },
        ],
    }
    model = _execute_model(tmp_path, plan, "one-of-two")

    measured = KernelMeasurementRunner().run(model, "m3_hole_spacing")

    assert measured["implementation_status"] == "unimplemented"
    assert "ValueError" not in measured.get("message", "")


def test_kernel_runner_rejects_same_xy_bosses_at_the_wrong_z(tmp_path: Path) -> None:
    plan: dict[str, object] = {
        "document_id": "boss-z-decoys",
        "features": [
            _plate_feature(width=100.0),
            _boss_feature("target-left", -16.0, 0.0),
            _boss_feature("target-right", 16.0, 0.0),
            _boss_feature("decoy-left", -16.0, 10.0),
            _boss_feature("decoy-right", 16.0, 10.0),
        ],
    }
    model = _execute_model(tmp_path, plan, "boss-z-decoys")
    model["verification_checks"] = {
        "target-boss-spacing": {
            "kind": "boss_spacing",
            "parameters": {"node_ids": ["target-left", "target-right"]},
            "expected": {"x_mm": 32.0, "y_mm": 0.0},
        }
    }

    measured = KernelMeasurementRunner().run(model, "target-boss-spacing")

    assert measured["implementation_status"] == "unimplemented"
    assert "requested boss feature" in measured["message"]


def test_kernel_runner_measures_feature_bound_rectangular_cutout_size(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "rectangular-fan-cutout",
        "features": [
            _plate_feature(width=60.0, height=60.0, thickness=5.0),
            {
                "id": "fan-cutout",
                "kind": "port_cutout",
                "operation": "subtract",
                "parameters": {
                    "center_mm": [0.0, 0.0, 2.5],
                    "width_mm": 40.0,
                    "height_mm": 40.0,
                    "depth_mm": 7.0,
                    "axis": "+z",
                    "corner_radius_mm": 0.0,
                },
            },
        ],
    }
    model = _execute_model(tmp_path, plan, "rectangular-fan-cutout")
    model["verification_checks"] = {
        "fan-diameter": {
            "kind": "diameter",
            "parameters": {"feature_ids": ["fan-cutout"]},
            "expected": {"diameter_mm": 40.0},
        },
        "fan-size": {
            "kind": "cutout_size",
            "parameters": {"feature_ids": ["fan-cutout"]},
            "expected": {"width_mm": 40.0, "height_mm": 40.0},
        },
    }
    runner = KernelMeasurementRunner()

    mislabeled = runner.run(model, "fan-diameter")
    measured = runner.run(model, "fan-size")

    assert mislabeled["implementation_status"] == "unimplemented"
    assert "requested measurement features" in mislabeled["message"]
    assert measured["implementation_status"] == "implemented", measured
    assert measured["actual"]["width_mm"] == pytest.approx(40.0)
    assert measured["actual"]["height_mm"] == pytest.approx(40.0)
    assert measured["actual"]["area_mm2"] == pytest.approx(1_600.0)
    assert measured["actual"]["through_clearance"] is True
    assert measured["method"] == "opencascade_through_profile_clearance"


@pytest.mark.parametrize("failure_mode", ["buried", "corner-obstruction"])
def test_kernel_runner_rejects_cutouts_without_a_clear_through_profile(
    tmp_path: Path,
    failure_mode: str,
) -> None:
    cutout_depth = 1.0 if failure_mode == "buried" else 7.0
    features: list[dict[str, object]] = [
        _plate_feature(width=40.0, height=40.0, thickness=5.0),
        {
            "id": "selected-cutout",
            "kind": "port_cutout",
            "operation": "subtract",
            "parameters": {
                "center_mm": [0.0, 0.0, 2.5],
                "width_mm": 20.0,
                "height_mm": 20.0,
                "depth_mm": cutout_depth,
                "axis": "+z",
                "corner_radius_mm": 0.0,
            },
        },
    ]
    if failure_mode == "corner-obstruction":
        features.append(
            {
                "id": "corner-obstruction",
                "kind": "extrude",
                "operation": "add",
                "parameters": {
                    "origin_mm": [0.0, 0.0, 0.0],
                    "distance_mm": 5.0,
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 5.0,
                        "height_mm": 5.0,
                        "center_mm": [7.5, 7.5],
                    },
                },
            }
        )
    plan: dict[str, object] = {
        "document_id": f"invalid-cutout-{failure_mode}",
        "features": features,
    }
    model = _execute_model(tmp_path, plan, f"invalid-cutout-{failure_mode}")
    model["verification_checks"] = {
        "selected-size": {
            "kind": "cutout_size",
            "parameters": {"feature_ids": ["selected-cutout"]},
            "expected": {"width_mm": 20.0, "height_mm": 20.0},
        }
    }

    measured = KernelMeasurementRunner().run(model, "selected-size")

    assert measured["implementation_status"] == "unimplemented"
    assert "cutout" in measured["message"]


def test_kernel_runner_measures_complete_wall_thickness_from_brep(
    tmp_path: Path,
) -> None:
    model = _execute_model(tmp_path, ASYMMETRIC_PLATE_PLAN, "wall-measurement")

    measured = KernelMeasurementRunner().run(model, "wall_thickness")

    assert measured["implementation_status"] == "implemented"
    assert measured["actual"]["minimum_mm"] == pytest.approx(7.0)
    assert measured["method"] == "opencascade_wall_thickness_probes"


def test_kernel_runner_scopes_shell_wall_away_from_thin_terminal_lip(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "selected-shell-with-thin-lip",
        "features": _shell_body_features("base", x_mm=0.0),
    }
    model = _with_scoped_wall_check(
        _execute_model(tmp_path, plan, "selected-shell-with-thin-lip"),
        ["base-shell"],
    )
    runner = KernelMeasurementRunner()

    unscoped = runner.run(model, "wall_thickness")
    scoped = runner.run(model, "selected-shell-wall")

    assert unscoped["implementation_status"] == "implemented", unscoped
    assert unscoped["actual"]["minimum_mm"] == pytest.approx(0.5)
    assert scoped["implementation_status"] == "implemented", scoped
    assert scoped["actual"]["minimum_mm"] == pytest.approx(2.5)
    assert scoped["actual"]["scope"] == (
        "selected_terminal_named_body_shell_material"
    )
    assert scoped["actual"]["feature_ids"] == ["base-shell"]
    assert scoped["actual"]["body_ids"] == ["base-body"]
    assert scoped["method"] == (
        "opencascade_terminal_named_body_shell_intersection"
    )


def test_kernel_runner_selected_shell_exposes_terminal_wall_thinning(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "selected-shell-with-wall-notch",
        "features": _shell_body_features(
            "base",
            x_mm=0.0,
            thin_wall=True,
        ),
    }
    model = _with_scoped_wall_check(
        _execute_model(tmp_path, plan, "selected-shell-with-wall-notch"),
        ["base-shell"],
    )
    assert [
        feature["operation"]
        for feature in plan["features"][-2:]  # type: ignore[index]
    ] == ["add", "subtract"]

    measured = KernelMeasurementRunner().run(model, "selected-shell-wall")

    assert measured["implementation_status"] == "implemented", measured
    assert measured["actual"]["minimum_mm"] == pytest.approx(1.0)
    assert measured["actual"]["minimum_mm"] < measured["expected"]["minimum_mm"]
    assert measured["actual"]["body_measurements"][0]["terminal_scope"] == (
        "complete_axis_aligned_z_prismatic_boundary_pairs"
    )


def test_kernel_runner_rejects_selected_shell_body_reset_by_new_operation(
    tmp_path: Path,
) -> None:
    shell_features = _shell_body_features("base", x_mm=0.0)[:2]
    plan: dict[str, object] = {
        "document_id": "selected-shell-reset-by-coincident-wall",
        "features": [
            *shell_features,
            {
                "id": "base-coincident-wall-replacement",
                "kind": "extrude",
                "operation": "new",
                "body_id": "base-body",
                "dependencies": ["base-shell"],
                "parameters": {
                    "origin_mm": [0.0, -13.75, 0.0],
                    "distance_mm": 15.0,
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 40.0,
                        "height_mm": 2.5,
                    },
                },
            },
        ],
    }
    model = _with_scoped_wall_check(
        _execute_model(tmp_path, plan, "selected-shell-reset-by-coincident-wall"),
        ["base-shell"],
    )

    measured = KernelMeasurementRunner().run(model, "selected-shell-wall")

    assert measured["implementation_status"] == "unimplemented"
    assert "lineage" in measured["message"]
    assert "operation='new'" in measured["message"]


def test_kernel_runner_rejects_empty_and_conflicting_feature_selectors(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "selected-shell-invalid-selector-aliases",
        "features": _shell_body_features("base", x_mm=0.0),
    }
    model = _execute_model(tmp_path, plan, "selected-shell-invalid-selector-aliases")
    invalid_parameters = (
        {"minimum_mm": 2.5, "feature_ids": []},
        {
            "minimum_mm": 2.5,
            "feature_ids": ["missing-shell"],
            "node_ids": ["base-shell"],
        },
    )

    for parameters in invalid_parameters:
        model["verification_checks"] = {
            "selected-shell-wall": {
                "kind": "wall_thickness",
                "expected": {"minimum_mm": 2.5},
                "parameters": parameters,
            }
        }
        with pytest.raises(VerificationContractError, match="feature selector"):
            KernelMeasurementRunner().run(model, "selected-shell-wall")


def test_selected_shell_prefix_replay_work_is_bounded_before_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prelude_count = verification_adapters._MAX_SELECTED_SHELL_PREFIX_FEATURE_WORK
    features = [
        {"id": f"prelude-{index}", "kind": "extrude"}
        for index in range(prelude_count)
    ]
    features.append(
        {
            "id": "selected-shell",
            "kind": "shell",
            "parameters": {"thickness_mm": 2.5},
        }
    )
    execution = SimpleNamespace(
        canonical_ir={"features": features},
        feature_results=[
            {"feature_id": feature["id"], "status": "success"}
            for feature in features
        ],
    )
    request = verification_adapters._MeasurementRequest(
        check_id="selected-shell-wall",
        kind="wall_thickness",
        expected={"minimum_mm": 2.5},
        parameters={"feature_ids": ["selected-shell"]},
    )
    replay_calls: list[object] = []

    def unexpected_replay(*args: object, **kwargs: object) -> object:
        replay_calls.append((args, kwargs))
        raise AssertionError("selected-shell prefix replay must be bounded first")

    monkeypatch.setattr(
        verification_adapters,
        "execute_feature_plan",
        unexpected_replay,
    )

    with pytest.raises(RuntimeError, match="prefix replay work bound"):
        verification_adapters._measure_selected_shell_wall_thickness(
            execution,
            request,
        )
    assert replay_calls == []


def test_selected_shell_terminal_body_binding_is_bounded_before_kernel_matching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body_count = verification_adapters._MAX_SELECTED_SHELL_TERMINAL_BODIES + 1
    features = [
        {
            "id": "selected-shell" if index == 0 else f"other-body-{index}",
            "kind": "shell" if index == 0 else "extrude",
            "parameters": {"thickness_mm": 2.5} if index == 0 else {},
        }
        for index in range(body_count)
    ]
    feature_modes = {
        feature["id"]: {
            "body_id": f"body-{index}",
            "effective": (
                "replace:inward:arc" if index == 0 else "new:solid.extrude"
            ),
        }
        for index, feature in enumerate(features)
    }
    execution = SimpleNamespace(
        canonical_ir={"features": features},
        feature_results=[
            {"feature_id": feature["id"], "status": "success"}
            for feature in features
        ],
        feature_modes=feature_modes,
    )
    request = verification_adapters._MeasurementRequest(
        check_id="selected-shell-wall",
        kind="wall_thickness",
        expected={"minimum_mm": 2.5},
        parameters={"feature_ids": ["selected-shell"]},
    )
    kernel_calls: list[object] = []

    def unexpected_kernel_work(*args: object, **kwargs: object) -> object:
        kernel_calls.append((args, kwargs))
        raise AssertionError("terminal-body binding must be bounded first")

    monkeypatch.setattr(
        verification_adapters,
        "execute_feature_plan",
        unexpected_kernel_work,
    )
    monkeypatch.setattr(
        verification_adapters,
        "_same_solid",
        unexpected_kernel_work,
    )

    with pytest.raises(RuntimeError, match="terminal-body binding bound"):
        verification_adapters._measure_selected_shell_wall_thickness(
            execution,
            request,
        )
    assert kernel_calls == []


def test_selected_shell_lineage_allows_downstream_replace_modifier() -> None:
    execution = SimpleNamespace(
        feature_results=[
            {"feature_id": "selected-shell", "status": "success"},
            {"feature_id": "edge-fillet", "status": "success"},
        ],
        feature_modes={
            "selected-shell": {
                "body_id": "base-body",
                "effective": "replace:inward:arc",
            },
            "edge-fillet": {
                "body_id": "base-body",
                "effective": "replace:fillet:4-edges",
            },
        },
    )

    verification_adapters._require_uninterrupted_shell_body_lineage(
        execution,
        feature_id="selected-shell",
        body_id="base-body",
    )


@pytest.mark.parametrize("feature_ids", [["missing-shell"], ["base-blank"]])
def test_kernel_runner_selected_shell_fails_closed_for_wrong_or_missing_ids(
    tmp_path: Path,
    feature_ids: list[str],
) -> None:
    plan: dict[str, object] = {
        "document_id": f"invalid-selected-shell-{feature_ids[0]}",
        "features": _shell_body_features("base", x_mm=0.0),
    }
    model = _with_scoped_wall_check(
        _execute_model(tmp_path, plan, f"invalid-selected-shell-{feature_ids[0]}"),
        feature_ids,
    )

    measured = KernelMeasurementRunner().run(model, "selected-shell-wall")

    assert measured["implementation_status"] == "unimplemented"
    assert "requested measurement features" in measured["message"]


def test_kernel_runner_covers_multiple_selected_terminal_shell_bodies(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "selected-base-and-lid-shells",
        "features": [
            *_shell_body_features("base", x_mm=-30.0),
            *_shell_body_features("lid", x_mm=30.0),
        ],
    }
    model = _with_scoped_wall_check(
        _execute_model(tmp_path, plan, "selected-base-and-lid-shells"),
        ["base-shell", "lid-shell"],
    )

    measured = KernelMeasurementRunner().run(model, "selected-shell-wall")

    assert measured["implementation_status"] == "implemented", measured
    assert measured["actual"]["minimum_mm"] == pytest.approx(2.5)
    assert measured["actual"]["feature_ids"] == ["base-shell", "lid-shell"]
    assert measured["actual"]["body_ids"] == ["base-body", "lid-body"]
    body_measurements = {
        item["feature_id"]: item
        for item in measured["actual"]["body_measurements"]
    }
    assert set(body_measurements) == {"base-shell", "lid-shell"}
    assert body_measurements["base-shell"]["body_id"] == "base-body"
    assert body_measurements["lid-shell"]["body_id"] == "lid-body"
    assert body_measurements["base-shell"]["minimum_mm"] == pytest.approx(2.5)
    assert body_measurements["lid-shell"]["minimum_mm"] == pytest.approx(2.5)


def test_kernel_runner_uses_exact_hex_panel_open_area_evidence(tmp_path: Path) -> None:
    plan: dict[str, object] = {
        "document_id": "verification-adapter-vent-panel",
        "features": [
            {
                "id": "vent-panel",
                "kind": "hex_panel",
                "operation": "new",
                "parameters": {
                    "center_mm": [0.0, 0.0, 0.0],
                    "width_mm": 60.0,
                    "height_mm": 40.0,
                    "thickness_mm": 2.0,
                    "hex_flat_mm": 6.0,
                    "web_mm": 1.0,
                    "border_mm": 2.0,
                    "minimum_open_area_ratio": 0.30,
                },
            }
        ],
    }
    model = _execute_model(tmp_path, plan, "vent-measurement")

    measured = KernelMeasurementRunner().run(model, "vent_open_area")

    assert measured["implementation_status"] == "implemented"
    assert measured["actual"]["ratio"] >= 0.30
    assert measured["actual"]["open_area_mm2"] > 0.0
    assert measured["actual"]["panel_area_mm2"] == pytest.approx(60.0 * 40.0)
    assert measured["method"] == "opencascade_surviving_aperture_common_volume"


def test_kernel_runner_measures_apertures_that_survive_the_final_boolean(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "filled-hex-panel",
        "features": [
            _plate_feature(width=60.0, height=40.0, thickness=2.0),
            {
                "id": "vent-panel",
                "kind": "hex_panel",
                "operation": "add",
                "parameters": {
                    "center_mm": [0.0, 0.0, 0.0],
                    "width_mm": 60.0,
                    "height_mm": 40.0,
                    "thickness_mm": 2.0,
                    "hex_flat_mm": 6.0,
                    "web_mm": 1.0,
                    "border_mm": 2.0,
                    "minimum_open_area_ratio": 0.30,
                },
            },
        ],
    }
    model = _execute_model(tmp_path, plan, "filled-hex-panel")

    measured = KernelMeasurementRunner().run(model, "vent_open_area")

    assert measured["implementation_status"] == "implemented"
    assert measured["actual"]["ratio"] == pytest.approx(0.0)
    assert measured["actual"]["open_area_mm2"] == pytest.approx(0.0)
    assert measured["method"] == "opencascade_surviving_aperture_common_volume"


def test_kernel_runner_unions_overlapping_hex_panel_evidence(tmp_path: Path) -> None:
    def panel(feature_id: str, operation: str) -> dict[str, object]:
        return {
            "id": feature_id,
            "kind": "hex_panel",
            "operation": operation,
            "parameters": {
                "center_mm": [0.0, 0.0, 0.0],
                "width_mm": 40.0,
                "height_mm": 30.0,
                "thickness_mm": 2.0,
                "hex_flat_mm": 6.0,
                "web_mm": 1.0,
                "border_mm": 2.0,
                "minimum_open_area_ratio": 0.20,
            },
        }

    plan: dict[str, object] = {
        "document_id": "overlapping-hex-panels",
        "features": [panel("panel-a", "new"), panel("panel-b", "add")],
    }
    model = _execute_model(tmp_path, plan, "overlapping-hex-panels")

    measured = KernelMeasurementRunner().run(model, "vent_open_area")

    assert measured["implementation_status"] == "implemented", measured
    assert measured["actual"]["panel_area_mm2"] == pytest.approx(1_200.0)
    assert 0.20 <= measured["actual"]["ratio"] <= 1.0


def _interference_plan(
    *,
    document_id: str,
    pcb_center_z: float,
) -> dict[str, object]:
    def box(
        feature_id: str,
        z: float,
        operation: str,
        body_id: str,
    ) -> dict[str, object]:
        return _with_body({
            "id": feature_id,
            "kind": "extrude",
            "operation": operation,
            "parameters": {
                "distance_mm": 2.0,
                "origin_mm": [0.0, 0.0, z],
                "profile": {
                    "type": "rectangle",
                    "width_mm": 95.0,
                    "height_mm": 66.0,
                },
            },
        }, body_id)

    return {
        "document_id": document_id,
        "features": [
            box("base-solid", 0.0, "new", "base-body"),
            box(
                "lid-solid",
                10.0,
                "new" if _BODY_KEYED_KERNEL else "add",
                "lid-body",
            ),
            {
                "id": "pcb-interference",
                "kind": "interference_check",
                "operation": "inspect",
                "parameters": {
                    "base_feature_ids": ["base-solid"],
                    "lid_feature_ids": ["lid-solid"],
                    "pcb": {
                        "id": "pcb-stand-in",
                        "center_mm": [0.0, 0.0, pcb_center_z],
                        "size_mm": [85.0, 56.0, 1.6],
                    },
                },
            },
        ],
    }


def test_kernel_runner_proves_clear_and_colliding_brep_interference(
    tmp_path: Path,
) -> None:
    clear_model = _execute_model(
        tmp_path,
        _interference_plan(document_id="interference-clear", pcb_center_z=6.0),
        "interference-clear",
    )
    collision_model = _execute_model(
        tmp_path,
        _interference_plan(document_id="interference-collision", pcb_center_z=1.0),
        "interference-collision",
    )
    runner = KernelMeasurementRunner()

    clear = runner.run(clear_model, "interference_check")
    collision = runner.run(collision_model, "interference_check")

    for result in (clear, collision):
        assert result["implementation_status"] == "implemented"
        assert result["tool_id"] == "interference_check"
        assert result["method"] == "solid_solid_brep_common_volume"
        assert result["actual"]["pcb_size_mm"] == [85.0, 56.0, 1.6]
    clear_pairs = {pair["pair_id"]: pair for pair in clear["actual"]["pairs"]}
    assert clear_pairs["base-pcb"]["common_volume_mm3"] == pytest.approx(0.0)
    assert clear_pairs["lid-pcb"]["common_volume_mm3"] == pytest.approx(0.0)

    collision_pairs = {
        pair["pair_id"]: pair for pair in collision["actual"]["pairs"]
    }
    assert collision_pairs["base-pcb"]["common_volume_mm3"] == pytest.approx(
        85.0 * 56.0 * 1.6
    )
    assert collision_pairs["base-pcb"]["collision_location_mm"] == pytest.approx(
        [0.0, 0.0, 1.0]
    )
    assert collision_pairs["lid-pcb"]["common_volume_mm3"] == pytest.approx(0.0)


def test_kernel_runner_aggregates_exact_multi_feature_interference(
    tmp_path: Path,
) -> None:
    def box(
        feature_id: str,
        x: float,
        z: float,
        operation: str,
        body_id: str,
    ) -> dict[str, object]:
        return _with_body({
            "id": feature_id,
            "kind": "extrude",
            "operation": operation,
            "parameters": {
                "origin_mm": [x, 0.0, z],
                "distance_mm": 2.0,
                "profile": {
                    "type": "rectangle",
                    "width_mm": 10.0,
                    "height_mm": 10.0,
                },
            },
        }, body_id)

    plan: dict[str, object] = {
        "document_id": "multi-feature-interference",
        "features": [
            box("base-a", -6.0, 0.0, "new", "base-body"),
            box("base-b", 6.0, 0.0, "add", "base-body"),
            box(
                "lid",
                0.0,
                10.0,
                "new" if _BODY_KEYED_KERNEL else "add",
                "lid-body",
            ),
            {
                "id": "multi-check",
                "kind": "interference_check",
                "operation": "inspect",
                "parameters": {
                    "base_feature_ids": ["base-a", "base-b"],
                    "lid_feature_ids": ["lid"],
                    "pcb": {
                        "id": "pcb",
                        "center_mm": [-1.0, 0.0, 1.0],
                        "size_mm": [18.0, 10.0, 1.0],
                    },
                },
            },
        ],
    }
    model = _execute_model(tmp_path, plan, "multi-interference")
    model["verification_checks"] = {
        "multi-interference": {
            "kind": "interference_check",
            "parameters": {"node_id": "multi-check"},
            "expected": {},
        }
    }

    measured = KernelMeasurementRunner().run(model, "multi-interference")

    assert measured["implementation_status"] == "implemented"
    assert measured["method"] == "solid_solid_brep_common_volume"
    assert measured["actual"]["pcb_size_mm"] == [18.0, 10.0, 1.0]
    pairs = {item["pair_id"]: item for item in measured["actual"]["pairs"]}
    assert pairs["base-pcb"]["common_volume_mm3"] == pytest.approx(160.0)
    assert pairs["base-pcb"]["collision_location_mm"] == pytest.approx(
        [-1.125, 0.0, 1.0]
    )
    assert pairs["lid-pcb"]["common_volume_mm3"] == pytest.approx(0.0)


def test_kernel_runner_unions_overlapping_final_component_solids(
    tmp_path: Path,
) -> None:
    def box(
        feature_id: str,
        z: float,
        operation: str,
        body_id: str,
    ) -> dict[str, object]:
        return _with_body({
            "id": feature_id,
            "kind": "extrude",
            "operation": operation,
            "parameters": {
                "origin_mm": [0.0, 0.0, z],
                "distance_mm": 2.0,
                "profile": {
                    "type": "rectangle",
                    "width_mm": 10.0,
                    "height_mm": 10.0,
                },
            },
        }, body_id)

    plan: dict[str, object] = {
        "document_id": "overlapping-interference-features",
        "features": [
            box("base-a", 0.0, "new", "base-body"),
            box("base-b", 0.0, "add", "base-body"),
            box(
                "lid",
                10.0,
                "new" if _BODY_KEYED_KERNEL else "add",
                "lid-body",
            ),
            {
                "id": "overlap-check",
                "kind": "interference_check",
                "operation": "inspect",
                "parameters": {
                    "base_feature_ids": ["base-a", "base-b"],
                    "lid_feature_ids": ["lid"],
                    "pcb": {
                        "id": "pcb",
                        "center_mm": [0.0, 0.0, 1.0],
                        "size_mm": [10.0, 10.0, 2.0],
                    },
                },
            },
        ],
    }
    model = _execute_model(tmp_path, plan, "overlapping-interference")

    measured = KernelMeasurementRunner().run(model, "interference_check")

    assert measured["implementation_status"] == "implemented", measured
    pairs = {item["pair_id"]: item for item in measured["actual"]["pairs"]}
    assert pairs["base-pcb"]["common_volume_mm3"] == pytest.approx(200.0)
    assert pairs["base-pcb"]["collision_location_mm"] == pytest.approx(
        [0.0, 0.0, 1.0]
    )


def test_kernel_runner_measures_interference_against_subtracted_final_solid(
    tmp_path: Path,
) -> None:
    plan: dict[str, object] = {
        "document_id": "final-solid-interference",
        "features": [
            _with_body({
                "id": "base-solid",
                "kind": "extrude",
                "operation": "new",
                "parameters": {
                    "origin_mm": [0.0, 0.0, 0.0],
                    "distance_mm": 2.0,
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 10.0,
                        "height_mm": 10.0,
                    },
                },
            }, "base-body"),
            _with_body({
                "id": "base-opening",
                "kind": "port_cutout",
                "operation": "subtract",
                "parameters": {
                    "center_mm": [0.0, 0.0, 1.0],
                    "width_mm": 6.0,
                    "height_mm": 6.0,
                    "depth_mm": 4.0,
                    "axis": "+z",
                    "corner_radius_mm": 0.0,
                },
            }, "base-body"),
            _with_body({
                "id": "lid-solid",
                "kind": "extrude",
                "operation": "new" if _BODY_KEYED_KERNEL else "add",
                "parameters": {
                    "origin_mm": [0.0, 0.0, 10.0],
                    "distance_mm": 2.0,
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 10.0,
                        "height_mm": 10.0,
                    },
                },
            }, "lid-body"),
            {
                "id": "final-check",
                "kind": "interference_check",
                "operation": "inspect",
                "parameters": {
                    "base_feature_ids": ["base-solid"],
                    "lid_feature_ids": ["lid-solid"],
                    "pcb": {
                        "id": "pcb-in-opening",
                        "center_mm": [0.0, 0.0, 1.0],
                        "size_mm": [4.0, 4.0, 1.0],
                    },
                },
            },
        ],
    }
    model = _execute_model(tmp_path, plan, "final-solid-interference")

    measured = KernelMeasurementRunner().run(model, "interference_check")

    assert measured["implementation_status"] == "implemented", measured
    pairs = {item["pair_id"]: item for item in measured["actual"]["pairs"]}
    assert pairs["base-pcb"]["common_volume_mm3"] == pytest.approx(0.0)
    assert pairs["lid-pcb"]["common_volume_mm3"] == pytest.approx(0.0)


def test_kernel_runner_fails_closed_for_unowned_final_interference_solid(
    tmp_path: Path,
) -> None:
    plan = _interference_plan(
        document_id="unowned-final-interference",
        pcb_center_z=6.0,
    )
    features = plan["features"]
    assert isinstance(features, list)
    features.insert(
        -1,
        _with_body({
            "id": "unowned-collider",
            "kind": "extrude",
            "operation": "new" if _BODY_KEYED_KERNEL else "add",
            "parameters": {
                "origin_mm": [0.0, 0.0, 5.5],
                "distance_mm": 1.0,
                "profile": {
                    "type": "rectangle",
                    "width_mm": 10.0,
                    "height_mm": 10.0,
                },
            },
        }, "unowned-body"),
    )
    model = _execute_model(tmp_path, plan, "unowned-final-interference")

    measured = KernelMeasurementRunner().run(model, "interference_check")

    assert measured["implementation_status"] == "unimplemented"
    assert "cover" in measured["message"]


class _FakeVisionModel:
    def __init__(self, model_id: str) -> None:
        self.model_id = model_id
        self.calls: list[tuple[str, list[tuple[str, str, bytes]], int]] = []

    def complete_multimodal(self, prompt, images, max_tokens):
        self.calls.append((prompt, images, max_tokens))
        return (
            json.dumps(
                {
                    "feature_inspections": [
                        {
                            "feature_id": "mounting-hole",
                            "status": "pass",
                            "note": "The opening is visible in the supplied views.",
                        }
                    ]
                }
            ),
            123,
            17,
        )


# RETIRED 2026-08-05, with the explicit-key vision path.
#
# Three tests lived here and all asserted the same removed contract:
# `..._wires_configured_fake_multimodal_model` patched `ZAIModel` and asserted the injected
# model, `..._resolves_zai_key_from_environment` asserted a key was read and passed to that
# client, and `..._rejects_invalid_explicit_keys` asserted the factory validated a key it no
# longer accepts.
#
# `build_vision_inspector` now takes no credential and hands the inspector a `Router`. An
# injected model is called DIRECTLY and never reaches the Router, which is exactly why that
# lane spent outside `LATTICE_MAX_RUN_COST_USD` and left no invocation receipt -- $0.6043
# across three measured runs. `AGENTS.md` requires keys from env vars only, and `Router`
# cannot carry a caller-supplied one, so the path was retired rather than worked around.
#
# The replacement contract is covered by
# `test_vision_takes_its_key_from_the_environment.py`: no credential parameter, a
# Router-backed inspector, no injected model, and the model id still resolved through the
# provider seam.


@pytest.mark.parametrize(
    ("variable", "value", "message"),
    [
        # The two ZAI_API_KEY rows went with the explicit-key path. The model-ID validation
        # is unchanged and still enforced.
        ("LATTICE_VISION_MODEL", " padded-model ", "model ID"),
        ("LATTICE_VISION_MODEL", "vision-\N{SNOWMAN}", "model ID"),
        ("LATTICE_VISION_MODEL", "", "model ID"),
    ],
)
def test_build_vision_inspector_rejects_invalid_environment_configuration(
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    message: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValueError, match=message):
        build_vision_inspector()
