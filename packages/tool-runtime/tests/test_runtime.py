"""Hermetic contracts for the governed static tool runtime."""

from __future__ import annotations

import json
from threading import Event, Timer

import pytest

from model_router.router import Ledger, Router
from tool_runtime.audit import ToolAudit, ToolAuditError
from tool_runtime.contracts import ContractError, NAMESPACE, ToolDescriptor
from tool_runtime.registry import RegisteredTool, ToolRegistry, fixture_registry
from tool_runtime.runtime import (
    StaleGenerationError,
    ToolApprovalRequired,
    ToolCancelledError,
    ToolRuntime,
    ToolRuntimeError,
)


def _descriptor(**changes) -> ToolDescriptor:
    data = {
        "namespace": NAMESPACE,
        "tool_number": 37,
        "tool_id": "stress.static",
        "version": "1.0.0",
        "description": "Evaluate a bounded static-stress case",
        "parameters": {
            "type": "object",
            "properties": {"load": {"type": "number", "minimum": 0, "maximum": 1_000_000}},
            "required": ["load"],
            "additionalProperties": False,
        },
        "result": {
            "type": "object",
            "properties": {"factor": {"type": "number"}},
            "required": ["factor"],
            "additionalProperties": False,
        },
    }
    data.update(changes)
    return ToolDescriptor(**data)


def _runtime(tmp_path, handler=lambda args: {"output": {"factor": args["load"]}}):
    state = {"generation": "ver-0001"}
    registry = ToolRegistry()
    registry.register(_descriptor(), handler)
    runtime = ToolRuntime(
        registry,
        ToolAudit(tmp_path / "tool-audit.jsonl"),
        generation_supplier=lambda: state["generation"],
    )
    return runtime, state


def _call(call_id="call-1", key="idem-1", arguments=None):
    from model_router.router import ProviderToolCall

    return ProviderToolCall(call_id, "stress.static", arguments or {"load": 2.0}, key)


def test_fixture_registry_proves_one_versioned_descriptor_for_each_tool_1_to_45() -> None:
    descriptors = fixture_registry().discover()
    assert [descriptor.tool_number for descriptor in descriptors] == list(range(1, 46))
    assert len({(item.namespace, item.tool_number, item.version) for item in descriptors}) == 45
    assert all(item.namespace == NAMESPACE and item.version == "1.0.0" for item in descriptors)


def test_registry_rejects_duplicate_number_and_descriptor_version() -> None:
    registry = ToolRegistry()
    descriptor = _descriptor()
    registry.register(descriptor, lambda _args: {"output": {"factor": 1.0}})
    with pytest.raises(ContractError, match="duplicate"):
        registry.register(descriptor, lambda _args: {"output": {"factor": 1.0}})
    with pytest.raises(ContractError, match="duplicate"):
        registry.register(
            _descriptor(tool_id="stress.other"), lambda _args: {"output": {"factor": 1.0}}
        )


def test_entry_point_discovery_is_sorted_validated_and_context_filtered() -> None:
    loaded: list[str] = []

    class EntryPoint:
        def __init__(self, name, descriptor):
            self.name = name
            self.value = f"fixtures:{name}"
            self.descriptor = descriptor

        def load(self):
            loaded.append(self.name)
            return lambda: RegisteredTool(
                self.descriptor,
                lambda arguments: {"output": {"factor": arguments["load"]}},
            )

    render = _descriptor(tool_number=38, tool_id="render.scene", capabilities=("render",))
    registry = ToolRegistry.from_entry_points(
        entry_points=[EntryPoint("z-render", render), EntryPoint("a-stress", _descriptor())]
    )

    assert loaded == ["a-stress", "z-render"]
    assert [item.tool_id for item in registry.discover()] == ["stress.static"]
    assert [
        item.tool_id
        for item in registry.discover(
            ["render"],
            relevant_tool_ids=["render.scene"],
        )
    ] == ["render.scene"]
    manifest = registry.capability_manifest()
    assert [item["tool_id"] for item in manifest] == ["stress.static", "render.scene"]
    assert [item["available"] for item in manifest] == [True, False]
    with pytest.raises(ContractError, match="unknown"):
        registry.discover(relevant_tool_ids=["arbitrary.shell"])


