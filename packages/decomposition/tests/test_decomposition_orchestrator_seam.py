from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import agent_orchestrator.coordinator as coordinator_module
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from decomposition import DecompositionEngine, NodeStatus, continue_decomposition_turn


_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("decomposition must not execute an unverified tool plan")


class _Router:
    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("decomposition is deterministic and needs no model call")


class _Authorer:
    def author(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the decomposition seam runs before full-plan authoring")


class _Executor:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the decomposition seam runs before full-plan execution")


def _registry() -> CapabilityRegistry:
    return CapabilityRegistry(
        [
            ProviderDescriptor(
                protocol_version=1,
                provider_id="provider.decomposition-fixture",
                tool_id="fixture.read",
                version="1.0.0",
                description="Construction-only descriptor for the coordinator fixture.",
                input_schema=_SCHEMA,
                output_schema=_SCHEMA,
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


class _DecompositionSeamCoordinator(AssistantCoordinator):
    """The exact full-plan seam used by production physical-design turns."""

    def __init__(self, state_root: Path) -> None:
        super().__init__(
            state_root,
            registry=_registry(),
            runtime=_Runtime(),
            router=_Router(),
            build_plan_authorer=_Authorer(),
            build_plan_executor=_Executor(),
            max_repair_attempts=0,
        )
        self.engine = DecompositionEngine()

    def _continue_full_plan_turn(
        self,
        turn_id: str,
        settings: object,
        cancellation: object,
    ):
        return continue_decomposition_turn(
            self,
            turn_id,
            settings,
            cancellation,
            engine=self.engine,
        )


def test_real_brief_reaches_decomposition_through_coordinator_start_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # coordinator.py currently terminalizes taxonomy gaps before the full-plan seam.
    # For this seam-level integration test, let the real start_turn path dispatch.
    monkeypatch.setattr(
        coordinator_module,
        "_clarification_preflight_decision",
        lambda *_args, **_kwargs: "PROCEED",
    )
    coordinator = _DecompositionSeamCoordinator(tmp_path / "coordinator")

    outcome = coordinator.start_turn("make me a plane engine")

    assert outcome.status == "unsupported"
    persisted = coordinator._user_turn(outcome.turn_id).orchestration[
        "decomposition_result"
    ]
    assert persisted["root"]["status"] == NodeStatus.DECOMPOSED.value
    assert persisted["summary"]["built_and_verified"] == 0
    assert persisted["summary"]["needs_input"] == 2
    assert persisted["summary"]["refused_unverifiable"] == 6
    assert "functional engine core" in outcome.message
    assert "no metrology for aerofoil section laws" in outcome.message
    assert "no thermodynamic or combustion domain basis" in outcome.message
    assert "Summary: 0 built and verified, 2 awaiting input, 6 refused." in outcome.message
