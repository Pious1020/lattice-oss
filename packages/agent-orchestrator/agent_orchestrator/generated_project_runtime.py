"""Live governed runtime for model-authored multi-part CAD source projects.

The injected builder owns CAD execution and CAS publication.  This adapter keeps
the execution graph provider-free and persists only compact, canonical receipts;
STEP/STL bytes and host-local paths never cross this boundary.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Any, Protocol

from generation_loop import (
    CancellationToken,
    EngineeringGraphResult,
    EngineeringNodeStatus,
)

from .generated_project import (
    AssemblyObligationKind,
    AssemblyObligationSpec,
    AssemblyVerificationStatus,
    GeneratedExecutionIdentity,
    GeneratedModuleSpec,
    GeneratedProjectError,
    GeneratedProjectExecutor,
    GeneratedProjectManifest,
    GovernedModuleCacheValidator,
    UnverifiedAssemblyObligation,
)


_MODULE_ID_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SOURCE_PATH_PATTERN = re.compile(
    r"source/parts/(?P<module_id>[a-z][a-z0-9_]{0,63})\.py"
)
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_CONTAINMENT_BACKEND_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}")
_SCHEMA = "lattice-generated-module-build/v1"
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
_MAX_RECEIPT_BYTES = 64 * 1024
_MAX_FACT_DEPTH = 8
_MAX_FACT_ITEMS = 256
_MAX_FACT_STRING_BYTES = 8 * 1024


class GeneratedProjectRuntimeError(GeneratedProjectError):
    """A governed module build or its persisted receipt is invalid."""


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


def _require_digest(name: str, value: object) -> str:
    if not isinstance(value, str) or _DIGEST_PATTERN.fullmatch(value) is None:
        raise GeneratedProjectRuntimeError(
            f"{name} must be a lowercase SHA-256 digest"
        )
    return value


def _looks_absolute_path(value: str) -> bool:
    return (
        PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).is_absolute()
        or value.startswith(("\\\\", "file://"))
    )


def _freeze_facts(
    value: Any,
    *,
    location: str = "portable_facts",
    depth: int = 0,
) -> Any:
    if depth > _MAX_FACT_DEPTH:
        raise GeneratedProjectRuntimeError(
            f"{location} exceeds the maximum JSON nesting depth"
        )
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        if len(value.encode("utf-8")) > _MAX_FACT_STRING_BYTES:
            raise GeneratedProjectRuntimeError(f"{location} contains oversized text")
        if _looks_absolute_path(value):
            raise GeneratedProjectRuntimeError(
                f"{location} must not contain an absolute path"
            )
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise GeneratedProjectRuntimeError(
                f"{location} contains a non-finite number"
            )
        return 0.0 if value == 0.0 else value
    if isinstance(value, Mapping):
        if len(value) > _MAX_FACT_ITEMS:
            raise GeneratedProjectRuntimeError(
                f"{location} contains too many object entries"
            )
        frozen: dict[str, Any] = {}
        for key, child in value.items():
            if not isinstance(key, str) or not key:
                raise GeneratedProjectRuntimeError(
                    f"{location} object keys must be non-empty strings"
                )
            if _looks_absolute_path(key):
                raise GeneratedProjectRuntimeError(
                    f"{location} must not contain an absolute path"
                )
            frozen[key] = _freeze_facts(
                child,
                location=f"{location}.{key}",
                depth=depth + 1,
            )
        return MappingProxyType(dict(sorted(frozen.items())))
    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_FACT_ITEMS:
            raise GeneratedProjectRuntimeError(
                f"{location} contains too many array items"
            )
        return tuple(
            _freeze_facts(
                child,
                location=f"{location}[{index}]",
                depth=depth + 1,
            )
            for index, child in enumerate(value)
        )
    raise GeneratedProjectRuntimeError(
        f"{location} contains unsupported value type {type(value).__name__}"
    )


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json(child) for child in value]
    return value


def _require_logical_key(name: str, value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value.encode("utf-8")) > 512
        or "\\" in value
        or _looks_absolute_path(value)
    ):
        raise GeneratedProjectRuntimeError(
            f"{name} must be a bounded portable relative key"
        )
    path = PurePosixPath(value)
    if any(part in {"", ".", ".."} for part in path.parts):
        raise GeneratedProjectRuntimeError(
            f"{name} must be a bounded portable relative key"
        )
    return value


def _require_size(name: str, value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= _MAX_ARTIFACT_BYTES
    ):
        raise GeneratedProjectRuntimeError(
            f"{name} must be between 1 and {_MAX_ARTIFACT_BYTES} bytes"
        )
    return value


def generated_module_sha256(module: GeneratedModuleSpec) -> str:
    """Return the stable identity of one exact generated module specification."""

    if type(module) is not GeneratedModuleSpec:
        raise TypeError("module must be an exact GeneratedModuleSpec")
    return _sha256(
        _canonical_bytes(
            {
                "schema": "lattice-generated-module/v1",
                "module_id": module.module_id,
                "parameters_sha256": module.parameters_sha256,
                "path": module.path,
                "source_sha256": module.source_sha256,
            }
        )
    )


@dataclass(frozen=True, slots=True)
class GeneratedModuleBuild:
    """Portable metadata for one governed module build and its CAS artifacts."""

    module_id: str
    module_sha256: str
    source_sha256: str
    step_digest: str
    step_size: int
    step_logical_key: str
    stl_digest: str
    stl_size: int
    stl_logical_key: str
    portable_facts: Mapping[str, Any] = field(default_factory=dict)
    containment_backend: str = ""

    def __post_init__(self) -> None:
        if (
            not isinstance(self.module_id, str)
            or _MODULE_ID_PATTERN.fullmatch(self.module_id) is None
        ):
            raise GeneratedProjectRuntimeError(
                "module_id must be a lowercase path-safe identifier"
            )
        for name in (
            "module_sha256",
            "source_sha256",
            "step_digest",
            "stl_digest",
        ):
            _require_digest(name, getattr(self, name))
        _require_size("step_size", self.step_size)
        _require_size("stl_size", self.stl_size)
        _require_logical_key("step_logical_key", self.step_logical_key)
        _require_logical_key("stl_logical_key", self.stl_logical_key)
        if self.step_logical_key == self.stl_logical_key:
            raise GeneratedProjectRuntimeError(
                "STEP and STL artifacts require distinct logical keys"
            )
        if (
            not isinstance(self.containment_backend, str)
            or _CONTAINMENT_BACKEND_PATTERN.fullmatch(self.containment_backend) is None
        ):
            raise GeneratedProjectRuntimeError("containment_backend is invalid")
        if not isinstance(self.portable_facts, Mapping):
            raise GeneratedProjectRuntimeError("portable_facts must be a JSON object")
        object.__setattr__(
            self,
            "portable_facts",
            _freeze_facts(self.portable_facts),
        )
        if len(self.canonical_bytes()) > _MAX_RECEIPT_BYTES:
            raise GeneratedProjectRuntimeError(
                "generated module build receipt exceeds its byte budget"
            )

    @property
    def receipt_sha256(self) -> str:
        return _sha256(self.canonical_bytes())

    @property
    def step_sha256(self) -> str:
        """Compatibility name for the STEP CAS digest."""

        return self.step_digest

    @property
    def step_size_bytes(self) -> int:
        return self.step_size

    @property
    def stl_sha256(self) -> str:
        """Compatibility name for the STL CAS digest."""

        return self.stl_digest

    @property
    def stl_size_bytes(self) -> int:
        return self.stl_size

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema": _SCHEMA,
            "module_id": self.module_id,
            "module_sha256": self.module_sha256,
            "source_sha256": self.source_sha256,
            "step": {
                "digest": self.step_digest,
                "size": self.step_size,
                "logical_key": self.step_logical_key,
            },
            "stl": {
                "digest": self.stl_digest,
                "size": self.stl_size,
                "logical_key": self.stl_logical_key,
            },
            "portable_facts": _thaw_json(self.portable_facts),
            "containment_backend": self.containment_backend,
        }

    def canonical_bytes(self) -> bytes:
        return _canonical_bytes(self.to_mapping())

    @classmethod
    def from_mapping(cls, value: object) -> GeneratedModuleBuild:
        expected = {
            "schema",
            "module_id",
            "module_sha256",
            "source_sha256",
            "step",
            "stl",
            "portable_facts",
            "containment_backend",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise GeneratedProjectRuntimeError(
                "generated module build receipt has invalid fields"
            )
        if value["schema"] != _SCHEMA:
            raise GeneratedProjectRuntimeError(
                "generated module build receipt has invalid schema"
            )
        step = value["step"]
        stl = value["stl"]
        artifact_fields = {"digest", "size", "logical_key"}
        if (
            not isinstance(step, dict)
            or set(step) != artifact_fields
            or not isinstance(stl, dict)
            or set(stl) != artifact_fields
        ):
            raise GeneratedProjectRuntimeError(
                "generated module build receipt has invalid artifact fields"
            )
        return cls(
            module_id=value["module_id"],
            module_sha256=value["module_sha256"],
            source_sha256=value["source_sha256"],
            step_digest=step["digest"],
            step_size=step["size"],
            step_logical_key=step["logical_key"],
            stl_digest=stl["digest"],
            stl_size=stl["size"],
            stl_logical_key=stl["logical_key"],
            portable_facts=value["portable_facts"],
            containment_backend=value["containment_backend"],
        )


class GovernedProjectModuleBuilder(Protocol):
    """Host-owned CAD builder and cache revalidation boundary."""

    def build_module(
        self,
        module: GeneratedModuleSpec,
        *,
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> GeneratedModuleBuild: ...

    def validate_cached_build(
        self,
        module: GeneratedModuleSpec,
        *,
        build: GeneratedModuleBuild,
        cancellation: CancellationToken,
    ) -> bool: ...


def _decode_build(payload: bytes) -> GeneratedModuleBuild:
    if type(payload) is not bytes or len(payload) > _MAX_RECEIPT_BYTES:
        raise GeneratedProjectRuntimeError(
            "generated module build receipt violates its byte budget"
        )
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GeneratedProjectRuntimeError(
            "generated module build receipt is unreadable"
        ) from exc
    build = GeneratedModuleBuild.from_mapping(document)
    if build.canonical_bytes() != payload:
        raise GeneratedProjectRuntimeError(
            "generated module build receipt is not canonical"
        )
    return build


def _assert_build_binding(
    module: GeneratedModuleSpec,
    build: GeneratedModuleBuild,
) -> None:
    if (
        build.module_id != module.module_id
        or build.source_sha256 != module.source_sha256
        or build.module_sha256 != generated_module_sha256(module)
    ):
        raise GeneratedProjectRuntimeError(
            f"module {module.module_id!r} build receipt is not bound to its exact source"
        )


class _GovernedBuilderAdapter(GovernedModuleCacheValidator):
    def __init__(self, builder: GovernedProjectModuleBuilder) -> None:
        self._builder = builder

    def run_module(
        self,
        module: GeneratedModuleSpec,
        *,
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes:
        cancellation.raise_if_requested()
        build = self._builder.build_module(
            module,
            scratch_dir=scratch_dir,
            cancellation=cancellation,
        )
        cancellation.raise_if_requested()
        if type(build) is not GeneratedModuleBuild:
            raise TypeError(
                "governed project module builders must return GeneratedModuleBuild"
            )
        _assert_build_binding(module, build)
        return build.canonical_bytes()

    def validate_cached_module(
        self,
        module: GeneratedModuleSpec,
        *,
        content: bytes,
        cancellation: CancellationToken,
    ) -> bool:
        cancellation.raise_if_requested()
        build = _decode_build(content)
        _assert_build_binding(module, build)
        valid = self._builder.validate_cached_build(
            module,
            build=build,
            cancellation=cancellation,
        )
        if not isinstance(valid, bool):
            raise TypeError(
                "governed project module cache validators must return a boolean"
            )
        return valid


@dataclass(frozen=True, slots=True)
class GeneratedModuleProvenance:
    """Graph binding and portable build receipt for one completed module."""

    module_id: str
    path: str
    source_sha256: str
    module_sha256: str
    receipt_sha256: str
    graph_binding_sha256: str
    cache_key: str
    reused: bool
    build: GeneratedModuleBuild

    def __post_init__(self) -> None:
        expected_path = f"source/parts/{self.module_id}.py"
        if self.path != expected_path:
            raise GeneratedProjectRuntimeError(
                f"module provenance path must be exactly {expected_path!r}"
            )
        for name in (
            "source_sha256",
            "module_sha256",
            "receipt_sha256",
            "graph_binding_sha256",
            "cache_key",
        ):
            _require_digest(name, getattr(self, name))
        if not isinstance(self.reused, bool):
            raise GeneratedProjectRuntimeError("reused must be a boolean")
        if type(self.build) is not GeneratedModuleBuild:
            raise GeneratedProjectRuntimeError(
                "module provenance requires GeneratedModuleBuild"
            )
        if (
            self.build.module_id != self.module_id
            or self.build.source_sha256 != self.source_sha256
            or self.build.module_sha256 != self.module_sha256
            or self.build.receipt_sha256 != self.receipt_sha256
        ):
            raise GeneratedProjectRuntimeError(
                "module provenance is not bound to its build receipt"
            )


@dataclass(frozen=True, slots=True)
class GeneratedProjectRuntimeResult:
    """Strict graph, module, and unverified-obligation provenance."""

    project_id: str
    manifest_sha256: str
    execution_identity: GeneratedExecutionIdentity
    graph: EngineeringGraphResult
    modules: tuple[GeneratedModuleProvenance, ...]
    obligations: tuple[UnverifiedAssemblyObligation, ...]

    def __post_init__(self) -> None:
        _require_digest("manifest_sha256", self.manifest_sha256)
        if type(self.execution_identity) is not GeneratedExecutionIdentity:
            raise GeneratedProjectRuntimeError(
                "execution_identity must be an exact GeneratedExecutionIdentity"
            )
        modules = tuple(sorted(self.modules, key=lambda item: item.module_id))
        if len({module.module_id for module in modules}) != len(modules):
            raise GeneratedProjectRuntimeError(
                "project provenance contains duplicate module builds"
            )
        obligations = tuple(
            sorted(self.obligations, key=lambda item: item.obligation_id)
        )
        if any(
            obligation.verification_status
            is not AssemblyVerificationStatus.UNVERIFIED
            for obligation in obligations
        ):
            raise GeneratedProjectRuntimeError(
                "project runtime obligations must remain unverified"
            )
        object.__setattr__(self, "modules", modules)
        object.__setattr__(self, "obligations", obligations)

    @property
    def status(self) -> EngineeringNodeStatus:
        return self.graph.status

    @property
    def reused_modules(self) -> tuple[str, ...]:
        return tuple(module.module_id for module in self.modules if module.reused)

    @property
    def executed_modules(self) -> tuple[str, ...]:
        return tuple(module.module_id for module in self.modules if not module.reused)


class GeneratedProjectRuntime:
    """Execute a live source-file project through a governed module builder."""

    def __init__(
        self,
        root: str | Path,
        builder: GovernedProjectModuleBuilder,
        *,
        max_workers: int = 4,
    ) -> None:
        self._root = Path(root)
        self._builder = builder
        self._max_workers = max_workers

    def execute(
        self,
        source_files: Mapping[str, str],
        project_id: str,
        identity: GeneratedExecutionIdentity,
        cancellation: CancellationToken | None = None,
    ) -> GeneratedProjectRuntimeResult:
        if not isinstance(source_files, Mapping):
            raise TypeError("source_files must be a mapping of relative paths to source")
        if type(identity) is not GeneratedExecutionIdentity:
            raise TypeError("identity must be an exact GeneratedExecutionIdentity")
        if cancellation is not None and type(cancellation) is not CancellationToken:
            raise TypeError("cancellation must be an exact CancellationToken")

        modules = self._modules_from_sources(source_files)
        obligations = self._adjacent_obligations(modules)
        manifest = GeneratedProjectManifest(
            project_id=project_id,
            modules=modules,
            obligations=obligations,
        )
        adapter = _GovernedBuilderAdapter(self._builder)
        result = GeneratedProjectExecutor(
            self._root,
            adapter,
            identity,
            max_workers=self._max_workers,
            cache_validator=adapter,
        ).execute(manifest, cancellation=cancellation)

        expected_by_id = {module.module_id: module for module in manifest.modules}
        decoded: list[tuple[Any, GeneratedModuleBuild]] = []
        for artifact in result.modules:
            build = _decode_build(artifact.content)
            decoded.append((artifact, build))

        build_ids = [build.module_id for _artifact, build in decoded]
        if len(build_ids) != len(set(build_ids)):
            raise GeneratedProjectRuntimeError(
                "generated project returned duplicate module builds"
            )
        for artifact, build in decoded:
            try:
                module = expected_by_id[artifact.module_id]
            except KeyError as exc:
                raise GeneratedProjectRuntimeError(
                    f"generated project returned unexpected module {artifact.module_id!r}"
                ) from exc
            _assert_build_binding(module, build)
            if build.module_id != artifact.module_id:
                raise GeneratedProjectRuntimeError(
                    "generated project module build identity was substituted"
                )

        returned = {artifact.module_id for artifact, _build in decoded}
        missing = sorted(set(expected_by_id) - returned)
        unexpected = sorted(returned - set(expected_by_id))
        if unexpected:
            raise GeneratedProjectRuntimeError(
                f"generated project returned unexpected module builds: {unexpected}"
            )
        if missing and result.status is not EngineeringNodeStatus.CANCELLED:
            raise GeneratedProjectRuntimeError(
                f"generated project omitted module builds: {missing}"
            )
        if result.status is EngineeringNodeStatus.FAILURE:
            raise GeneratedProjectRuntimeError("generated project module build failed")

        module_provenance = tuple(
            GeneratedModuleProvenance(
                module_id=artifact.module_id,
                path=artifact.path,
                source_sha256=artifact.source_sha256,
                module_sha256=build.module_sha256,
                receipt_sha256=build.receipt_sha256,
                graph_binding_sha256=artifact.binding_sha256,
                cache_key=artifact.cache_key,
                reused=artifact.reused,
                build=build,
            )
            for artifact, build in decoded
        )
        if len(result.obligations) != len(obligations):
            raise GeneratedProjectRuntimeError(
                "generated project omitted assembly obligation provenance"
            )
        return GeneratedProjectRuntimeResult(
            project_id=result.project_id,
            manifest_sha256=result.manifest_sha256,
            execution_identity=identity,
            graph=result.graph,
            modules=module_provenance,
            obligations=result.obligations,
        )

    @staticmethod
    def _modules_from_sources(
        source_files: Mapping[str, str],
    ) -> tuple[GeneratedModuleSpec, ...]:
        modules: list[GeneratedModuleSpec] = []
        seen_ids: set[str] = set()
        for path, source in source_files.items():
            if not isinstance(path, str):
                raise GeneratedProjectRuntimeError(
                    "generated source paths must be strings"
                )
            match = _SOURCE_PATH_PATTERN.fullmatch(path)
            if match is None:
                raise GeneratedProjectRuntimeError(
                    "generated source paths must be exactly "
                    "source/parts/<lowercase_id>.py"
                )
            module_id = match.group("module_id")
            if module_id in seen_ids:
                raise GeneratedProjectRuntimeError(
                    f"generated source module id {module_id!r} is duplicated"
                )
            seen_ids.add(module_id)
            modules.append(
                GeneratedModuleSpec(
                    module_id=module_id,
                    path=path,
                    source=source,
                )
            )
        return tuple(sorted(modules, key=lambda module: module.module_id))

    @staticmethod
    def _adjacent_obligations(
        modules: tuple[GeneratedModuleSpec, ...],
    ) -> tuple[AssemblyObligationSpec, ...]:
        obligations: list[AssemblyObligationSpec] = []
        for index, (left, right) in enumerate(zip(modules, modules[1:], strict=False)):
            details = {
                "declaration_source": "host",
                "relationship": "adjacent",
                "adjacency_index": index,
            }
            obligations.extend(
                (
                    AssemblyObligationSpec(
                        obligation_id=f"mate.adjacent.{index:02d}",
                        kind=AssemblyObligationKind.MATE,
                        module_ids=(left.module_id, right.module_id),
                        details=details,
                    ),
                    AssemblyObligationSpec(
                        obligation_id=f"interference.adjacent.{index:02d}",
                        kind=AssemblyObligationKind.INTERFERENCE,
                        module_ids=(left.module_id, right.module_id),
                        details=details,
                    ),
                )
            )
        return tuple(obligations)


GeneratedProjectProvenance = GeneratedProjectRuntimeResult


__all__ = [
    "GeneratedModuleBuild",
    "GeneratedModuleProvenance",
    "GeneratedProjectProvenance",
    "GeneratedProjectRuntime",
    "GeneratedProjectRuntimeError",
    "GeneratedProjectRuntimeResult",
    "GovernedProjectModuleBuilder",
    "generated_module_sha256",
]
