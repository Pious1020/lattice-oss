"""Content-addressed identity and sealed replay contracts for design runs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

CONTRACT_VERSION = "lattice.run-reproducibility/1"
_STEP_TIMESTAMP = re.compile(
    rb"FILE_NAME\s*\(\s*'(?:''|[^'])*'\s*,\s*'(?P<timestamp>[^']*)'",
    re.IGNORECASE,
)
_REPRODUCIBILITY_TIMESTAMP = b"1970-01-01T00:00:00"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_LIMITS = {
    "cross_machine_reproducibility": "not_guaranteed",
    "cross_kernel_version_reproducibility": "not_guaranteed",
    "replay_scope": "same access scope and exact identity only",
    "step_digest_policy": (
        "raw bytes retained; FILE_NAME timestamp excluded only from "
        "reproducibility digest"
    ),
}
_CONTRACT_FIELDS = {
    "cad_kernel",
    "code_revision",
    "contract_version",
    "limits",
    "model",
    "normalized_prompt",
    "sampling_parameters",
    "structured_inputs",
    "system_prompt_sha256",
    "tool_schema_sha256",
}


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def normalize_prompt(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("reproducibility prompt must be text")
    normalized = " ".join(unicodedata.normalize("NFKC", value).split())
    if not normalized:
        raise ValueError("reproducibility prompt must not be empty")
    return normalized


def sha256_json(value: object) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def source_revision(
    root: Path,
    relative_paths: Sequence[str],
    *,
    declared_revision: str | None = None,
) -> dict[str, Any]:
    manifest: list[dict[str, str]] = []
    resolved_root = root.resolve(strict=True)
    for relative in sorted(set(relative_paths)):
        path = (resolved_root / relative).resolve(strict=True)
        try:
            path.relative_to(resolved_root)
        except ValueError as exc:
            raise ValueError("reproducibility source path escapes its root") from exc
        if not path.is_file():
            raise ValueError("reproducibility source path is not a file")
        manifest.append(
            {
                "path": relative,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    if not manifest:
        raise ValueError("reproducibility source manifest must not be empty")
    revision = declared_revision or os.environ.get("LATTICE_CODE_REVISION") or "unversioned"
    if not revision.strip() or len(revision.encode("utf-8")) > 256:
        raise ValueError("declared code revision is invalid")
    return {
        "declared_revision": revision,
        "source_manifest": manifest,
        "source_manifest_sha256": sha256_json(manifest),
    }


def cad_kernel_identity() -> dict[str, str]:
    values: dict[str, str] = {}
    for package in ("cadquery", "cadquery-ocp"):
        try:
            values[package] = version(package)
        except PackageNotFoundError:
            values[package] = "unavailable"
    return values


def build_identity(
    *,
    prompt: str,
    structured_inputs: Mapping[str, Any],
    model: Mapping[str, Any],
    system_prompt_sha256: str,
    tool_schema_sha256: str,
    sampling_parameters: Mapping[str, Any],
    code_revision: Mapping[str, Any],
    cad_kernel: Mapping[str, str],
) -> dict[str, Any]:
    for label, digest in (
        ("system prompt", system_prompt_sha256),
        ("tool schema", tool_schema_sha256),
    ):
        if not isinstance(digest, str) or _SHA256.fullmatch(digest) is None:
            raise ValueError(f"{label} digest is invalid")
    contract = {
        "contract_version": CONTRACT_VERSION,
        "normalized_prompt": normalize_prompt(prompt),
        "structured_inputs": dict(structured_inputs),
        "model": dict(model),
        "system_prompt_sha256": system_prompt_sha256,
        "tool_schema_sha256": tool_schema_sha256,
        "sampling_parameters": dict(sampling_parameters),
        "code_revision": dict(code_revision),
        "cad_kernel": dict(cad_kernel),
        "limits": dict(_LIMITS),
    }
    return {"identity_sha256": sha256_json(contract), "contract": contract}


def validate_identity(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"identity_sha256", "contract"}:
        raise ValueError("reproducibility identity envelope is invalid")
    digest = value.get("identity_sha256")
    contract = value.get("contract")
    code_revision = contract.get("code_revision") if isinstance(contract, dict) else None
    source_manifest = (
        code_revision.get("source_manifest")
        if isinstance(code_revision, dict)
        else None
    )
    model = contract.get("model") if isinstance(contract, dict) else None
    cad_kernel = contract.get("cad_kernel") if isinstance(contract, dict) else None
    if (
        not isinstance(digest, str)
        or _SHA256.fullmatch(digest) is None
        or not isinstance(contract, dict)
        or set(contract) != _CONTRACT_FIELDS
        or contract.get("contract_version") != CONTRACT_VERSION
        or contract.get("limits") != _LIMITS
        or not isinstance(contract.get("normalized_prompt"), str)
        or normalize_prompt(contract["normalized_prompt"])
        != contract["normalized_prompt"]
        or not isinstance(contract.get("system_prompt_sha256"), str)
        or _SHA256.fullmatch(contract["system_prompt_sha256"]) is None
        or not isinstance(contract.get("tool_schema_sha256"), str)
        or _SHA256.fullmatch(contract["tool_schema_sha256"]) is None
        or not isinstance(contract.get("sampling_parameters"), dict)
        or not isinstance(contract.get("structured_inputs"), dict)
        or not isinstance(model, dict)
        or any(
            not isinstance(model.get(field), str) or not model[field]
            for field in ("model_id", "model_version", "provider")
        )
        or not isinstance(cad_kernel, dict)
        or set(cad_kernel) != {"cadquery", "cadquery-ocp"}
        or any(not isinstance(item, str) or not item for item in cad_kernel.values())
        or not isinstance(code_revision, dict)
        or not isinstance(code_revision.get("declared_revision"), str)
        or not code_revision["declared_revision"]
        or not isinstance(source_manifest, list)
        or not source_manifest
        or any(
            not isinstance(item, dict)
            or set(item) != {"path", "sha256"}
            or not isinstance(item["path"], str)
            or not item["path"]
            or not isinstance(item["sha256"], str)
            or _SHA256.fullmatch(item["sha256"]) is None
            for item in source_manifest
        )
        or code_revision.get("source_manifest_sha256")
        != sha256_json(source_manifest)
        or sha256_json(contract) != digest
    ):
        raise ValueError("reproducibility identity binding is invalid")
    return value


def step_reproducibility_sha256(content: bytes, *, raw_sha256: str) -> str:
    """Exclude only the volatile ISO-10303-21 FILE_NAME timestamp."""

    if _SHA256.fullmatch(raw_sha256) is None or hashlib.sha256(content).hexdigest() != raw_sha256:
        raise ValueError("STEP raw artifact binding is invalid")
    data_offset = content.find(b"DATA;")
    header = content if data_offset < 0 else content[:data_offset]
    matches = tuple(_STEP_TIMESTAMP.finditer(header))
    if len(matches) != 1:
        return raw_sha256
    start, end = matches[0].span("timestamp")
    normalized = content[:start] + _REPRODUCIBILITY_TIMESTAMP + content[end:]
    return hashlib.sha256(normalized).hexdigest()


def build_seal(
    *,
    identity: Mapping[str, Any],
    generation: str,
    plan_records: Sequence[Mapping[str, Any]],
    source_bindings: Sequence[Mapping[str, Any]],
    artifacts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    validated = validate_identity(dict(identity))
    if not generation:
        raise ValueError("reproducibility seal requires a generation")
    ordered_plan = sorted((dict(item) for item in plan_records), key=sha256_json)
    ordered_sources = sorted((dict(item) for item in source_bindings), key=sha256_json)
    ordered_artifacts = sorted((dict(item) for item in artifacts), key=sha256_json)
    if not ordered_plan or not ordered_sources or not ordered_artifacts:
        raise ValueError("reproducibility seal requires plan, source, and artifact evidence")
    reproducibility_artifacts = sorted(
        (
            {
                "kind": item.get("kind"),
                "reproducibility_sha256": item.get(
                    "reproducibility_sha256", item.get("raw_sha256")
                ),
                "size_bytes": item.get("size_bytes"),
            }
            for item in ordered_artifacts
            if item.get("kind") in {"dxf", "glb", "step", "stl"}
        ),
        key=sha256_json,
    )
    if not reproducibility_artifacts:
        raise ValueError("reproducibility seal requires geometry artifacts")
    core = {
        "contract_version": CONTRACT_VERSION,
        "identity_sha256": validated["identity_sha256"],
        "generation": generation,
        "plan_sha256": sha256_json(ordered_plan),
        "source_sha256": sha256_json(ordered_sources),
        "artifact_manifest_sha256": sha256_json(ordered_artifacts),
        "reproducibility_output_sha256": sha256_json(
            reproducibility_artifacts
        ),
        "plan_records": ordered_plan,
        "source_bindings": ordered_sources,
        "artifacts": ordered_artifacts,
    }
    return {**core, "seal_sha256": sha256_json(core)}


def validate_seal(value: object, *, identity_sha256: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("reproducibility seal is invalid")
    artifacts = value.get("artifacts")
    semantic_artifacts = (
        sorted(
            (
                {
                    "kind": item.get("kind"),
                    "reproducibility_sha256": item.get(
                        "reproducibility_sha256", item.get("raw_sha256")
                    ),
                    "size_bytes": item.get("size_bytes"),
                }
                for item in artifacts
                if isinstance(item, dict)
                and item.get("kind") in {"dxf", "glb", "step", "stl"}
            ),
            key=sha256_json,
        )
        if isinstance(artifacts, list)
        else []
    )
    core = {key: item for key, item in value.items() if key != "seal_sha256"}
    if (
        value.get("contract_version") != CONTRACT_VERSION
        or value.get("identity_sha256") != identity_sha256
        or not isinstance(value.get("generation"), str)
        or not isinstance(value.get("plan_records"), list)
        or not isinstance(value.get("source_bindings"), list)
        or not isinstance(value.get("artifacts"), list)
        or not value["plan_records"]
        or not value["source_bindings"]
        or not value["artifacts"]
        or not semantic_artifacts
        or value.get("plan_sha256") != sha256_json(value["plan_records"])
        or value.get("source_sha256") != sha256_json(value["source_bindings"])
        or value.get("artifact_manifest_sha256") != sha256_json(value["artifacts"])
        or value.get("reproducibility_output_sha256")
        != sha256_json(semantic_artifacts)
        or value.get("seal_sha256") != sha256_json(core)
    ):
        raise ValueError("reproducibility seal binding is invalid")
    return value


__all__ = [
    "CONTRACT_VERSION",
    "build_identity",
    "build_seal",
    "cad_kernel_identity",
    "canonical_json",
    "normalize_prompt",
    "sha256_json",
    "source_revision",
    "step_reproducibility_sha256",
    "validate_identity",
    "validate_seal",
]
