from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any

import pytest

from cad_ir import BuildPlan
from model_router.clients.cerebras_client import CerebrasRateLimitError

from agent_orchestrator.cad_verification import (
    CANONICAL_VIEW_IDS,
    CheckRequirement,
    FeatureInspection,
    ModelUsage,
    VisionInspection,
    truthful_completion_report,
)
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.full_plan import FullPlanExecutor
from agent_orchestrator.production import build_production_tool_stack
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor


REQUEST = "Build a 20 x 10 x 5 mm bracket with the stated overall envelope."
PNG = b"\x89PNG\r\n\x1a\nverification-fixture"
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def _build_plan() -> BuildPlan:
    return BuildPlan.model_validate(
        {
            "id": "fixture-bracket-plan",
            "object_type": "bracket",
            "request_sha256": hashlib.sha256(REQUEST.encode()).hexdigest(),
            "nodes": [
                {
                    "id": "bracket-body-node",
                    "kind": "solid.extrude",
                    "operation": "new",
                    "parameters": {
                        "profile": {
                            "type": "rectangle",
                            "width_mm": 20,
                            "height_mm": 10,
                        },
                        "distance": 5,
                    },
                    "provenance": {
                        "source": "coordinator-verification-fixture",
                        "requirement_ids": ["bracket-body"],
                    },
                }
            ],
            "requested_features": [
                {
                    "id": "bracket-body",
                    "description": "one 20 x 10 x 5 mm bracket body",
                    "acceptable_kinds": ["solid.extrude"],
                    "minimum_count": 1,
                }
            ],
            "checklist": [
                {
                    "id": "bracket-body",
                    "description": "one 20 x 10 x 5 mm bracket body",
                    "requested": True,
                    "status": "present",
                    "node_ids": ["bracket-body-node"],
                }
            ],
            "unmet_requirements": [],
            "referenced_objects": [],
            "metadata": {},
        }
    )


class _Authorer:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.emit_usage = True
        self.fail_calls: set[int] = set()
        self.suppress_usage_calls: set[int] = set()
        self.on_author = None
        self.plan = _build_plan()
        self.router = SimpleNamespace(
            ledger=SimpleNamespace(calls=[]),
            models={
                "authoring": SimpleNamespace(model_id="gpt-oss-120b"),
            },
        )

    def author(self, request: str, **kwargs: Any) -> BuildPlan:
        self.calls.append({"request": request, **kwargs})
        call_number = len(self.calls)
        if self.emit_usage and call_number not in self.suppress_usage_calls:
            self.router.ledger.calls.append(
                {
                    "task": "cad_authoring",
                    "tier": "mid",
                    "in": 100 * call_number,
                    "out": 25 * call_number,
                    "usd": 0.0,
                }
            )
        if self.on_author is not None:
            self.on_author()
        if call_number in self.fail_calls:
            raise ValueError("fixture plan decoding failed after provider completion")
        return self.plan


class _DistinctReauthor(_Authorer):
    def author(self, request: str, **kwargs: Any) -> BuildPlan:
        plan = super().author(request, **kwargs)
        if len(self.calls) == 1:
            return plan
        payload = plan.to_dict()
        payload["nodes"][0]["parameters"]["distance"] = 6
        return BuildPlan.model_validate(payload)


class _BlockingAuthorer(_Authorer):
    def __init__(self) -> None:
        super().__init__()
        self.first_entered = Event()
        self.second_entered = Event()
        self.release_first = Event()

    def author(self, request: str, **kwargs: Any) -> BuildPlan:
        self.calls.append({"request": request, **kwargs})
        call_number = len(self.calls)
        self.router.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 100 * call_number,
                "out": 25 * call_number,
                "usd": 0.0,
            }
        )
        if call_number == 1:
            self.first_entered.set()
            if not self.release_first.wait(2):
                raise AssertionError("fixture authoring call was not released")
        else:
            self.second_entered.set()
        return self.plan


class _ExactUsageRouter:
    def __init__(self) -> None:
        self.ledger = SimpleNamespace(calls=[])
        self.models = {
            "authoring": SimpleNamespace(model_id="gpt-oss-120b"),
        }
        self.on_call = None

    def call(self, task: str, prompt: str, *, attempt: int, max_tokens: int) -> str:
        text, _input_tokens, _output_tokens = self.call_with_usage(
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
        )
        return text

    def call_with_usage(
        self,
        task: str,
        _prompt: str,
        *,
        attempt: int,
        max_tokens: int,
    ) -> tuple[str, int, int]:
        del max_tokens
        input_tokens = 100 * (attempt + 1)
        output_tokens = 25 * (attempt + 1)
        self.ledger.calls.append(
            {
                "task": task,
                "tier": "mid",
                "in": input_tokens,
                "out": output_tokens,
                "usd": 0.0,
            }
        )
        if self.on_call is not None:
            self.on_call()
        return "fixture output", input_tokens, output_tokens


