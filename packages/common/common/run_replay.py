"""Run replay loading and verification."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from common import jsonio


def load_frozen_replay(run_dir: str | Path) -> dict[str, Any]:
    """Load a run replay from a frozen json file path inside run_dir.

    Verifies that the hash of the replay matches the expected hash.
    Raises ValueError on hash mismatch.
    """
    run_dir_path = Path(run_dir)
    # Check for frozen_replay.json in the directory
    replay_file = run_dir_path / "frozen_replay.json"
    if not replay_file.exists():
        replay_file = run_dir_path / "replay.json"
        
    if not replay_file.exists():
        raise FileNotFoundError(f"No replay file found in directory: {run_dir}")

    # Load the JSON file
    data = jsonio.load_file(replay_file)
    if not isinstance(data, dict):
        raise ValueError("Replay file content must be a dictionary")

    if "hash" not in data:
        raise ValueError("Replay file missing 'hash' key")

    expected_hash = data["hash"]
    
    # Extract the replay dictionary
    if "replay" in data:
        replay_dict = data["replay"]
    else:
        replay_dict = {k: v for k, v in data.items() if k != "hash"}

    if not isinstance(replay_dict, dict):
        raise ValueError("Replay data must be a dictionary")

    # Compute hash of the replay dictionary canonically
    canonical_json = jsonio.dumps(replay_dict)
    computed_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    # Compare expected hash and computed hash.
    # Support both prefix hashes (e.g. 16-char hashes) and full SHA-256 (64-char hashes)
    if len(expected_hash) == 16:
        computed_compare = computed_hash[:16]
    elif len(expected_hash) == 8:
        computed_compare = computed_hash[:8]
    else:
        computed_compare = computed_hash

    if computed_compare != expected_hash:
        raise ValueError(f"Hash mismatch: expected {expected_hash}, got {computed_compare}")

    return replay_dict
