"""Tests for runlog timeline and summarization."""

from __future__ import annotations

import json
from pathlib import Path

from agent_orchestrator.runlog import load_events, summarize_run, timeline, to_markdown


def test_empty_or_missing_events(tmp_path: Path):
    # Missing events.jsonl
    run_dir = tmp_path / "missing_run"
    assert load_events(run_dir) == []
    summary = summarize_run(run_dir)
    assert summary == {
        "stages": [],
        "parts": {},
        "duration_s": 0.0,
        "failed": False,
    }
    assert to_markdown(summary) == "No run data available."

    # Empty events.jsonl file
    empty_run_dir = tmp_path / "empty_run"
    empty_run_dir.mkdir()
    events_file = empty_run_dir / "events.jsonl"
    events_file.write_text("\n\n")  # Blank lines only

    assert load_events(empty_run_dir) == []
    summary2 = summarize_run(empty_run_dir)
    assert summary2 == {
        "stages": [],
        "parts": {},
        "duration_s": 0.0,
        "failed": False,
    }


def test_two_attempt_repair_run(tmp_path: Path):
    run_dir = tmp_path / "repair_run"
    run_dir.mkdir()
    events_file = run_dir / "events.jsonl"

    events = [
        {"t": 100.0, "kind": "stage", "state": "REQUIREMENTS_PARSED"},
        {"t": 101.0, "kind": "stage", "state": "ASSEMBLY_PLANNED", "components": ["cmp-1"]},
        {"t": 102.0, "kind": "stage", "state": "CAD_IR_CREATED", "part": "cmp-1", "attempt": 1},
        {"t": 103.0, "kind": "repair", "state": "REPAIRING", "part": "cmp-1", "attempt": 1, "failures": ["chk-fail"]},
        {"t": 104.0, "kind": "stage", "state": "CAD_IR_CREATED", "part": "cmp-1", "attempt": 2},
        {"t": 105.0, "kind": "part_ok", "state": "CAD_EXECUTED", "part": "cmp-1", "attempt": 2},
        {"t": 106.0, "kind": "stage", "state": "PACKAGED"},
    ]

    events_file.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    # Test load_events
    loaded = load_events(run_dir)
    assert len(loaded) == 7
    assert loaded[0]["state"] == "REQUIREMENTS_PARSED"

    # Test timeline
    t_line = timeline(loaded)
    assert len(t_line) == 7
    assert t_line[0]["t_rel"] == 0.0
    assert t_line[0]["state"] == "REQUIREMENTS_PARSED"
    assert t_line[3]["t_rel"] == 3.0
    assert t_line[3]["state"] == "REPAIRING"
    assert t_line[3]["detail"] == {"part": "cmp-1", "attempt": 1, "failures": ["chk-fail"]}

    # Test summarize_run
    summary = summarize_run(run_dir)
    assert summary["stages"] == ["REQUIREMENTS_PARSED", "ASSEMBLY_PLANNED", "CAD_IR_CREATED", "PACKAGED"]
    assert "cmp-1" in summary["parts"]
    assert summary["parts"]["cmp-1"]["attempts"] == 2
    assert summary["parts"]["cmp-1"]["repaired"] is True
    assert summary["duration_s"] == 6.0
    assert summary["failed"] is False

    # Test to_markdown
    md = to_markdown(summary)
    assert "**Status**: PASSED" in md
    assert "**Duration**: 6.000s" in md
    assert "REQUIREMENTS_PARSED" in md
    assert "cmp-1" in md
    assert "2 attempts" in md
    assert "(repaired)" in md


def test_failed_run(tmp_path: Path):
    run_dir = tmp_path / "failed_run"
    run_dir.mkdir()
    events_file = run_dir / "events.jsonl"

    events = [
        {"t": 200.0, "kind": "stage", "state": "REQUIREMENTS_PARSED"},
        {"t": 201.5, "kind": "run_failed", "state": "FAILED", "failures": ["chk-fatal"]},
    ]

    events_file.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    summary = summarize_run(run_dir)
    assert summary["failed"] is True
    assert summary["duration_s"] == 1.5

    md = to_markdown(summary)
    assert "**Status**: FAILED" in md
    assert "**Duration**: 1.500s" in md