class _ExactUsageAuthorer(_Authorer):
    def __init__(self) -> None:
        super().__init__()
        self.router = _ExactUsageRouter()

    def author(self, request: str, **kwargs: Any) -> BuildPlan:
        self.calls.append({"request": request, **kwargs})
        self.router.call(
            "cad_authoring",
            request,
            attempt=kwargs["attempt"],
            max_tokens=kwargs["max_tokens"],
        )
        if len(self.calls) in self.fail_calls:
            raise ValueError("fixture plan decoding failed after provider completion")
        return self.plan


@dataclass(frozen=True)
class _StoredArtifact:
    path: Path
    sha256: str
    generation: str


class _ArtifactReader:
    def __init__(self) -> None:
        self.records: dict[str, _StoredArtifact] = {}

    def resolve(
        self,
        artifact_id: str,
        *,
        expected_sha256: str,
        generation: str,
    ) -> SimpleNamespace:
        record = self.records[artifact_id]
        assert record.sha256 == expected_sha256
        assert record.generation == generation
        return SimpleNamespace(path=record.path)

    def read_bytes(self, _ref: object) -> bytes:
        raise AssertionError("verification wiring resolves paths without public reads")


class _Executor:
    def __init__(self, root: Path, reader: _ArtifactReader) -> None:
        self.root = root
        self.root.mkdir(parents=True)
        self.reader = reader
        self.calls: list[BuildPlan] = []
        self.fail_calls: set[int] = set()

    def execute(
        self,
        plan: BuildPlan,
        *,
        generation: str,
        execution_id: str,
        cancelled: object,
    ) -> dict[str, Any]:
        assert not cancelled.is_set()
        self.calls.append(plan)
        call_number = len(self.calls)
        if call_number in self.fail_calls:
            raise RuntimeError("fixture kernel execution failed")
        artifacts = []
        for kind, suffix in (("step", ".step"), ("stl", ".stl")):
            content = f"{kind}-fixture-generation-{call_number}".encode()
            path = self.root / f"result-{call_number}{suffix}"
            path.write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            artifact_id = f"fixture-{kind}-{call_number}"
            self.reader.records[artifact_id] = _StoredArtifact(
                path=path,
                sha256=digest,
                generation=generation,
            )
            artifacts.append(
                {
                    "id": artifact_id,
                    "kind": kind,
                    "media_type": f"model/{kind}",
                    "sha256": digest,
                    "size_bytes": len(content),
                    "generation": generation,
                }
            )
        return {
            "output": {
                "status": "success",
                "tool_id": "cad.build_plan",
                "execution_provenance": {
                    "schema_version": 1,
                    "logical_generation": generation,
                    "workspace_generation": None,
                    "execution_id": execution_id,
                    "build_plan_sha256": plan.content_sha256(),
                },
            },
            "artifacts": artifacts,
            "events": [],
        }


