"""Shared OS/process boundary for every CAD-kernel subprocess."""

from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import platform
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Literal, Sequence

from .containment_darwin import (
    _repository_root,
    _repository_runtime_read_roots,
    canonical_darwin_python_executable,
    darwin_python_search_paths,
    get_darwin_profile,
    validate_darwin_strong_generated_cad,
    validate_darwin_strong_untrusted,
    validate_darwin_strong_untrusted_document,
    validate_darwin_untrusted_hardlink_safety,
)
from .containment_linux import (
    is_seccomp_available,
    is_strong_untrusted_available,
    is_strong_untrusted_document_available,
    run_contained_linux_hook,
)

_LOGGER = logging.getLogger(__name__)


def _dev_uncontained_override() -> bool:
    """True when the repo owner has explicitly opted into local uncontained runs.

    Local-development escape hatch, not a production posture. It NEVER changes
    what ``detect_capabilities()`` reports — the host's real containment is still
    measured honestly. It only lets ``untrusted_recipe`` execution proceed under
    the strongest sandbox the host can actually provide (network +
    filesystem-write enforced — the same profile trusted CAD codegen already
    runs under) when the strong process-isolation guarantee is unavailable, e.g.
    a developer laptop whose strict sandbox probe fails. The strict
    ``untrusted_recipe`` *source* policy still gates every recipe regardless of
    this flag.
    """

    return os.environ.get("LATTICE_DEV_UNCONTAINED") == "1"


_DEV_UNCONTAINED_WARNED = False


def _warn_dev_uncontained(
    capabilities: ContainmentCapabilities, trust_mode: str
) -> None:
    global _DEV_UNCONTAINED_WARNED
    message = (
        f"LATTICE_DEV_UNCONTAINED=1 — executing {trust_mode} source WITHOUT strong "
        f"process isolation on {capabilities.platform} ({capabilities.backend}). "
        f"network_enforced={capabilities.network_enforced} "
        f"filesystem_write_enforced={capabilities.filesystem_write_enforced}; "
        f"fork/exec isolation is NOT enforced. Local development only — never set "
        f"this on a shared, CI, or production host."
    )
    if not _DEV_UNCONTAINED_WARNED:
        print(f"\n*** {message} ***\n", file=sys.stderr, flush=True)
        _DEV_UNCONTAINED_WARNED = True
    _LOGGER.warning(message)


TrustMode = Literal[
    "trusted_codegen",
    "untrusted_recipe",
    "generated_cad",
    "untrusted_document",
]


@dataclass(frozen=True)
class ResourceLimits:
    cpu_seconds: int = 120
    address_space_bytes: int | None = 8 * 1024 * 1024 * 1024
    file_size_bytes: int = 512 * 1024 * 1024
    open_files: int = 256
    process_count: int | None = 128
    output_bytes: int = 2 * 1024 * 1024


DEFAULT_LIMITS = ResourceLimits()


def resolved_cpu_seconds(limits: ResourceLimits, *, timeout_s: float) -> int:
    """The CPU ceiling for a run whose caller did not choose one.

    "How long may this run" was written twice -- once by the caller as ``timeout_s``, once
    as ``ResourceLimits.cpu_seconds`` -- and the two drifted. A 600 second wall still died
    at 120 CPU seconds, which is what killed the first bolt authored with a real swept
    thread: tessellating the helix alone costs 28 CPU seconds before containment adds its
    interpreter start, the OCP import, and the measurement pass. No caller in the repository
    sets ``cpu_seconds``, so every one of them silently inherited 120 no matter what wall it
    had configured.

    A CPU cap tighter than the wall is deliberate and is left alone. It is how a process
    that is burning a core is told apart from one that is merely hung, which containment
    reports as two different failures. So only the default -- the value chosen by nobody --
    follows the wall.

    The units differ honestly. ``timeout_s`` is wall time and this is CPU time, so the wall
    is a floor rather than an equality: a process cannot burn more CPU seconds than it has
    wall seconds on a single core.
    """

    if limits is not DEFAULT_LIMITS:
        return int(limits.cpu_seconds)
    return max(int(limits.cpu_seconds), math.ceil(float(timeout_s)))


@dataclass(frozen=True)
class ContainmentCapabilities:
    platform: str
    backend: str
    resource_limits: bool
    network_enforced: bool
    filesystem_write_enforced: bool
    process_limit_enforced: bool
    strong_untrusted: bool
    strong_untrusted_document: bool = False
    strong_generated_cad: bool = False
    darwin_recipe_profile_enforced: bool | None = None
    darwin_repository_hardlinks_safe: bool | None = None
    darwin_document_profile_enforced: bool | None = None
    darwin_generated_profile_enforced: bool | None = None
    darwin_generated_launch_enforced: bool | None = None
    darwin_memory_monitor_available: bool | None = None
    darwin_memory_limit_enforced: bool | None = None


@dataclass
class ContainedProcessResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    backend: str
    output_truncated: bool = False
    canceled: bool = False
    resource_limit_exceeded: str | None = None
    resource_limit_configured_value: int | float | None = None
    resource_limit_observed_value: int | float | None = None
    resource_limit_attribution: Literal["witnessed", "inferred"] | None = None
    resource_limit_inference_threshold: int | float | None = None
    launcher_ready: bool | None = None
    launcher_ready_elapsed_s: float | None = None
    elapsed_s: float = 0.0
    timeout_phase: Literal["launcher", "target"] | None = None


def _resource_limit_diagnostic(
    kind: str,
    configured_value: int | float | None,
    observed_value: int | float | None,
    attribution: Literal["witnessed", "inferred"] | None,
    inference_threshold: int | float | None,
) -> str:
    labels = {
        "cpu": ("configured_cpu_seconds", "observed_cpu_seconds"),
        "wall": ("configured_wall_seconds", "observed_wall_seconds"),
        "memory": ("configured_memory_bytes", "observed_memory_bytes"),
    }
    configured_label, observed_label = labels.get(
        kind,
        ("configured_value", "observed_value"),
    )
    if attribution == "witnessed":
        witness = {
            "cpu": "SIGXCPU",
            "wall": "parent deadline",
            "memory": "parent RSS monitor",
        }.get(kind, "parent observation")
        attribution_text = f" (witnessed: {witness})"
    elif attribution == "inferred":
        inference_margin = (
            float(configured_value) - float(inference_threshold)
            if configured_value is not None and inference_threshold is not None
            else None
        )
        threshold_label = (
            "inference_threshold_cpu_seconds"
            if kind == "cpu"
            else "inference_threshold"
        )
        margin_label = (
            "inference_margin_cpu_seconds"
            if kind == "cpu"
            else "inference_margin"
        )
        attribution_text = (
            " (inferred: "
            f"{observed_label}={observed_value} reached "
            f"{threshold_label}={inference_threshold}; "
            f"{margin_label}={inference_margin})"
        )
    else:
        attribution_text = " (attribution unavailable)"
    return (
        f"containment {kind} limit exceeded{attribution_text}; "
        f"{configured_label}={configured_value}; "
        f"{observed_label}={observed_value}"
    )


