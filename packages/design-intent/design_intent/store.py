"""Validated loaders for packaged design-intent YAML data."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path
from typing import Any, TypedDict

import yaml


class RubricEntry(TypedDict):
    """A single cited question used by a qualitative design critic."""

    id: str
    principle: str
    scoring_question: str
    citation: str


_RUBRIC_FIELDS = {"id", "principle", "scoring_question", "citation"}


def _data_root() -> Path:
    source_tree_data = Path(__file__).resolve().parent.parent / "data"
    if source_tree_data.is_dir():
        return source_tree_data
    return Path(str(files("design_intent").joinpath("data")))


def _yaml_files(kind: str, name: str | None = None) -> Iterator[Path]:
    directory = _data_root() / kind
    if name is not None:
        candidate = directory / f"{name.removesuffix('.yaml')}.yaml"
        if not candidate.is_file():
            raise KeyError(f"unknown {kind.rstrip('s')} {name!r}")
        yield candidate
        return
    yield from sorted(directory.glob("*.yaml"))


def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def load_rubric(name: str | None = None) -> list[RubricEntry]:
    """Load one named rubric or the complete curated rubric collection.

    Each returned mapping has exactly ``id``, ``principle``,
    ``scoring_question``, and ``citation``. Duplicate IDs and malformed data
    fail closed so prompt callers never receive ambiguous rubric entries.
    """

    entries: list[RubricEntry] = []
    seen: set[str] = set()
    for path in _yaml_files("rubrics", name):
        document = _read_yaml(path)
        raw_entries = document.get("entries") if isinstance(document, dict) else None
        if not isinstance(raw_entries, list):
            raise ValueError(f"{path.name}: expected an entries list")
        for index, raw in enumerate(raw_entries):
            if not isinstance(raw, dict) or set(raw) != _RUBRIC_FIELDS:
                raise ValueError(
                    f"{path.name} entry {index}: expected exactly {sorted(_RUBRIC_FIELDS)}"
                )
            if not all(isinstance(raw[field], str) and raw[field].strip() for field in _RUBRIC_FIELDS):
                raise ValueError(f"{path.name} entry {index}: all fields must be non-empty strings")
            entry_id = raw["id"]
            if entry_id in seen:
                raise ValueError(f"duplicate rubric id {entry_id!r}")
            seen.add(entry_id)
            entries.append(
                {
                    "id": raw["id"],
                    "principle": raw["principle"],
                    "scoring_question": raw["scoring_question"],
                    "citation": raw["citation"],
                }
            )
    return entries


def load_rules() -> list[dict[str, Any]]:
    """Load and minimally validate all machine-checkable rule definitions."""

    rules: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in _yaml_files("rules"):
        document = _read_yaml(path)
        raw_rules = document.get("rules") if isinstance(document, dict) else None
        if not isinstance(raw_rules, list):
            raise ValueError(f"{path.name}: expected a rules list")
        for index, rule in enumerate(raw_rules):
            if not isinstance(rule, dict):
                raise ValueError(f"{path.name} rule {index}: expected a mapping")
            required = {"id", "principle", "operator", "fact", "severity", "citation"}
            if not required <= set(rule):
                raise ValueError(f"{path.name} rule {index}: missing {sorted(required - set(rule))}")
            if rule["id"] in seen:
                raise ValueError(f"duplicate rule id {rule['id']!r}")
            if rule["severity"] not in {"hard", "soft"}:
                raise ValueError(f"{rule['id']}: severity must be hard or soft")
            seen.add(rule["id"])
            rules.append(rule)
    return rules
