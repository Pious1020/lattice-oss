from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from engineering_workspaces.authoring_protocol import PromptRegistry
from model_router.calllog import CallLog

import agent_orchestrator.generated_cad as generated_cad
from agent_orchestrator.generated_cad import GeneratedCadExecutor, GeneratedCadRequest
from test_generated_cad import (
    REQUEST,
    _LoopFactory,
    _Router,
    _artifact_verifier,
    _reproducibility_runner,
    _strong_generated_capabilities,
    _verification_kwargs,
)


class _GovernedRouter(_Router):
    def __init__(self, audit_path: Path) -> None:
        super().__init__()
        self.audit = CallLog(audit_path)
        self.ledger.reserved_usd = 0.0
        self.ledger.spent_usd = 0.0

    def call_with_usage_bounded(
        self,
        task: str,
        prompt: str,
        *,
        attempt: int,
        max_tokens: int,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        call_id = f"fixture-call-{len(self.calls) + 1}"
        reserved_usd = 0.000_001
        self.ledger.reserved_usd += reserved_usd
        self.audit.record_event(
            event="started",
            call_id=call_id,
            task=task,
            tier="mid",
            model_id=self.models["authoring"].model_id,
            prompt=prompt,
            reserved_usd=reserved_usd,
        )
        text, input_tokens, output_tokens = super().call_with_usage_bounded(
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
            cancel=cancel,
            deadline=deadline,
        )
        spent_usd = 0.000_000_4
        self.audit.record_event(
            event="succeeded",
            call_id=call_id,
            task=task,
            tier="mid",
            model_id=self.models["authoring"].model_id,
            prompt=prompt,
            output=text,
            reserved_usd=reserved_usd,
            in_tok=input_tokens,
            out_tok=output_tokens,
            usd=spent_usd,
        )
        self.ledger.reserved_usd -= reserved_usd
        self.ledger.spent_usd += spent_usd
        return text, input_tokens, output_tokens


def _executor(
    tmp_path: Path,
    router: _GovernedRouter,
    *,
    prompt_registry: PromptRegistry | None = None,
) -> tuple[GeneratedCadExecutor, _LoopFactory, dict[str, Any]]:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir(mode=0o700, exist_ok=True)
    factory = _LoopFactory()
    verification = _verification_kwargs()
    executor = GeneratedCadExecutor(
        tmp_path / "generated",
        artifact_store=ContentAddressedArtifactStore(artifact_root),
        router=router,
        generation_loop_factory=factory,
        artifact_verifier=_artifact_verifier,
        reproducibility_runner=_reproducibility_runner,
        prompt_registry=prompt_registry,
        **verification,
    )
    return executor, factory, verification


def _execute(
    executor: GeneratedCadExecutor,
    *,
    generation: str,
    execution_id: str,
) -> dict[str, Any]:
    return executor.execute(
        GeneratedCadRequest.from_text(REQUEST).to_payload(),
        generation=generation,
        execution_id=execution_id,
        cancelled=SimpleNamespace(is_set=lambda: False),
    )


def _audit_entries(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _drifted_registry() -> PromptRegistry:
    original = PromptRegistry.load_default()
    reference = "sha256:" + "f" * 64
    if original.reference == reference:
        reference = "sha256:" + "e" * 64
    return PromptRegistry(
        reference=reference,
        entries=original.entries,
        prompts={entry.kind: original.prompt_for(entry.kind) for entry in original.entries},
        manifest_bytes=b"fixture-registry-drift",
    )


def test_same_payload_replays_byte_identical_result_without_touching_ledger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    audit_path = tmp_path / "calls.jsonl"
    router = _GovernedRouter(audit_path)
    executor, factory, verification = _executor(tmp_path, router)

    first = _execute(executor, generation="generation-one", execution_id="execution-one")
    ledger_before_hit = (router.ledger.reserved_usd, router.ledger.spent_usd)
    second = _execute(executor, generation="generation-two", execution_id="execution-two")

    assert json.dumps(first, sort_keys=True, separators=(",", ":")).encode() == json.dumps(
        second, sort_keys=True, separators=(",", ":")
    ).encode()
    assert len(router.calls) == 1
    assert len(factory.instances) == 1
    assert verification["verification_inspector"].calls == 1
    assert (router.ledger.reserved_usd, router.ledger.spent_usd) == ledger_before_hit
    entries = _audit_entries(audit_path)
    assert [entry["event"] for entry in entries] == [
        "started",
        "succeeded",
        "cache_hit",
    ]
    assert entries[-1]["original_call_id"] == entries[1]["call_id"]
    assert router.audit.totals()["calls"] == 1


@pytest.mark.parametrize(
    "drift",
    ["prompt-registry", "authoring-model", "freeze-identity"],
)
def test_replay_cache_identity_drift_forces_reauthoring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    router = _GovernedRouter(tmp_path / "calls.jsonl")
    executor, _factory, _verification = _executor(tmp_path, router)
    _execute(executor, generation="generation-one", execution_id="execution-one")

    if drift == "prompt-registry":
        executor.prompt_registry = _drifted_registry()
    elif drift == "authoring-model":
        changed_model = "gpt-oss-120b-cache-drift"
        # Drift the model the way production does: through the ENV the router reads at
        # CALL time. `AUTHORING_MODEL_ID` is a module constant captured at import, and
        # the executor stopped reading it when the authoring guard moved to
        # `authoring_model_id()` -- so patching the constant changed nothing, no drift
        # was detected, and the cache was reused. The test was asserting against a
        # value the code no longer consults.
        monkeypatch.setenv("LATTICE_AUTHORING_MODEL", changed_model)
        router.models["authoring"].model_id = changed_model
    else:
        monkeypatch.setattr(
            GeneratedCadExecutor,
            "_source_policy_hash",
            staticmethod(lambda: "f" * 64),
        )

    _execute(executor, generation="generation-two", execution_id="execution-two")

    assert len(router.calls) == 2
    assert [entry["event"] for entry in _audit_entries(tmp_path / "calls.jsonl")] == [
        "started",
        "succeeded",
        "started",
        "succeeded",
    ]


def test_replay_cache_key_tracks_call_time_provider_and_thinking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    router = _GovernedRouter(tmp_path / "calls.jsonl")
    executor, _factory, _verification = _executor(tmp_path, router)
    request = GeneratedCadRequest.from_text(REQUEST)

    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "cache-identity-model")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "gemini")
    monkeypatch.setenv("LATTICE_AUTHORING_THINKING", "medium")
    gemini_medium_key = executor._replay_transaction_cache_key(
        request,
        prompt_kind=generated_cad.PromptKind.INITIAL_IMPLEMENTATION,
    )

    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "cerebras")
    cerebras_medium_key = executor._replay_transaction_cache_key(
        request,
        prompt_kind=generated_cad.PromptKind.INITIAL_IMPLEMENTATION,
    )
    monkeypatch.setenv("LATTICE_AUTHORING_THINKING", "high")
    cerebras_high_key = executor._replay_transaction_cache_key(
        request,
        prompt_kind=generated_cad.PromptKind.INITIAL_IMPLEMENTATION,
    )

    assert cerebras_medium_key != gemini_medium_key
    assert cerebras_high_key != cerebras_medium_key


