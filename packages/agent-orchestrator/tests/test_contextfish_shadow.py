from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

import pytest

import agent_orchestrator.contextfish_shadow as shadow_module
from agent_orchestrator.contextfish_shadow import (
    ContextFishShadowError,
    ContextFishShadowResult,
    ContextFishSubprocessObserver,
    build_shadow_snapshot,
    normalize_observer_result,
)
from agent_orchestrator.coordinator import AssistantCoordinator
from agent_orchestrator.production import (
    CONTEXTFISH_BINARY_ENV,
    CONTEXTFISH_MODE_ENV,
    _contextfish_observer_from_environment,
)
from agent_orchestrator.tool_discovery import CapabilityRegistry, ProviderDescriptor
from model_router.router import ProviderToolCall, ProviderToolTurn


HASH = hashlib.sha256(b"contextfish-test-artifact").hexdigest()
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def _descriptor(tool_id: str = "geometry.make") -> ProviderDescriptor:
    return ProviderDescriptor(
        protocol_version=1,
        provider_id="provider.geometry",
        tool_id=tool_id,
        version="1.0.0",
        description="Produce bounded geometry",
        input_schema=SCHEMA,
        output_schema={"type": "object", "additionalProperties": True},
        category="geometry",
        risk_class="mutation",
        required_containment="contained",
        required_capabilities=(),
        produced_artifact_types=("step",),
        required_evidence=("validity",),
        timeout_seconds=10,
        cancellation_behavior="cooperative",
    )


class _Router:
    def call_tool_turn(self, _task, _messages, _tools, **_kwargs):
        return ProviderToolTurn(
            "",
            (
                ProviderToolCall(
                    call_id="provider-call-1",
                    tool_id="geometry.make",
                    arguments={},
                    idempotency_key="provider-key-1",
                ),
            ),
            input_tokens=1,
            output_tokens=1,
        )


