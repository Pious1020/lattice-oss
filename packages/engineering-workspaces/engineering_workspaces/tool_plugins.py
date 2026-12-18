"""Governed project-local ToolPlugin SDK contracts and lifecycle persistence."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from types import MappingProxyType

TOOL_PLUGIN_MANIFEST_VERSION = "1.0.0"
TOOL_PLUGIN_SDK_VERSION = "1.0.0"
TOOL_PLUGIN_RECORD_VERSION = "1.0.0"
TOOL_PLUGIN_EVIDENCE_REPORT_VERSION = "1.0.0"
MAX_PLUGIN_SOURCE_BYTES = 2 * 1024 * 1024
MAX_PLUGIN_SOURCE_FILES = 128
MAX_PLUGIN_EVIDENCE_REPORT_BYTES = 1024 * 1024
MAX_PLUGIN_EVIDENCE_DIAGNOSTICS = 256
MAX_PLUGIN_EVIDENCE_CHECKS = 768

_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
_HMAC_SHA256 = re.compile(r"^hmac-sha256:[0-9a-f]{64}$")
_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_EVIDENCE_ID = re.compile(r"^evidence-[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")
_PYTHON_SYMBOL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,255}$")
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
_SOURCE_TEMP_NAME = re.compile(r"^\.source-[A-Za-z0-9_-]{6,64}\.tmp$")

_EVIDENCE_TEMP_CLEANUP_WARNING = (
    "ToolPlugin evidence temporary-file cleanup failed; a private stale file may remain"
)
_REGISTRY_TEMP_CLEANUP_WARNING = (
    "ToolPlugin registry temporary-file cleanup failed; a private stale file may remain"
)

_MANIFEST_KEYS = frozenset(
    {
        "manifest_version",
        "plugin_id",
        "version",
        "content_hash",
        "sdk_version",
        "entry_points",
        "input_schemas",
        "output_schemas",
        "capabilities",
        "permissions",
        "resources",
        "filesystem",
        "network",
        "executables",
        "risks",
        "determinism",
        "artifact_types",
        "tests",
        "limitations",
        "provenance",
        "source_hashes",
    }
)
_RESOURCE_KEYS = frozenset(
    {
        "wall_time_seconds",
        "cpu_time_seconds",
        "memory_bytes",
        "max_output_bytes",
        "max_files",
        "max_processes",
    }
)
_FILESYSTEM_KEYS = frozenset({"read", "write"})
_NETWORK_KEYS = frozenset({"required", "endpoints"})
_EXECUTABLE_KEYS = frozenset({"name", "version", "sha256"})
_DETERMINISM_KEYS = frozenset({"deterministic", "seed_inputs"})
_PROVENANCE_KEYS = frozenset({"origin", "authoring_prompt", "source"})
_EVIDENCE_KEYS = frozenset({"source_policy", "compile", "adversarial_tests", "acceptance_tests"})
_EVIDENCE_REPORT_KEYS = frozenset(
    {
        "report_version",
        "workspace_id",
        "run_id",
        "plugin_hash",
        "plugin_version",
        "stage",
        "producer",
        "source_hashes",
        "gate_fingerprint",
        "plan_hash",
        "expected_checks",
        "predecessor_id",
        "execution",
        "attestation",
    }
)
_EVIDENCE_EXECUTION_KEYS = frozenset(
    {
        "contained",
        "containment_backend",
        "strong_untrusted",
        "exit_code",
        "timed_out",
        "checks_run",
        "checks_failed",
        "diagnostics",
    }
)
_RECORD_KEYS = frozenset(
    {
        "record_version",
        "workspace_id",
        "run_id",
        "plugin_hash",
        "manifest",
        "state",
        "reason",
        "evidence",
        "history",
        "actual_source_hashes",
        "record_hash",
    }
)
_ALLOWED_PERMISSIONS = frozenset(
    {
        "workspace:read",
        "artifacts:write",
        "builds:write",
        "logs:write",
    }
)
_READ_ROOTS = frozenset({"source", "references", "parameters", "design", "requirements"})
_WRITE_ROOTS = frozenset({"artifacts", "builds", "logs"})
_EVIDENCE_PRODUCERS = MappingProxyType(
    {
        "source_policy": "lattice-source-policy",
        "compile": "lattice-contained-compiler",
        "adversarial_tests": "lattice-adversarial-runner",
        "acceptance_tests": "lattice-acceptance-runner",
    }
)
_EVIDENCE_STAGES = tuple(_EVIDENCE_PRODUCERS)
_RESOURCE_LIMITS = MappingProxyType(
    {
        "wall_time_seconds": 900,
        "cpu_time_seconds": 900,
        "memory_bytes": 8 * 1024 * 1024 * 1024,
        "max_output_bytes": 256 * 1024 * 1024,
        "max_files": 10_000,
        "max_processes": 32,
    }
)


class ToolPluginError(RuntimeError):
    """A ToolPlugin manifest, candidate, or lifecycle transition is invalid."""


def _warn_cleanup_failure(message: str) -> None:
    """Emit a fixed-size best-effort cleanup diagnostic without masking an error."""

    try:
        warnings.warn(message, RuntimeWarning, stacklevel=3)
    except Exception:
        # Warning filters may promote diagnostics to exceptions. Cleanup must
        # never replace the persistence error (or successful durable write).
        pass


class ToolPluginState(StrEnum):
    PROPOSED = "proposed"
    POLICY_REJECTED = "policy_rejected"
    COMPILE_FAILED = "compile_failed"
    TEST_FAILED = "test_failed"
    ACCEPTED_PROJECT = "accepted_project"
    REVOKED = "revoked"
    SUPERSEDED = "superseded"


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
        raise ToolPluginError("value is not canonical JSON") from exc


def _hash_bytes(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def _strict_json(data: bytes) -> object:
    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ToolPluginError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(data, object_pairs_hook=object_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ToolPluginError("stored ToolPlugin record is malformed") from exc


def _require_exact_keys(
    value: Mapping[str, object],
    expected: frozenset[str],
    *,
    subject: str,
) -> None:
    actual = frozenset(value)
    if actual == expected:
        return
    raise ToolPluginError(
        f"{subject} fields are invalid; "
        f"missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
    )


def _require_hash(value: object, *, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ToolPluginError(f"{field} must be a full sha256 reference")
    return value


def _require_text(
    value: object,
    *,
    field: str,
    pattern: re.Pattern[str] | None = None,
    limit: int = 512,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or "\x00" in value
        or (pattern is not None and pattern.fullmatch(value) is None)
    ):
        raise ToolPluginError(f"{field} is invalid")
    return value


def _require_semver(value: object, *, field: str) -> str:
    return _require_text(value, field=field, pattern=_SEMVER, limit=64)


def _text_tuple(
    value: object,
    *,
    field: str,
    minimum: int = 0,
    maximum: int = 256,
    pattern: re.Pattern[str] | None = _NAME,
) -> tuple[str, ...]:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ToolPluginError(f"{field} must be a bounded array")
    result = tuple(
        _require_text(item, field=f"{field}[{index}]", pattern=pattern)
        for index, item in enumerate(value)
    )
    if len(set(result)) != len(result):
        raise ToolPluginError(f"{field} contains duplicates")
    return result


def _project_path(value: object, *, field: str, allow_scope: bool = False) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ToolPluginError(f"{field} is invalid")
    scope_suffix = allow_scope and value.endswith("/**")
    candidate = value[:-3] if scope_suffix else value
    if (
        "\x00" in candidate
        or "\\" in candidate
        or candidate.startswith("/")
        or candidate.endswith("/")
        or "//" in candidate
        or ("*" in candidate)
    ):
        raise ToolPluginError(f"{field} must be a canonical project-relative path")
    path = PurePosixPath(candidate)
    if (
        path.is_absolute()
        or (len(path.parts) < 2 and not (scope_suffix and len(path.parts) == 1))
        or path.as_posix() != candidate
        or any(part in {"", ".", "..", ".git"} for part in path.parts)
        or any(_PATH_SEGMENT.fullmatch(part) is None for part in path.parts)
    ):
        raise ToolPluginError(f"{field} is outside the project contract")
    return value


def _plugin_source_path(value: object, *, field: str) -> str:
    path = _project_path(value, field=field)
    parts = PurePosixPath(path).parts
    if parts[:2] != ("source", "plugins"):
        raise ToolPluginError(f"{field} must remain under source/plugins/")
    return path


def _source_hash_mapping(value: object, *, field: str) -> Mapping[str, str]:
    if not isinstance(value, Mapping) or not 1 <= len(value) <= MAX_PLUGIN_SOURCE_FILES:
        raise ToolPluginError(f"{field} must be a non-empty bounded object")
    result: dict[str, str] = {}
    for raw_path, raw_hash in value.items():
        path = _plugin_source_path(raw_path, field=f"{field} path")
        if path in result:
            raise ToolPluginError(f"{field} contains a duplicate path")
        result[path] = _require_hash(raw_hash, field=f"{field}[{path}]")
    return MappingProxyType(dict(sorted(result.items())))


def _deep_freeze(value: object) -> object:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ToolPluginError("JSON object keys must be strings")
        return MappingProxyType(
            {
                key: _deep_freeze(item)
                for key, item in sorted(value.items(), key=lambda pair: pair[0])
            }
        )
    if isinstance(value, list | tuple):
        return tuple(_deep_freeze(item) for item in value)
    if value is None or isinstance(value, str | bool | int | float):
        return value
    raise ToolPluginError("manifest contains a non-JSON value")


def _deep_thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _deep_thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_deep_thaw(item) for item in value]
    return value


def _schema_mapping(value: object, *, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or not 1 <= len(value) <= 128:
        raise ToolPluginError(f"{field} must be a non-empty bounded object")
    result: dict[str, object] = {}
    for raw_name, raw_schema in value.items():
        name = _require_text(raw_name, field=f"{field} key", pattern=_NAME)
        if not isinstance(raw_schema, Mapping):
            raise ToolPluginError(f"{field}.{name} must be a JSON Schema object")
        canonical = _canonical_json(raw_schema)
        if len(canonical) > 128 * 1024:
            raise ToolPluginError(f"{field}.{name} exceeds the schema byte limit")
        result[name] = _deep_freeze(raw_schema)
    return MappingProxyType(result)


@dataclass(frozen=True, slots=True)
class PluginResources:
    wall_time_seconds: int
    cpu_time_seconds: int
    memory_bytes: int
    max_output_bytes: int
    max_files: int
    max_processes: int

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PluginResources:
        _require_exact_keys(value, _RESOURCE_KEYS, subject="plugin resources")
        parsed: dict[str, int] = {}
        for field, hard_limit in _RESOURCE_LIMITS.items():
            item = value[field]
            if isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= hard_limit:
                raise ToolPluginError(f"resources.{field} exceeds the governed limit")
            parsed[field] = item
        return cls(**parsed)

    def to_mapping(self) -> dict[str, int]:
        return {
            "wall_time_seconds": self.wall_time_seconds,
            "cpu_time_seconds": self.cpu_time_seconds,
            "memory_bytes": self.memory_bytes,
            "max_output_bytes": self.max_output_bytes,
            "max_files": self.max_files,
            "max_processes": self.max_processes,
        }


@dataclass(frozen=True, slots=True)
class PluginFilesystem:
    read: tuple[str, ...]
    write: tuple[str, ...]

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PluginFilesystem:
        _require_exact_keys(value, _FILESYSTEM_KEYS, subject="plugin filesystem")
        parsed: dict[str, tuple[str, ...]] = {}
        for mode in ("read", "write"):
            raw_paths = value[mode]
            if not isinstance(raw_paths, list) or len(raw_paths) > 128:
                raise ToolPluginError(f"filesystem.{mode} must be a bounded array")
            paths = tuple(
                _project_path(
                    path,
                    field=f"filesystem.{mode}[{index}]",
                    allow_scope=True,
                )
                for index, path in enumerate(raw_paths)
            )
            if len(set(paths)) != len(paths):
                raise ToolPluginError(f"filesystem.{mode} contains duplicates")
            parsed[mode] = paths
        return cls(**parsed)

    def to_mapping(self) -> dict[str, object]:
        return {"read": list(self.read), "write": list(self.write)}


@dataclass(frozen=True, slots=True)
class ExecutableRequirement:
    name: str
    version: str
    sha256: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> ExecutableRequirement:
        _require_exact_keys(value, _EXECUTABLE_KEYS, subject="executable requirement")
        return cls(
            name=_require_text(value["name"], field="executable.name", pattern=_NAME),
            version=_require_semver(value["version"], field="executable.version"),
            sha256=_require_hash(value["sha256"], field="executable.sha256"),
        )

    def to_mapping(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version, "sha256": self.sha256}


@dataclass(frozen=True, slots=True)
class ToolPluginManifest:
    manifest_version: str
    plugin_id: str
    version: str
    content_hash: str
    sdk_version: str
    entry_points: Mapping[str, str]
    input_schemas: Mapping[str, object]
    output_schemas: Mapping[str, object]
    capabilities: tuple[str, ...]
    permissions: tuple[str, ...]
    resources: PluginResources
    filesystem: PluginFilesystem
    network_required: bool
    network_endpoints: tuple[str, ...]
    executables: tuple[ExecutableRequirement, ...]
    risks: tuple[str, ...]
    deterministic: bool
    seed_inputs: tuple[str, ...]
    artifact_types: tuple[str, ...]
    tests: tuple[str, ...]
    limitations: tuple[str, ...]
    provenance: Mapping[str, str]
    source_hashes: Mapping[str, str]

    @staticmethod
    def compute_content_hash(value: Mapping[str, object]) -> str:
        """Compute the manifest hash over every declaration except the hash itself."""

        _require_exact_keys(value, _MANIFEST_KEYS, subject="ToolPlugin manifest")
        body = {key: item for key, item in value.items() if key != "content_hash"}
        return _hash_bytes(_canonical_json(body))

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> ToolPluginManifest:
        _require_exact_keys(value, _MANIFEST_KEYS, subject="ToolPlugin manifest")
        if value["manifest_version"] != TOOL_PLUGIN_MANIFEST_VERSION:
            raise ToolPluginError("ToolPlugin manifest version is unsupported")
        if value["sdk_version"] != TOOL_PLUGIN_SDK_VERSION:
            raise ToolPluginError("ToolPlugin SDK version is unsupported")
        expected_hash = cls.compute_content_hash(value)
        declared_hash = _require_hash(value["content_hash"], field="content_hash")
        if declared_hash != expected_hash:
            raise ToolPluginError("ToolPlugin manifest content hash mismatch")

        raw_entry_points = value["entry_points"]
        if not isinstance(raw_entry_points, Mapping) or not 1 <= len(raw_entry_points) <= 64:
            raise ToolPluginError("entry_points must be a non-empty bounded object")
        entry_points: dict[str, str] = {}
        for raw_name, raw_target in raw_entry_points.items():
            name = _require_text(raw_name, field="entry point name", pattern=_NAME)
            target = _require_text(raw_target, field=f"entry_points.{name}", limit=768)
            path, separator, symbol = target.partition(":")
            if separator != ":" or not symbol or _PYTHON_SYMBOL.fullmatch(symbol) is None:
                raise ToolPluginError(f"entry_points.{name} is invalid")
            _plugin_source_path(path, field=f"entry_points.{name} path")
            entry_points[name] = target

        input_schemas = _schema_mapping(value["input_schemas"], field="input_schemas")
        output_schemas = _schema_mapping(value["output_schemas"], field="output_schemas")
        entry_names = frozenset(entry_points)
        if frozenset(input_schemas) != entry_names or frozenset(output_schemas) != entry_names:
            raise ToolPluginError(
                "input_schemas and output_schemas must exactly cover entry_points"
            )

        raw_network = value["network"]
        if not isinstance(raw_network, Mapping):
            raise ToolPluginError("network must be an object")
        _require_exact_keys(raw_network, _NETWORK_KEYS, subject="plugin network")
        network_required = raw_network["required"]
        if not isinstance(network_required, bool):
            raise ToolPluginError("network.required must be boolean")
        network_endpoints = _text_tuple(
            raw_network["endpoints"],
            field="network.endpoints",
            maximum=64,
            pattern=None,
        )

        raw_executables = value["executables"]
        if not isinstance(raw_executables, list) or len(raw_executables) > 32:
            raise ToolPluginError("executables must be a bounded array")
        executables: list[ExecutableRequirement] = []
        for raw_executable in raw_executables:
            if not isinstance(raw_executable, Mapping):
                raise ToolPluginError("executables must contain objects")
            executables.append(ExecutableRequirement.from_mapping(raw_executable))
        if len({item.name for item in executables}) != len(executables):
            raise ToolPluginError("executables contains duplicate names")

        raw_determinism = value["determinism"]
        if not isinstance(raw_determinism, Mapping):
            raise ToolPluginError("determinism must be an object")
        _require_exact_keys(
            raw_determinism,
            _DETERMINISM_KEYS,
            subject="plugin determinism",
        )
        deterministic = raw_determinism["deterministic"]
        if not isinstance(deterministic, bool):
            raise ToolPluginError("determinism.deterministic must be boolean")
        seed_inputs = _text_tuple(
            raw_determinism["seed_inputs"],
            field="determinism.seed_inputs",
            maximum=64,
        )

        raw_provenance = value["provenance"]
        if not isinstance(raw_provenance, Mapping):
            raise ToolPluginError("provenance must be an object")
        _require_exact_keys(raw_provenance, _PROVENANCE_KEYS, subject="plugin provenance")
        provenance = MappingProxyType(
            {
                key: _require_text(raw_provenance[key], field=f"provenance.{key}")
                for key in sorted(_PROVENANCE_KEYS)
            }
        )

        raw_source_hashes = value["source_hashes"]
        if (
            not isinstance(raw_source_hashes, Mapping)
            or not 1 <= len(raw_source_hashes) <= MAX_PLUGIN_SOURCE_FILES
        ):
            raise ToolPluginError("source_hashes must be a non-empty bounded object")
        source_hashes: dict[str, str] = {}
        for raw_path, raw_hash in raw_source_hashes.items():
            path = _plugin_source_path(raw_path, field="source_hashes path")
            source_hashes[path] = _require_hash(raw_hash, field=f"source_hashes[{path}]")
        entry_point_paths = {target.partition(":")[0] for target in entry_points.values()}
        if not entry_point_paths <= frozenset(source_hashes):
            raise ToolPluginError("every entry-point source must have a declared source hash")

        return cls(
            manifest_version=TOOL_PLUGIN_MANIFEST_VERSION,
            plugin_id=_require_text(value["plugin_id"], field="plugin_id", pattern=_ID),
            version=_require_semver(value["version"], field="version"),
            content_hash=declared_hash,
            sdk_version=TOOL_PLUGIN_SDK_VERSION,
            entry_points=MappingProxyType(dict(sorted(entry_points.items()))),
            input_schemas=input_schemas,
            output_schemas=output_schemas,
            capabilities=_text_tuple(
                value["capabilities"],
                field="capabilities",
                minimum=1,
            ),
            permissions=_text_tuple(
                value["permissions"],
                field="permissions",
                maximum=64,
                pattern=None,
            ),
            resources=PluginResources.from_mapping(_mapping(value["resources"], field="resources")),
            filesystem=PluginFilesystem.from_mapping(
                _mapping(value["filesystem"], field="filesystem")
            ),
            network_required=network_required,
            network_endpoints=network_endpoints,
            executables=tuple(executables),
            risks=_text_tuple(value["risks"], field="risks", minimum=1, pattern=None),
            deterministic=deterministic,
            seed_inputs=seed_inputs,
            artifact_types=_text_tuple(
                value["artifact_types"],
                field="artifact_types",
                minimum=1,
            ),
            tests=_text_tuple(value["tests"], field="tests", minimum=1),
            limitations=_text_tuple(
                value["limitations"],
                field="limitations",
                minimum=1,
                pattern=None,
            ),
            provenance=provenance,
            source_hashes=MappingProxyType(dict(sorted(source_hashes.items()))),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "manifest_version": self.manifest_version,
            "plugin_id": self.plugin_id,
            "version": self.version,
            "content_hash": self.content_hash,
            "sdk_version": self.sdk_version,
            "entry_points": dict(self.entry_points),
            "input_schemas": _deep_thaw(self.input_schemas),
            "output_schemas": _deep_thaw(self.output_schemas),
            "capabilities": list(self.capabilities),
            "permissions": list(self.permissions),
            "resources": self.resources.to_mapping(),
            "filesystem": self.filesystem.to_mapping(),
            "network": {
                "required": self.network_required,
                "endpoints": list(self.network_endpoints),
            },
            "executables": [item.to_mapping() for item in self.executables],
            "risks": list(self.risks),
            "determinism": {
                "deterministic": self.deterministic,
                "seed_inputs": list(self.seed_inputs),
            },
            "artifact_types": list(self.artifact_types),
            "tests": list(self.tests),
            "limitations": list(self.limitations),
            "provenance": dict(self.provenance),
            "source_hashes": dict(self.source_hashes),
        }


def _mapping(value: object, *, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ToolPluginError(f"{field} must be an object")
    return value


@dataclass(frozen=True, slots=True)
class ToolPluginCandidate:
    workspace_id: str
    run_id: str
    plugin_hash: str
    manifest: ToolPluginManifest
    state: ToolPluginState
    reason: str
    evidence: Mapping[str, object]
    history: tuple[Mapping[str, str], ...]
    actual_source_hashes: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class ToolPluginEvidenceReport:
    """Authenticated host report for one policy, compile, or test stage."""

    workspace_id: str
    run_id: str
    plugin_hash: str
    plugin_version: str
    stage: str
    producer: str
    source_hashes: Mapping[str, str]
    gate_fingerprint: str
    plan_hash: str
    expected_checks: tuple[str, ...]
    predecessor_id: str | None
    contained: bool
    containment_backend: str | None
    strong_untrusted: bool
    exit_code: int
    timed_out: bool
    checks_run: tuple[str, ...]
    checks_failed: tuple[str, ...]
    diagnostics: tuple[str, ...]
    attestation: str
    passed: bool

    def to_mapping(self, *, include_attestation: bool = True) -> dict[str, object]:
        report: dict[str, object] = {
            "report_version": TOOL_PLUGIN_EVIDENCE_REPORT_VERSION,
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "plugin_hash": self.plugin_hash,
            "plugin_version": self.plugin_version,
            "stage": self.stage,
            "producer": self.producer,
            "source_hashes": dict(self.source_hashes),
            "gate_fingerprint": self.gate_fingerprint,
            "plan_hash": self.plan_hash,
            "expected_checks": list(self.expected_checks),
            "predecessor_id": self.predecessor_id,
            "execution": {
                "contained": self.contained,
                "containment_backend": self.containment_backend,
                "strong_untrusted": self.strong_untrusted,
                "exit_code": self.exit_code,
                "timed_out": self.timed_out,
                "checks_run": list(self.checks_run),
                "checks_failed": list(self.checks_failed),
                "diagnostics": list(self.diagnostics),
            },
        }
        if include_attestation:
            report["attestation"] = self.attestation
        return report


@dataclass(frozen=True, slots=True)
class ToolPluginEvidenceRecord:
    """Content-addressed reference to one authenticated host report."""

    record_id: str
    report_hash: str
    report_size_bytes: int
    report: ToolPluginEvidenceReport

    @property
    def workspace_id(self) -> str:
        return self.report.workspace_id

    @property
    def run_id(self) -> str:
        return self.report.run_id

    @property
    def plugin_hash(self) -> str:
        return self.report.plugin_hash

    @property
    def plugin_version(self) -> str:
        return self.report.plugin_version

    @property
    def stage(self) -> str:
        return self.report.stage

    @property
    def producer(self) -> str:
        return self.report.producer

    @property
    def status(self) -> str:
        return "pass" if self.report.passed else "fail"

    @property
    def passed(self) -> bool:
        return self.report.passed

    @property
    def source_hashes(self) -> Mapping[str, str]:
        return self.report.source_hashes

    def to_mapping(self) -> dict[str, object]:
        return {
            "record_id": self.record_id,
            "status": self.status,
            "report_hash": self.report_hash,
            "report_size_bytes": self.report_size_bytes,
            "report": self.report.to_mapping(),
        }


@dataclass(frozen=True, slots=True)
class _ToolPluginEvidenceGate:
    fingerprint: str
    expected_checks: tuple[str, ...]


def _evidence_gates(
    gate_fingerprints: Mapping[str, str],
    expected_checks: Mapping[str, list[str] | tuple[str, ...]],
) -> Mapping[str, _ToolPluginEvidenceGate]:
    if not isinstance(gate_fingerprints, Mapping) or not isinstance(expected_checks, Mapping):
        raise ToolPluginError("ToolPlugin evidence gate configuration must be objects")
    _require_exact_keys(
        gate_fingerprints,
        _EVIDENCE_KEYS,
        subject="ToolPlugin evidence gate fingerprints",
    )
    _require_exact_keys(
        expected_checks,
        _EVIDENCE_KEYS,
        subject="ToolPlugin evidence expected checks",
    )
    gates: dict[str, _ToolPluginEvidenceGate] = {}
    for stage in _EVIDENCE_STAGES:
        raw_checks = expected_checks[stage]
        if not isinstance(raw_checks, list | tuple):
            raise ToolPluginError(f"expected checks for {stage} must be an array")
        checks = _text_tuple(
            list(raw_checks),
            field=f"expected checks for {stage}",
            minimum=1,
        )
        gates[stage] = _ToolPluginEvidenceGate(
            fingerprint=_require_hash(
                gate_fingerprints[stage],
                field=f"gate fingerprint for {stage}",
            ),
            expected_checks=checks,
        )
    return MappingProxyType(gates)


def _candidate_evidence_checks(
    candidate: ToolPluginCandidate,
    stage: str,
    gate: _ToolPluginEvidenceGate,
) -> tuple[str, ...]:
    checks = list(gate.expected_checks)
    if stage in {"adversarial_tests", "acceptance_tests"}:
        checks.extend(
            f"manifest-test.{hashlib.sha256(test.encode()).hexdigest()}"
            for test in candidate.manifest.tests
        )
    if stage == "acceptance_tests":
        checks.extend(
            f"capability.{hashlib.sha256(capability.encode()).hexdigest()}"
            for capability in candidate.manifest.capabilities
        )
    return tuple(dict.fromkeys(checks))


def _candidate_evidence_plan_hash(
    candidate: ToolPluginCandidate,
    stage: str,
    gate: _ToolPluginEvidenceGate,
    expected_checks: tuple[str, ...],
) -> str:
    return _hash_bytes(
        _canonical_json(
            {
                "plugin_hash": candidate.plugin_hash,
                "plugin_version": candidate.manifest.version,
                "stage": stage,
                "gate_fingerprint": gate.fingerprint,
                "expected_checks": list(expected_checks),
                "manifest_tests": list(candidate.manifest.tests),
                "capabilities": list(candidate.manifest.capabilities),
            }
        )
    )


class ToolPluginEvidenceVerifier:
    """Host-side evidence verifier used only by the trusted registry process.

    HMAC is symmetric, so this object is an API separation from the writer, not a
    sandbox for arbitrary code in the same Python process. Neither the registry nor
    this verifier may be exposed inside generated-plugin containment.
    """

    _DOMAIN = b"lattice-tool-plugin-evidence-v1\0"

    def __init__(
        self,
        key: bytes,
        gate_fingerprints: Mapping[str, str],
        expected_checks: Mapping[str, list[str] | tuple[str, ...]],
    ) -> None:
        if not isinstance(key, bytes) or len(key) < 32:
            raise ToolPluginError("ToolPlugin evidence key must contain at least 32 bytes")
        self.__key = bytes(key)
        self._gates = _evidence_gates(gate_fingerprints, expected_checks)

    def _attestation_matches(
        self,
        body: Mapping[str, object],
        attestation: str,
    ) -> bool:
        expected = (
            "hmac-sha256:"
            + hmac.new(
                self.__key,
                self._DOMAIN + _canonical_json(body),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(attestation, expected)

    def _verify(self, report_bytes: bytes) -> ToolPluginEvidenceReport:
        if (
            not isinstance(report_bytes, bytes)
            or not 1 <= len(report_bytes) <= MAX_PLUGIN_EVIDENCE_REPORT_BYTES
        ):
            raise ToolPluginError("ToolPlugin evidence report bytes are invalid")
        raw = _strict_json(report_bytes)
        if not isinstance(raw, Mapping):
            raise ToolPluginError("ToolPlugin evidence report must be an object")
        if report_bytes != _canonical_json(raw) + b"\n":
            raise ToolPluginError("ToolPlugin evidence report must be canonical JSON")
        _require_exact_keys(raw, _EVIDENCE_REPORT_KEYS, subject="ToolPlugin evidence report")
        attestation = _require_text(
            raw["attestation"],
            field="ToolPlugin evidence attestation",
            pattern=_HMAC_SHA256,
            limit=128,
        )
        body = {key: raw[key] for key in raw if key != "attestation"}
        if not self._attestation_matches(body, attestation):
            raise ToolPluginError("ToolPlugin evidence attestation is invalid")
        if raw["report_version"] != TOOL_PLUGIN_EVIDENCE_REPORT_VERSION:
            raise ToolPluginError("ToolPlugin evidence report version is unsupported")

        workspace_id = _require_text(
            raw["workspace_id"],
            field="ToolPlugin evidence workspace_id",
            pattern=_ID,
        )
        run_id = _require_text(
            raw["run_id"],
            field="ToolPlugin evidence run_id",
            pattern=_ID,
        )
        plugin_hash = _require_hash(
            raw["plugin_hash"],
            field="ToolPlugin evidence plugin_hash",
        )
        plugin_version = _require_semver(
            raw["plugin_version"],
            field="ToolPlugin evidence plugin_version",
        )
        stage = _require_text(
            raw["stage"],
            field="ToolPlugin evidence stage",
            pattern=_NAME,
        )
        gate = self._gates.get(stage)
        expected_producer = _EVIDENCE_PRODUCERS.get(stage)
        if gate is None or expected_producer is None:
            raise ToolPluginError("ToolPlugin evidence stage is unsupported")
        producer = _require_text(
            raw["producer"],
            field="ToolPlugin evidence producer",
            pattern=_NAME,
        )
        if producer != expected_producer:
            raise ToolPluginError(f"ToolPlugin evidence must come from {expected_producer}")
        gate_fingerprint = _require_hash(
            raw["gate_fingerprint"],
            field="ToolPlugin evidence gate_fingerprint",
        )
        plan_hash = _require_hash(
            raw["plan_hash"],
            field="ToolPlugin evidence plan_hash",
        )
        expected_checks = _text_tuple(
            raw["expected_checks"],
            field="ToolPlugin evidence expected_checks",
            minimum=1,
            maximum=MAX_PLUGIN_EVIDENCE_CHECKS,
        )
        predecessor = raw["predecessor_id"]
        if stage == "source_policy":
            if predecessor is not None:
                raise ToolPluginError("source-policy evidence cannot reference a predecessor")
        else:
            predecessor = _require_text(
                predecessor,
                field="ToolPlugin evidence predecessor_id",
                pattern=_EVIDENCE_ID,
            )
        source_hashes = _source_hash_mapping(
            raw["source_hashes"],
            field="ToolPlugin evidence source_hashes",
        )

        execution = raw["execution"]
        if not isinstance(execution, Mapping):
            raise ToolPluginError("ToolPlugin evidence execution must be an object")
        _require_exact_keys(
            execution,
            _EVIDENCE_EXECUTION_KEYS,
            subject="ToolPlugin evidence execution",
        )
        contained = execution["contained"]
        strong_untrusted = execution["strong_untrusted"]
        timed_out = execution["timed_out"]
        if (
            not isinstance(contained, bool)
            or not isinstance(strong_untrusted, bool)
            or not isinstance(timed_out, bool)
        ):
            raise ToolPluginError("ToolPlugin evidence execution flags must be boolean")
        backend = execution["containment_backend"]
        if stage == "source_policy":
            if contained or strong_untrusted or timed_out or backend is not None:
                raise ToolPluginError("source-policy evidence must be a host-static report")
        elif contained:
            backend = _require_text(
                backend,
                field="ToolPlugin evidence containment_backend",
                pattern=_NAME,
                limit=128,
            )
        elif backend is not None or strong_untrusted:
            raise ToolPluginError("uncontained ToolPlugin evidence cannot claim a strong backend")

        exit_code = execution["exit_code"]
        if (
            isinstance(exit_code, bool)
            or not isinstance(exit_code, int)
            or not -255 <= exit_code <= 255
        ):
            raise ToolPluginError("ToolPlugin evidence exit_code is invalid")
        checks_run = _text_tuple(
            execution["checks_run"],
            field="ToolPlugin evidence checks_run",
            maximum=MAX_PLUGIN_EVIDENCE_CHECKS,
        )
        checks_failed = _text_tuple(
            execution["checks_failed"],
            field="ToolPlugin evidence checks_failed",
            maximum=MAX_PLUGIN_EVIDENCE_CHECKS,
        )
        if not set(checks_failed) <= set(checks_run):
            raise ToolPluginError("ToolPlugin failed checks were not reported as run")
        diagnostics = _text_tuple(
            execution["diagnostics"],
            field="ToolPlugin evidence diagnostics",
            maximum=MAX_PLUGIN_EVIDENCE_DIAGNOSTICS,
            pattern=None,
        )
        passed = (
            exit_code == 0
            and not timed_out
            and checks_run == expected_checks
            and not checks_failed
            and (stage == "source_policy" or (contained and strong_untrusted))
        )
        if not passed and not diagnostics:
            raise ToolPluginError("failing ToolPlugin evidence requires a diagnostic")
        return ToolPluginEvidenceReport(
            workspace_id=workspace_id,
            run_id=run_id,
            plugin_hash=plugin_hash,
            plugin_version=plugin_version,
            stage=stage,
            producer=producer,
            source_hashes=source_hashes,
            gate_fingerprint=gate_fingerprint,
            plan_hash=plan_hash,
            expected_checks=expected_checks,
            predecessor_id=predecessor,
            contained=contained,
            containment_backend=backend,
            strong_untrusted=strong_untrusted,
            exit_code=exit_code,
            timed_out=timed_out,
            checks_run=checks_run,
            checks_failed=checks_failed,
            diagnostics=diagnostics,
            attestation=attestation,
            passed=passed,
        )

    def validate_current_gate(self, report: ToolPluginEvidenceReport) -> None:
        """Require a report to match the host's current stage contract."""

        gate = self._gates.get(report.stage)
        if (
            gate is None
            or report.gate_fingerprint != gate.fingerprint
            or report.expected_checks[: len(gate.expected_checks)] != gate.expected_checks
        ):
            raise ToolPluginError(
                f"ToolPlugin evidence uses a stale or unexpected {report.stage} gate"
            )

    def validate_candidate(
        self,
        report: ToolPluginEvidenceReport,
        candidate: ToolPluginCandidate,
    ) -> None:
        """Require current candidate-specific checks and manifest bindings."""

        self.validate_current_gate(report)
        gate = self._gates[report.stage]
        expected_checks = _candidate_evidence_checks(candidate, report.stage, gate)
        expected_plan_hash = _candidate_evidence_plan_hash(
            candidate,
            report.stage,
            gate,
            expected_checks,
        )
        if report.plugin_hash != candidate.plugin_hash:
            raise ToolPluginError("ToolPlugin evidence is for another plugin hash")
        if report.plugin_version != candidate.manifest.version:
            raise ToolPluginError("ToolPlugin evidence is for another plugin version")
        if dict(report.source_hashes) != dict(candidate.actual_source_hashes):
            raise ToolPluginError("ToolPlugin evidence is for another source snapshot")
        if report.expected_checks != expected_checks or report.plan_hash != expected_plan_hash:
            raise ToolPluginError(
                f"ToolPlugin evidence uses an unexpected candidate plan for {report.stage}"
            )