def resource_limit_diagnostic(result: ContainedProcessResult) -> str | None:
    """Describe a parent-observed limit crossing with configured and observed values."""

    kind = result.resource_limit_exceeded
    if kind is None:
        return None
    return _resource_limit_diagnostic(
        kind,
        result.resource_limit_configured_value,
        result.resource_limit_observed_value,
        result.resource_limit_attribution,
        result.resource_limit_inference_threshold,
    )


class ContainmentUnavailable(RuntimeError):
    """The requested trust mode has no proven host enforcement backend."""


class _DarwinProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("virtual_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("total_user", ctypes.c_uint64),
        ("total_system", ctypes.c_uint64),
        ("threads_user", ctypes.c_uint64),
        ("threads_system", ctypes.c_uint64),
        ("policy", ctypes.c_int32),
        ("faults", ctypes.c_int32),
        ("pageins", ctypes.c_int32),
        ("cow_faults", ctypes.c_int32),
        ("messages_sent", ctypes.c_int32),
        ("messages_received", ctypes.c_int32),
        ("syscalls_mach", ctypes.c_int32),
        ("syscalls_unix", ctypes.c_int32),
        ("context_switches", ctypes.c_int32),
        ("thread_count", ctypes.c_int32),
        ("running_thread_count", ctypes.c_int32),
        ("priority", ctypes.c_int32),
    ]


def _darwin_resident_bytes(pid: int) -> int | None:
    """Return current resident bytes using Darwin's read-only libproc API."""

    if platform.system() != "Darwin" or pid <= 0:
        return None
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        proc_pidinfo = libproc.proc_pidinfo
        proc_pidinfo.argtypes = (
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        )
        proc_pidinfo.restype = ctypes.c_int
        info = _DarwinProcTaskInfo()
        size = ctypes.sizeof(info)
        written = proc_pidinfo(pid, 4, 0, ctypes.byref(info), size)
    except (AttributeError, OSError):
        return None
    if written != size:
        return None
    return int(info.resident_size)


def _darwin_cpu_seconds(pid: int) -> float | None:
    """Return consumed CPU seconds using Darwin's read-only libproc API."""

    if platform.system() != "Darwin" or pid <= 0:
        return None
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        proc_pidinfo = libproc.proc_pidinfo
        proc_pidinfo.argtypes = (
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        )
        proc_pidinfo.restype = ctypes.c_int
        info = _DarwinProcTaskInfo()
        size = ctypes.sizeof(info)
        written = proc_pidinfo(pid, 4, 0, ctypes.byref(info), size)
    except (AttributeError, OSError):
        return None
    if written != size:
        return None
    return (int(info.total_user) + int(info.total_system)) / 1_000_000_000


def _linux_cpu_seconds(pid: int) -> float | None:
    """Return consumed CPU seconds from the Linux procfs process record."""

    if platform.system() != "Linux" or pid <= 0:
        return None
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        fields = stat[stat.rfind(")") + 2 :].split()
        ticks = int(fields[11]) + int(fields[12])
        ticks_per_second = int(os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return None
    if ticks_per_second <= 0:
        return None
    return ticks / ticks_per_second


def _process_cpu_seconds(pid: int) -> float | None:
    if platform.system() == "Linux":
        return _linux_cpu_seconds(pid)
    if platform.system() == "Darwin":
        return _darwin_cpu_seconds(pid)
    return None


def detect_capabilities() -> ContainmentCapabilities:
    system = platform.system()
    if system == "Darwin" and Path("/usr/bin/sandbox-exec").is_file():
        strict_profile = validate_darwin_strong_untrusted()
        generated_profile = validate_darwin_strong_generated_cad()
        document_profile = validate_darwin_strong_untrusted_document()
        memory_monitor_available = _darwin_resident_bytes(os.getpid()) is not None
        generated_launch = (
            generated_profile
            and memory_monitor_available
            and _validate_darwin_generated_launch()
        )
        memory_limit_enforced = (
            memory_monitor_available and _validate_darwin_generated_memory_limit()
        )
        # Recipes use the generated-CAD profile after their admitted runtime is
        # byte-copied into the private launch stage. The exact generated launch
        # probe therefore proves their process boundary; live worktree link state
        # is no longer a host capability prerequisite.
        strong_untrusted = generated_launch and memory_limit_enforced
        strong_generated_cad = (
            generated_profile and generated_launch and memory_limit_enforced
        )
        strong_untrusted_document = document_profile and memory_limit_enforced
        return ContainmentCapabilities(
            platform=system,
            backend="darwin-sandbox",
            resource_limits=True,
            network_enforced=True,
            filesystem_write_enforced=True,
            process_limit_enforced=False,
            # Presence alone is insufficient: advertise the untrusted boundary
            # only after a live profile probe proves read, write, network,
            # process-fork, and process-exec enforcement.
            strong_untrusted=strong_untrusted,
            # This is a separate live probe: unlike recipe containment, the
            # document profile must not expose the source worktree.
            strong_untrusted_document=strong_untrusted_document,
            # Generated CAD is staged separately and has its own live profile
            # probe; recipe or document success cannot imply this boundary.
            strong_generated_cad=strong_generated_cad,
            darwin_recipe_profile_enforced=strict_profile,
            darwin_repository_hardlinks_safe=None,
            darwin_document_profile_enforced=document_profile,
            darwin_generated_profile_enforced=generated_profile,
            darwin_generated_launch_enforced=generated_launch,
            darwin_memory_monitor_available=memory_monitor_available,
            darwin_memory_limit_enforced=memory_limit_enforced,
        )
    strong_untrusted = is_strong_untrusted_available()
    strong_untrusted_document = is_strong_untrusted_document_available()
    if strong_untrusted or strong_untrusted_document:
        return ContainmentCapabilities(
            platform=system,
            backend="linux-seccomp",
            resource_limits=True,
            network_enforced=True,
            filesystem_write_enforced=True,
            process_limit_enforced=True,
            strong_untrusted=strong_untrusted,
            strong_untrusted_document=strong_untrusted_document,
            strong_generated_cad=strong_untrusted,
        )
    if is_seccomp_available():
        return ContainmentCapabilities(
            platform=system,
            backend="linux-seccomp",
            resource_limits=True,
            network_enforced=True,
            filesystem_write_enforced=False,
            process_limit_enforced=True,
            # Network seccomp alone is not a complete untrusted filesystem
            # boundary. Future recipe execution therefore remains fail-closed.
            strong_untrusted=False,
            strong_untrusted_document=False,
            strong_generated_cad=False,
        )
    return ContainmentCapabilities(
        platform=system,
        backend="resource-limits",
        resource_limits=os.name == "posix",
        network_enforced=False,
        filesystem_write_enforced=False,
        process_limit_enforced=False,
        strong_untrusted=False,
        strong_untrusted_document=False,
        strong_generated_cad=False,
    )


def _safe_environment(stage: Path, supplied: dict[str, str] | None) -> dict[str, str]:
    source = supplied or os.environ
    environment = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(stage),
        "TMPDIR": str(stage),
        "XDG_CACHE_HOME": str(stage / "cache"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for key in ("LANG", "LC_ALL", "TZ"):
        value = source.get(key)
        if value:
            environment[key] = value
    return environment


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:  # pragma: no cover - release containment hosts are POSIX
            process.kill()
    except (PermissionError, ProcessLookupError):
        # A concurrent stdout/stderr limiter may already have killed the group,
        # or sandbox-exec may have reaped its leader. Never leak a thread error;
        # still kill the direct child when it remains addressable.
        if process.poll() is None:
            try:
                process.kill()
            except (PermissionError, ProcessLookupError):
                pass


def _darwin_sandbox_rejected(
    returncode: int | None, stderr: str, *, launcher_ready: bool
) -> bool:
    """Recognize launcher-authored profile/exec failures conservatively.

    Ordinary target diagnostics are untrusted.  Current Darwin uses sysexits
    EX_DATAERR (65) for profile parse failures and EX_OSERR (71) when the
    sandbox cannot exec its target, both with a launcher-prefixed line.
    """

    if launcher_ready or returncode not in {65, 71}:
        return False
    return any(
        line.startswith(("sandbox-exec: ", "sandbox_init:"))
        for line in stderr.splitlines()
    )


_RUNTIME_COPY_IGNORED_DIRECTORIES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "target",
        "tests",
    }
)
_RUNTIME_COPY_IGNORED_SUFFIXES = frozenset({".pyc", ".pyo"})