def test_automatic_entry_point_discovery_requires_exact_allowlist_before_loading(monkeypatch) -> None:
    loaded: list[str] = []

    class EntryPoint:
        def __init__(self, name, value, descriptor):
            self.name = name
            self.value = value
            self.descriptor = descriptor

        def load(self):
            loaded.append(self.name)
            return lambda: RegisteredTool(
                self.descriptor,
                lambda invocation: {"output": {"factor": invocation["load"]}},
            )

    approved = EntryPoint("approved", "tests:approved", _descriptor())
    ignored = EntryPoint("unapproved", "tests:unapproved", _descriptor(tool_number=38, tool_id="render.scene"))
    monkeypatch.setattr(
        "tool_runtime.registry.metadata.entry_points",
        lambda *, group: [ignored, approved] if group == NAMESPACE else [],
    )

    with pytest.raises(ContractError, match="allowlist"):
        ToolRegistry.from_entry_points()
    assert loaded == []

    registry = ToolRegistry.from_entry_points(allowlist={"approved": "tests:approved"})
    assert loaded == ["approved"]
    assert [item.tool_id for item in registry.discover()] == ["stress.static"]


def test_automatic_entry_point_discovery_rejects_mismatched_allowlist_before_loading(monkeypatch) -> None:
    loaded = False

    class EntryPoint:
        name = "approved"
        value = "tests:wrong-value"

        def load(self):
            nonlocal loaded
            loaded = True
            raise AssertionError("mismatched entry point must not load")

    monkeypatch.setattr(
        "tool_runtime.registry.metadata.entry_points",
        lambda *, group: [EntryPoint()] if group == NAMESPACE else [],
    )
    with pytest.raises(ContractError, match="exactly match"):
        ToolRegistry.from_entry_points(allowlist={"approved": "tests:approved"})
    assert loaded is False


def test_model_projection_requires_a_bounded_context_relevant_subset() -> None:
    registry = fixture_registry()
    with pytest.raises(ContractError, match="narrow"):
        registry.model_descriptors(max_descriptors=8)
    selected = registry.model_descriptors(
        relevant_tool_ids=["fixture.tool.037", "fixture.tool.045"],
        max_descriptors=8,
    )
    assert [item["id"] for item in selected] == ["fixture.tool.037", "fixture.tool.045"]


def test_runtime_validates_arguments_results_and_idempotency(tmp_path) -> None:
    calls = []

    def handler(arguments):
        calls.append(dict(arguments))
        return {"output": {"factor": arguments["load"]}}

    runtime, _state = _runtime(tmp_path, handler)
    first = runtime.execute(_call(), generation="ver-0001")
    second = runtime.execute(_call(call_id="call-2"), generation="ver-0001")
    assert first == second
    assert calls == [{"load": 2.0}]
    with pytest.raises(ToolRuntimeError, match="arguments"):
        runtime.execute(_call(key="bad", arguments={"load": 1.0, "extra": 1}), generation="ver-0001")
    with pytest.raises(ToolRuntimeError, match="idempotency"):
        runtime.execute(_call(key="idem-1", arguments={"load": 3.0}), generation="ver-0001")
    assert [entry["event"] for entry in runtime.audit.entries()] == [
        "started",
        "succeeded",
        "idempotent_replay",
    ]


@pytest.mark.parametrize("value", [10**1000, float("nan"), float("inf"), float("-inf")])
def test_runtime_rejects_extreme_numeric_arguments_without_raw_errors(
    tmp_path, value: int | float
) -> None:
    runtime, _state = _runtime(tmp_path)
    with pytest.raises(ToolRuntimeError, match="^tool arguments violate descriptor schema$"):
        runtime.execute(_call(arguments={"load": value}), generation="ver-0001")