class ToolPluginEvidenceAuthority:
    """Host-only signing capability for trusted policy and containment adapters.

    The authority and writers created from it must remain outside generated-plugin
    containment. Its key must come from host secret storage outside the evidence
    ledger. Registries receive only the verification API.
    """

    def __init__(
        self,
        key: bytes,
        gate_fingerprints: Mapping[str, str],
        expected_checks: Mapping[str, list[str] | tuple[str, ...]],
    ) -> None:
        if not isinstance(key, bytes) or len(key) < 32:
            raise ToolPluginError("ToolPlugin evidence key must contain at least 32 bytes")
        self.__key = bytes(key)
        self._gates = _evidence_gates(gate_fingerprints, expected_checks)
        ToolPluginEvidenceVerifier(self.__key, gate_fingerprints, expected_checks)

    def verifier(self) -> ToolPluginEvidenceVerifier:
        return ToolPluginEvidenceVerifier(
            self.__key,
            {stage: gate.fingerprint for stage, gate in self._gates.items()},
            {stage: gate.expected_checks for stage, gate in self._gates.items()},
        )

    def writer(
        self,
        root: str | Path,
        workspace_id: str,
        run_id: str,
    ) -> ToolPluginEvidenceWriter:
        return ToolPluginEvidenceWriter(
            root,
            workspace_id,
            run_id,
            authority=self,
        )

    def _sign(self, body: Mapping[str, object]) -> str:
        digest = hmac.new(
            self.__key,
            ToolPluginEvidenceVerifier._DOMAIN + _canonical_json(body),
            hashlib.sha256,
        ).hexdigest()
        return f"hmac-sha256:{digest}"


