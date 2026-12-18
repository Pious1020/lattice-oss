"""Tests for CallLog deterministic replay metadata contract."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
import pytest

from model_router.calllog import CallLog


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture()
def log_path(tmp_path) -> Path:
    return tmp_path / "replay_calls.jsonl"


def test_replay_contract_fields_and_schema(log_path) -> None:
    """Verifies that logged records adhere to a strict schema of deterministic metadata."""
    log = CallLog(log_path)
    
    # Record some deterministic calls
    log.record("task_1", "tier_cheap", "model_a", "prompt_a", "output_a", 10, 20, 0.0001)
    log.record("task_2", "tier_strong", "model_b", "prompt_b", "output_b", 100, 200, 0.005)

    assert log_path.exists()
    lines = log_path.read_text("utf-8").strip().splitlines()
    assert len(lines) == 2

    for idx, line in enumerate(lines):
        entry = json.loads(line)
        
        # Check required schema keys
        required_keys = {
            "seq", "task", "tier", "model_id", 
            "prompt_sha256", "output_sha256", 
            "in_tok", "out_tok", "usd"
        }
        assert required_keys.issubset(entry.keys())
        
        # Types and values
        assert entry["seq"] == idx + 1
        assert isinstance(entry["task"], str)
        assert isinstance(entry["tier"], str)
        assert isinstance(entry["model_id"], str)
        assert isinstance(entry["prompt_sha256"], str)
        assert len(entry["prompt_sha256"]) == 64
        assert isinstance(entry["output_sha256"], str)
        assert len(entry["output_sha256"]) == 64
        assert isinstance(entry["in_tok"], int)
        assert isinstance(entry["out_tok"], int)
        assert isinstance(entry["usd"], float)
        
        # Ensure no wall-clock fields exist
        assert "ts" not in entry
        assert "timestamp" not in entry
        assert "time" not in entry


def test_replay_preserves_sequence_resume(log_path) -> None:
    """Verifies that re-instantiating a CallLog on an existing file resumes sequence numbers."""
    log1 = CallLog(log_path)
    log1.record("task_1", "tier_cheap", "model_a", "prompt_a", "output_a", 10, 20, 0.0001)
    log1.record("task_2", "tier_strong", "model_b", "prompt_b", "output_b", 100, 200, 0.005)
    
    # Re-instantiate pointing to the same file
    log2 = CallLog(log_path)
    log2.record("task_3", "tier_cheap", "model_a", "prompt_c", "output_c", 5, 5, 0.00005)
    
    lines = log_path.read_text("utf-8").strip().splitlines()
    assert len(lines) == 3
    
    seqs = [json.loads(line)["seq"] for line in lines]
    assert seqs == [1, 2, 3]


def test_replay_is_completely_deterministic(log_path, monkeypatch) -> None:
    """Verifies that the generated call-log content is independent of system time changes."""
    log = CallLog(log_path)
    
    # Record first entry at one time
    monkeypatch.setattr(time, "time", lambda: 1000.0)
    log.record("task_1", "tier_cheap", "model_a", "prompt_a", "output_a", 10, 20, 0.0001)
    
    # Record second entry with shifted time
    monkeypatch.setattr(time, "time", lambda: 5000.0)
    log.record("task_2", "tier_strong", "model_b", "prompt_b", "output_b", 100, 200, 0.005)
    
    # Read content
    content_with_time_changes = log_path.read_text("utf-8")
    
    # Reset path and record again without time mocking
    log_path.unlink()
    log_reset = CallLog(log_path)
    log_reset.record("task_1", "tier_cheap", "model_a", "prompt_a", "output_a", 10, 20, 0.0001)
    log_reset.record("task_2", "tier_strong", "model_b", "prompt_b", "output_b", 100, 200, 0.005)
    
    content_normal = log_path.read_text("utf-8")
    
    # The logs must be identical byte-for-byte
    assert content_with_time_changes == content_normal


def test_replay_recreates_totals_exactly(log_path) -> None:
    """Verifies that aggregating individual replay log entries matches the totals method."""
    log = CallLog(log_path)
    calls_data = [
        ("task_1", "cheap", "m1", "p1", "o1", 10, 5, 0.001),
        ("task_2", "strong", "m2", "p2", "o2", 20, 10, 0.002),
        ("task_3", "cheap", "m1", "p3", "o3", 15, 8, 0.0015),
    ]
    for args in calls_data:
        log.record(*args)
        
    totals = log.totals()
    
    # Manually compute totals from the replay file
    lines = log_path.read_text("utf-8").strip().splitlines()
    replayed_in = 0
    replayed_out = 0
    replayed_usd = 0.0
    replayed_by_tier = {}
    
    for line in lines:
        entry = json.loads(line)
        replayed_in += entry["in_tok"]
        replayed_out += entry["out_tok"]
        replayed_usd += entry["usd"]
        
        tier = entry["tier"]
        if tier not in replayed_by_tier:
            replayed_by_tier[tier] = {"calls": 0, "in_tok": 0, "out_tok": 0, "usd": 0.0}
        replayed_by_tier[tier]["calls"] += 1
        replayed_by_tier[tier]["in_tok"] += entry["in_tok"]
        replayed_by_tier[tier]["out_tok"] += entry["out_tok"]
        replayed_by_tier[tier]["usd"] += entry["usd"]
        
    assert totals["calls"] == len(lines)
    assert totals["in_tok"] == replayed_in
    assert totals["out_tok"] == replayed_out
    assert abs(totals["usd"] - replayed_usd) < 1e-9
    
    for tier in replayed_by_tier:
        assert totals["by_tier"][tier]["calls"] == replayed_by_tier[tier]["calls"]
        assert totals["by_tier"][tier]["in_tok"] == replayed_by_tier[tier]["in_tok"]
        assert totals["by_tier"][tier]["out_tok"] == replayed_by_tier[tier]["out_tok"]
        assert abs(totals["by_tier"][tier]["usd"] - replayed_by_tier[tier]["usd"]) < 1e-9


def test_replay_prompt_output_hashes(log_path) -> None:
    """Verifies prompt and output hashing is deterministic and matches expected SHA-256."""
    log = CallLog(log_path)
    p = "test_prompt"
    o = "test_output"
    log.record("t", "cheap", "m", p, o, 1, 1, 0.0)
    
    entry = json.loads(log_path.read_text("utf-8").strip())
    assert entry["prompt_sha256"] == _sha256(p)
    assert entry["output_sha256"] == _sha256(o)
