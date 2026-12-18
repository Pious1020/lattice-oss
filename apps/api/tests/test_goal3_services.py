from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.assistant import (
    ASSISTANT_PROTOCOL_VERSION,
    AdmissionDecision,
    AssistantEventType,
    AssistantTransport,
    AssistantTurnRequest,
    CoordinatorAttachment,
    CoordinatorTurn,
)
from api.goal3_services import (
    Goal2AssistantAdapter,
    SafeResearchSearchAdapter,
    _TurnTask,
    _emit_turn_status,
    compose_default_services,
)
from api.research import ResearchGateway
from agent_orchestrator.cad_verification import truthful_completion_report


def _authoring_usage() -> dict[str, Any]:
    return {
        "provider": "cerebras",
        "model_id": "gpt-oss-120b",
        "purpose": "cad_authoring",
        "input_tokens": 2_000,
        "output_tokens": 500,
        "input_usd_per_mtok": 0.35,
        "output_usd_per_mtok": 0.75,
        "usd": 0.001075,
    }


def _vision_usage() -> dict[str, Any]:
    return {
        "provider": "z.ai",
        "model_id": "glm-5v-turbo",
        "purpose": "vision_inspection",
        "input_tokens": 10,
        "output_tokens": 2,
        "input_usd_per_mtok": 1.2,
        "output_usd_per_mtok": 4.1,
        "usd": 0.0000202,
    }


def _verification_report() -> dict[str, Any]:
    views = []
    for view_id in ("iso", "front", "back", "left", "right", "top", "bottom"):
        content = f"fixture:{view_id}".encode()
        views.append(
            {
                "view_id": view_id,
                "media_type": "image/png",
                "sha256": hashlib.sha256(content).hexdigest(),
                "byte_count": len(content),
            }
        )
    return {
        "contract_version": "lattice.cad-verification/2",
        "status": "pass",
        "iteration": 1,
        "max_iterations": 2,
        "required_feature_ids": ["bounded_bracket"],
        "required_check_ids": ["overall_envelope"],
        "rendered_views": views,
        "feature_inspections": [
            {
                "feature_id": "bounded_bracket",
                "status": "pass",
                "note": "visible in the canonical views",
            }
        ],
        "measured_checks": [
            {
                "check_id": "overall_envelope",
                "tool_id": "overall_envelope",
                "status": "pass",
                "expected": {
                    "size_mm": [40.0, 30.0, 5.0],
                    "tolerance_mm": 0.1,
                },
                "actual": {
                    "x_mm": 40.0,
                    "y_mm": 30.0,
                    "z_mm": 5.0,
                    "bounds_mm": {
                        "min": [-20.0, -15.0, 0.0],
                        "max": [20.0, 15.0, 5.0],
                    },
                },
                "method": "opencascade_brep_bounding_box",
                "message": "overall envelope measured from the built artifact",
                "failure_location_mm": None,
            }
        ],
        "missing_or_failed": [],
        "model_usage": [_authoring_usage(), _vision_usage()],
        "total_cost_usd": 0.0010952,
    }


def _legacy_v1_verification_report() -> dict[str, Any]:
    report = _verification_report()
    report["contract_version"] = "lattice.cad-verification/1"
    return report


def _retried_authoring_verification_report() -> dict[str, Any]:
    report = _verification_report()
    report["max_iterations"] = 3
    report["model_usage"] = [
        {
            "provider": "cerebras",
            "model_id": "gpt-oss-120b",
            "purpose": "cad_authoring",
            "input_tokens": 2_614,
            "output_tokens": 1_390,
            "input_usd_per_mtok": 0.35,
            "output_usd_per_mtok": 0.75,
            "usd": 0.0019574,
        },
        {
            "provider": "cerebras",
            "model_id": "gpt-oss-120b",
            "purpose": "cad_authoring",
            "input_tokens": 2_778,
            "output_tokens": 942,
            "input_usd_per_mtok": 0.35,
            "output_usd_per_mtok": 0.75,
            "usd": 0.0016788,
        },
        {
            "provider": "z.ai",
            "model_id": "glm-5v-turbo",
            "purpose": "vision_inspection",
            "input_tokens": 647,
            "output_tokens": 569,
            "input_usd_per_mtok": 1.2,
            "output_usd_per_mtok": 4.1,
            "usd": 0.0031093,
        },
    ]
    report["total_cost_usd"] = 0.0067455
    return report


def _extreme_rounding_verification_report() -> dict[str, Any]:
    report = _verification_report()
    report["model_usage"] = [
        {
            "provider": "cerebras",
            "model_id": "gpt-oss-120b",
            "purpose": "cad_authoring",
            "input_tokens": 1_000_000,
            "output_tokens": 0,
            "input_usd_per_mtok": 294717.0746874155,
            "output_usd_per_mtok": 0.0,
            "usd": 294717.074687416,
        },
        {
            "provider": "cerebras",
            "model_id": "gpt-oss-120b",
            "purpose": "cad_authoring",
            "input_tokens": 1_000_000,
            "output_tokens": 0,
            "input_usd_per_mtok": 277355.8304705295,
            "output_usd_per_mtok": 0.0,
            "usd": 277355.83047053,
        },
        {
            "provider": "z.ai",
            "model_id": "glm-5v-turbo",
            "purpose": "vision_inspection",
            "input_tokens": 1_000_000,
            "output_tokens": 0,
            "input_usd_per_mtok": 252788.01506635352,
            "output_usd_per_mtok": 0.0,
            "usd": 252788.015066354,
        },
    ]
    report["total_cost_usd"] = 824860.920224298
    return report


def _request(**changes: Any) -> AssistantTurnRequest:
    payload: dict[str, Any] = {
        "protocol_version": ASSISTANT_PROTOCOL_VERSION,
        "idempotency_key": "goal3-request-0001",
        "workspace_id": "workspace-1",
        "project_id": "project-1",
        "conversation_id": "conversation-1",
        "message": "Design a bounded mounting bracket.",
        "mode": "autopilot",
        "attachments": [],
        "allow_web_search": False,
        "engineering_settings": {"units": "mm"},
        "parent_generation": None,
        "parent_version": None,
    }
    payload.update(changes)
    return AssistantTurnRequest.model_validate(payload)