class _ToolPluginEvidenceStore:
    def __init__(self, root: str | Path, workspace_id: str, run_id: str) -> None:
        self.root = Path(root)
        if not self.root.is_absolute():
            raise ToolPluginError("ToolPlugin evidence ledger root must be absolute")
        self.workspace_id = _require_text(workspace_id, field="workspace_id", pattern=_ID)
        self.run_id = _require_text(run_id, field="run_id", pattern=_ID)
        self.scope_root = self.root / self.workspace_id / self.run_id
        self.reports_root = self.scope_root / "reports"
        for directory in (
            self.root,
            self.root / self.workspace_id,
            self.scope_root,
            self.reports_root,
        ):
            self._ensure_directory(directory)

    @staticmethod
    def _ensure_directory(path: Path) -> None:
        try:
            path.mkdir(mode=0o700, exist_ok=True)
            info = path.lstat()
        except OSError as exc:
            raise ToolPluginError("ToolPlugin evidence ledger is unavailable") from exc
        if not stat.S_ISDIR(info.st_mode) or path.is_symlink():
            raise ToolPluginError("ToolPlugin evidence ledger must not use symlinks")
        if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
            raise ToolPluginError("ToolPlugin evidence ledger has another owner")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise ToolPluginError("ToolPlugin evidence ledger must be owner-private")
        _ToolPluginEvidenceStore._fsync_directory(path)
        _ToolPluginEvidenceStore._fsync_directory(path.parent)

    @staticmethod
    def _read_regular(path: Path, *, label: str) -> bytes:
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = -1
        try:
            descriptor = os.open(path, flags)
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or not 0 <= info.st_size <= MAX_PLUGIN_EVIDENCE_REPORT_BYTES
                or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise ToolPluginError(f"{label} is not an owner-private bounded file")
            with os.fdopen(descriptor, "rb") as stream:
                descriptor = -1
                content = stream.read(MAX_PLUGIN_EVIDENCE_REPORT_BYTES + 1)
        except FileNotFoundError as exc:
            raise ToolPluginError(f"{label} is not registered in this evidence ledger") from exc
        except ToolPluginError:
            if descriptor >= 0:
                os.close(descriptor)
            raise
        except OSError as exc:
            if descriptor >= 0:
                os.close(descriptor)
            raise ToolPluginError(f"{label} is unavailable") from exc
        if len(content) > MAX_PLUGIN_EVIDENCE_REPORT_BYTES:
            raise ToolPluginError(f"{label} exceeds its byte limit")
        return content

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        descriptor = -1
        try:
            descriptor = os.open(path, flags)
            os.fsync(descriptor)
        except OSError as exc:
            raise ToolPluginError("ToolPlugin evidence directory could not be synced") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    @classmethod
    def _write_immutable(cls, path: Path, content: bytes) -> None:
        if path.stem != _hash_bytes(content).removeprefix("sha256:"):
            raise ToolPluginError("ToolPlugin evidence path/content binding is invalid")
        try:
            path.lstat()
        except FileNotFoundError:
            existing: bytes | None = None
        except OSError as exc:
            raise ToolPluginError("ToolPlugin evidence ledger is unavailable") from exc
        else:
            existing = cls._read_regular(path, label="ToolPlugin evidence report")
            if existing == content:
                cls._fsync_directory(path.parent)
                return

        descriptor = -1
        temporary_name: str | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".evidence-",
                suffix=".tmp",
                dir=path.parent,
            )
            os.fchmod(descriptor, 0o400)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = -1
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
            temporary_name = None
            cls._fsync_directory(path.parent)
        except ToolPluginError:
            raise
        except OSError as exc:
            raise ToolPluginError("ToolPlugin evidence could not be persisted") from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    _warn_cleanup_failure(_EVIDENCE_TEMP_CLEANUP_WARNING)
            if temporary_name is not None:
                try:
                    os.unlink(temporary_name)
                except FileNotFoundError:
                    pass
                except OSError:
                    _warn_cleanup_failure(_EVIDENCE_TEMP_CLEANUP_WARNING)

    def report_path(self, record_id: str) -> Path:
        record_id = _require_text(
            record_id,
            field="evidence record_id",
            pattern=_EVIDENCE_ID,
        )
        return self.reports_root / f"{record_id.removeprefix('evidence-')}.json"


