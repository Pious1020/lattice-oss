"""Tests for the frozen schema-constrained planner response contract."""

from __future__ import annotations

import json
import pytest

from model_router.structured import StructuredOutputError, complete_json


class _MockModel:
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


PLANNER_RESPONSE_SCHEMA = {
    "type": "object",
    "required": ["reasoning", "plan", "next_action", "is_complete"],
    "properties": {
        "reasoning": {"type": "string"},
        "plan": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "description", "status"],
                "properties": {
                    "id": {"type": "string"},
                    "description": {"type": "string"},
                    "status": {"type": "string", "enum": ["todo", "in_progress", "done", "failed"]},
                }
            }
        },
        "next_action": {
            "type": "object",
            "required": ["tool_name", "arguments"],
            "properties": {
                "tool_name": {"type": "string"},
                "arguments": {"type": "object"},
            }
        },
        "is_complete": {"type": "boolean"},
    }
}


def test_valid_planner_response() -> None:
    """A fully compliant planner response passes validation on the first attempt."""
    payload = {
        "reasoning": "Need to check current directory content to identify python files.",
        "plan": [
            {"id": "list_files", "description": "List all files in workspace", "status": "in_progress"},
            {"id": "read_files", "description": "Read identified python files", "status": "todo"},
        ],
        "next_action": {
            "tool_name": "list_dir",
            "arguments": {"path": "/tmp/workspace"}
        },
        "is_complete": False
    }
    
    # Test as raw JSON
    model = _MockModel([json.dumps(payload)])
    result = complete_json(model, "plan next steps", PLANNER_RESPONSE_SCHEMA)
    assert result == payload
    assert model.call_count == 1

    # Test wrapped in markdown fence
    fenced_response = f"Here is the plan:\n```json\n{json.dumps(payload)}\n```\nHope that helps!"
    model = _MockModel([fenced_response])
    result = complete_json(model, "plan next steps", PLANNER_RESPONSE_SCHEMA)
    assert result == payload
    assert model.call_count == 1


def test_invalid_planner_response_retries_and_succeeds() -> None:
    """Invalid planner response triggers re-prompting and eventual success."""
    bad_payload = {
        "reasoning": "Invalid because status is not in enum and missing next_action.",
        "plan": [
            {"id": "1", "description": "some task", "status": "not-started"}  # invalid status
        ],
        # missing next_action
        "is_complete": False
    }
    
    good_payload = {
        "reasoning": "Fixed the errors.",
        "plan": [
            {"id": "1", "description": "some task", "status": "todo"}
        ],
        "next_action": {
            "tool_name": "dummy_tool",
            "arguments": {}
        },
        "is_complete": False
    }

    model = _MockModel([json.dumps(bad_payload), json.dumps(good_payload)])
    result = complete_json(model, "plan next steps", PLANNER_RESPONSE_SCHEMA, max_retries=2)
    assert result == good_payload
    assert model.call_count == 2


def test_planner_response_validation_errors() -> None:
    """Verify specific schema validations: array items type/enum/properties."""
    # 1. Test invalid type inside array item
    bad_item_type = {
        "reasoning": "reasoning",
        "plan": [
            {"id": 123, "description": "id should be string", "status": "todo"}  # id is integer
        ],
        "next_action": {"tool_name": "tool", "arguments": {}},
        "is_complete": False
    }
    model = _MockModel([json.dumps(bad_item_type)])
    with pytest.raises(StructuredOutputError) as exc_info:
        complete_json(model, "plan next steps", PLANNER_RESPONSE_SCHEMA, max_retries=0)
    assert "plan[0].id: expected string" in str(exc_info.value)

    # 2. Test invalid status enum inside array item
    bad_enum = {
        "reasoning": "reasoning",
        "plan": [
            {"id": "1", "description": "desc", "status": "completed"}  # 'completed' not in enum
        ],
        "next_action": {"tool_name": "tool", "arguments": {}},
        "is_complete": False
    }
    model = _MockModel([json.dumps(bad_enum)])
    with pytest.raises(StructuredOutputError) as exc_info:
        complete_json(model, "plan next steps", PLANNER_RESPONSE_SCHEMA, max_retries=0)
    assert "plan[0].status: 'completed' not in enum" in str(exc_info.value)
