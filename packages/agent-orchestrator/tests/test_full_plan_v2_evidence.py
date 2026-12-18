from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cad_ir import BuildPlan
from design_state import EngineeringStatus, EngineeringValidation, MeasuredEvidence
from engineering_workspaces.artifacts import ContentAddressedArtifactStore

from agent_orchestrator import cad_verification as _cad_verification
from agent_orchestrator.cad_verification import (
    CANONICAL_VIEW_IDS,
    FeatureInspection,
    ModelUsage,
    VisionInspection,
)
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.full_plan import (
    FullPlanExecutor,
    full_plan_structural_verification_checks,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from agent_orchestrator.verification_adapters import KernelMeasurementRunner


BRIEF = "Create a 40 x 30 x 5 mm adapter plate with four 4 mm through-holes."
PNG = b"\x89PNG\r\n\x1a\nfull-plan-v2-evidence"
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def _adapter_plate_plan() -> BuildPlan:
    return BuildPlan.model_validate(
        {
            "id": "adapter-plate-v2-evidence",
            "object_type": "plate",
            "request_sha256": hashlib.sha256(BRIEF.encode()).hexdigest(),
            "nodes": [
                {
                    "id": "plate-body-node",
                    "kind": "solid.extrude",
                    "operation": "new",
                    "body_id": "plate",
                    "parameters": {
                        "profile": {
                            "type": "rectangle",
                            "width_mm": 40.0,
                            "height_mm": 30.0,
                        },
                        "distance_mm": 5.0,
                    },
                    "provenance": {
                        "source": "adapter-plate-v2-evidence-fixture",
                        "requirement_ids": ["plate-body"],
                    },
                },
                {
                    "id": "plate-hole-nodes",
                    "kind": "solid.hole",
                    "operation": "subtract",
                    "body_id": "plate",
                    "parameters": {
                        "diameter_mm": 4.0,
                        "hole_type": "clearance",
                        "centers_mm": [
                            [-15.0, -10.0],
                            [15.0, -10.0],
                            [-15.0, 10.0],
                            [15.0, 10.0],
                        ],
                        "axis": [0.0, 0.0, -1.0],
                        "termination": "through",
                    },
                    "dependencies": ["plate-body-node"],
                    "provenance": {
                        "source": "adapter-plate-v2-evidence-fixture",
                        "requirement_ids": ["plate-openings"],
                    },
                },
            ],
            "requested_features": [
                {
                    "id": "plate-body",
                    "description": "40 x 30 x 5 mm adapter plate body",
                    "acceptable_kinds": ["solid.extrude"],
                    "minimum_count": 1,
                },
                {
                    "id": "plate-openings",
                    "description": "four 4 mm through-holes",
                    "acceptable_kinds": ["solid.hole"],
                    "minimum_count": 4,
                },
            ],
            "checklist": [
                {
                    "id": "plate-body",
                    "description": "adapter plate body",
                    "requested": True,
                    "status": "present",
                    "node_ids": ["plate-body-node"],
                },
                {
                    "id": "plate-openings",
                    "description": "four through-holes",
                    "requested": True,
                    "status": "present",
                    "node_ids": ["plate-hole-nodes"],
                },
            ],
            "unmet_requirements": [],
            "referenced_objects": [],
            "metadata": {},
        }
    )


class _Authorer:
    def __init__(self) -> None:
        self.plan = _adapter_plate_plan()
        self.router = SimpleNamespace(
            ledger=SimpleNamespace(calls=[]),
            models={"authoring": SimpleNamespace(model_id="gpt-oss-120b")},
        )

    def author(self, _request: str, **_kwargs: Any) -> BuildPlan:
        self.router.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 100,
                "out": 25,
                "usd": 0.0,
            }
        )
        return self.plan


class _Capture:
    def capture(self, model: object, view_id: str) -> bytes:
        assert isinstance(model, dict)
        assert Path(model["step_path"]).is_file()
        assert Path(model["stl_path"]).is_file()
        assert view_id in CANONICAL_VIEW_IDS
        return PNG + view_id.encode()


class _Inspector:
    def inspect(self, _brief: str, required_feature_ids, _views) -> VisionInspection:
        return VisionInspection(
            features=tuple(
                FeatureInspection(
                    feature_id=feature_id,
                    status="pass",
                    note="fixture confirms the authored feature",
                )
                for feature_id in required_feature_ids
            ),
            usage=ModelUsage(
                provider="z.ai",
                model_id="glm-5v-turbo",
                purpose="vision_inspection",
                input_tokens=40,
                output_tokens=10,
                input_usd_per_mtok=1.2,
                output_usd_per_mtok=4.1,
            ),
        )


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("full-plan execution must not use the legacy runtime")


class _Router:
    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("full-plan authoring must not use legacy capability planning")


def _registry() -> CapabilityRegistry:
    return CapabilityRegistry(
        [
            ProviderDescriptor(
                protocol_version=1,
                provider_id="provider.fixture",
                tool_id="fixture.read",
                version="1.0.0",
                description="Registry fingerprint fixture.",
                input_schema=SCHEMA,
                output_schema=SCHEMA,
                category="inspection",
                risk_class="low",
                required_containment="none",
                required_capabilities=(),
                produced_artifact_types=(),
                required_evidence=(),
                timeout_seconds=1,
                cancellation_behavior="cooperative",
            )
        ]
    )