class _CrashOnceExecutor(_Executor):
    def execute(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if not self.calls:
            self.calls.append(args[0])
            raise KeyboardInterrupt("fixture process loss after plan commit")
        return super().execute(*args, **kwargs)


class _CrashBeforeFailureFinalizationCoordinator(AssistantCoordinator):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.crash_before_failure_finalization = True

    def _finalize(self, turn_id: str, status: str, reason: str):
        if self.crash_before_failure_finalization and status == "failed":
            self.crash_before_failure_finalization = False
            raise KeyboardInterrupt("fixture process loss before failure finalization")
        return super()._finalize(turn_id, status, reason)


class _Capture:
    def __init__(self) -> None:
        self.models: list[dict[str, Any]] = []
        self.views: list[str] = []

    def capture(self, model: object, view_id: str) -> bytes:
        assert isinstance(model, dict)
        # Still an EXACT set: what reaches the vision capture is a bounded payload,
        # and that boundary is worth asserting. `declared_output_structure` is a
        # deliberate member -- the coordinator computes it with
        # `declared_output_structure_for_build_plan` so the capture can be checked
        # against the solid count the plan declared. Asserting only its presence would
        # let an empty one through, so its contents are checked too.
        assert set(model) == {
            "stl_path",
            "step_path",
            "build_plan",
            "declared_output_structure",
        }
        assert model["declared_output_structure"]["expected_solid_count"] >= 1
        assert Path(model["stl_path"]).is_file()
        assert Path(model["step_path"]).is_file()
        assert model["build_plan"]["id"] == "fixture-bracket-plan"
        assert view_id in CANONICAL_VIEW_IDS
        self.models.append(model)
        self.views.append(view_id)
        return PNG + view_id.encode()


class _Inspector:
    def __init__(self, passes: list[bool]) -> None:
        self.passes = list(passes)
        self.calls = 0

    def inspect(self, _brief: str, required_feature_ids, views) -> VisionInspection:
        assert [item.view_id for item in views] == list(CANONICAL_VIEW_IDS)
        passed = self.passes[min(self.calls, len(self.passes) - 1)]
        self.calls += 1
        return VisionInspection(
            features=tuple(
                FeatureInspection(
                    feature_id=feature_id,
                    status="pass" if passed else "fail",
                    note="fixture inspection",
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


class _Measurements:
    def __init__(self, on_first_run=None) -> None:
        self.on_first_run = on_first_run
        self.calls = 0

    def run(self, _model: object, check_id: str) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1 and self.on_first_run is not None:
            self.on_first_run()
        actual_by_id = {
            "boss_spacing": {"x_mm": 58.0, "y_mm": 49.0},
            "m3_hole_spacing": {"diameter_mm": 3.0, "spacing_mm": 32.0},
            "vent_open_area": {"ratio": 0.34},
            "wall_thickness": {"minimum_mm": 2.5},
            "interference_check": {
                "pcb_size_mm": [85.0, 56.0, 1.6],
                "pairs": [
                    {"pair_id": "base-pcb", "common_volume_mm3": 0.0},
                    {"pair_id": "lid-pcb", "common_volume_mm3": 0.0},
                ],
            },
            "overall_envelope": {
                "dimensions_mm": [20.0, 10.0, 5.0],
                "length_mm": 20.0,
                "width_mm": 10.0,
                "height_mm": 5.0,
                "x_mm": 20.0,
                "y_mm": 10.0,
                "z_mm": 5.0,
            },
            "artifact_integrity": {
                "is_valid": True,
                "solid_count": 1,
                "volume_mm3": 1_000.0,
                "watertight": True,
            },
        }
        actual = actual_by_id.get(
            check_id,
            {
                "dimensions_mm": [20.0, 10.0, 5.0],
                "length_mm": 20.0,
                "width_mm": 10.0,
                "height_mm": 5.0,
            },
        )
        return {
            "implementation_status": "implemented",
            "tool_id": check_id,
            "actual": actual,
            "method": (
                "solid_solid_brep_common_volume"
                if check_id == "interference_check"
                else "opencascade_brep_solid_integrity"
                if check_id == "artifact_integrity"
                else "cadquery_brep_measurement"
            ),
        }


class _Router:
    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("full-plan turns must not use capability planning")


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("full-plan turns execute through FullPlanExecutor")


def _registry() -> CapabilityRegistry:
    descriptor = ProviderDescriptor(
        protocol_version=1,
        provider_id="provider.fixture",
        tool_id="fixture.read",
        version="1.0.0",
        description="Fixture descriptor used only for registry fingerprinting.",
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
    return CapabilityRegistry([descriptor])


def _coordinator(
    tmp_path: Path,
    *,
    passes: list[bool],
    configure_verification: bool = True,
    verification_max_iterations: int = 2,
    measurements: _Measurements | None = None,
    authorer: _Authorer | None = None,
):
    reader = _ArtifactReader()
    authorer = authorer or _Authorer()
    executor = _Executor(tmp_path / "executor", reader)
    capture = _Capture()
    inspector = _Inspector(passes)
    measurements = measurements or _Measurements()
    verification = (
        {
            "verification_capture": capture,
            "verification_inspector": inspector,
            "verification_measurements": measurements,
        }
        if configure_verification
        else {}
    )
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=authorer,
        build_plan_executor=executor,
        verification_max_iterations=verification_max_iterations,
        max_repair_attempts=0,
        **verification,
    )
    return coordinator, authorer, executor, capture, inspector, measurements


def _start(
    coordinator: AssistantCoordinator,
    *,
    max_repair_attempts: int = 0,
):
    return coordinator.start_turn(
        REQUEST,
        settings={
            "mode": "autopilot",
            "max_repair_attempts": max_repair_attempts,
        },
    )


def test_successful_full_plan_is_verified_persisted_and_only_then_completed(tmp_path):
    coordinator, authorer, executor, capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )

    outcome = _start(coordinator)

    assert outcome.status == "completed", outcome.message
    assert len(authorer.calls) == len(executor.calls) == 1
    report = truthful_completion_report(outcome.verification_report)
    assert report.success is True
    assert report.iteration == 1
    assert [item.purpose for item in report.model_usage] == [
        "cad_authoring",
        "vision_inspection",
    ]
    assert capture.views == list(CANONICAL_VIEW_IDS)
    events = coordinator.replay_events(outcome.turn_id)
    verification_event = next(item for item in events if item["kind"] == "verification_completed")
    assert verification_event["payload"] == {
        "status": "pass",
        "iteration": 1,
        "missing_or_failed_count": 0,
    }
    event_kinds = [item["kind"] for item in events]
    assert event_kinds.index("verification_completed") < event_kinds.index("turn_completed")


def test_resume_reuses_committed_full_plan_and_persisted_authoring_usage(
    tmp_path,
) -> None:
    reader = _ArtifactReader()
    initial_authorer = _Authorer()
    crashing_executor = _CrashOnceExecutor(tmp_path / "executor", reader)
    root = tmp_path / "coordinator"
    initial = AssistantCoordinator(
        root,
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=initial_authorer,
        build_plan_executor=crashing_executor,
        verification_capture=_Capture(),
        verification_inspector=_Inspector([True]),
        verification_measurements=_Measurements(),
        max_repair_attempts=0,
    )

    with pytest.raises(KeyboardInterrupt, match="process loss"):
        _start(initial)
    turn_id = next(
        item.id
        for item in initial.store.by_type("conversation_turn")
        if item.role == "user"
    )

    resumed_authorer = _Authorer()
    resumed_authorer.emit_usage = False
    resumed_executor = _Executor(tmp_path / "executor-resumed", reader)
    resumed = AssistantCoordinator(
        root,
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=resumed_authorer,
        build_plan_executor=resumed_executor,
        verification_capture=_Capture(),
        verification_inspector=_Inspector([True]),
        verification_measurements=_Measurements(),
        max_repair_attempts=0,
    )

    outcome = resumed.resume_turn(turn_id)

    assert outcome.status == "completed", outcome.message
    assert resumed_authorer.calls == []
    assert len(resumed_executor.calls) == 1
    report = truthful_completion_report(outcome.verification_report)
    assert [item.input_tokens for item in report.model_usage] == [100, 40]


def test_resume_does_not_bypass_exhausted_persisted_full_plan_budget(
    tmp_path,
) -> None:
    reader = _ArtifactReader()
    initial_authorer = _Authorer()
    failing_executor = _Executor(tmp_path / "executor", reader)
    failing_executor.fail_calls.add(1)
    root = tmp_path / "coordinator"
    initial = _CrashBeforeFailureFinalizationCoordinator(
        root,
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=initial_authorer,
        build_plan_executor=failing_executor,
        verification_capture=_Capture(),
        verification_inspector=_Inspector([True]),
        verification_measurements=_Measurements(),
        max_repair_attempts=0,
    )

    with pytest.raises(KeyboardInterrupt, match="before failure finalization"):
        _start(initial)
    turn_id = next(
        item.id
        for item in initial.store.by_type("conversation_turn")
        if item.role == "user"
    )

    resumed_authorer = _Authorer()
    resumed_authorer.emit_usage = False
    resumed_executor = _Executor(tmp_path / "executor-resumed", reader)
    resumed = AssistantCoordinator(
        root,
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=resumed_authorer,
        build_plan_executor=resumed_executor,
        verification_capture=_Capture(),
        verification_inspector=_Inspector([True]),
        verification_measurements=_Measurements(),
        max_repair_attempts=0,
    )

    outcome = resumed.resume_turn(turn_id)

    assert outcome.status == "failed"
    assert "repair budget was exhausted" in outcome.message
    assert resumed_authorer.calls == []
    assert resumed_executor.calls == []
    turn = resumed._user_turn(turn_id)
    assert len(turn.orchestration["plan_ids"]) == 1
    usage_index = turn.orchestration["full_plan_authoring_usage_by_plan"]
    assert [item["input_tokens"] for item in next(iter(usage_index.values()))] == [100]


def test_resume_with_missing_full_plan_usage_fails_truthfully_without_reauthoring(
    tmp_path,
) -> None:
    reader = _ArtifactReader()
    initial_authorer = _Authorer()
    initial_authorer.emit_usage = False
    crashing_executor = _CrashOnceExecutor(tmp_path / "executor", reader)
    root = tmp_path / "coordinator"
    initial = AssistantCoordinator(
        root,
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=initial_authorer,
        build_plan_executor=crashing_executor,
        verification_capture=_Capture(),
        verification_inspector=_Inspector([True]),
        verification_measurements=_Measurements(),
        max_repair_attempts=0,
    )

    with pytest.raises(KeyboardInterrupt, match="process loss"):
        _start(initial)
    turn_id = next(
        item.id
        for item in initial.store.by_type("conversation_turn")
        if item.role == "user"
    )

    resumed_authorer = _Authorer()
    resumed_authorer.emit_usage = False
    resumed_executor = _Executor(tmp_path / "executor-resumed", reader)
    resumed = AssistantCoordinator(
        root,
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=reader,
        build_plan_authorer=resumed_authorer,
        build_plan_executor=resumed_executor,
        verification_capture=_Capture(),
        verification_inspector=_Inspector([True]),
        verification_measurements=_Measurements(),
        max_repair_attempts=0,
    )

    outcome = resumed.resume_turn(turn_id)

    assert outcome.status == "failed"
    assert "without attributable model usage" in outcome.message
    assert resumed_authorer.calls == []
    assert resumed_executor.calls == []


def test_visual_gap_reauthors_reexecutes_and_accounts_for_both_authoring_calls(
    tmp_path,
):
    coordinator, authorer, executor, capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[False, True],
    )

    outcome = _start(coordinator)

    assert outcome.status == "completed", outcome.message
    assert len(authorer.calls) == len(executor.calls) == 2
    assert "feature:bracket-body:fail" in authorer.calls[1]["prior_failure"]
    report = truthful_completion_report(outcome.verification_report)
    assert report.success is True
    assert report.iteration == 2
    assert [item.purpose for item in report.model_usage] == [
        "cad_authoring",
        "vision_inspection",
        "cad_reauthor",
        "vision_inspection",
    ]
    assert capture.models[0]["stl_path"] != capture.models[-1]["stl_path"]


def test_visual_reauthor_preserves_prior_production_executor_bundle(tmp_path):
    stack = build_production_tool_stack(
        tmp_path / "tools",
        verify_entry_points=False,
    )
    authorer = _DistinctReauthor()
    executor_root = tmp_path / "full-plan-work"
    coordinator = AssistantCoordinator(
        tmp_path / "coordinator",
        registry=_registry(),
        runtime=_Runtime(),
        router=_Router(),
        artifact_reader=stack.artifact_store,
        build_plan_authorer=authorer,
        build_plan_executor=FullPlanExecutor(
            executor_root,
            artifact_store=stack.artifact_store,
        ),
        verification_capture=_Capture(),
        verification_inspector=_Inspector([False, True]),
        verification_measurements=_Measurements(),
        verification_max_iterations=2,
        max_repair_attempts=0,
    )

    outcome = _start(coordinator)

    assert outcome.status == "completed", outcome.message
    assert len(authorer.calls) == 2
    bundles = sorted(path for path in executor_root.iterdir() if path.is_dir())
    assert len(bundles) == 2
    assert all(bundle.name.startswith("gen-full-plan-") for bundle in bundles)
    for bundle in bundles:
        assert (bundle / "compilation_metadata.json").is_file()
        assert (bundle / "raw_geometry.step").is_file()
        assert (bundle / "raw_geometry.stl").is_file()
    assert len(
        {
            json.loads((bundle / "compilation_metadata.json").read_text())[
                "artifacts"
            ]["canonical_ir.json"]["sha256"]
            for bundle in bundles
        }
    ) == 2
    turn = coordinator._user_turn(outcome.turn_id)
    assert all(
        record["generation"] == outcome.generation
        for record in turn.orchestration["artifact_downloads"]
    )
    provenance = turn.orchestration["full_plan_execution_provenance"]
    assert len(provenance) == 2
    assert {item["execution_id"] for item in provenance.values()} == set(
        outcome.plan_ids
    )
    assert {item["workspace_generation"] for item in provenance.values()} == {
        bundle.name for bundle in bundles
    }
    assert {
        item["logical_generation"] for item in provenance.values()
    } == {outcome.generation}


def test_kernel_repair_usage_is_accumulated_and_plan_ids_remain_unique(tmp_path):
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )
    executor.fail_calls.add(1)

    outcome = _start(coordinator, max_repair_attempts=1)

    assert outcome.status == "completed", outcome.message
    assert len(authorer.calls) == len(executor.calls) == 2
    assert len(outcome.plan_ids) == len(set(outcome.plan_ids)) == 2
    report = truthful_completion_report(outcome.verification_report)
    assert [item.purpose for item in report.model_usage] == [
        "cad_authoring",
        "cad_authoring",
        "vision_inspection",
    ]


def test_authoring_repair_accounts_for_provider_usage_before_decode_failure(tmp_path):
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )
    authorer.fail_calls.add(1)

    outcome = _start(coordinator, max_repair_attempts=1)

    assert outcome.status == "completed", outcome.message
    assert len(authorer.calls) == 2
    assert len(executor.calls) == 1
    report = truthful_completion_report(outcome.verification_report)
    assert [item.purpose for item in report.model_usage] == [
        "cad_authoring",
        "cad_authoring",
        "vision_inspection",
    ]
    assert [item.input_tokens for item in report.model_usage[:2]] == [100, 200]


