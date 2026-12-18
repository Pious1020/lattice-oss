"""Provider-free execution for bounded generated multi-module CAD projects.

This module deliberately stops at governed module execution.  It does not publish
artifacts or claim that assembly mates and interference constraints were verified.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence

from generation_loop import (
    CancellationToken,
    EngineeringCacheValidator,
    EngineeringExecutionGraph,
    EngineeringGraphResult,
    EngineeringNodeResult,
    EngineeringNodeSpec,
    EngineeringNodeStatus,
)


_PROJECT_ID_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_MODULE_ID_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
_OBLIGATION_ID_PATTERN = re.compile(r"[a-z][a-z0-9_.-]{0,95}")
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_ASSEMBLY_NODE_ID = "assembly.obligations"
_PART_NODE_PREFIX = "part."


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        _thaw_json(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _content_sha256(value: Any) -> str:
    return _sha256(_canonical_bytes(value))


def _require_digest(name: str, value: str) -> None:
    if not isinstance(value, str) or _DIGEST_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _freeze_json(
    value: Any,
    *,
    location: str,
    depth: int = 0,
) -> Any:
    if depth > GeneratedProjectManifest.MAX_JSON_DEPTH:
        raise GeneratedProjectError(
            f"{location} exceeds the maximum JSON nesting depth"
        )
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise GeneratedProjectError(f"{location} contains a non-finite number")
        return 0.0 if value == 0.0 else value
    if isinstance(value, Mapping):
        if len(value) > GeneratedProjectManifest.MAX_JSON_ITEMS:
            raise GeneratedProjectError(f"{location} contains too many object entries")
        frozen: dict[str, Any] = {}
        for key, child in value.items():
            if not isinstance(key, str) or not key:
                raise GeneratedProjectError(
                    f"{location} object keys must be non-empty strings"
                )
            frozen[key] = _freeze_json(
                child,
                location=f"{location}.{key}",
                depth=depth + 1,
            )
        return MappingProxyType(dict(sorted(frozen.items())))
    if isinstance(value, (list, tuple)):
        if len(value) > GeneratedProjectManifest.MAX_JSON_ITEMS:
            raise GeneratedProjectError(f"{location} contains too many array items")
        return tuple(
            _freeze_json(
                child,
                location=f"{location}[{index}]",
                depth=depth + 1,
            )
            for index, child in enumerate(value)
        )
    raise GeneratedProjectError(
        f"{location} contains unsupported value type {type(value).__name__}"
    )


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json(child) for child in value]
    return value


class GeneratedProjectError(ValueError):
    """Raised when a generated project manifest or result is malformed."""


class AssemblyObligationKind(StrEnum):
    """Assembly relationship that still requires a governed verifier."""

    MATE = "mate"
    INTERFERENCE = "interference"


class AssemblyVerificationStatus(StrEnum):
    """Assurance status intentionally emitted by this execution-only helper."""

    UNVERIFIED = "unverified"


@dataclass(frozen=True, slots=True)
class GeneratedModuleSpec:
    """One independently executable generated part module."""

    module_id: str
    path: str
    source: str
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.module_id, str)
            or _MODULE_ID_PATTERN.fullmatch(self.module_id) is None
        ):
            raise GeneratedProjectError(
                "module_id must be a lowercase path-safe identifier"
            )
        expected_path = f"source/parts/{self.module_id}.py"
        if self.path != expected_path:
            raise GeneratedProjectError(
                f"module {self.module_id!r} path must be exactly {expected_path!r}"
            )
        if not isinstance(self.source, str) or not self.source.strip():
            raise GeneratedProjectError(
                f"module {self.module_id!r} source must be non-empty text"
            )
        try:
            encoded = self.source.encode("utf-8")
        except UnicodeError as exc:
            raise GeneratedProjectError(
                f"module {self.module_id!r} source must be valid UTF-8"
            ) from exc
        if len(encoded) > GeneratedProjectManifest.MAX_SOURCE_BYTES:
            raise GeneratedProjectError(
                f"module {self.module_id!r} source exceeds the byte limit"
            )
        try:
            ast.parse(self.source, filename=self.path)
        except SyntaxError as exc:
            raise GeneratedProjectError(
                f"module {self.module_id!r} source is not valid Python"
            ) from exc
        if not isinstance(self.parameters, Mapping):
            raise GeneratedProjectError(
                f"module {self.module_id!r} parameters must be a JSON object"
            )
        object.__setattr__(
            self,
            "parameters",
            _freeze_json(
                self.parameters,
                location=f"modules.{self.module_id}.parameters",
            ),
        )

    @property
    def source_sha256(self) -> str:
        return _sha256(self.source.encode("utf-8"))

    @property
    def parameters_sha256(self) -> str:
        return _content_sha256(self.parameters)


@dataclass(frozen=True, slots=True)
class AssemblyObligationSpec:
    """A declared assembly obligation that module execution cannot prove."""

    obligation_id: str
    kind: AssemblyObligationKind
    module_ids: tuple[str, str]
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.obligation_id, str)
            or _OBLIGATION_ID_PATTERN.fullmatch(self.obligation_id) is None
        ):
            raise GeneratedProjectError(
                "obligation_id must be a lowercase path-safe identifier"
            )
        if not isinstance(self.kind, AssemblyObligationKind):
            raise GeneratedProjectError("obligation kind must be mate or interference")
        module_ids = tuple(self.module_ids)
        if (
            len(module_ids) != 2
            or any(
                not isinstance(item, str)
                or _MODULE_ID_PATTERN.fullmatch(item) is None
                for item in module_ids
            )
            or module_ids[0] == module_ids[1]
        ):
            raise GeneratedProjectError(
                "assembly obligations must reference two distinct module ids"
            )
        if not isinstance(self.details, Mapping):
            raise GeneratedProjectError("obligation details must be a JSON object")
        object.__setattr__(self, "module_ids", module_ids)
        object.__setattr__(
            self,
            "details",
            _freeze_json(
                self.details,
                location=f"obligations.{self.obligation_id}.details",
            ),
        )


@dataclass(frozen=True, slots=True)
class GeneratedProjectManifest:
    """Strict, bounded description of one generated assembly project."""

    MIN_MODULES = 2
    MAX_MODULES = 32
    MAX_OBLIGATIONS = 128
    MAX_SOURCE_BYTES = 256 * 1024
    MAX_JSON_DEPTH = 8
    MAX_JSON_ITEMS = 256

    project_id: str
    modules: tuple[GeneratedModuleSpec, ...]
    obligations: tuple[AssemblyObligationSpec, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.project_id, str)
            or _PROJECT_ID_PATTERN.fullmatch(self.project_id) is None
        ):
            raise GeneratedProjectError(
                "project_id must be a lowercase path-safe identifier"
            )
        modules = tuple(self.modules)
        if not self.MIN_MODULES <= len(modules) <= self.MAX_MODULES:
            raise GeneratedProjectError(
                f"generated projects require {self.MIN_MODULES} to "
                f"{self.MAX_MODULES} modules"
            )
        if not all(isinstance(module, GeneratedModuleSpec) for module in modules):
            raise GeneratedProjectError("modules must contain GeneratedModuleSpec values")
        module_ids = [module.module_id for module in modules]
        paths = [module.path for module in modules]
        if len(module_ids) != len(set(module_ids)):
            raise GeneratedProjectError("module ids must be unique")
        if len(paths) != len(set(paths)):
            raise GeneratedProjectError("module paths must be unique")

        obligations = tuple(self.obligations)
        if len(obligations) > self.MAX_OBLIGATIONS:
            raise GeneratedProjectError("assembly obligation count exceeds the limit")
        if not all(
            isinstance(obligation, AssemblyObligationSpec)
            for obligation in obligations
        ):
            raise GeneratedProjectError(
                "obligations must contain AssemblyObligationSpec values"
            )
        obligation_ids = [item.obligation_id for item in obligations]
        if len(obligation_ids) != len(set(obligation_ids)):
            raise GeneratedProjectError("assembly obligation ids must be unique")
        known_modules = set(module_ids)
        for obligation in obligations:
            unknown = set(obligation.module_ids) - known_modules
            if unknown:
                raise GeneratedProjectError(
                    f"obligation {obligation.obligation_id!r} references unknown "
                    f"modules: {sorted(unknown)}"
                )

        self._reject_local_imports(modules)
        object.__setattr__(
            self,
            "modules",
            tuple(sorted(modules, key=lambda module: module.module_id)),
        )
        object.__setattr__(
            self,
            "obligations",
            tuple(
                sorted(obligations, key=lambda obligation: obligation.obligation_id)
            ),
        )

    @staticmethod
    def _reject_local_imports(modules: Sequence[GeneratedModuleSpec]) -> None:
        local_names = {module.module_id for module in modules}
        for module in modules:
            tree = ast.parse(module.source, filename=module.path)
            for node in ast.walk(tree):
                imported: tuple[str, ...] = ()
                if isinstance(node, ast.Import):
                    imported = tuple(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        raise GeneratedProjectError(
                            f"module {module.module_id!r} cannot use relative imports"
                        )
                    imported = (node.module or "",)
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "__import__"
                ):
                    raise GeneratedProjectError(
                        f"module {module.module_id!r} cannot use dynamic imports"
                    )
                for imported_name in imported:
                    root = imported_name.split(".", 1)[0]
                    if root == "importlib":
                        raise GeneratedProjectError(
                            f"module {module.module_id!r} cannot use dynamic imports"
                        )
                    if (
                        root in local_names
                        or imported_name == "parts"
                        or imported_name.startswith("parts.")
                        or imported_name == "source"
                        or imported_name.startswith("source.")
                    ):
                        raise GeneratedProjectError(
                            f"module {module.module_id!r} cannot import another "
                            "generated module"
                        )

    @property
    def content_sha256(self) -> str:
        return _content_sha256(
            {
                "schema_version": 1,
                "project_id": self.project_id,
                "modules": [
                    {
                        "module_id": module.module_id,
                        "path": module.path,
                        "source_sha256": module.source_sha256,
                        "parameters": module.parameters,
                    }
                    for module in self.modules
                ],
                "obligations": [
                    {
                        "obligation_id": obligation.obligation_id,
                        "kind": obligation.kind.value,
                        "module_ids": obligation.module_ids,
                        "details": obligation.details,
                    }
                    for obligation in self.obligations
                ],
            }
        )


@dataclass(frozen=True, slots=True)
class GeneratedExecutionIdentity:
    """Hashes binding governed tooling, policy, prompt, and plugin state."""

    tool_hash: str
    policy_hash: str
    prompt_hash: str
    plugin_hash: str

    def __post_init__(self) -> None:
        for name in ("tool_hash", "policy_hash", "prompt_hash", "plugin_hash"):
            _require_digest(name, getattr(self, name))


class GovernedModuleRunner(Protocol):
    """Injected trust-boundary adapter for one generated source module."""

    def run_module(
        self,
        module: GeneratedModuleSpec,
        *,
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes: ...


class GovernedModuleCacheValidator(Protocol):
    """Revalidate a cached module receipt against its external immutable bytes."""

    def validate_cached_module(
        self,
        module: GeneratedModuleSpec,
        *,
        content: bytes,
        cancellation: CancellationToken,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class GeneratedModuleArtifact:
    """Immutable governed output bound to its exact source and parameters."""

    module_id: str
    path: str
    source_sha256: str
    parameters_sha256: str
    artifact_sha256: str
    binding_sha256: str
    content: bytes
    cache_key: str
    reused: bool

    def __post_init__(self) -> None:
        for name in (
            "source_sha256",
            "parameters_sha256",
            "artifact_sha256",
            "binding_sha256",
            "cache_key",
        ):
            _require_digest(name, getattr(self, name))
        if type(self.content) is not bytes:
            raise GeneratedProjectError("module artifact content must be immutable bytes")
        if _sha256(self.content) != self.artifact_sha256:
            raise GeneratedProjectError("module artifact content does not match its hash")


@dataclass(frozen=True, slots=True)
class UnverifiedAssemblyObligation:
    """Assembly declaration whose referenced module artifacts are hash-bound."""

    obligation_id: str
    kind: AssemblyObligationKind
    module_ids: tuple[str, str]
    details: Mapping[str, Any]
    module_bindings: tuple[tuple[str, str], ...]
    blocked_by: tuple[str, ...]
    verification_status: AssemblyVerificationStatus = (
        AssemblyVerificationStatus.UNVERIFIED
    )

    def __post_init__(self) -> None:
        if self.verification_status is not AssemblyVerificationStatus.UNVERIFIED:
            raise GeneratedProjectError(
                "module execution may only emit unverified assembly obligations"
            )
        for _module_id, digest in self.module_bindings:
            _require_digest("module binding", digest)
        object.__setattr__(
            self,
            "details",
            _freeze_json(
                self.details,
                location=f"obligations.{self.obligation_id}.details",
            ),
        )
        object.__setattr__(self, "module_bindings", tuple(self.module_bindings))
        object.__setattr__(self, "blocked_by", tuple(sorted(self.blocked_by)))


@dataclass(frozen=True, slots=True)
class GeneratedProjectResult:
    """Immutable result of a provider-free generated project execution."""

    project_id: str
    manifest_sha256: str
    graph: EngineeringGraphResult
    modules: tuple[GeneratedModuleArtifact, ...]
    obligations: tuple[UnverifiedAssemblyObligation, ...]

    def __post_init__(self) -> None:
        _require_digest("manifest_sha256", self.manifest_sha256)
        object.__setattr__(
            self,
            "modules",
            tuple(sorted(self.modules, key=lambda module: module.module_id)),
        )
        object.__setattr__(
            self,
            "obligations",
            tuple(
                sorted(self.obligations, key=lambda obligation: obligation.obligation_id)
            ),
        )

    @property
    def status(self) -> EngineeringNodeStatus:
        return self.graph.status

    @property
    def reused_modules(self) -> tuple[str, ...]:
        return tuple(module.module_id for module in self.modules if module.reused)

    @property
    def executed_modules(self) -> tuple[str, ...]:
        return tuple(module.module_id for module in self.modules if not module.reused)


class _GeneratedProjectNodeExecutor:
    MAX_RUNNER_OUTPUT_BYTES = 32 * 1024 * 1024

    def __init__(
        self,
        runner: GovernedModuleRunner,
        manifest: GeneratedProjectManifest,
    ) -> None:
        self._runner = runner
        self._manifest = manifest
        self._modules_by_node = {
            f"{_PART_NODE_PREFIX}{module.module_id}": module
            for module in manifest.modules
        }

    def execute(
        self,
        node: EngineeringNodeSpec,
        *,
        dependency_results: Mapping[str, EngineeringNodeResult],
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes:
        cancellation.raise_if_requested()
        if node.node_id == _ASSEMBLY_NODE_ID:
            return self._assembly_payload(dependency_results)
        try:
            module = self._modules_by_node[node.node_id]
        except KeyError as exc:
            raise GeneratedProjectError(
                f"execution graph requested unknown node {node.node_id!r}"
            ) from exc
        if dependency_results:
            raise GeneratedProjectError("generated module nodes cannot have dependencies")
        content = self._runner.run_module(
            module,
            scratch_dir=scratch_dir,
            cancellation=cancellation,
        )
        cancellation.raise_if_requested()
        if type(content) is not bytes:
            raise TypeError("governed module runners must return immutable bytes")
        if len(content) > self.MAX_RUNNER_OUTPUT_BYTES:
            raise GeneratedProjectError("governed module output exceeds the byte limit")
        return _canonical_bytes(
            {
                "schema_version": 1,
                "module_id": module.module_id,
                "path": module.path,
                "source_sha256": module.source_sha256,
                "parameters_sha256": module.parameters_sha256,
                "artifact_sha256": _sha256(content),
                "artifact_base64": base64.b64encode(content).decode("ascii"),
            }
        )

    def _assembly_payload(
        self,
        dependency_results: Mapping[str, EngineeringNodeResult],
    ) -> bytes:
        bindings: dict[str, str] = {}
        for node_id, result in sorted(dependency_results.items()):
            if result.status is not EngineeringNodeStatus.PASS or result.output is None:
                raise GeneratedProjectError(
                    "assembly obligation node requires passing module dependencies"
                )
            envelope = _decode_module_envelope(result.output, expected_binding=result)
            bindings[envelope["module_id"]] = result.output_hash
        return _canonical_bytes(
            {
                "schema_version": 1,
                "assurance": AssemblyVerificationStatus.UNVERIFIED.value,
                "obligations": [
                    {
                        "obligation_id": obligation.obligation_id,
                        "kind": obligation.kind.value,
                        "module_ids": list(obligation.module_ids),
                        "details": obligation.details,
                        "module_bindings": [
                            [module_id, bindings[module_id]]
                            for module_id in obligation.module_ids
                        ],
                    }
                    for obligation in self._manifest.obligations
                ],
            }
        )


def _decode_module_envelope(
    payload: bytes,
    *,
    expected_binding: EngineeringNodeResult | None = None,
) -> dict[str, Any]:
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GeneratedProjectError("module execution envelope is unreadable") from exc
    expected_keys = {
        "schema_version",
        "module_id",
        "path",
        "source_sha256",
        "parameters_sha256",
        "artifact_sha256",
        "artifact_base64",
    }
    if not isinstance(document, dict) or set(document) != expected_keys:
        raise GeneratedProjectError("module execution envelope has invalid fields")
    if document["schema_version"] != 1:
        raise GeneratedProjectError("module execution envelope has invalid schema")
    for name in ("source_sha256", "parameters_sha256", "artifact_sha256"):
        _require_digest(name, document[name])
    try:
        content = base64.b64decode(document["artifact_base64"], validate=True)
    except (TypeError, ValueError) as exc:
        raise GeneratedProjectError(
            "module execution envelope has invalid artifact bytes"
        ) from exc
    if _sha256(content) != document["artifact_sha256"]:
        raise GeneratedProjectError("module execution envelope artifact hash mismatch")
    if (
        expected_binding is not None
        and _sha256(payload) != expected_binding.output_hash
    ):
        raise GeneratedProjectError("module execution binding hash mismatch")
    document["content"] = content
    return document


class _GeneratedProjectCacheValidator(EngineeringCacheValidator):
    """Validate wrapped module receipts and recompute the assembly descendant."""

    def __init__(
        self,
        executor: _GeneratedProjectNodeExecutor,
        manifest: GeneratedProjectManifest,
        validator: GovernedModuleCacheValidator,
    ) -> None:
        self._executor = executor
        self._manifest = manifest
        self._validator = validator
        self._modules_by_node = {
            f"{_PART_NODE_PREFIX}{module.module_id}": module
            for module in manifest.modules
        }

    def validate_cached_output(
        self,
        node: EngineeringNodeSpec,
        *,
        output: bytes,
        dependency_results: Mapping[str, EngineeringNodeResult],
        cancellation: CancellationToken,
    ) -> bool:
        cancellation.raise_if_requested()
        if node.node_id == _ASSEMBLY_NODE_ID:
            return output == self._executor._assembly_payload(dependency_results)
        try:
            module = self._modules_by_node[node.node_id]
        except KeyError as exc:
            raise GeneratedProjectError(
                f"cache validation requested unknown node {node.node_id!r}"
            ) from exc
        if dependency_results:
            raise GeneratedProjectError(
                "generated module cache entries cannot have dependencies"
            )
        document = _decode_module_envelope(output)
        if (
            document["module_id"] != module.module_id
            or document["path"] != module.path
            or document["source_sha256"] != module.source_sha256
            or document["parameters_sha256"] != module.parameters_sha256
        ):
            return False
        valid = self._validator.validate_cached_module(
            module,
            content=document["content"],
            cancellation=cancellation,
        )
        if not isinstance(valid, bool):
            raise TypeError(
                "generated module cache validators must return a boolean"
            )
        return valid


class GeneratedProjectExecutor:
    """Run generated modules concurrently under an injected governed adapter."""

    def __init__(
        self,
        root: str | Path,
        runner: GovernedModuleRunner,
        identity: GeneratedExecutionIdentity,
        *,
        max_workers: int = 4,
        cache_validator: GovernedModuleCacheValidator | None = None,
    ) -> None:
        self._root = Path(root)
        self._runner = runner
        self._identity = identity
        self._max_workers = max_workers
        self._cache_validator = cache_validator

    def execute(
        self,
        manifest: GeneratedProjectManifest,
        *,
        cancellation: CancellationToken | None = None,
    ) -> GeneratedProjectResult:
        if not isinstance(manifest, GeneratedProjectManifest):
            raise TypeError("manifest must be a GeneratedProjectManifest")
        nodes = tuple(
            EngineeringNodeSpec(
                node_id=f"{_PART_NODE_PREFIX}{module.module_id}",
                tool_hash=self._identity.tool_hash,
                policy_hash=self._identity.policy_hash,
                prompt_hash=self._identity.prompt_hash,
                plugin_hash=self._identity.plugin_hash,
                inputs={
                    "schema_version": 1,
                    "project_id": manifest.project_id,
                    "path": module.path,
                    "source_sha256": module.source_sha256,
                    "source_size": len(module.source.encode("utf-8")),
                    "parameters": module.parameters,
                },
            )
            for module in manifest.modules
        )
        part_node_ids = tuple(node.node_id for node in nodes)
        assembly_node = EngineeringNodeSpec(
            node_id=_ASSEMBLY_NODE_ID,
            tool_hash=self._identity.tool_hash,
            policy_hash=self._identity.policy_hash,
            prompt_hash=self._identity.prompt_hash,
            plugin_hash=self._identity.plugin_hash,
            dependencies=part_node_ids,
            inputs={
                "schema_version": 1,
                "project_id": manifest.project_id,
                "manifest_sha256": manifest.content_sha256,
                "assurance": AssemblyVerificationStatus.UNVERIFIED.value,
            },
        )
        node_executor = _GeneratedProjectNodeExecutor(self._runner, manifest)
        graph_cache_validator = (
            None
            if self._cache_validator is None
            else _GeneratedProjectCacheValidator(
                node_executor,
                manifest,
                self._cache_validator,
            )
        )
        graph = EngineeringExecutionGraph(
            self._root,
            node_executor,
            max_workers=self._max_workers,
            checkpoint_path=self._root
            / "checkpoints"
            / f"{manifest.project_id}-generated-project.json",
            cache_validator=graph_cache_validator,
        ).run((*nodes, assembly_node), cancellation=cancellation)

        artifacts: list[GeneratedModuleArtifact] = []
        for module in manifest.modules:
            node_result = graph.result_for(f"{_PART_NODE_PREFIX}{module.module_id}")
            if (
                node_result.status is not EngineeringNodeStatus.PASS
                or node_result.output is None
            ):
                continue
            document = _decode_module_envelope(
                node_result.output,
                expected_binding=node_result,
            )
            if (
                document["module_id"] != module.module_id
                or document["path"] != module.path
                or document["source_sha256"] != module.source_sha256
                or document["parameters_sha256"] != module.parameters_sha256
            ):
                raise GeneratedProjectError(
                    f"module {module.module_id!r} execution envelope is not bound "
                    "to its manifest"
                )
            artifacts.append(
                GeneratedModuleArtifact(
                    module_id=module.module_id,
                    path=module.path,
                    source_sha256=module.source_sha256,
                    parameters_sha256=module.parameters_sha256,
                    artifact_sha256=document["artifact_sha256"],
                    binding_sha256=node_result.output_hash,
                    content=document["content"],
                    cache_key=node_result.cache_key,
                    reused=node_result.reused,
                )
            )

        artifact_bindings = {
            artifact.module_id: artifact.binding_sha256 for artifact in artifacts
        }
        blocked_by = tuple(
            result.node_id.removeprefix(_PART_NODE_PREFIX)
            for result in graph.node_results
            if result.node_id.startswith(_PART_NODE_PREFIX)
            and result.status is not EngineeringNodeStatus.PASS
        )
        obligations = tuple(
            UnverifiedAssemblyObligation(
                obligation_id=obligation.obligation_id,
                kind=obligation.kind,
                module_ids=obligation.module_ids,
                details=obligation.details,
                module_bindings=tuple(
                    (module_id, artifact_bindings[module_id])
                    for module_id in obligation.module_ids
                    if module_id in artifact_bindings
                ),
                blocked_by=tuple(
                    module_id
                    for module_id in obligation.module_ids
                    if module_id in blocked_by
                ),
            )
            for obligation in manifest.obligations
        )
        return GeneratedProjectResult(
            project_id=manifest.project_id,
            manifest_sha256=manifest.content_sha256,
            graph=graph,
            modules=tuple(artifacts),
            obligations=obligations,
        )


__all__ = [
    "AssemblyObligationKind",
    "AssemblyObligationSpec",
    "AssemblyVerificationStatus",
    "GeneratedExecutionIdentity",
    "GeneratedModuleArtifact",
    "GeneratedModuleSpec",
    "GeneratedProjectError",
    "GeneratedProjectExecutor",
    "GeneratedProjectManifest",
    "GeneratedProjectResult",
    "GovernedModuleCacheValidator",
    "GovernedModuleRunner",
    "UnverifiedAssemblyObligation",
]