class _NonconformingIntegrityMeasurements(KernelMeasurementRunner):
    def run(self, model: object, check_id: str) -> dict[str, Any]:
        if check_id == "artifact_integrity":
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "check_kind": check_id,
                "actual": {
                    "is_valid": False,
                    "solid_count": 1,
                    "volume_mm3": 6_000.0,
                    "watertight": False,
                },
                "method": "opencascade_brep_solid_integrity",
            }
        return dict(super().run(model, check_id))


def test_adapter_plate_native_route_persists_real_v2_requirement_evidence(
    tmp_path: Path,
) -> None:
    artifact_store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=artifact_store,
        build_plan_authorer=_Authorer(),
        build_plan_executor=FullPlanExecutor(
            tmp_path / "full-plan",
            artifact_store=artifact_store,
        ),
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=KernelMeasurementRunner(),
        verification_max_iterations=1,
        max_repair_attempts=0,
    )

    outcome = coordinator.start_turn(
        BRIEF,
        settings={"mode": "autopilot", "max_repair_attempts": 0},
    )

    assert outcome.status == "completed", outcome.message
    report = outcome.verification_report
    assert report is not None
    assert report["contract_version"] == "lattice.cad-verification/2"
    assert report["status"] == "pass"
    assert report["required_check_ids"] == ["overall_envelope", "hole_diameter"]
    assert "artifact_integrity" not in report["required_check_ids"]

    checks = {item["check_id"]: item for item in report["measured_checks"]}
    assert set(checks) == {
        "artifact_integrity",
        "overall_envelope",
        "hole_diameter",
    }
    assert checks["artifact_integrity"]["status"] == "pass"
    assert checks["artifact_integrity"]["actual"]["is_valid"] is True
    assert checks["artifact_integrity"]["actual"]["watertight"] is True
    assert checks["artifact_integrity"]["actual"]["solid_count"] >= 1
    assert checks["artifact_integrity"]["method"] == (
        "opencascade_brep_solid_integrity"
    )
    assert checks["overall_envelope"]["status"] == "pass"
    assert checks["overall_envelope"]["expected"]["size_mm"] == [40.0, 30.0, 5.0]
    assert [
        checks["overall_envelope"]["actual"][f"{axis}_mm"]
        for axis in "xyz"
    ] == [40.0, 30.0, 5.0]
    assert checks["hole_diameter"]["status"] == "pass"
    assert checks["hole_diameter"]["expected"]["minimum_count"] == 4
    assert checks["hole_diameter"]["expected"]["diameter_mm"] == 4.0
    assert checks["hole_diameter"]["actual"]["count"] == 4
    assert checks["hole_diameter"]["actual"]["diameters_mm"] == [4.0] * 4

    parsed = _cad_verification.truthful_completion_report(report)
    omitted_integrity = replace(
        parsed,
        measured_checks=tuple(
            item
            for item in parsed.measured_checks
            if item.check_id != "artifact_integrity"
        ),
    )
    completed_structural = coordinator._complete_full_plan_structural_report(
        omitted_integrity
    )
    completed_checks = {
        item.check_id: item for item in completed_structural.measured_checks
    }
    assert completed_structural.required_check_ids == (
        "overall_envelope",
        "hole_diameter",
    )
    assert completed_checks["artifact_integrity"].status == "not_run"
    assert completed_structural.success is False
    assert "check:artifact_integrity:not_run" in (
        completed_structural.missing_or_failed
    )
    assert (
        _cad_verification.truthful_completion_report(
            completed_structural.to_dict()
        ).success
        is False
    )

    assert len(outcome.evidence_ids) == 2
    assert len(outcome.validation_ids) == 2
    evidence = [coordinator.store.load(item) for item in outcome.evidence_ids]
    validations = [coordinator.store.load(item) for item in outcome.validation_ids]
    assert all(isinstance(item, MeasuredEvidence) for item in evidence)
    assert {item.quantity for item in evidence} == {
        "overall_envelope",
        "hole_diameter",
    }
    assert all(item.reference.kind == "artifact_measurement" for item in evidence)
    assert all(item.reference.artifact_id == item.target for item in evidence)
    assert all(item.reference.sha256 for item in evidence)
    evidence_by_quantity = {item.quantity: item for item in evidence}
    assert evidence_by_quantity["overall_envelope"].value["actual"] == {
        "x_mm": 40.0,
        "y_mm": 30.0,
        "z_mm": 5.0,
        "bounds_mm": {
            "min": [-20.0, -15.0, 0.0],
            "max": [20.0, 15.0, 5.0],
        },
    }
    assert evidence_by_quantity["hole_diameter"].value["actual"]["count"] == 4
    assert evidence_by_quantity["hole_diameter"].value["actual"][
        "diameters_mm"
    ] == [4.0] * 4
    assert all(isinstance(item, EngineeringValidation) for item in validations)
    assert {item.check_id for item in validations} == {
        "overall_envelope",
        "hole_diameter",
    }
    assert all(item.status == EngineeringStatus.PASS for item in validations)
    assert all(len(item.evidence) == 1 for item in validations)

    brief_requirement_ids = set(report["required_check_ids"]) - {"artifact_integrity"}
    mapped_brief_ids = {
        item["check_id"]
        for item in report["measured_checks"]
        if item["check_id"] in brief_requirement_ids and item["actual"]
    }
    assert brief_requirement_ids == {"overall_envelope", "hole_diameter"}
    assert brief_requirement_ids <= mapped_brief_ids