def test_runtime_exposes_only_bounded_typed_handler_diagnostic(tmp_path) -> None:
    class TypedHandlerFailure(RuntimeError):
        def __init__(self, code: object, path: object) -> None:
            self.code = code
            self.path = path
            super().__init__("secret handler body must never cross the public boundary")

    def typed_failure(_invocation):
        raise TypedHandlerFailure(
            "unknown_field",
            "analysis.parameters.density_kg_m3",
        )

    runtime, _state = _runtime(tmp_path / "typed", typed_failure)
    with pytest.raises(ToolRuntimeError, match="^tool execution failed$") as captured:
        runtime.execute(_call(), generation="ver-0001")
    assert captured.value.diagnostic_code == "unknown_field"
    assert captured.value.diagnostic_path == "analysis.parameters.density_kg_m3"
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None
    assert "secret handler body" not in str(captured.value)
    assert "secret handler body" not in repr(captured.value)
    assert "secret handler body" not in runtime.audit.path.read_text(encoding="utf-8")

    def malformed_diagnostic(_invocation):
        raise TypedHandlerFailure("INVALID CODE secret", "../../private/secret")

    malformed_runtime, _state = _runtime(tmp_path / "malformed", malformed_diagnostic)
    with pytest.raises(ToolRuntimeError) as malformed:
        malformed_runtime.execute(_call(), generation="ver-0001")
    assert malformed.value.diagnostic_code is None
    assert malformed.value.diagnostic_path is None

    class HostilePropertyFailure(RuntimeError):
        @property
        def code(self):
            raise RuntimeError("ATTRIBUTE_GETTER_SECRET")

        @property
        def path(self):
            raise RuntimeError("PATH_GETTER_SECRET")

    def hostile_property(_invocation):
        raise HostilePropertyFailure("hostile property body")

    hostile_runtime, _state = _runtime(tmp_path / "hostile-property", hostile_property)
    with pytest.raises(ToolRuntimeError, match="^tool execution failed$") as hostile:
        hostile_runtime.execute(_call(), generation="ver-0001")
    assert hostile.value.diagnostic_code is None
    assert hostile.value.diagnostic_path is None

    class HostileString(str):
        def __len__(self):
            raise RuntimeError("STRING_SUBCLASS_SECRET")

    def hostile_string(_invocation):
        raise TypedHandlerFailure(HostileString("unknown_field"), HostileString("analysis.path"))

    string_runtime, _state = _runtime(tmp_path / "hostile-string", hostile_string)
    with pytest.raises(ToolRuntimeError, match="^tool execution failed$") as hostile_string_error:
        string_runtime.execute(_call(), generation="ver-0001")
    assert hostile_string_error.value.diagnostic_code is None
    assert hostile_string_error.value.diagnostic_path is None


def test_runtime_suppresses_stale_results_and_requires_approval_or_containment(tmp_path) -> None:
    runtime, state = _runtime(tmp_path, lambda _args: state.update(generation="ver-0002") or {"output": {"factor": 1.0}})
    with pytest.raises(StaleGenerationError):
        runtime.execute(_call(), generation="ver-0001")

    registry = ToolRegistry()
    registry.register(
        _descriptor(tool_id="cam.simulate", tool_number=45, approval_required=True, containment="contained"),
        lambda _args: {"output": {"factor": 1.0}},
    )
    gated = ToolRuntime(registry, ToolAudit(tmp_path / "gated.jsonl"), generation_supplier=lambda: "ver-0001")
    from model_router.router import ProviderToolCall

    call = ProviderToolCall("id", "cam.simulate", {"load": 1.0}, "id")
    with pytest.raises(ToolApprovalRequired):
        gated.execute(call, generation="ver-0001")
    with pytest.raises(ToolRuntimeError, match="containment"):
        gated.execute(call, generation="ver-0001", approved_tool_ids=frozenset({"cam.simulate"}))


def test_runtime_propagates_cancellation_to_a_running_handler(tmp_path) -> None:
    cancellation = Event()
    entered = Event()

    def handler(invocation):
        entered.set()
        while True:
            invocation.checkpoint()
            invocation.cancelled.wait(0.005)

    runtime, _state = _runtime(tmp_path, handler)
    timer = Timer(0.03, cancellation.set)
    timer.start()
    try:
        with pytest.raises(ToolCancelledError):
            runtime.execute(_call(), generation="ver-0001", cancelled=cancellation)
    finally:
        timer.join()

    assert entered.is_set()
    assert runtime.audit.entries()[-1]["event"] == "cancelled"


def test_runtime_timeout_signals_attempt_and_retries_only_within_descriptor_bound(tmp_path) -> None:
    attempts = []

    def handler(invocation):
        attempts.append(invocation)
        if len(attempts) == 1:
            invocation.cancelled.wait(1)
        return {"output": {"factor": invocation["load"]}}

    registry = ToolRegistry()
    registry.register(_descriptor(timeout_s=0.02, max_retries=1), handler)
    runtime = ToolRuntime(
        registry,
        ToolAudit(tmp_path / "retry-audit.jsonl"),
        generation_supplier=lambda: "ver-0001",
    )

    result = runtime.execute(_call(), generation="ver-0001")

    assert result.output == {"factor": 2.0}
    assert len(attempts) == 2
    assert attempts[0].cancelled.is_set()
    assert not attempts[1].cancelled.is_set()


