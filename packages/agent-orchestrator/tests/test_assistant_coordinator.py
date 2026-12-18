from __future__ import annotations

import hashlib
import json
import threading

import pytest

from agent_orchestrator.coordinator import (
    AssistantCoordinator,
    TurnSettings,
    ValidationFinding,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from design_state import (
    AttachmentRef,
    CapabilityState,
    ClarificationSchema,
    EvidenceReference,
    FactDefinition,
    StateStore,
    check_integrity,
)
from engineering_workspaces.artifacts import ArtifactError, ContentAddressedArtifactStore
from model_router.router import ProviderToolCall, ProviderToolTurn


HASH = hashlib.sha256(b"coordinator-artifact").hexdigest()
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def _descriptor(
    tool_id: str = "geometry.make",
    *,
    category: str = "geometry",
    capabilities: tuple[str, ...] = (),
    produced_artifact_types: tuple[str, ...] = ("step",),
    required_evidence: tuple[str, ...] = ("validity",),
) -> ProviderDescriptor:
    return ProviderDescriptor(
        protocol_version=1,
        provider_id=f"provider.{tool_id.split('.')[0]}",
        tool_id=tool_id,
        version="1.0.0",
        description=f"Execute {tool_id}",
        input_schema=SCHEMA,
        output_schema={
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        },
        category=category,
        risk_class="mutation",
        required_containment="contained",
        required_capabilities=capabilities,
        produced_artifact_types=produced_artifact_types,
        required_evidence=required_evidence,
        timeout_seconds=10,
        cancellation_behavior="cooperative",
    )


class _ScriptedRouter:
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.calls = []

    def call_tool_turn(
        self,
        task,
        messages,
        tools,
        *,
        allowed_tool_ids,
        attempt,
        max_tokens,
        max_tool_calls,
    ):
        self.calls.append(
            {
                "task": task,
                "messages": messages,
                "tools": tools,
                "allowed_tool_ids": set(allowed_tool_ids),
                "attempt": attempt,
                "max_tokens": max_tokens,
                "max_tool_calls": max_tool_calls,
            }
        )
        if not self.scripts:
            raise AssertionError("unexpected governed router call")
        script = self.scripts.pop(0)
        if isinstance(script, Exception):
            raise script
        calls = tuple(
            ProviderToolCall(
                call_id=f"provider-call-{len(self.calls)}-{index}",
                tool_id=tool_id,
                arguments=dict(arguments),
                idempotency_key=f"provider-key-{len(self.calls)}-{index}",
            )
            for index, (tool_id, arguments) in enumerate(script)
        )
        return ProviderToolTurn("", calls, input_tokens=1, output_tokens=1)


class _Runtime:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []

    def execute(
        self,
        call,
        *,
        generation,
        approved_tool_ids=frozenset(),
        cancelled=None,
    ):
        self.calls.append((call, generation, approved_tool_ids, cancelled))
        result = self.results.pop(0) if self.results else _success_result(generation)
        if isinstance(result, BaseException):
            raise result
        return result(generation) if callable(result) else result


def _success_result(generation: str) -> dict:
    return {
        "output": {
            "measurements": [
                {
                    "artifact_id": "geometry-output",
                    "artifact_sha256": HASH,
                    "method": "bounded geometry probe",
                    "quantity": "bounding_box",
                    "unit": "mm",
                    "value": [10.0, 20.0, 30.0],
                }
            ]
        },
        "artifacts": [
            {
                "id": "geometry-output",
                "kind": "step",
                "media_type": "model/step",
                "sha256": HASH,
                "size_bytes": 128,
                "generation": generation,
            }
        ],
        "events": [{"kind": "validity", "sha256": HASH}],
    }


class _AssemblyValidator:
    def validate(self, *, node, result, artifacts, generation):
        if not artifacts:
            return []
        return [
            ValidationFinding(
                check_id="assembly-interference",
                status="pass",
                target_ids=(artifacts[0].id,),
                evidence=(
                    EvidenceReference(
                        evidence_id=artifacts[0].id,
                        kind="deterministic_check",
                        method="bounded assembly interference check",
                        producer="fake-validator",
                        generation=generation,
                    ),
                ),
                policy_version="fake-validator@1",
            )
        ]


def _coordinator(
    tmp_path,
    *,
    descriptors=None,
    router=None,
    runtime=None,
    validator=None,
    dfma_evaluator=None,
    artifact_reader=None,
):
    registry = CapabilityRegistry(descriptors or [_descriptor()])
    router = router or _ScriptedRouter([[("geometry.make", {})]])
    runtime = runtime or _Runtime()
    return (
        AssistantCoordinator(
            tmp_path,
            registry=registry,
            runtime=runtime,
            router=router,
            validator=validator,
            dfma_evaluator=dfma_evaluator,
            artifact_reader=artifact_reader,
            max_repair_attempts=1,
        ),
        router,
        runtime,
    )


def test_end_to_end_turn_persists_plan_artifacts_evidence_dfma_and_truthful_tiers(
    tmp_path,
):
    coordinator, router, runtime = _coordinator(
        tmp_path, validator=_AssemblyValidator()
    )
    attachment = AttachmentRef(
        id="input-reference",
        name="reference.step",
        media_type="model/step",
        sha256=HASH,
        size_bytes=128,
        provenance={"source": "user_upload"},
    )

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        attachments=[attachment],
        dfma_input={"parts": []},
    )

    assert outcome.status == "completed"
    assert len(outcome.plan_ids) == 1
    assert len(outcome.artifact_ids) == 1
    assert len(outcome.evidence_ids) == 1
    assert len(router.calls) == len(runtime.calls) == 1
    assert router.calls[0]["task"] == "layout_proposal"
    store = StateStore(tmp_path / "state")
    capability = store.load(outcome.capability_state_id)
    assert isinstance(capability, CapabilityState)
    by_tier = {claim.tier.value: claim.status.value for claim in capability.claims}
    assert by_tier["executable_geometry"] == "pass"
    assert by_tier["geometry_measured"] == "pass"
    assert by_tier["assembly_checked"] == "pass"
    assert by_tier["simulation_performed"] == "not_evaluated"
    assert by_tier["physically_validated"] == "not_evaluated"
    assert by_tier["human_released"] == "not_evaluated"
    assert any(
        item.check_id.startswith("dfma:")
        for item in store.by_type("engineering_validation")
    )
    assert store.load(outcome.turn_id).attachments == [attachment]
    assert store.load(outcome.artifact_ids[0]).validation_status == "pass"
    assert check_integrity(store.all_entities()) == []
    assert router.calls[0]["max_tool_calls"] == 1