def test_native_route_rejects_nonconforming_artifact_integrity(tmp_path: Path) -> None:
    artifact_store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=artifact_store,
        build_plan_authorer=_Authorer(),
        build_plan_executor=FullPlanExecutor(
            tmp_path / "full-plan",
            artifact_store=artifact_store,
        ),
        verification_capture=_Capture(),
        verification_inspector=_Inspector(),
        verification_measurements=_NonconformingIntegrityMeasurements(),
        verification_max_iterations=1,
        max_repair_attempts=0,
    )

    outcome = coordinator.start_turn(
        BRIEF,
        settings={"mode": "autopilot", "max_repair_attempts": 0},
    )

    assert outcome.status == "failed"
    report = outcome.verification_report
    assert report is not None
    assert report["status"] == "fail"
    assert report["required_check_ids"] == ["overall_envelope", "hole_diameter"]
    checks = {item["check_id"]: item for item in report["measured_checks"]}
    assert checks["overall_envelope"]["status"] == "pass"
    assert checks["hole_diameter"]["status"] == "pass"
    assert checks["artifact_integrity"]["status"] == "fail"
    assert checks["artifact_integrity"]["actual"]["is_valid"] is False
    assert checks["artifact_integrity"]["actual"]["watertight"] is False
    assert "check:artifact_integrity:fail" in report["missing_or_failed"]


def test_corrupt_step_artifact_fails_structural_integrity_gate(tmp_path: Path) -> None:
    artifact_store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    plan = _adapter_plate_plan()
    execution = FullPlanExecutor(
        tmp_path / "full-plan",
        artifact_store=artifact_store,
    ).execute(plan, generation="fixture-generation", execution_id="fixture-execution")
    artifacts = {item["kind"]: item for item in execution["artifacts"]}
    resolved_stl = artifact_store.resolve(
        artifacts["stl"]["id"],
        expected_sha256=artifacts["stl"]["sha256"],
        generation=artifacts["stl"]["generation"],
    )
    corrupt_step = tmp_path / "corrupt.step"
    corrupt_step.write_bytes(b"not a STEP artifact")
    structural_descriptor = full_plan_structural_verification_checks()[0]
    model = {
        "step_path": str(corrupt_step),
        "stl_path": str(resolved_stl.path),
        "build_plan": plan.to_dict(),
        "verification_checks": [structural_descriptor],
    }

    raw = KernelMeasurementRunner().run(model, "artifact_integrity")
    requirement = _cad_verification.CheckRequirement(
        check_id="artifact_integrity",
        expected=structural_descriptor["expected"],
        kind="artifact_integrity",
    )
    integrity = _cad_verification._evaluate_check(requirement, raw)

    assert raw["implementation_status"] == "unimplemented"
    assert "does not match" in raw["message"]
    assert integrity.status == "not_run"
    report = _cad_verification.VerificationReport(
        iteration=1,
        max_iterations=1,
        required_feature_ids=("complete_artifact",),
        required_check_ids=("overall_envelope",),
        rendered_views=tuple(
            _cad_verification.RenderedView(
                view_id=view_id,
                media_type="image/png",
                sha256="a" * 64,
                byte_count=1,
            )
            for view_id in CANONICAL_VIEW_IDS
        ),
        feature_inspections=(
            _cad_verification.FeatureInspection(
                feature_id="complete_artifact",
                status="pass",
                note="fixture inspected the complete artifact",
            ),
        ),
        measured_checks=(
            _cad_verification.MeasuredCheck(
                check_id="overall_envelope",
                tool_id="overall_envelope",
                status="pass",
                expected={"size_mm": [40.0, 30.0, 5.0]},
                actual={"x_mm": 40.0, "y_mm": 30.0, "z_mm": 5.0},
                method="opencascade_bounding_box",
            ),
            integrity,
        ),
        model_usage=(
            _cad_verification.ModelUsage(
                provider="fixture",
                model_id="fixture-vision",
                purpose="vision_inspection",
                input_tokens=1,
                output_tokens=1,
                input_usd_per_mtok=1.0,
                output_usd_per_mtok=1.0,
            ),
        ),
    )

    assert report.required_check_ids == ("overall_envelope",)
    assert report.success is False
    assert "check:artifact_integrity:not_run" in report.missing_or_failed
    reparsed = _cad_verification.truthful_completion_report(report.to_dict())
    assert reparsed.success is False
