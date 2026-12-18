"""Isolated filesystem staging for the split-verification compiler pipeline.

This module deliberately has a narrow job: it creates private workspaces, writes
or copies explicitly requested files into them, builds a redirected environment,
and removes the complete workspace afterward.  It never executes staged code.

The environment returned by :meth:`StagingManager.environment` redirects common
home, cache, and temporary paths.  That prevents accidental writes to a caller's
home directory by well-behaved tools; it is not an operating-system sandbox and
cannot stop a process from deliberately opening an absolute path.

Populate a stage before starting untrusted code, stop that code before cleanup,
and copy only trusted, immutable dependencies.  Those lifecycle preconditions
avoid same-user pathname races that portable filesystem permissions cannot stop.
Use an OS sandbox when code may deliberately attack its parent process or host.
"""

from __future__ import annotations

import atexit
import logging
import math
import numbers
import os
import re
import shutil
import stat
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Iterable, Mapping

LOGGER = logging.getLogger(__name__)

_DEFAULT_MAX_BYTES = 256 * 1024 * 1024
_DEFAULT_MAX_FILES = 4096
_DEFAULT_MAX_DIRECTORIES = 1024
_DEFAULT_MAX_FILE_BYTES = 64 * 1024 * 1024
_DEFAULT_MAX_DEPTH = 32
_UNSAFE_RUN_ID = re.compile(r"[^A-Za-z0-9_.-]+")
_REDIRECTED_ENVIRONMENT_KEYS = frozenset(
    {
        "HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "PYTHONPYCACHEPREFIX",
        "PYTHONNOUSERSITE",
        "LATTICE_STAGE_DIR",
        "LATTICE_STAGE_RUN_ID",
    }
)
_SCRUBBED_ENVIRONMENT_KEYS = frozenset(
    {
        "BASH_ENV",
        "CDPATH",
        "ENV",
        "GLOBIGNORE",
        "JAVA_TOOL_OPTIONS",
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "NODE_OPTIONS",
        "NODE_PATH",
        "PERL5LIB",
        "PERL5OPT",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "RUBYLIB",
        "RUBYOPT",
        "SHELLOPTS",
        "_JAVA_OPTIONS",
    }
)
_SAFE_DEFAULT_ENVIRONMENT_KEYS = frozenset(
    {
        "COMSPEC",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "PATHEXT",
        "SYSTEMROOT",
        "TERM",
        "TZ",
        "WINDIR",
    }
)


class StagingError(RuntimeError):
    """Base exception for staging failures."""


class StagingStateError(StagingError):
    """Raised when an operation is invalid for the manager's lifecycle state."""


class StagingSecurityError(StagingError):
    """Raised when a path or file type could escape the private stage."""


class StagingQuotaError(StagingError):
    """Raised before an operation would exceed a configured staging quota."""


class StagingCleanupError(StagingError):
    """Describes residue that remains after all cleanup attempts."""

    def __init__(self, stage_path: Path, errors: Iterable[str]) -> None:
        self.stage_path = stage_path
        self.errors = tuple(errors)
        detail = self.errors[-1] if self.errors else "unknown cleanup failure"
        super().__init__(f"failed to remove staging workspace {stage_path}: {detail}")


@dataclass(frozen=True)
class StagingLimits:
    """Application-level limits for files managed inside one workspace.

    These limits bound data copied or written through ``StagingManager``.  They
    are not a filesystem quota against an already-running external process.
    ``max_directories`` also bounds empty-directory inode consumption, while
    ``max_depth`` prevents adversarially deep trees. ``min_free_bytes``
    optionally preserves free space on the backing volume.
    """

    max_bytes: int = _DEFAULT_MAX_BYTES
    max_files: int = _DEFAULT_MAX_FILES
    max_directories: int = _DEFAULT_MAX_DIRECTORIES
    max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES
    max_depth: int = _DEFAULT_MAX_DEPTH
    min_free_bytes: int = 0

    def __post_init__(self) -> None:
        for name, value in (
            ("max_bytes", self.max_bytes),
            ("max_files", self.max_files),
            ("max_directories", self.max_directories),
            ("max_file_bytes", self.max_file_bytes),
            ("max_depth", self.max_depth),
            ("min_free_bytes", self.min_free_bytes),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.max_file_bytes > self.max_bytes:
            raise ValueError("max_file_bytes cannot exceed max_bytes")


@dataclass(frozen=True)
class CleanupReport:
    """Observable result of an idempotent cleanup request."""

    stage_path: Path | None
    removed: bool
    attempts: int
    errors: tuple[str, ...] = ()

    @property
    def error(self) -> StagingCleanupError | None:
        if self.removed or self.stage_path is None:
            return None
        return StagingCleanupError(self.stage_path, self.errors)


@dataclass(frozen=True)
class _SourceFile:
    path: Path
    relative_path: Path
    size: int
    device: int
    inode: int
    modified_ns: int
    changed_ns: int


@dataclass(frozen=True)
class _CopyPlan:
    source: Path
    source_is_directory: bool
    directories: tuple[Path, ...]
    files: tuple[_SourceFile, ...]

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.files)


