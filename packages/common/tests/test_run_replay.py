"""Tests for run replay loading and verification."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import pytest

from common import jsonio
from common.run_replay import load_frozen_replay


def _compute_hash(data: dict) -> str:
    canonical_json = jsonio.dumps(data)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def test_load_frozen_replay_success_frozen_replay(tmp_path: Path) -> None:
    # Test loading frozen_replay.json successfully
    replay_data = {
        "run_id": "run-123",
        "steps": [
            {"step_id": 1, "value": 42.5},
            {"step_id": 2, "value": -0.0}
        ]
    }
    expected_hash = _compute_hash(replay_data)
    
    file_content = {
        "hash": expected_hash,
        "replay": replay_data
    }
    
    (tmp_path / "frozen_replay.json").write_text(json.dumps(file_content))
    
    loaded = load_frozen_replay(tmp_path)
    assert loaded == replay_data


def test_load_frozen_replay_success_replay_json(tmp_path: Path) -> None:
    # Test loading replay.json successfully
    replay_data = {
        "run_id": "run-456",
        "config": {"nested": "value"}
    }
    expected_hash = _compute_hash(replay_data)
    
    file_content = {
        "hash": expected_hash,
        "replay": replay_data
    }
    
    (tmp_path / "replay.json").write_text(json.dumps(file_content))
    
    loaded = load_frozen_replay(tmp_path)
    assert loaded == replay_data


def test_load_frozen_replay_success_flat_structure(tmp_path: Path) -> None:
    # Test flat structure where data does not contain "replay" key
    replay_data = {
        "run_id": "run-789",
        "value": 123
    }
    expected_hash = _compute_hash(replay_data)
    
    file_content = {
        "hash": expected_hash,
        **replay_data
    }
    
    (tmp_path / "frozen_replay.json").write_text(json.dumps(file_content))
    
    loaded = load_frozen_replay(tmp_path)
    assert loaded == replay_data


def test_load_frozen_replay_file_not_found(tmp_path: Path) -> None:
    # Test FileNotFoundError when no file exists
    with pytest.raises(FileNotFoundError):
        load_frozen_replay(tmp_path)


def test_load_frozen_replay_hash_mismatch(tmp_path: Path) -> None:
    replay_data = {"run_id": "run-123"}
    file_content = {
        "hash": "wronghash",
        "replay": replay_data
    }
    (tmp_path / "frozen_replay.json").write_text(json.dumps(file_content))
    
    with pytest.raises(ValueError, match="Hash mismatch"):
        load_frozen_replay(tmp_path)


def test_load_frozen_replay_missing_hash(tmp_path: Path) -> None:
    file_content = {
        "replay": {"run_id": "run-123"}
    }
    (tmp_path / "frozen_replay.json").write_text(json.dumps(file_content))
    
    with pytest.raises(ValueError, match="missing 'hash' key"):
        load_frozen_replay(tmp_path)


def test_load_frozen_replay_invalid_content(tmp_path: Path) -> None:
    (tmp_path / "frozen_replay.json").write_text("[]")
    
    with pytest.raises(ValueError, match="must be a dictionary"):
        load_frozen_replay(tmp_path)