def test_renderable_artifacts_are_turn_owned_hash_bound_and_store_private(tmp_path):
    content = b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n"
    digest = hashlib.sha256(content).hexdigest()
    artifact_store = ContentAddressedArtifactStore(tmp_path / "artifact-bytes")

    def result(generation):
        ref = artifact_store.publish_bytes(
            kind="step",
            media_type="model/step",
            content=content,
            generation=generation,
            suffix=".step",
        )
        return {
            "output": {},
            "artifacts": [ref.to_mapping()],
            "events": [{"kind": "validity", "sha256": ref.sha256}],
        }

    coordinator, _, _ = _coordinator(
        tmp_path / "coordinator",
        router=_ScriptedRouter(
            [[("geometry.make", {})], [("geometry.make", {})]]
        ),
        runtime=_Runtime([result, result]),
        artifact_reader=artifact_store,
    )
    first = coordinator.start_turn("Create a generic support component.")
    second = coordinator.start_turn("Create another generic support component.")

    [reference] = coordinator.artifact_references(first.turn_id)
    assert reference == {
        "artifact_id": first.artifact_ids[0],
        "kind": "step",
        "media_type": "model/step",
        "sha256": digest,
        "size_bytes": len(content),
        "generation": first.generation,
    }
    assert "path" not in repr(reference).casefold()
    assert "store_artifact_id" not in reference
    assert coordinator.read_artifact(
        first.turn_id,
        reference["artifact_id"],
        digest,
        first.generation,
    ) == content

    with pytest.raises(ValueError, match="not owned"):
        coordinator.read_artifact(
            second.turn_id,
            reference["artifact_id"],
            digest,
            first.generation,
        )
    with pytest.raises(ValueError, match="binding"):
        coordinator.read_artifact(
            first.turn_id,
            reference["artifact_id"],
            "0" * 64,
            first.generation,
        )

    internal = StateStore(tmp_path / "coordinator" / "state").load(first.turn_id)
    store_artifact_id = internal.orchestration["artifact_downloads"][0][
        "store_artifact_id"
    ]
    resolved = artifact_store.resolve(
        store_artifact_id,
        expected_sha256=digest,
        generation=first.generation,
    )
    resolved.path.write_bytes(b"tampered")
    with pytest.raises(ArtifactError, match="verification"):
        coordinator.read_artifact(
            first.turn_id,
            reference["artifact_id"],
            digest,
            first.generation,
        )


