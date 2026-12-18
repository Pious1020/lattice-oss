"""Process rules loader for Lattice.

Provides functions to load rule packs for various manufacturing processes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_rules(process: str) -> dict[str, Any]:
    """Load the rule pack for the given manufacturing process.

    Args:
        process: The name of the process (e.g., 'FDM', 'SLA', 'CNC'). Case-insensitive.

    Returns:
        A dictionary containing the process rules.

    Raises:
        ValueError: If the process is unknown or the rules file does not exist.
    """
    proc_lower = process.lower()
    rules_dir = Path(__file__).parent / "rules"
    rules_file = rules_dir / f"{proc_lower}.json"

    if not rules_file.exists():
        raise ValueError(f"Unknown process: {process}")

    try:
        with open(rules_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        raise ValueError(f"Failed to load rules for {process}: {e}") from e


def rule(process: str, key: str, default: Any = None) -> Any:
    """Retrieve a specific rule value for a process, returning a default if not found.

    Args:
        process: The name of the process.
        key: The rule key to retrieve.
        default: The default value to return if the key is not present.

    Returns:
        The rule value, or the default.

    Raises:
        ValueError: If the process is unknown.
    """
    rules = load_rules(process)
    return rules.get(key, default)
