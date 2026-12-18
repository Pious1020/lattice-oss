"""Immutable artifact freezing for the live generated-CAD execution graph."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from generation_loop import (
    CancellationToken,
    EngineeringExecutionGraph,
    EngineeringNodeResult,
    EngineeringNodeSpec,
    EngineeringNodeStatus,
    ExecutionCancelled,
)


_SHA256 = re.compile(r"[0-9a-f]{64}")
_SOURCE_NODE = "freeze.source"
_STEP_NODE = "freeze.step"
_STL_NODE = "freeze.stl"
_BUNDLE_NODE = "freeze.bundle"
_LEAF_NODES = (_SOURCE_NODE, _STEP_NODE, _STL_NODE)
_MAX_ARTIFACT_BYTES = 64 * 1024 * 1024


class GeneratedArtifactFreezeError(RuntimeError):
    """An exact generated artifact could not be frozen or revalidated."""


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise GeneratedArtifactFreezeError(
            "artifact-freeze value must be strict JSON"
        ) from exc


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_digest(value: str, *, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise GeneratedArtifactFreezeError(
            f"{field} must be a lowercase SHA-256 digest"
        )
    return value


def _check_interruption(
    cancellation: CancellationToken | None,
    external_cancel: Callable[[], bool] | None,
    deadline: float | None,
) -> None:
    if cancellation is not None:
        cancellation.raise_if_requested()
    if external_cancel is not None and external_cancel():
        if cancellation is not None:
            cancellation.cancel()
        raise ExecutionCancelled("generated artifact freeze was cancelled")
    if deadline is not None and time.monotonic() >= deadline:
        raise GeneratedArtifactFreezeError(
            "generated artifact freeze deadline elapsed"
        )


@dataclass(frozen=True, slots=True)
class FrozenArtifactRef:
    sha256: str
    size_bytes: int
    logical_id: str

    def __post_init__(self) -> None:
        _require_digest(self.sha256, field="frozen artifact sha256")
        if (
            isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or not 0 < self.size_bytes <= _MAX_ARTIFACT_BYTES
        ):
            raise GeneratedArtifactFreezeError(
                "frozen artifact size is outside its bound"
            )
        if self.logical_id != f"sha256-{self.sha256}":
            raise GeneratedArtifactFreezeError(
                "frozen artifact logical identity is invalid"
            )

    def to_mapping(self) -> dict[str, object]:
        return {
            "logical_id": self.logical_id,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> FrozenArtifactRef:
        if not isinstance(value, Mapping) or set(value) != {
            "logical_id",
            "sha256",
            "size_bytes",
        }:
            raise GeneratedArtifactFreezeError(
                "frozen artifact receipt has invalid fields"
            )
        return cls(
            sha256=value["sha256"],  # type: ignore[arg-type]
            size_bytes=value["size_bytes"],  # type: ignore[arg-type]
            logical_id=value["logical_id"],  # type: ignore[arg-type]
        )


class OwnerPrivateArtifactStore:
    """Content-addressed immutable files outside mutable graph checkpoints."""

    def __init__(self, root: str | Path) -> None:
        lexical = Path(os.path.abspath(os.fspath(Path(root).expanduser())))
        self._reject_symlink_components(lexical)
        lexical.mkdir(parents=True, mode=0o700, exist_ok=True)
        self._reject_symlink_components(lexical)
        self.root = lexical.resolve(strict=True)
        self._require_private_directory(self.root, writable=True)
        self.objects = self.root / "objects"
        self.objects.mkdir(mode=0o700, exist_ok=True)
        self._require_private_directory(self.objects, writable=True)

    @staticmethod
    def _reject_symlink_components(path: Path) -> None:
        for candidate in (path, *path.parents):
            if candidate.exists() and candidate.is_symlink():
                raise GeneratedArtifactFreezeError(
                    "artifact store path traverses a symbolic link"
                )

    @staticmethod
    def _require_private_directory(path: Path, *, writable: bool) -> None:
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if (
            not stat.S_ISDIR(info.st_mode)
            or path.is_symlink()
            or mode & 0o077
            or (writable and not mode & stat.S_IWUSR)
            or (not writable and mode & 0o222)
            or (hasattr(os, "geteuid") and info.st_uid != os.geteuid())
        ):
            raise GeneratedArtifactFreezeError(
                "artifact store directory is not owner-private"
            )

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        descriptor = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _object_directory(self, digest: str) -> Path:
        _require_digest(digest, field="artifact digest")
        return self.objects / digest

    def path_for(self, ref: FrozenArtifactRef) -> Path:
        self.read_bytes(ref)
        return self._object_directory(ref.sha256) / "content.bin"

    def freeze_bytes(
        self,
        data: bytes,
        *,
        expected_sha256: str | None = None,
        cancellation: CancellationToken | None = None,
        external_cancel: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> FrozenArtifactRef:
        if type(data) is not bytes or not 0 < len(data) <= _MAX_ARTIFACT_BYTES:
            raise GeneratedArtifactFreezeError(
                "artifact bytes are outside their bound"
            )
        _check_interruption(cancellation, external_cancel, deadline)
        digest = _digest(data)
        if (
            expected_sha256 is not None
            and _require_digest(
                expected_sha256,
                field="expected artifact sha256",
            )
            != digest
        ):
            raise GeneratedArtifactFreezeError(
                "artifact bytes do not match their expected digest"
            )
        ref = FrozenArtifactRef(
            sha256=digest,
            size_bytes=len(data),
            logical_id=f"sha256-{digest}",
        )
        target = self._object_directory(digest)
        if target.exists():
            if self.read_bytes(ref) != data:
                raise GeneratedArtifactFreezeError(
                    "content-addressed artifact collision"
                )
            return ref
        temporary = Path(
            tempfile.mkdtemp(prefix=".freeze-", dir=self.objects)
        )
        content = temporary / "content.bin"
        descriptor = -1
        installed = False
        try:
            descriptor = os.open(
                content,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            offset = 0
            while offset < len(data):
                _check_interruption(cancellation, external_cancel, deadline)
                offset += os.write(descriptor, data[offset : offset + 1024 * 1024])
            os.fsync(descriptor)
            os.fchmod(descriptor, 0o400)
            os.close(descriptor)
            descriptor = -1
            os.chmod(temporary, 0o500)
            try:
                os.rename(temporary, target)
                installed = True
                self._fsync_directory(self.objects)
            except OSError as exc:
                if (
                    exc.errno
                    not in {errno.EACCES, errno.EEXIST, errno.ENOTEMPTY}
                    or not target.exists()
                ):
                    raise
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if temporary.exists() and not installed:
                temporary.chmod(0o700)
                content.chmod(0o600) if content.exists() else None
                content.unlink(missing_ok=True)
                temporary.rmdir()
        if self.read_bytes(ref) != data:
            raise GeneratedArtifactFreezeError(
                "frozen artifact changed during installation"
            )
        return ref

    def freeze_file(
        self,
        path: str | Path,
        *,
        expected_sha256: str,
        expected_size: int,
        cancellation: CancellationToken | None = None,
        external_cancel: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> FrozenArtifactRef:
        expected_digest = _require_digest(
            expected_sha256,
            field="expected file sha256",
        )
        if (
            isinstance(expected_size, bool)
            or not isinstance(expected_size, int)
            or not 0 < expected_size <= _MAX_ARTIFACT_BYTES
        ):
            raise GeneratedArtifactFreezeError(
                "expected file size is outside its bound"
            )
        source = Path(path)
        descriptor = os.open(
            source,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        chunks: list[bytes] = []
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size != expected_size
                or (
                    hasattr(os, "geteuid")
                    and before.st_uid != os.geteuid()
                )
            ):
                raise GeneratedArtifactFreezeError(
                    "artifact file identity is invalid"
                )
            remaining = expected_size
            while remaining:
                _check_interruption(cancellation, external_cancel, deadline)
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            after = os.fstat(descriptor)
            at_path = os.stat(source, follow_symlinks=False)
        finally:
            os.close(descriptor)
        identity = (
            before.st_dev,
            before.st_ino,
            before.st_mode,
            before.st_nlink,
            before.st_uid,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        )
        if identity != (
            after.st_dev,
            after.st_ino,
            after.st_mode,
            after.st_nlink,
            after.st_uid,
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ) or identity != (
            at_path.st_dev,
            at_path.st_ino,
            at_path.st_mode,
            at_path.st_nlink,
            at_path.st_uid,
            at_path.st_size,
            at_path.st_mtime_ns,
            at_path.st_ctime_ns,
        ):
            raise GeneratedArtifactFreezeError(
                "artifact file changed while it was frozen"
            )
        data = b"".join(chunks)
        if len(data) != expected_size or _digest(data) != expected_digest:
            raise GeneratedArtifactFreezeError(
                "artifact file does not match its expected binding"
            )
        return self.freeze_bytes(
            data,
            expected_sha256=expected_digest,
            cancellation=cancellation,
            external_cancel=external_cancel,
            deadline=deadline,
        )

    def read_bytes(self, ref: FrozenArtifactRef) -> bytes:
        if not isinstance(ref, FrozenArtifactRef):
            raise TypeError("frozen artifact reference is invalid")
        directory = self._object_directory(ref.sha256)
        self._require_private_directory(directory, writable=False)
        path = directory / "content.bin"
        descriptor = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
        )
        chunks: list[bytes] = []
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) & 0o222
                or before.st_size != ref.size_bytes
                or (
                    hasattr(os, "geteuid")
                    and before.st_uid != os.geteuid()
                )
            ):
                raise GeneratedArtifactFreezeError(
                    "frozen artifact identity is invalid"
                )
            remaining = ref.size_bytes
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            after = os.fstat(descriptor)
            at_path = os.stat(path, follow_symlinks=False)
        except OSError as exc:
            raise GeneratedArtifactFreezeError(
                "frozen artifact is unavailable"
            ) from exc
        finally:
            os.close(descriptor)
        data = b"".join(chunks)
        if (
            len(data) != ref.size_bytes
            or _digest(data) != ref.sha256
            or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or (before.st_dev, before.st_ino, before.st_size)
            != (at_path.st_dev, at_path.st_ino, at_path.st_size)
        ):
            raise GeneratedArtifactFreezeError(
                "frozen artifact failed immutable validation"
            )
        return data

    def is_valid(self, ref: FrozenArtifactRef) -> bool:
        try:
            self.read_bytes(ref)
        except (GeneratedArtifactFreezeError, OSError):
            return False
        return True


@dataclass(frozen=True, slots=True)
class GeneratedArtifactFreezeIdentity:
    tool_hash: str
    policy_hash: str
    prompt_hash: str
    plugin_hash: str

    def __post_init__(self) -> None:
        for name in ("tool_hash", "policy_hash", "prompt_hash", "plugin_hash"):
            _require_digest(getattr(self, name), field=name)


@dataclass(frozen=True, slots=True)
class FrozenGeneratedArtifacts:
    source: FrozenArtifactRef
    step: FrozenArtifactRef
    stl: FrozenArtifactRef
    bundle_sha256: str
    graph_hash: str
    root_hash: str
    executed_nodes: tuple[str, ...]
    reused_nodes: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("bundle_sha256", "graph_hash", "root_hash"):
            _require_digest(getattr(self, name), field=name)

    def provenance(self) -> dict[str, object]:
        return {
            "bundle_sha256": self.bundle_sha256,
            "executed_nodes": list(self.executed_nodes),
            "graph_hash": self.graph_hash,
            "reused_nodes": list(self.reused_nodes),
            "root_hash": self.root_hash,
            "source": self.source.to_mapping(),
            "step": self.step.to_mapping(),
            "stl": self.stl.to_mapping(),
        }


def _receipt(kind: str, ref: FrozenArtifactRef) -> bytes:
    return _canonical(
        {
            "artifact": ref.to_mapping(),
            "kind": kind,
            "schema_version": 1,
        }
    )


def _parse_receipt(
    payload: bytes,
    *,
    expected_kind: str,
) -> FrozenArtifactRef:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GeneratedArtifactFreezeError(
            "artifact-freeze receipt is unreadable"
        ) from exc
    if (
        not isinstance(value, dict)
        or set(value) != {"artifact", "kind", "schema_version"}
        or value["schema_version"] != 1
        or value["kind"] != expected_kind
        or not isinstance(value["artifact"], Mapping)
    ):
        raise GeneratedArtifactFreezeError(
            "artifact-freeze receipt has an invalid shape"
        )
    return FrozenArtifactRef.from_mapping(value["artifact"])


class _FreezeNodeExecutor:
    def __init__(
        self,
        store: OwnerPrivateArtifactStore,
        *,
        source: bytes,
        step_path: Path,
        stl_path: Path,
        external_cancel: Callable[[], bool] | None,
        deadline: float | None,
    ) -> None:
        self.store = store
        self.source = source
        self.paths = {_STEP_NODE: step_path, _STL_NODE: stl_path}
        self.external_cancel = external_cancel
        self.deadline = deadline

    def execute(
        self,
        node: EngineeringNodeSpec,
        *,
        dependency_results: Mapping[str, EngineeringNodeResult],
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes:
        del scratch_dir
        _check_interruption(cancellation, self.external_cancel, self.deadline)
        if node.node_id == _SOURCE_NODE:
            if dependency_results:
                raise GeneratedArtifactFreezeError(
                    "source freeze node cannot have dependencies"
                )
            ref = self.store.freeze_bytes(
                self.source,
                expected_sha256=node.inputs["expected_sha256"],
                cancellation=cancellation,
                external_cancel=self.external_cancel,
                deadline=self.deadline,
            )
            return _receipt("source", ref)
        if node.node_id in {_STEP_NODE, _STL_NODE}:
            if dependency_results:
                raise GeneratedArtifactFreezeError(
                    "artifact freeze leaf cannot have dependencies"
                )
            kind = node.node_id.removeprefix("freeze.")
            ref = self.store.freeze_file(
                self.paths[node.node_id],
                expected_sha256=node.inputs["expected_sha256"],
                expected_size=node.inputs["expected_size"],
                cancellation=cancellation,
                external_cancel=self.external_cancel,
                deadline=self.deadline,
            )
            return _receipt(kind, ref)
        if node.node_id != _BUNDLE_NODE:
            raise GeneratedArtifactFreezeError(
                f"unknown artifact-freeze node {node.node_id!r}"
            )
        return _bundle_receipt(dependency_results)


def _bundle_receipt(
    dependencies: Mapping[str, EngineeringNodeResult],
) -> bytes:
    if set(dependencies) != set(_LEAF_NODES):
        raise GeneratedArtifactFreezeError(
            "artifact-freeze bundle dependencies are incomplete"
        )
    artifacts: dict[str, object] = {}
    for node_id in _LEAF_NODES:
        result = dependencies[node_id]
        if (
            result.status is not EngineeringNodeStatus.PASS
            or result.output is None
        ):
            raise GeneratedArtifactFreezeError(
                "artifact-freeze bundle requires passing leaves"
            )
        kind = node_id.removeprefix("freeze.")
        artifacts[kind] = _parse_receipt(
            result.output,
            expected_kind=kind,
        ).to_mapping()
    return _canonical(
        {
            "artifacts": artifacts,
            "schema_version": 1,
        }
    )


class _FreezeCacheValidator:
    def __init__(
        self,
        store: OwnerPrivateArtifactStore,
        *,
        external_cancel: Callable[[], bool] | None,
        deadline: float | None,
    ) -> None:
        self.store = store
        self.external_cancel = external_cancel
        self.deadline = deadline

    def validate_cached_output(
        self,
        node: EngineeringNodeSpec,
        *,
        output: bytes,
        dependency_results: Mapping[str, EngineeringNodeResult],
        cancellation: CancellationToken,
    ) -> bool:
        _check_interruption(
            cancellation,
            self.external_cancel,
            self.deadline,
        )
        if node.node_id == _BUNDLE_NODE:
            return output == _bundle_receipt(dependency_results)
        if node.node_id not in _LEAF_NODES or dependency_results:
            return False
        kind = node.node_id.removeprefix("freeze.")
        ref = _parse_receipt(output, expected_kind=kind)
        return (
            ref.sha256 == node.inputs["expected_sha256"]
            and ref.size_bytes == node.inputs["expected_size"]
            and self.store.is_valid(ref)
        )


class GeneratedArtifactFreezeGraph:
    """Freeze live source/STEP/STL before any workspace artifact mutation."""

    def __init__(
        self,
        root: str | Path,
        store: OwnerPrivateArtifactStore,
        identity: GeneratedArtifactFreezeIdentity,
    ) -> None:
        self.root = Path(root)
        self.store = store
        self.identity = identity

    def freeze(
        self,
        *,
        request_sha256: str,
        logical_source_path: str,
        source: bytes,
        step_path: str | Path,
        step_sha256: str,
        step_size: int,
        stl_path: str | Path,
        stl_sha256: str,
        stl_size: int,
        canonical_facts_sha256: str,
        external_cancel: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> FrozenGeneratedArtifacts:
        request_digest = _require_digest(
            request_sha256,
            field="request sha256",
        )
        facts_digest = _require_digest(
            canonical_facts_sha256,
            field="canonical facts sha256",
        )
        if (
            not isinstance(logical_source_path, str)
            or not logical_source_path.startswith("source/")
            or "\x00" in logical_source_path
        ):
            raise GeneratedArtifactFreezeError(
                "logical source path is invalid"
            )
        if (
            deadline is not None
            and (
                isinstance(deadline, bool)
                or not isinstance(deadline, (int, float))
                or not math.isfinite(float(deadline))
            )
        ):
            raise GeneratedArtifactFreezeError(
                "artifact-freeze deadline is invalid"
            )
        source_digest = _digest(source)
        identity = self.identity
        common = {
            "canonical_facts_sha256": facts_digest,
            "logical_source_path": logical_source_path,
            "request_sha256": request_digest,
            "schema_version": 1,
        }
        nodes = (
            EngineeringNodeSpec(
                node_id=_SOURCE_NODE,
                tool_hash=identity.tool_hash,
                policy_hash=identity.policy_hash,
                prompt_hash=identity.prompt_hash,
                plugin_hash=identity.plugin_hash,
                inputs={
                    **common,
                    "expected_sha256": source_digest,
                    "expected_size": len(source),
                    "kind": "source",
                },
            ),
            EngineeringNodeSpec(
                node_id=_STEP_NODE,
                tool_hash=identity.tool_hash,
                policy_hash=identity.policy_hash,
                prompt_hash=identity.prompt_hash,
                plugin_hash=identity.plugin_hash,
                inputs={
                    **common,
                    "expected_sha256": _require_digest(
                        step_sha256,
                        field="STEP sha256",
                    ),
                    "expected_size": step_size,
                    "kind": "step",
                },
            ),
            EngineeringNodeSpec(
                node_id=_STL_NODE,
                tool_hash=identity.tool_hash,
                policy_hash=identity.policy_hash,
                prompt_hash=identity.prompt_hash,
                plugin_hash=identity.plugin_hash,
                inputs={
                    **common,
                    "expected_sha256": _require_digest(
                        stl_sha256,
                        field="STL sha256",
                    ),
                    "expected_size": stl_size,
                    "kind": "stl",
                },
            ),
            EngineeringNodeSpec(
                node_id=_BUNDLE_NODE,
                tool_hash=identity.tool_hash,
                policy_hash=identity.policy_hash,
                prompt_hash=identity.prompt_hash,
                plugin_hash=identity.plugin_hash,
                dependencies=_LEAF_NODES,
                inputs=common,
            ),
        )
        token = CancellationToken()
        _check_interruption(token, external_cancel, deadline)
        executor = _FreezeNodeExecutor(
            self.store,
            source=source,
            step_path=Path(step_path),
            stl_path=Path(stl_path),
            external_cancel=external_cancel,
            deadline=None if deadline is None else float(deadline),
        )
        result = EngineeringExecutionGraph(
            self.root,
            executor,
            max_workers=3,
            checkpoint_path=self.root / "checkpoints" / "artifact-freeze.json",
            cache_validator=_FreezeCacheValidator(
                self.store,
                external_cancel=external_cancel,
                deadline=None if deadline is None else float(deadline),
            ),
        ).run(nodes, cancellation=token)
        _check_interruption(token, external_cancel, deadline)
        if result.status is not EngineeringNodeStatus.PASS:
            failures = ",".join(
                f"{item.node_id}:{item.status.value}/{item.error_type or 'unknown'}"
                for item in result.node_results
                if item.status is not EngineeringNodeStatus.PASS
            )
            raise GeneratedArtifactFreezeError(
                "artifact-freeze graph did not pass: " + failures
            )
        refs = {
            node_id.removeprefix("freeze."): _parse_receipt(
                result.result_for(node_id).output or b"",
                expected_kind=node_id.removeprefix("freeze."),
            )
            for node_id in _LEAF_NODES
        }
        for ref in refs.values():
            _check_interruption(token, external_cancel, deadline)
            self.store.read_bytes(ref)
            _check_interruption(token, external_cancel, deadline)
        bundle = result.result_for(_BUNDLE_NODE)
        if bundle.output is None:
            raise GeneratedArtifactFreezeError(
                "artifact-freeze bundle output is missing"
            )
        _check_interruption(token, external_cancel, deadline)
        return FrozenGeneratedArtifacts(
            source=refs["source"],
            step=refs["step"],
            stl=refs["stl"],
            bundle_sha256=_digest(bundle.output),
            graph_hash=result.graph_hash,
            root_hash=result.root_hash,
            executed_nodes=result.executed_nodes,
            reused_nodes=result.reused_nodes,
        )


__all__: Sequence[str] = (
    "FrozenArtifactRef",
    "FrozenGeneratedArtifacts",
    "GeneratedArtifactFreezeError",
    "GeneratedArtifactFreezeGraph",
    "GeneratedArtifactFreezeIdentity",
    "OwnerPrivateArtifactStore",
)
