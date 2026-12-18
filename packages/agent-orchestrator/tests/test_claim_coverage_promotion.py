from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any

from agent_orchestrator.cad_verification import (
    _evaluate_check,
    derive_artifact_verification_requirements,
)
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.full_plan import (
    FullPlanAuthorer,
    _WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN,
    uncovered_native_quantitative_claims,
    uncovered_quantitative_claims,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from model_router.router import ProviderToolCall, ProviderToolTurn


IMPELLER_BRIEF = (
    "Create a 12-blade radial impeller as a single continuous solid: 80 mm outer "
    "diameter, 10 mm central bore, 6 mm blade height, blades with a sweep angle "
    "of 25 degrees from radial, on a 4 mm thick backplate."
)
BRACKET_BRIEF = (
    "Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall "
    "by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole "
    "center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm "
    "wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular "
    "gussets between shelf and back plate. Produce verified STEP and STL geometry."
)
_COLLAPSED_IMPELLER_PLAN = {
    "id": "build-plan-collapsed-impeller",
    "object_type": "generic_part",
    "nodes": [
        {
            "id": "native-base",
            "kind": "solid.extrude",
            "operation": "new",
            "parameters": {
                "profile": {"type": "circle", "radius_mm": 40},
                "distance_mm": 4,
            },
            "dependencies": [],
            "provenance": {
                "source": "coverage-promotion-fixture",
                "requirement_ids": ["whole-part-solid"],
            },
        }
    ],
    "unmet_requirements": [],
    "referenced_objects": [],
    "metadata": {"fixture": "collapsed-impeller"},
}
_DESCRIPTOR = ProviderDescriptor(
    protocol_version=1,
    provider_id="fixture.coverage",
    tool_id="solid.extrude",
    version="1.0.0",
    description="Coverage promotion fixture",
    input_schema={"type": "object"},
    output_schema={"type": "object"},
    category="solid_feature",
    risk_class="read",
    required_containment="none",
    required_capabilities=(),
    produced_artifact_types=("step",),
    required_evidence=(),
    timeout_seconds=10,
    cancellation_behavior="cooperative",
)


class _Router:
    def __init__(self, plan: dict[str, Any]) -> None:
        self.plan = plan
        self.ledger = SimpleNamespace(calls=[])
        self.models = {"authoring": SimpleNamespace(model_id="gpt-oss-120b")}

    def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("whole-part briefs must not enter legacy planning")

    def call(self, *_args: Any, **_kwargs: Any) -> str:
        self.ledger.calls.append(
            {"task": "cad_authoring", "tier": "mid", "in": 90, "out": 30, "usd": 0.0}
        )
        return json.dumps(self.plan)


class _Runtime:
    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("whole-part briefs must not enter legacy execution")


class _NativeExecutor:
    def __init__(self, *, fail_if_called: bool) -> None:
        self.fail_if_called = fail_if_called
        self.calls = 0

    def execute(self, *_args: Any, **_kwargs: Any) -> None:
        self.calls += 1
        if self.fail_if_called:
            raise AssertionError("coverage promotion must happen before native execution")
        raise ValueError("fixture stopped after proving the native route was selected")


class _CoverageCoordinator(AssistantCoordinator):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.generated_calls = 0

    def generated_cad_capability(self) -> dict[str, Any]:
        return {"available": True, "reason_code": None}

    def _continue_generated_cad_turn(self, turn_id, _settings, _cancellation):
        self.generated_calls += 1
        return self._finalize(turn_id, "unsupported", "fixture stopped at generated route")


def _coordinator(tmp_path, *, brief_plan: dict[str, Any], fail_if_native: bool):
    router = _Router(brief_plan)
    native = _NativeExecutor(fail_if_called=fail_if_native)
    coordinator = _CoverageCoordinator(
        tmp_path,
        registry=CapabilityRegistry([_DESCRIPTOR]),
        runtime=_Runtime(),
        router=router,
        build_plan_authorer=FullPlanAuthorer(router),
        build_plan_executor=native,
        max_repair_attempts=0,
    )
    return coordinator, native


def test_impeller_uncovered_claims_promote_before_native_execution(tmp_path) -> None:
    coordinator, native = _coordinator(
        tmp_path,
        brief_plan=_COLLAPSED_IMPELLER_PLAN,
        fail_if_native=True,
    )

    outcome = coordinator.start_turn(
        IMPELLER_BRIEF,
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "unsupported"
    assert native.calls == 0
    assert coordinator.generated_calls == 1
    turn = coordinator.store.load(outcome.turn_id)
    assert turn.orchestration["generated_workbench_promoted"] is True
    gaps = turn.orchestration["generated_workbench_native_gaps"]
    coverage_gaps = [item for item in gaps if item["code"] == "uncovered_quantitative_claim"]
    # Native radial coverage removes blade count (12) and sweep (25 degrees),
    # leaving the impeller only partially covered.
    assert {
        (item["claim"]["subject"], item["claim"]["value"])
        for item in coverage_gaps
    } == {
        ("impeller", 80.0),
        ("bore", 10.0),
        ("blade", 6.0),
        ("plate", 4.0),
    }


def test_bracket_claim_floor_remains_on_native_route(tmp_path) -> None:
    coordinator, native = _coordinator(
        tmp_path,
        brief_plan=_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN,
        fail_if_native=False,
    )

    outcome = coordinator.start_turn(
        BRACKET_BRIEF,
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "failed"
    assert native.calls == 1
    assert coordinator.generated_calls == 0
    turn = coordinator.store.load(outcome.turn_id)
    assert turn.orchestration.get("generated_workbench_promoted") is not True


def test_native_claim_coverage_uses_targeted_checks_not_artifact_classifier() -> None:
    plan = FullPlanAuthorer(_Router(_WORKED_WALL_MOUNT_SHELF_BRACKET_PLAN)).author(
        BRACKET_BRIEF
    )
    requirements = AssistantCoordinator._verification_run_requirements(
        plan,
        request=BRACKET_BRIEF,
    )

    assert uncovered_native_quantitative_claims(
        BRACKET_BRIEF,
        build_plan=plan,
        requirements=requirements["required_checks"],
    ) == ()


def test_real_radial_measurement_covers_only_its_derived_impeller_claims() -> None:
    requirements = derive_artifact_verification_requirements(IMPELLER_BRIEF)
    radial = next(
        item
        for item in requirements.required_checks
        if item.kind == "radial_blade_pattern"
    )
    measured = _evaluate_check(
        radial,
        {
            "implementation_status": "implemented",
            "tool_id": "radial_blade_pattern",
            "actual": {
                "axis": [0.0, 0.0, 1.0],
                "blade_count": 12,
                "median_sweep_deg": 25.0,
                "per_blade_sweep_deg": [25.0] * 12,
                "radial_extent_mm": 40.0,
                "axial_extent_mm": 6.0,
            },
            "method": "independent section-observation fixture",
        },
    )

    assert measured.status == "verified_correct"
    assert measured.actual["assertions"] == {
        "blade_count": {
            "expected": 12,
            "measured": 12,
            "status": "verified_correct",
        },
        "sweep_magnitude": {
            "expected_deg": 25.0,
            "measured_deg": 25.0,
            "status": "verified_correct",
            "tolerance_deg": 2.0,
        },
    }
    residual = uncovered_quantitative_claims(
        IMPELLER_BRIEF,
        assertions=(measured,),
    )
    assert {(item.subject, item.value) for item in residual} == {
        ("impeller", 80.0),
        ("bore", 10.0),
        ("blade", 6.0),
        ("plate", 4.0),
    }


def test_route_independent_residual_gate_blocks_unverified_geometry_publication(
    tmp_path,
) -> None:
    artifact_sha256 = hashlib.sha256(b"residual-gate-fixture").hexdigest()

    class LegacyRouter:
        def call_tool_turn(self, *_args: Any, **_kwargs: Any) -> ProviderToolTurn:
            return ProviderToolTurn(
                "",
                (
                    ProviderToolCall(
                        call_id="residual-call",
                        tool_id="solid.extrude",
                        arguments={},
                        idempotency_key="residual-call-key",
                    ),
                ),
                input_tokens=1,
                output_tokens=1,
            )

    class LegacyRuntime:
        def execute(self, _call, *, generation, **_kwargs: Any) -> dict[str, Any]:
            return {
                "output": {},
                "artifacts": [
                    {
                        "id": "residual-step",
                        "kind": "step",
                        "media_type": "model/step",
                        "sha256": artifact_sha256,
                        "size_bytes": 64,
                        "generation": generation,
                    }
                ],
                "events": [],
            }

    coordinator = AssistantCoordinator(
        tmp_path,
        registry=CapabilityRegistry([_DESCRIPTOR]),
        runtime=LegacyRuntime(),
        router=LegacyRouter(),
        max_repair_attempts=0,
    )

    outcome = coordinator.start_turn(
        "Create a rotor with a 10 mm central bore.",
        settings={"mode": "advanced", "max_repair_attempts": 0},
    )

    assert outcome.status == "failed"
    assert "Quantitative residual gate blocked completion" in outcome.message
    turn = coordinator.store.load(outcome.turn_id)
    assert [
        item["subject"] for item in turn.orchestration["uncovered_quantitative_claims"]
    ] == ["bore"]
    assert any(
        event["kind"] == "quantitative_residual_blocked"
        for event in coordinator.events.replay(outcome.turn_id)
    )