def test_one_author_request_accounts_for_each_internal_provider_call(tmp_path):
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )

    def record_internal_retry() -> None:
        authorer.router.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 200,
                "out": 50,
                "usd": 0.0,
            }
        )

    authorer.on_author = record_internal_retry

    outcome = _start(coordinator)

    assert outcome.status == "completed", outcome.message
    assert len(authorer.calls) == len(executor.calls) == 1
    report = truthful_completion_report(outcome.verification_report)
    assert [item.purpose for item in report.model_usage] == [
        "cad_authoring",
        "cad_authoring",
        "vision_inspection",
    ]
    assert [item.input_tokens for item in report.model_usage[:2]] == [100, 200]


def test_unattributed_failed_authoring_attempt_taints_a_later_success(tmp_path):
    coordinator, authorer, executor, _capture, inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )
    authorer.fail_calls.add(1)
    authorer.suppress_usage_calls.add(1)

    outcome = _start(coordinator, max_repair_attempts=1)

    assert len(authorer.calls) == 2
    assert len(executor.calls) == 1
    assert inspector.calls == 0
    assert outcome.status == "failed"
    assert outcome.verification_report is None
    assert "without attributable model usage" in outcome.message


def test_authoring_usage_reserves_room_for_required_vision_evidence(tmp_path):
    coordinator, authorer, executor, _capture, inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )

    def record_unreportable_usage_volume() -> None:
        for index in range(127):
            authorer.router.ledger.calls.append(
                {
                    "task": "cad_authoring",
                    "tier": "mid",
                    "in": index + 1,
                    "out": 1,
                    "usd": 0.0,
                }
            )

    authorer.on_author = record_unreportable_usage_volume

    outcome = _start(coordinator)

    assert len(executor.calls) == 1
    assert inspector.calls == 0
    assert outcome.status == "failed"
    assert outcome.verification_report is None
    assert "model usage exceeds verification report bound" in outcome.message


