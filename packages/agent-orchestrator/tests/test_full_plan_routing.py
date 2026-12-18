from __future__ import annotations

import hashlib

import pytest

from agent_orchestrator.coordinator import (
    AssistantCoordinator,
    _requests_physical_part,
    _routes_to_full_plan,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from model_router.router import ProviderToolCall, ProviderToolTurn


_ARTIFACT_HASH = hashlib.sha256(b"full-plan-routing-test").hexdigest()
_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


class _LegacyRouter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def call_tool_turn(
        self,
        task,
        _messages,
        _tools,
        *,
        allowed_tool_ids,
        attempt,
        max_tokens,
        max_tool_calls,
    ):
        self.calls.append(task)
        assert "solid.extrude" in allowed_tool_ids
        assert attempt == 0
        assert max_tokens > 0
        assert max_tool_calls > 0
        return ProviderToolTurn(
            "",
            (
                ProviderToolCall(
                    call_id=f"legacy-call-{len(self.calls)}",
                    tool_id="solid.extrude",
                    arguments={},
                    idempotency_key=f"legacy-key-{len(self.calls)}",
                ),
            ),
            input_tokens=1,
            output_tokens=1,
        )


class _Runtime:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def execute(self, call, *, generation, approved_tool_ids, cancelled):
        self.calls.append(call.tool_id)
        return {
            "output": {},
            "artifacts": [
                {
                    "id": f"legacy-artifact-{len(self.calls)}",
                    "kind": "step",
                    "media_type": "model/step",
                    "sha256": _ARTIFACT_HASH,
                    "size_bytes": 64,
                    "generation": generation,
                }
            ],
            "events": [],
        }


class _UnusedAuthorer:
    def author(self, *_args, **_kwargs):
        raise AssertionError("routing probe replaces full-plan authoring")


class _UnusedExecutor:
    def execute(self, *_args, **_kwargs):
        raise AssertionError("routing probe replaces full-plan execution")


class _RoutingCoordinator(AssistantCoordinator):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.full_plan_requests: list[str] = []

    def _continue_full_plan_turn(self, turn_id, _settings, _cancellation):
        self.full_plan_requests.append(self._user_turn(turn_id).content)
        return self.cancel_turn(turn_id)


def _coordinator(tmp_path, *, full_plan: bool = True):
    descriptor = ProviderDescriptor(
        protocol_version=1,
        provider_id="provider.solid",
        tool_id="solid.extrude",
        version="1.0.0",
        description="Legacy solid planner probe",
        input_schema=_SCHEMA,
        output_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        category="solid_feature",
        risk_class="mutation",
        required_containment="contained",
        required_capabilities=(),
        produced_artifact_types=("step",),
        required_evidence=(),
        timeout_seconds=10,
        cancellation_behavior="cooperative",
    )
    router = _LegacyRouter()
    runtime = _Runtime()
    full_plan_kwargs = (
        {
            "build_plan_authorer": _UnusedAuthorer(),
            "build_plan_executor": _UnusedExecutor(),
        }
        if full_plan
        else {}
    )
    coordinator = _RoutingCoordinator(
        tmp_path,
        registry=CapabilityRegistry([descriptor]),
        runtime=runtime,
        router=router,
        max_repair_attempts=0,
        **full_plan_kwargs,
    )
    return coordinator, router, runtime


@pytest.mark.parametrize(
    "brief",
    [
        "Create a 120x90x5 mm rectangular mounting plate with four corner holes",
        "Design a wall-mount shelf bracket with two mounting holes",
        "gear with 24 teeth",
        "threaded jar lid",
        "hex vent panel",
    ],
)
def test_solid_geometry_briefs_take_full_plan_route(tmp_path, brief) -> None:
    coordinator, router, runtime = _coordinator(tmp_path)

    outcome = coordinator.start_turn(brief)

    assert _requests_physical_part(brief)
    assert _routes_to_full_plan(brief, has_existing_document=False)
    assert coordinator.full_plan_requests == [brief]
    assert router.calls == []
    assert runtime.calls == []
    assert outcome.status == "canceled"


@pytest.mark.parametrize(
    "brief",
    [
        "Explain fatigue failure in steel.",
        "Research current ISO fastener standards.",
        "Hello, how are you?",
        "Why does a fillet reduce stress in a part?",
        "The part has a 5 mm hole.",
    ],
)
def test_non_design_knowledge_and_chat_do_not_spend_full_plan_authoring(
    tmp_path,
    brief,
) -> None:
    coordinator, _router, _runtime = _coordinator(tmp_path)

    coordinator.start_turn(brief)

    assert _requests_physical_part(brief) is False
    assert _routes_to_full_plan(brief, has_existing_document=False) is False
    assert coordinator.full_plan_requests == []


@pytest.mark.parametrize(
    ("brief", "facts"),
    [
        (
            "sketch a 2D outline of a bracket",
            {
                "mounting_interfaces": "two face mounts",
                "load_case": "light static load",
                "manufacturing_process": "laser cut",
            },
        ),
        ("Measure the pitch diameter of this gear", {}),
        ("Inspect the gear for interference", {}),
        ("Create a revolute joint for the existing assembly", {}),
    ],
)
def test_sketch_and_inspection_only_requests_stay_on_legacy_route(
    tmp_path, brief, facts
) -> None:
    coordinator, router, runtime = _coordinator(tmp_path)

    outcome = coordinator.start_turn(brief, facts=facts)

    assert not _requests_physical_part(brief)
    assert not _routes_to_full_plan(brief, has_existing_document=False)
    assert coordinator.full_plan_requests == []
    assert router.calls == ["layout_proposal"]
    assert runtime.calls == ["solid.extrude"]
    assert outcome.status == "completed"


def test_existing_document_edit_stays_legacy_without_downgrading_new_followup(
    tmp_path,
) -> None:
    coordinator, router, runtime = _coordinator(tmp_path)
    parent = coordinator.start_turn("gear with 24 teeth")
    parent_turn = coordinator.store.load(parent.turn_id)

    edit = "Make the gear 10 mm thicker"
    edit_outcome = coordinator.start_turn(
        edit,
        conversation_id=parent_turn.conversation,
        parent_turn_id=parent.turn_id,
    )
    followup = "threaded jar lid"
    followup_outcome = coordinator.start_turn(
        followup,
        conversation_id=parent_turn.conversation,
        parent_turn_id=parent.turn_id,
    )

    assert _requests_physical_part(edit)
    assert not _routes_to_full_plan(edit, has_existing_document=True)
    assert _routes_to_full_plan(followup, has_existing_document=True)
    assert coordinator.full_plan_requests == ["gear with 24 teeth", followup]
    assert router.calls == ["layout_proposal"]
    assert runtime.calls == ["solid.extrude"]
    assert edit_outcome.status == "completed"
    assert followup_outcome.status == "canceled"


def test_full_plan_route_requires_configured_authorer_and_executor(tmp_path) -> None:
    coordinator, router, runtime = _coordinator(tmp_path, full_plan=False)

    outcome = coordinator.start_turn("hex vent panel")

    assert coordinator.full_plan_requests == []
    assert router.calls == ["layout_proposal"]
    assert runtime.calls == ["solid.extrude"]
    assert outcome.status == "completed"

    with pytest.raises(
        ValueError,
        match="full-plan authorer and executor must be configured together",
    ):
        _RoutingCoordinator(
            tmp_path / "misconfigured",
            registry=coordinator.registry,
            runtime=runtime,
            router=router,
            build_plan_authorer=_UnusedAuthorer(),
        )
