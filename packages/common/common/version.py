"""Engine version helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

ENGINE_VERSION = "0.2.0"


def engine_version() -> str:
    """Get the current engine version from git, falling back to ENGINE_VERSION."""
    repo_dir = Path(__file__).resolve().parent.parent.parent.parent
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_dir), "describe", "--always", "--dirty"],
            capture_output=True,
            text=True,
            timeout=0.5,
            check=True,
        )
        return result.stdout.strip()
    except (subprocess.SubprocessError, FileNotFoundError, OSError):
        return ENGINE_VERSION