def test_observed_start_reveals_durable_turn_before_planning(tmp_path) -> None:
    observed: list[str] = []
    observed_events: list[str] = []

    class _ObservedRouter(_ScriptedRouter):
        def call_tool_turn(self, *args, **kwargs):
            assert len(observed) == 1
            assert StateStore(tmp_path / "state").exists(observed[0])
            return super().call_tool_turn(*args, **kwargs)

    coordinator, _, _ = _coordinator(
        tmp_path,
        router=_ObservedRouter([[("geometry.make", {})]]),
    )

    def record_start(turn_id: str) -> None:
        observed.append(turn_id)
        observed_events.extend(
            event["kind"] for event in coordinator.replay_events(turn_id)
        )

    outcome = coordinator.start_turn_observed(
        "Create a generic support component.",
        on_turn_started=record_start,
    )

    assert observed == [outcome.turn_id]
    assert observed_events == ["turn_started"]
    assert outcome.status == "completed"


def test_observed_start_can_cancel_before_governed_planning(tmp_path) -> None:
    router = _ScriptedRouter([[("geometry.make", {})]])
    coordinator, _, _ = _coordinator(tmp_path, router=router)

    outcome = coordinator.start_turn_observed(
        "Create a generic support component.",
        on_turn_started=lambda turn_id: coordinator.cancel_turn(turn_id),
    )

    assert outcome.status == "canceled"
    assert router.calls == []
    assert [event["kind"] for event in coordinator.replay_events(outcome.turn_id)] == [
        "turn_started",
        "turn_canceled",
    ]


def test_cancel_during_planning_cannot_restore_stale_turn_state(tmp_path) -> None:
    entered = threading.Event()
    release = threading.Event()
    observed: list[str] = []

    class _BlockingRouter(_ScriptedRouter):
        def call_tool_turn(self, *args, **kwargs):
            entered.set()
            assert release.wait(timeout=3)
            return super().call_tool_turn(*args, **kwargs)

    router = _BlockingRouter([[("geometry.make", {})]])
    coordinator, _, _ = _coordinator(tmp_path, router=router)
    result = {}
    thread = threading.Thread(
        target=lambda: result.setdefault(
            "outcome",
            coordinator.start_turn_observed(
                "Create a generic support component.",
                on_turn_started=observed.append,
            ),
        )
    )
    thread.start()
    assert entered.wait(timeout=3)
    assert len(observed) == 1

    canceled = coordinator.cancel_turn(observed[0])
    release.set()
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert canceled.status == "canceled"
    assert result["outcome"].status == "canceled"
    stored = StateStore(tmp_path / "state").load(observed[0])
    assert stored.orchestration["outcome_status"] == "canceled"
    assert stored.orchestration["plan_ids"] == []
    assert [event["kind"] for event in coordinator.replay_events(observed[0])] == [
        "turn_started",
        "turn_canceled",
    ]


class _FailingDFMAEvaluator:
    def evaluate(self, _design):
        raise ValueError("invalid manufacturing description")


def test_dfma_failure_is_bounded_and_persisted_as_execution_error(tmp_path):
    coordinator, _, _ = _coordinator(
        tmp_path,
        dfma_evaluator=_FailingDFMAEvaluator(),
    )

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        dfma_input={"parts": []},
    )

    assert outcome.status == "failed"
    records = StateStore(tmp_path / "state").by_type("engineering_validation")
    failure = next(item for item in records if item.check_id == "dfma-service")
    assert failure.status == "execution_error"
    assert "invalid manufacturing description" not in failure.message