class StagingManager:
    """Create, populate, redirect, and reliably remove one private workspace.

    A manager is one-shot: ``create`` is idempotent while its workspace is
    active, but a successfully cleaned manager cannot be reused.  Separate
    managers always receive different directories even when they share a run id.
    Mutation methods are intended for the setup phase, before untrusted code is
    started; cleanup is intended after that code has terminated.
    """

    def __init__(
        self,
        staging_root: str | os.PathLike[str],
        *,
        run_id: str | None = None,
        limits: StagingLimits | None = None,
        max_bytes: int | None = None,
        max_files: int | None = None,
        max_directories: int | None = None,
        max_file_bytes: int | None = None,
        max_depth: int | None = None,
        min_free_bytes: int | None = None,
        extra_environment: Mapping[str, str] | None = None,
        cleanup_attempts: int = 3,
        cleanup_retry_seconds: float = 0.02,
        raise_on_cleanup_error: bool = False,
    ) -> None:
        staging_root_text = os.fspath(staging_root)
        if not staging_root_text:
            raise ValueError("staging_root must not be empty")
        if isinstance(staging_root_text, str) and "\x00" in staging_root_text:
            raise ValueError("staging_root must not contain NUL bytes")
        if limits is not None and any(
            value is not None
            for value in (
                max_bytes,
                max_files,
                max_directories,
                max_file_bytes,
                max_depth,
                min_free_bytes,
            )
        ):
            raise ValueError("pass limits or individual quota values, not both")
        if limits is not None and not isinstance(limits, StagingLimits):
            raise TypeError("limits must be a StagingLimits instance")

        if limits is None:
            effective_max_bytes = (
                _DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
            )
            effective_max_files = (
                _DEFAULT_MAX_FILES if max_files is None else max_files
            )
            effective_max_directories = (
                _DEFAULT_MAX_DIRECTORIES
                if max_directories is None
                else max_directories
            )
            effective_max_file_bytes = (
                min(_DEFAULT_MAX_FILE_BYTES, effective_max_bytes)
                if max_file_bytes is None
                else max_file_bytes
            )
            limits = StagingLimits(
                max_bytes=effective_max_bytes,
                max_files=effective_max_files,
                max_directories=effective_max_directories,
                max_file_bytes=effective_max_file_bytes,
                max_depth=_DEFAULT_MAX_DEPTH if max_depth is None else max_depth,
                min_free_bytes=0 if min_free_bytes is None else min_free_bytes,
            )

        if (
            isinstance(cleanup_attempts, bool)
            or not isinstance(cleanup_attempts, int)
            or cleanup_attempts < 1
        ):
            raise ValueError("cleanup_attempts must be at least 1")
        if (
            isinstance(cleanup_retry_seconds, bool)
            or not isinstance(cleanup_retry_seconds, numbers.Real)
            or not math.isfinite(cleanup_retry_seconds)
            or cleanup_retry_seconds < 0
        ):
            raise ValueError(
                "cleanup_retry_seconds must be a finite non-negative number"
            )
        if not isinstance(raise_on_cleanup_error, bool):
            raise ValueError("raise_on_cleanup_error must be a boolean")

        self._staging_root = Path(staging_root_text).absolute()
        self._requested_run_id = run_id
        self._limits = limits
        self._extra_environment = self._validate_environment(extra_environment or {})
        isolated_extras = {
            key
            for key in self._extra_environment
            if _is_isolated_environment_key(key)
        }
        if isolated_extras:
            names = ", ".join(sorted(isolated_extras))
            raise StagingSecurityError(
                f"isolated environment keys cannot be overridden: {names}"
            )
        self._cleanup_attempts = cleanup_attempts
        self._cleanup_retry_seconds = float(cleanup_retry_seconds)
        self._raise_on_cleanup_error = raise_on_cleanup_error
        self._stage_path: Path | None = None
        self._created_run_id: str | None = None
        self._cleaned = False
        self._cleanup_started = False
        self._registered_with_atexit = False
        self._last_cleanup_report = CleanupReport(None, True, 0)
        self._lock = threading.RLock()

    @property
    def stage_path(self) -> Path:
        """Return the active workspace path."""

        with self._lock:
            return self._require_active()

    @property
    def limits(self) -> StagingLimits:
        return self._limits

    @property
    def last_cleanup_report(self) -> CleanupReport:
        return self._last_cleanup_report

    def create(self, run_id: str | None = None) -> Path:
        """Atomically create a unique ``stage_<run_id>_*`` directory at mode 0700."""

        with self._lock:
            if self._cleanup_started:
                raise StagingStateError(
                    "a workspace cannot be reused after cleanup has started"
                )
            if self._stage_path is not None:
                if not _lexists(self._stage_path):
                    self._cleaned = True
                    self._unregister_atexit()
                    raise StagingStateError(
                        "the one-shot staging workspace no longer exists"
                    )
                active_stage = self._require_active()
                if run_id is not None:
                    requested = _sanitize_run_id(run_id)
                    if requested != self._created_run_id:
                        raise StagingStateError(
                            "workspace already exists for a different run id"
                        )
                return active_stage
            if self._cleaned:
                raise StagingStateError("a cleaned staging manager cannot be reused")

            effective_run_id = _sanitize_run_id(
                run_id if run_id is not None else self._requested_run_id
            )
            self._prepare_staging_root()
            created = Path(
                tempfile.mkdtemp(
                    prefix=f"stage_{effective_run_id}_", dir=self._staging_root
                )
            )
            try:
                created.chmod(0o700)
                if created.is_symlink() or not created.is_dir():
                    raise StagingSecurityError(
                        "created workspace is not a private directory"
                    )
            except BaseException:
                shutil.rmtree(created, ignore_errors=True)
                raise

            self._stage_path = created
            self._created_run_id = effective_run_id
            self._register_atexit()
            LOGGER.info("created staging workspace %s", created.name)
            return created

    def environment(
        self,
        base_environment: Mapping[str, str] | None = None,
        extra_environment: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """Build a subprocess environment whose writable user paths are staged.

        The returned mapping is a copy.  Neither ``os.environ`` nor a caller's
        mapping is mutated.  With no base mapping, only a safe locale/system
        allowlist and ``os.defpath`` are inherited, so host credentials are not
        exposed.  An explicit base mapping is trusted input, but loader, shell,
        and language injection keys are still removed. Redirected keys cannot
        be overridden by extras.
        """

        with self._lock:
            stage = self._require_mutable()
            environment = self._validate_environment(
                _default_environment()
                if base_environment is None
                else base_environment
            )
            requested_extras = dict(self._extra_environment)
            requested_extras.update(
                self._validate_environment(extra_environment or {})
            )
            reserved = {
                key for key in requested_extras if _is_isolated_environment_key(key)
            }
            if reserved:
                names = ", ".join(sorted(reserved))
                raise StagingSecurityError(
                    f"isolated environment keys cannot be overridden: {names}"
                )
            for key in tuple(environment):
                if _is_isolated_environment_key(key):
                    environment.pop(key)
            environment.update(requested_extras)

            environment_directories = (
                stage / "home",
                stage / "tmp",
                stage / "cache",
                stage / "config",
                stage / "data",
                stage / "state",
                stage / "pycache",
            )
            if self._limits.max_depth < 1:
                raise StagingQuotaError(
                    "environment directories exceed the staging depth limit"
                )
            for directory in environment_directories:
                self._validate_directory_target(directory)
            missing_directories = sum(
                not _lexists(directory) for directory in environment_directories
            )
            self._check_capacity((), new_directories=missing_directories)
            created_directories: list[Path] = []
            prepared_directories: list[Path] = []
            try:
                for directory in environment_directories:
                    existed = _lexists(directory)
                    if not existed:
                        created_directories.append(directory)
                    prepared_directories.append(
                        self._ensure_directory(directory)
                    )
            except BaseException:
                self._remove_empty_parents(tuple(created_directories))
                raise
            (
                home,
                temporary,
                cache,
                config,
                data,
                state,
                pycache,
            ) = prepared_directories
            environment.update(
                {
                    "HOME": os.fspath(home),
                    "TMPDIR": os.fspath(temporary),
                    "TEMP": os.fspath(temporary),
                    "TMP": os.fspath(temporary),
                    "XDG_CACHE_HOME": os.fspath(cache),
                    "XDG_CONFIG_HOME": os.fspath(config),
                    "XDG_DATA_HOME": os.fspath(data),
                    "XDG_STATE_HOME": os.fspath(state),
                    "PYTHONPYCACHEPREFIX": os.fspath(pycache),
                    "PYTHONNOUSERSITE": "1",
                    "LATTICE_STAGE_DIR": os.fspath(stage),
                    "LATTICE_STAGE_RUN_ID": self._created_run_id or "run",
                }
            )
            return environment

    build_environment = environment

    def write_adapted_script(
        self,
        destination: str | os.PathLike[str],
        content: str | bytes | bytearray | memoryview,
        *,
        encoding: str = "utf-8",
    ) -> Path:
        """Write one adapted script at mode 0600 without executing it."""

        if isinstance(content, str):
            payload = content.encode(encoding)
        elif isinstance(content, (bytes, bytearray, memoryview)):
            payload = bytes(content)
        else:
            raise TypeError("content must be text or bytes-like")

        with self._lock:
            target = self._safe_destination(destination)
            self._ensure_destination_absent(target)
            self._check_capacity(
                (len(payload),),
                new_directories=self._missing_directory_count(target.parent),
            )
            created_parents = self._create_private_parents(target.parent)
            try:
                self._write_exclusive(target, payload)
            except BaseException:
                self._remove_if_present(target)
                self._remove_empty_parents(created_parents)
                raise
            LOGGER.debug("wrote staged script %s", target.relative_to(self.stage_path))
            return target

    def copy_dependency(
        self,
        source: str | os.PathLike[str],
        destination: str | os.PathLike[str] | None = None,
    ) -> Path:
        """Copy exactly one explicitly requested regular file or directory tree.

        Symbolic links and non-regular files are rejected anywhere in a source
        tree.  The destination must be a relative path contained by the stage.
        """

        with self._lock:
            self._require_mutable()
            source_text = os.fspath(source)
            if not source_text:
                raise ValueError("dependency source must not be empty")
            if isinstance(source_text, str) and "\x00" in source_text:
                raise StagingSecurityError(
                    "dependency source must not contain NUL bytes"
                )
            requested_source = Path(source_text).absolute()
            try:
                requested_stat = requested_source.lstat()
            except FileNotFoundError as error:
                raise StagingError(
                    f"dependency source does not exist: {requested_source}"
                ) from error
            if stat.S_ISLNK(requested_stat.st_mode):
                raise StagingSecurityError(
                    "symbolic-link dependency sources are forbidden"
                )
            source_path = requested_source.resolve(strict=True)
            relative_destination = (
                source_path.name if destination is None else destination
            )
            target = self._safe_destination(relative_destination)
            self._ensure_destination_absent(target)
            plan = self._plan_copy(source_path)
            planned_directories = (
                1 + len(plan.directories) if plan.source_is_directory else 0
            )
            self._check_copy_depth(plan, target)
            self._check_capacity(
                tuple(item.size for item in plan.files),
                new_directories=(
                    self._missing_directory_count(target.parent)
                    + planned_directories
                ),
            )
            created_parents = self._create_private_parents(target.parent)
            try:
                if plan.source_is_directory:
                    self._copy_directory_plan(plan, target)
                else:
                    self._copy_regular_file(plan.files[0], target)
            except BaseException:
                self._remove_if_present(target)
                self._remove_empty_parents(created_parents)
                raise
            LOGGER.debug("copied dependency to %s", target.relative_to(self.stage_path))
            return target

    def cleanup(self, *, raise_on_error: bool | None = None) -> CleanupReport:
        """Remove the complete workspace, retrying permission/transient failures.

        Cleanup is idempotent.  By default exhausted failures are returned in a
        report and logged rather than raised, so cleanup cannot mask a compile
        failure.  Set ``raise_on_cleanup_error=True`` for strict callers.
        """

        with self._lock:
            should_raise = (
                self._raise_on_cleanup_error
                if raise_on_error is None
                else raise_on_error
            )
            stage = self._stage_path
            if stage is None or not _lexists(stage):
                self._cleaned = self._cleaned or stage is not None
                self._unregister_atexit()
                report = CleanupReport(stage, True, 0)
                self._last_cleanup_report = report
                return report

            self._cleanup_started = True
            errors: list[str] = []
            attempts = 0
            for attempts in range(1, self._cleanup_attempts + 1):
                retry_delay_needed = False
                try:
                    self._remove_workspace(stage)
                except OSError as error:
                    errors.append(f"{type(error).__name__}: {error}")
                    retry_delay_needed = True
                    LOGGER.warning(
                        "staging cleanup attempt %d failed for %s: %s",
                        attempts,
                        stage.name,
                        error,
                    )
                if not _lexists(stage):
                    self._cleaned = True
                    self._unregister_atexit()
                    report = CleanupReport(stage, True, attempts, tuple(errors))
                    self._last_cleanup_report = report
                    LOGGER.info("removed staging workspace %s", stage.name)
                    return report
                if retry_delay_needed and attempts < self._cleanup_attempts:
                    time.sleep(self._cleanup_retry_seconds * attempts)

            report = CleanupReport(stage, False, attempts, tuple(errors))
            self._last_cleanup_report = report
            LOGGER.error("staging cleanup left residue at %s", stage)
            if should_raise:
                raise report.error or StagingCleanupError(stage, errors)
            return report

    def __enter__(self) -> StagingManager:
        self.create()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> bool:
        self.cleanup(
            raise_on_error=self._raise_on_cleanup_error and exc is None
        )
        return False

    def _prepare_staging_root(self) -> None:
        if _lexists(self._staging_root):
            root_stat = self._staging_root.lstat()
            if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
                raise StagingSecurityError(
                    "staging_root must be a real directory, not a link or file"
                )
            _validate_creation_directory(self._staging_root, root_stat)
            _validate_ancestor_chain(
                self._staging_root.resolve(strict=True).parent
            )
            return
        parent = self._staging_root.parent
        if not _lexists(parent):
            raise StagingSecurityError(
                "staging_root parent must already exist and be trusted"
            )
        resolved_parent = parent.resolve(strict=True)
        parent_stat = resolved_parent.lstat()
        if not stat.S_ISDIR(parent_stat.st_mode):
            raise StagingSecurityError("staging_root parent is not a directory")
        _validate_creation_directory(resolved_parent, parent_stat)
        _validate_ancestor_chain(resolved_parent.parent)
        self._staging_root.mkdir(mode=0o700, exist_ok=False)
        self._staging_root.chmod(0o700)

    def _require_active(self) -> Path:
        stage = self._stage_path
        if stage is None or not _lexists(stage):
            raise StagingStateError("create the staging workspace first")
        stage_stat = stage.lstat()
        if stat.S_ISLNK(stage_stat.st_mode) or not stat.S_ISDIR(stage_stat.st_mode):
            raise StagingSecurityError("staging workspace path was replaced")
        return stage

    def _require_mutable(self) -> Path:
        stage = self._require_active()
        if self._cleanup_started:
            raise StagingStateError(
                "staging mutations are forbidden after cleanup has started"
            )
        return stage

    def _safe_destination(self, relative_path: str | os.PathLike[str]) -> Path:
        stage = self._require_mutable()
        try:
            relative = Path(relative_path)
        except TypeError as error:
            raise StagingSecurityError("destination must be a relative path") from error
        relative_text = os.fspath(relative)
        if (
            not relative_text
            or "\x00" in relative_text
            or relative.is_absolute()
            or relative == Path(".")
            or any(part in {"", ".", ".."} for part in relative.parts)
        ):
            raise StagingSecurityError(
                "destination must be a non-empty relative path without traversal"
            )
        if len(relative.parts) > self._limits.max_depth:
            raise StagingQuotaError("destination exceeds the staging depth limit")

        candidate = stage.joinpath(relative)
        current = stage
        for component in relative.parts[:-1]:
            current = current / component
            if _lexists(current):
                current_stat = current.lstat()
                if stat.S_ISLNK(current_stat.st_mode):
                    raise StagingSecurityError(
                        f"destination parent is a symbolic link: {component}"
                    )
                if not stat.S_ISDIR(current_stat.st_mode):
                    raise StagingSecurityError(
                        f"destination parent is not a directory: {component}"
                    )
        return candidate

    @staticmethod
    def _ensure_destination_absent(destination: Path) -> None:
        if _lexists(destination):
            raise StagingSecurityError(
                f"destination already exists: {destination.name}"
            )

    def _create_private_parents(self, parent: Path) -> tuple[Path, ...]:
        stage = self._require_active()
        if parent == stage:
            return ()
        relative = parent.relative_to(stage)
        current = stage
        created: list[Path] = []
        for component in relative.parts:
            current = current / component
            if _lexists(current):
                current_stat = current.lstat()
                if stat.S_ISLNK(current_stat.st_mode) or not stat.S_ISDIR(
                    current_stat.st_mode
                ):
                    raise StagingSecurityError(
                        f"unsafe destination parent: {component}"
                    )
            else:
                current.mkdir(mode=0o700)
                current.chmod(0o700)
                created.append(current)
        return tuple(created)

    def _missing_directory_count(self, parent: Path) -> int:
        stage = self._require_active()
        if parent == stage:
            return 0
        current = stage
        missing = 0
        for component in parent.relative_to(stage).parts:
            current = current / component
            if not _lexists(current):
                missing += 1
        return missing

    def _ensure_directory(self, directory: Path) -> Path:
        created = self._create_private_parents(directory.parent)
        del created
        self._validate_directory_target(directory)
        if not _lexists(directory):
            directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        return directory

    @staticmethod
    def _validate_directory_target(directory: Path) -> None:
        if not _lexists(directory):
            return
        directory_stat = directory.lstat()
        if stat.S_ISLNK(directory_stat.st_mode) or not stat.S_ISDIR(
            directory_stat.st_mode
        ):
            raise StagingSecurityError(
                f"environment path is not a safe directory: {directory.name}"
            )

    def _check_capacity(
        self,
        new_file_sizes: tuple[int, ...],
        *,
        new_directories: int = 0,
    ) -> None:
        stage = self._require_active()
        existing_bytes, existing_files, existing_directories = self._measure_usage(
            stage
        )
        added_bytes = sum(new_file_sizes)
        added_files = len(new_file_sizes)
        oversized = next(
            (size for size in new_file_sizes if size > self._limits.max_file_bytes),
            None,
        )
        if oversized is not None:
            raise StagingQuotaError(
                "file size "
                f"{oversized} exceeds {self._limits.max_file_bytes} byte limit"
            )
        if existing_bytes + added_bytes > self._limits.max_bytes:
            raise StagingQuotaError(
                f"workspace would exceed {self._limits.max_bytes} byte limit"
            )
        if existing_files + added_files > self._limits.max_files:
            raise StagingQuotaError(
                f"workspace would exceed {self._limits.max_files} file limit"
            )
        if (
            existing_directories + new_directories
            > self._limits.max_directories
        ):
            raise StagingQuotaError(
                "workspace would exceed "
                f"{self._limits.max_directories} directory limit"
            )
        free_bytes = shutil.disk_usage(stage).free
        allocation_bytes = _estimated_allocation_bytes(
            stage,
            new_file_sizes,
            new_directories,
        )
        if free_bytes - allocation_bytes < self._limits.min_free_bytes:
            raise StagingQuotaError(
                "workspace write would violate the minimum free-space reserve"
            )

    def _measure_usage(self, directory: Path) -> tuple[int, int, int]:
        total_bytes = 0
        total_files = 0
        total_directories = 0
        stack = [(directory, 0)]
        while stack:
            current, depth = stack.pop()
            with os.scandir(current) as entries:
                for entry in entries:
                    entry_stat = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(entry_stat.st_mode):
                        total_files += 1
                        if total_files > self._limits.max_files:
                            raise StagingQuotaError(
                                "existing workspace exceeds the file-count limit"
                            )
                        continue
                    if stat.S_ISDIR(entry_stat.st_mode):
                        total_directories += 1
                        child_depth = depth + 1
                        if child_depth > self._limits.max_depth:
                            raise StagingQuotaError(
                                "existing workspace exceeds the depth limit"
                            )
                        if total_directories > self._limits.max_directories:
                            raise StagingQuotaError(
                                "existing workspace exceeds the directory limit"
                            )
                        stack.append((Path(entry.path), child_depth))
                    elif stat.S_ISREG(entry_stat.st_mode):
                        if entry_stat.st_size > self._limits.max_file_bytes:
                            raise StagingQuotaError(
                                "existing workspace contains an oversized file"
                            )
                        total_bytes += entry_stat.st_size
                        total_files += 1
                        if total_bytes > self._limits.max_bytes:
                            raise StagingQuotaError(
                                "existing workspace exceeds the byte limit"
                            )
                        if total_files > self._limits.max_files:
                            raise StagingQuotaError(
                                "existing workspace exceeds the file-count limit"
                            )
                    else:
                        raise StagingSecurityError(
                            "unsupported file type already exists in stage: "
                            f"{entry.name}"
                        )
        return total_bytes, total_files, total_directories

    def _plan_copy(self, source: Path) -> _CopyPlan:
        try:
            source_stat = source.lstat()
        except FileNotFoundError as error:
            raise StagingError(f"dependency source does not exist: {source}") from error
        if stat.S_ISLNK(source_stat.st_mode):
            raise StagingSecurityError("symbolic-link dependency sources are forbidden")
        if stat.S_ISREG(source_stat.st_mode):
            self._check_planned_file(source_stat.st_size, 0, 0)
            item = _SourceFile(
                source,
                Path(source.name),
                source_stat.st_size,
                source_stat.st_dev,
                source_stat.st_ino,
                source_stat.st_mtime_ns,
                source_stat.st_ctime_ns,
            )
            return _CopyPlan(source, False, (), (item,))
        if not stat.S_ISDIR(source_stat.st_mode):
            raise StagingSecurityError(
                "dependency source must be a regular file or directory"
            )

        directories: list[Path] = []
        files: list[_SourceFile] = []
        planned_bytes = 0
        stack: list[tuple[Path, Path]] = [(source, Path("."))]
        while stack:
            current, relative_directory = stack.pop()
            with os.scandir(current) as entries:
                for entry in entries:
                    entry_path = Path(entry.path)
                    entry_relative = relative_directory / entry.name
                    entry_stat = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(entry_stat.st_mode):
                        raise StagingSecurityError(
                            "dependency tree contains a symbolic link: "
                            f"{entry_relative}"
                        )
                    if stat.S_ISDIR(entry_stat.st_mode):
                        if len(entry_relative.parts) > self._limits.max_depth:
                            raise StagingQuotaError(
                                "dependency tree exceeds the staging depth limit"
                            )
                        if len(directories) + 1 > self._limits.max_directories:
                            raise StagingQuotaError(
                                "dependency tree exceeds the staging directory limit"
                            )
                        directories.append(entry_relative)
                        stack.append((entry_path, entry_relative))
                    elif stat.S_ISREG(entry_stat.st_mode):
                        if len(entry_relative.parts) > self._limits.max_depth:
                            raise StagingQuotaError(
                                "dependency tree exceeds the staging depth limit"
                            )
                        self._check_planned_file(
                            entry_stat.st_size, planned_bytes, len(files)
                        )
                        files.append(
                            _SourceFile(
                                entry_path,
                                entry_relative,
                                entry_stat.st_size,
                                entry_stat.st_dev,
                                entry_stat.st_ino,
                                entry_stat.st_mtime_ns,
                                entry_stat.st_ctime_ns,
                            )
                        )
                        planned_bytes += entry_stat.st_size
                    else:
                        raise StagingSecurityError(
                            "dependency tree contains a non-regular file: "
                            f"{entry_relative}"
                        )
        return _CopyPlan(
            source,
            True,
            tuple(sorted(directories, key=lambda path: (len(path.parts), path.parts))),
            tuple(sorted(files, key=lambda item: item.relative_path.parts)),
        )

    def _check_planned_file(
        self, file_size: int, planned_bytes: int, planned_files: int
    ) -> None:
        if file_size > self._limits.max_file_bytes:
            raise StagingQuotaError(
                "dependency file exceeds the per-file staging limit"
            )
        if planned_bytes + file_size > self._limits.max_bytes:
            raise StagingQuotaError(
                "dependency tree exceeds the total staging byte limit"
            )
        if planned_files + 1 > self._limits.max_files:
            raise StagingQuotaError(
                "dependency tree exceeds the staging file-count limit"
            )

    def _check_copy_depth(self, plan: _CopyPlan, destination: Path) -> None:
        if not plan.source_is_directory:
            return
        stage = self._require_active()
        destination_depth = len(destination.relative_to(stage).parts)
        relative_paths = [*plan.directories]
        relative_paths.extend(item.relative_path for item in plan.files)
        deepest_child = max(
            (len(path.parts) for path in relative_paths), default=0
        )
        if destination_depth + deepest_child > self._limits.max_depth:
            raise StagingQuotaError(
                "copied dependency destination exceeds the staging depth limit"
            )

    def _copy_directory_plan(self, plan: _CopyPlan, destination: Path) -> None:
        destination.mkdir(mode=0o700)
        destination.chmod(0o700)
        for relative_directory in plan.directories:
            child = destination / relative_directory
            child.mkdir(mode=0o700)
            child.chmod(0o700)
        for source_file in plan.files:
            self._copy_regular_file(
                source_file, destination / source_file.relative_path
            )

    @staticmethod
    def _copy_regular_file(source: _SourceFile, destination: Path) -> None:
        read_flags = os.O_RDONLY
        write_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            read_flags |= os.O_NOFOLLOW
            write_flags |= os.O_NOFOLLOW

        source_fd: int | None = None
        destination_fd: int | None = None
        try:
            source_fd = os.open(source.path, read_flags)
            opened_stat = os.fstat(source_fd)
            if (
                not stat.S_ISREG(opened_stat.st_mode)
                or opened_stat.st_dev != source.device
                or opened_stat.st_ino != source.inode
                or opened_stat.st_size != source.size
                or opened_stat.st_mtime_ns != source.modified_ns
                or opened_stat.st_ctime_ns != source.changed_ns
            ):
                raise StagingSecurityError(
                    f"dependency changed while it was being copied: {source.path.name}"
                )
            destination_fd = os.open(destination, write_flags, 0o600)
            copied = 0
            while True:
                chunk = os.read(source_fd, min(1024 * 1024, source.size + 1 - copied))
                if not chunk:
                    break
                copied += len(chunk)
                if copied > source.size:
                    raise StagingSecurityError(
                        f"dependency grew while it was being copied: {source.path.name}"
                    )
                _write_all(destination_fd, chunk)
            if copied != source.size:
                raise StagingSecurityError(
                    f"dependency shrank while it was being copied: {source.path.name}"
                )
            final_stat = os.fstat(source_fd)
            if (
                final_stat.st_size != opened_stat.st_size
                or final_stat.st_mtime_ns != opened_stat.st_mtime_ns
                or final_stat.st_ctime_ns != opened_stat.st_ctime_ns
            ):
                raise StagingSecurityError(
                    f"dependency changed while it was being copied: {source.path.name}"
                )
            os.fchmod(destination_fd, 0o600)
        except BaseException:
            if destination_fd is not None:
                os.close(destination_fd)
                destination_fd = None
            try:
                destination.unlink()
            except FileNotFoundError:
                pass
            raise
        finally:
            if destination_fd is not None:
                os.close(destination_fd)
            if source_fd is not None:
                os.close(source_fd)

    @staticmethod
    def _write_exclusive(destination: Path, payload: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(destination, flags, 0o600)
        try:
            _write_all(descriptor, payload)
            os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)

    @staticmethod
    def _remove_empty_parents(paths: tuple[Path, ...]) -> None:
        for path in reversed(paths):
            try:
                path.rmdir()
            except OSError:
                pass

    @staticmethod
    def _remove_if_present(path: Path) -> None:
        if not _lexists(path):
            return
        path_stat = path.lstat()
        if stat.S_ISLNK(path_stat.st_mode) or not stat.S_ISDIR(path_stat.st_mode):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        else:
            shutil.rmtree(path, ignore_errors=True)

    @staticmethod
    def _remove_workspace(stage: Path) -> None:
        stage_stat = stage.lstat()
        if stat.S_ISLNK(stage_stat.st_mode):
            stage.unlink()
            return
        if not stat.S_ISDIR(stage_stat.st_mode):
            stage.unlink()
            return
        _make_tree_removable(stage)
        shutil.rmtree(stage, onerror=_remove_error_handler(stage))

    @staticmethod
    def _validate_environment(environment: Mapping[str, str]) -> dict[str, str]:
        validated: dict[str, str] = {}
        for key, value in environment.items():
            if (
                not isinstance(key, str)
                or not key
                or "=" in key
                or "\x00" in key
            ):
                raise StagingSecurityError(f"invalid environment key: {key!r}")
            if not isinstance(value, str) or "\x00" in value:
                raise StagingSecurityError(
                    f"environment value for {key} must be NUL-free text"
                )
            validated[key] = value
        return validated

    def _register_atexit(self) -> None:
        if not self._registered_with_atexit:
            atexit.register(self._cleanup_at_exit)
            self._registered_with_atexit = True

    def _unregister_atexit(self) -> None:
        if self._registered_with_atexit:
            atexit.unregister(self._cleanup_at_exit)
            self._registered_with_atexit = False

    def _cleanup_at_exit(self) -> None:
        try:
            self.cleanup(raise_on_error=False)
        except BaseException:
            LOGGER.exception("unexpected failure during exit-time staging cleanup")


def _sanitize_run_id(run_id: str | None) -> str:
    if run_id is None:
        return "run"
    if not isinstance(run_id, str):
        raise TypeError("run_id must be text")
    sanitized = _UNSAFE_RUN_ID.sub("_", run_id.strip()).strip("._-")[:64]
    return sanitized or "run"


def _default_environment() -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in _SAFE_DEFAULT_ENVIRONMENT_KEYS
    }
    environment["PATH"] = os.defpath
    return environment