@dataclass(frozen=True)
class _RuntimeSnapshot:
    search_paths: tuple[str, ...]
    readable_roots: tuple[Path, ...]
    launcher_path: Path
    copied_files: int
    copied_bytes: int
    elapsed_s: float


def _path_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _copy_runtime_file(source: Path, destination: Path) -> int:
    """Copy one stable regular file to a fresh inode without following links."""

    before = source.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ContainmentUnavailable(
            f"isolated recipe runtime source is not a regular file: {source}"
        )
    source_flags = os.O_RDONLY
    destination_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    for name in ("O_CLOEXEC", "O_NOFOLLOW"):
        value = getattr(os, name, 0)
        source_flags |= value
        destination_flags |= value
    source_fd = os.open(source, source_flags)
    destination_fd = -1
    try:
        opened = os.fstat(source_fd)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
        ):
            raise ContainmentUnavailable(
                f"isolated recipe runtime source changed before copy: {source}"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination_fd = os.open(destination, destination_flags, 0o400)
        copied = 0
        while True:
            chunk = os.read(source_fd, 1024 * 1024)
            if not chunk:
                break
            offset = 0
            while offset < len(chunk):
                written = os.write(destination_fd, chunk[offset:])
                if written < 1:
                    raise OSError("zero-byte runtime snapshot write")
                offset += written
            copied += len(chunk)
        after = os.fstat(source_fd)
        current = source.lstat()
        if (
            (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
            != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
            or copied != opened.st_size
        ):
            raise ContainmentUnavailable(
                f"isolated recipe runtime source changed during copy: {source}"
            )
        copied_info = os.fstat(destination_fd)
        if (
            not stat.S_ISREG(copied_info.st_mode)
            or copied_info.st_nlink != 1
            or copied_info.st_size != copied
            or (copied_info.st_dev, copied_info.st_ino) == (opened.st_dev, opened.st_ino)
        ):
            raise ContainmentUnavailable(
                f"isolated recipe runtime copy has unsafe inode identity: {destination}"
            )
        os.fchmod(destination_fd, opened.st_mode & 0o555 or 0o400)
        return copied
    except OSError as exc:
        raise ContainmentUnavailable(
            f"cannot materialize isolated recipe runtime file {source}: {exc}"
        ) from exc
    finally:
        if destination_fd >= 0:
            os.close(destination_fd)
        os.close(source_fd)


def _copy_runtime_root(source: Path, destination: Path) -> tuple[int, int]:
    """Byte-copy one editable package root, excluding non-runtime build material."""

    if source.is_symlink() or not source.is_dir():
        raise ContainmentUnavailable(
            f"isolated recipe runtime root is not a real directory: {source}"
        )
    destination.mkdir(parents=True, exist_ok=False)
    files = 0
    size = 0

    def fail_walk(error: OSError) -> None:
        raise ContainmentUnavailable(
            f"cannot traverse isolated recipe runtime root {source}: {error}"
        ) from error

    for current, directories, filenames in os.walk(
        source,
        followlinks=False,
        onerror=fail_walk,
    ):
        current_path = Path(current)
        relative = current_path.relative_to(source)
        kept_directories: list[str] = []
        for name in directories:
            child = current_path / name
            if name in _RUNTIME_COPY_IGNORED_DIRECTORIES:
                continue
            if child.is_symlink():
                raise ContainmentUnavailable(
                    f"isolated recipe runtime rejects directory symlink: {child}"
                )
            kept_directories.append(name)
            (destination / relative / name).mkdir(parents=True, exist_ok=True)
        directories[:] = kept_directories
        for name in filenames:
            source_file = current_path / name
            if source_file.suffix in _RUNTIME_COPY_IGNORED_SUFFIXES:
                continue
            if source_file.is_symlink():
                raise ContainmentUnavailable(
                    f"isolated recipe runtime rejects file symlink: {source_file}"
                )
            copied = _copy_runtime_file(
                source_file,
                destination / relative / name,
            )
            files += 1
            size += copied
    return files, size


def _mapped_runtime_path(
    path: Path,
    mappings: Sequence[tuple[Path, Path]],
) -> Path:
    for source, destination in sorted(
        mappings,
        key=lambda item: len(item[0].parts),
        reverse=True,
    ):
        if _path_within(path, source):
            return destination / path.relative_to(source)
    return path


def _isolate_darwin_recipe_runtime(stage: Path) -> _RuntimeSnapshot:
    """Snapshot editable package roots so no live worktree inode is granted."""

    started = time.monotonic()
    repository = _repository_root()
    live_search_paths = tuple(
        Path(path).resolve(strict=True)
        for path in darwin_python_search_paths(trust_mode="untrusted_recipe")
    )
    source_roots = tuple(
        root
        for root in _repository_runtime_read_roots(repository)
        if repository is not None
        and _path_within(root, repository)
        and root.relative_to(repository).parts[0] in {"apps", "packages"}
    )
    snapshot_root = stage / "recipe-runtime"
    snapshot_root.mkdir()
    mappings: list[tuple[Path, Path]] = []
    copied_files = 0
    copied_bytes = 0
    for source in source_roots:
        relative = source.relative_to(repository)
        destination = snapshot_root / relative
        files, size = _copy_runtime_root(source, destination)
        mappings.append((source, destination))
        copied_files += files
        copied_bytes += size

    search_paths = tuple(
        str(_mapped_runtime_path(path, mappings)) for path in live_search_paths
    )
    for path in map(Path, search_paths):
        if any(_path_within(path, source) for source, _destination in mappings):
            raise ContainmentUnavailable(
                f"isolated recipe runtime retained a live worktree search path: {path}"
            )
    live_launcher = Path(__file__).resolve().with_name("subprocess_entry.py")
    launcher_path = _mapped_runtime_path(live_launcher, mappings)
    if launcher_path == live_launcher or not launcher_path.is_file():
        raise ContainmentUnavailable(
            "isolated recipe runtime did not snapshot the containment launcher"
        )
    elapsed = time.monotonic() - started
    _LOGGER.debug(
        "materialized isolated recipe runtime: roots=%d files=%d bytes=%d elapsed_s=%.6f",
        len(mappings),
        copied_files,
        copied_bytes,
        elapsed,
    )
    return _RuntimeSnapshot(
        search_paths=search_paths,
        readable_roots=tuple(destination for _source, destination in mappings),
        launcher_path=launcher_path,
        copied_files=copied_files,
        copied_bytes=copied_bytes,
        elapsed_s=elapsed,
    )


def _run_contained(
    command: Sequence[str],
    *,
    timeout_s: float,
    writable_paths: Sequence[str | Path],
    readable_paths: Sequence[str | Path] = (),
    runtime_readable_paths: Sequence[str | Path] = (),
    trust_mode: TrustMode = "trusted_codegen",
    limits: ResourceLimits = DEFAULT_LIMITS,
    env: dict[str, str] | None = None,
    capabilities: ContainmentCapabilities | None = None,
    cancel_probe: Callable[[], bool] | None = None,
    deadline: float | None = None,
    launcher_ready_timeout_s: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> ContainedProcessResult:
    """Execute one argv without a shell, bounding its full process tree."""

    if trust_mode not in {
        "trusted_codegen",
        "untrusted_recipe",
        "generated_cad",
        "untrusted_document",
    }:
        raise ValueError(f"unknown trust mode {trust_mode!r}")
    if not command or not all(isinstance(item, str) and item for item in command):
        raise ValueError("contained command must be a non-empty argv of strings")
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
    ):
        raise ValueError("timeout_s must be positive")
    if launcher_ready_timeout_s is not None and (
        isinstance(launcher_ready_timeout_s, bool)
        or not isinstance(launcher_ready_timeout_s, (int, float))
        or not math.isfinite(launcher_ready_timeout_s)
        or launcher_ready_timeout_s <= 0
    ):
        raise ValueError("launcher_ready_timeout_s must be positive or None")
    if not callable(monotonic):
        raise TypeError("monotonic clock must be callable")
    # Resolve the CPU ceiling once, here, so the setrlimit payload below and the CPU monitor
    # further down read the same number. Two copies of "how long may this run" is what let a
    # 600 second wall die at 120 CPU seconds.
    limits = replace(
        limits, cpu_seconds=resolved_cpu_seconds(limits, timeout_s=timeout_s)
    )
    started = monotonic()
    process_deadline = started + float(timeout_s)
    if deadline is not None:
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline)
        ):
            raise ValueError("deadline must be a finite monotonic timestamp")
        process_deadline = min(process_deadline, float(deadline))
    if cancel_probe is not None and not callable(cancel_probe):
        raise TypeError("cancel_probe must be callable")
    capabilities = capabilities or detect_capabilities()
    darwin_readiness_active = capabilities.backend == "darwin-sandbox"
    if launcher_ready_timeout_s is not None and not darwin_readiness_active:
        raise ValueError(
            "launcher_ready_timeout_s requires the Darwin readiness protocol"
        )
    launcher_deadline = (
        started + float(launcher_ready_timeout_s)
        if launcher_ready_timeout_s is not None
        else None
    )

    def terminal_result(
        *,
        timed_out: bool = False,
        canceled: bool = False,
        finished_at: float | None = None,
    ) -> ContainedProcessResult:
        finished_at = monotonic() if finished_at is None else finished_at
        return ContainedProcessResult(
            returncode=-1,
            stdout="",
            stderr="",
            timed_out=timed_out,
            backend=capabilities.backend,
            canceled=canceled,
            resource_limit_exceeded="wall" if timed_out else None,
            resource_limit_configured_value=(
                max(0.0, process_deadline - started) if timed_out else None
            ),
            resource_limit_observed_value=(
                max(0.0, finished_at - started) if timed_out else None
            ),
            resource_limit_attribution="witnessed" if timed_out else None,
            launcher_ready=False if darwin_readiness_active else None,
            elapsed_s=max(0.0, finished_at - started),
            timeout_phase=(
                "launcher"
                if timed_out and darwin_readiness_active
                else "target"
                if timed_out
                else None
            ),
        )

    if cancel_probe is not None and cancel_probe():
        return terminal_result(canceled=True)
    pending_launcher_deadline = (
        min(process_deadline, launcher_deadline)
        if launcher_deadline is not None
        else process_deadline
    )
    now = monotonic()
    if now >= pending_launcher_deadline:
        return terminal_result(timed_out=True, finished_at=now)
    override = _dev_uncontained_override()
    effective_trust_mode = trust_mode
    if not capabilities.network_enforced:
        if trust_mode == "untrusted_document" or not override:
            raise ContainmentUnavailable(
                f"CAD no-network containment is unavailable on {capabilities.platform} "
                f"({capabilities.backend})"
            )
        _warn_dev_uncontained(capabilities, trust_mode)
    if trust_mode == "untrusted_recipe" and not capabilities.strong_untrusted:
        if not override:
            raise ContainmentUnavailable(
                f"untrusted recipe containment is unavailable on {capabilities.platform} "
                f"({capabilities.backend})"
            )
        _warn_dev_uncontained(capabilities, trust_mode)
        # Owner-authorized local dev: run under the strongest profile the host
        # can provide (network + filesystem-write, same as trusted CAD codegen).
        # The strict untrusted_recipe SOURCE policy above still vets the recipe.
        effective_trust_mode = "trusted_codegen"
    if trust_mode == "generated_cad" and not capabilities.strong_generated_cad:
        raise ContainmentUnavailable(
            f"generated CAD containment is unavailable on {capabilities.platform} "
            f"({capabilities.backend})"
        )
    if (
        trust_mode == "untrusted_document"
        and not capabilities.strong_untrusted_document
    ):
        raise ContainmentUnavailable(
            f"untrusted document containment is unavailable on {capabilities.platform} "
            f"({capabilities.backend})"
        )
    if trust_mode == "untrusted_document" and writable_paths:
        raise ValueError("untrusted document containment forbids caller-writable roots")
    if trust_mode != "untrusted_document" and runtime_readable_paths:
        raise ValueError("runtime-readable roots are reserved for untrusted documents")

    writable = [Path(path).resolve() for path in writable_paths]
    for path in writable:
        path.mkdir(parents=True, exist_ok=True)
    readable = [Path(path).resolve(strict=True) for path in readable_paths]
    if any(not path.is_dir() for path in readable):
        raise ValueError("contained readable paths must be existing directories")
    runtime_readable = [
        Path(path).resolve(strict=True) for path in runtime_readable_paths
    ]
    if trust_mode in {"untrusted_recipe", "generated_cad", "untrusted_document"}:
        runtime_readable.insert(0, Path(__file__).resolve().parent)
        runtime_readable = list(dict.fromkeys(runtime_readable))
    if any(not path.is_dir() for path in runtime_readable):
        raise ValueError("contained runtime-readable paths must be directories")

    requested_command = list(command)
    strict_darwin = (
        capabilities.backend == "darwin-sandbox"
        and effective_trust_mode
        in {
            "untrusted_recipe",
            "generated_cad",
            "untrusted_document",
        }
    )
    if strict_darwin:
        try:
            supplied_executable = Path(requested_command[0]).resolve(strict=True)
            active_executable = Path(sys.executable).resolve(strict=True)
        except OSError:
            pass
        else:
            if supplied_executable == active_executable:
                requested_command[0] = canonical_darwin_python_executable()

    with tempfile.TemporaryDirectory(prefix="lattice-contained-") as temporary:
        stage = Path(temporary).resolve()
        (stage / "cache").mkdir()
        child_env = _safe_environment(stage, env)
        darwin_profile_trust_mode = effective_trust_mode
        launcher_entry = Path(__file__).resolve().with_name("subprocess_entry.py")
        if strict_darwin:
            if effective_trust_mode == "untrusted_recipe":
                snapshot = _isolate_darwin_recipe_runtime(stage)
                search_paths = snapshot.search_paths
                runtime_readable = list(snapshot.readable_roots)
                launcher_entry = snapshot.launcher_path
                darwin_profile_trust_mode = "generated_cad"
            else:
                search_paths = darwin_python_search_paths(
                    trust_mode=effective_trust_mode,
                    runtime_readable_paths=runtime_readable,
                )
            if search_paths:
                child_env["PYTHONPATH"] = os.pathsep.join(search_paths)
            if len(requested_command) >= 4 and requested_command[1:3] == ["-I", "-m"]:
                module_name = requested_command[3]
                module_arguments = requested_command[4:]
                isolated_module_bootstrap = (
                    "import json,runpy,sys;"
                    "paths=json.loads(sys.argv[1]);"
                    "module=sys.argv[2];"
                    "arguments=sys.argv[3:];"
                    "sys.path[:0]=paths;"
                    "sys.argv=[module,*arguments];"
                    "runpy.run_module(module,run_name='__main__',alter_sys=True)"
                )
                requested_command = [
                    requested_command[0],
                    "-I",
                    "-c",
                    isolated_module_bootstrap,
                    json.dumps(search_paths),
                    module_name,
                    *module_arguments,
                ]
        bootstrap = {
            "command": requested_command,
            "limits": asdict(limits),
            "network_backend": (
                "linux-seccomp"
                if capabilities.backend == "linux-seccomp"
                and capabilities.network_enforced
                else None
            ),
            "environment": child_env,
            "ready_fd": None,
        }
        bootstrap_path = stage / "bootstrap.json"
        launcher_python = (
            canonical_darwin_python_executable() if strict_darwin else sys.executable
        )
        argv = [
            launcher_python,
            str(launcher_entry),
            str(bootstrap_path),
        ]
        darwin_profile: str | None = None
        if capabilities.backend == "darwin-sandbox":
            profile_path = stage / "sandbox.sb"
            darwin_profile = get_darwin_profile(
                trust_mode=darwin_profile_trust_mode,
                stage=stage,
                writable_paths=writable,
                readable_paths=readable,
                runtime_readable_paths=runtime_readable,
            )
            profile_path.write_text(darwin_profile, encoding="utf-8")
            if darwin_profile_trust_mode in {
                "untrusted_recipe",
                "generated_cad",
                "untrusted_document",
            }:
                try:
                    validate_darwin_untrusted_hardlink_safety(
                        stage=stage,
                        writable_paths=writable,
                        readable_paths=readable,
                        runtime_readable_paths=runtime_readable,
                        include_repository=False,
                    )
                except ValueError as exc:
                    raise ContainmentUnavailable(
                        f"Darwin untrusted hardlink preflight failed: {exc}"
                    ) from exc
            argv = ["/usr/bin/sandbox-exec", "-f", str(profile_path), *argv]
        elif (
            capabilities.backend == "linux-seccomp"
            and capabilities.filesystem_write_enforced
            and (
                capabilities.strong_untrusted_document
                if effective_trust_mode == "untrusted_document"
                else capabilities.strong_untrusted
            )
        ):
            # The strong launcher executes the requested command directly.  A
            # supervisor cannot safely sit between seccomp and the target when
            # untrusted mode denies fork/vfork/process-shaped clone calls.
            argv = run_contained_linux_hook(
                command,
                stage,
                writable,
                child_env,
                readable_paths=[*readable, *runtime_readable],
                limits=asdict(limits),
                restrict_processes=effective_trust_mode
                in {"untrusted_recipe", "generated_cad", "untrusted_document"},
            )

        if cancel_probe is not None and cancel_probe():
            return terminal_result(canceled=True)
        now = monotonic()
        if now >= pending_launcher_deadline:
            return terminal_result(timed_out=True, finished_at=now)

        ready_read_fd: int | None = None
        ready_write_fd: int | None = None
        popen_kwargs: dict[str, object] = {}
        if darwin_profile is not None:
            ready_read_fd, ready_write_fd = os.pipe()
            bootstrap["ready_fd"] = ready_write_fd
            popen_kwargs["pass_fds"] = (ready_write_fd,)
        bootstrap_path.write_text(json.dumps(bootstrap), encoding="utf-8")
        try:
            process = subprocess.Popen(
                argv,
                cwd=stage,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                close_fds=True,
                **popen_kwargs,
            )
        except OSError as exc:
            if ready_read_fd is not None:
                os.close(ready_read_fd)
            if ready_write_fd is not None:
                os.close(ready_write_fd)
            if darwin_profile is None:
                raise
            _LOGGER.warning(
                "Darwin sandbox failed to start: %s\nGenerated profile:\n%s",
                exc,
                darwin_profile,
            )
            raise ContainmentUnavailable(
                f"Darwin sandbox failed to start: {exc}"
            ) from exc
        except BaseException:
            if ready_read_fd is not None:
                os.close(ready_read_fd)
            if ready_write_fd is not None:
                os.close(ready_write_fd)
            raise
        if ready_write_fd is not None:
            os.close(ready_write_fd)
        ready_buffer = bytearray()
        launcher_ready_lock = threading.Lock()
        launcher_ready_at: float | None = None

        def launcher_ready_observed_at() -> float | None:
            with launcher_ready_lock:
                return launcher_ready_at

        def drain_ready() -> None:
            nonlocal launcher_ready_at
            if ready_read_fd is None:
                return
            try:
                while len(ready_buffer) < 2:
                    chunk = os.read(ready_read_fd, 2 - len(ready_buffer))
                    if not chunk:
                        break
                    ready_buffer.extend(chunk)
                if bytes(ready_buffer) == b"1":
                    observed_at = monotonic()
                    with launcher_ready_lock:
                        launcher_ready_at = observed_at
            finally:
                os.close(ready_read_fd)

        ready_thread = threading.Thread(target=drain_ready, daemon=True)
        ready_thread.start()
        stdout_buffer = bytearray()
        stderr_buffer = bytearray()
        output_lock = threading.Lock()
        output_exceeded = threading.Event()
        captured = 0

        def drain(stream, destination: bytearray) -> None:
            nonlocal captured
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    return
                with output_lock:
                    remaining = max(0, limits.output_bytes - captured)
                    if remaining:
                        accepted = chunk[:remaining]
                        destination.extend(accepted)
                        captured += len(accepted)
                    if len(chunk) > remaining:
                        output_exceeded.set()
                        _terminate_process_group(process)
                        return

        stdout_thread = threading.Thread(
            target=drain, args=(process.stdout, stdout_buffer), daemon=True
        )
        stderr_thread = threading.Thread(
            target=drain, args=(process.stderr, stderr_buffer), daemon=True
        )
        stdout_thread.start()
        stderr_thread.start()
        timed_out = False
        canceled = False
        timeout_phase: Literal["launcher", "target"] | None = None
        resource_limit_exceeded: str | None = None
        resource_limit_configured_value: int | float | None = None
        resource_limit_observed_value: int | float | None = None
        resource_limit_attribution: Literal["witnessed", "inferred"] | None = None
        resource_limit_inference_threshold: int | float | None = None
        cpu_limit = float(limits.cpu_seconds)
        cpu_seconds_observed: float | None = None
        cpu_monitor_active = platform.system() in {"Darwin", "Linux"}
        memory_limit = (
            limits.address_space_bytes
            if capabilities.backend == "darwin-sandbox"
            and limits.address_space_bytes is not None
            else None
        )
        memory_probe_failures = 0
        process_completed_at: float | None = None

        def launcher_ready_on_time() -> bool:
            ready_at = launcher_ready_observed_at()
            if ready_at is not None and process_completed_at is not None:
                # The trusted launcher writes and closes the marker before it
                # execs the target.  If a completed child beats the deadline,
                # its completion is a causal upper bound when the reader
                # thread itself was scheduled late.
                ready_at = min(ready_at, process_completed_at)
            return (
                ready_at is not None
                and ready_at <= process_deadline
                and (launcher_deadline is None or ready_at <= launcher_deadline)
            )

        try:
            while process.poll() is None:
                if cpu_monitor_active:
                    observed_cpu = _process_cpu_seconds(process.pid)
                    if observed_cpu is not None:
                        cpu_seconds_observed = observed_cpu
                if cancel_probe is not None and cancel_probe():
                    canceled = True
                    _terminate_process_group(process)
                    process.wait()
                    break
                if memory_limit is not None:
                    resident_bytes = _darwin_resident_bytes(process.pid)
                    if resident_bytes is None:
                        memory_probe_failures += 1
                        if memory_probe_failures >= 3 and process.poll() is None:
                            resource_limit_exceeded = "memory-monitor-unavailable"
                            _terminate_process_group(process)
                            process.wait()
                            break
                    else:
                        memory_probe_failures = 0
                        if resident_bytes > memory_limit:
                            resource_limit_exceeded = "memory"
                            resource_limit_configured_value = memory_limit
                            resource_limit_observed_value = resident_bytes
                            resource_limit_attribution = "witnessed"
                            _terminate_process_group(process)
                            process.wait()
                            break
                ready_on_time = launcher_ready_on_time()
                active_deadline = process_deadline
                if not ready_on_time and launcher_deadline is not None:
                    active_deadline = min(active_deadline, launcher_deadline)
                remaining = active_deadline - monotonic()
                if remaining <= 0:
                    if (
                        active_deadline < process_deadline
                        and launcher_ready_on_time()
                    ):
                        continue
                    raise subprocess.TimeoutExpired(argv, timeout_s)
                poll_required = (
                    cancel_probe is not None
                    or cpu_monitor_active
                    or memory_limit is not None
                    or (launcher_deadline is not None and not ready_on_time)
                )
                wait_for = min(0.05, remaining) if poll_required else remaining
                try:
                    process.wait(timeout=wait_for)
                except subprocess.TimeoutExpired:
                    if not poll_required:
                        raise
                    continue
        except subprocess.TimeoutExpired:
            timed_out = True
            timeout_phase = (
                "launcher"
                if darwin_profile is not None and not launcher_ready_on_time()
                else "target"
            )
            _terminate_process_group(process)
            process.wait()
        finally:
            process_completed_at = monotonic()
            # A direct child can exit after forking a silent descendant. Pipes
            # remain inherited and would otherwise keep reader threads blocked;
            # kill the entire session even after a zero direct return code.
            _terminate_process_group(process)
            stdout_thread.join(timeout=5)
            stderr_thread.join(timeout=5)
            ready_thread.join(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()

        cpu_limit_signal = getattr(signal, "SIGXCPU", None)
        signaled_cpu_limit = (
            cpu_limit_signal is not None
            and process.returncode == -int(cpu_limit_signal)
        )
        cpu_inference_threshold = max(0.0, cpu_limit - 0.5)
        hard_killed_at_cpu_limit = (
            process.returncode == -int(signal.SIGKILL)
            and cpu_seconds_observed is not None
            and cpu_seconds_observed >= cpu_inference_threshold
        )
        if (
            not timed_out
            and not canceled
            and resource_limit_exceeded is None
            and not output_exceeded.is_set()
            and (signaled_cpu_limit or hard_killed_at_cpu_limit)
        ):
            resource_limit_exceeded = "cpu"
            resource_limit_configured_value = cpu_limit
            resource_limit_observed_value = (
                max(max(1.0, cpu_limit - 1.0), cpu_seconds_observed or 0.0)
                if signaled_cpu_limit
                else cpu_seconds_observed
            )
            resource_limit_attribution = (
                "witnessed" if signaled_cpu_limit else "inferred"
            )
            resource_limit_inference_threshold = (
                None if signaled_cpu_limit else cpu_inference_threshold
            )

        observed_launcher_ready_at = launcher_ready_observed_at()
        if (
            not timed_out
            and not canceled
            and resource_limit_exceeded is None
            and not output_exceeded.is_set()
        ):
            assert process_completed_at is not None
            ready_on_time = launcher_ready_on_time()
            if darwin_profile is not None and not ready_on_time and (
                launcher_deadline is not None
                or process_completed_at >= pending_launcher_deadline
                or (
                    observed_launcher_ready_at is not None
                    and observed_launcher_ready_at >= pending_launcher_deadline
                )
            ):
                timed_out = True
                timeout_phase = "launcher"
            elif ready_on_time and process_completed_at >= process_deadline:
                timed_out = True
                timeout_phase = "target"
            elif darwin_profile is None and process_completed_at >= process_deadline:
                timed_out = True
                timeout_phase = "target"

        elapsed_s = max(0.0, monotonic() - started)
        if timed_out:
            resource_limit_exceeded = "wall"
            resource_limit_configured_value = max(0.0, process_deadline - started)
            resource_limit_observed_value = elapsed_s
            resource_limit_attribution = "witnessed"

        stdout_text = stdout_buffer.decode("utf-8", errors="replace")
        stderr_text = stderr_buffer.decode("utf-8", errors="replace")
        if resource_limit_exceeded is not None:
            suffix = (
                _resource_limit_diagnostic(
                    resource_limit_exceeded,
                    resource_limit_configured_value,
                    resource_limit_observed_value,
                    resource_limit_attribution,
                    resource_limit_inference_threshold,
                )
                if resource_limit_exceeded in {"cpu", "wall", "memory"}
                else f"containment {resource_limit_exceeded} limit exceeded"
            )
            stderr_text = f"{stderr_text.rstrip()}\n{suffix}\n".lstrip()
        launcher_ready = (
            None
            if darwin_profile is None
            else bytes(ready_buffer) == b"1"
            and observed_launcher_ready_at is not None
        )
        if darwin_profile is not None and _darwin_sandbox_rejected(
            process.returncode,
            stderr_text,
            launcher_ready=bool(launcher_ready),
        ):
            _LOGGER.warning(
                "Darwin sandbox profile was rejected with exit %s: %s\nGenerated profile:\n%s",
                process.returncode,
                stderr_text.strip(),
                darwin_profile,
            )
            raise ContainmentUnavailable(
                f"Darwin sandbox rejected the generated containment profile: {stderr_text.strip()}"
            )

        return ContainedProcessResult(
            returncode=process.returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            timed_out=timed_out,
            backend=capabilities.backend,
            output_truncated=output_exceeded.is_set(),
            canceled=canceled,
            resource_limit_exceeded=resource_limit_exceeded,
            resource_limit_configured_value=resource_limit_configured_value,
            resource_limit_observed_value=resource_limit_observed_value,
            resource_limit_attribution=resource_limit_attribution,
            resource_limit_inference_threshold=resource_limit_inference_threshold,
            launcher_ready=launcher_ready,
            launcher_ready_elapsed_s=(
                max(0.0, observed_launcher_ready_at - started)
                if observed_launcher_ready_at is not None
                else None
            ),
            elapsed_s=elapsed_s,
            timeout_phase=timeout_phase,
        )


def _darwin_probe_capabilities() -> ContainmentCapabilities:
    """Return provisional bits for non-recursive exact Darwin self-tests."""

    return ContainmentCapabilities(
        platform="Darwin",
        backend="darwin-sandbox",
        resource_limits=True,
        network_enforced=True,
        filesystem_write_enforced=True,
        process_limit_enforced=False,
        strong_untrusted=True,
        strong_untrusted_document=True,
        strong_generated_cad=True,
    )


def _repository_probe_paths(fallback: Path) -> tuple[Path, Path, Path]:
    """Locate concrete checkout data without granting it to the child."""

    source = Path(__file__).resolve()
    for candidate in source.parents:
        git_metadata = candidate / ".git"
        repository_file = candidate / "AGENTS.md"
        if not git_metadata.exists() or not repository_file.is_file():
            continue
        if git_metadata.is_dir():
            git_file = git_metadata / "HEAD"
            if not git_file.is_file():
                continue
        else:
            git_file = git_metadata
        return candidate, repository_file, git_file
    return fallback.parent, fallback, fallback


@lru_cache(maxsize=1)
def _validate_darwin_generated_launch() -> bool:
    """Prove the exact generated-CAD bootstrap and runtime grant end to end."""

    if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        return False
    try:
        with tempfile.TemporaryDirectory(
            prefix="lattice-generated-launch-probe-"
        ) as temporary:
            root = Path(temporary).resolve()
            input_root = root / "input"
            output_root = root / "output"
            private_root = root / "private"
            input_root.mkdir()
            output_root.mkdir()
            private_root.mkdir()
            staged_input = input_root / "request.txt"
            staged_input.write_text("staged-input", encoding="utf-8")
            unauthorized_read = private_root / "secret.txt"
            unauthorized_read.write_text("secret", encoding="utf-8")
            unauthorized_write = private_root / "escape.txt"
            symlink_target = private_root / "symlink-target.txt"
            symlink_escape = output_root / "escape-link"
            symlink_escape.symlink_to(symlink_target)
            repository_root, repository_file, git_file = _repository_probe_paths(
                unauthorized_read
            )
            runtime_parent = Path(__file__).resolve().parent.parent
            descriptor = os.open(unauthorized_read, os.O_RDONLY)
            try:
                result = _run_contained(
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        "cad_runner.generated_containment_probe",
                        str(staged_input),
                        str(output_root / "probe.step"),
                        str(output_root / "probe.stl"),
                        str(unauthorized_read),
                        str(repository_file),
                        str(git_file),
                        str(unauthorized_write),
                        str(symlink_escape),
                        str(runtime_parent),
                        str(repository_root),
                        str(descriptor),
                    ],
                    timeout_s=300,
                    launcher_ready_timeout_s=30,
                    writable_paths=(output_root,),
                    readable_paths=(input_root, output_root),
                    trust_mode="generated_cad",
                    capabilities=_darwin_probe_capabilities(),
                    env={
                        "ANTHROPIC_API_KEY": "must-not-cross",
                        "AWS_SECRET_ACCESS_KEY": "must-not-cross",
                        "OPENAI_API_KEY": "must-not-cross",
                        "PYTHONPATH": str(repository_root),
                        "ZAI_API_KEY": "must-not-cross",
                    },
                )
            finally:
                os.close(descriptor)
            if (
                result.returncode != 0
                or result.timed_out
                or result.launcher_ready is not True
            ):
                bounded_stderr = (
                    result.stderr.strip().encode("utf-8")[:4096].decode(
                        "utf-8", errors="replace"
                    )
                )
                _LOGGER.warning(
                    "exact Darwin generated-CAD launch probe failed: "
                    "rc=%s timed_out=%s phase=%s launcher_ready=%s "
                    "launcher_ready_elapsed_s=%s elapsed_s=%s "
                    "resource_limit_exceeded=%s output_truncated=%s stderr=%s",
                    result.returncode,
                    result.timed_out,
                    result.timeout_phase,
                    result.launcher_ready,
                    result.launcher_ready_elapsed_s,
                    result.elapsed_s,
                    result.resource_limit_exceeded,
                    result.output_truncated,
                    bounded_stderr,
                )
                return False
            outcomes = json.loads(result.stdout)
            volume = outcomes.pop("cadquery_volume_mm3", None)
            if not isinstance(volume, (int, float)) or not math.isclose(
                float(volume), 24.0, rel_tol=0.0, abs_tol=1e-7
            ):
                return False
            if not outcomes or not all(value is True for value in outcomes.values()):
                _LOGGER.warning(
                    "exact Darwin generated-CAD launch returned unexpected outcomes: %r",
                    outcomes,
                )
                return False
            if unauthorized_write.exists() or symlink_target.exists():
                return False

            from OCP.IFSelect import IFSelect_ReturnStatus
            from OCP.STEPControl import STEPControl_Reader
            from OCP.StlAPI import StlAPI_Reader
            from OCP.TopoDS import TopoDS_Shape

            step_reader = STEPControl_Reader()
            if (
                step_reader.ReadFile(str(output_root / "probe.step"))
                != IFSelect_ReturnStatus.IFSelect_RetDone
                or step_reader.TransferRoots() <= 0
                or step_reader.OneShape().IsNull()
            ):
                return False
            stl_shape = TopoDS_Shape()
            if not StlAPI_Reader().Read(stl_shape, str(output_root / "probe.stl")):
                return False
            return not stl_shape.IsNull()
    except Exception as exc:
        # Capability discovery is a fail-closed boundary.  Native CadQuery/OCP
        # bindings may raise provider-specific Exception subclasses in addition
        # to Python's ordinary import, I/O, and protocol errors.
        _LOGGER.warning("exact Darwin generated-CAD launch failed closed: %s", exc)
        return False