@pytest.mark.parametrize("corruption", ["missing", "tampered"])
def test_corrupt_or_missing_replay_object_degrades_to_cache_miss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    corruption: str,
) -> None:
    monkeypatch.setattr(generated_cad, "detect_capabilities", _strong_generated_capabilities)
    router = _GovernedRouter(tmp_path / "calls.jsonl")
    executor, _factory, _verification = _executor(tmp_path, router)
    _execute(executor, generation="generation-one", execution_id="execution-one")

    index_path = next((executor.root / "replay-cache" / "index").glob("*.json"))
    receipt = json.loads(index_path.read_text(encoding="utf-8"))
    object_path = (
        executor.root
        / "replay-cache"
        / "store"
        / "objects"
        / receipt["artifact"]["sha256"]
        / "content.bin"
    )
    if corruption == "missing":
        object_path.parent.chmod(0o700)
        object_path.unlink()
    else:
        payload = object_path.read_bytes()
        object_path.chmod(0o600)
        object_path.write_bytes(b"!" + payload[1:])
        object_path.chmod(0o400)

    result = _execute(
        executor,
        generation="generation-two",
        execution_id="execution-two",
    )

    assert result["output"]["status"] == "success"
    assert len(router.calls) == 2
    assert "cache_hit" not in {
        entry["event"] for entry in _audit_entries(tmp_path / "calls.jsonl")
    }
