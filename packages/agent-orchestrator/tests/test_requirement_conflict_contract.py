"""Tests for structured requirement conflict detection without model calls."""

from __future__ import annotations

from agent_orchestrator.stage_requirements import detect_requirement_conflicts
from design_state.models import Requirement


def test_detect_requirement_conflicts_empty():
    assert detect_requirement_conflicts([]) == []


def test_detect_requirement_conflicts_no_overlapping_keys():
    req1 = Requirement(
        id="req-1",
        text="Req 1",
        kind="geometric",
        params={"width": 10},
        source="user",
    )
    req2 = Requirement(
        id="req-2",
        text="Req 2",
        kind="geometric",
        params={"height": 20},
        source="user",
    )
    assert detect_requirement_conflicts([req1, req2]) == []

def test_detect_requirement_conflicts_same_values():
    req1 = Requirement(
        id="req-1",
        text="Req 1",
        kind="geometric",
        params={"width": 10},
        source="user",
    )
    req2 = Requirement(
        id="req-2",
        text="Req 2",
        kind="geometric",
        params={"width": 10},
        source="user",
    )
    assert detect_requirement_conflicts([req1, req2]) == []


def test_detect_requirement_conflicts_different_values():
    req1 = Requirement(
        id="req-1",
        text="Req 1",
        kind="geometric",
        params={"width": 10, "thread": "M3"},
        source="user",
    )
    req2 = Requirement(
        id="req-2",
        text="Req 2",
        kind="geometric",
        params={"width": 12, "thread": "M3"},
        source="user",
    )
    # width conflicts, thread does not
    conflicts = detect_requirement_conflicts([req1, req2])
    assert conflicts == [
        {
            "field": "width",
            "left_requirement_id": "req-1",
            "right_requirement_id": "req-2",
            "left_value": 10,
            "right_value": 12,
        }
    ]


def test_detect_requirement_conflicts_multiple_conflicts():
    req1 = Requirement(
        id="req-1",
        text="Req 1",
        kind="geometric",
        params={"width": 10, "thread": "M3"},
        source="user",
    )
    req2 = Requirement(
        id="req-2",
        text="Req 2",
        kind="geometric",
        params={"width": 12, "thread": "M4"},
        source="user",
    )
    # both width and thread conflict
    conflicts = detect_requirement_conflicts([req1, req2])
    assert conflicts == [
        {
            "field": "thread",
            "left_requirement_id": "req-1",
            "right_requirement_id": "req-2",
            "left_value": "M3",
            "right_value": "M4",
        },
        {
            "field": "width",
            "left_requirement_id": "req-1",
            "right_requirement_id": "req-2",
            "left_value": 10,
            "right_value": 12,
        },
    ]


def test_detect_requirement_conflicts_empty_params():
    req1 = Requirement(
        id="req-1",
        text="Req 1",
        kind="geometric",
        params={},
        source="user",
    )
    req2 = Requirement(
        id="req-2",
        text="Req 2",
        kind="geometric",
        params={"width": 10},
        source="user",
    )
    assert detect_requirement_conflicts([req1, req2]) == []