class ToolPluginEvidenceWriter:
    """Host-only writer used by trusted policy and containment adapters."""

    def __init__(
        self,
        root: str | Path,
        workspace_id: str,
        run_id: str,
        *,
        authority: ToolPluginEvidenceAuthority,
    ) -> None:
        if not isinstance(authority, ToolPluginEvidenceAuthority):
            raise ToolPluginError("ToolPlugin evidence writer requires a host authority")
        self._authority = authority
        self._store = _ToolPluginEvidenceStore(root, workspace_id, run_id)
        self.workspace_id = self._store.workspace_id
        self.run_id = self._store.run_id

    def expected_checks(
        self,
        candidate: ToolPluginCandidate,
        stage: str,
    ) -> tuple[str, ...]:
        """Return the exact current check plan a trusted adapter must execute."""

        gate = self._authority._gates.get(stage)
        if gate is None:
            raise ToolPluginError("ToolPlugin evidence stage is unsupported")
        return _candidate_evidence_checks(candidate, stage, gate)

    def _record(
        self,
        candidate: ToolPluginCandidate,
        stage: str,
        *,
        contained: bool,
        containment_backend: str | None,
        strong_untrusted: bool,
        exit_code: int,
        timed_out: bool,
        checks_run: list[str] | tuple[str, ...],
        checks_failed: list[str] | tuple[str, ...],
        diagnostics: list[str] | tuple[str, ...],
        predecessor_id: str | None,
    ) -> ToolPluginEvidenceRecord:
        if not isinstance(candidate, ToolPluginCandidate):
            raise ToolPluginError("ToolPlugin evidence must bind a registry candidate")
        if candidate.workspace_id != self.workspace_id or candidate.run_id != self.run_id:
            raise ToolPluginError("ToolPlugin candidate is for another evidence scope")
        if (
            candidate.state is not ToolPluginState.PROPOSED
            or candidate.plugin_hash != candidate.manifest.content_hash
            or ToolPluginManifest.compute_content_hash(candidate.manifest.to_mapping())
            != candidate.plugin_hash
            or dict(candidate.actual_source_hashes) != dict(candidate.manifest.source_hashes)
        ):
            raise ToolPluginError(
                "ToolPlugin evidence requires an intact proposed candidate snapshot"
            )
        gate = self._authority._gates.get(stage)
        producer = _EVIDENCE_PRODUCERS.get(stage)
        if gate is None or producer is None:
            raise ToolPluginError("ToolPlugin evidence stage is unsupported")
        verifier = self._authority.verifier()
        if stage == "source_policy":
            if predecessor_id is not None:
                raise ToolPluginError("source policy cannot have an evidence predecessor")
        else:
            predecessor = ToolPluginEvidenceLedger(
                self._store.root,
                self.workspace_id,
                self.run_id,
                verifier=verifier,
            ).resolve(
                _require_text(
                    predecessor_id,
                    field="predecessor evidence record_id",
                    pattern=_EVIDENCE_ID,
                ),
                candidate=candidate,
            )
            expected_predecessor = _EVIDENCE_STAGES[_EVIDENCE_STAGES.index(stage) - 1]
            if predecessor.stage != expected_predecessor or not predecessor.passed:
                raise ToolPluginError(
                    f"{stage} evidence requires passing {expected_predecessor} evidence"
                )
        expected_checks = self.expected_checks(candidate, stage)
        plan_hash = _candidate_evidence_plan_hash(
            candidate,
            stage,
            gate,
            expected_checks,
        )
        body: dict[str, object] = {
            "report_version": TOOL_PLUGIN_EVIDENCE_REPORT_VERSION,
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "plugin_hash": candidate.plugin_hash,
            "plugin_version": candidate.manifest.version,
            "stage": stage,
            "producer": producer,
            "source_hashes": dict(candidate.actual_source_hashes),
            "gate_fingerprint": gate.fingerprint,
            "plan_hash": plan_hash,
            "expected_checks": list(expected_checks),
            "predecessor_id": predecessor_id,
            "execution": {
                "contained": contained,
                "containment_backend": containment_backend,
                "strong_untrusted": strong_untrusted,
                "exit_code": exit_code,
                "timed_out": timed_out,
                "checks_run": list(checks_run),
                "checks_failed": list(checks_failed),
                "diagnostics": list(diagnostics),
            },
        }
        signed = {**body, "attestation": self._authority._sign(body)}
        report_bytes = _canonical_json(signed) + b"\n"
        report = verifier._verify(report_bytes)
        verifier.validate_candidate(report, candidate)
        if (
            report.workspace_id != self.workspace_id
            or report.run_id != self.run_id
            or report.plugin_hash != candidate.plugin_hash
        ):
            raise ToolPluginError("ToolPlugin evidence scope binding is invalid")
        report_hash = _hash_bytes(report_bytes)
        record_id = f"evidence-{report_hash.removeprefix('sha256:')}"
        self._store._write_immutable(
            self._store.report_path(record_id),
            report_bytes,
        )
        return ToolPluginEvidenceRecord(
            record_id=record_id,
            report_hash=report_hash,
            report_size_bytes=len(report_bytes),
            report=report,
        )

    def record_source_policy(
        self,
        candidate: ToolPluginCandidate,
        *,
        exit_code: int,
        checks_run: list[str] | tuple[str, ...],
        checks_failed: list[str] | tuple[str, ...] = (),
        diagnostics: list[str] | tuple[str, ...] = (),
    ) -> ToolPluginEvidenceRecord:
        """Record a host-static source-policy result."""

        return self._record(
            candidate,
            "source_policy",
            contained=False,
            containment_backend=None,
            strong_untrusted=False,
            exit_code=exit_code,
            timed_out=False,
            checks_run=checks_run,
            checks_failed=checks_failed,
            diagnostics=diagnostics,
            predecessor_id=None,
        )

    def record_contained_run(
        self,
        candidate: ToolPluginCandidate,
        stage: str,
        *,
        predecessor_id: str,
        containment_backend: str,
        strong_untrusted: bool,
        exit_code: int,
        timed_out: bool,
        checks_run: list[str] | tuple[str, ...],
        checks_failed: list[str] | tuple[str, ...] = (),
        diagnostics: list[str] | tuple[str, ...] = (),
    ) -> ToolPluginEvidenceRecord:
        """Record observations from a trusted contained compile or test adapter."""

        if stage == "source_policy":
            raise ToolPluginError("source policy must use record_source_policy")
        return self._record(
            candidate,
            stage,
            contained=True,
            containment_backend=containment_backend,
            strong_untrusted=strong_untrusted,
            exit_code=exit_code,
            timed_out=timed_out,
            checks_run=checks_run,
            checks_failed=checks_failed,
            diagnostics=diagnostics,
            predecessor_id=predecessor_id,
        )

    def record_containment_failure(
        self,
        candidate: ToolPluginCandidate,
        stage: str,
        *,
        predecessor_id: str,
        diagnostics: list[str] | tuple[str, ...],
    ) -> ToolPluginEvidenceRecord:
        """Record that a compile/test stage could not obtain containment."""

        if stage == "source_policy":
            raise ToolPluginError("source policy does not use execution containment")
        return self._record(
            candidate,
            stage,
            contained=False,
            containment_backend=None,
            strong_untrusted=False,
            exit_code=1,
            timed_out=False,
            checks_run=(),
            checks_failed=(),
            diagnostics=diagnostics,
            predecessor_id=predecessor_id,
        )