def _wait_for(predicate, *, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition did not become true before the test deadline")


def _recording_task() -> tuple[_TurnTask, list[tuple[str, dict[str, Any]]]]:
    events: list[tuple[str, dict[str, Any]]] = []

    def emit(event_type, data=None):
        name = AssistantEventType(event_type).value
        events.append((name, dict(data or {})))
        return {"type": name}

    return _TurnTask("api-turn-telemetry", emit), events


class CompletingGoal2:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.canceled: list[str] = []

    def start_turn(self, text: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"text": text, **kwargs})
        return {
            "turn_id": "turn-goal2-complete",
            "conversation_id": kwargs["conversation_id"],
            "generation": "gen-goal2-complete",
            "status": "completed",
            "artifact_ids": ["art-result"],
            "evidence_ids": ["evidence-result"],
            "validation_ids": ["validation-result"],
            "message": "Generated the bounded mounting bracket geometry.",
            "verification_report": _verification_report(),
        }

    def replay_events(self, turn_id: str, *, after_event_id=None):
        assert turn_id == "turn-goal2-complete"
        assert after_event_id is None
        return (
            {
                "kind": "build_plan_authored",
                "payload": {
                    "build_plan_id": "build-plan-1",
                    "feature_node_count": 4,
                    "tool_plan_id": "plan-1",
                    "unmet_requirement_count": 0,
                },
            },
            {
                "kind": "plan_execution_started",
                "payload": {"plan_id": "plan-1"},
            },
            {
                "kind": "tool_call_started",
                "payload": {"node_id": "node-1", "tool_id": "cad.build_plan"},
            },
            {
                "kind": "tool_call_completed",
                "payload": {
                    "node_id": "node-1",
                    "status": "pass",
                    "artifact_ids": ["art-result"],
                    "evidence_ids": ["evidence-result"],
                },
            },
            {
                "kind": "verification_progress",
                "payload": {
                    "iteration": 1,
                    "completed_views": 3,
                    "total_views": 7,
                    "view_id": "back",
                    "cost_usd": _authoring_usage()["usd"],
                    "model_usage": [_authoring_usage()],
                    "private_note": "/private/coordinator/workspace",
                },
            },
            {
                "kind": "verification_completed",
                "payload": {
                    "status": "pass",
                    "iteration": 1,
                    "missing_or_failed_count": 0,
                    "missing_or_failed": ["/private/coordinator/workspace"],
                },
            },
        )

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        self.canceled.append(turn_id)
        return {"turn_id": turn_id, "status": "canceled", "generation": "gen-canceled"}


class LegacyV1Goal2(CompletingGoal2):
    def start_turn(self, text: str, **kwargs: Any) -> dict[str, Any]:
        outcome = super().start_turn(text, **kwargs)
        outcome["verification_report"] = _legacy_v1_verification_report()
        return outcome


class RenderableGoal2:
    content = b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n"

    def __init__(self) -> None:
        self.turns: dict[str, dict[str, Any]] = {}
        self.tampered = False

    def start_turn(self, _text: str, **kwargs: Any) -> dict[str, Any]:
        index = len(self.turns) + 1
        turn_id = f"turn-renderable-{index}"
        generation = f"gen-renderable-{index}"
        artifact_id = f"art-renderable-{index}"
        digest = hashlib.sha256(self.content).hexdigest()
        reference = {
            "artifact_id": artifact_id,
            "kind": "step",
            "media_type": "model/step",
            "sha256": digest,
            "size_bytes": len(self.content),
            "generation": generation,
        }
        self.turns[turn_id] = reference
        return {
            "turn_id": turn_id,
            "conversation_id": kwargs["conversation_id"],
            "generation": generation,
            "status": "completed",
            "artifact_ids": [artifact_id, f"art-report-{index}"],
            "evidence_ids": [],
            "validation_ids": [],
            "message": "Generated one hash-bound STEP artifact.",
            "verification_report": _verification_report(),
        }

    def replay_events(self, _turn_id: str, *, after_event_id=None):
        assert after_event_id is None
        return ()

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        return {"turn_id": turn_id, "status": "canceled"}

    def artifact_references(self, turn_id: str):
        return (dict(self.turns[turn_id]),)

    def read_artifact(
        self,
        turn_id: str,
        artifact_id: str,
        expected_sha256: str,
        generation: str,
    ) -> bytes:
        reference = self.turns[turn_id]
        if (
            reference["artifact_id"] != artifact_id
            or reference["sha256"] != expected_sha256
            or reference["generation"] != generation
        ):
            raise ValueError("artifact binding mismatch")
        return b"tampered" if self.tampered else self.content


def test_goal2_adapter_launches_asynchronously_maps_ids_and_projects_public_events():
    coordinator = CompletingGoal2()
    adapter = Goal2AssistantAdapter(coordinator)
    events: list[tuple[str, dict[str, Any]]] = []
    completed = threading.Event()

    def emit(event_type, data=None):
        name = AssistantEventType(event_type).value
        events.append((name, dict(data or {})))
        if name in {"completed", "failed", "canceled"}:
            completed.set()
        return {"type": name}

    turn = CoordinatorTurn(
        "api-turn-1",
        _request(engineering_settings={"units": "mm", "max_tokens": 1}),
        (),
    )
    started = time.monotonic()
    adapter.launch_turn(turn, emit)
    assert time.monotonic() - started < 0.2
    assert completed.wait(2)

    assert adapter.coordinator_turn_id("api-turn-1") == "turn-goal2-complete"
    assert adapter.api_turn_id("turn-goal2-complete") == "api-turn-1"
    assert coordinator.calls[0]["conversation_id"].startswith("conv-")
    assert coordinator.calls[0]["settings"] == {
        "mode": "autopilot",
        "allow_research": False,
        "max_tokens": 8_192,
        "max_visible_tools": 45,
    }
    assert coordinator.calls[0]["facts"] == {"units": "mm", "max_tokens": 1}
    assert [event_type for event_type, _data in events] == [
        "planning",
        "planning",
        "turn_status",
        "tool_started",
        "tool_started",
        "tool_finished",
        "turn_status",
        "tool_progress",
        "turn_status",
        "validation",
        "artifact_ready",
        "validation",
        "turn_status",
        "completed",
    ]
    assert events[-1][1] == {
        "generation": "gen-goal2-complete",
        "artifact_ids": ["art-result"],
        "validation_ids": ["validation-result"],
        "message": "Generated the bounded mounting bracket geometry.",
        "verification_report": _verification_report(),
    }
    assert events[1][1] == {
        "phase": "build_plan_authored",
        "feature_node_count": 4,
    }
    assert events[7][1] == {
        "phase": "verification_progress",
        "completed_views": 3,
        "total_views": 7,
        "iteration": 1,
        "view_id": "back",
    }
    assert events[9][1] == {
        "phase": "verification_completed",
        "status": "pass",
        "iteration": 1,
        "missing_or_failed_count": 0,
    }
    # A whole BuildPlan is one observable wrapper call. Verification progress
    # switches to the coordinator's explicit view count, and spend remains absent
    # until actual settled usage is supplied.
    turn_status = [data for name, data in events if name == "turn_status"]
    assert turn_status[0] == {"phase": "building", "completed_steps": 0, "total_steps": 1}
    assert turn_status[1] == {"phase": "building", "completed_steps": 1, "total_steps": 1}
    assert "cost_usd" not in turn_status[0]
    assert "model_usage" not in turn_status[0]
    assert "cost_usd" not in turn_status[1]
    assert "model_usage" not in turn_status[1]
    assert turn_status[2] == {
        "phase": "verifying",
        "completed_steps": 3,
        "total_steps": 7,
        "cost_usd": 0.001075,
        "model_usage": [_authoring_usage()],
    }
    final_status = turn_status[-1]
    assert final_status["phase"] == "done"
    assert final_status["completed_steps"] == 7
    assert final_status["total_steps"] == 7
    assert final_status["cost_usd"] == round(0.0010952, 6)
    assert final_status["model_usage"] == _verification_report()["model_usage"]
    assert sum(item["usd"] for item in final_status["model_usage"]) == pytest.approx(
        _verification_report()["total_cost_usd"]
    )
    assert [item["purpose"] for item in final_status["model_usage"]] == [
        "cad_authoring",
        "vision_inspection",
    ]