def test_tool_result_rejects_paths_and_accepts_opaque_hash_bound_artifacts(tmp_path) -> None:
    digest = "a" * 64

    def valid(_invocation):
        return {
            "output": {"factor": 1.0},
            "artifacts": [
                {
                    "id": "artifact-1",
                    "kind": "stress_result",
                    "media_type": "application/json",
                    "sha256": digest,
                    "size_bytes": 12,
                    "generation": "ver-0001",
                }
            ],
        }

    runtime, _state = _runtime(tmp_path, valid)
    assert runtime.execute(_call(), generation="ver-0001").artifacts[0]["id"] == "artifact-1"

    def leaked_path(_invocation):
        value = valid(_invocation)
        value["artifacts"][0]["path"] = "/private/result.json"
        return value

    runtime, _state = _runtime(tmp_path / "leaked", leaked_path)
    with pytest.raises(ToolRuntimeError):
        runtime.execute(_call(), generation="ver-0001")

    def path_shaped_id(_invocation):
        value = valid(_invocation)
        value["artifacts"][0]["id"] = "/private/result.json"
        return value

    runtime, _state = _runtime(tmp_path / "path-shaped-id", path_shaped_id)
    with pytest.raises(ToolRuntimeError):
        runtime.execute(_call(), generation="ver-0001")

    def foreign_generation(_invocation):
        value = valid(_invocation)
        value["artifacts"][0]["generation"] = "ver-0002"
        return value

    runtime, _state = _runtime(tmp_path / "foreign-generation", foreign_generation)
    with pytest.raises(ToolRuntimeError, match="failed"):
        runtime.execute(_call(), generation="ver-0001")


def test_tool_audit_chain_detects_tampering(tmp_path) -> None:
    audit = ToolAudit(tmp_path / "audit.jsonl")
    audit.append("started", {"tool_id": "stress.static"})
    path = audit.path
    record = json.loads(path.read_text().strip())
    record["tool_id"] = "tampered"
    path.write_text(json.dumps(record) + "\n")
    with pytest.raises(ToolAuditError, match="hash chain"):
        audit.entries()


class _ScriptedModel:
    model_id = "fake-runtime-model"

    def __init__(self):
        self.round = 0

    def complete_turn(self, _messages, _tools, _max_tokens):
        self.round += 1
        if self.round == 1:
            return {
                "content": "compute",
                "tool_calls": [
                    {"call_id": "call-1", "tool_id": "stress.static", "arguments": '{"load": 3}'},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
        return {"content": "done", "tool_calls": [], "usage": {"input_tokens": 1, "output_tokens": 1}}


def test_runtime_runs_multiple_router_governed_rounds_and_binds_results(tmp_path) -> None:
    runtime, _state = _runtime(tmp_path)
    model = _ScriptedModel()
    router = Router(
        ledger=Ledger(cap_usd=1.0, path=tmp_path / "budget.json"),
        models={"mid": model, "strong": model},
    )

    transcript = runtime.run_turns(
        router,
        task="cad_generation",
        messages=[{"role": "user", "content": "analyze the load"}],
        generation="ver-0001",
    )

    assert [item["role"] for item in transcript] == ["user", "assistant", "tool", "assistant"]
    assert transcript[2]["tool_call_id"] == "call-1"
    assert json.loads(transcript[2]["content"])["output"] == {"factor": 3}
    assert len(router.ledger.calls) == 2


def test_runtime_rejects_repeated_call_ids_across_rounds(tmp_path) -> None:
    class Repeating(_ScriptedModel):
        def complete_turn(self, _messages, _tools, _max_tokens):
            return {
                "content": "again",
                "tool_calls": [
                    {"call_id": "call-1", "tool_id": "stress.static", "arguments": '{"load": 3}'},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }

    runtime, _state = _runtime(tmp_path)
    router = Router(
        ledger=Ledger(cap_usd=1.0, path=tmp_path / "budget.json"),
        models={"mid": Repeating(), "strong": Repeating()},
    )
    with pytest.raises(ToolRuntimeError, match="repeated"):
        runtime.run_turns(
            router,
            task="cad_generation",
            messages=[{"role": "user", "content": "x"}],
            generation="ver-0001",
        )
