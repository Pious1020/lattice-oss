"""Immutable engineering-authoring prompts and the PatchBundle v1 protocol.

The code-authoring model is a source proposer, not an executor or evidence producer.
This module keeps that boundary mechanical: prompts are content addressed and patch
bundles are strict, hash-bound transactions over an in-memory source file map.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

AUTHORING_PROVIDER = "cerebras"
AUTHORING_MODEL = "gpt-oss-120b"
PROMPT_MANIFEST_VERSION = "1.0.0"
PATCH_BUNDLE_PROTOCOL_VERSION = "1.0.0"
PATCH_BUNDLE_OUTPUT_SCHEMA_VERSION = "1.0.0"
HOST_COMPUTE_CONTENT_HASH = "host-compute"
MAX_PATCH_BUNDLE_BYTES = 4 * 1024 * 1024
MAX_PATCH_OPERATIONS = 256
MAX_SOURCE_FILE_BYTES = 2 * 1024 * 1024

_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_.:/-]{0,127}$")
_ASSET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,95}\.txt$")
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
_WINDOWS_RESERVED = {
    "aux",
    "clock$",
    "con",
    "nul",
    "prn",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}
_MANIFEST_KEYS = frozenset({"manifest_version", "registry_sha256", "prompts"})
_PROMPT_ENTRY_KEYS = frozenset(
    {
        "kind",
        "semantic_version",
        "content_hash",
        "asset",
        "input_schema_version",
        "output_schema_version",
        "compatible_workspace_versions",
        "compatible_tool_plugin_sdk_versions",
        "model_route",
        "change_notes",
        "fixture_ids",
    }
)
_MODEL_ROUTE_KEYS = frozenset({"provider", "model"})
_PATCH_BUNDLE_KEYS = frozenset(
    {
        "protocol_version",
        "base_revision_hash",
        "intent",
        "allowed_edit_scope",
        "operations",
        "preserve_requirements",
        "target_diagnostics",
        "declared_tests",
        "expected_artifacts",
    }
)
_PATCH_OPERATION_KEYS = frozenset({"op", "path", "expected_base_hash", "content_hash", "content"})


class AuthoringProtocolError(ValueError):
    """A prompt registry or PatchBundle violated the fail-closed contract."""


class PromptKind(StrEnum):
    INITIAL_IMPLEMENTATION = "initial_implementation"
    COMPILER_SOURCE_POLICY = "compiler_source_policy"
    CAD_KERNEL_TOPOLOGY = "cad_kernel_topology"
    DIMENSIONAL = "dimensional"
    VISUAL = "visual"
    ASSEMBLY_INTERFERENCE = "assembly_interference"
    MANUFACTURING = "manufacturing"


PROMPT_KIND_ORDER = (
    PromptKind.INITIAL_IMPLEMENTATION,
    PromptKind.COMPILER_SOURCE_POLICY,
    PromptKind.CAD_KERNEL_TOPOLOGY,
    PromptKind.DIMENSIONAL,
    PromptKind.VISUAL,
    PromptKind.ASSEMBLY_INTERFERENCE,
    PromptKind.MANUFACTURING,
)


class PatchOperationKind(StrEnum):
    CREATE = "create"
    REPLACE = "replace"
    PATCH = "patch"
    DELETE = "delete"


class PatchIntent(StrEnum):
    CREATE = "create"
    PATCH = "patch"
    PLUGIN = "plugin"


def content_hash(content: bytes) -> str:
    """Return the canonical full SHA-256 reference for bytes."""

    return f"sha256:{hashlib.sha256(content).hexdigest()}"


ABSENT_CONTENT_HASH = content_hash(b"lattice-patch-bundle:absent-content:v1")


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise AuthoringProtocolError("value is not canonical JSON") from exc


def _strict_json(data: str | bytes, *, byte_limit: int) -> object:
    if isinstance(data, str):
        try:
            encoded = data.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise AuthoringProtocolError("JSON must be valid UTF-8") from exc
    elif isinstance(data, bytes):
        encoded = data
    else:
        raise AuthoringProtocolError("JSON input must be text or bytes")
    if len(encoded) > byte_limit:
        raise AuthoringProtocolError("JSON input exceeds the byte limit")

    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise AuthoringProtocolError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        decoded = encoded.decode("utf-8")
        decoder = json.JSONDecoder(object_pairs_hook=object_pairs)
        start = len(decoded) - len(decoded.lstrip())
        value, end = decoder.raw_decode(decoded, start)
    except UnicodeDecodeError as exc:
        raise AuthoringProtocolError("JSON must be valid UTF-8") from exc
    except json.JSONDecodeError as exc:
        stripped = decoded.lstrip()
        if stripped.startswith("```"):
            detail = "malformed JSON: model output starts with a Markdown fence"
        elif stripped and stripped[0] not in '{["-0123456789tfn':
            detail = "malformed JSON: model output starts with a non-JSON prefix"
        else:
            detail = f"malformed JSON at line {exc.lineno} column {exc.colno}"
        raise AuthoringProtocolError(detail) from exc
    if decoded[end:].strip():
        raise AuthoringProtocolError("JSON must not be followed by prose")
    return value


_MODEL_JSON_FENCE = re.compile(
    r"\A```(?:json)?[ \t]*\r?\n(?P<body>.*?)\r?\n```\Z",
    re.IGNORECASE | re.DOTALL,
)


def _strict_model_json(data: str | bytes, *, byte_limit: int) -> object:
    """Accept plain JSON or one exact whole-response JSON Markdown fence."""

    if isinstance(data, bytes):
        try:
            decoded = data.decode("utf-8")
        except UnicodeDecodeError:
            return _strict_json(data, byte_limit=byte_limit)
    elif isinstance(data, str):
        decoded = data
    else:
        return _strict_json(data, byte_limit=byte_limit)
    try:
        encoded = decoded.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise AuthoringProtocolError("JSON must be valid UTF-8") from exc
    if len(encoded) > byte_limit:
        raise AuthoringProtocolError("JSON input exceeds the byte limit")
    stripped = decoded.strip()
    if not stripped.startswith("```"):
        return _strict_json(data, byte_limit=byte_limit)
    match = _MODEL_JSON_FENCE.fullmatch(stripped)
    if match is None:
        raise AuthoringProtocolError(
            "model JSON Markdown fence must contain one JSON payload and no prose"
        )
    return _strict_json(match.group("body"), byte_limit=byte_limit)


def _require_exact_keys(
    value: Mapping[str, object],
    expected: frozenset[str],
    *,
    subject: str,
) -> None:
    actual = frozenset(value)
    if actual == expected:
        return
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    raise AuthoringProtocolError(f"{subject} fields are invalid; missing={missing}, extra={extra}")


def _require_semver(value: object, *, field: str) -> str:
    if not isinstance(value, str) or _SEMVER.fullmatch(value) is None:
        raise AuthoringProtocolError(f"{field} must be a semantic version")
    return value


def _require_hash(value: object, *, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise AuthoringProtocolError(f"{field} must be a full sha256 reference")
    return value


def _require_text(
    value: object,
    *,
    field: str,
    limit: int = 512,
    pattern: re.Pattern[str] | None = None,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or "\x00" in value
        or (pattern is not None and pattern.fullmatch(value) is None)
    ):
        raise AuthoringProtocolError(f"{field} is invalid")
    return value


def _require_unique_texts(
    value: object,
    *,
    field: str,
    minimum: int = 0,
    limit: int = 512,
    pattern: re.Pattern[str] | None = _IDENTIFIER,
) -> tuple[str, ...]:
    if not isinstance(value, list) or not minimum <= len(value) <= limit:
        raise AuthoringProtocolError(f"{field} must be a bounded JSON array")
    result: list[str] = []
    for index, item in enumerate(value):
        result.append(
            _require_text(
                item,
                field=f"{field}[{index}]",
                limit=256,
                pattern=pattern,
            )
        )
    if len(set(result)) != len(result):
        raise AuthoringProtocolError(f"{field} must not contain duplicates")
    return tuple(result)


@dataclass(frozen=True, slots=True)
class PromptEntry:
    """Immutable metadata for one prompt asset."""

    kind: PromptKind
    semantic_version: str
    content_hash: str
    asset: str
    input_schema_version: str
    output_schema_version: str
    compatible_workspace_versions: tuple[str, ...]
    compatible_tool_plugin_sdk_versions: tuple[str, ...]
    provider: str
    model: str
    change_notes: str
    fixture_ids: tuple[str, ...]

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PromptEntry:
        _require_exact_keys(value, _PROMPT_ENTRY_KEYS, subject="prompt entry")
        try:
            kind = PromptKind(value["kind"])
        except (ValueError, TypeError) as exc:
            raise AuthoringProtocolError("prompt kind is unknown") from exc
        route = value["model_route"]
        if not isinstance(route, Mapping):
            raise AuthoringProtocolError("model_route must be an object")
        _require_exact_keys(route, _MODEL_ROUTE_KEYS, subject="model route")
        provider = _require_text(route["provider"], field="model_route.provider")
        model = _require_text(route["model"], field="model_route.model")
        if provider != AUTHORING_PROVIDER or model != AUTHORING_MODEL:
            raise AuthoringProtocolError(
                f"prompt model route must be {AUTHORING_PROVIDER}/{AUTHORING_MODEL}"
            )
        workspace_versions = _require_unique_texts(
            value["compatible_workspace_versions"],
            field="compatible_workspace_versions",
            minimum=1,
            limit=16,
            pattern=None,
        )
        plugin_versions = _require_unique_texts(
            value["compatible_tool_plugin_sdk_versions"],
            field="compatible_tool_plugin_sdk_versions",
            minimum=1,
            limit=16,
            pattern=None,
        )
        for version in (*workspace_versions, *plugin_versions):
            _require_semver(version, field="compatibility version")
        return cls(
            kind=kind,
            semantic_version=_require_semver(value["semantic_version"], field="semantic_version"),
            content_hash=_require_hash(value["content_hash"], field="content_hash"),
            asset=_require_text(
                value["asset"],
                field="asset",
                limit=100,
                pattern=_ASSET_NAME,
            ),
            input_schema_version=_require_semver(
                value["input_schema_version"], field="input_schema_version"
            ),
            output_schema_version=_require_semver(
                value["output_schema_version"], field="output_schema_version"
            ),
            compatible_workspace_versions=workspace_versions,
            compatible_tool_plugin_sdk_versions=plugin_versions,
            provider=provider,
            model=model,
            change_notes=_require_text(value["change_notes"], field="change_notes", limit=1024),
            fixture_ids=_require_unique_texts(
                value["fixture_ids"], field="fixture_ids", minimum=1, limit=64
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "semantic_version": self.semantic_version,
            "content_hash": self.content_hash,
            "asset": self.asset,
            "input_schema_version": self.input_schema_version,
            "output_schema_version": self.output_schema_version,
            "compatible_workspace_versions": list(self.compatible_workspace_versions),
            "compatible_tool_plugin_sdk_versions": list(self.compatible_tool_plugin_sdk_versions),
            "model_route": {"provider": self.provider, "model": self.model},
            "change_notes": self.change_notes,
            "fixture_ids": list(self.fixture_ids),
        }

    def is_compatible_with(self, *, workspace_version: str, plugin_sdk_version: str) -> bool:
        return (
            workspace_version in self.compatible_workspace_versions
            and plugin_sdk_version in self.compatible_tool_plugin_sdk_versions
        )


_UNIVERSAL_PROMPT_MARKERS = (
    "DETERMINISTIC ENGINEERING SOURCE",
    "PARAMETERS, UNITS, AND CALCULATIONS",
    "MODULARITY AND STABLE IDENTITY",
    "REQUIREMENT PRESERVATION AND MINIMAL PATCHES",
    "TRUTHFULNESS",
    "EXACT OUTPUT",
    '"protocol_version": "1.0.0"',
    "Return exactly one JSON object and no prose",
)
_SPECIFIC_PROMPT_MARKERS: Mapping[PromptKind, tuple[str, ...]] = MappingProxyType(
    {
        PromptKind.INITIAL_IMPLEMENTATION: (
            "DesignGraph slice",
            "imported references",
            "execution budgets",
            "existing accepted modules",
        ),
        PromptKind.COMPILER_SOURCE_POLICY: (
            "compiler or import diagnostics",
            "source-policy violations",
            "allowed source subset",
            "base hashes",
        ),
        PromptKind.CAD_KERNEL_TOPOLOGY: (
            "kernel exception",
            "operation stack",
            "topology validation results",
            "required downstream identities",
        ),
        PromptKind.DIMENSIONAL: (
            "measured value",
            "required value and tolerance",
            "dependency trace",
            "unit context",
        ),
        PromptKind.VISUAL: (
            "canonical renders",
            "vision findings",
            "occlusion information",
            "camera failure",
        ),
        PromptKind.ASSEMBLY_INTERFERENCE: (
            "interfering component identities",
            "penetration estimates",
            "joint and mate definitions",
            "motion state",
        ),
        PromptKind.MANUFACTURING: (
            "process definition",
            "rule provenance",
            "responsible features",
            "human manufacturing review",
        ),
    }
)


class PromptRegistry:
    """An immutable, content-addressed registry containing exactly seven routes."""

    __slots__ = (
        "_entries",
        "_entry_by_kind",
        "_manifest_bytes",
        "_prompts",
        "_sealed",
        "reference",
    )

    def __init__(
        self,
        *,
        reference: str,
        entries: tuple[PromptEntry, ...],
        prompts: Mapping[PromptKind, str],
        manifest_bytes: bytes,
    ) -> None:
        object.__setattr__(
            self,
            "reference",
            _require_hash(reference, field="registry reference"),
        )
        object.__setattr__(self, "_entries", entries)
        object.__setattr__(
            self,
            "_entry_by_kind",
            MappingProxyType({entry.kind: entry for entry in entries}),
        )
        object.__setattr__(self, "_prompts", MappingProxyType(dict(prompts)))
        object.__setattr__(self, "_manifest_bytes", bytes(manifest_bytes))
        object.__setattr__(self, "_sealed", True)

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_sealed", False):
            raise AttributeError("PromptRegistry is immutable")
        object.__setattr__(self, name, value)

    @property
    def entries(self) -> tuple[PromptEntry, ...]:
        return self._entries

    @classmethod
    def load_default(cls, root: str | Path | None = None) -> PromptRegistry:
        """Load package assets, or an explicitly supplied prompt-asset directory."""

        if root is None:
            asset_root: Any = importlib.resources.files(__package__).joinpath("prompts")
        else:
            root_path = Path(root)
            asset_root = (
                root_path / "prompts"
                if not (root_path / "manifest.json").is_file()
                and (root_path / "prompts" / "manifest.json").is_file()
                else root_path
            )
        try:
            manifest_bytes = asset_root.joinpath("manifest.json").read_bytes()
        except (FileNotFoundError, OSError) as exc:
            raise AuthoringProtocolError("prompt manifest is unavailable") from exc
        value = _strict_json(manifest_bytes, byte_limit=256 * 1024)
        if not isinstance(value, Mapping):
            raise AuthoringProtocolError("prompt manifest must be an object")
        _require_exact_keys(value, _MANIFEST_KEYS, subject="prompt manifest")
        if value["manifest_version"] != PROMPT_MANIFEST_VERSION:
            raise AuthoringProtocolError("prompt manifest version is unsupported")
        reference = _require_hash(value["registry_sha256"], field="registry_sha256")
        prompt_values = value["prompts"]
        if not isinstance(prompt_values, list):
            raise AuthoringProtocolError("prompts must be an array")
        expected_reference = content_hash(
            _canonical_json(
                {
                    "manifest_version": value["manifest_version"],
                    "prompts": prompt_values,
                }
            )
        )
        if reference != expected_reference:
            raise AuthoringProtocolError("prompt manifest registry hash mismatch")

        entries: list[PromptEntry] = []
        prompts: dict[PromptKind, str] = {}
        assets: set[str] = set()
        for raw_entry in prompt_values:
            if not isinstance(raw_entry, Mapping):
                raise AuthoringProtocolError("prompt entries must be objects")
            entry = PromptEntry.from_mapping(raw_entry)
            if entry.kind in prompts:
                raise AuthoringProtocolError("prompt kinds must be unique")
            if entry.asset in assets:
                raise AuthoringProtocolError("prompt assets must be unique")
            try:
                prompt_bytes = asset_root.joinpath(entry.asset).read_bytes()
            except (FileNotFoundError, OSError) as exc:
                raise AuthoringProtocolError(f"prompt asset is unavailable: {entry.asset}") from exc
            if len(prompt_bytes) > 128 * 1024:
                raise AuthoringProtocolError("prompt asset exceeds the byte limit")
            if content_hash(prompt_bytes) != entry.content_hash:
                raise AuthoringProtocolError(f"prompt asset hash mismatch: {entry.kind.value}")
            try:
                prompt = prompt_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise AuthoringProtocolError("prompt asset must be UTF-8") from exc
            if "\x00" in prompt or not prompt.endswith("\n"):
                raise AuthoringProtocolError("prompt asset text is malformed")
            normalized_prompt = " ".join(prompt.split())
            missing_markers = [
                marker
                for marker in (
                    *_UNIVERSAL_PROMPT_MARKERS,
                    *_SPECIFIC_PROMPT_MARKERS[entry.kind],
                )
                if marker not in normalized_prompt
            ]
            if missing_markers:
                raise AuthoringProtocolError(
                    f"prompt {entry.kind.value} omits required contract markers: {missing_markers}"
                )
            entries.append(entry)
            prompts[entry.kind] = prompt
            assets.add(entry.asset)

        kinds = tuple(entry.kind for entry in entries)
        if kinds != PROMPT_KIND_ORDER:
            raise AuthoringProtocolError(
                "prompt manifest must contain exactly seven kinds in canonical order"
            )
        return cls(
            reference=reference,
            entries=tuple(entries),
            prompts=prompts,
            manifest_bytes=manifest_bytes,
        )

    @staticmethod
    def _coerce_kind(kind: PromptKind | str) -> PromptKind:
        try:
            return kind if isinstance(kind, PromptKind) else PromptKind(kind)
        except ValueError as exc:
            raise AuthoringProtocolError(f"unknown prompt kind: {kind}") from exc

    def entry_for(self, kind: PromptKind | str) -> PromptEntry:
        return self._entry_by_kind[self._coerce_kind(kind)]

    def prompt_for(self, kind: PromptKind | str) -> str:
        return self._prompts[self._coerce_kind(kind)]

    @staticmethod
    def _write_immutable(path: Path, content: bytes) -> None:
        try:
            existing = path.lstat()
        except FileNotFoundError:
            path.write_bytes(content)
            return
        if not stat.S_ISREG(existing.st_mode) or path.is_symlink():
            raise AuthoringProtocolError(f"prompt target is not a regular file: {path.name}")
        if path.read_bytes() != content:
            raise AuthoringProtocolError(
                f"immutable prompt target has conflicting content: {path.name}"
            )

    def materialize(self, workspace_prompts_root: str | Path) -> Mapping[str, Path]:
        """Copy the exact registry into a project-local prompt directory.

        Existing matching assets make the operation idempotent. Existing differing
        assets are never overwritten under an immutable version.
        """

        root = Path(workspace_prompts_root)
        if not root.is_absolute():
            raise AuthoringProtocolError("workspace prompt root must be absolute")
        if root.exists() and root.is_symlink():
            raise AuthoringProtocolError("workspace prompt root must not be a symlink")
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise AuthoringProtocolError("workspace prompt root is unavailable") from exc
        manifest_path = root / "manifest.json"
        self._write_immutable(manifest_path, self._manifest_bytes)
        result: dict[str, Path] = {"manifest": manifest_path}
        for entry in self._entries:
            path = root / entry.asset
            self._write_immutable(path, self._prompts[entry.kind].encode("utf-8"))
            result[entry.kind.value] = path
        return MappingProxyType(result)


def _safe_source_path(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise AuthoringProtocolError(f"{field} is invalid")
    if (
        "\x00" in value
        or "\\" in value
        or value.startswith("/")
        or value.endswith("/")
        or "//" in value
    ):
        raise AuthoringProtocolError(f"{field} must be a canonical project-relative path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or len(path.parts) < 2
        or path.parts[0] != "source"
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or any(part == ".git" for part in path.parts)
        or any(
            _PATH_SEGMENT.fullmatch(part) is None
            or part.endswith(".")
            or part.split(".", 1)[0].casefold() in _WINDOWS_RESERVED
            for part in path.parts
        )
    ):
        raise AuthoringProtocolError(f"{field} must remain under source/")
    return value


def _safe_scope(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise AuthoringProtocolError(f"{field} is invalid")
    if value.endswith("/**"):
        base = value[:-3]
        if base != "source":
            _safe_source_path(base, field=field)
        return value
    if "*" in value:
        raise AuthoringProtocolError(f"{field} contains an unsupported wildcard")
    return _safe_source_path(value, field=field)


def _scope_contains(scope: str, path: str) -> bool:
    if scope.endswith("/**"):
        prefix = scope[:-2]
        return path.startswith(prefix)
    return path == scope


def _source_bytes(value: bytes | str, *, field: str) -> bytes:
    if isinstance(value, bytes):
        content = value
    elif isinstance(value, str):
        try:
            content = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise AuthoringProtocolError(f"{field} is not valid UTF-8") from exc
    else:
        raise AuthoringProtocolError(f"{field} must be bytes or text")
    if len(content) > MAX_SOURCE_FILE_BYTES:
        raise AuthoringProtocolError(f"{field} exceeds the source file byte limit")
    return content


def file_map_hash(files: Mapping[str, bytes | str]) -> str:
    """Hash a canonical source file map without path or concatenation ambiguity."""

    normalized: list[tuple[str, bytes]] = []
    folded: set[str] = set()
    for raw_path, raw_content in files.items():
        path = _safe_source_path(raw_path, field="file map path")
        if path.casefold() in folded:
            raise AuthoringProtocolError("file map contains case-colliding paths")
        folded.add(path.casefold())
        normalized.append((path, _source_bytes(raw_content, field=f"file map {path}")))
    normalized.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    digest.update(b"lattice-source-file-map/v1\0")
    for path, payload in normalized:
        path_bytes = path.encode("utf-8")
        digest.update(len(path_bytes).to_bytes(8, "big"))
        digest.update(path_bytes)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return f"sha256:{digest.hexdigest()}"


@dataclass(frozen=True, slots=True)
class PatchOperation:
    op: PatchOperationKind
    path: str
    expected_base_hash: str
    content_hash: str
    content: str | None

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PatchOperation:
        _require_exact_keys(value, _PATCH_OPERATION_KEYS, subject="patch operation")
        try:
            operation = PatchOperationKind(value["op"])
        except (ValueError, TypeError) as exc:
            raise AuthoringProtocolError("patch operation kind is invalid") from exc
        path = _safe_source_path(value["path"], field="patch operation path")
        expected_base_hash = _require_hash(value["expected_base_hash"], field="expected_base_hash")
        result_hash = _require_hash(value["content_hash"], field="content_hash")
        raw_content = value["content"]
        if operation is PatchOperationKind.DELETE:
            if raw_content is not None or result_hash != ABSENT_CONTENT_HASH:
                raise AuthoringProtocolError(
                    "delete operations require null content and the absent content hash"
                )
            if expected_base_hash == ABSENT_CONTENT_HASH:
                raise AuthoringProtocolError("delete operations require an existing base")
            content: str | None = None
        else:
            if not isinstance(raw_content, str):
                raise AuthoringProtocolError("non-delete operation content must be text")
            payload = _source_bytes(raw_content, field=f"operation content for {path}")
            if content_hash(payload) != result_hash:
                raise AuthoringProtocolError("operation content hash mismatch")
            if operation is PatchOperationKind.CREATE:
                if expected_base_hash != ABSENT_CONTENT_HASH:
                    raise AuthoringProtocolError(
                        "create operations require the absent expected base hash"
                    )
            elif expected_base_hash == ABSENT_CONTENT_HASH:
                raise AuthoringProtocolError(
                    "replace and patch operations require an existing base"
                )
            content = raw_content
        return cls(
            op=operation,
            path=path,
            expected_base_hash=expected_base_hash,
            content_hash=result_hash,
            content=content,
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "op": self.op.value,
            "path": self.path,
            "expected_base_hash": self.expected_base_hash,
            "content_hash": self.content_hash,
            "content": self.content,
        }


@dataclass(frozen=True, slots=True)
class PatchBundle:
    """Strict PatchBundle v1, applicable as one pure transaction."""

    protocol_version: str
    base_revision_hash: str
    intent: PatchIntent
    allowed_edit_scope: tuple[str, ...]
    operations: tuple[PatchOperation, ...]
    preserve_requirements: tuple[str, ...]
    target_diagnostics: tuple[str, ...]
    declared_tests: tuple[str, ...]
    expected_artifacts: tuple[str, ...]

    @classmethod
    def from_json(cls, data: str | bytes) -> PatchBundle:
        value = _strict_json(data, byte_limit=MAX_PATCH_BUNDLE_BYTES)
        if not isinstance(value, Mapping):
            raise AuthoringProtocolError("PatchBundle must be a JSON object")
        return cls.from_mapping(value)

    @classmethod
    def from_model_json(cls, data: str | bytes) -> PatchBundle:
        """Parse strict model JSON and bind host-computed result digests.

        A text-only authoring model can copy the exact supplied base hashes, but
        cannot reliably calculate SHA-256 for source it has just composed. The
        protocol therefore permits one explicit sentinel for non-delete result
        content. The host replaces only that field with the digest of the exact
        UTF-8 bytes before running the normal, fully hash-bound validator.
        """

        value = _strict_model_json(data, byte_limit=MAX_PATCH_BUNDLE_BYTES)
        if not isinstance(value, Mapping):
            raise AuthoringProtocolError("PatchBundle must be a JSON object")
        _require_exact_keys(value, _PATCH_BUNDLE_KEYS, subject="PatchBundle")
        raw_operations = value["operations"]
        if not isinstance(raw_operations, list):
            raise AuthoringProtocolError("operations must be an array")
        operations: list[dict[str, object]] = []
        for raw_operation in raw_operations:
            if not isinstance(raw_operation, Mapping):
                raise AuthoringProtocolError("operations must contain objects")
            _require_exact_keys(
                raw_operation,
                _PATCH_OPERATION_KEYS,
                subject="patch operation",
            )
            operation = dict(raw_operation)
            if operation["content_hash"] == HOST_COMPUTE_CONTENT_HASH:
                if operation["op"] == PatchOperationKind.DELETE.value:
                    raise AuthoringProtocolError(
                        "delete operations cannot use the host-compute sentinel"
                    )
                content = operation["content"]
                if not isinstance(content, str):
                    raise AuthoringProtocolError(
                        "host-computed content hash requires text content"
                    )
                operation["content_hash"] = content_hash(
                    _source_bytes(content, field="host-computed operation content")
                )
            operations.append(operation)
        normalized = dict(value)
        normalized["operations"] = operations
        return cls.from_mapping(normalized)

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PatchBundle:
        _require_exact_keys(value, _PATCH_BUNDLE_KEYS, subject="PatchBundle")
        if value["protocol_version"] != PATCH_BUNDLE_PROTOCOL_VERSION:
            raise AuthoringProtocolError("PatchBundle protocol version is unsupported")
        try:
            intent = PatchIntent(value["intent"])
        except (ValueError, TypeError) as exc:
            raise AuthoringProtocolError("PatchBundle intent is invalid") from exc
        raw_scopes = value["allowed_edit_scope"]
        if not isinstance(raw_scopes, list) or not 1 <= len(raw_scopes) <= 256:
            raise AuthoringProtocolError("allowed_edit_scope must be a bounded array")
        scopes = tuple(
            _safe_scope(scope, field=f"allowed_edit_scope[{index}]")
            for index, scope in enumerate(raw_scopes)
        )
        if len(set(scopes)) != len(scopes):
            raise AuthoringProtocolError("allowed_edit_scope contains duplicates")

        raw_operations = value["operations"]
        if (
            not isinstance(raw_operations, list)
            or not 1 <= len(raw_operations) <= MAX_PATCH_OPERATIONS
        ):
            raise AuthoringProtocolError("operations must be a non-empty bounded array")
        operations: list[PatchOperation] = []
        paths: set[str] = set()
        folded_paths: set[str] = set()
        for raw_operation in raw_operations:
            if not isinstance(raw_operation, Mapping):
                raise AuthoringProtocolError("operations must contain objects")
            operation = PatchOperation.from_mapping(raw_operation)
            if operation.path in paths:
                raise AuthoringProtocolError(
                    f"duplicate operation path is forbidden: {operation.path}"
                )
            if operation.path.casefold() in folded_paths:
                raise AuthoringProtocolError(
                    f"case-colliding operation path is forbidden: {operation.path}"
                )
            if not any(_scope_contains(scope, operation.path) for scope in scopes):
                raise AuthoringProtocolError(
                    f"operation is outside allowed_edit_scope: {operation.path}"
                )
            paths.add(operation.path)
            folded_paths.add(operation.path.casefold())
            operations.append(operation)
        return cls(
            protocol_version=PATCH_BUNDLE_PROTOCOL_VERSION,
            base_revision_hash=_require_hash(
                value["base_revision_hash"], field="base_revision_hash"
            ),
            intent=intent,
            allowed_edit_scope=scopes,
            operations=tuple(operations),
            preserve_requirements=_require_unique_texts(
                value["preserve_requirements"], field="preserve_requirements"
            ),
            target_diagnostics=_require_unique_texts(
                value["target_diagnostics"], field="target_diagnostics"
            ),
            declared_tests=_require_unique_texts(value["declared_tests"], field="declared_tests"),
            expected_artifacts=_require_unique_texts(
                value["expected_artifacts"], field="expected_artifacts"
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "protocol_version": self.protocol_version,
            "base_revision_hash": self.base_revision_hash,
            "intent": self.intent.value,
            "allowed_edit_scope": list(self.allowed_edit_scope),
            "operations": [operation.to_mapping() for operation in self.operations],
            "preserve_requirements": list(self.preserve_requirements),
            "target_diagnostics": list(self.target_diagnostics),
            "declared_tests": list(self.declared_tests),
            "expected_artifacts": list(self.expected_artifacts),
        }

    def apply(
        self,
        files: Mapping[str, bytes | str],
        *,
        allowed_paths: Iterable[str],
    ) -> dict[str, bytes]:
        """Apply all operations or raise without mutating the caller's file map.

        ``patch`` is intentionally a full desired-file payload. Its minimality comes
        from the operation and host-approved path scope; complete result bytes make
        hashing and application deterministic and avoid an ambiguous diff dialect.
        """

        normalized: dict[str, bytes] = {}
        folded: set[str] = set()
        for raw_path, raw_content in files.items():
            path = _safe_source_path(raw_path, field="file map path")
            if path in normalized:
                raise AuthoringProtocolError("file map contains duplicate canonical paths")
            if path.casefold() in folded:
                raise AuthoringProtocolError("file map contains case-colliding paths")
            folded.add(path.casefold())
            normalized[path] = _source_bytes(raw_content, field=f"file map {path}")
        if file_map_hash(normalized) != self.base_revision_hash:
            raise AuthoringProtocolError("PatchBundle base revision hash is stale")

        caller_scopes = tuple(
            _safe_scope(scope, field=f"allowed_paths[{index}]")
            for index, scope in enumerate(allowed_paths)
        )
        if not caller_scopes:
            raise AuthoringProtocolError("caller allowed_paths must not be empty")

        prepared: list[tuple[PatchOperation, bytes | None]] = []
        for operation in self.operations:
            if not any(_scope_contains(scope, operation.path) for scope in caller_scopes):
                raise AuthoringProtocolError(
                    f"operation is outside caller allowed_paths: {operation.path}"
                )
            existing = normalized.get(operation.path)
            actual_hash = ABSENT_CONTENT_HASH if existing is None else content_hash(existing)
            if actual_hash != operation.expected_base_hash:
                raise AuthoringProtocolError(f"operation base hash is stale for {operation.path}")
            if operation.op is PatchOperationKind.CREATE:
                if existing is not None:
                    raise AuthoringProtocolError(f"create target already exists: {operation.path}")
            elif existing is None:
                raise AuthoringProtocolError(
                    f"{operation.op.value} target does not exist: {operation.path}"
                )
            payload = (
                None
                if operation.content is None
                else _source_bytes(
                    operation.content,
                    field=f"operation content for {operation.path}",
                )
            )
            if payload is not None and content_hash(payload) != operation.content_hash:
                raise AuthoringProtocolError(f"operation result hash mismatch for {operation.path}")
            prepared.append((operation, payload))

        result = dict(normalized)
        for operation, payload in prepared:
            if operation.op is PatchOperationKind.DELETE:
                del result[operation.path]
            else:
                if payload is None:
                    raise AuthoringProtocolError(
                        f"non-delete operation omitted content: {operation.path}"
                    )
                result[operation.path] = payload
        return result