def test_persisted_v1_stays_legacy_and_is_rejected_as_a_live_producer(
    tmp_path: Path,
) -> None:
    persisted = tmp_path / "historical-verification-v1.json"
    persisted.write_text(json.dumps(_legacy_v1_verification_report(), sort_keys=True))
    loaded = json.loads(persisted.read_text())

    historical = truthful_completion_report(loaded)
    assert historical.success is True
    assert loaded["contract_version"] == "lattice.cad-verification/1"
    assert loaded["contract_version"] != "lattice.cad-verification/2"

    adapter = Goal2AssistantAdapter(LegacyV1Goal2())
    events: list[tuple[str, dict[str, Any]]] = []
    terminal = threading.Event()

    def emit(event_type, data=None):
        name = AssistantEventType(event_type).value
        events.append((name, dict(data or {})))
        if name in {"completed", "failed", "canceled"}:
            terminal.set()
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-v1", _request(), ()), emit)
    assert terminal.wait(2)
    assert not any(name == "completed" for name, _data in events)
    assert events[-1] == (
        "failed",
        {
            "code": "verification_contract_invalid",
            "message": (
                "Goal2AssistantAdapter rejected live coordinator producer report: "
                "contract_version must be lattice.cad-verification/2, "
                "got 'lattice.cad-verification/1'"
            ),
        },
    )


@pytest.mark.parametrize(
    ("cost_usd", "model_usage"),
    [
        pytest.param(-1.0, [_authoring_usage()], id="negative-cost"),
        pytest.param(True, [_authoring_usage()], id="boolean-cost"),
        pytest.param(float("inf"), [_authoring_usage()], id="non-finite-cost"),
        pytest.param(0.001075, [_authoring_usage()] * 17, id="oversized-usage"),
        pytest.param(0.5, [_authoring_usage()], id="inconsistent-total"),
        pytest.param(
            0.001075002,
            [_authoring_usage()],
            id="outside-rounding-envelope",
        ),
        pytest.param(
            0.001075,
            [{**_authoring_usage(), "usd": 1.0}],
            id="inconsistent-row",
        ),
    ],
)
def test_turn_status_omits_unbounded_or_inconsistent_optional_spend(
    cost_usd: object,
    model_usage: object,
):
    task, events = _recording_task()
    task.completed_steps = 3
    task.total_steps = 7

    _emit_turn_status(
        task,
        phase="verifying",
        cost_usd=cost_usd,
        model_usage=model_usage,
    )

    assert events == [
        (
            "turn_status",
            {"phase": "verifying", "completed_steps": 3, "total_steps": 7},
        )
    ]


def test_turn_status_projects_valid_retried_authoring_spend():
    task, events = _recording_task()
    task.completed_steps = 7
    task.total_steps = 7
    report = _retried_authoring_verification_report()

    _emit_turn_status(
        task,
        phase="done",
        cost_usd=report["total_cost_usd"],
        model_usage=report["model_usage"],
    )

    assert events == [
        (
            "turn_status",
            {
                "phase": "done",
                "completed_steps": 7,
                "total_steps": 7,
                "cost_usd": round(report["total_cost_usd"], 6),
                "model_usage": report["model_usage"],
            },
        )
    ]


def test_turn_status_projects_source_valid_extreme_spend():
    task, events = _recording_task()
    task.completed_steps = 7
    task.total_steps = 7
    report = _extreme_rounding_verification_report()

    _emit_turn_status(
        task,
        phase="done",
        cost_usd=report["total_cost_usd"],
        model_usage=report["model_usage"],
    )

    assert events == [
        (
            "turn_status",
            {
                "phase": "done",
                "completed_steps": 7,
                "total_steps": 7,
                "cost_usd": round(report["total_cost_usd"], 6),
                "model_usage": report["model_usage"],
            },
        )
    ]


def test_turn_status_omits_source_valid_usage_with_inconsistent_total():
    task, events = _recording_task()
    task.completed_steps = 7
    task.total_steps = 7
    report = _extreme_rounding_verification_report()

    _emit_turn_status(
        task,
        phase="done",
        cost_usd=report["total_cost_usd"] + 0.000001,
        model_usage=report["model_usage"],
    )

    assert events == [
        (
            "turn_status",
            {"phase": "done", "completed_steps": 7, "total_steps": 7},
        )
    ]


def test_replayed_verification_payloads_are_bounded_and_do_not_invent_progress():
    task, events = _recording_task()

    Goal2AssistantAdapter._emit_replayed(
        task,
        {
            "kind": "verification_completed",
            "payload": {
                "status": "pass",
                "iteration": 2,
                "missing_or_failed_count": 0,
                "missing_or_failed": ["/private/coordinator/workspace"],
                "note": "x" * 100_000,
            },
        },
    )
    assert events == [
        (
            "validation",
            {
                "phase": "verification_completed",
                "status": "pass",
                "iteration": 2,
                "missing_or_failed_count": 0,
            },
        )
    ]
    assert "/private/coordinator/workspace" not in repr(events)

    Goal2AssistantAdapter._emit_replayed(
        task,
        {
            "kind": "verification_progress",
            "payload": {
                "completed_views": 3,
                "cost_usd": _authoring_usage()["usd"],
                "model_usage": [_authoring_usage()],
            },
        },
    )
    assert len(events) == 1

    Goal2AssistantAdapter._emit_replayed(
        task,
        {
            "kind": "plan_created",
            "payload": {
                "node_ids": [
                    f"node-{index}" for index in range(2_049)
                ],
            },
        },
    )
    assert events[-2:] == [
        ("planning", {"phase": "plan_created", "node_count": 0}),
        (
            "turn_status",
            {"phase": "building", "completed_steps": 0, "total_steps": 0},
        ),
    ]