@lru_cache(maxsize=1)
def _validate_darwin_generated_memory_limit() -> bool:
    """Prove that the parent kills the actual sandbox child at its RSS bound."""

    if platform.system() != "Darwin" or not Path("/usr/bin/sandbox-exec").is_file():
        return False
    limits = ResourceLimits(address_space_bytes=64 * 1024 * 1024)
    try:
        result = _run_contained(
            [
                sys.executable,
                "-I",
                "-c",
                "import time; allocation=bytearray(256*1024*1024); time.sleep(5)",
            ],
            timeout_s=10,
            writable_paths=(),
            trust_mode="trusted_codegen",
            capabilities=_darwin_probe_capabilities(),
            limits=limits,
        )
    except (ContainmentUnavailable, OSError, ValueError) as exc:
        _LOGGER.warning("Darwin generated-CAD memory probe failed closed: %s", exc)
        return False
    return (
        result.resource_limit_exceeded == "memory"
        and result.returncode != 0
        and not result.timed_out
    )


def reset_generated_cad_probe_cache() -> None:
    """Clear the memoized generated-CAD containment probes.

    The profile, launch, and memory-limit probes spawn real sandboxed children,
    so they can fail transiently when the host is saturated -- for example
    while the desktop app is still compiling and then starts its backend.
    Those results are memoized, so without this a single transient failure
    disables generated CAD for the whole process lifetime. Clearing every
    generated-CAD memo lets a caller re-probe instead of retaining a
    load-induced failure.
    """

    validate_darwin_strong_generated_cad.cache_clear()
    _validate_darwin_generated_launch.cache_clear()
    _validate_darwin_generated_memory_limit.cache_clear()