def test_shared_authorer_usage_is_attributed_to_the_exact_coordinator(tmp_path):
    authorer = _BlockingAuthorer()
    first, *_first_dependencies = _coordinator(
        tmp_path / "first",
        passes=[True],
        authorer=authorer,
    )
    second, *_second_dependencies = _coordinator(
        tmp_path / "second",
        passes=[True],
        authorer=authorer,
    )
    outcomes: dict[str, Any] = {}
    errors: list[BaseException] = []

    def run(label: str, coordinator: AssistantCoordinator) -> None:
        try:
            outcomes[label] = _start(coordinator)
        except BaseException as exc:  # Preserve worker failures for the main test thread.
            errors.append(exc)

    first_thread = Thread(target=run, args=("first", first))
    second_thread = Thread(target=run, args=("second", second))
    first_thread.start()
    assert authorer.first_entered.wait(1)
    second_thread.start()
    try:
        assert not authorer.second_entered.wait(0.1)
    finally:
        authorer.release_first.set()
    first_thread.join(3)
    second_thread.join(3)

    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert not errors
    assert authorer.second_entered.is_set()
    assert set(outcomes) == {"first", "second"}
    assert all(outcome.status == "completed" for outcome in outcomes.values())
    authoring_tokens = {
        label: [
            item.input_tokens
            for item in truthful_completion_report(outcome.verification_report).model_usage
            if item.purpose == "cad_authoring"
        ]
        for label, outcome in outcomes.items()
    }
    assert authoring_tokens == {"first": [100], "second": [200]}