class ToolPluginEvidenceLedger:
    """Read-only resolver for authenticated content-addressed evidence reports."""

    def __init__(
        self,
        root: str | Path,
        workspace_id: str,
        run_id: str,
        *,
        verifier: ToolPluginEvidenceVerifier | None = None,
    ) -> None:
        if verifier is not None and not isinstance(verifier, ToolPluginEvidenceVerifier):
            raise ToolPluginError("ToolPlugin evidence verifier is invalid")
        self._verifier = verifier
        self._store = _ToolPluginEvidenceStore(root, workspace_id, run_id)
        self.root = self._store.root
        self.workspace_id = self._store.workspace_id
        self.run_id = self._store.run_id

    def _read_verified(
        self,
        record_id: str,
    ) -> tuple[ToolPluginEvidenceReport, bytes]:
        if self._verifier is None:
            raise ToolPluginError("ToolPlugin evidence verifier is not configured")
        report_bytes = self._store._read_regular(
            self._store.report_path(record_id),
            label="ToolPlugin evidence report",
        )
        expected_hash = f"sha256:{record_id.removeprefix('evidence-')}"
        if _hash_bytes(report_bytes) != expected_hash:
            raise ToolPluginError("ToolPlugin evidence report hash binding failed")
        report = self._verifier._verify(report_bytes)
        if report.workspace_id != self.workspace_id or report.run_id != self.run_id:
            raise ToolPluginError("ToolPlugin evidence report scope binding is invalid")
        return report, report_bytes

    def read_report(self, record_id: str) -> ToolPluginEvidenceReport:
        """Read, authenticate, and return the full immutable stage report."""

        report, _ = self._read_verified(record_id)
        return report

    def resolve(
        self,
        record_id: str,
        *,
        candidate: ToolPluginCandidate,
    ) -> ToolPluginEvidenceRecord:
        """Resolve one ID against the current candidate-specific gate plan."""

        report, report_bytes = self._read_verified(record_id)
        if self._verifier is None:  # pragma: no cover - guarded by _read_verified
            raise ToolPluginError("ToolPlugin evidence verifier is not configured")
        self._verifier.validate_candidate(report, candidate)
        return ToolPluginEvidenceRecord(
            record_id=record_id,
            report_hash=f"sha256:{record_id.removeprefix('evidence-')}",
            report_size_bytes=len(report_bytes),
            report=report,
        )