def test_material_clarification_blocks_all_spend_then_answer_resumes(tmp_path):
    router = _ScriptedRouter([[("geometry.make", {})]])
    runtime = _Runtime()
    coordinator, _, _ = _coordinator(tmp_path, router=router, runtime=runtime)
    schema = ClarificationSchema(
        schema_id="general-span",
        facts=[
            FactDefinition(
                key="span",
                question="What span is required?",
                why_needed="The span changes geometry.",
                materiality="geometry",
                accepted_units=["mm"],
            )
        ],
    )

    blocked = coordinator.start_turn(
        "Create a generic support component.", clarification_schema=schema
    )

    assert blocked.status == "blocked"
    assert len(blocked.question_ids) == 1
    assert coordinator.clarification_questions(blocked.turn_id) == (
        {
            "clarification_id": blocked.question_ids[0],
            "prompt": "What span is required?",
            "why_needed": "The span changes geometry.",
            "options": [],
            "accepted_units": ["mm"],
        },
    )
    assert router.calls == []
    assert runtime.calls == []
    completed = coordinator.answer_clarification(
        blocked.turn_id,
        blocked.question_ids[0],
        {"value": 25, "unit": "mm"},
        provenance={"actor": "owner", "source": "chat"},
    )
    assert completed.status == "completed"
    assert len(router.calls) == len(runtime.calls) == 1
    kinds = [event["kind"] for event in coordinator.replay_events(blocked.turn_id)]
    assert kinds[:2] == ["turn_started", "clarification_required"]
    assert "clarification_answered" in kinds
    assert "clarification_resolved" in kinds
    assert coordinator.clarification_questions(blocked.turn_id) == ()


def test_autopilot_records_only_safe_reversible_default_assumptions(tmp_path):
    coordinator, _, _ = _coordinator(tmp_path)
    schema = ClarificationSchema(
        schema_id="presentation-preference",
        facts=[
            FactDefinition(
                key="preview_color",
                question="Which preview color should be used?",
                why_needed="This affects only a reversible presentation preference.",
                materiality="preference",
                blocking=False,
                safe_default="neutral-gray",
                safe_reversible=True,
                provenance={"policy": "preview-defaults@1"},
            )
        ],
    )

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        clarification_schema=schema,
        settings=TurnSettings(mode="autopilot", max_repair_attempts=1),
    )

    assert outcome.status == "completed"
    assumptions = StateStore(tmp_path / "state").by_type("assumption")
    assert len(assumptions) == 1
    assert assumptions[0].safe_reversible
    assert assumptions[0].default_value == "neutral-gray"


def test_research_tools_are_hidden_unless_explicitly_allowed(tmp_path):
    descriptors = [
        _descriptor(),
        _descriptor(
            "research.lookup",
            category="research",
            required_evidence=(),
        ),
    ]
    denied_router = _ScriptedRouter([[("geometry.make", {})]])
    denied, _, _ = _coordinator(
        tmp_path / "denied", descriptors=descriptors, router=denied_router
    )
    denied.start_turn("Create a generic support component.")
    assert denied_router.calls[0]["allowed_tool_ids"] == {"geometry.make"}

    allowed_router = _ScriptedRouter([[("research.lookup", {})]])
    allowed, _, _ = _coordinator(
        tmp_path / "allowed", descriptors=descriptors, router=allowed_router
    )
    allowed.start_turn(
        "Research a generic support component.",
        settings=TurnSettings(allow_research=True, max_repair_attempts=1),
    )
    assert allowed_router.calls[0]["allowed_tool_ids"] == {
        "geometry.make",
        "research.lookup",
    }


def test_hidden_research_call_is_rejected_and_replanned_before_runtime_spend(tmp_path):
    descriptors = [
        _descriptor(),
        _descriptor("research.lookup", category="research", required_evidence=()),
    ]
    router = _ScriptedRouter(
        [[("research.lookup", {})], [("geometry.make", {})]]
    )
    runtime = _Runtime()
    coordinator, _, _ = _coordinator(
        tmp_path,
        descriptors=descriptors,
        router=router,
        runtime=runtime,
    )

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        settings=TurnSettings(max_repair_attempts=1),
    )

    assert outcome.status == "completed"
    assert [call[0].tool_id for call in runtime.calls] == ["geometry.make"]
    assert [call["task"] for call in router.calls] == [
        "layout_proposal",
        "cad_repair",
    ]