def test_reentrant_shared_authorer_is_rejected_without_double_attribution(tmp_path):
    authorer = _Authorer()
    outer, *_outer_dependencies = _coordinator(
        tmp_path / "outer",
        passes=[True],
        authorer=authorer,
    )
    nested, *_nested_dependencies = _coordinator(
        tmp_path / "nested",
        passes=[True],
        authorer=authorer,
    )
    nested_outcomes: list[Any] = []

    def start_nested_turn() -> None:
        nested_outcomes.append(_start(nested))

    authorer.on_author = start_nested_turn

    outer_outcome = _start(outer)

    assert outer_outcome.status == "completed"
    assert len(nested_outcomes) == 1
    assert nested_outcomes[0].status == "failed"
    assert "nested full-plan authoring attribution is unsupported" in nested_outcomes[0].message
    report = truthful_completion_report(outer_outcome.verification_report)
    authoring_tokens = [
        item.input_tokens
        for item in report.model_usage
        if item.purpose == "cad_authoring"
    ]
    assert authoring_tokens == [100]


def test_exact_router_usage_excludes_unrelated_shared_ledger_writes(tmp_path):
    authorer = _ExactUsageAuthorer()
    coordinator, *_dependencies = _coordinator(
        tmp_path,
        passes=[True],
        authorer=authorer,
    )

    def append_unrelated_call() -> None:
        authorer.router.source_router.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 999,
                "out": 999,
                "usd": 0.0,
            }
        )

    authorer.router.on_call = append_unrelated_call

    outcome = _start(coordinator)

    assert outcome.status == "completed"
    report = truthful_completion_report(outcome.verification_report)
    authoring_tokens = [
        item.input_tokens
        for item in report.model_usage
        if item.purpose == "cad_authoring"
    ]
    assert authoring_tokens == [100]
    assert [item["in"] for item in authorer.router.ledger.calls] == [100, 999]


