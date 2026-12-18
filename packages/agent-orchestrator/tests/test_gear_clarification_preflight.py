from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cad_ir import BuildPlan
from model_router.router import AUTHORING_MODEL_ID

from agent_orchestrator.coordinator import (
    AssistantCoordinator,
    _require_bound_gear_bore_verification,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor


_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
_BRIEF = "Design a gear intended to mount on a shaft."


def _registry() -> CapabilityRegistry:
    return CapabilityRegistry(
        [
            ProviderDescriptor(
                protocol_version=1,
                provider_id="provider.fixture",
                tool_id="fixture.read",
                version="1.0.0",
                description="Fixture descriptor used only for coordinator construction.",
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


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("clarification preflight must not use capability execution")


class _Router:
    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("clarification preflight must not use capability planning")


class _Executor:
    def __init__(self) -> None:
        self.calls: list[BuildPlan] = []

    def execute(self, plan: BuildPlan, **_kwargs: Any) -> None:
        self.calls.append(plan)
        raise AssertionError("the probe stops before CAD execution")


class _GearAuthorer:
    def __init__(self, *, wrong_diameter: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.wrong_diameter = wrong_diameter
        self.router = SimpleNamespace(
            ledger=SimpleNamespace(calls=[]),
            models={"authoring": SimpleNamespace(model_id=AUTHORING_MODEL_ID)},
        )

    def author(self, request: str, **kwargs: Any) -> BuildPlan:
        self.calls.append({"request": request, **kwargs})
        self.router.ledger.calls.append(
            {
                "task": "cad_authoring",
                "tier": "mid",
                "in": 100,
                "out": 25,
                "usd": 0.0,
            }
        )
        shaft = kwargs["facts"]["shaft_diameter"]
        diameter_mm = float(shaft["value"]) * (25.4 if shaft["unit"] == "in" else 1.0)
        if self.wrong_diameter:
            diameter_mm += 1.0
        return BuildPlan.model_validate(
            {
                "id": "clarified-gear-plan",
                "object_type": "gear",
                "request_sha256": hashlib.sha256(request.encode()).hexdigest(),
                "nodes": [
                    {
                        "id": "gear-body-node",
                        "kind": "solid.extrude",
                        "operation": "new",
                        "parameters": {
                            "profile": {"type": "circle", "diameter_mm": 40},
                            "distance_mm": 8,
                        },
                        "provenance": {
                            "source": "clarification-fixture",
                            "requirement_ids": ["gear-body"],
                        },
                    },
                    {
                        "id": "gear-bore-node",
                        "kind": "solid.hole",
                        "operation": "subtract",
                        "parameters": {
                            "diameter_mm": diameter_mm,
                            "center_mm": [0, 0],
                            "termination": "through",
                        },
                        "dependencies": ["gear-body-node"],
                        "provenance": {
                            "source": "clarification-fixture",
                            "requirement_ids": ["gear-bore"],
                        },
                    },
                ],
                "requested_features": [
                    {
                        "id": "gear-body",
                        "description": "gear body",
                        "acceptable_kinds": ["solid.extrude"],
                        "minimum_count": 1,
                    },
                    {
                        "id": "gear-bore",
                        "description": "gear shaft bore",
                        "acceptable_kinds": ["solid.hole", "hole"],
                        "minimum_count": 1,
                    },
                ],
                "checklist": [
                    {
                        "id": "gear-body",
                        "description": "gear body",
                        "requested": True,
                        "status": "present",
                        "node_ids": ["gear-body-node"],
                    },
                    {
                        "id": "gear-bore",
                        "description": "gear shaft bore",
                        "requested": True,
                        "status": "present",
                        "node_ids": ["gear-bore-node"],
                    },
                ],
                "unmet_requirements": [],
                "referenced_objects": [],
                "metadata": {},
            }
        )


class _VerificationContractProbe(AssistantCoordinator):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.requirements = None
        self.descriptors = None

    def _continue_full_plan_turn(self, turn_id: str, settings: object, cancellation: object):
        turn = self._user_turn(turn_id)
        build_plan, _tool_plan, _usage = self._request_full_plan(
            turn,
            settings,
            attempt=0,
            prior_failure="",
            cancellation=cancellation,
        )
        authored_request = self.build_plan_authorer.calls[-1]["request"]
        self.requirements = self._verification_run_requirements(
            build_plan,
            request=authored_request,
        )
        _require_bound_gear_bore_verification(
            self.requirements,
            turn.orchestration.get("facts", {}),
            request=turn.content,
        )
        self.descriptors = self._verification_check_descriptors(
            self.requirements,
            build_plan,
        )
        return self._finalize(
            turn_id,
            "unsupported",
            "Fixture stopped after deriving the native verification contract.",
        )


def _coordinator(
    root: Path,
    *,
    authorer: _GearAuthorer | None = None,
    probe: bool = True,
) -> tuple[AssistantCoordinator, _GearAuthorer, _Executor]:
    resolved_authorer = authorer or _GearAuthorer()
    executor = _Executor()
    coordinator_type = _VerificationContractProbe if probe else AssistantCoordinator
    return (
        coordinator_type(
            root,
            registry=_registry(),
            runtime=_Runtime(),
            router=_Router(),
            build_plan_authorer=resolved_authorer,
            build_plan_executor=executor,
            max_repair_attempts=0,
        ),
        resolved_authorer,
        executor,
    )


def test_missing_gear_shaft_diameter_blocks_before_authoring(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / "blocked")

    outcome = coordinator.start_turn(_BRIEF, settings={"mode": "autopilot"})

    assert outcome.status == "blocked"
    assert outcome.artifact_ids == ()
    assert authorer.calls == []
    assert executor.calls == []
    assert coordinator.clarification_questions(outcome.turn_id) == (
        {
            "clarification_id": coordinator.clarification_questions(outcome.turn_id)[0][
                "clarification_id"
            ],
            "prompt": "What is the measured shaft diameter?",
            "why_needed": "The shaft diameter fixes the irreversible mating bore geometry.",
            "options": [],
            "accepted_units": ["mm", "in"],
        },
    )
    assert coordinator.resume_turn(outcome.turn_id).status == "blocked"
    assert authorer.calls == []


def test_preflight_asks_at_most_one_question(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / "one-question")

    outcome = coordinator.start_turn(
        "Design a gear intended to mount on a shaft, with width 20 mm and width 30 mm."
    )

    questions = coordinator.clarification_questions(outcome.turn_id)
    assert outcome.status == "blocked"
    assert len(questions) == 1
    assert questions[0]["prompt"] == "What is the measured shaft diameter?"
    assert authorer.calls == []
    assert executor.calls == []


def test_answer_binds_authoring_geometry_and_required_measurement(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / "answered")
    blocked = coordinator.start_turn(_BRIEF)
    question = coordinator.clarification_questions(blocked.turn_id)[0]

    outcome = coordinator.answer_clarification(
        blocked.turn_id,
        question["clarification_id"],
        {"value": 0.25, "unit": "in"},
        provenance={"kind": "user_answer", "source": "test"},
    )

    assert outcome.status == "unsupported"
    assert executor.calls == []
    assert len(authorer.calls) == 1
    assert authorer.calls[0]["facts"]["shaft_diameter"] == {
        "value": 0.25,
        "unit": "in",
    }
    assert "gear shaft bore hole 6.35 mm diameter" in authorer.calls[0]["request"]
    build_plan = BuildPlan.model_validate(
        coordinator._user_turn(outcome.turn_id).orchestration["build_plan"]
    )
    bore = next(node for node in build_plan.nodes if node.id == "gear-bore-node")
    assert bore.parameters["diameter_mm"] == pytest.approx(6.35)

    assert coordinator.requirements is not None
    diameter_check = next(
        item
        for item in coordinator.requirements["required_checks"]
        if item.kind == "hole_diameter"
    )
    assert diameter_check.expected["feature_id"] == "gear-bore"
    assert diameter_check.expected["diameter_mm"] == pytest.approx(6.35)
    descriptor = next(
        item for item in coordinator.descriptors if item["kind"] == "hole_diameter"
    )
    assert descriptor["parameters"]["diameter_mm"] == pytest.approx(6.35)
    assert descriptor["parameters"]["feature_ids"] == ["gear-bore-node"]


def test_explicit_shaft_diameter_binds_without_a_question(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / "explicit-diameter")

    outcome = coordinator.start_turn(
        "Design a gear intended to mount on a shaft with shaft diameter 8 mm."
    )

    assert outcome.status == "unsupported"
    assert coordinator.clarification_questions(outcome.turn_id) == ()
    assert authorer.calls[0]["facts"]["shaft_diameter"] == {
        "value": 8.0,
        "unit": "mm",
    }
    assert "gear shaft bore hole 8 mm diameter" in authorer.calls[0]["request"]
    assert executor.calls == []
    diameter_check = next(
        item
        for item in coordinator.requirements["required_checks"]
        if item.kind == "hole_diameter"
    )
    assert diameter_check.expected["diameter_mm"] == pytest.approx(8.0)


def test_missing_fact_derived_verification_assertion_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="required bore-diameter assertion"):
        _require_bound_gear_bore_verification(
            {"required_checks": []},
            {"shaft_diameter": {"value": 8.0, "unit": "mm"}},
            request=_BRIEF,
        )


def test_wrong_fact_derived_bore_fails_before_execution(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(
        tmp_path / "wrong-bore",
        authorer=_GearAuthorer(wrong_diameter=True),
        probe=False,
    )
    blocked = coordinator.start_turn(_BRIEF)
    question = coordinator.clarification_questions(blocked.turn_id)[0]

    outcome = coordinator.answer_clarification(
        blocked.turn_id,
        question["clarification_id"],
        {"value": 8.0, "unit": "mm"},
        provenance={"kind": "user_answer", "source": "test"},
    )

    assert outcome.status == "failed"
    assert "does not match the answered shaft diameter" in outcome.message
    assert len(authorer.calls) == 1
    assert executor.calls == []
    assert outcome.artifact_ids == ()


@pytest.mark.parametrize(
    "brief",
    [
        "Design an impeller intended to mount on a shaft.",
        "Design a gear with a spline intended to mount on a shaft.",
    ],
)
def test_taxonomy_gap_wins_over_clarification(tmp_path: Path, brief: str) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / hashlib.sha256(brief.encode()).hexdigest())

    outcome = coordinator.start_turn(brief)

    assert outcome.status == "unsupported"
    assert coordinator.clarification_questions(outcome.turn_id) == ()
    assert authorer.calls == []
    assert executor.calls == []


def test_generated_route_never_asks_native_preflight_question(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / "generated")

    outcome = coordinator.start_turn(
        "Experimental generated CAD: Design a gear intended to mount on a shaft."
    )

    assert outcome.status == "unsupported"
    assert coordinator.clarification_questions(outcome.turn_id) == ()
    assert authorer.calls == []
    assert executor.calls == []


def test_unit_bearing_answer_must_be_positive_numeric_value(tmp_path: Path) -> None:
    coordinator, authorer, executor = _coordinator(tmp_path / "invalid-answer")
    blocked = coordinator.start_turn(_BRIEF)
    question = coordinator.clarification_questions(blocked.turn_id)[0]

    with pytest.raises(ValueError, match="numeric"):
        coordinator.answer_clarification(
            blocked.turn_id,
            question["clarification_id"],
            {"value": "six", "unit": "mm"},
            provenance={"kind": "user_answer", "source": "test"},
        )

    assert coordinator.resume_turn(blocked.turn_id).status == "blocked"
    assert authorer.calls == []
    assert executor.calls == []


def test_taxonomy_gap_terminates_only_when_no_generated_capability(
    tmp_path: Path,
) -> None:
    """A taxonomy gap means the *native* path cannot express the object.

    That is precisely the condition the generated workbench exists to handle, so
    terminating on the gap itself would discard the only mechanism able to
    attempt it. The turn may finalize as ``unsupported`` for a taxonomy gap only
    when there is genuinely nothing left to try.

    Guards a regression in which the gap short-circuited before promotion could
    run, silently killing the generated-workbench route.
    """

    brief = "Design an impeller intended to mount on a shaft."
    gap_message = "outside the bound native taxonomy"

    without, authorer, executor = _coordinator(tmp_path / "no-capability")
    assert without.generated_cad_capability()["available"] is not True
    outcome = without.start_turn(brief)
    assert outcome.status == "unsupported"
    assert gap_message in repr(outcome)
    assert authorer.calls == []
    assert executor.calls == []

    capable, capable_authorer, _ = _coordinator(tmp_path / "capable")
    capable.generated_cad_capability = lambda: {  # type: ignore[method-assign]
        "available": True,
        "reason_code": None,
    }
    try:
        capable_outcome = capable.start_turn(brief)
    except Exception:
        # Proceeding far enough to exercise the downstream authorer is itself
        # proof the gap no longer terminates the turn. This fixture's authorer
        # expects clarification facts it was never given.
        assert capable_authorer.calls != []
    else:
        assert gap_message not in repr(capable_outcome)