class ToolPluginRegistry:
    """Persistent ToolPlugin lifecycle registry scoped to one workspace and run."""

    def __init__(
        self,
        root: str | Path,
        workspace_id: str,
        run_id: str,
        *,
        approved_executables: Mapping[str, str] | None = None,
        evidence_verifier: ToolPluginEvidenceVerifier | None = None,
    ) -> None:
        self.root = Path(root)
        if not self.root.is_absolute():
            raise ToolPluginError("ToolPlugin registry root must be absolute")
        self.workspace_id = _require_text(workspace_id, field="workspace_id", pattern=_ID)
        self.run_id = _require_text(run_id, field="run_id", pattern=_ID)
        approved: dict[str, str] = {}
        for raw_name, raw_hash in (approved_executables or {}).items():
            name = _require_text(raw_name, field="approved executable name", pattern=_NAME)
            approved[name] = _require_hash(raw_hash, field=f"approved executable {name}")
        self._approved_executables = MappingProxyType(approved)
        self._scope_root = self.root / "candidates" / self.workspace_id / self.run_id
        self._ensure_directory(self.root)
        self._ensure_directory(self.root / "candidates")
        self._ensure_directory(self.root / "candidates" / self.workspace_id)
        self._ensure_directory(self._scope_root)
        self._evidence_ledger = ToolPluginEvidenceLedger(
            self.root / "evidence",
            self.workspace_id,
            self.run_id,
            verifier=evidence_verifier,
        )

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        descriptor = -1
        try:
            descriptor = os.open(path, flags)
            os.fsync(descriptor)
        except OSError as exc:
            raise ToolPluginError(
                "ToolPlugin registry directory could not be synced"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    @classmethod
    def _ensure_directory(cls, path: Path) -> None:
        created = False
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path.parent == path:
                raise ToolPluginError("ToolPlugin registry storage is unavailable")
            cls._ensure_directory(path.parent)
            try:
                path.mkdir(mode=0o700)
                created = True
            except FileExistsError:
                # Another writer may have created the same scoped directory.
                pass
            except OSError as exc:
                raise ToolPluginError(
                    "ToolPlugin registry storage is unavailable"
                ) from exc
            try:
                info = path.lstat()
            except OSError as exc:
                raise ToolPluginError(
                    "ToolPlugin registry storage is unavailable"
                ) from exc
        except OSError as exc:
            raise ToolPluginError("ToolPlugin registry storage is unavailable") from exc
        if not stat.S_ISDIR(info.st_mode) or path.is_symlink():
            raise ToolPluginError("ToolPlugin registry storage must not use symlinks")
        if created:
            # Persist both the new directory metadata and its parent entry.
            cls._fsync_directory(path)
            cls._fsync_directory(path.parent)

    @classmethod
    def _cleanup_temporary(cls, temporary_name: str | None, parent: Path) -> None:
        if temporary_name is None:
            return
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            return
        except OSError:
            _warn_cleanup_failure(_REGISTRY_TEMP_CLEANUP_WARNING)
            return
        try:
            cls._fsync_directory(parent)
        except ToolPluginError:
            _warn_cleanup_failure(_REGISTRY_TEMP_CLEANUP_WARNING)

    @staticmethod
    def _matching_immutable_source(
        target: Path,
        payload: bytes,
        *,
        source_path: str,
    ) -> bool:
        try:
            info = target.lstat()
            existing = target.read_bytes()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise ToolPluginError(
                f"candidate source could not be read: {source_path}"
            ) from exc
        if (
            not stat.S_ISREG(info.st_mode)
            or target.is_symlink()
            or existing != payload
        ):
            raise ToolPluginError(f"immutable candidate source conflicts: {source_path}")
        return True

    @classmethod
    def _persist_immutable_source(
        cls,
        target: Path,
        payload: bytes,
        *,
        source_path: str,
    ) -> None:
        if cls._matching_immutable_source(
            target,
            payload,
            source_path=source_path,
        ):
            # A prior process may have completed the atomic create but failed
            # before syncing its directory. Retrying finishes that boundary.
            cls._fsync_directory(target.parent)
            return

        descriptor = -1
        temporary_name: str | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".source-",
                suffix=".tmp",
                dir=target.parent,
            )
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = -1
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # A hard link provides an atomic no-replace create. This keeps
                # immutable content intact if concurrent writers race.
                os.link(temporary_name, target)
            except FileExistsError:
                cls._matching_immutable_source(
                    target,
                    payload,
                    source_path=source_path,
                )
            cls._fsync_directory(target.parent)
        except ToolPluginError:
            raise
        except OSError as exc:
            raise ToolPluginError(
                f"candidate source could not be persisted: {source_path}"
            ) from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    _warn_cleanup_failure(_REGISTRY_TEMP_CLEANUP_WARNING)
            cls._cleanup_temporary(temporary_name, target.parent)

    @classmethod
    def _replace_record(cls, record_path: Path, encoded: bytes) -> None:
        descriptor = -1
        temporary_name: str | None = None
        try:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=".record-",
                suffix=".tmp",
                dir=record_path.parent,
            )
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = -1
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, record_path)
            temporary_name = None
            cls._fsync_directory(record_path.parent)
        except ToolPluginError:
            raise
        except OSError as exc:
            raise ToolPluginError("ToolPlugin candidate could not be persisted") from exc
        finally:
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    _warn_cleanup_failure(_REGISTRY_TEMP_CLEANUP_WARNING)
            cls._cleanup_temporary(temporary_name, record_path.parent)

    def _candidate_directory(self, plugin_hash: str) -> Path:
        digest = _require_hash(plugin_hash, field="plugin_hash").removeprefix("sha256:")
        return self._scope_root / digest

    def _record_path(self, plugin_hash: str) -> Path:
        return self._candidate_directory(plugin_hash) / "record.json"

    @staticmethod
    def _source_bytes(value: bytes | str, *, path: str) -> bytes:
        if isinstance(value, bytes):
            payload = value
        elif isinstance(value, str):
            try:
                payload = value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ToolPluginError(f"plugin source is not UTF-8: {path}") from exc
        else:
            raise ToolPluginError(f"plugin source must be bytes or text: {path}")
        if len(payload) > MAX_PLUGIN_SOURCE_BYTES:
            raise ToolPluginError(f"plugin source exceeds the byte limit: {path}")
        try:
            decoded = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ToolPluginError(f"plugin source is not UTF-8: {path}") from exc
        if "\x00" in decoded:
            raise ToolPluginError(f"plugin source contains a NUL byte: {path}")
        return payload

    def _normalize_sources(
        self, sources: Mapping[str, bytes | str]
    ) -> tuple[dict[str, bytes], dict[str, str]]:
        if not 1 <= len(sources) <= MAX_PLUGIN_SOURCE_FILES:
            raise ToolPluginError("plugin sources must be a non-empty bounded map")
        normalized: dict[str, bytes] = {}
        hashes: dict[str, str] = {}
        for raw_path, raw_content in sources.items():
            path = _plugin_source_path(raw_path, field="plugin source path")
            payload = self._source_bytes(raw_content, path=path)
            normalized[path] = payload
            hashes[path] = _hash_bytes(payload)
        return normalized, hashes

    def _policy_failures(self, manifest: ToolPluginManifest) -> tuple[str, ...]:
        failures: list[str] = []
        forbidden_permissions = sorted(set(manifest.permissions) - _ALLOWED_PERMISSIONS)
        if forbidden_permissions:
            failures.append(f"forbidden permissions: {forbidden_permissions}")
        if manifest.network_required or manifest.network_endpoints:
            failures.append("network access is forbidden for generated ToolPlugins")
        if not manifest.deterministic:
            failures.append("ToolPlugin must declare deterministic behavior")
        for requirement in manifest.executables:
            if self._approved_executables.get(requirement.name) != requirement.sha256:
                failures.append(
                    f"executable is not host-approved at its declared hash: {requirement.name}"
                )
        for path in manifest.filesystem.read:
            root = PurePosixPath(path.removesuffix("/**")).parts[0]
            if root not in _READ_ROOTS:
                failures.append(f"filesystem read scope is forbidden: {path}")
        for path in manifest.filesystem.write:
            root = PurePosixPath(path.removesuffix("/**")).parts[0]
            if root not in _WRITE_ROOTS:
                failures.append(f"filesystem write scope is forbidden: {path}")
        if manifest.provenance["origin"] != "generated_project_local":
            failures.append("plugin provenance must declare generated_project_local origin")
        forbidden_claims = ("trusted", "certified", "policy-approved", "self-approved")
        provenance_text = " ".join(manifest.provenance.values()).casefold()
        if any(claim in provenance_text for claim in forbidden_claims):
            failures.append("plugin provenance may not self-certify trust")
        return tuple(failures)

    @staticmethod
    def _record_body(
        *,
        workspace_id: str,
        run_id: str,
        manifest: ToolPluginManifest,
        state: ToolPluginState,
        reason: str,
        evidence: Mapping[str, object],
        history: tuple[Mapping[str, str], ...],
        actual_source_hashes: Mapping[str, str],
    ) -> dict[str, object]:
        return {
            "record_version": TOOL_PLUGIN_RECORD_VERSION,
            "workspace_id": workspace_id,
            "run_id": run_id,
            "plugin_hash": manifest.content_hash,
            "manifest": manifest.to_mapping(),
            "state": state.value,
            "reason": reason,
            "evidence": _deep_thaw(evidence),
            "history": [_deep_thaw(item) for item in history],
            "actual_source_hashes": dict(actual_source_hashes),
        }

    def _persist(
        self,
        *,
        manifest: ToolPluginManifest,
        state: ToolPluginState,
        reason: str,
        evidence: Mapping[str, object],
        history: tuple[Mapping[str, str], ...],
        actual_source_hashes: Mapping[str, str],
        sources: Mapping[str, bytes] | None = None,
    ) -> ToolPluginCandidate:
        candidate_directory = self._candidate_directory(manifest.content_hash)
        self._ensure_directory(candidate_directory)
        if sources is not None:
            source_root = candidate_directory / "sources"
            self._ensure_directory(source_root)
            for source_path, payload in sorted(sources.items()):
                relative = PurePosixPath(source_path).relative_to("source")
                target = source_root.joinpath(*relative.parts)
                self._ensure_directory(target.parent)
                self._persist_immutable_source(
                    target,
                    payload,
                    source_path=source_path,
                )
        body = self._record_body(
            workspace_id=self.workspace_id,
            run_id=self.run_id,
            manifest=manifest,
            state=state,
            reason=reason,
            evidence=evidence,
            history=history,
            actual_source_hashes=actual_source_hashes,
        )
        record = {**body, "record_hash": _hash_bytes(_canonical_json(body))}
        encoded = _canonical_json(record) + b"\n"
        record_path = self._record_path(manifest.content_hash)
        self._replace_record(record_path, encoded)
        return self._read(manifest.content_hash)

    def _read(self, plugin_hash: str) -> ToolPluginCandidate:
        record_path = self._record_path(plugin_hash)
        try:
            info = record_path.lstat()
            encoded = record_path.read_bytes()
        except (FileNotFoundError, OSError) as exc:
            raise ToolPluginError("ToolPlugin candidate is not registered in this scope") from exc
        if not stat.S_ISREG(info.st_mode) or record_path.is_symlink():
            raise ToolPluginError("ToolPlugin candidate record is not a regular file")
        raw = _strict_json(encoded)
        if not isinstance(raw, Mapping):
            raise ToolPluginError("ToolPlugin candidate record must be an object")
        _require_exact_keys(raw, _RECORD_KEYS, subject="ToolPlugin record")
        body = {key: raw[key] for key in raw if key != "record_hash"}
        if _require_hash(raw["record_hash"], field="record_hash") != _hash_bytes(
            _canonical_json(body)
        ):
            raise ToolPluginError("ToolPlugin candidate record hash mismatch")
        if (
            raw["record_version"] != TOOL_PLUGIN_RECORD_VERSION
            or raw["workspace_id"] != self.workspace_id
            or raw["run_id"] != self.run_id
            or raw["plugin_hash"] != plugin_hash
        ):
            raise ToolPluginError("ToolPlugin candidate scope binding is invalid")
        manifest = ToolPluginManifest.from_mapping(
            _mapping(raw["manifest"], field="record manifest")
        )
        if manifest.content_hash != plugin_hash:
            raise ToolPluginError("ToolPlugin record manifest hash binding is invalid")
        try:
            state = ToolPluginState(raw["state"])
        except (ValueError, TypeError) as exc:
            raise ToolPluginError("ToolPlugin record state is invalid") from exc
        reason = raw["reason"]
        if not isinstance(reason, str) or len(reason) > 4096:
            raise ToolPluginError("ToolPlugin record reason is invalid")
        raw_evidence = raw["evidence"]
        if not isinstance(raw_evidence, Mapping):
            raise ToolPluginError("ToolPlugin record evidence is invalid")
        raw_history = raw["history"]
        if not isinstance(raw_history, list) or not raw_history:
            raise ToolPluginError("ToolPlugin record history is invalid")
        history: list[Mapping[str, str]] = []
        for item in raw_history:
            if not isinstance(item, Mapping) or frozenset(item) != {"state", "reason"}:
                raise ToolPluginError("ToolPlugin record history item is invalid")
            try:
                ToolPluginState(item["state"])
            except (ValueError, TypeError) as exc:
                raise ToolPluginError("ToolPlugin history state is invalid") from exc
            if not isinstance(item["reason"], str):
                raise ToolPluginError("ToolPlugin history reason is invalid")
            history.append(MappingProxyType({"state": item["state"], "reason": item["reason"]}))
        raw_actual_hashes = raw["actual_source_hashes"]
        if not isinstance(raw_actual_hashes, Mapping):
            raise ToolPluginError("actual_source_hashes must be an object")
        actual_hashes = MappingProxyType(
            {
                _plugin_source_path(path, field="actual source path"): _require_hash(
                    digest, field="actual source hash"
                )
                for path, digest in raw_actual_hashes.items()
            }
        )
        if history[-1]["state"] != state.value or history[-1]["reason"] != reason:
            raise ToolPluginError("ToolPlugin record history does not match current state")
        return ToolPluginCandidate(
            workspace_id=self.workspace_id,
            run_id=self.run_id,
            plugin_hash=plugin_hash,
            manifest=manifest,
            state=state,
            reason=reason,
            evidence=_deep_freeze(raw_evidence),
            history=tuple(history),
            actual_source_hashes=actual_hashes,
        )

    def _verify_persisted_sources(self, candidate: ToolPluginCandidate) -> None:
        if dict(candidate.actual_source_hashes) != dict(candidate.manifest.source_hashes):
            raise ToolPluginError("ToolPlugin supplied-source binding is invalid")
        source_root = self._candidate_directory(candidate.plugin_hash) / "sources"
        observed_paths: set[str] = set()
        stale_temporary_count = 0
        try:
            stored_entries = tuple(source_root.rglob("*"))
        except OSError as exc:
            raise ToolPluginError("ToolPlugin source tree is unavailable") from exc
        for stored_path in stored_entries:
            try:
                info = stored_path.lstat()
            except OSError as exc:
                raise ToolPluginError("ToolPlugin source tree is unavailable") from exc
            if stored_path.is_symlink():
                raise ToolPluginError("ToolPlugin source tree contains a symlink")
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                raise ToolPluginError("ToolPlugin source tree contains a special file")
            if _SOURCE_TEMP_NAME.fullmatch(stored_path.name):
                stale_temporary_count += 1
                if (
                    stale_temporary_count > MAX_PLUGIN_SOURCE_FILES
                    or info.st_size > MAX_PLUGIN_SOURCE_BYTES
                    or stat.S_IMODE(info.st_mode) & 0o077
                    or (
                        hasattr(os, "geteuid")
                        and info.st_uid != os.geteuid()
                    )
                ):
                    raise ToolPluginError(
                        "ToolPlugin source tree contains an unsafe staging file"
                    )
                # A process or power failure may leave a same-directory
                # staging inode. It is never a declared or executable source.
                continue
            relative = stored_path.relative_to(source_root).as_posix()
            observed_paths.add(f"source/{relative}")
        if observed_paths != set(candidate.manifest.source_hashes):
            raise ToolPluginError("ToolPlugin source tree contains undeclared files")
        for source_path, expected_hash in candidate.manifest.source_hashes.items():
            relative = PurePosixPath(source_path).relative_to("source")
            target = source_root.joinpath(*relative.parts)
            try:
                info = target.lstat()
                payload = target.read_bytes()
            except (FileNotFoundError, OSError) as exc:
                raise ToolPluginError(f"ToolPlugin source is unavailable: {source_path}") from exc
            if (
                not stat.S_ISREG(info.st_mode)
                or target.is_symlink()
                or _hash_bytes(payload) != expected_hash
            ):
                raise ToolPluginError(f"ToolPlugin source hash binding failed: {source_path}")

    def propose(
        self,
        manifest: ToolPluginManifest,
        sources: Mapping[str, bytes | str],
    ) -> ToolPluginCandidate:
        """Persist a candidate, automatically rejecting policy or source-hash failures."""

        if not isinstance(manifest, ToolPluginManifest):
            raise ToolPluginError("propose requires a validated ToolPluginManifest")
        record_path = self._record_path(manifest.content_hash)
        if record_path.exists():
            existing = self._read(manifest.content_hash)
            if existing.manifest.to_mapping() != manifest.to_mapping():
                raise ToolPluginError("plugin hash is already bound to another manifest")
            return existing
        try:
            normalized_sources, actual_hashes = self._normalize_sources(sources)
        except ToolPluginError as exc:
            history = (
                MappingProxyType(
                    {
                        "state": ToolPluginState.POLICY_REJECTED.value,
                        "reason": str(exc),
                    }
                ),
            )
            return self._persist(
                manifest=manifest,
                state=ToolPluginState.POLICY_REJECTED,
                reason=str(exc),
                evidence=MappingProxyType({}),
                history=history,
                actual_source_hashes=MappingProxyType({}),
            )

        failures = list(self._policy_failures(manifest))
        if actual_hashes != dict(manifest.source_hashes):
            failures.append("supplied source hashes do not match the manifest")
        state = ToolPluginState.POLICY_REJECTED if failures else ToolPluginState.PROPOSED
        reason = "; ".join(failures)
        history = (MappingProxyType({"state": state.value, "reason": reason}),)
        return self._persist(
            manifest=manifest,
            state=state,
            reason=reason,
            evidence=MappingProxyType({}),
            history=history,
            actual_source_hashes=MappingProxyType(actual_hashes),
            sources=normalized_sources,
        )

    def _validate_evidence(
        self,
        candidate: ToolPluginCandidate,
        evidence: Mapping[str, object],
    ) -> tuple[Mapping[str, str], Mapping[str, ToolPluginEvidenceRecord]]:
        if not isinstance(evidence, Mapping):
            raise ToolPluginError("acceptance evidence must be an object")
        if not 1 <= len(evidence) <= len(_EVIDENCE_STAGES):
            raise ToolPluginError("acceptance evidence must be a non-empty stage prefix")
        expected_stages = _EVIDENCE_STAGES[: len(evidence)]
        if frozenset(evidence) != frozenset(expected_stages):
            raise ToolPluginError(
                "acceptance evidence must be an ordered prefix of governed stages"
            )
        references: dict[str, str] = {}
        records: dict[str, ToolPluginEvidenceRecord] = {}
        predecessor_id: str | None = None
        for index, stage in enumerate(expected_stages):
            expected_producer = _EVIDENCE_PRODUCERS[stage]
            record_id = _require_text(
                evidence[stage],
                field=f"evidence.{stage} record_id",
                pattern=_EVIDENCE_ID,
            )
            record = self._evidence_ledger.resolve(
                record_id,
                candidate=candidate,
            )
            if record.stage != stage:
                raise ToolPluginError(f"evidence.{stage} references another acceptance stage")
            if record.producer != expected_producer:
                raise ToolPluginError(f"evidence.{stage} must come from {expected_producer}")
            if record.workspace_id != self.workspace_id or record.run_id != self.run_id:
                raise ToolPluginError(f"evidence.{stage} is for another workspace/run scope")
            if record.plugin_hash != candidate.plugin_hash:
                raise ToolPluginError(f"evidence.{stage} is for another plugin hash")
            if record.plugin_version != candidate.manifest.version:
                raise ToolPluginError(f"evidence.{stage} is for another plugin version")
            if dict(record.source_hashes) != dict(candidate.actual_source_hashes):
                raise ToolPluginError(f"evidence.{stage} is for another plugin source snapshot")
            if record.report.predecessor_id != predecessor_id:
                raise ToolPluginError(
                    f"evidence.{stage} does not continue the accepted evidence chain"
                )
            references[stage] = record_id
            records[stage] = record
            predecessor_id = record_id
            if not record.passed and index != len(expected_stages) - 1:
                raise ToolPluginError(f"acceptance evidence must stop after failed {stage}")
        return (
            MappingProxyType(references),
            MappingProxyType(records),
        )

    def _transition(
        self,
        candidate: ToolPluginCandidate,
        *,
        state: ToolPluginState,
        reason: str,
        evidence: Mapping[str, object] | None = None,
    ) -> ToolPluginCandidate:
        reason = "" if not reason else _require_text(reason, field="transition reason", limit=4096)
        history = (
            *candidate.history,
            MappingProxyType({"state": state.value, "reason": reason}),
        )
        return self._persist(
            manifest=candidate.manifest,
            state=state,
            reason=reason,
            evidence=candidate.evidence if evidence is None else evidence,
            history=history,
            actual_source_hashes=candidate.actual_source_hashes,
        )

    def accept(
        self,
        plugin_hash: str,
        evidence: Mapping[str, object],
    ) -> ToolPluginCandidate:
        candidate = self._read(plugin_hash)
        if candidate.state is not ToolPluginState.PROPOSED:
            raise ToolPluginError("only a proposed ToolPlugin can be accepted")
        try:
            self._verify_persisted_sources(candidate)
        except ToolPluginError as exc:
            return self._transition(
                candidate,
                state=ToolPluginState.POLICY_REJECTED,
                reason=str(exc),
            )
        references, records = self._validate_evidence(candidate, evidence)
        failed_stage = next(
            (stage for stage, record in records.items() if not record.passed),
            None,
        )
        if failed_stage == "source_policy":
            return self._transition(
                candidate,
                state=ToolPluginState.POLICY_REJECTED,
                reason="source-policy evidence failed",
                evidence=references,
            )
        if failed_stage == "compile":
            return self._transition(
                candidate,
                state=ToolPluginState.COMPILE_FAILED,
                reason="compile or containment evidence failed",
                evidence=references,
            )
        if failed_stage in {"adversarial_tests", "acceptance_tests"}:
            return self._transition(
                candidate,
                state=ToolPluginState.TEST_FAILED,
                reason="adversarial or capability acceptance evidence failed",
                evidence=references,
            )
        if len(records) != len(_EVIDENCE_STAGES):
            next_stage = _EVIDENCE_STAGES[len(records)]
            raise ToolPluginError(
                f"acceptance evidence is incomplete; next required stage: {next_stage}"
            )
        return self._transition(
            candidate,
            state=ToolPluginState.ACCEPTED_PROJECT,
            reason="all governed acceptance evidence passed",
            evidence=references,
        )

    def reject(
        self,
        plugin_hash: str,
        reason: str,
        *,
        state: ToolPluginState | str = ToolPluginState.POLICY_REJECTED,
    ) -> ToolPluginCandidate:
        candidate = self._read(plugin_hash)
        if candidate.state is not ToolPluginState.PROPOSED:
            raise ToolPluginError("only a proposed ToolPlugin can be rejected")
        try:
            target = ToolPluginState(state)
        except ValueError as exc:
            raise ToolPluginError("ToolPlugin rejection state is invalid") from exc
        if target not in {
            ToolPluginState.POLICY_REJECTED,
            ToolPluginState.COMPILE_FAILED,
            ToolPluginState.TEST_FAILED,
        }:
            raise ToolPluginError("reject requires a governed failure state")
        return self._transition(candidate, state=target, reason=reason)

    def revoke(self, plugin_hash: str, reason: str) -> ToolPluginCandidate:
        candidate = self._read(plugin_hash)
        if candidate.state is not ToolPluginState.ACCEPTED_PROJECT:
            raise ToolPluginError("only an accepted ToolPlugin can be revoked")
        return self._transition(
            candidate,
            state=ToolPluginState.REVOKED,
            reason=reason,
        )

    def supersede(
        self,
        plugin_hash: str,
        replacement_hash: str,
        reason: str = "superseded by an accepted content revision",
    ) -> ToolPluginCandidate:
        candidate = self._read(plugin_hash)
        replacement = self._read(replacement_hash)
        if candidate.state is not ToolPluginState.ACCEPTED_PROJECT:
            raise ToolPluginError("only an accepted ToolPlugin can be superseded")
        if replacement.state is not ToolPluginState.ACCEPTED_PROJECT:
            raise ToolPluginError("replacement ToolPlugin must already be accepted")
        if replacement.plugin_hash == candidate.plugin_hash:
            raise ToolPluginError("ToolPlugin cannot supersede itself")
        if replacement.manifest.plugin_id != candidate.manifest.plugin_id:
            raise ToolPluginError("replacement must have the same plugin_id")
        return self._transition(
            candidate,
            state=ToolPluginState.SUPERSEDED,
            reason=f"{reason}; replacement={replacement_hash}",
        )

    def resolve(
        self,
        plugin_id: str,
        expected_hash: str,
    ) -> ToolPluginCandidate:
        plugin_id = _require_text(plugin_id, field="plugin_id", pattern=_ID)
        candidate = self._read(expected_hash)
        if candidate.manifest.plugin_id != plugin_id:
            raise ToolPluginError("ToolPlugin registration has another plugin_id")
        if candidate.state is not ToolPluginState.ACCEPTED_PROJECT:
            raise ToolPluginError("ToolPlugin is not accepted in this project/run scope")
        self._verify_persisted_sources(candidate)
        _, validated_evidence = self._validate_evidence(candidate, candidate.evidence)
        if len(validated_evidence) != len(_EVIDENCE_STAGES) or not all(
            item.passed for item in validated_evidence.values()
        ):
            raise ToolPluginError("ToolPlugin accepted record contains failing evidence")
        return candidate

    def evidence_report(self, record_id: str) -> ToolPluginEvidenceReport:
        """Return a fully reverified evidence report, including diagnostics."""

        return self._evidence_ledger.read_report(record_id)