def test_physical_part_repairs_seven_independent_sketch_calls_to_inline_solid(
    tmp_path,
):
    sketch_ids = (
        "sketch.line",
        "sketch.rectangle",
        "sketch.circle",
        "sketch.arc",
        "sketch.spline",
        "sketch.offset",
        "sketch.mirror",
    )
    descriptors = [
        _descriptor(
            tool_id,
            category="sketch",
            produced_artifact_types=("canonical_ir", "preview_scene"),
        )
        for tool_id in sketch_ids
    ]
    descriptors.append(_descriptor("solid.extrude", category="solid_feature"))
    solid_arguments = {
        "profile": {
            "type": "rectangle",
            "width_mm": 40,
            "height_mm": 6,
        },
        "distance": 25,
    }
    router = _ScriptedRouter(
        [
            [(tool_id, {}) for tool_id in sketch_ids],
            [("solid.extrude", solid_arguments)],
        ]
    )
    runtime = _Runtime()
    coordinator, _, _ = _coordinator(
        tmp_path,
        descriptors=descriptors,
        router=router,
        runtime=runtime,
    )

    outcome = coordinator.start_turn(
        "Make a titanium headphone stand and clamp for a three-inch desk.",
        settings=TurnSettings(max_repair_attempts=1, max_visible_tools=8),
    )

    assert outcome.status == "completed"
    assert [call[0].tool_id for call in runtime.calls] == ["solid.extrude"]
    assert [call["task"] for call in router.calls] == [
        "layout_proposal",
        "cad_repair",
    ]
    assert "solid.extrude accepts an inline profile" in router.calls[0]["messages"][0][
        "content"
    ]
    repair_payload = json.loads(router.calls[1]["messages"][1]["content"])
    assert "no solid-producing tool call" in repair_payload["prior_failure"]
    assert "sketch entities alone" in repair_payload["prior_failure"]
    plans = StateStore(tmp_path / "state").by_type("tool_plan")
    assert len(plans) == 1
    assert [node.tool_id for node in plans[0].nodes] == ["solid.extrude"]
    assert "planning_failed" in {
        event["kind"] for event in coordinator.replay_events(outcome.turn_id)
    }


def test_inline_solid_ignores_model_document_hints_but_keeps_requirements(tmp_path):
    descriptor = _descriptor("solid.extrude", category="solid_feature")
    router = _ScriptedRouter(
        [[
            (
                "solid.extrude",
                {
                    "profile": {
                        "type": "polygon",
                        "points_mm": [[0, 0], [90, 0], [90, 8], [0, 8]],
                        "closed": True,
                    },
                    "distance": 40,
                    "operation": "new",
                    "document": {
                        "name": "Headphone Hanger Stand",
                        "material": "titanium",
                    },
                },
            )
        ]]
    )
    runtime = _Runtime()
    coordinator, _, _ = _coordinator(
        tmp_path,
        descriptors=[descriptor],
        router=router,
        runtime=runtime,
    )

    outcome = coordinator.start_turn(
        "Make a titanium headphone stand and clamp for a three-inch desk.",
        settings=TurnSettings(max_repair_attempts=0),
    )

    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    executed = runtime.calls[0][0].arguments
    assert "document" not in executed
    assert executed["profile"]["type"] == "polygon"
    requirements = StateStore(tmp_path / "state").by_type("requirement")
    assert any("titanium" in item.text.casefold() for item in requirements)


def test_physical_part_fails_closed_when_repair_remains_sketch_only(tmp_path):
    descriptor = _descriptor(
        "sketch.line",
        category="sketch",
        produced_artifact_types=("canonical_ir", "preview_scene"),
    )
    router = _ScriptedRouter(
        [[("sketch.line", {})], [("sketch.line", {})]]
    )
    runtime = _Runtime()
    coordinator, _, _ = _coordinator(
        tmp_path,
        descriptors=[descriptor],
        router=router,
        runtime=runtime,
    )

    outcome = coordinator.start_turn(
        "Design a clamp-on headphone stand.",
        settings=TurnSettings(max_repair_attempts=1),
    )

    assert outcome.status == "failed"
    assert runtime.calls == []
    assert outcome.plan_ids == ()
    assert [call["task"] for call in router.calls] == [
        "layout_proposal",
        "cad_repair",
    ]
    events = coordinator.replay_events(outcome.turn_id)
    assert [event["kind"] for event in events].count("planning_failed") == 2


def test_explicit_two_dimensional_sketch_request_may_remain_sketch_only(tmp_path):
    descriptor = _descriptor(
        "sketch.line",
        category="sketch",
        produced_artifact_types=("canonical_ir", "preview_scene"),
    )
    coordinator, _, runtime = _coordinator(
        tmp_path,
        descriptors=[descriptor],
        router=_ScriptedRouter([[("sketch.line", {})]]),
    )

    outcome = coordinator.start_turn(
        "Create a 2D outline sketch of a simple logo.",
        settings=TurnSettings(max_repair_attempts=0),
    )

    assert outcome.status == "completed"
    assert [call[0].tool_id for call in runtime.calls] == ["sketch.line"]