@pytest.mark.parametrize("report_kind", ["missing", "underbuilt"])
def test_completed_coordinator_outcome_cannot_bypass_truthful_verification(report_kind: str):
    class UnverifiedGoal2(CompletingGoal2):
        def start_turn(self, text: str, **kwargs: Any) -> dict[str, Any]:
            outcome = super().start_turn(text, **kwargs)
            outcome["artifact_ids"] = []
            outcome["evidence_ids"] = []
            outcome["validation_ids"] = []
            if report_kind == "missing":
                outcome.pop("verification_report")
            else:
                report = _verification_report()
                report["status"] = "fail"
                report["feature_inspections"][0]["status"] = "fail"
                report["measured_checks"] = []
                report["missing_or_failed"] = [
                    "feature:bounded_bracket:fail",
                    "measurements:0_validations",
                    "check:overall_envelope:not_run",
                ]
                outcome["verification_report"] = report
            return outcome

        def replay_events(self, turn_id: str, *, after_event_id=None):
            return tuple(
                event
                for event in super().replay_events(
                    turn_id,
                    after_event_id=after_event_id,
                )
                if not event["kind"].startswith("verification_")
            )

    events: list[tuple[str, dict[str, Any]]] = []
    terminal = threading.Event()

    def emit(event_type, data=None):
        name = AssistantEventType(event_type).value
        events.append((name, dict(data or {})))
        if name in {"completed", "failed", "canceled"}:
            terminal.set()
        return {"type": name}

    adapter = Goal2AssistantAdapter(UnverifiedGoal2())
    adapter.launch_turn(CoordinatorTurn("api-turn-unverified", _request(), ()), emit)
    assert terminal.wait(2)

    event_types = [name for name, _data in events]
    assert "completed" not in event_types
    assert events[-1][0] == "failed"
    if report_kind == "missing":
        assert events[-1][1]["code"] == "verification_not_run"
    else:
        assert events[-1][1]["code"] == "verification_failed"
        assert "validation" in event_types
        assert events[-2] == (
            "turn_status",
            {
                "phase": "failed",
                "completed_steps": 1,
                "total_steps": 1,
                "cost_usd": round(0.0010952, 6),
                "model_usage": _verification_report()["model_usage"],
            },
        )
        assert "measurements:0_validations" in events[-1][1]["missing_or_failed"]
        assert "check:overall_envelope:not_run" in events[-1][1]["missing_or_failed"]


def test_failed_coordinator_outcome_preserves_valid_verification_failure_details():
    canonical_missing = [
        "feature:corner_mounting_holes:fail",
        "check:hole_count:fail",
    ]
    public_missing = ["corner_mounting_holes", "check:hole_count:fail"]

    class FailedVerificationGoal2(CompletingGoal2):
        def start_turn(self, text: str, **kwargs: Any) -> dict[str, Any]:
            outcome = super().start_turn(text, **kwargs)
            report = _verification_report()
            report["status"] = "fail"
            report["required_feature_ids"] = ["corner_mounting_holes"]
            report["required_check_ids"] = ["hole_count"]
            report["feature_inspections"][0]["feature_id"] = "corner_mounting_holes"
            report["feature_inspections"][0]["status"] = "fail"
            report["measured_checks"][0]["check_id"] = "hole_count"
            report["measured_checks"][0]["status"] = "fail"
            report["measured_checks"][0]["expected"] = {"minimum_count": 4}
            report["measured_checks"][0]["actual"] = {"hole_count": 3}
            report["missing_or_failed"] = ["/private/untrusted/coordinator-text"]
            outcome["status"] = "failed"
            outcome["verification_report"] = report
            return outcome

    events: list[tuple[str, dict[str, Any]]] = []
    terminal = threading.Event()

    def emit(event_type, data=None):
        name = AssistantEventType(event_type).value
        events.append((name, dict(data or {})))
        if name in {"completed", "failed", "canceled"}:
            terminal.set()
        return {"type": name}

    adapter = Goal2AssistantAdapter(FailedVerificationGoal2())
    adapter.launch_turn(CoordinatorTurn("api-turn-verification-failed", _request(), ()), emit)
    assert terminal.wait(2)

    event_types = [name for name, _data in events]
    assert "completed" not in event_types
    assert "artifact_ready" not in event_types
    assert events[-3][0] == "validation"
    assert events[-3][1]["verification_report"]["missing_or_failed"] == canonical_missing
    assert events[-2] == (
        "turn_status",
        {
            "phase": "failed",
            "completed_steps": 7,
            "total_steps": 7,
            "cost_usd": round(0.0010952, 6),
            "model_usage": _verification_report()["model_usage"],
        },
    )
    assert events[-1] == (
        "failed",
        {
            "code": "verification_failed",
            "message": "CAD verification failed: " + ", ".join(public_missing),
            "missing_or_failed": public_missing,
        },
    )


@pytest.mark.parametrize("status", ["failed", "unsupported"])
def test_structured_unmet_requirements_are_public_verification_failures(status: str):
    class UnmetGoal2(CompletingGoal2):
        def start_turn(self, text: str, **kwargs: Any) -> dict[str, Any]:
            outcome = super().start_turn(text, **kwargs)
            outcome["status"] = status
            outcome.pop("verification_report")
            outcome["unmet_requirements"] = [
                {
                    "requirement_id": "corner-mounting-holes",
                    "code": "missing_feature_node",
                    "message": "é" * 2_000,
                    "node_ids": [],
                }
            ]
            return outcome

        def replay_events(self, turn_id: str, *, after_event_id=None):
            return super().replay_events(turn_id, after_event_id=after_event_id)[:1]

    events: list[tuple[str, dict[str, Any]]] = []
    terminal = threading.Event()

    def emit(event_type, data=None):
        name = AssistantEventType(event_type).value
        events.append((name, dict(data or {})))
        if name in {"completed", "failed", "canceled"}:
            terminal.set()
        return {"type": name}

    adapter = Goal2AssistantAdapter(UnmetGoal2())
    adapter.launch_turn(CoordinatorTurn(f"api-turn-unmet-{status}", _request(), ()), emit)
    assert terminal.wait(2)

    assert not any(name == "completed" for name, _data in events)
    assert events[-2] == (
        "turn_status",
        {"phase": "failed", "completed_steps": 1, "total_steps": 1},
    )
    assert events[-1] == (
        "failed",
        {
            "code": "verification_failed",
            "message": (
                "CAD completeness verification failed: corner-mounting-holes"
            ),
            "missing_or_failed": ["corner-mounting-holes"],
        },
    )


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("untrusted_code", "This code is outside the completeness contract."),
        ("missing_feature_node", "x" * 2_001),
        ("missing_feature_node", "é" * 2_001),
        ("missing_feature_node", "valid\x00hidden"),
    ],
)
def test_unstructured_unsupported_outcome_remains_generic(code: str, message: str):
    task, events = _recording_task()
    adapter = Goal2AssistantAdapter(CompletingGoal2())

    adapter._emit_outcome(
        task,
        {
            "status": "unsupported",
            "unmet_requirements": [
                {
                    "requirement_id": "corner-mounting-holes",
                    "code": code,
                    "message": message,
                    "node_ids": [],
                }
            ],
        },
    )

    assert events == [
        (
            "failed",
            {
                "code": "unsupported_request",
                "message": "The integrated assistant could not complete this turn.",
            },
        )
    ]


