"""Versioned prompt-suite loader with an immutable content fingerprint."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import (
    PROMPT_SUITE_ID,
    PROMPT_SUITE_VERSION,
    ContractError,
    PromptSuiteRef,
    WorkerRole,
    canonical_json,
    sha256_json,
    sha256_text,
)


_REQUIRED_PROMPTS = {"lead", *(role.value for role in WorkerRole)}


@dataclass(frozen=True, slots=True)
class PromptSuite:
    reference: PromptSuiteRef
    prompts: dict[str, str]

    def prompt_for(self, role: WorkerRole | str) -> str:
        key = WorkerRole(role).value
        return self.prompts[key]

    @property
    def lead(self) -> str:
        return self.prompts["lead"]


def default_prompt_root() -> Path:
    return Path(__file__).resolve().parents[1] / "prompts" / "v1"


def _manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ContractError("deep-research prompt manifest is unavailable") from exc
    if not isinstance(value, dict) or set(value) != {
        "suite_id",
        "version",
        "protocol_id",
        "prompts",
        "content_sha256",
    }:
        raise ContractError("deep-research prompt manifest has an invalid schema")
    if value["suite_id"] != PROMPT_SUITE_ID or value["version"] != PROMPT_SUITE_VERSION:
        raise ContractError("deep-research prompt suite identity is unsupported")
    if value["protocol_id"] != "lattice.research/v1":
        raise ContractError("deep-research prompt protocol is unsupported")
    if not isinstance(value["prompts"], dict) or set(value["prompts"]) != _REQUIRED_PROMPTS:
        raise ContractError("deep-research prompt manifest has incomplete roles")
    return value


def load_prompt_suite(root: str | Path | None = None) -> PromptSuite:
    directory = default_prompt_root() if root is None else Path(root)
    manifest = _manifest(directory / "manifest.json")
    prompts: dict[str, str] = {}
    hashes: dict[str, str] = {}
    for role in sorted(_REQUIRED_PROMPTS):
        filename = manifest["prompts"][role]
        if (
            not isinstance(filename, str)
            or not filename.endswith(".md")
            or Path(filename).name != filename
        ):
            raise ContractError("deep-research prompt filename is invalid")
        try:
            content = (directory / filename).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ContractError("deep-research role prompt is unavailable") from exc
        if not content.strip() or len(content.encode("utf-8")) > 32 * 1024:
            raise ContractError("deep-research role prompt is empty or oversized")
        prompts[role] = content
        hashes[role] = sha256_text(content)
    suite_hash = sha256_json(
        [
            {"role": role, "filename": manifest["prompts"][role], "sha256": hashes[role]}
            for role in sorted(hashes)
        ]
    )
    if manifest["content_sha256"] != suite_hash:
        raise ContractError("deep-research prompt suite hash mismatch")
    # Ensure the manifest itself remains strict JSON even though the suite hash
    # intentionally excludes its own circular content_sha256 field.
    canonical_json(manifest)
    reference = PromptSuiteRef(
        suite_id=manifest["suite_id"],
        version=manifest["version"],
        content_sha256=suite_hash,
        role_sha256=hashes,
    )
    return PromptSuite(reference, prompts)


__all__ = ["PromptSuite", "default_prompt_root", "load_prompt_suite"]