class _Runtime:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def execute(self, call, *, generation, **_kwargs):
        self.calls.append(call)
        return {
            "output": {},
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


class _Observer:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.calls: list[tuple[object, tuple[str, ...], threading.Event]] = []

    def observe(self, snapshot, *, baseline_action_ids, cancelled):
        self.calls.append((snapshot, baseline_action_ids, cancelled))
        if self.failure is not None:
            raise self.failure
        return ContextFishShadowResult(
            state="completed",
            world_sha256=snapshot.world_sha256,
            policy_sha256=snapshot.policy_sha256,
            result_sha256="0" * 64,  # adapter must replace this untrusted digest
            position_sha256=hashlib.sha256(b"compiled-position").hexdigest(),
            recommended_action_ids=tuple(dict.fromkeys(baseline_action_ids)),
            threat_ids=("threat-forcing-1",),
            budget=(("completed_depth", 2), ("nodes", 17)),
        )


def _coordinator(tmp_path: Path, observer=None):
    runtime = _Runtime()
    coordinator = AssistantCoordinator(
        tmp_path,
        registry=CapabilityRegistry([_descriptor()]),
        runtime=runtime,
        router=_Router(),
        shadow_observer=observer,
        max_repair_attempts=0,
    )
    return coordinator, runtime


def _snapshot():
    return build_shadow_snapshot(
        request_sha256=hashlib.sha256(b"request").hexdigest(),
        facts=[
            {
                "fact_sha256": hashlib.sha256(b"fact").hexdigest(),
                "item_count": 1,
                "value_kind": "string",
            }
        ],
        requirements=[
            {
                "kind": "geometric",
                "requirement_id": "req-shadow-1",
                "source_sha256": hashlib.sha256(b"user").hexdigest(),
                "status": "active",
                "text_sha256": hashlib.sha256(b"private requirement").hexdigest(),
            }
        ],
        attachment_hashes=[
            {"media_type": "model/step", "sha256": HASH, "size_bytes": 128}
        ],
        descriptors=[
            {
                "action_id": "geometry.make",
                "approval_required": False,
                "category": "geometry",
                "produced_artifact_types": ["step"],
                "provider_id": "provider.geometry",
                "required_capabilities": [],
                "required_containment": "contained",
                "required_evidence": ["validity"],
                "risk_class": "moderate",
                "timeout_milliseconds": 10_000,
                "tool_id": "geometry.make",
                "tool_version": "1.0.0",
            }
        ],
        registry_fingerprint=hashlib.sha256(b"registry").hexdigest(),
        policy_version="test-policy@1",
    )


def _large_snapshot():
    def long_identifier(prefix: str, index: int) -> str:
        return f"{prefix}-{index}-" + "x" * 230

    descriptors = []
    for index in range(128):
        tool_id = f"geometry.make-{index:03d}"
        descriptors.append(
            {
                "action_id": tool_id,
                "approval_required": False,
                "category": "geometry",
                "produced_artifact_types": [
                    long_identifier("artifact-a", index),
                    long_identifier("artifact-b", index),
                ],
                "provider_id": "provider.geometry",
                "required_capabilities": [
                    long_identifier("capability-a", index),
                    long_identifier("capability-b", index),
                ],
                "required_containment": "contained",
                "required_evidence": [
                    long_identifier("evidence-a", index),
                    long_identifier("evidence-b", index),
                ],
                "risk_class": "moderate",
                "timeout_milliseconds": 10_000,
                "tool_id": tool_id,
                "tool_version": "1.0.0",
            }
        )
    snapshot = build_shadow_snapshot(
        request_sha256=hashlib.sha256(b"large-request").hexdigest(),
        facts=(),
        requirements=(),
        attachment_hashes=(),
        descriptors=descriptors,
        registry_fingerprint=hashlib.sha256(b"large-registry").hexdigest(),
        policy_version="test-policy@1",
    )
    assert 128 * 1024 < len(snapshot.canonical_json) <= 256 * 1024
    return snapshot


def _hash_vector_snapshot(*, reversed_input: bool):
    facts = [
        {
            "fact_sha256": hashlib.sha256(label).hexdigest(),
            "item_count": count,
            "value_kind": kind,
        }
        for label, count, kind in (
            (b"fact-zeta", 3, "array"),
            (b"fact-alpha", 1, "boolean"),
        )
    ]
    requirements = [
        {
            "kind": "safety",
            "requirement_id": "req-zeta",
            "source_sha256": hashlib.sha256(b"source-zeta").hexdigest(),
            "status": "active",
            "text_sha256": hashlib.sha256(b"requirement-zeta").hexdigest(),
        },
        {
            "kind": "owner",
            "requirement_id": "req-alpha",
            "source_sha256": hashlib.sha256(b"source-alpha").hexdigest(),
            "status": "locked",
            "text_sha256": hashlib.sha256(b"requirement-alpha").hexdigest(),
        },
    ]
    attachments = [
        {
            "media_type": "model/step",
            "sha256": hashlib.sha256(b"attachment-zeta").hexdigest(),
            "size_bytes": 512,
        },
        {
            "media_type": "application/json",
            "sha256": hashlib.sha256(b"attachment-alpha").hexdigest(),
            "size_bytes": 17,
        },
    ]
    descriptors = [
        {
            "action_id": "zeta.verify",
            "approval_required": True,
            "category": "validation",
            "produced_artifact_types": ["report", "evidence"],
            "provider_id": "provider.validation",
            "required_capabilities": ["network", "filesystem"],
            "required_containment": "strong",
            "required_evidence": ["validity", "provenance"],
            "risk_class": "high",
            "timeout_milliseconds": 12_345,
            "tool_id": "zeta.verify",
            "tool_version": "2.0.0",
        },
        {
            "action_id": "alpha.inspect",
            "approval_required": False,
            "category": "inspection",
            "produced_artifact_types": ["metadata"],
            "provider_id": "provider.local",
            "required_capabilities": [],
            "required_containment": "contained",
            "required_evidence": ["inspection"],
            "risk_class": "low",
            "timeout_milliseconds": 1_250,
            "tool_id": "alpha.inspect",
            "tool_version": "1.2.3",
        },
    ]
    if reversed_input:
        facts.reverse()
        requirements.reverse()
        attachments.reverse()
        descriptors.reverse()
        for descriptor in descriptors:
            for field in (
                "produced_artifact_types",
                "required_capabilities",
                "required_evidence",
            ):
                descriptor[field].reverse()
    return build_shadow_snapshot(
        request_sha256=hashlib.sha256(b"vector-request").hexdigest(),
        facts=facts,
        requirements=requirements,
        attachment_hashes=attachments,
        descriptors=descriptors,
        registry_fingerprint=hashlib.sha256(b"vector-registry").hexdigest(),
        policy_version="contextfish-policy@1",
    )


def test_snapshot_is_closed_body_free_canonical_and_immutable() -> None:
    snapshot = _snapshot()
    first = snapshot.canonical_json
    mapping = snapshot.to_mapping()
    mapping["facts"].append({"forged": "body"})

    assert snapshot.canonical_json == first
    assert json.dumps(snapshot.to_mapping(), sort_keys=True).encode() not in {b""}
    assert b"private requirement" not in first
    assert b"description" not in first
    assert b"arguments" not in first
    assert tuple(snapshot.action_ids) == ("geometry.make",)

    invalid = _snapshot().to_mapping()["requirements"][0] | {"text": "leak"}
    with pytest.raises(ContextFishShadowError, match="requirement_schema_invalid"):
        build_shadow_snapshot(
            request_sha256=hashlib.sha256(b"request").hexdigest(),
            facts=(),
            requirements=[invalid],
            attachment_hashes=(),
            descriptors=(),
            registry_fingerprint=hashlib.sha256(b"registry").hexdigest(),
            policy_version="test-policy@1",
        )


def test_snapshot_ordering_has_fixed_cross_language_hash_vector() -> None:
    expected_world = "e7c852db6b184ada669596b383d59e12b879abbe9e205de9627ee67671dd1c69"
    expected_policy = "f5388c5ccbc9c0e1f70f0bc83bfe9adea37188831ad100de748ae13edffeb18e"
    forward = _hash_vector_snapshot(reversed_input=False)
    reverse = _hash_vector_snapshot(reversed_input=True)

    assert forward.canonical_json == reverse.canonical_json
    assert forward.world_sha256 == reverse.world_sha256 == expected_world
    assert forward.policy_sha256 == reverse.policy_sha256 == expected_policy


@pytest.mark.parametrize(
    ("field", "diagnostic"),
    [
        ("facts", "fact_hash_duplicate"),
        ("requirements", "requirement_id_duplicate"),
        ("attachment_hashes", "attachment_hash_duplicate"),
        ("descriptors", "descriptor_action_duplicate"),
    ],
)
def test_snapshot_rejects_duplicate_primary_identities(
    field: str, diagnostic: str
) -> None:
    vector = _hash_vector_snapshot(reversed_input=False).to_mapping()
    vector[field].append(dict(vector[field][0]))
    with pytest.raises(ContextFishShadowError, match=diagnostic):
        build_shadow_snapshot(
            request_sha256=vector["request_sha256"],
            facts=vector["facts"],
            requirements=vector["requirements"],
            attachment_hashes=vector["attachment_hashes"],
            descriptors=vector["descriptors"],
            registry_fingerprint=vector["registry_fingerprint"],
            policy_version=vector["policy_version"],
        )


def test_snapshot_rejects_duplicate_descriptor_list_identity() -> None:
    vector = _hash_vector_snapshot(reversed_input=False).to_mapping()
    vector["descriptors"][0]["required_evidence"].append(
        vector["descriptors"][0]["required_evidence"][0]
    )
    with pytest.raises(ContextFishShadowError, match="descriptor_list_duplicate"):
        build_shadow_snapshot(
            request_sha256=vector["request_sha256"],
            facts=vector["facts"],
            requirements=vector["requirements"],
            attachment_hashes=vector["attachment_hashes"],
            descriptors=vector["descriptors"],
            registry_fingerprint=vector["registry_fingerprint"],
            policy_version=vector["policy_version"],
        )


def test_normalized_result_hash_binds_distinct_compiled_position() -> None:
    snapshot = _snapshot()

    def result(position_label: bytes):
        return normalize_observer_result(
            ContextFishShadowResult(
                state="completed",
                world_sha256=snapshot.world_sha256,
                policy_sha256=snapshot.policy_sha256,
                result_sha256="0" * 64,
                position_sha256=hashlib.sha256(position_label).hexdigest(),
                recommended_action_ids=("geometry.make",),
            ),
            snapshot=snapshot,
        )

    first = result(b"compiled-position-alpha")
    second = result(b"compiled-position-zeta")

    assert first.position_sha256 != first.world_sha256
    assert first.result_sha256 != second.result_sha256


@pytest.mark.parametrize(
    ("policy_version", "media_type", "diagnostic"),
    [
        ("policy-\N{LATIN SMALL LETTER E WITH ACUTE}", "model/step", "policy_version_invalid"),
        ("policy@1", "model/st\N{LATIN SMALL LETTER E WITH ACUTE}p", "attachment_media_type_invalid"),
    ],
)
def test_snapshot_rejects_non_ascii_hash_inputs(
    policy_version: str, media_type: str, diagnostic: str
) -> None:
    with pytest.raises(ContextFishShadowError, match=diagnostic):
        build_shadow_snapshot(
            request_sha256=hashlib.sha256(b"request").hexdigest(),
            facts=(),
            requirements=(),
            attachment_hashes=[
                {"media_type": media_type, "sha256": HASH, "size_bytes": 1}
            ],
            descriptors=(),
            registry_fingerprint=hashlib.sha256(b"registry").hexdigest(),
            policy_version=policy_version,
        )


def test_default_none_preserves_baseline_without_shadow_event(tmp_path: Path) -> None:
    coordinator, runtime = _coordinator(tmp_path)

    outcome = coordinator.start_turn("Create a generic support component.")

    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    assert "contextfish_shadow_compared" not in {
        event["kind"] for event in coordinator.replay_events(outcome.turn_id)
    }


def test_shadow_runs_after_durable_plan_and_before_execution(tmp_path: Path) -> None:
    observer = _Observer()
    coordinator, runtime = _coordinator(tmp_path, observer)

    outcome = coordinator.start_turn(
        "Create a generic support component for /Users/example/secret.step.",
        facts={"api_key": "sk-fixture-token-placeholder", "width_mm": 12.0},
    )

    events = coordinator.replay_events(outcome.turn_id)
    kinds = [event["kind"] for event in events]
    assert outcome.status == "completed"
    assert len(observer.calls) == len(runtime.calls) == 1
    assert kinds.index("plan_created") < kinds.index("contextfish_shadow_compared")
    assert kinds.index("contextfish_shadow_compared") < kinds.index(
        "plan_execution_started"
    )
    audit = next(
        event["payload"] for event in events if event["kind"] == "contextfish_shadow_compared"
    )
    assert set(audit) == {
        "agreement",
        "baseline_action_ids",
        "budget",
        "diagnostic_code",
        "policy_sha256",
        "recommended_action_ids",
        "request_sha256",
        "result_sha256",
        "schema_version",
        "state",
        "threat_ids",
        "world_sha256",
    }
    assert audit["state"] == "completed"
    assert audit["agreement"] == "exact"
    assert audit["result_sha256"] != "0" * 64
    serialized = json.dumps(audit, sort_keys=True).casefold()
    for forbidden in ("/users/", "sk-fixture", "stderr", "arguments"):
        assert forbidden not in serialized


def test_observer_failure_is_normalized_without_affecting_execution(tmp_path: Path) -> None:
    observer = _Observer(
        RuntimeError(
            "/Users/example and sk-fixture-token-placeholder must not leak"
        )
    )
    coordinator, runtime = _coordinator(tmp_path, observer)

    outcome = coordinator.start_turn("Create a generic support component.")

    audit = next(
        event["payload"]
        for event in coordinator.replay_events(outcome.turn_id)
        if event["kind"] == "contextfish_shadow_compared"
    )
    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    assert audit["state"] == "unavailable"
    assert audit["agreement"] == "not_compared"
    assert audit["diagnostic_code"] == "observer_failure"
    assert "private" not in json.dumps(audit).casefold()


class _CancellationMutatingObserver:
    def __init__(self) -> None:
        self.cancelled = None

    def observe(self, _snapshot, *, baseline_action_ids, cancelled):
        del baseline_action_ids
        self.cancelled = cancelled
        cancelled.set()


def test_observer_cannot_mutate_turn_cancellation_or_suppress_failure_audit(
    tmp_path: Path,
) -> None:
    observer = _CancellationMutatingObserver()
    coordinator, runtime = _coordinator(tmp_path, observer)

    outcome = coordinator.start_turn("Create a generic support component.")

    audit = next(
        event["payload"]
        for event in coordinator.replay_events(outcome.turn_id)
        if event["kind"] == "contextfish_shadow_compared"
    )
    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    assert observer.cancelled is not None
    assert not hasattr(observer.cancelled, "set")
    assert audit["state"] == "unavailable"
    assert audit["diagnostic_code"] == "observer_failure"


class _SecretThreatObserver:
    def observe(self, snapshot, *, baseline_action_ids, cancelled):
        del baseline_action_ids, cancelled
        return ContextFishShadowResult(
            state="completed",
            world_sha256=snapshot.world_sha256,
            policy_sha256=snapshot.policy_sha256,
            result_sha256="0" * 64,
            position_sha256=hashlib.sha256(b"compiled-position").hexdigest(),
            recommended_action_ids=("geometry.make",),
            threat_ids=("sk-test-key-placeholder",),
        )


def test_secret_like_threat_id_is_rejected_before_audit_persistence(
    tmp_path: Path,
) -> None:
    coordinator, runtime = _coordinator(tmp_path, _SecretThreatObserver())

    outcome = coordinator.start_turn("Create a generic support component.")

    audit = next(
        event["payload"]
        for event in coordinator.replay_events(outcome.turn_id)
        if event["kind"] == "contextfish_shadow_compared"
    )
    serialized = json.dumps(audit, sort_keys=True)
    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    assert audit["state"] == "invalid"
    assert audit["diagnostic_code"] == "threat_invalid"
    assert audit["threat_ids"] == []
    assert "sk-test-key-placeholder" not in serialized


def test_invalid_policy_metadata_is_audited_without_observation_or_baseline_change(
    tmp_path: Path,
) -> None:
    observer = _Observer()
    coordinator, runtime = _coordinator(tmp_path, observer)

    outcome = coordinator.start_turn(
        "Create a generic support component.",
        settings={"validation_policy_version": "private-policy-\N{LATIN SMALL LETTER E WITH ACUTE}"},
    )

    audit = next(
        event["payload"]
        for event in coordinator.replay_events(outcome.turn_id)
        if event["kind"] == "contextfish_shadow_compared"
    )
    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    assert observer.calls == []
    assert audit["state"] == "invalid"
    assert audit["diagnostic_code"] == "snapshot_invalid"
    assert "private-policy" not in json.dumps(audit)


class _CancelObserver:
    def __init__(self) -> None:
        self.entered = threading.Event()

    def observe(self, snapshot, *, baseline_action_ids, cancelled):
        del baseline_action_ids
        self.entered.set()
        assert cancelled.wait(timeout=3)
        return ContextFishShadowResult(
            state="canceled",
            world_sha256=snapshot.world_sha256,
            policy_sha256=snapshot.policy_sha256,
            result_sha256="1" * 64,
            diagnostic_code="turn_canceled",
        )


def test_cancel_during_shadow_suppresses_late_event_and_execution(tmp_path: Path) -> None:
    observer = _CancelObserver()
    coordinator, runtime = _coordinator(tmp_path, observer)
    observed_turn_ids: list[str] = []
    result: dict[str, object] = {}

    thread = threading.Thread(
        target=lambda: result.setdefault(
            "outcome",
            coordinator.start_turn_observed(
                "Create a generic support component.",
                on_turn_started=observed_turn_ids.append,
            ),
        )
    )
    thread.start()
    assert observer.entered.wait(timeout=3)
    canceled = coordinator.cancel_turn(observed_turn_ids[0])
    thread.join(timeout=3)

    assert canceled.status == "canceled"
    assert result["outcome"].status == "canceled"
    assert not runtime.calls
    assert "contextfish_shadow_compared" not in {
        event["kind"] for event in coordinator.replay_events(observed_turn_ids[0])
    }


def _write_cei_fixture(
    path: Path, *, stall: bool = False, wrong_world: bool = False
) -> None:
    source = f"""#!/usr/bin/env python3
import hashlib
import json
import os
import sys
import time

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(\",\", \":\"), ensure_ascii=True).encode()

position = None
for line in sys.stdin:
    request = json.loads(line)
    command = request[\"command\"]
    if command == \"hello\":
        if {stall!r}:
            time.sleep(10)
        print(json.dumps({{"protocol": request["protocol"], "request_id": request["request_id"], "response": "ready", "ready_for": "hello", "engine_version": "contextfish-test@1", "max_line_bytes": 262144}}), flush=True)
    elif command == \"position\":
        position = request[\"shadow_snapshot\"]
        print(json.dumps({{"protocol": request["protocol"], "request_id": request["request_id"], "response": "ready", "ready_for": "position", "engine_version": "contextfish-test@1", "max_line_bytes": 262144}}), flush=True)
    elif command == \"go\":
        assert request[\"mode\"] == \"acquisition\"
        assert \"OPENAI_API_KEY\" not in os.environ
        world = hashlib.sha256(canonical(position)).hexdigest()
        if {wrong_world!r}:
            world = "0" * 64
        position_sha = hashlib.sha256(canonical({{"compiled": position}})).hexdigest()
        policy = hashlib.sha256(canonical({{"policy_version": position["policy_version"]}})).hexdigest()
        tt = {{"probes": 3, "stores": 1, "hits": 1, "misses": 2, "collisions": 0, "rejected_moves": 0}}
        score = {{"authority": 1, "relevance": 1, "maturity": 1, "freshness": 1, "exact_binding": 1, "corroboration": 1, "directness": 1, "source_test_dependency_coverage": 1, "hypothesis_support": 1, "hypothesis_opposition": 0, "novelty": 1, "information_gain": 1, "forcing_coverage": 0, "stability": 1, "contradiction": 0, "redundancy": 0, "untrusted": 0, "risk": 0, "safety_exposure": 0, "cost": -1, "repetition": 0, "total": 11}}
        pvs = [{{"rank": 1, "score": 5, "steps": [{{"action_id": "geometry.make", "conditional_on": None}}]}}]
        info = {{"protocol": request["protocol"], "request_id": request["request_id"], "response": "info", "mode": "acquisition", "depth": 2, "completed_iteration": 2, "nodes": 7, "score": score, "tt": tt, "threat_ids": [], "position_sha256": position_sha, "world_sha256": world, "policy_sha256": policy, "pvs": pvs, "cancellation_polls": 1, "cancellation_poll_node_bound": 64}}
        print(json.dumps(info), flush=True)
        best = {{"protocol": request["protocol"], "request_id": request["request_id"], "response": "bestmove", "outcome": {{"kind": "actions", "ranked_action_ids": ["geometry.make"]}}, "completed_depth": 2, "completed_iteration": 2, "nodes": 7, "score": score, "tt": tt, "threat_ids": [], "evidence_epoch": 0, "budget": {{"actions_remaining": 3, "tokens_remaining": 0, "spend_micros_remaining": 0}}, "position_sha256": position_sha, "world_sha256": world, "policy_sha256": policy, "result_sha256": "f" * 64, "pvs": pvs, "cancellation_polls": 1, "cancellation_poll_node_bound": 64}}
        print(json.dumps(best), flush=True)
        break
    elif command == \"stop\":
        break
"""
    path.write_text(source, encoding="utf-8")
    path.chmod(0o700)


def test_subprocess_observer_is_lazy_scrubs_secrets_and_speaks_bounded_cei(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / "fake-contextfish"
    _write_cei_fixture(binary)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fixture-token-placeholder")
    observer = ContextFishSubprocessObserver(
        binary.resolve(), working_directory=(tmp_path / "work").resolve()
    )

    result = observer.observe(
        _snapshot(),
        baseline_action_ids=("geometry.make",),
        cancelled=threading.Event(),
    )

    assert result.state == "completed"
    assert result.recommended_action_ids == ("geometry.make",)
    assert result.world_sha256 == _snapshot().world_sha256
    assert result.policy_sha256 == _snapshot().policy_sha256
    assert result.position_sha256 is not None
    assert result.position_sha256 != result.world_sha256


def test_subprocess_observer_rejects_wrong_world_with_valid_distinct_position(
    tmp_path: Path,
) -> None:
    binary = tmp_path / "wrong-world-contextfish"
    _write_cei_fixture(binary, wrong_world=True)
    observer = ContextFishSubprocessObserver(
        binary.resolve(), working_directory=(tmp_path / "wrong-world").resolve()
    )

    result = observer.observe(
        _snapshot(),
        baseline_action_ids=("geometry.make",),
        cancelled=threading.Event(),
    )

    assert result.state == "invalid"
    assert result.diagnostic_code == "snapshot_hash_mismatch"


@pytest.mark.parametrize(
    "raw",
    (
        b'{"protocol":"contextfish.cei.v1","protocol":"other"}',
        b'{"protocol":"contextfish.cei.v1","score":NaN}',
    ),
)
def test_subprocess_response_parser_rejects_noncanonical_json(raw: bytes) -> None:
    with pytest.raises(ContextFishShadowError, match="malformed_json"):
        ContextFishSubprocessObserver._response(raw)


def test_selector_registration_failure_is_reaped_and_baseline_continues(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / "selector-failure-contextfish"
    _write_cei_fixture(binary)
    observer = ContextFishSubprocessObserver(
        binary.resolve(), working_directory=(tmp_path / "selector-work").resolve()
    )
    spawned = []
    real_popen = shadow_module.subprocess.Popen

    def tracking_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        spawned.append(process)
        return process

    class RegistrationFailureSelector:
        def register(self, *_args, **_kwargs):
            raise OSError("simulated selector registration failure")

        def close(self):
            raise OSError("simulated selector close failure")

    monkeypatch.setattr(shadow_module.subprocess, "Popen", tracking_popen)
    monkeypatch.setattr(
        shadow_module.selectors,
        "DefaultSelector",
        RegistrationFailureSelector,
    )
    coordinator, runtime = _coordinator(tmp_path / "coordinator", observer)

    outcome = coordinator.start_turn("Create a generic support component.")

    audit = next(
        event["payload"]
        for event in coordinator.replay_events(outcome.turn_id)
        if event["kind"] == "contextfish_shadow_compared"
    )
    assert outcome.status == "completed"
    assert len(runtime.calls) == 1
    assert audit["state"] == "unavailable"
    assert audit["diagnostic_code"] == "process_io_failed"
    assert len(spawned) == 1
    assert spawned[0].poll() is not None


def test_windows_shadow_mode_is_truthfully_unsupported_before_spawn(
    tmp_path: Path, monkeypatch
) -> None:
    observer = ContextFishSubprocessObserver(
        (tmp_path / "unused-contextfish.exe").resolve(),
        working_directory=(tmp_path / "windows-work").resolve(),
    )
    monkeypatch.setattr(shadow_module.os, "name", "nt")
    monkeypatch.setattr(
        shadow_module.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("Windows v1 must not spawn"),
    )

    result = observer.observe(
        _snapshot(), baseline_action_ids=(), cancelled=threading.Event()
    )

    assert result.state == "unsupported"
    assert result.diagnostic_code == "platform_pipe_io"


def test_missing_binary_and_timeout_are_normalized_lazily(tmp_path: Path) -> None:
    missing = ContextFishSubprocessObserver(
        (tmp_path / "missing-contextfish").resolve(),
        working_directory=(tmp_path / "missing-work").resolve(),
    )
    assert missing.observe(
        _snapshot(), baseline_action_ids=(), cancelled=threading.Event()
    ).state == "unavailable"

    stalling_binary = tmp_path / "stalling-contextfish"
    _write_cei_fixture(stalling_binary, stall=True)
    stalling = ContextFishSubprocessObserver(
        stalling_binary.resolve(),
        working_directory=(tmp_path / "stall-work").resolve(),
        hard_timeout_ms=50,
        soft_timeout_ms=25,
    )
    started = time.monotonic()
    result = stalling.observe(
        _snapshot(), baseline_action_ids=(), cancelled=threading.Event()
    )
    assert result.state == "timed_out"
    assert time.monotonic() - started < 1.0


@pytest.mark.skipif(shadow_module.os.name != "posix", reason="POSIX pipe behavior")
def test_position_write_timeout_is_bounded_and_child_is_reaped(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / "nonreading-contextfish"
    binary.write_text(
        """#!/usr/bin/env python3
import json
import sys
import time

request = json.loads(sys.stdin.readline())
print(json.dumps({
    "protocol": request["protocol"],
    "request_id": request["request_id"],
    "response": "ready",
    "ready_for": "hello",
    "engine_version": "contextfish-test@1",
    "max_line_bytes": 262144,
}), flush=True)
time.sleep(10)
""",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    spawned = []
    real_popen = shadow_module.subprocess.Popen

    def tracking_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        spawned.append(process)
        return process

    monkeypatch.setattr(shadow_module.subprocess, "Popen", tracking_popen)
    observer = ContextFishSubprocessObserver(
        binary.resolve(),
        working_directory=(tmp_path / "nonreading-work").resolve(),
        hard_timeout_ms=75,
        soft_timeout_ms=25,
        cancel_grace_ms=25,
    )

    started = time.monotonic()
    result = observer.observe(
        _large_snapshot(), baseline_action_ids=(), cancelled=threading.Event()
    )
    elapsed = time.monotonic() - started

    assert result.state == "timed_out"
    assert result.diagnostic_code == "hard_timeout"
    assert elapsed < 1.0
    assert len(spawned) == 1
    assert spawned[0].returncode is not None


def test_production_environment_is_default_off_and_shadow_is_lazy(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv(CONTEXTFISH_MODE_ENV, raising=False)
    monkeypatch.delenv(CONTEXTFISH_BINARY_ENV, raising=False)
    assert _contextfish_observer_from_environment(tmp_path.resolve()) is None

    monkeypatch.setenv(CONTEXTFISH_MODE_ENV, "shadow")
    monkeypatch.setenv(
        CONTEXTFISH_BINARY_ENV, str((tmp_path / "not-installed-yet").resolve())
    )
    observer = _contextfish_observer_from_environment(tmp_path.resolve())
    assert isinstance(observer, ContextFishSubprocessObserver)

    monkeypatch.setenv(CONTEXTFISH_MODE_ENV, "enabled")
    with pytest.raises(ValueError, match="off.*shadow"):
        _contextfish_observer_from_environment(tmp_path.resolve())