@pytest.mark.parametrize(
    ("request_text", "tool_id", "category"),
    [
        (
            "Measure the minimum clearance in the existing assembly.",
            "advanced_cad.measure",
            "inspection",
        ),
        (
            "Create a revolute joint for the existing assembly.",
            "advanced_cad.joint",
            "assembly",
        ),
    ],
)
def test_non_solid_assembly_and_inspection_plans_remain_valid(
    tmp_path,
    request_text,
    tool_id,
    category,
):
    descriptor = _descriptor(
        tool_id,
        category=category,
        produced_artifact_types=(),
        required_evidence=(),
    )
    coordinator, _, runtime = _coordinator(
        tmp_path,
        descriptors=[descriptor],
        router=_ScriptedRouter([[(tool_id, {})]]),
    )

    outcome = coordinator.start_turn(
        request_text,
        settings=TurnSettings(max_repair_attempts=0),
    )

    assert outcome.status == "completed"
    assert [call[0].tool_id for call in runtime.calls] == [tool_id]


def test_advanced_mode_rejects_unsafe_and_blocks_contradictory_inputs_before_spend(
    tmp_path,
):
    coordinator, router, runtime = _coordinator(tmp_path / "unsafe")
    rejected = coordinator.start_turn(
        "Create a generic support component.",
        facts={"thickness_mm": -1},
        settings=TurnSettings(mode="advanced", max_repair_attempts=1),
    )
    assert rejected.status == "rejected"
    assert router.calls == runtime.calls == []

    other, other_router, other_runtime = _coordinator(tmp_path / "contradiction")
    blocked = other.start_turn(
        "Diameter is 10 mm. Diameter is 12 mm.",
        settings=TurnSettings(mode="advanced", max_repair_attempts=1),
    )
    assert blocked.status == "blocked"
    assert other_router.calls == other_runtime.calls == []


def test_bounded_repair_replans_through_router_and_then_succeeds(tmp_path):
    router = _ScriptedRouter(
        [[("geometry.make", {})], [("geometry.make", {})]]
    )
    runtime = _Runtime([RuntimeError("kernel failed"), _success_result])
    coordinator, _, _ = _coordinator(tmp_path, router=router, runtime=runtime)

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        settings=TurnSettings(max_repair_attempts=1),
    )

    assert outcome.status == "completed"
    assert len(outcome.plan_ids) == 2
    assert [call["task"] for call in router.calls] == [
        "layout_proposal",
        "cad_repair",
    ]
    assert len(runtime.calls) == 2
    assert "repair_requested" in {
        event["kind"] for event in coordinator.replay_events(outcome.turn_id)
    }


def test_required_tool_event_must_bind_to_the_published_artifact_hash(tmp_path):
    invalid = _success_result("gen-placeholder")
    invalid["events"] = [{"kind": "validity", "sha256": "f" * 64}]
    runtime = _Runtime(
        [lambda generation: {**invalid, "artifacts": [
            {**invalid["artifacts"][0], "generation": generation}
        ]}]
    )
    coordinator, _, _ = _coordinator(tmp_path, runtime=runtime)

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        settings=TurnSettings(max_repair_attempts=0),
    )

    assert outcome.status == "failed"
    store = StateStore(tmp_path / "state")
    call = store.load(store.by_type("tool_call_record")[0].id)
    artifact = store.load(outcome.artifact_ids[0])
    assert call.status == "not_evaluated"
    assert artifact.validation_status == "not_evaluated"


class _SimulatedCrash(BaseException):
    pass


def test_resume_reuses_persisted_plan_after_crash_without_model_replanning(tmp_path):
    first_router = _ScriptedRouter([[("geometry.make", {})]])
    first_runtime = _Runtime([_SimulatedCrash("power loss")])
    first, _, _ = _coordinator(
        tmp_path, router=first_router, runtime=first_runtime
    )

    with pytest.raises(_SimulatedCrash):
        first.start_turn("Create a generic support component.")
    store = StateStore(tmp_path / "state")
    turn = next(
        item for item in store.by_type("conversation_turn") if item.role == "user"
    )

    resume_router = _ScriptedRouter([])
    resumed, _, resume_runtime = _coordinator(
        tmp_path, router=resume_router, runtime=_Runtime()
    )
    outcome = resumed.resume_turn(turn.id)

    assert outcome.status == "completed"
    assert resume_router.calls == []
    assert len(resume_runtime.calls) == 1
    assert "turn_resumed" in {
        event["kind"] for event in resumed.replay_events(turn.id)
    }


