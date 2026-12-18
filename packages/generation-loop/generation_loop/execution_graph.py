"""Deterministic concurrent execution for provider-free engineering DAGs.

The graph runner intentionally has no model-provider dependency.  Callers supply
an executor that receives immutable dependency results and a node-private scratch
directory.  Successful bytes are cached only under a key that binds every input
which may change engineering behavior.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import heapq
import json
import math
import os
import re
import secrets
import stat
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence

try:
    import fcntl
except ImportError:  # pragma: no cover - execution graph is POSIX-only
    fcntl = None  # type: ignore[assignment]


_NODE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_DIRECTORY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_FILE_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_LEASED_RUN_PREFIX = "run-l1-"


def _require_descriptor_primitives() -> None:
    required = {"open", "mkdir", "rename", "stat", "unlink", "rmdir"}
    supported = {
        function.__name__
        for function in os.supports_dir_fd
        if getattr(function, "__name__", None)
    }
    if (
        not required <= supported
        or not getattr(os, "O_DIRECTORY", 0)
        or not getattr(os, "O_NOFOLLOW", 0)
        or fcntl is None
    ):
        raise ExecutionGraphError(
            "execution graph requires non-following descriptor-relative filesystem operations"
        )


def _require_private_directory(
    descriptor: int,
    *,
    label: str,
    require_writable: bool = True,
) -> os.stat_result:
    info = os.fstat(descriptor)
    mode = stat.S_IMODE(info.st_mode)
    if (
        not stat.S_ISDIR(info.st_mode)
        or mode & 0o077
        or not mode & stat.S_IRUSR
        or (require_writable and not mode & stat.S_IWUSR)
        or not mode & stat.S_IXUSR
        or (
            hasattr(os, "geteuid")
            and info.st_uid != os.geteuid()
        )
    ):
        raise ExecutionGraphError(f"{label} must be an owner-private directory")
    return info


def _open_directory_tree(
    path: Path,
    *,
    create: bool,
) -> int:
    """Open one absolute directory without following any path component."""

    _require_descriptor_primitives()
    absolute = Path(os.path.abspath(os.fspath(path)))
    descriptor = os.open(os.path.sep, _DIRECTORY_FLAGS)
    try:
        parts = absolute.parts[1:]
        for index, component in enumerate(parts):
            if component in {"", ".", ".."}:
                raise ExecutionGraphError("execution graph path is invalid")
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            if index == len(parts) - 1:
                _require_private_directory(
                    descriptor,
                    label="execution graph root",
                )
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_relative_directory(
    root_descriptor: int,
    components: Sequence[str],
    *,
    create: bool,
    label: str,
) -> int:
    descriptor = os.dup(root_descriptor)
    try:
        for component in components:
            if (
                not component
                or component in {".", ".."}
                or os.path.sep in component
            ):
                raise ExecutionGraphError(f"{label} path is invalid")
            if create:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(component, _DIRECTORY_FLAGS, dir_fd=descriptor)
            _require_private_directory(child, label=label)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _freeze_json(value: Any, *, location: str = "inputs") -> Any:
    """Copy JSON-compatible data into recursively immutable containers."""

    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{location} contains a non-finite number")
        return 0.0 if value == 0.0 else value
    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for key, child in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{location} object keys must be strings")
            frozen[key] = _freeze_json(child, location=f"{location}.{key}")
        return MappingProxyType(dict(sorted(frozen.items())))
    if isinstance(value, (list, tuple)):
        return tuple(
            _freeze_json(child, location=f"{location}[{index}]")
            for index, child in enumerate(value)
        )
    raise TypeError(f"{location} contains unsupported value type {type(value).__name__}")


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw_json(child) for child in value]
    return value


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        _thaw_json(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _content_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _bytes_hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _require_digest(name: str, value: str) -> None:
    if not isinstance(value, str) or _DIGEST_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


class EngineeringNodeStatus(StrEnum):
    """Terminal state for one engineering execution node."""

    PASS = "pass"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    SUPPRESSED = "suppressed"


class ExecutionGraphError(ValueError):
    """Raised when an execution plan or persisted checkpoint is invalid."""


class ExecutionCancelled(Exception):
    """Raised by an executor after observing cooperative cancellation."""


class CancellationToken:
    """Thread-safe cooperative cancellation shared by one graph run."""

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def requested(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    def raise_if_requested(self) -> None:
        if self.requested:
            raise ExecutionCancelled("engineering execution was cancelled")


@dataclass(frozen=True, slots=True)
class EngineeringNodeSpec:
    """Immutable inputs and governed implementation identities for one node."""

    node_id: str
    tool_hash: str
    policy_hash: str
    prompt_hash: str
    plugin_hash: str
    dependencies: tuple[str, ...] = ()
    inputs: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if _NODE_ID_PATTERN.fullmatch(self.node_id) is None or self.node_id in {".", ".."}:
            raise ValueError(
                "node_id must be a path-safe identifier containing at most 128 characters"
            )
        for name in ("tool_hash", "policy_hash", "prompt_hash", "plugin_hash"):
            _require_digest(name, getattr(self, name))
        if not isinstance(self.inputs, Mapping):
            raise TypeError("inputs must be a JSON object")
        dependencies = tuple(self.dependencies)
        if len(dependencies) != len(set(dependencies)):
            raise ValueError(f"node {self.node_id!r} declares duplicate dependencies")
        for dependency in dependencies:
            if _NODE_ID_PATTERN.fullmatch(dependency) is None or dependency in {".", ".."}:
                raise ValueError(f"node {self.node_id!r} has an invalid dependency id")
        object.__setattr__(self, "dependencies", tuple(sorted(dependencies)))
        object.__setattr__(self, "inputs", _freeze_json(self.inputs))

    @property
    def specification_hash(self) -> str:
        return _content_hash(self._identity_record())

    def _identity_record(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "dependencies": list(self.dependencies),
            "inputs": self.inputs,
            "tool_hash": self.tool_hash,
            "policy_hash": self.policy_hash,
            "prompt_hash": self.prompt_hash,
            "plugin_hash": self.plugin_hash,
        }


@dataclass(frozen=True, slots=True)
class EngineeringNodeResult:
    """Immutable terminal result for one node."""

    node_id: str
    status: EngineeringNodeStatus
    cache_key: str
    output_hash: str
    output: bytes | None = None
    reused: bool = False
    error_type: str | None = None

    def __post_init__(self) -> None:
        if _NODE_ID_PATTERN.fullmatch(self.node_id) is None or self.node_id in {".", ".."}:
            raise ValueError("node result contains an invalid node id")
        if not isinstance(self.status, EngineeringNodeStatus):
            raise TypeError("status must be an EngineeringNodeStatus")
        if not isinstance(self.reused, bool):
            raise TypeError("reused must be a boolean")
        _require_digest("cache_key", self.cache_key)
        _require_digest("output_hash", self.output_hash)
        if self.status == EngineeringNodeStatus.PASS:
            if not isinstance(self.output, bytes):
                raise ValueError("passing node results must contain immutable output bytes")
            if _bytes_hash(self.output) != self.output_hash:
                raise ValueError("passing node output does not match output_hash")
            if self.error_type is not None:
                raise ValueError("passing node results cannot contain an error type")
        else:
            if self.output is not None:
                raise ValueError("non-passing node results cannot contain output bytes")
            if self.reused:
                raise ValueError("only passing node results may be reused")

    @property
    def result_hash(self) -> str:
        """Stable identity excluding whether the value came from cache."""

        return _content_hash(
            {
                "node_id": self.node_id,
                "status": self.status.value,
                "cache_key": self.cache_key,
                "output_hash": self.output_hash,
                "error_type": self.error_type,
            }
        )


@dataclass(frozen=True, slots=True)
class EngineeringGraphResult:
    """Order-independent immutable result of a complete graph run."""

    graph_hash: str
    root_hash: str
    node_results: tuple[EngineeringNodeResult, ...]
    checkpoint_path: Path

    def __post_init__(self) -> None:
        _require_digest("graph_hash", self.graph_hash)
        _require_digest("root_hash", self.root_hash)
        ordered = tuple(sorted(self.node_results, key=lambda result: result.node_id))
        if len({result.node_id for result in ordered}) != len(ordered):
            raise ValueError("graph results contain duplicate node ids")
        object.__setattr__(self, "node_results", ordered)

    @property
    def status(self) -> EngineeringNodeStatus:
        statuses = {result.status for result in self.node_results}
        if EngineeringNodeStatus.FAILURE in statuses:
            return EngineeringNodeStatus.FAILURE
        if EngineeringNodeStatus.CANCELLED in statuses:
            return EngineeringNodeStatus.CANCELLED
        if EngineeringNodeStatus.SUPPRESSED in statuses:
            return EngineeringNodeStatus.SUPPRESSED
        return EngineeringNodeStatus.PASS

    @property
    def results_by_node(self) -> Mapping[str, EngineeringNodeResult]:
        return MappingProxyType({result.node_id: result for result in self.node_results})

    @property
    def reused_nodes(self) -> tuple[str, ...]:
        return tuple(result.node_id for result in self.node_results if result.reused)

    @property
    def executed_nodes(self) -> tuple[str, ...]:
        return tuple(
            result.node_id
            for result in self.node_results
            if result.status == EngineeringNodeStatus.PASS and not result.reused
        )

    def result_for(self, node_id: str) -> EngineeringNodeResult:
        for result in self.node_results:
            if result.node_id == node_id:
                return result
        raise KeyError(node_id)


class EngineeringNodeExecutor(Protocol):
    """Implementation supplied by a governed tool adapter."""

    def execute(
        self,
        node: EngineeringNodeSpec,
        *,
        dependency_results: Mapping[str, EngineeringNodeResult],
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes: ...


class EngineeringCacheValidator(Protocol):
    """Semantic validation applied before a cached node output is reused."""

    def validate_cached_output(
        self,
        node: EngineeringNodeSpec,
        *,
        output: bytes,
        dependency_results: Mapping[str, EngineeringNodeResult],
        cancellation: CancellationToken,
    ) -> bool: ...


class EngineeringCheckpointStore(Protocol):
    """Transport for immutable execution checkpoint payloads.

    The checkpoint path is a graph-scoped logical identifier.  Implementations may
    persist the payload in a governed workspace, database, or another durable store;
    they do not need to access the filesystem path directly.
    """

    def load_checkpoint(self, *, checkpoint_path: Path) -> bytes | None:
        """Return the latest checkpoint payload, or ``None`` when none exists."""

        ...

    def save_checkpoint(self, *, checkpoint_path: Path, payload: bytes) -> None:
        """Durably replace the checkpoint with ``payload``."""

        ...


class _FilesystemEngineeringCheckpointStore:
    """Descriptor-anchored atomic filesystem checkpoint transport."""

    MAX_CHECKPOINT_BYTES = 320 * 1024 * 1024

    def __init__(self, root: Path, checkpoint_path: Path) -> None:
        self.root = Path(os.path.abspath(os.fspath(root)))
        absolute_checkpoint = Path(
            os.path.abspath(os.fspath(checkpoint_path))
        )
        try:
            relative = absolute_checkpoint.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(
                "checkpoint_path must remain inside the execution graph root"
            ) from exc
        if (
            not relative.parts
            or any(part in {"", ".", ".."} for part in relative.parts)
        ):
            raise ValueError("checkpoint_path must name a file beneath the graph root")
        self.checkpoint_path = absolute_checkpoint
        self._parent_components = relative.parts[:-1]
        self._leaf_name = relative.parts[-1]
        self._root_identity: tuple[int, int] | None = None

    def bind_root(self, root_info: os.stat_result) -> None:
        self._root_identity = (root_info.st_dev, root_info.st_ino)

    def _open_root(self) -> int:
        if self._root_identity is None:
            raise ExecutionGraphError("execution checkpoint root is not bound")
        descriptor = _open_directory_tree(self.root, create=False)
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != self._root_identity:
            os.close(descriptor)
            raise ExecutionGraphError(
                "execution graph root changed during checkpoint access"
            )
        return descriptor

    @staticmethod
    def _validate_checkpoint_file(
        info: os.stat_result,
        *,
        label: str,
    ) -> None:
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
            or (
                hasattr(os, "geteuid")
                and info.st_uid != os.geteuid()
            )
            or not 0 <= info.st_size
            <= _FilesystemEngineeringCheckpointStore.MAX_CHECKPOINT_BYTES
        ):
            raise ExecutionGraphError(f"{label} is not an owner-private regular file")

    def load_checkpoint(self, *, checkpoint_path: Path) -> bytes | None:
        if Path(os.path.abspath(os.fspath(checkpoint_path))) != self.checkpoint_path:
            raise ExecutionGraphError("execution checkpoint logical path changed")
        root_descriptor = self._open_root()
        parent_descriptor = -1
        descriptor = -1
        try:
            try:
                parent_descriptor = _open_relative_directory(
                    root_descriptor,
                    self._parent_components,
                    create=False,
                    label="execution checkpoint directory",
                )
            except FileNotFoundError:
                return None
            try:
                descriptor = os.open(
                    self._leaf_name,
                    _FILE_READ_FLAGS,
                    dir_fd=parent_descriptor,
                )
            except FileNotFoundError:
                return None
            before = os.fstat(descriptor)
            self._validate_checkpoint_file(
                before,
                label="execution checkpoint",
            )
            remaining = self.MAX_CHECKPOINT_BYTES + 1
            chunks: list[bytes] = []
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            payload = b"".join(chunks)
            after = os.fstat(descriptor)
            at_path = os.stat(
                self._leaf_name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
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
            if (
                len(payload) != before.st_size
                or identity
                != (
                    after.st_dev,
                    after.st_ino,
                    after.st_mode,
                    after.st_nlink,
                    after.st_uid,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                )
                or identity
                != (
                    at_path.st_dev,
                    at_path.st_ino,
                    at_path.st_mode,
                    at_path.st_nlink,
                    at_path.st_uid,
                    at_path.st_size,
                    at_path.st_mtime_ns,
                    at_path.st_ctime_ns,
                )
            ):
                raise ExecutionGraphError(
                    "execution checkpoint changed while it was read"
                )
            return payload
        except OSError as exc:
            raise ExecutionGraphError(
                "execution checkpoint could not be read safely"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            if parent_descriptor >= 0:
                os.close(parent_descriptor)
            os.close(root_descriptor)

    def save_checkpoint(self, *, checkpoint_path: Path, payload: bytes) -> None:
        if Path(os.path.abspath(os.fspath(checkpoint_path))) != self.checkpoint_path:
            raise ExecutionGraphError("execution checkpoint logical path changed")
        if type(payload) is not bytes or len(payload) > self.MAX_CHECKPOINT_BYTES:
            raise ExecutionGraphError("execution checkpoint payload exceeds its bound")
        root_descriptor = self._open_root()
        parent_descriptor = -1
        descriptor = -1
        installed_descriptor = -1
        temporary_name: str | None = None
        try:
            parent_descriptor = _open_relative_directory(
                root_descriptor,
                self._parent_components,
                create=True,
                label="execution checkpoint directory",
            )
            try:
                existing = os.stat(
                    self._leaf_name,
                    dir_fd=parent_descriptor,
                    follow_symlinks=False,
                )
            except FileNotFoundError:
                existing = None
            if existing is not None:
                self._validate_checkpoint_file(
                    existing,
                    label="execution checkpoint",
                )
            for _attempt in range(128):
                candidate = (
                    f".{self._leaf_name}.{secrets.token_hex(12)}.tmp"
                )
                try:
                    descriptor = os.open(
                        candidate,
                        os.O_RDWR
                        | os.O_CREAT
                        | os.O_EXCL
                        | getattr(os, "O_CLOEXEC", 0)
                        | getattr(os, "O_NOFOLLOW", 0),
                        0o600,
                        dir_fd=parent_descriptor,
                    )
                    temporary_name = candidate
                    break
                except FileExistsError:
                    continue
            if descriptor < 0 or temporary_name is None:
                raise ExecutionGraphError(
                    "execution checkpoint temporary name budget was exhausted"
                )
            offset = 0
            while offset < len(payload):
                offset += os.write(descriptor, payload[offset : offset + 1024 * 1024])
            os.fchmod(descriptor, 0o600)
            os.fsync(descriptor)
            before_install = os.fstat(descriptor)
            os.replace(
                temporary_name,
                self._leaf_name,
                src_dir_fd=parent_descriptor,
                dst_dir_fd=parent_descriptor,
            )
            temporary_name = None
            installed_descriptor = os.open(
                self._leaf_name,
                _FILE_READ_FLAGS,
                dir_fd=parent_descriptor,
            )
            still_open = os.fstat(descriptor)
            installed = os.fstat(installed_descriptor)
            at_path = os.stat(
                self._leaf_name,
                dir_fd=parent_descriptor,
                follow_symlinks=False,
            )
            preinstall_identity = (
                before_install.st_dev,
                before_install.st_ino,
                before_install.st_mode,
                before_install.st_nlink,
                before_install.st_uid,
                before_install.st_size,
                before_install.st_mtime_ns,
            )
            installed_identity = (
                still_open.st_dev,
                still_open.st_ino,
                still_open.st_mode,
                still_open.st_nlink,
                still_open.st_uid,
                still_open.st_size,
                still_open.st_mtime_ns,
                still_open.st_ctime_ns,
            )
            if (
                preinstall_identity
                != installed_identity[:-1]
                or installed_identity
                != (
                    installed.st_dev,
                    installed.st_ino,
                    installed.st_mode,
                    installed.st_nlink,
                    installed.st_uid,
                    installed.st_size,
                    installed.st_mtime_ns,
                    installed.st_ctime_ns,
                )
                or installed_identity
                != (
                    at_path.st_dev,
                    at_path.st_ino,
                    at_path.st_mode,
                    at_path.st_nlink,
                    at_path.st_uid,
                    at_path.st_size,
                    at_path.st_mtime_ns,
                    at_path.st_ctime_ns,
                )
            ):
                raise ExecutionGraphError(
                    "installed execution checkpoint changed identity"
                )
            installed_payload = bytearray()
            while len(installed_payload) <= self.MAX_CHECKPOINT_BYTES:
                chunk = os.read(installed_descriptor, 1024 * 1024)
                if not chunk:
                    break
                installed_payload.extend(chunk)
            if bytes(installed_payload) != payload:
                raise ExecutionGraphError(
                    "installed execution checkpoint changed content"
                )
            os.fsync(parent_descriptor)
        except ExecutionGraphError:
            raise
        except OSError as exc:
            raise ExecutionGraphError(
                "execution checkpoint could not be saved safely"
            ) from exc
        finally:
            if installed_descriptor >= 0:
                os.close(installed_descriptor)
            if descriptor >= 0:
                if temporary_name is not None and parent_descriptor >= 0:
                    with contextlib.suppress(OSError):
                        at_path = os.stat(
                            temporary_name,
                            dir_fd=parent_descriptor,
                            follow_symlinks=False,
                        )
                        opened = os.fstat(descriptor)
                        if (at_path.st_dev, at_path.st_ino) == (
                            opened.st_dev,
                            opened.st_ino,
                        ):
                            os.unlink(
                                temporary_name,
                                dir_fd=parent_descriptor,
                            )
                os.close(descriptor)
            if parent_descriptor >= 0:
                os.close(parent_descriptor)
            os.close(root_descriptor)


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    node_id: str
    output: bytes
    output_hash: str


class EngineeringExecutionGraph:
    """Execute an engineering DAG with deterministic caching and bounded workers."""

    CHECKPOINT_SCHEMA_VERSION = 1
    MAX_WORKERS = 32
    MAX_NODE_OUTPUT_BYTES = 64 * 1024 * 1024
    MAX_CACHE_BYTES = 256 * 1024 * 1024
    MAX_CACHE_ENTRIES = 1_024
    MAX_RETAINED_SCRATCH_RUNS = 8
    CANCELLATION_POLL_SECONDS = 0.05

    def __init__(
        self,
        root: str | Path,
        executor: EngineeringNodeExecutor,
        *,
        max_workers: int = 4,
        checkpoint_path: str | Path | None = None,
        checkpoint_store: EngineeringCheckpointStore | None = None,
        cache_validator: EngineeringCacheValidator | None = None,
    ):
        if isinstance(max_workers, bool) or not isinstance(max_workers, int):
            raise TypeError("max_workers must be an integer")
        if not 1 <= max_workers <= self.MAX_WORKERS:
            raise ValueError(f"max_workers must be between 1 and {self.MAX_WORKERS}")
        self.root = Path(os.path.abspath(os.fspath(Path(root))))
        self.executor = executor
        self.max_workers = max_workers
        self.checkpoint_path = Path(
            os.path.abspath(
                os.fspath(
                    Path(checkpoint_path)
                    if checkpoint_path is not None
                    else self.root / "checkpoints" / "execution-graph.json"
                )
            )
        )
        if not self.checkpoint_path.is_relative_to(self.root):
            raise ValueError("checkpoint_path must remain inside the execution graph root")
        self.checkpoint_store = (
            checkpoint_store
            if checkpoint_store is not None
            else _FilesystemEngineeringCheckpointStore(
                self.root,
                self.checkpoint_path,
            )
        )
        self.cache_validator = cache_validator

    def run(
        self,
        nodes: Sequence[EngineeringNodeSpec],
        *,
        cancellation: CancellationToken | None = None,
    ) -> EngineeringGraphResult:
        specs, dependents, graph_hash = self._validate_graph(nodes)
        token = cancellation or CancellationToken()
        filesystem_checkpoint = isinstance(
            self.checkpoint_store,
            _FilesystemEngineeringCheckpointStore,
        )
        cache = {} if filesystem_checkpoint else self._load_cache()
        try:
            root_descriptor = _open_directory_tree(self.root, create=True)
        except OSError as exc:
            raise ExecutionGraphError(
                "execution graph root could not be opened safely"
            ) from exc
        scratch_descriptor = -1
        run_descriptor = -1
        node_descriptors: dict[str, int] = {}
        scratch_root = self.root / "scratch"
        run_dir: Path | None = None
        scratch_lock_held = False
        try:
            root_info = _require_private_directory(
                root_descriptor,
                label="execution graph root",
            )
            if filesystem_checkpoint:
                self.checkpoint_store.bind_root(root_info)
                cache = self._load_cache()
            scratch_descriptor = _open_relative_directory(
                root_descriptor,
                ("scratch",),
                create=True,
                label="execution scratch root",
            )
            fcntl.flock(scratch_descriptor, fcntl.LOCK_EX)
            scratch_lock_held = True
            # Reclaim crash-abandoned lease-aware runs before allocating more
            # scratch space. Active runs retain their exclusive run leases.
            self._prune_scratch_runs(scratch_descriptor)
            for _attempt in range(128):
                run_name = (
                    f"{_LEASED_RUN_PREFIX}{graph_hash[:12]}-"
                    f"{secrets.token_hex(12)}"
                )
                try:
                    os.mkdir(
                        run_name,
                        mode=0o700,
                        dir_fd=scratch_descriptor,
                    )
                    break
                except FileExistsError:
                    continue
            else:
                raise ExecutionGraphError(
                    "execution scratch run name budget was exhausted"
                )
            run_descriptor = os.open(
                run_name,
                _DIRECTORY_FLAGS,
                dir_fd=scratch_descriptor,
            )
            _require_private_directory(
                run_descriptor,
                label="execution scratch run",
            )
            fcntl.flock(
                run_descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
            for node_id in sorted(specs):
                os.mkdir(
                    node_id,
                    mode=0o700,
                    dir_fd=run_descriptor,
                )
                node_descriptor = os.open(
                    node_id,
                    _DIRECTORY_FLAGS,
                    dir_fd=run_descriptor,
                )
                _require_private_directory(
                    node_descriptor,
                    label=f"scratch directory for node {node_id!r}",
                )
                node_descriptors[node_id] = node_descriptor
            os.fchmod(run_descriptor, 0o500)
            os.fsync(run_descriptor)
            run_dir = scratch_root / run_name
            fcntl.flock(scratch_descriptor, fcntl.LOCK_UN)
            scratch_lock_held = False
        except BaseException as exc:
            for node_descriptor in node_descriptors.values():
                os.close(node_descriptor)
            if scratch_lock_held:
                with contextlib.suppress(OSError):
                    fcntl.flock(scratch_descriptor, fcntl.LOCK_UN)
            if run_descriptor >= 0:
                os.close(run_descriptor)
            if scratch_descriptor >= 0:
                os.close(scratch_descriptor)
            os.close(root_descriptor)
            if isinstance(exc, OSError):
                raise ExecutionGraphError(
                    "execution scratch root could not be prepared safely"
                ) from exc
            raise
        if run_dir is None:
            raise AssertionError("execution scratch run was not created")

        results: dict[str, EngineeringNodeResult] = {}
        remaining = set(specs)
        ready = [node_id for node_id, spec in specs.items() if not spec.dependencies]
        heapq.heapify(ready)
        queued = set(ready)
        running: dict[
            Future[bytes],
            tuple[EngineeringNodeSpec, str],
        ] = {}
        running_ids: set[str] = set()

        try:
            pool = ThreadPoolExecutor(
                max_workers=self.max_workers,
                thread_name_prefix="engineering-dag",
            )
        except BaseException:
            for node_descriptor in node_descriptors.values():
                os.close(node_descriptor)
            os.close(run_descriptor)
            os.close(scratch_descriptor)
            os.close(root_descriptor)
            raise
        try:
            self._write_checkpoint(
                cache=cache,
                graph_hash=graph_hash,
                results=results,
                pending=remaining,
                cancellation_requested=token.requested,
            )
            while remaining:
                while ready:
                    node_id = heapq.heappop(ready)
                    queued.remove(node_id)
                    spec = specs[node_id]
                    dependency_results = {
                        dependency: results[dependency] for dependency in spec.dependencies
                    }
                    immutable_dependencies = MappingProxyType(dependency_results)
                    cache_key = self._cache_key(spec, dependency_results)

                    if any(
                        result.status != EngineeringNodeStatus.PASS
                        for result in dependency_results.values()
                    ):
                        result = self._terminal_result(
                            spec,
                            EngineeringNodeStatus.SUPPRESSED,
                            cache_key,
                            error_type="dependency_not_passed",
                        )
                        self._record_result(
                            result,
                            results=results,
                            remaining=remaining,
                            dependents=dependents,
                            specs=specs,
                            ready=ready,
                            queued=queued,
                            running_ids=running_ids,
                        )
                        self._write_checkpoint(
                            cache=cache,
                            graph_hash=graph_hash,
                            results=results,
                            pending=remaining,
                            cancellation_requested=token.requested,
                        )
                        continue

                    if token.requested:
                        result = self._terminal_result(
                            spec,
                            EngineeringNodeStatus.CANCELLED,
                            cache_key,
                            error_type="cancellation_requested",
                        )
                        self._record_result(
                            result,
                            results=results,
                            remaining=remaining,
                            dependents=dependents,
                            specs=specs,
                            ready=ready,
                            queued=queued,
                            running_ids=running_ids,
                        )
                        self._write_checkpoint(
                            cache=cache,
                            graph_hash=graph_hash,
                            results=results,
                            pending=remaining,
                            cancellation_requested=True,
                        )
                        continue

                    cached = cache.get(cache_key)
                    if cached is not None:
                        if cached.node_id != node_id:
                            raise ExecutionGraphError(
                                f"checkpoint cache key collision for node {node_id!r}"
                            )
                        cache_is_valid = True
                        if self.cache_validator is not None:
                            try:
                                cache_is_valid = (
                                    self.cache_validator.validate_cached_output(
                                        spec,
                                        output=cached.output,
                                        dependency_results=immutable_dependencies,
                                        cancellation=token,
                                    )
                                )
                                if not isinstance(cache_is_valid, bool):
                                    raise TypeError(
                                        "engineering cache validators must return a boolean"
                                    )
                            except ExecutionCancelled:
                                result = self._terminal_result(
                                    spec,
                                    EngineeringNodeStatus.CANCELLED,
                                    cache_key,
                                    error_type=ExecutionCancelled.__name__,
                                )
                                self._record_result(
                                    result,
                                    results=results,
                                    remaining=remaining,
                                    dependents=dependents,
                                    specs=specs,
                                    ready=ready,
                                    queued=queued,
                                    running_ids=running_ids,
                                )
                                self._write_checkpoint(
                                    cache=cache,
                                    graph_hash=graph_hash,
                                    results=results,
                                    pending=remaining,
                                    cancellation_requested=token.requested,
                                )
                                continue
                            except Exception as exc:
                                del cache[cache_key]
                                result = self._terminal_result(
                                    spec,
                                    EngineeringNodeStatus.FAILURE,
                                    cache_key,
                                    error_type=type(exc).__name__,
                                )
                                self._record_result(
                                    result,
                                    results=results,
                                    remaining=remaining,
                                    dependents=dependents,
                                    specs=specs,
                                    ready=ready,
                                    queued=queued,
                                    running_ids=running_ids,
                                )
                                self._write_checkpoint(
                                    cache=cache,
                                    graph_hash=graph_hash,
                                    results=results,
                                    pending=remaining,
                                    cancellation_requested=token.requested,
                                )
                                continue

                        if cache_is_valid:
                            result = EngineeringNodeResult(
                                node_id=node_id,
                                status=EngineeringNodeStatus.PASS,
                                cache_key=cache_key,
                                output_hash=cached.output_hash,
                                output=cached.output,
                                reused=True,
                            )
                            self._record_result(
                                result,
                                results=results,
                                remaining=remaining,
                                dependents=dependents,
                                specs=specs,
                                ready=ready,
                                queued=queued,
                                running_ids=running_ids,
                            )
                            self._write_checkpoint(
                                cache=cache,
                                graph_hash=graph_hash,
                                results=results,
                                pending=remaining,
                                cancellation_requested=token.requested,
                            )
                            continue
                        del cache[cache_key]

                    if len(running) >= self.max_workers:
                        heapq.heappush(ready, node_id)
                        queued.add(node_id)
                        break

                    scratch_dir = run_dir / node_id
                    future = pool.submit(
                        self._execute_with_pinned_scratch,
                        spec,
                        run_descriptor=run_descriptor,
                        node_descriptor=node_descriptors[node_id],
                        dependency_results=immutable_dependencies,
                        scratch_dir=scratch_dir,
                        cancellation=token,
                    )
                    running[future] = (spec, cache_key)
                    running_ids.add(node_id)

                if running:
                    completed, _not_done = wait(
                        running,
                        timeout=self.CANCELLATION_POLL_SECONDS,
                        return_when=FIRST_COMPLETED,
                    )
                    if token.requested:
                        completed_before_cancellation = set(completed)
                        live_futures = tuple(running)
                        for future in live_futures:
                            future.cancel()
                        wait(live_futures)
                        for future in sorted(
                            live_futures,
                            key=lambda item: running[item][0].node_id,
                        ):
                            spec, cache_key = running.pop(future)
                            running_ids.remove(spec.node_id)
                            if future in completed_before_cancellation:
                                try:
                                    output = future.result()
                                    if not isinstance(output, bytes):
                                        raise TypeError(
                                            "engineering node executors must "
                                            "return immutable bytes"
                                        )
                                    if len(output) > self.MAX_NODE_OUTPUT_BYTES:
                                        raise ValueError(
                                            "engineering node output exceeds "
                                            "its byte budget"
                                        )
                                    output_hash = _bytes_hash(output)
                                    result = EngineeringNodeResult(
                                        node_id=spec.node_id,
                                        status=EngineeringNodeStatus.PASS,
                                        cache_key=cache_key,
                                        output_hash=output_hash,
                                        output=output,
                                    )
                                    cache[cache_key] = _CacheEntry(
                                        node_id=spec.node_id,
                                        output=output,
                                        output_hash=output_hash,
                                    )
                                    self._prune_cache(
                                        cache,
                                        protected={cache_key},
                                    )
                                except ExecutionCancelled:
                                    result = self._terminal_result(
                                        spec,
                                        EngineeringNodeStatus.CANCELLED,
                                        cache_key,
                                        error_type=ExecutionCancelled.__name__,
                                    )
                                except Exception as exc:
                                    result = self._terminal_result(
                                        spec,
                                        EngineeringNodeStatus.FAILURE,
                                        cache_key,
                                        error_type=type(exc).__name__,
                                    )
                            else:
                                result = self._terminal_result(
                                    spec,
                                    EngineeringNodeStatus.CANCELLED,
                                    cache_key,
                                    error_type="cancellation_requested",
                                )
                            self._record_result(
                                result,
                                results=results,
                                remaining=remaining,
                                dependents=dependents,
                                specs=specs,
                                ready=ready,
                                queued=queued,
                                running_ids=running_ids,
                            )
                        self._write_checkpoint(
                            cache=cache,
                            graph_hash=graph_hash,
                            results=results,
                            pending=remaining,
                            cancellation_requested=True,
                        )
                        continue
                    if not completed:
                        continue
                    for future in sorted(
                        completed,
                        key=lambda item: running[item][0].node_id,
                    ):
                        spec, cache_key = running.pop(future)
                        running_ids.remove(spec.node_id)
                        try:
                            output = future.result()
                            if not isinstance(output, bytes):
                                raise TypeError(
                                    "engineering node executors must return immutable bytes"
                                )
                            if len(output) > self.MAX_NODE_OUTPUT_BYTES:
                                raise ValueError(
                                    "engineering node output exceeds its byte budget"
                                )
                            output_hash = _bytes_hash(output)
                            result = EngineeringNodeResult(
                                node_id=spec.node_id,
                                status=EngineeringNodeStatus.PASS,
                                cache_key=cache_key,
                                output_hash=output_hash,
                                output=output,
                            )
                            cache[cache_key] = _CacheEntry(
                                node_id=spec.node_id,
                                output=output,
                                output_hash=output_hash,
                            )
                            self._prune_cache(cache, protected={cache_key})
                        except ExecutionCancelled:
                            result = self._terminal_result(
                                spec,
                                EngineeringNodeStatus.CANCELLED,
                                cache_key,
                                error_type=ExecutionCancelled.__name__,
                            )
                        except Exception as exc:
                            result = self._terminal_result(
                                spec,
                                EngineeringNodeStatus.FAILURE,
                                cache_key,
                                error_type=type(exc).__name__,
                            )

                        self._record_result(
                            result,
                            results=results,
                            remaining=remaining,
                            dependents=dependents,
                            specs=specs,
                            ready=ready,
                            queued=queued,
                            running_ids=running_ids,
                        )
                        self._write_checkpoint(
                            cache=cache,
                            graph_hash=graph_hash,
                            results=results,
                            pending=remaining,
                            cancellation_requested=token.requested,
                        )
                    continue

                if not ready and remaining:
                    raise RuntimeError("execution graph scheduler reached an invalid deadlock")
        except BaseException:
            externally_cancelled = token.requested
            token.cancel()
            live_futures = tuple(running)
            for future in live_futures:
                future.cancel()
            wait(live_futures)
            with contextlib.suppress(Exception):
                self._write_checkpoint(
                    cache=cache,
                    graph_hash=graph_hash,
                    results=results,
                    pending=remaining,
                    cancellation_requested=externally_cancelled,
                    interrupted=True,
                )
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            for node_descriptor in node_descriptors.values():
                os.close(node_descriptor)
            node_descriptors.clear()
            completion_descriptor = -1
            try:
                os.fchmod(run_descriptor, 0o700)
                completion_descriptor = os.open(
                    ".complete",
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | getattr(os, "O_CLOEXEC", 0)
                    | getattr(os, "O_NOFOLLOW", 0),
                    0o400,
                    dir_fd=run_descriptor,
                )
                os.fsync(completion_descriptor)
                os.fsync(run_descriptor)
            except OSError:
                pass
            finally:
                if completion_descriptor >= 0:
                    os.close(completion_descriptor)
                try:
                    fcntl.flock(scratch_descriptor, fcntl.LOCK_EX)
                    scratch_lock_held = True
                    self._prune_scratch_runs(scratch_descriptor)
                finally:
                    if scratch_lock_held:
                        with contextlib.suppress(OSError):
                            fcntl.flock(
                                scratch_descriptor,
                                fcntl.LOCK_UN,
                            )
                        scratch_lock_held = False
                    os.close(run_descriptor)
                    os.close(scratch_descriptor)
                    os.close(root_descriptor)

        ordered_results = tuple(sorted(results.values(), key=lambda result: result.node_id))
        root_hash = self._root_hash(graph_hash, ordered_results)
        self._write_checkpoint(
            cache=cache,
            graph_hash=graph_hash,
            results=results,
            pending=set(),
            cancellation_requested=token.requested,
            root_hash=root_hash,
        )
        return EngineeringGraphResult(
            graph_hash=graph_hash,
            root_hash=root_hash,
            node_results=ordered_results,
            checkpoint_path=self.checkpoint_path,
        )

    @staticmethod
    def _assert_pinned_scratch(
        *,
        run_descriptor: int,
        node_descriptor: int,
        node_id: str,
        scratch_dir: Path,
    ) -> None:
        """Reject any pathname substitution around a pinned node directory."""

        opened_node = _require_private_directory(
            node_descriptor,
            label=f"scratch directory for node {node_id!r}",
        )
        opened_run = _require_private_directory(
            run_descriptor,
            label="execution scratch run",
            require_writable=False,
        )
        try:
            relative = os.stat(
                node_id,
                dir_fd=run_descriptor,
                follow_symlinks=False,
            )
            path_node = os.stat(scratch_dir, follow_symlinks=False)
            path_run = os.stat(scratch_dir.parent, follow_symlinks=False)
        except OSError as exc:
            raise ExecutionGraphError(
                f"scratch directory for node {node_id!r} is no longer reachable"
            ) from exc
        node_identity = (opened_node.st_dev, opened_node.st_ino)
        if (
            not stat.S_ISDIR(relative.st_mode)
            or not stat.S_ISDIR(path_node.st_mode)
            or (relative.st_dev, relative.st_ino) != node_identity
            or (path_node.st_dev, path_node.st_ino) != node_identity
            or (path_run.st_dev, path_run.st_ino)
            != (opened_run.st_dev, opened_run.st_ino)
        ):
            raise ExecutionGraphError(
                f"scratch directory for node {node_id!r} changed identity"
            )

    def _execute_with_pinned_scratch(
        self,
        node: EngineeringNodeSpec,
        *,
        run_descriptor: int,
        node_descriptor: int,
        dependency_results: Mapping[str, EngineeringNodeResult],
        scratch_dir: Path,
        cancellation: CancellationToken,
    ) -> bytes:
        self._assert_pinned_scratch(
            run_descriptor=run_descriptor,
            node_descriptor=node_descriptor,
            node_id=node.node_id,
            scratch_dir=scratch_dir,
        )
        try:
            output = self.executor.execute(
                node,
                dependency_results=dependency_results,
                scratch_dir=scratch_dir,
                cancellation=cancellation,
            )
        except BaseException:
            self._assert_pinned_scratch(
                run_descriptor=run_descriptor,
                node_descriptor=node_descriptor,
                node_id=node.node_id,
                scratch_dir=scratch_dir,
            )
            raise
        self._assert_pinned_scratch(
            run_descriptor=run_descriptor,
            node_descriptor=node_descriptor,
            node_id=node.node_id,
            scratch_dir=scratch_dir,
        )
        return output

    @classmethod
    def _validate_graph(
        cls,
        nodes: Sequence[EngineeringNodeSpec],
    ) -> tuple[
        dict[str, EngineeringNodeSpec],
        dict[str, tuple[str, ...]],
        str,
    ]:
        node_list = tuple(nodes)
        ids = [node.node_id for node in node_list]
        if len(ids) != len(set(ids)):
            raise ExecutionGraphError("execution graph contains duplicate node ids")
        specs = {node.node_id: node for node in node_list}
        missing = {
            dependency
            for node in node_list
            for dependency in node.dependencies
            if dependency not in specs
        }
        if missing:
            raise ExecutionGraphError(
                f"execution graph has missing dependencies: {sorted(missing)}"
            )

        dependents_mutable: dict[str, list[str]] = {node_id: [] for node_id in specs}
        indegree = {node_id: len(spec.dependencies) for node_id, spec in specs.items()}
        for spec in specs.values():
            for dependency in spec.dependencies:
                dependents_mutable[dependency].append(spec.node_id)
        ready = [node_id for node_id, count in indegree.items() if count == 0]
        heapq.heapify(ready)
        visited: list[str] = []
        while ready:
            node_id = heapq.heappop(ready)
            visited.append(node_id)
            for dependent in sorted(dependents_mutable[node_id]):
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    heapq.heappush(ready, dependent)
        if len(visited) != len(specs):
            cycle_nodes = sorted(node_id for node_id, count in indegree.items() if count)
            raise ExecutionGraphError(f"execution graph contains a cycle: {cycle_nodes}")

        dependents = {
            node_id: tuple(sorted(node_dependents))
            for node_id, node_dependents in dependents_mutable.items()
        }
        graph_hash = _content_hash(
            {
                "schema": "lattice-engineering-graph-v1",
                "nodes": [specs[node_id]._identity_record() for node_id in sorted(specs)],
            }
        )
        return specs, dependents, graph_hash

    @staticmethod
    def _cache_key(
        spec: EngineeringNodeSpec,
        dependency_results: Mapping[str, EngineeringNodeResult],
    ) -> str:
        return _content_hash(
            {
                "schema": "lattice-engineering-node-cache-key-v1",
                "node_id": spec.node_id,
                "inputs": spec.inputs,
                "tool_hash": spec.tool_hash,
                "policy_hash": spec.policy_hash,
                "prompt_hash": spec.prompt_hash,
                "plugin_hash": spec.plugin_hash,
                "dependencies": [
                    {
                        "node_id": node_id,
                        "status": dependency_results[node_id].status.value,
                        "output_hash": dependency_results[node_id].output_hash,
                    }
                    for node_id in sorted(dependency_results)
                ],
            }
        )

    @staticmethod
    def _terminal_result(
        spec: EngineeringNodeSpec,
        status: EngineeringNodeStatus,
        cache_key: str,
        *,
        error_type: str,
    ) -> EngineeringNodeResult:
        output_hash = _content_hash(
            {
                "schema": "lattice-engineering-terminal-result-v1",
                "node_id": spec.node_id,
                "status": status.value,
                "cache_key": cache_key,
                "error_type": error_type,
            }
        )
        return EngineeringNodeResult(
            node_id=spec.node_id,
            status=status,
            cache_key=cache_key,
            output_hash=output_hash,
            error_type=error_type,
        )

    @staticmethod
    def _record_result(
        result: EngineeringNodeResult,
        *,
        results: dict[str, EngineeringNodeResult],
        remaining: set[str],
        dependents: Mapping[str, tuple[str, ...]],
        specs: Mapping[str, EngineeringNodeSpec],
        ready: list[str],
        queued: set[str],
        running_ids: set[str],
    ) -> None:
        results[result.node_id] = result
        remaining.remove(result.node_id)
        for dependent in dependents[result.node_id]:
            if (
                dependent in remaining
                and dependent not in queued
                and dependent not in running_ids
                and all(dependency in results for dependency in specs[dependent].dependencies)
            ):
                heapq.heappush(ready, dependent)
                queued.add(dependent)

    @staticmethod
    def _root_hash(
        graph_hash: str,
        results: Sequence[EngineeringNodeResult],
    ) -> str:
        return _content_hash(
            {
                "schema": "lattice-engineering-graph-result-v1",
                "graph_hash": graph_hash,
                "nodes": [
                    {
                        "node_id": result.node_id,
                        "result_hash": result.result_hash,
                    }
                    for result in sorted(results, key=lambda item: item.node_id)
                ],
            }
        )

    def _load_cache(self) -> dict[str, _CacheEntry]:
        try:
            payload = self.checkpoint_store.load_checkpoint(
                checkpoint_path=self.checkpoint_path
            )
        except ExecutionGraphError:
            raise
        except Exception as exc:
            raise ExecutionGraphError("execution checkpoint is unreadable") from exc
        if payload is None:
            return {}
        if not isinstance(payload, bytes):
            raise ExecutionGraphError("execution checkpoint store must return immutable bytes")
        try:
            document = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExecutionGraphError("execution checkpoint is unreadable") from exc
        if not isinstance(document, dict):
            raise ExecutionGraphError("execution checkpoint must be a JSON object")
        if document.get("schema_version") != self.CHECKPOINT_SCHEMA_VERSION:
            raise ExecutionGraphError("unsupported execution checkpoint schema")
        raw_cache = document.get("cache")
        if not isinstance(raw_cache, dict):
            raise ExecutionGraphError("execution checkpoint cache must be an object")

        cache: dict[str, _CacheEntry] = {}
        total_bytes = 0
        for cache_key, raw_entry in raw_cache.items():
            if len(cache) >= self.MAX_CACHE_ENTRIES:
                raise ExecutionGraphError("execution checkpoint cache exceeds its entry budget")
            try:
                _require_digest("checkpoint cache key", cache_key)
            except ValueError as exc:
                raise ExecutionGraphError("execution checkpoint has an invalid cache key") from exc
            if not isinstance(raw_entry, dict):
                raise ExecutionGraphError("execution checkpoint cache entry must be an object")
            node_id = raw_entry.get("node_id")
            output_hash = raw_entry.get("output_hash")
            encoded_output = raw_entry.get("output_base64")
            if not isinstance(node_id, str) or _NODE_ID_PATTERN.fullmatch(node_id) is None:
                raise ExecutionGraphError("execution checkpoint contains an invalid node id")
            if not isinstance(output_hash, str):
                raise ExecutionGraphError("execution checkpoint output hash must be a string")
            try:
                _require_digest("checkpoint output_hash", output_hash)
            except ValueError as exc:
                raise ExecutionGraphError(
                    "execution checkpoint contains an invalid output hash"
                ) from exc
            if not isinstance(encoded_output, str):
                raise ExecutionGraphError("execution checkpoint output must be base64 text")
            try:
                output = base64.b64decode(encoded_output.encode("ascii"), validate=True)
            except (UnicodeEncodeError, ValueError) as exc:
                raise ExecutionGraphError("execution checkpoint output is invalid base64") from exc
            if _bytes_hash(output) != output_hash:
                raise ExecutionGraphError("execution checkpoint output hash verification failed")
            if len(output) > self.MAX_NODE_OUTPUT_BYTES:
                raise ExecutionGraphError(
                    "execution checkpoint output exceeds its node byte budget"
                )
            total_bytes += len(output)
            if total_bytes > self.MAX_CACHE_BYTES:
                raise ExecutionGraphError(
                    "execution checkpoint cache exceeds its total byte budget"
                )
            cache[cache_key] = _CacheEntry(
                node_id=node_id,
                output=output,
                output_hash=output_hash,
            )
        return cache

    def _write_checkpoint(
        self,
        *,
        cache: Mapping[str, _CacheEntry],
        graph_hash: str,
        results: Mapping[str, EngineeringNodeResult],
        pending: set[str],
        cancellation_requested: bool,
        root_hash: str | None = None,
        interrupted: bool = False,
    ) -> None:
        document = {
            "schema_version": self.CHECKPOINT_SCHEMA_VERSION,
            "cache": {
                cache_key: {
                    "node_id": entry.node_id,
                    "output_hash": entry.output_hash,
                    "output_base64": base64.b64encode(entry.output).decode("ascii"),
                }
                for cache_key, entry in sorted(cache.items())
            },
            "last_run": {
                "graph_hash": graph_hash,
                "root_hash": root_hash,
                "completed_nodes": sorted(results),
                "pending_nodes": sorted(pending),
                "blocked_nodes": sorted(
                    node_id
                    for node_id, result in results.items()
                    if result.status == EngineeringNodeStatus.SUPPRESSED
                ),
                "cancellation_requested": cancellation_requested,
                "interrupted": interrupted,
                "results": {
                    node_id: {
                        "status": result.status.value,
                        "cache_key": result.cache_key,
                        "output_hash": result.output_hash,
                        "error_type": result.error_type,
                    }
                    for node_id, result in sorted(results.items())
                },
            },
        }
        payload = json.dumps(document, indent=2, sort_keys=True).encode("utf-8")
        self.checkpoint_store.save_checkpoint(
            checkpoint_path=self.checkpoint_path,
            payload=payload,
        )

    def _prune_cache(
        self,
        cache: dict[str, _CacheEntry],
        *,
        protected: set[str],
    ) -> None:
        def total_bytes() -> int:
            return sum(len(entry.output) for entry in cache.values())

        while (
            len(cache) > self.MAX_CACHE_ENTRIES
            or total_bytes() > self.MAX_CACHE_BYTES
        ):
            removable = sorted(set(cache) - protected)
            if not removable:
                raise ExecutionGraphError("protected cache entries exceed cache budgets")
            del cache[removable[0]]

    @staticmethod
    def _try_acquire_run_lease(run_descriptor: int) -> bool:
        try:
            fcntl.flock(
                run_descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )
        except OSError as exc:
            if exc.errno in {errno.EACCES, errno.EAGAIN}:
                return False
            raise
        return True

    def _prune_scratch_runs(self, scratch_descriptor: int) -> None:
        completed_runs: list[tuple[int, str, tuple[int, int]]] = []
        abandoned_runs: list[tuple[int, str, tuple[int, int]]] = []
        active_runs = 0
        try:
            with os.scandir(scratch_descriptor) as entries:
                names = sorted(entry.name for entry in entries)
        except OSError:
            return
        for name in names:
            if not name.startswith("run-"):
                continue
            run_descriptor = -1
            try:
                at_path = os.stat(
                    name,
                    dir_fd=scratch_descriptor,
                    follow_symlinks=False,
                )
                if not stat.S_ISDIR(at_path.st_mode):
                    continue
                run_descriptor = os.open(
                    name,
                    _DIRECTORY_FLAGS,
                    dir_fd=scratch_descriptor,
                )
                opened = _require_private_directory(
                    run_descriptor,
                    label="execution scratch run",
                    require_writable=False,
                )
                if (opened.st_dev, opened.st_ino) != (
                    at_path.st_dev,
                    at_path.st_ino,
                ):
                    raise ExecutionGraphError(
                        "execution scratch run changed while it was opened"
                    )
                try:
                    completion = os.stat(
                        ".complete",
                        dir_fd=run_descriptor,
                        follow_symlinks=False,
                    )
                    completed = stat.S_ISREG(completion.st_mode)
                except FileNotFoundError:
                    completed = False
                lease_aware = name.startswith(_LEASED_RUN_PREFIX)
                if lease_aware:
                    if not self._try_acquire_run_lease(run_descriptor):
                        active_runs += 1
                        continue
                elif not completed:
                    # An older writer never held a lease, so an incomplete
                    # legacy directory cannot safely be classified abandoned.
                    continue
                target = completed_runs if completed else abandoned_runs
                target.append(
                    (
                        at_path.st_mtime_ns,
                        name,
                        (at_path.st_dev, at_path.st_ino),
                    )
                )
            except (FileNotFoundError, OSError, ExecutionGraphError):
                continue
            finally:
                if run_descriptor >= 0:
                    os.close(run_descriptor)
        completed_runs.sort(
            key=lambda item: (item[0], item[1]),
            reverse=True,
        )
        retained_completed = max(
            self.MAX_RETAINED_SCRATCH_RUNS - active_runs,
            0,
        )
        removal_candidates = [
            *abandoned_runs,
            *completed_runs[retained_completed:],
        ]
        for _modified, name, identity in removal_candidates:
            with contextlib.suppress(OSError, ExecutionGraphError):
                self._remove_owned_scratch_tree(
                    scratch_descriptor,
                    name=name,
                    expected_identity=identity,
                )

    @classmethod
    def _remove_owned_scratch_tree(
        cls,
        scratch_descriptor: int,
        *,
        name: str,
        expected_identity: tuple[int, int],
    ) -> None:
        if not name.startswith("run-") or os.path.sep in name:
            raise OSError("scratch cleanup target is outside the owned run root")
        run_descriptor = os.open(
            name,
            _DIRECTORY_FLAGS,
            dir_fd=scratch_descriptor,
        )
        try:
            opened = os.fstat(run_descriptor)
            if (opened.st_dev, opened.st_ino) != expected_identity:
                raise OSError("scratch cleanup target identity changed")
            if not cls._try_acquire_run_lease(run_descriptor):
                raise OSError("scratch cleanup target is still active")
            os.fchmod(run_descriptor, 0o700)
            cls._remove_scratch_directory(run_descriptor)
        finally:
            os.close(run_descriptor)
        at_path = os.stat(
            name,
            dir_fd=scratch_descriptor,
            follow_symlinks=False,
        )
        if (at_path.st_dev, at_path.st_ino) != expected_identity:
            raise OSError("scratch cleanup target changed before removal")
        os.rmdir(name, dir_fd=scratch_descriptor)

    @classmethod
    def _remove_scratch_directory(cls, descriptor: int) -> None:
        with os.scandir(descriptor) as entries:
            names = sorted(entry.name for entry in entries)
        for name in names:
            before = os.stat(
                name,
                dir_fd=descriptor,
                follow_symlinks=False,
            )
            identity = (before.st_dev, before.st_ino)
            if stat.S_ISDIR(before.st_mode):
                child_descriptor = os.open(
                    name,
                    _DIRECTORY_FLAGS,
                    dir_fd=descriptor,
                )
                try:
                    opened = os.fstat(child_descriptor)
                    if (opened.st_dev, opened.st_ino) != identity:
                        raise OSError(
                            "scratch directory changed while it was opened"
                        )
                    cls._remove_scratch_directory(child_descriptor)
                finally:
                    os.close(child_descriptor)
                at_path = os.stat(
                    name,
                    dir_fd=descriptor,
                    follow_symlinks=False,
                )
                if (at_path.st_dev, at_path.st_ino) != identity:
                    raise OSError(
                        "scratch directory changed before removal"
                    )
                os.rmdir(name, dir_fd=descriptor)
                continue
            if not (
                stat.S_ISREG(before.st_mode)
                or stat.S_ISLNK(before.st_mode)
            ):
                raise OSError("scratch run contains an unsupported path")
            at_path = os.stat(
                name,
                dir_fd=descriptor,
                follow_symlinks=False,
            )
            if (at_path.st_dev, at_path.st_ino) != identity:
                raise OSError("scratch file changed before removal")
            os.unlink(name, dir_fd=descriptor)
