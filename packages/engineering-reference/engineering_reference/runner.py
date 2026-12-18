"""A small, real bounded-subprocess runner for offline vendored-PDF parsing.

``research_tools.PypdfDocumentParser`` requires an injected
``BoundedProcessRunner``; the repository has no production implementation of
that protocol yet (only a test fixture exists). Building the full sandbox the
PDF document contract describes for a live, network-facing, arbitrary
third-party document — OS-level network denial, a private mount namespace,
etc. — is a different, larger threat model than this package's actual job:
parsing a handful of pages we already vendored and sha256-verified ourselves,
completely offline, as a one-time build step.

This runner is the proportionate honest subset: real POSIX resource limits
(CPU, address space, open files, process count) applied via ``preexec_fn``,
a real wall-clock timeout with full process-group termination, and a real
output-size cap. It does not attempt OS-level network denial — pypdf itself
makes no network calls when parsing a local file, and every path this runner
touches is already local, hash-verified, and non-executable. Callers should
not reuse this runner for untrusted third-party documents fetched live; it is
scoped to this package's offline vendoring workflow.

The reservation governor is likewise a minimal in-process stand-in: it always
grants capacity. There is no concurrent multi-tenant load in this build
tool, so tracking real capacity would be complexity without a corresponding
risk it defends against.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass

from research_tools.document_contracts import DocumentSourceKind
from research_tools.document_parser import BoundedProcessRequest, BoundedProcessResult

try:
    import resource

    _RESOURCE_AVAILABLE = True
except ImportError:  # pragma: no cover - non-POSIX platforms
    resource = None  # type: ignore[assignment]
    _RESOURCE_AVAILABLE = False

BACKEND = "engineering-reference.local-offline-subprocess-runner/v1"


class LocalOfflineBoundedRunner:
    """Runs the pypdf worker as a resource-limited local child process."""

    backend = BACKEND

    @property
    def operational(self) -> bool:
        return _RESOURCE_AVAILABLE

    def run(
        self,
        request: BoundedProcessRequest,
        *,
        cancel: object | None,
        deadline: float | None,
    ) -> BoundedProcessResult:
        if not self.operational:
            raise RuntimeError("the local offline bounded runner requires POSIX resource limits")
        timeout = request.timeout_seconds
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("bounded process deadline already elapsed")
            timeout = min(timeout, remaining)

        limits = request

        def _apply_limits() -> None:
            os.setsid()
            _try_setrlimit(resource.RLIMIT_CPU, limits.cpu_seconds)
            _try_setrlimit(resource.RLIMIT_AS, limits.memory_bytes)
            _try_setrlimit(resource.RLIMIT_NOFILE, limits.open_files)
            _try_setrlimit(resource.RLIMIT_NPROC, limits.process_count + 4)

        environment: dict[str, str] = {}
        path = os.environ.get("PATH")
        if path:
            environment["PATH"] = path
        environment.update(dict(request.environment))
        started = time.monotonic()
        process = subprocess.Popen(
            list(request.argv),
            cwd=str(request.cwd),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            preexec_fn=_apply_limits,
        )
        try:
            stdout_bytes, stderr_bytes = process.communicate(timeout=timeout)
            duration_ms = int((time.monotonic() - started) * 1_000)
            stdout = stdout_bytes.decode("utf-8", errors="replace")
            output_truncated = len(stdout_bytes) > limits.output_bytes
            if output_truncated:
                stdout = stdout[: limits.output_bytes]
            return BoundedProcessResult(
                returncode=process.returncode,
                stdout=stdout,
                stderr=stderr_bytes.decode("utf-8", errors="replace")[:4_000],
                duration_ms=duration_ms,
                backend=self.backend,
                output_truncated=output_truncated,
            )
        except subprocess.TimeoutExpired:
            _kill_process_tree(process.pid)
            process.communicate()
            duration_ms = int((time.monotonic() - started) * 1_000)
            return BoundedProcessResult(
                returncode=-1,
                stdout="",
                stderr="bounded process exceeded its wall-clock timeout",
                duration_ms=duration_ms,
                backend=self.backend,
                timed_out=True,
            )


def _kill_process_tree(pid: int) -> None:
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _try_setrlimit(which: int, hard_value: int) -> None:
    try:
        _, current_hard = resource.getrlimit(which)
        new_hard = hard_value if current_hard == resource.RLIM_INFINITY else min(hard_value, current_hard)
        resource.setrlimit(which, (new_hard, new_hard))
    except (ValueError, OSError):  # pragma: no cover - platform-dependent limit support
        pass


@dataclass(frozen=True, slots=True)
class _AlwaysGrantedReservation:
    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        return None


class SingleOperatorGovernor:
    """Always-available admission governor for a single offline build tool."""

    operational = True
    backend = "engineering-reference.single-operator-governor/v1"

    def reserve(
        self,
        operation_id: str,
        *,
        source_kind: DocumentSourceKind,
        deadline: float,
    ) -> _AlwaysGrantedReservation:
        del operation_id, source_kind, deadline
        return _AlwaysGrantedReservation()


def python_executable() -> str:
    return sys.executable


__all__ = [
    "BACKEND",
    "LocalOfflineBoundedRunner",
    "SingleOperatorGovernor",
    "python_executable",
]