def test_exact_router_usage_survives_post_provider_decode_retry(tmp_path):
    authorer = _ExactUsageAuthorer()
    authorer.fail_calls.add(1)
    coordinator, *_dependencies = _coordinator(
        tmp_path,
        passes=[True],
        authorer=authorer,
    )

    outcome = _start(coordinator, max_repair_attempts=1)

    assert outcome.status == "completed"
    report = truthful_completion_report(outcome.verification_report)
    authoring_tokens = [
        item.input_tokens
        for item in report.model_usage
        if item.purpose == "cad_authoring"
    ]
    assert authoring_tokens == [100, 200]


def test_exhausted_verification_persists_exact_gaps_and_fails_closed(tmp_path):
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[False, False],
    )

    outcome = _start(coordinator)

    assert outcome.status == "failed"
    assert len(authorer.calls) == len(executor.calls) == 2
    report = truthful_completion_report(outcome.verification_report)
    assert report.success is False
    assert report.missing_or_failed == ("feature:bracket-body:fail",)
    assert outcome.message == "CAD verification failed: feature:bracket-body:fail"
    event_kinds = [item["kind"] for item in coordinator.replay_events(outcome.turn_id)]
    assert event_kinds.index("verification_completed") < event_kinds.index("turn_failed")


def test_missing_verification_adapters_never_completes_a_physical_part(tmp_path):
    coordinator, _authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
        configure_verification=False,
    )

    outcome = _start(coordinator)

    assert len(executor.calls) == 1
    assert outcome.status == "failed"
    assert outcome.verification_report is None
    assert "verification adapters are unavailable" in outcome.message
    assert all(
        item["kind"] != "verification_completed"
        for item in coordinator.replay_events(outcome.turn_id)
    )


def test_missing_authoring_usage_fails_before_verification_can_claim_a_total(tmp_path):
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )
    authorer.emit_usage = False

    outcome = _start(coordinator)

    assert len(executor.calls) == 1
    assert outcome.status == "failed"
    assert outcome.verification_report is None
    assert "without attributable model usage" in outcome.message


def test_rate_limited_authoring_retry_preserves_infrastructure_cause(tmp_path):
    class RateLimitedOnceAuthorer(_Authorer):
        def author(self, request: str, **kwargs: Any) -> BuildPlan:
            self.calls.append({"request": request, **kwargs})
            if len(self.calls) == 1:
                raise CerebrasRateLimitError(429)
            return self.plan

    authorer = RateLimitedOnceAuthorer()
    coordinator, _authorer, executor, _capture, inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
        authorer=authorer,
    )

    outcome = _start(coordinator, max_repair_attempts=1)

    assert len(executor.calls) == 1
    assert inspector.calls == 0
    assert outcome.status == "provider_rate_limited"
    assert outcome.verification_report is None
    assert "provider rate limit" in outcome.message
    assert "usage is indeterminate" in outcome.message
    assert "HTTP 429" in outcome.message


def test_replaced_authoring_ledger_fails_closed_instead_of_rebinding_usage(tmp_path):
    coordinator, authorer, executor, _capture, inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )

    def replace_ledger_rows() -> None:
        authorer.router.ledger.calls = list(authorer.router.ledger.calls)

    authorer.on_author = replace_ledger_rows

    outcome = _start(coordinator)

    assert len(executor.calls) == 1
    assert inspector.calls == 0
    assert outcome.status == "failed"
    assert outcome.verification_report is None
    assert "without attributable model usage" in outcome.message


def test_unmet_requirements_are_structured_and_bounded_in_public_outcome(tmp_path):
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )
    payload = _build_plan().to_dict()
    payload["unmet_requirements"] = [
        {
            "id": "unmet-bracket-body",
            "requirement_id": "bracket-body",
            "code": "missing_feature_node",
            "message": "Requested bracket body is not fully represented.",
            "node_ids": [],
        }
    ]
    payload["checklist"][0]["status"] = "unmet"
    authorer.plan = BuildPlan.model_validate(payload)

    outcome = _start(coordinator)

    assert len(executor.calls) == 1
    assert outcome.status == "unsupported"
    assert len(outcome.unmet_requirements) == 1
    assert outcome.to_dict()["unmet_requirements"] == [
        {
            "requirement_id": "bracket-body",
            "code": "missing_feature_node",
            "message": "Requested bracket body is not fully represented.",
            "node_ids": [],
        }
    ]


def test_dynamic_check_descriptors_dispatch_and_bind_requested_features_to_nodes():
    requirements = {
        "required_checks": (
            CheckRequirement(
                check_id="overall_envelope",
                kind="bounding_box",
                expected={"size_mm": [20.0, 10.0, 5.0], "tolerance_mm": 0.1},
            ),
            CheckRequirement(
                check_id="hole_diameter:bracket-body",
                kind="hole_diameter",
                expected={"feature_id": "bracket-body", "diameter_mm": 3.2},
            ),
        )
    }

    descriptors = AssistantCoordinator._verification_check_descriptors(
        requirements,
        _build_plan(),
    )

    assert descriptors[0]["kind"] == "bounding_box"
    assert descriptors[0]["parameters"]["size_mm"] == [20.0, 10.0, 5.0]
    assert descriptors[1]["check_id"] == "hole_diameter:bracket-body"
    assert descriptors[1]["parameters"] == {
        "diameter_mm": 3.2,
        "feature_ids": ["bracket-body-node"],
    }
    assert descriptors[1]["expected"]["feature_id"] == "bracket-body"