def _is_isolated_environment_key(key: str) -> bool:
    normalized = key.upper()
    return (
        normalized in _REDIRECTED_ENVIRONMENT_KEYS
        or normalized in _SCRUBBED_ENVIRONMENT_KEYS
        or normalized.startswith("DYLD_")
        or normalized.startswith("LD_")
    )


def _validate_creation_directory(path: Path, path_stat: os.stat_result) -> None:
    mode = stat.S_IMODE(path_stat.st_mode)
    exposed_write_bits = mode & (stat.S_IWGRP | stat.S_IWOTH)
    sticky = bool(mode & stat.S_ISVTX)
    if exposed_write_bits and not sticky:
        raise StagingSecurityError(
            f"stage creation directory is writable by other users: {path}"
        )
    if hasattr(os, "geteuid"):
        effective_user = os.geteuid()
        owned_by_caller = path_stat.st_uid == effective_user
        shared_sticky = sticky and bool(mode & stat.S_IWOTH)
        if not owned_by_caller and not shared_sticky:
            raise StagingSecurityError(
                f"stage creation directory is not owned by the caller: {path}"
            )


def _validate_ancestor_chain(start: Path) -> None:
    current = start
    while True:
        current_stat = current.lstat()
        if not stat.S_ISDIR(current_stat.st_mode):
            raise StagingSecurityError(
                f"stage creation ancestor is not a directory: {current}"
            )
        mode = stat.S_IMODE(current_stat.st_mode)
        exposed_write_bits = mode & (stat.S_IWGRP | stat.S_IWOTH)
        if exposed_write_bits and not (mode & stat.S_ISVTX):
            raise StagingSecurityError(
                f"stage creation ancestor is unsafely writable: {current}"
            )
        if current.parent == current:
            return
        current = current.parent


