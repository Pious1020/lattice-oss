"""Frozen structured-response fixture loader test.

This keeps the model path fully local by loading a canned response from disk
and feeding it to ``complete_json`` through a scripted mock model.
"""

from __future__ import annotations

import json
from pathlib import Path

from model_router.structured import complete_json


class _FrozenResponseModel:
    """Local-only model stub that returns a preloaded frozen response."""

    def __init__(self, response: str) -> None:
        self._response = response
        self._calls = 0

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        self._calls += 1
        return self._response, max(1, len(prompt) // 4), max(1, len(self._response) // 4)

    @property
    def call_count(self) -> int:
        return self._calls


def _load_frozen_response_fixture(path: Path) -> dict[str, object]:
    """Load a frozen fixture from disk without any network access."""
    return json.loads(path.read_text(encoding="utf-8"))


def test_frozen_structured_response_fixture_loader(tmp_path: Path) -> None:
    fixture = {
        "prompt": "return structured object",
        "schema": {
            "type": "object",
            "required": ["name", "value"],
            "properties": {
                "name": {"type": "string"},
                "value": {"type": "integer"},
            },
        },
        "response": "Here is the result:\n```json\n"
        + json.dumps({"name": "frozen", "value": 11})
        + "\n```\n",
    }
    path = tmp_path / "frozen_response.json"
    path.write_text(json.dumps(fixture), encoding="utf-8")

    loaded = _load_frozen_response_fixture(path)
    model = _FrozenResponseModel(loaded["response"])  # type: ignore[arg-type]

    result = complete_json(
        model,
        loaded["prompt"],  # type: ignore[arg-type]
        loaded["schema"],  # type: ignore[arg-type]
    )

    assert result == {"name": "frozen", "value": 11}
    assert model.call_count == 1
    assert loaded == fixture