def test_failed_outcome_surfaces_exact_settled_usage_without_inventing_verification():
    task, events = _recording_task()
    adapter = Goal2AssistantAdapter(CompletingGoal2())
    usage = [_verification_report()["model_usage"][0]]

    adapter._emit_outcome(
        task,
        {
            "status": "failed",
            "model_usage": usage,
        },
    )

    assert events == [
        (
            "turn_status",
            {
                "phase": "failed",
                "completed_steps": 0,
                "total_steps": 0,
                "cost_usd": round(usage[0]["usd"], 6),
                "model_usage": usage,
            },
        ),
        (
            "failed",
            {
                "code": "coordinator_failed",
                "message": "The integrated assistant could not complete this turn.",
            },
        ),
    ]


def test_renderable_artifact_event_and_exact_hash_route_are_turn_owned(tmp_path: Path):
    coordinator = RenderableGoal2()
    adapter = Goal2AssistantAdapter(coordinator)
    transport = AssistantTransport(
        tmp_path / "assistant.json",
        coordinator=adapter,
    )
    app = FastAPI()
    app.include_router(transport.router)

    with TestClient(app) as client:
        first = client.post(
            "/assistant/turns",
            json=_request(idempotency_key="goal3-artifact-first").model_dump(mode="json"),
        )
        assert first.status_code == 202
        first_turn = first.json()["turn_id"]
        _wait_for(
            lambda: (transport.store.get_turn(first_turn) or {}).get("status")
            == "completed"
        )
        second = client.post(
            "/assistant/turns",
            json=_request(idempotency_key="goal3-artifact-second").model_dump(mode="json"),
        )
        assert second.status_code == 202
        second_turn = second.json()["turn_id"]
        _wait_for(
            lambda: (transport.store.get_turn(second_turn) or {}).get("status")
            == "completed"
        )

        stored = transport.store.get_turn(first_turn)
        assert stored is not None
        ready = [event for event in stored["events"] if event["type"] == "artifact_ready"]
        assert len(ready) == 2
        renderable = ready[0]["data"]
        assert renderable == {
            "artifact_id": "art-renderable-1",
            "kind": "step",
            "media_type": "model/step",
            "sha256": hashlib.sha256(coordinator.content).hexdigest(),
            "size_bytes": len(coordinator.content),
            "generation": "gen-renderable-1",
            "download_endpoint": (
                f"assistant/turns/{first_turn}/artifacts/art-renderable-1/sha256/"
                f"{hashlib.sha256(coordinator.content).hexdigest()}"
            ),
        }
        assert ready[1]["data"] == {
            "artifact_ids": ["art-report-1"],
            "generation": "gen-renderable-1",
        }
        assert "path" not in repr(ready).casefold()

        downloaded = client.get(f"/{renderable['download_endpoint']}")
        assert downloaded.status_code == 200
        assert downloaded.content == coordinator.content
        assert downloaded.headers["content-type"] == "model/step"
        assert downloaded.headers["cache-control"] == (
            "private, max-age=31536000, immutable"
        )
        assert downloaded.headers["etag"] == f'"sha256-{renderable["sha256"]}"'
        assert downloaded.headers["x-lattice-artifact-generation"] == (
            "gen-renderable-1"
        )

        wrong_hash = client.get(
            f"/assistant/turns/{first_turn}/artifacts/art-renderable-1/sha256/"
            f"{'0' * 64}"
        )
        assert wrong_hash.status_code == 404
        cross_turn = client.get(
            f"/assistant/turns/{second_turn}/artifacts/art-renderable-1/sha256/"
            f"{renderable['sha256']}"
        )
        assert cross_turn.status_code == 404

        coordinator.tampered = True
        tampered = client.get(f"/{renderable['download_endpoint']}")
        assert tampered.status_code == 409
        assert tampered.json()["error"]["code"] == "artifact_integrity_failed"


