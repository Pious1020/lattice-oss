"""Prompt construction for the rubric-based design critic."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from .store import RubricEntry, load_rubric


def _template() -> str:
    source_template = Path(__file__).resolve().parent.parent / "data" / "templates" / "critic.md"
    if source_template.is_file():
        return source_template.read_text(encoding="utf-8")
    return files("design_intent").joinpath("data/templates/critic.md").read_text(encoding="utf-8")


def build_critic_prompt(
    measured_facts: Mapping[str, Any],
    rubric: Sequence[RubricEntry] | None = None,
) -> str:
    """Render measured facts and cited rubric entries into the critic template."""

    selected = list(rubric) if rubric is not None else load_rubric()
    return _template().format(
        measured_facts=json.dumps(measured_facts, indent=2, sort_keys=True),
        rubric=json.dumps(selected, indent=2, sort_keys=True),
    )
