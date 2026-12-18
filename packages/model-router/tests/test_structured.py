"""Tests for model_router.structured — complete_json retry path."""

from __future__ import annotations

import json
import pytest

from model_router.guard import SecretLeakError
from model_router.structured import StructuredOutputError, complete_json


# ---------------------------------------------------------------------------
# Scripted mock model helpers
# ---------------------------------------------------------------------------


class _ScriptedModel:
    """Returns canned responses in order; repeats last on overflow."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self._calls = 0

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        idx = min(self._calls, len(self._responses) - 1)
        text = self._responses[idx]
        self._calls += 1
        return text, max(1, len(prompt) // 4), max(1, len(text) // 4)

    @property
    def call_count(self) -> int:
        return self._calls


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

_SCHEMA = {
    "type": "object",
    "required": ["name", "value"],
    "properties": {
        "name": {"type": "string"},
        "value": {"type": "integer"},
    },
}


def test_first_attempt_success() -> None:
    """Model returns valid JSON on first call — no retry needed."""
    payload = {"name": "bolt", "value": 42}
    model = _ScriptedModel([json.dumps(payload)])
    result = complete_json(model, "give me json", _SCHEMA)
    assert result == payload
    assert model.call_count == 1


def test_secret_prompt_is_rejected_before_structured_model_call() -> None:
    model = _ScriptedModel([json.dumps({"name": "bolt", "value": 42})])
    leaked = "active-zai-secret-value"

    with pytest.raises(SecretLeakError) as exc_info:
        complete_json(model, f"ZAI_API_KEY={leaked}", _SCHEMA)

    assert model.call_count == 0
    assert leaked not in str(exc_info.value)


def test_retry_bad_json_then_good() -> None:
    """First response is invalid JSON; second is correct — uses one retry."""
    good = {"name": "nut", "value": 7}
    model = _ScriptedModel(["not json at all", json.dumps(good)])
    result = complete_json(model, "give me json", _SCHEMA, max_retries=2)
    assert result == good
    assert model.call_count == 2


def test_retry_schema_violation_then_good() -> None:
    """First response fails schema validation (missing required field); second is valid."""
    bad = {"name": "screw"}  # missing 'value'
    good = {"name": "screw", "value": 3}
    model = _ScriptedModel([json.dumps(bad), json.dumps(good)])
    result = complete_json(model, "give me json", _SCHEMA, max_retries=2)
    assert result == good
    assert model.call_count == 2


def test_exhausted_retries_raises() -> None:
    """All attempts produce invalid JSON — raises StructuredOutputError."""
    model = _ScriptedModel(["bad", "also bad", "still bad"])
    with pytest.raises(StructuredOutputError):
        complete_json(model, "give me json", _SCHEMA, max_retries=2)
    assert model.call_count == 3  # initial + 2 retries


def test_json_fence_extraction() -> None:
    """JSON inside markdown fences is correctly extracted."""
    payload = {"name": "washer", "value": 100}
    fenced = f"Here is your data:\n```json\n{json.dumps(payload)}\n```\nDone."
    model = _ScriptedModel([fenced])
    result = complete_json(model, "prompt", _SCHEMA)
    assert result == payload


def test_last_json_object_wins() -> None:
    """When multiple JSON objects appear, the last one is used."""
    first = {"name": "first", "value": 1}
    last = {"name": "last", "value": 2}
    text = f"{json.dumps(first)} some text {json.dumps(last)}"
    model = _ScriptedModel([text])
    result = complete_json(model, "prompt", _SCHEMA)
    assert result == last


def test_enum_validation() -> None:
    """Enum constraint is validated; bad value triggers retry."""
    schema = {
        "type": "object",
        "required": ["color"],
        "properties": {"color": {"type": "string", "enum": ["red", "green", "blue"]}},
    }
    bad = {"color": "purple"}
    good = {"color": "red"}
    model = _ScriptedModel([json.dumps(bad), json.dumps(good)])
    result = complete_json(model, "prompt", schema, max_retries=1)
    assert result == good


def test_type_mismatch_triggers_retry() -> None:
    """Type mismatch (value is a string, not integer) triggers retry."""
    bad = {"name": "pin", "value": "not-an-int"}
    good = {"name": "pin", "value": 99}
    model = _ScriptedModel([json.dumps(bad), json.dumps(good)])
    result = complete_json(model, "prompt", _SCHEMA, max_retries=1)
    assert result == good


def test_retry_prompt_contains_error() -> None:
    """The re-prompt sent after a failure contains the validation error."""
    prompts_seen: list[str] = []

    class _RecordingModel:
        def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
            prompts_seen.append(prompt)
            if len(prompts_seen) == 1:
                return "not json", 1, 1
            return json.dumps({"name": "ok", "value": 0}), 1, 1

    complete_json(_RecordingModel(), "initial prompt", _SCHEMA, max_retries=1)
    assert len(prompts_seen) == 2
    assert "RETRY" in prompts_seen[1]
    assert "initial prompt" in prompts_seen[1]