class CancelableGoal2:
    def __init__(self) -> None:
        self.turn_started = threading.Event()
        self.release_execution = threading.Event()
        self.was_canceled = threading.Event()
        self.cancel_calls: list[str] = []

    def start_turn(self, _text: str, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("observed start should be preferred")

    def start_turn_observed(
        self,
        _text: str,
        *,
        on_turn_started,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        on_turn_started("turn-goal2-cancel")
        self.turn_started.set()
        assert self.release_execution.wait(2)
        return {
            "turn_id": "turn-goal2-cancel",
            "conversation_id": "conv-cancel",
            "generation": "gen-cancel",
            "status": "canceled" if self.was_canceled.is_set() else "in_progress",
        }

    def replay_events(self, _turn_id: str, *, after_event_id=None):
        assert after_event_id is None
        return ()

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        self.cancel_calls.append(turn_id)
        self.was_canceled.set()
        self.release_execution.set()
        return {
            "turn_id": turn_id,
            "conversation_id": "conv-cancel",
            "generation": "gen-cancel",
            "status": "canceled",
        }


def test_goal2_adapter_cancel_waits_until_worker_cannot_publish_again():
    coordinator = CancelableGoal2()
    adapter = Goal2AssistantAdapter(coordinator, cancel_wait_seconds=1)
    events: list[str] = []

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        events.append(name)
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-cancel", _request(), ()), emit)
    assert coordinator.turn_started.wait(2)
    adapter.cancel_turn("api-turn-cancel")
    count_at_return = len(events)
    time.sleep(0.05)

    assert coordinator.cancel_calls == ["turn-goal2-cancel"]
    assert events[-1] == "canceled"
    assert len(events) == count_at_return


class BlockingCancelGoal2(CancelableGoal2):
    def __init__(self) -> None:
        super().__init__()
        self.release_cancel = threading.Event()

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        assert self.release_cancel.wait(2)
        return super().cancel_turn(turn_id)


def test_goal2_adapter_cancellation_timeout_fails_closed_until_real_quiescence():
    coordinator = BlockingCancelGoal2()
    adapter = Goal2AssistantAdapter(coordinator, cancel_wait_seconds=0.05)
    events: list[str] = []

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        events.append(name)
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-timeout", _request(), ()), emit)
    assert coordinator.turn_started.wait(2)
    with pytest.raises(TimeoutError, match="quiescent"):
        adapter.cancel_turn("api-turn-timeout")
    assert "canceled" not in events

    coordinator.release_cancel.set()
    _wait_for(lambda: events and events[-1] == "canceled")


class InvalidCancelOutcomeGoal2(CancelableGoal2):
    def __init__(self, cancel_outcome: dict[str, Any]) -> None:
        super().__init__()
        self.cancel_outcome = cancel_outcome

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        self.cancel_calls.append(turn_id)
        self.was_canceled.set()
        self.release_execution.set()
        return dict(self.cancel_outcome)


@pytest.mark.parametrize(
    "cancel_outcome",
    [
        {"turn_id": "turn-goal2-other", "status": "canceled"},
        {"turn_id": "turn-goal2-cancel", "status": "completed"},
    ],
)
def test_goal2_adapter_rejects_unbound_or_nonterminal_cancellation_outcomes(
    cancel_outcome: dict[str, Any],
):
    coordinator = InvalidCancelOutcomeGoal2(cancel_outcome)
    adapter = Goal2AssistantAdapter(coordinator, cancel_wait_seconds=1)
    events: list[str] = []

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        events.append(name)
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-invalid-cancel", _request(), ()), emit)
    assert coordinator.turn_started.wait(2)
    with pytest.raises(RuntimeError, match="failed safely"):
        adapter.cancel_turn("api-turn-invalid-cancel")

    assert coordinator.cancel_calls == ["turn-goal2-cancel"]
    assert events[-1] == "failed"
    assert "canceled" not in events


class ReplayRaceGoal2:
    def __init__(self) -> None:
        self.replay_started = threading.Event()
        self.release_replay = threading.Event()
        self.cancel_finished = threading.Event()

    def start_turn(self, _text: str, **_kwargs: Any) -> dict[str, Any]:
        return {
            "turn_id": "turn-goal2-replay-race",
            "conversation_id": "conv-replay-race",
            "generation": "gen-replay-race",
            "status": "in_progress",
        }

    def replay_events(self, _turn_id: str, *, after_event_id=None):
        assert after_event_id is None
        self.replay_started.set()
        assert self.release_replay.wait(2)
        return ()

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        outcome = {
            "turn_id": turn_id,
            "conversation_id": "conv-replay-race",
            "generation": "gen-replay-race",
            "status": "canceled",
        }
        self.cancel_finished.set()
        return outcome


def test_cancel_that_finishes_during_replay_cannot_be_overwritten_by_original_outcome():
    coordinator = ReplayRaceGoal2()
    adapter = Goal2AssistantAdapter(coordinator, cancel_wait_seconds=1)
    events: list[str] = []

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        events.append(name)
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-replay-race", _request(), ()), emit)
    assert coordinator.replay_started.wait(2)
    cancel_errors: list[Exception] = []

    def cancel() -> None:
        try:
            adapter.cancel_turn("api-turn-replay-race")
        except Exception as exc:  # pragma: no cover - asserted through the list
            cancel_errors.append(exc)

    cancel_thread = threading.Thread(target=cancel)
    cancel_thread.start()
    assert coordinator.cancel_finished.wait(2)
    coordinator.release_replay.set()
    cancel_thread.join(2)

    assert not cancel_thread.is_alive()
    assert cancel_errors == []
    assert events[-1] == "canceled"
    assert "failed" not in events


class SerializedGoal2:
    def __init__(self) -> None:
        self.first_started = threading.Event()
        self.release_first = threading.Event()
        self.calls = 0

    def start_turn(self, _text: str, **_kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        turn_id = f"turn-serialized-{self.calls}"
        if self.calls == 1:
            self.first_started.set()
            assert self.release_first.wait(2)
        return {
            "turn_id": turn_id,
            "conversation_id": "conv-serialized",
            "generation": f"gen-serialized-{self.calls}",
            "status": "completed",
            "verification_report": _verification_report(),
        }

    def replay_events(self, _turn_id: str, *, after_event_id=None):
        assert after_event_id is None
        return ()

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        return {"turn_id": turn_id, "status": "canceled"}


def test_queued_turn_can_cancel_without_waiting_for_unrelated_execution_lock_owner():
    coordinator = SerializedGoal2()
    adapter = Goal2AssistantAdapter(coordinator, cancel_wait_seconds=0.5)
    first_terminal = threading.Event()
    second_events: list[str] = []

    def first_emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        if name in {"completed", "failed", "canceled"}:
            first_terminal.set()
        return {"type": name}

    def second_emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        second_events.append(name)
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-first", _request(), ()), first_emit)
    assert coordinator.first_started.wait(2)
    adapter.launch_turn(CoordinatorTurn("api-turn-queued", _request(), ()), second_emit)
    adapter.cancel_turn("api-turn-queued")

    assert second_events[-1] == "canceled"
    assert coordinator.calls == 1
    coordinator.release_first.set()
    assert first_terminal.wait(2)


class PendingObservedCancelGoal2:
    def __init__(self) -> None:
        self.before_callback = threading.Event()
        self.allow_callback = threading.Event()
        self.cancel_seen = threading.Event()
        self.callback_returned_after_cancel = False

    def start_turn(self, _text: str, **_kwargs: Any) -> dict[str, Any]:
        raise AssertionError("observed start should be preferred")

    def start_turn_observed(
        self,
        _text: str,
        *,
        on_turn_started,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        self.before_callback.set()
        assert self.allow_callback.wait(2)
        on_turn_started("turn-pending-observed")
        self.callback_returned_after_cancel = self.cancel_seen.is_set()
        return {
            "turn_id": "turn-pending-observed",
            "conversation_id": "conv-pending-observed",
            "generation": "gen-pending-observed",
            "status": "canceled",
        }

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        self.cancel_seen.set()
        return {"turn_id": turn_id, "status": "canceled"}

    def replay_events(self, _turn_id: str, *, after_event_id=None):
        assert after_event_id is None
        return ()


def test_pending_cancel_is_confirmed_before_observed_start_callback_returns():
    coordinator = PendingObservedCancelGoal2()
    adapter = Goal2AssistantAdapter(coordinator, cancel_wait_seconds=1)
    events: list[str] = []
    cancel_errors: list[Exception] = []

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        events.append(name)
        return {"type": name}

    adapter.launch_turn(CoordinatorTurn("api-turn-pending", _request(), ()), emit)
    assert coordinator.before_callback.wait(2)

    def cancel() -> None:
        try:
            adapter.cancel_turn("api-turn-pending")
        except Exception as exc:  # pragma: no cover - asserted through the list
            cancel_errors.append(exc)

    cancel_thread = threading.Thread(target=cancel)
    cancel_thread.start()
    time.sleep(0.02)
    coordinator.allow_callback.set()
    cancel_thread.join(2)

    assert not cancel_thread.is_alive()
    assert cancel_errors == []
    assert coordinator.callback_returned_after_cancel is True
    assert events[-1] == "canceled"


class BlockedGoal2:
    def __init__(self) -> None:
        self.answers: list[tuple[str, str, Any, dict[str, Any]]] = []

    def start_turn(self, _text: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "turn_id": "turn-goal2-blocked",
            "conversation_id": kwargs["conversation_id"],
            "generation": "gen-goal2-blocked",
            "status": "blocked",
            "question_ids": ["question-load-case"],
        }

    def replay_events(self, turn_id: str, *, after_event_id=None):
        assert turn_id == "turn-goal2-blocked"
        return ()

    def clarification_questions(self, turn_id: str):
        assert turn_id == "turn-goal2-blocked"
        if self.answers:
            return ()
        return (
            {
                "clarification_id": "question-load-case",
                "prompt": "Which load case should govern the bracket?",
                "why_needed": "The load case determines the required section.",
                "options": ["static", "cyclic"],
                "accepted_units": [],
            },
        )

    def answer_clarification(
        self,
        turn_id: str,
        question_id: str,
        value: Any,
        *,
        provenance: dict[str, Any],
    ) -> dict[str, Any]:
        self.answers.append((turn_id, question_id, value, provenance))
        return {
            "turn_id": turn_id,
            "conversation_id": "conv-goal2-blocked",
            "generation": "gen-goal2-resumed",
            "status": "completed",
            "artifact_ids": [],
            "evidence_ids": [],
            "validation_ids": [],
            "message": "Applied the static load case and completed the design.",
            "verification_report": _verification_report(),
        }

    def cancel_turn(self, turn_id: str) -> dict[str, Any]:
        return {"turn_id": turn_id, "status": "canceled"}


class TrackingAdmission:
    def __init__(self) -> None:
        self.pending: set[str] = set()
        self.bound: set[str] = set()

    def admit_turn(self, request, _principal):
        self.pending.add(request.idempotency_key)
        return AdmissionDecision(accepted=True)

    def bind_turn(self, request, _principal, turn_id):
        self.pending.discard(request.idempotency_key)
        self.bound.add(turn_id)

    def release_request(self, request, _principal):
        self.pending.discard(request.idempotency_key)

    def release_turn(self, turn_id):
        self.bound.discard(turn_id)

    @property
    def outstanding(self) -> int:
        return len(self.pending) + len(self.bound)


def test_blocked_goal2_turn_releases_capacity_and_resumes_idempotently(tmp_path: Path):
    admission = TrackingAdmission()
    coordinator = BlockedGoal2()
    transport = AssistantTransport(
        tmp_path / "assistant.json",
        coordinator=Goal2AssistantAdapter(coordinator),
        admission=admission,
    )
    app = FastAPI()
    app.include_router(transport.router)

    with TestClient(app) as client:
        capabilities = client.get("/assistant/capabilities").json()["assistant"]
        assert capabilities["available"] is True
        assert capabilities["reason_code"] is None
        assert capabilities["clarification_resume"] is True
        assert capabilities["history_run_binding"] is False
        created = client.post(
            "/assistant/turns",
            json=_request(
                idempotency_key="goal3-blocked-request",
            ).model_dump(mode="json"),
        )
        assert created.status_code == 202
        turn_id = created.json()["turn_id"]
        _wait_for(
            lambda: (transport.store.get_turn(turn_id) or {}).get("status")
            == "clarification_required"
        )

        assert admission.outstanding == 0
        answer = {
            "protocol_version": ASSISTANT_PROTOCOL_VERSION,
            "idempotency_key": "goal3-clarification-answer-1",
            "clarification_id": "question-load-case",
            "answer": "static",
        }
        resumed = client.post(
            f"/assistant/turns/{turn_id}/clarifications",
            json=answer,
        )
        assert resumed.status_code == 202
        assert resumed.json()["idempotent_replay"] is False
        _wait_for(
            lambda: (transport.store.get_turn(turn_id) or {}).get("status")
            == "completed"
        )
        replayed = client.post(
            f"/assistant/turns/{turn_id}/clarifications",
            json=answer,
        )
        assert replayed.status_code == 202
        assert replayed.json()["idempotent_replay"] is True
        conflict = client.post(
            f"/assistant/turns/{turn_id}/clarifications",
            json={**answer, "answer": "cyclic"},
        )
        assert conflict.status_code == 409

    turn = transport.store.get_turn(turn_id)
    assert turn is not None
    assert [event["type"] for event in turn["events"]] == [
        "accepted",
        "planning",
        "clarification_required",
        "clarification_submitted",
        "validation",
        "turn_status",
        "completed",
    ]
    clarification = turn["events"][2]["data"]["clarifications"][0]
    assert clarification == {
        "clarification_id": "question-load-case",
        "prompt": "Which load case should govern the bracket?",
        "why_needed": "The load case determines the required section.",
        "options": ["static", "cyclic"],
        "accepted_units": [],
        "input_kind": "choice",
    }
    assert coordinator.answers == [
        (
            "turn-goal2-blocked",
            "question-load-case",
            "static",
            {"actor": "owner", "source": "native_assistant"},
        )
    ]
    assert admission.outstanding == 0


@dataclass(frozen=True)
class Goal8Result:
    title: str
    canonical_url: str
    domain: str
    source: str
    snippet: str
    publication_time: str | None
    request_id: str

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class Goal8Response:
    query: str
    request_id: str
    retrieval_time: str
    results: tuple[Goal8Result, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "request_id": self.request_id,
            "retrieval_time": self.retrieval_time,
            "results": [item.to_dict() for item in self.results],
        }


class Goal8SearchClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, str | None]] = []

    def search(self, query: str, *, count: int = 10, request_id: str | None = None):
        self.calls.append((query, count, request_id))
        return Goal8Response(
            query,
            request_id or "generated",
            "2026-07-16T12:00:00Z",
            (
                Goal8Result(
                    "Current source",
                    "https://docs.example.com/current",
                    "docs.example.com",
                    "Example",
                    "Current bounded excerpt.",
                    "2026-07-15",
                    request_id or "generated",
                ),
                Goal8Result(
                    "Old source",
                    "https://other.example.net/old",
                    "other.example.net",
                    "Other",
                    "Old excerpt.",
                    "2020-01-01",
                    request_id or "generated",
                ),
            ),
        )


def test_goal8_search_adapter_is_async_typed_and_keeps_reader_unavailable():
    client = Goal8SearchClient()
    adapter = SafeResearchSearchAdapter(
        client,
        clock=lambda: datetime(2026, 7, 16, 12, tzinfo=UTC),
    )

    response = asyncio.run(
        adapter.search(
            "fastener guidance",
            2,
            ("example.com",),
            "week",
            "research-goal8",
        )
    )

    assert client.calls == [("fastener guidance", 2, "research-goal8")]
    assert response.request_id == "research-goal8"
    assert [item.canonical_url for item in response.results] == [
        "https://docs.example.com/current"
    ]
    assert response.response_bytes > len("Current bounded excerpt.")
    assert adapter.search_available is True
    assert adapter.read_available is False


class PublicResolver:
    async def __call__(self, _host: str, _port: int):
        return ("93.184.216.34",)


def _research_body() -> dict[str, Any]:
    return {
        "protocol_version": ASSISTANT_PROTOCOL_VERSION,
        "query": "fastener guidance",
        "count": 2,
        "domain_filters": ["example.com"],
        "recency": "week",
        "request_id": "research-goal8",
    }


def test_search_only_gateway_reports_capabilities_and_blocks_read_before_provider_call(
    tmp_path: Path,
):
    provider = SafeResearchSearchAdapter(
        Goal8SearchClient(),
        clock=lambda: datetime(2026, 7, 16, 12, tzinfo=UTC),
    )
    gateway = ResearchGateway(
        provider,
        resolver=PublicResolver(),
        clock=lambda: datetime(2026, 7, 16, 12, tzinfo=UTC),
    )
    transport = AssistantTransport(tmp_path / "assistant.json", research_gateway=gateway)
    app = FastAPI()
    app.include_router(transport.router)

    with TestClient(app) as client:
        capabilities = client.get("/assistant/capabilities")
        searched = client.post("/assistant/search", json=_research_body())
        read = client.post(
            "/assistant/read",
            json={
                "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                "url": "https://docs.example.com/current",
                "request_id": "read-goal8",
            },
        )

    assert capabilities.json()["research"] == {"search": True, "read": False}
    assert searched.status_code == 200, searched.text
    assert read.status_code == 503
    assert read.json()["error"]["capability"] == "research_read"


def test_default_composition_is_keyless_unavailable_and_keyed_factories_are_lazy():
    coordinator_calls = 0
    search_calls = 0

    def coordinator_factory(_zai_api_key: str, _cerebras_api_key: str):
        nonlocal coordinator_calls
        coordinator_calls += 1
        return CompletingGoal2()

    def search_factory(_api_key: str):
        nonlocal search_calls
        search_calls += 1
        return Goal8SearchClient()

    keyless = compose_default_services(
        environ={},
        coordinator_factory=coordinator_factory,
        search_client_factory=search_factory,
    )
    assert keyless.coordinator is None
    assert keyless.research_gateway.search_available is False
    assert keyless.research_gateway.read_available is False
    assert (coordinator_calls, search_calls) == (0, 0)

    zai_only = compose_default_services(
        environ={"ZAI_API_KEY": "test-value"},
        coordinator_factory=coordinator_factory,
        search_client_factory=search_factory,
    )
    assert zai_only.coordinator is None
    assert zai_only.research_gateway.search_available is True
    assert (coordinator_calls, search_calls) == (0, 0)

    keyed = compose_default_services(
        environ={
            "ZAI_API_KEY": "test-value",
            "CEREBRAS_API_KEY": "cerebras-test-key-placeholder",
        },
        coordinator_factory=coordinator_factory,
        search_client_factory=search_factory,
    )
    assert keyed.coordinator is not None
    assert keyed.research_gateway.search_available is True
    assert keyed.research_gateway.read_available is False
    assert (coordinator_calls, search_calls) == (0, 0)

    terminal = threading.Event()

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        if name in {"completed", "failed", "canceled"}:
            terminal.set()
        return {"type": name}

    keyed.coordinator.launch_turn(
        CoordinatorTurn("api-turn-lazy", _request(), ()),
        emit,
    )
    assert terminal.wait(2)
    assert (coordinator_calls, search_calls) == (1, 0)

    provider = keyed.research_gateway._provider
    assert provider is not None
    asyncio.run(
        provider.search(
            "fastener guidance",
            2,
            (),
            None,
            "research-lazy",
        )
    )
    assert (coordinator_calls, search_calls) == (1, 1)


def test_main_default_hook_installs_lazy_keyed_factories_without_calling_them():
    from api import main

    coordinator_calls = 0
    search_calls = 0

    def coordinator_factory(_zai_api_key: str, _cerebras_api_key: str):
        nonlocal coordinator_calls
        coordinator_calls += 1
        return CompletingGoal2()

    def search_factory(_api_key: str):
        nonlocal search_calls
        search_calls += 1
        return Goal8SearchClient()

    previous_coordinator = main.ASSISTANT_TRANSPORT.coordinator
    previous_gateway = main.ASSISTANT_TRANSPORT.research_gateway
    previous_services = main._DEFAULT_ASSISTANT_SERVICES
    try:
        services = main.configure_default_assistant_services(
            coordinator_factory=coordinator_factory,
            search_client_factory=search_factory,
            environ={
                "ZAI_API_KEY": "test-value",
                "CEREBRAS_API_KEY": "cerebras-test-key-placeholder",
            },
        )

        assert main.ASSISTANT_TRANSPORT.coordinator is services.coordinator
        assert main.ASSISTANT_TRANSPORT.research_gateway is services.research_gateway
        assert main.ASSISTANT_TRANSPORT._capabilities()["research"] == {
            "search": True,
            "read": False,
        }
        assert main.ASSISTANT_TRANSPORT._capabilities()["assistant"][
            "generated_cad"
        ] == {
            "available": False,
            "configured": True,
            "containment_available": False,
            "experimental": False,
            "opt_in_prefix": None,
            "reason_code": "generated_cad_coordinator_not_initialized",
            "scope": "project_local_generated_engineering_code",
            "standard_fallback": True,
        }
        assert (coordinator_calls, search_calls) == (0, 0)
    finally:
        main.ASSISTANT_TRANSPORT.set_coordinator(previous_coordinator)
        main.ASSISTANT_TRANSPORT.set_research_gateway(previous_gateway)
        main._DEFAULT_ASSISTANT_SERVICES = previous_services


def test_attachment_mapping_exposes_hash_metadata_without_content_or_paths():
    content = b"bounded attachment bytes"
    digest = hashlib.sha256(content).hexdigest()
    request = _request(
        attachments=[
            {
                "attachment_id": digest,
                "sha256": digest,
                "display_filename": "brief.txt",
                "media_type": "text/plain",
                "size_bytes": len(content),
                "kind": "untrusted_document",
            }
        ]
    )
    coordinator = CompletingGoal2()
    adapter = Goal2AssistantAdapter(coordinator)
    terminal = threading.Event()

    def emit(event_type, _data=None):
        name = AssistantEventType(event_type).value
        if name in {"completed", "failed", "canceled"}:
            terminal.set()
        return {"type": name}

    adapter.launch_turn(
        CoordinatorTurn(
            "api-turn-attachment",
            request,
            (
                CoordinatorAttachment(
                    ref=request.attachments[0],
                    content=content,
                    untrusted_text="attachment text",
                ),
            ),
        ),
        emit,
    )
    assert terminal.wait(2)
    mapped = coordinator.calls[0]["attachments"][0]
    assert mapped["sha256"] == digest
    assert mapped["provenance"]["untrusted_text_sha256"] == hashlib.sha256(
        b"attachment text"
    ).hexdigest()
    assert "content" not in mapped
    assert mapped["name"] == "brief.txt"
    assert set(mapped["provenance"]) == {
        "kind",
        "source",
        "untrusted_text_sha256",
    }
