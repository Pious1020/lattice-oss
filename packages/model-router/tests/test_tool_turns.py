"""Hermetic governed function-calling contracts for Router."""

from __future__ import annotations

import json

import pytest

from model_router.calllog import CallLog
from model_router.router import Ledger, Router, ToolTurnError


class ScriptedToolModel:
    model_id = "scripted-tools"

    def __init__(self, turns: list[dict]):
        self.turns = list(turns)
        self.requests: list[tuple[list[dict], list[dict], int]] = []

    def complete_turn(self, messages, tools, max_tokens):
        self.requests.append((messages, tools, max_tokens))
        return self.turns.pop(0)


def _router(tmp_path, model: ScriptedToolModel) -> Router:
    # The audit log must be per-test. conftest sets LATTICE_MODEL_AUDIT_PATH to
    # one shared path for the whole session, and Router prefers that env var over
    # deriving the audit path from an explicit ledger -- so without an explicit
    # CallLog every router in this file appends to the same file and assertions
    # like `events == ["started", "failed"]` see every earlier test's events.
    # Each test passed alone and failed in-file, which is the signature.
    return Router(
        ledger=Ledger(cap_usd=1.0, path=tmp_path / "budget.json"),
        models={"mid": model},
        audit=CallLog(tmp_path / "model-calls-v1.jsonl"),
    )


def _tools() -> list[dict]:
    return [
        {
            "id": "cad.measure",
            "description": "Measure a known feature",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        }
    ]


def test_router_reassembles_streamed_tool_fragments_and_audits_usage(tmp_path) -> None:
    model = ScriptedToolModel(
        [
            {
                "content": "",
                "fragments": [
                    {
                        "index": 0,
                        "call_id": "call-1",
                        "tool_id": "cad.measure",
                        "arguments_fragment": '{"feature":',
                    },
                    {"index": 0, "arguments_fragment": '"hole"}'},
                ],
                "usage": {"input_tokens": 3, "output_tokens": 4},
            }
        ]
    )
    router = _router(tmp_path, model)

    turn = router.call_tool_turn(
        "cad_generation",
        [{"role": "user", "content": "measure"}],
        _tools(),
        allowed_tool_ids={"cad.measure"},
        max_tokens=16,
    )

    assert turn.tool_calls[0].call_id == "call-1"
    assert turn.tool_calls[0].arguments == {"feature": "hole"}
    assert turn.tool_calls[0].idempotency_key == "call-1"
    assert router.ledger.calls[0]["in"] == 3
    events = [json.loads(line)["event"] for line in router.audit.path.read_text().splitlines()]
    assert events == ["started", "succeeded"]


@pytest.mark.parametrize(
    "tool_calls",
    [
        [
            {"call_id": "same", "tool_id": "cad.measure", "arguments": "{}"},
            {"call_id": "same", "tool_id": "cad.measure", "arguments": "{}"},
        ],
        [{"call_id": "id", "tool_id": "not.allowed", "arguments": "{}"}],
        [{"call_id": "id", "tool_id": "cad.measure", "arguments": "{bad"}],
    ],
)
def test_router_fails_closed_for_invalid_provider_tool_calls(tmp_path, tool_calls) -> None:
    model = ScriptedToolModel(
        [{"content": "", "tool_calls": tool_calls, "usage": {"input_tokens": 1, "output_tokens": 1}}]
    )
    router = _router(tmp_path, model)

    with pytest.raises(ToolTurnError):
        router.call_tool_turn(
            "cad_generation",
            [{"role": "user", "content": "x"}],
            _tools(),
            allowed_tool_ids={"cad.measure"},
            max_tokens=4,
        )

    assert router.ledger.calls == []
    assert [json.loads(line)["event"] for line in router.audit.path.read_text().splitlines()] == [
        "started",
        "failed",
    ]


def test_router_rejects_a_model_without_structured_tool_support(tmp_path) -> None:
    router = Router(ledger=Ledger(cap_usd=1.0, path=tmp_path / "budget.json"))

    with pytest.raises(ToolTurnError, match="does not support"):
        router.call_tool_turn(
            "cad_generation",
            [{"role": "user", "content": "x"}],
            _tools(),
            allowed_tool_ids={"cad.measure"},
        )

    assert not router.audit.path.exists()


@pytest.mark.parametrize(
    ("messages", "tools", "allowed"),
    [
        (
            [{"role": "tool", "tool_call_id": "missing", "content": "{}"}],
            _tools(),
            {"cad.measure"},
        ),
        (
            [{"role": "user", "content": "x", "unexpected": True}],
            _tools(),
            {"cad.measure"},
        ),
        (
            [{"role": "user", "content": "x"}],
            _tools(),
            {"cad.measure", "hidden.shell"},
        ),
    ],
)
def test_router_rejects_unbound_messages_and_descriptor_mismatch_before_provider(
    tmp_path, messages, tools, allowed
) -> None:
    model = ScriptedToolModel([])
    router = _router(tmp_path, model)

    with pytest.raises(ToolTurnError):
        router.call_tool_turn(
            "cad_generation",
            messages,
            tools,
            allowed_tool_ids=allowed,
        )

    assert model.requests == []
    assert router.ledger.calls == []
    assert not router.audit.path.exists()
