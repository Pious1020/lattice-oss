"""Tests for contradiction detection in structured mechanical requirements."""

from __future__ import annotations

import json
from typing import Any

from agent_orchestrator.stage_requirements import (
    detect_requirement_conflicts,
    requirements_from_text,
)


_BRIEF = (
    "Design a 3D-printed enclosure with M3 hardware, but also note a second "
    "pass mentioning M4 hardware for the same mounting points."
)

_CONFLICTING_RESPONSE: dict[str, Any] = {
    "requirements": [
        {
            "text": "Mounting holes shall use M3 hardware.",
            "kind": "manufacturing",
            "params": {"thread": "M3", "mounting_point_count": 4},
        },
        {
            "text": "Mounting holes shall use M4 hardware.",
            "kind": "manufacturing",
            "params": {"thread": "M4", "mounting_point_count": 4},
        },
        {
            "text": "Wall thickness shall be at least 2 mm.",
            "kind": "geometric",
            "params": {"wall_thickness_min_mm": 2.0},
        },
    ],
    "assumptions": [],
}

_CONFLICTING_JSON = json.dumps(_CONFLICTING_RESPONSE)


class _ConflictingModel:
    def __init__(self) -> None:
        self.call_count = 0

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        self.call_count += 1
        return _CONFLICTING_JSON, len(prompt) // 4, len(_CONFLICTING_JSON) // 4


def test_conflicting_structured_requirements_are_preserved_by_extraction():
    model = _ConflictingModel()

    requirements, assumptions = requirements_from_text(_BRIEF, model)

    assert len(requirements) == 3
    assert len(assumptions) == 0
    assert model.call_count == 1
    assert [req.id for req in requirements] == ["req-auto-1", "req-auto-2", "req-auto-3"]


def test_detect_requirement_conflicts_flags_disagreeing_parameter_values():
    model = _ConflictingModel()
    requirements, _ = requirements_from_text(_BRIEF, model)

    conflicts = detect_requirement_conflicts(requirements)

    assert conflicts == [
        {
            "field": "thread",
            "left_requirement_id": "req-auto-1",
            "right_requirement_id": "req-auto-2",
            "left_value": "M3",
            "right_value": "M4",
        }
    ]