def _lexists(path: Path) -> bool:
    return os.path.lexists(os.fspath(path))


def _estimated_allocation_bytes(
    stage: Path,
    file_sizes: tuple[int, ...],
    directory_count: int,
) -> int:
    block_size = 4096
    if hasattr(os, "statvfs"):
        try:
            filesystem = os.statvfs(stage)
            block_size = filesystem.f_frsize or filesystem.f_bsize or block_size
        except OSError:
            pass
    file_blocks = sum(
        max(1, (size + block_size - 1) // block_size)
        for size in file_sizes
    )
    return (file_blocks + directory_count) * block_size


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("short write while staging file")
        view = view[written:]


def _make_tree_removable(stage: Path) -> None:
    stage.chmod(0o700)
    for root, directory_names, file_names in os.walk(stage, topdown=True):
        root_path = Path(root)
        root_path.chmod(0o700)
        for name in directory_names:
            child = root_path / name
            child_stat = child.lstat()
            if not stat.S_ISLNK(child_stat.st_mode):
                child.chmod(0o700)
        for name in file_names:
            child = root_path / name
            child_stat = child.lstat()
            if not stat.S_ISLNK(child_stat.st_mode):
                child.chmod(0o600)


def _remove_error_handler(
    stage: Path,
) -> Callable[
    [
        Callable[..., object],
        str,
        tuple[type[BaseException], BaseException, TracebackType | None],
    ],
    None,
]:
    def retry(
        function: Callable[..., object],
        path: str,
        exc_info: tuple[type[BaseException], BaseException, TracebackType | None],
    ) -> None:
        target = Path(path)
        try:
            if target != stage and _is_within(target.parent, stage):
                target.parent.chmod(0o700)
            if _lexists(target) and not target.is_symlink():
                target.chmod(0o700 if target.is_dir() else 0o600)
            if function not in {os.remove, os.rmdir, os.unlink}:
                raise exc_info[1]
            function(path)
        except OSError:
            raise exc_info[1]

    return retry


def _is_within(path: Path, directory: Path) -> bool:
    try:
        path.relative_to(directory)
    except ValueError:
        return False
    return True


__all__ = [
    "CleanupReport",
    "StagingCleanupError",
    "StagingError",
    "StagingLimits",
    "StagingManager",
    "StagingQuotaError",
    "StagingSecurityError",
    "StagingStateError",
]