def test_resume_recovers_terminal_event_after_post_commit_crash_window(tmp_path):
    coordinator, _, _ = _coordinator(tmp_path)
    completed = coordinator.start_turn("Create a generic support component.")
    event_path = tmp_path / "events" / f"{completed.turn_id}.jsonl"
    events = [json.loads(line) for line in event_path.read_text().splitlines()]
    assert events[-1]["kind"] == "turn_completed"
    event_path.write_text(
        "".join(
            json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n"
            for event in events[:-1]
        )
    )

    resumed, router, runtime = _coordinator(
        tmp_path,
        router=_ScriptedRouter([]),
        runtime=_Runtime(),
    )
    outcome = resumed.resume_turn(completed.turn_id)

    assert outcome.status == "completed"
    assert router.calls == runtime.calls == []
    assert resumed.replay_events(completed.turn_id)[-1]["kind"] == (
        "terminal_state_recovered"
    )


class _BlockingRuntime:
    def __init__(self):
        self.entered = threading.Event()
        self.saw_cancellation = False

    def execute(self, _call, *, generation, approved_tool_ids, cancelled):
        self.entered.set()
        assert cancelled.wait(timeout=3)
        self.saw_cancellation = cancelled.is_set()
        raise RuntimeError("canceled by caller")


class _CancellationIgnoringRuntime:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def execute(self, _call, *, generation, approved_tool_ids, cancelled):
        self.entered.set()
        assert self.release.wait(timeout=3)
        return _success_result(generation)


def test_cancel_turn_propagates_to_runtime_and_suppresses_publication(tmp_path):
    runtime = _BlockingRuntime()
    coordinator, _, _ = _coordinator(tmp_path, runtime=runtime)
    result = {}

    def run():
        try:
            result["outcome"] = coordinator.start_turn(
                "Create a generic support component."
            )
        except BaseException as exc:  # pragma: no cover - diagnostic capture
            result["error"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    assert runtime.entered.wait(timeout=3)
    store = StateStore(tmp_path / "state")
    turn = next(
        item for item in store.by_type("conversation_turn") if item.role == "user"
    )
    canceled = coordinator.cancel_turn(turn.id)
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert "error" not in result
    assert canceled.status == "canceled"
    assert result["outcome"].status == "canceled"
    assert runtime.saw_cancellation
    assert canceled.artifact_ids == ()


def test_cancel_suppresses_late_result_from_noncooperative_runtime(tmp_path):
    runtime = _CancellationIgnoringRuntime()
    coordinator, _, _ = _coordinator(tmp_path, runtime=runtime)
    result = {}

    thread = threading.Thread(
        target=lambda: result.setdefault(
            "outcome", coordinator.start_turn("Create a generic support component.")
        )
    )
    thread.start()
    assert runtime.entered.wait(timeout=3)
    store = StateStore(tmp_path / "state")
    turn = next(
        item for item in store.by_type("conversation_turn") if item.role == "user"
    )

    canceled = coordinator.cancel_turn(turn.id)
    runtime.release.set()
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert canceled.status == "canceled"
    assert result["outcome"].status == "canceled"
    restarted = StateStore(tmp_path / "state")
    assert restarted.by_type("artifact") == []
    assert restarted.load(turn.id).orchestration["artifact_ids"] == []
    assert coordinator.replay_events(turn.id)[-1]["kind"] == "turn_canceled"


def test_unavailable_capability_is_unsupported_without_router_or_runtime_spend(tmp_path):
    descriptor = _descriptor(capabilities=("kernel",))
    router = _ScriptedRouter([])
    runtime = _Runtime()
    coordinator, _, _ = _coordinator(
        tmp_path, descriptors=[descriptor], router=router, runtime=runtime
    )

    outcome = coordinator.start_turn("Create a generic support component.")

    assert outcome.status == "unsupported"
    assert router.calls == runtime.calls == []
    capability = StateStore(tmp_path / "state").load(outcome.capability_state_id)
    assert capability.claims[0].status == "unsupported"