def test_wall_thickness_descriptor_targets_all_requested_structural_shells():
    payload = _build_plan().to_dict()
    payload["nodes"].extend(
        [
            {
                "id": "base-shell",
                "kind": "solid.shell",
                "parameters": {"thickness_mm": 2.5},
                "provenance": {
                    "source": "coordinator-verification-fixture",
                    "requirement_ids": ["base-shell"],
                },
            },
            {
                "id": "lid-shell",
                "kind": "solid.shell",
                "parameters": {"thickness_mm": 2.0},
                "provenance": {
                    "source": "coordinator-verification-fixture",
                    "requirement_ids": ["lid-shell"],
                },
            },
            {
                "id": "thin-mating-detail",
                "kind": "solid.shell",
                "parameters": {"thickness_mm": 0.5},
                "provenance": {
                    "source": "coordinator-verification-fixture",
                    "requirement_ids": [],
                },
            },
        ]
    )
    payload["requested_features"].extend(
        [
            {
                "id": "base-shell",
                "description": "2.5 mm base shell",
                "acceptable_kinds": ["solid.shell"],
                "minimum_count": 1,
            },
            {
                "id": "lid-shell",
                "description": "2.5 mm lid shell",
                "acceptable_kinds": ["solid.shell"],
                "minimum_count": 1,
            },
        ]
    )
    payload["checklist"].extend(
        [
            {
                "id": "base-shell",
                "description": "2.5 mm base shell",
                "requested": True,
                "status": "present",
                "node_ids": ["base-shell"],
            },
            {
                "id": "lid-shell",
                "description": "2.5 mm lid shell",
                "requested": True,
                "status": "present",
                "node_ids": ["lid-shell"],
            },
        ]
    )
    plan = BuildPlan.model_validate(payload)

    descriptors = AssistantCoordinator._verification_check_descriptors(
        {
            "required_checks": (
                CheckRequirement(
                    check_id="wall_thickness",
                    kind="wall_thickness",
                    expected={"minimum_mm": 2.5},
                ),
            )
        },
        plan,
    )

    assert descriptors == (
        {
            "check_id": "wall_thickness",
            "kind": "wall_thickness",
            "check_kind": "wall_thickness",
            "expected": {"minimum_mm": 2.5},
            "parameters": {
                "minimum_mm": 2.5,
                "feature_ids": ["base-shell", "lid-shell"],
            },
        },
    )


def test_wall_thickness_descriptor_exposes_an_unresolved_shell_selector():
    descriptors = AssistantCoordinator._verification_check_descriptors(
        {
            "required_checks": (
                CheckRequirement(
                    check_id="wall_thickness",
                    kind="wall_thickness",
                    expected={"minimum_mm": 2.5},
                ),
            )
        },
        _build_plan(),
    )

    assert descriptors[0]["parameters"] == {
        "minimum_mm": 2.5,
        "feature_ids": [],
    }


def test_cancellation_between_verification_iterations_cancels_without_reauthoring(
    tmp_path,
):
    turn_id: dict[str, str] = {}
    measurements = _Measurements()
    coordinator, authorer, executor, _capture, _inspector, _ = _coordinator(
        tmp_path,
        passes=[False, True],
        measurements=measurements,
    )
    measurements.on_first_run = lambda: coordinator._cancellations[turn_id["value"]].set()

    outcome = coordinator.start_turn_observed(
        REQUEST,
        on_turn_started=lambda value: turn_id.setdefault("value", value),
        settings={"mode": "autopilot", "max_repair_attempts": 0},
    )

    assert outcome.status == "canceled"
    assert len(authorer.calls) == len(executor.calls) == 1
    assert outcome.verification_report is None


def test_cancellation_during_authoring_cannot_resurrect_the_turn(tmp_path):
    turn_id: dict[str, str] = {}
    coordinator, authorer, executor, _capture, _inspector, _measurements = _coordinator(
        tmp_path,
        passes=[True],
    )
    authorer.on_author = lambda: coordinator._cancellations[turn_id["value"]].set()

    outcome = coordinator.start_turn_observed(
        REQUEST,
        on_turn_started=lambda value: turn_id.setdefault("value", value),
        settings={"mode": "autopilot", "max_repair_attempts": 0},
    )

    assert outcome.status == "canceled"
    assert outcome.plan_ids == ()
    assert executor.calls == []
    assert all(
        item["kind"] != "build_plan_authored" for item in coordinator.replay_events(outcome.turn_id)
    )
