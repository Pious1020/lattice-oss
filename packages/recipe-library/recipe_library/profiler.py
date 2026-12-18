"""Low-overhead performance profiling for recipe compilation.

The profiler has two independent layers:

* :class:`PerformanceProfiler` records the parse, compile, and export phases of
  in-process work with a monotonic nanosecond clock.
* :func:`profile_subprocess` supervises an isolated compiler process and adds
  wall-clock, process-tree CPU/peak-memory, exit, and limit information.
* :class:`MetricsLedger` retains versioned strict-JSON records for persistence.

Only integer nanoseconds are accumulated on the timing hot path.  Conversion
to microseconds and milliseconds happens when a snapshot is requested.
"""

from __future__ import annotations

import base64
import codecs
from collections import deque
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
import json
import locale
import math
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, BinaryIO, Callable, Final, Iterable, Mapping, Sequence


Clock = Callable[[], int]

STANDARD_PHASES: Final[tuple[str, ...]] = ("parse", "compile", "export")
PROFILE_SCHEMA_VERSION: Final[int] = 2
_MAX_JSON_FLOAT: Final[float] = float.fromhex("0x1.fffffffffffffp+1023")
_MAX_TELEMETRY_INTEGER: Final[int] = 9_223_372_036_854_775_807
_MAX_PORTABLE_WAIT_MS: Final[float] = 4_294_000_000.0
_MIN_SAMPLE_INTERVAL_MS: Final[float] = 1.0
_LINUX_SAMPLE_BUDGET_NS: Final[int] = 100_000_000
_LINUX_MAX_PROCESSES_PER_SAMPLE: Final[int] = 4_096
_LINUX_MAX_THREADS_PER_SAMPLE: Final[int] = 16_384
_LINUX_MAX_CHILDREN_BYTES: Final[int] = 1_048_576
_POSIX_GROUP_SCAN_MAX_PROCESSES: Final[int] = 65_536
_FORCE_SETTLE_S: Final[float] = 0.1
_SUPERVISION_POLL_S: Final[float] = 0.1
_PHASE_ALIASES: Final[Mapping[str, str]] = {
    "parse": "parse",
    "parsing": "parse",
    "compile": "compile",
    "compilation": "compile",
    "export": "export",
    "exporting": "export",
}


def _canonical_phase(name: str) -> str:
    """Return a stable phase name and reject empty or non-string values."""

    if not isinstance(name, str):
        raise TypeError("phase name must be a string")
    normalized = name.strip().lower()
    if not normalized:
        raise ValueError("phase name must not be empty")
    return _PHASE_ALIASES.get(normalized, normalized)


def _ceil_seconds_to_ns(seconds: float) -> int:
    """Convert a non-negative duration without shortening it."""

    return math.ceil(max(0.0, seconds) * 1_000_000_000)


def _ceil_milliseconds_to_ns(milliseconds: float) -> int:
    """Convert milliseconds before division can underflow to zero."""

    return math.ceil(max(0.0, milliseconds) * 1_000_000)


def _finite_ratio(numerator: int | float, denominator: int | float) -> float:
    try:
        value = numerator / denominator
    except OverflowError:
        return _MAX_JSON_FLOAT
    return value if math.isfinite(value) else _MAX_JSON_FLOAT


def _finite_scaled_ratio(
    numerator: int,
    denominator: int | float,
    *,
    denominator_scale: int,
) -> float:
    """Divide integers before float conversion, preserving huge-value ratios."""

    if isinstance(denominator, int):
        return _finite_ratio(numerator, denominator * denominator_scale)
    denominator_numerator, denominator_denominator = denominator.as_integer_ratio()
    return _finite_ratio(
        numerator * denominator_denominator,
        denominator_numerator * denominator_scale,
    )


def _is_finite_number(value: int | float) -> bool:
    """Check numeric finiteness without coercing arbitrarily large integers."""

    return isinstance(value, int) or math.isfinite(value)


@dataclass(frozen=True, slots=True)
class PhaseMetric:
    """Aggregated timing for one execution phase."""

    name: str
    duration_ns: int
    invocations: int
    failures: int = 0

    def __post_init__(self) -> None:
        if self.name != _canonical_phase(self.name):
            raise ValueError("phase metric name must be canonical")
        for field_name, value in (
            ("duration_ns", self.duration_ns),
            ("invocations", self.invocations),
            ("failures", self.failures),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{field_name} must be an integer")
            if value < 0:
                raise ValueError(f"{field_name} must not be negative")
            if value > _MAX_TELEMETRY_INTEGER:
                raise ValueError(f"{field_name} exceeds the telemetry range")
        if self.failures > self.invocations:
            raise ValueError("failures must not exceed invocations")

    @property
    def duration_us(self) -> int:
        """Whole microseconds spent in this phase."""

        return self.duration_ns // 1_000

    @property
    def duration_ms(self) -> float:
        """Milliseconds spent in this phase."""

        return _finite_ratio(self.duration_ns, 1_000_000)

    def to_record(self) -> dict[str, int | float | str]:
        """Return a JSON-safe metrics record."""

        return {
            "name": self.name,
            "duration_ns": self.duration_ns,
            "duration_us": self.duration_us,
            "duration_ms": self.duration_ms,
            "invocations": self.invocations,
            "failures": self.failures,
        }


def _phase_metric_delta(
    before: Iterable[PhaseMetric], after: Iterable[PhaseMetric]
) -> tuple[PhaseMetric, ...]:
    """Return nonnegative per-run deltas while preserving final phase order."""

    baseline = {metric.name: metric for metric in before}
    deltas: list[PhaseMetric] = []
    for metric in after:
        previous = baseline.get(metric.name)
        duration_ns = metric.duration_ns - (
            0 if previous is None else previous.duration_ns
        )
        invocations = metric.invocations - (
            0 if previous is None else previous.invocations
        )
        failures = metric.failures - (0 if previous is None else previous.failures)
        invocations = max(0, invocations)
        deltas.append(
            PhaseMetric(
                name=metric.name,
                duration_ns=max(0, duration_ns),
                invocations=invocations,
                failures=min(invocations, max(0, failures)),
            )
        )
    return tuple(deltas)


class _PhaseTimer(AbstractContextManager["_PhaseTimer"]):
    """Single-use phase context created by :class:`PerformanceProfiler`."""

    __slots__ = ("_failed", "_name", "_owner", "_started_ns")

    def __init__(self, owner: "PerformanceProfiler", name: str) -> None:
        self._owner = owner
        self._name = name
        self._started_ns: int | None = None
        self._failed = False

    def __enter__(self) -> "_PhaseTimer":
        if self._started_ns is not None:
            raise RuntimeError("a phase timer cannot be entered more than once")
        self._started_ns = self._owner._begin(self._name)
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        started_ns = self._started_ns
        if started_ns is None:
            raise RuntimeError("phase timer exited before it was entered")
        self._owner._finish(
            self._name,
            started_ns,
            failed=self._failed or exc_type is not None,
        )
        return None

    def mark_failed(self) -> None:
        """Count a non-exception process outcome as a failed phase."""

        self._failed = True


class PerformanceProfiler:
    """Accumulate high-precision execution phase timings.

    ``phase()`` records elapsed time even when the wrapped operation raises and
    never suppresses that exception.  Sequential invocations are aggregated.
    The same phase cannot be active recursively because that would make its
    aggregate ambiguous; different phases may be nested.

    A clock can be injected for deterministic callers and tests.  It must use
    nanosecond units and should be monotonic.  Instances are intentionally
    single-thread-owned so the timing hot path does not pay for synchronization;
    use one profiler per concurrent compilation.
    """

    __slots__ = (
        "_active",
        "_clock_ns",
        "_failures",
        "_phase_order",
        "_totals_ns",
        "_invocations",
    )

    def __init__(
        self,
        *,
        clock_ns: Clock = time.perf_counter_ns,
        phases: Iterable[str] = STANDARD_PHASES,
    ) -> None:
        if not callable(clock_ns):
            raise TypeError("clock_ns must be callable")
        if isinstance(phases, str):
            raise TypeError("phases must be an iterable of phase names, not a string")
        self._clock_ns = clock_ns
        self._active: set[str] = set()
        self._phase_order: list[str] = []
        self._totals_ns: dict[str, int] = {}
        self._invocations: dict[str, int] = {}
        self._failures: dict[str, int] = {}
        for phase_name in phases:
            self._ensure_phase(_canonical_phase(phase_name))

    def _ensure_phase(self, name: str) -> None:
        if name not in self._totals_ns:
            self._phase_order.append(name)
            self._totals_ns[name] = 0
            self._invocations[name] = 0
            self._failures[name] = 0

    def phase(self, name: str) -> _PhaseTimer:
        """Return a context manager that records one phase invocation."""

        canonical_name = _canonical_phase(name)
        self._ensure_phase(canonical_name)
        return _PhaseTimer(self, canonical_name)

    timed_phase = phase

    def _begin(self, name: str) -> int:
        if name in self._active:
            raise RuntimeError(f"phase {name!r} is already active")
        self._active.add(name)
        try:
            return self._clock_ns()
        except BaseException:
            self._active.remove(name)
            raise

    def _finish(self, name: str, started_ns: int, *, failed: bool) -> None:
        try:
            finished_ns = self._clock_ns()
            elapsed_ns = max(0, finished_ns - started_ns)
            self._totals_ns[name] += elapsed_ns
            self._invocations[name] += 1
            if failed:
                self._failures[name] += 1
        finally:
            self._active.remove(name)

    def snapshot(self) -> tuple[PhaseMetric, ...]:
        """Return an immutable point-in-time view of all registered phases."""

        return tuple(
            PhaseMetric(
                name=name,
                duration_ns=self._totals_ns[name],
                invocations=self._invocations[name],
                failures=self._failures[name],
            )
            for name in self._phase_order
        )

    def to_record(self) -> dict[str, object]:
        """Return a JSON-safe aggregate of all phase timings."""

        phases = self.snapshot()
        aggregate_duration_ns = sum(phase.duration_ns for phase in phases)
        if aggregate_duration_ns > _MAX_TELEMETRY_INTEGER:
            raise ValueError("aggregate phase duration exceeds telemetry range")
        return {
            "aggregate_phase_duration_ns": aggregate_duration_ns,
            "phase_durations_may_overlap": True,
            "phases": [phase.to_record() for phase in phases],
        }

    def reset(self) -> None:
        """Clear accumulated metrics while preserving configured phase order."""

        if self._active:
            active = ", ".join(sorted(self._active))
            raise RuntimeError(f"cannot reset while phases are active: {active}")
        for name in self._phase_order:
            self._totals_ns[name] = 0
            self._invocations[name] = 0
            self._failures[name] = 0

    @property
    def uses_system_monotonic_clock(self) -> bool:
        """Whether phase durations share the subprocess wall-clock source."""

        return self._clock_ns is time.perf_counter_ns


@dataclass(frozen=True, slots=True)
class PerformanceLimits:
    """Optional supervision limits and resource sampling controls.

    Wall deadlines use the monotonic supervision clock.  CPU and peak-memory
    limits are sampled best-effort limits, not operating-system hard limits.
    Their process-tree coverage is recorded in every :class:`ProcessProfile`.
    """

    max_wall_time_ms: float | None = None
    max_cpu_time_ms: float | None = None
    max_peak_memory_bytes: int | None = None
    sample_interval_ms: float = 50.0
    terminate_grace_ms: float = 250.0

    def __post_init__(self) -> None:
        float_limits = {
            "max_wall_time_ms": self.max_wall_time_ms,
            "max_cpu_time_ms": self.max_cpu_time_ms,
            "sample_interval_ms": self.sample_interval_ms,
            "terminate_grace_ms": self.terminate_grace_ms,
        }
        for name, value in float_limits.items():
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{name} must be a finite number")
            if not _is_finite_number(value):
                raise ValueError(f"{name} must be finite")
        if self.max_wall_time_ms is not None and self.max_wall_time_ms <= 0:
            raise ValueError("max_wall_time_ms must be greater than zero")
        if self.max_cpu_time_ms is not None and self.max_cpu_time_ms <= 0:
            raise ValueError("max_cpu_time_ms must be greater than zero")
        memory_limit = self.max_peak_memory_bytes
        if memory_limit is not None:
            if isinstance(memory_limit, bool) or not isinstance(memory_limit, int):
                raise TypeError("max_peak_memory_bytes must be an integer")
            if memory_limit <= 0:
                raise ValueError("max_peak_memory_bytes must be greater than zero")
            if memory_limit > _MAX_TELEMETRY_INTEGER:
                raise ValueError("max_peak_memory_bytes exceeds the telemetry range")
        if self.sample_interval_ms < _MIN_SAMPLE_INTERVAL_MS:
            raise ValueError(
                "sample_interval_ms must be at least "
                f"{_MIN_SAMPLE_INTERVAL_MS:g}"
            )
        if self.terminate_grace_ms < 0:
            raise ValueError("terminate_grace_ms must not be negative")
        for name, value in (
            ("max_wall_time_ms", self.max_wall_time_ms),
            ("sample_interval_ms", self.sample_interval_ms),
            ("terminate_grace_ms", self.terminate_grace_ms),
        ):
            if value is not None and value > _MAX_PORTABLE_WAIT_MS:
                raise ValueError(f"{name} exceeds the portable wait range")
        for name, value in (
            ("max_wall_time_ms", self.max_wall_time_ms),
            ("max_cpu_time_ms", self.max_cpu_time_ms),
            ("sample_interval_ms", self.sample_interval_ms),
            ("terminate_grace_ms", self.terminate_grace_ms),
        ):
            if (
                value is not None
                and value * 1_000_000 > _MAX_TELEMETRY_INTEGER
            ):
                raise ValueError(f"{name} is too large for nanosecond conversion")


@dataclass(frozen=True, slots=True)
class MemorySample:
    """One process-tree resource observation in byte/nanosecond units."""

    rss_bytes: int
    includes_descendants: bool
    cpu_time_ns: int | None = None
    cpu_includes_descendants: bool | None = None

    def __post_init__(self) -> None:
        if isinstance(self.rss_bytes, bool) or not isinstance(self.rss_bytes, int):
            raise TypeError("rss_bytes must be an integer")
        if self.rss_bytes < 0:
            raise ValueError("rss_bytes must not be negative")
        if self.rss_bytes > _MAX_TELEMETRY_INTEGER:
            raise ValueError("rss_bytes exceeds the telemetry range")
        if not isinstance(self.includes_descendants, bool):
            raise TypeError("includes_descendants must be a boolean")
        if self.cpu_time_ns is None:
            if self.cpu_includes_descendants is not None:
                raise ValueError(
                    "cpu_includes_descendants requires a cpu_time_ns sample"
                )
            return
        if isinstance(self.cpu_time_ns, bool) or not isinstance(
            self.cpu_time_ns, int
        ):
            raise TypeError("cpu_time_ns must be an integer or None")
        if self.cpu_time_ns < 0:
            raise ValueError("cpu_time_ns must not be negative")
        if self.cpu_time_ns > _MAX_TELEMETRY_INTEGER:
            raise ValueError("cpu_time_ns exceeds the telemetry range")
        if not isinstance(self.cpu_includes_descendants, bool):
            raise TypeError(
                "cpu_includes_descendants must be a boolean when CPU is sampled"
            )


MemorySampler = Callable[[int], MemorySample | None]
ResourceSample = MemorySample
ResourceSampler = MemorySampler


def _validate_output_limit(value: int | None, *, name: str) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer or None")
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    if value > _MAX_TELEMETRY_INTEGER:
        raise ValueError(f"{name} exceeds the telemetry range")


def _output_to_record(
    value: bytes | str | None, *, max_bytes: int | None
) -> dict[str, object] | None:
    """Encode captured output as bounded JSON-safe data."""

    if value is None:
        return None
    if isinstance(value, str):
        serialization_lossy = False
        original_bytes = 0
        encoded_prefix = bytearray()
        for offset in range(0, len(value), 8_192):
            chunk = value[offset : offset + 8_192]
            try:
                encoded_chunk = chunk.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                encoded_chunk = chunk.encode("utf-8", errors="replace")
                serialization_lossy = True
            original_bytes += len(encoded_chunk)
            remaining = (
                None
                if max_bytes is None
                else max(0, max_bytes - len(encoded_prefix))
            )
            if remaining is None:
                encoded_prefix.extend(encoded_chunk)
            elif remaining:
                encoded_prefix.extend(encoded_chunk[:remaining])
        truncated = original_bytes > len(encoded_prefix)
        content = encoded_prefix.decode("utf-8", errors="ignore")
        stored_bytes = len(content.encode("utf-8"))
        serialization_lossy = (
            serialization_lossy or stored_bytes != len(encoded_prefix)
        )
        return {
            "content": content,
            "encoding": "utf-8",
            "original_bytes": original_bytes,
            "serialization_lossy": serialization_lossy,
            "stored_bytes": stored_bytes,
            "truncated": truncated,
        }

    original_bytes = len(value)
    truncated = max_bytes is not None and original_bytes > max_bytes
    bounded = value if not truncated else value[:max_bytes]
    return {
        "content": base64.b64encode(bounded).decode("ascii"),
        "encoding": "base64",
        "original_bytes": original_bytes,
        "serialization_lossy": False,
        "stored_bytes": len(bounded),
        "truncated": truncated,
    }


@dataclass(frozen=True, slots=True)
class ProcessProfile:
    """Outcome and resource metrics for one supervised subprocess."""

    command: tuple[str, ...]
    profile_id: str
    started_at_unix_ns: int
    finished_at_unix_ns: int
    phase: str
    wall_time_ns: int
    execution_time_ns: int
    cleanup_time_ns: int
    phase_wall_clock_comparable: bool
    cpu_time_ns: int | None
    cpu_tracking_available: bool
    cpu_samples: int
    cpu_includes_descendants: bool
    cpu_limit_enforced: bool
    cpu_limit_ms: float | None
    cpu_limit_exceeded: bool
    peak_rss_bytes: int | None
    rss_samples: int
    sample_interval_ms: float
    memory_backend: str
    process_tree_cleanup: str
    root_reaped: bool | None
    tree_cleanup_verified: bool
    cleanup_error: str | None
    residual_tree_observed: bool | None
    residual_tree_observation_error: str | None
    includes_descendants: bool
    memory_tracking_available: bool
    memory_limit_enforced: bool
    monitor_stopped: bool
    resource_snapshot_error: str | None
    monitor_duration_ns: int
    wall_time_limit_ms: float | None
    memory_limit_bytes: int | None
    exit_code: int | None
    termination_cause: str | None
    timed_out: bool
    memory_limit_exceeded: bool
    spawn_error: str | None
    launch_error: str | None
    supervision_error: str | None
    phase_metrics: tuple[PhaseMetric, ...]
    run_phase_metrics: tuple[PhaseMetric, ...]
    run_phase_scope: str
    output_captured: bool
    capture_limit_bytes: int | None
    output_encoding: str | None
    output_errors: str | None
    io_threads_stopped: bool
    io_cancellation_supported: bool
    stdin_writer_stopped: bool
    stdout_collector_stopped: bool
    stderr_collector_stopped: bool
    stdin_original_bytes: int
    stdin_written_bytes: int
    stdin_write_complete: bool
    stdin_write_error: str | None
    stdout_original_bytes: int
    stdout_retained_bytes: int
    stderr_original_bytes: int
    stderr_retained_bytes: int
    stdout_truncated: bool
    stderr_truncated: bool
    stdout_capture_complete: bool
    stderr_capture_complete: bool
    stdout_capture_error: str | None
    stderr_capture_error: str | None
    stdout_decode_lossy: bool
    stderr_decode_lossy: bool
    stdout_decode_error: str | None
    stderr_decode_error: str | None
    stdout: bytes | str | None = None
    stderr: bytes | str | None = None
    terminate_grace_ms: float = 250.0
    root_termination_requested: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.command, tuple) or not self.command:
            raise ValueError("command must be a non-empty tuple")
        if any(not isinstance(part, str) for part in self.command):
            raise TypeError("command arguments must be strings")
        if not self.command[0]:
            raise ValueError("command executable must not be empty")
        if self.phase != _canonical_phase(self.phase):
            raise ValueError("phase must use its canonical name")
        integer_fields = {
            "started_at_unix_ns": self.started_at_unix_ns,
            "finished_at_unix_ns": self.finished_at_unix_ns,
            "wall_time_ns": self.wall_time_ns,
            "execution_time_ns": self.execution_time_ns,
            "cleanup_time_ns": self.cleanup_time_ns,
            "rss_samples": self.rss_samples,
            "cpu_samples": self.cpu_samples,
            "monitor_duration_ns": self.monitor_duration_ns,
            "stdin_original_bytes": self.stdin_original_bytes,
            "stdin_written_bytes": self.stdin_written_bytes,
            "stdout_original_bytes": self.stdout_original_bytes,
            "stdout_retained_bytes": self.stdout_retained_bytes,
            "stderr_original_bytes": self.stderr_original_bytes,
            "stderr_retained_bytes": self.stderr_retained_bytes,
        }
        for name, value in integer_fields.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if value < 0:
                raise ValueError(f"{name} must not be negative")
            if value > _MAX_TELEMETRY_INTEGER:
                raise ValueError(f"{name} exceeds the telemetry range")
        for name, value in {
            "cpu_time_ns": self.cpu_time_ns,
            "peak_rss_bytes": self.peak_rss_bytes,
            "memory_limit_bytes": self.memory_limit_bytes,
            "capture_limit_bytes": self.capture_limit_bytes,
        }.items():
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer or None")
            if value < 0:
                raise ValueError(f"{name} must not be negative")
            if value > _MAX_TELEMETRY_INTEGER:
                raise ValueError(f"{name} exceeds the telemetry range")
            if name in {"memory_limit_bytes", "capture_limit_bytes"} and value == 0:
                raise ValueError(f"{name} must be greater than zero when set")
        for name, value in {
            "sample_interval_ms": self.sample_interval_ms,
            "wall_time_limit_ms": self.wall_time_limit_ms,
            "cpu_limit_ms": self.cpu_limit_ms,
        }.items():
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{name} must be a finite number or None")
            if not _is_finite_number(value) or value <= 0:
                raise ValueError(f"{name} must be finite and greater than zero")
            if value * 1_000_000 > _MAX_TELEMETRY_INTEGER:
                raise ValueError(f"{name} is too large for telemetry")
            if (
                name in {"sample_interval_ms", "wall_time_limit_ms"}
                and value > _MAX_PORTABLE_WAIT_MS
            ):
                raise ValueError(f"{name} exceeds the portable wait range")
        if isinstance(self.terminate_grace_ms, bool) or not isinstance(
            self.terminate_grace_ms,
            (int, float),
        ):
            raise TypeError("terminate_grace_ms must be a finite number")
        if (
            not _is_finite_number(self.terminate_grace_ms)
            or self.terminate_grace_ms < 0
        ):
            raise ValueError(
                "terminate_grace_ms must be finite and not negative"
            )
        if self.terminate_grace_ms > _MAX_PORTABLE_WAIT_MS:
            raise ValueError("terminate_grace_ms exceeds the portable wait range")
        if self.terminate_grace_ms * 1_000_000 > _MAX_TELEMETRY_INTEGER:
            raise ValueError("terminate_grace_ms is too large for telemetry")
        boolean_fields = {
            "cpu_tracking_available": self.cpu_tracking_available,
            "cpu_includes_descendants": self.cpu_includes_descendants,
            "cpu_limit_enforced": self.cpu_limit_enforced,
            "cpu_limit_exceeded": self.cpu_limit_exceeded,
            "includes_descendants": self.includes_descendants,
            "memory_tracking_available": self.memory_tracking_available,
            "memory_limit_enforced": self.memory_limit_enforced,
            "monitor_stopped": self.monitor_stopped,
            "timed_out": self.timed_out,
            "memory_limit_exceeded": self.memory_limit_exceeded,
            "output_captured": self.output_captured,
            "phase_wall_clock_comparable": self.phase_wall_clock_comparable,
            "io_threads_stopped": self.io_threads_stopped,
            "io_cancellation_supported": self.io_cancellation_supported,
            "tree_cleanup_verified": self.tree_cleanup_verified,
            "root_termination_requested": self.root_termination_requested,
            "stdin_writer_stopped": self.stdin_writer_stopped,
            "stdout_collector_stopped": self.stdout_collector_stopped,
            "stderr_collector_stopped": self.stderr_collector_stopped,
            "stdin_write_complete": self.stdin_write_complete,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "stdout_capture_complete": self.stdout_capture_complete,
            "stderr_capture_complete": self.stderr_capture_complete,
            "stdout_decode_lossy": self.stdout_decode_lossy,
            "stderr_decode_lossy": self.stderr_decode_lossy,
        }
        if any(not isinstance(value, bool) for value in boolean_fields.values()):
            raise TypeError("profile capability and outcome flags must be booleans")
        if self.io_threads_stopped != all(
            (
                self.stdin_writer_stopped,
                self.stdout_collector_stopped,
                self.stderr_collector_stopped,
            )
        ):
            raise ValueError("I/O thread aggregate must match per-stream state")
        if self.timed_out != (self.termination_cause == "timeout"):
            raise ValueError("timed_out must match the timeout termination cause")
        if self.memory_limit_enforced and not self.memory_tracking_available:
            raise ValueError("sampled memory enforcement requires RSS tracking")
        if self.cpu_limit_enforced and not self.cpu_tracking_available:
            raise ValueError("sampled CPU enforcement requires CPU tracking")
        if (self.rss_samples == 0) != (self.peak_rss_bytes is None):
            raise ValueError("RSS samples and peak value must coexist")
        if self.memory_tracking_available != (self.rss_samples > 0):
            raise ValueError("memory tracking flag must match sampled RSS data")
        if (self.cpu_samples == 0) != (self.cpu_time_ns is None):
            raise ValueError("CPU samples and time value must coexist")
        if self.cpu_tracking_available != (self.cpu_samples > 0):
            raise ValueError("CPU tracking flag must match sampled CPU data")
        if self.memory_limit_enforced != (
            self.memory_limit_bytes is not None
            and self.memory_tracking_available
            and self.resource_snapshot_error is None
        ):
            raise ValueError("memory enforcement must match limit and samples")
        if self.cpu_limit_enforced != (
            self.cpu_limit_ms is not None
            and self.cpu_tracking_available
            and self.resource_snapshot_error is None
        ):
            raise ValueError("CPU enforcement must match limit and samples")
        if self.memory_limit_enforced and self.memory_limit_bytes is None:
            raise ValueError("memory enforcement requires a configured limit")
        if self.cpu_limit_enforced and self.cpu_limit_ms is None:
            raise ValueError("CPU enforcement requires a configured limit")
        if self.memory_limit_bytes is None and (
            self.memory_limit_enforced or self.memory_limit_exceeded
        ):
            raise ValueError("memory limit state requires a configured limit")
        if self.cpu_limit_ms is None and (
            self.cpu_limit_enforced or self.cpu_limit_exceeded
        ):
            raise ValueError("CPU limit state requires a configured limit")
        if self.memory_limit_exceeded and not self.memory_tracking_available:
            raise ValueError("memory limit exceedance requires an RSS sample")
        if self.cpu_limit_exceeded and not self.cpu_tracking_available:
            raise ValueError("CPU limit exceedance requires a CPU sample")
        measured_memory_exceeded = bool(
            self.peak_rss_bytes is not None
            and self.memory_limit_bytes is not None
            and self.peak_rss_bytes > self.memory_limit_bytes
        )
        if (
            self.memory_limit_enforced
            and self.memory_limit_exceeded != measured_memory_exceeded
        ):
            raise ValueError("memory exceedance must match the sampled peak")
        measured_cpu_exceeded = bool(
            self.cpu_time_ns is not None
            and self.cpu_limit_ms is not None
            and self.cpu_time_ns > self.cpu_limit_ms * 1_000_000
        )
        if (
            self.cpu_limit_enforced
            and self.cpu_limit_exceeded != measured_cpu_exceeded
        ):
            raise ValueError("CPU exceedance must match sampled time")
        if (
            self.memory_limit_exceeded or self.cpu_limit_exceeded
        ) and self.termination_cause is None:
            raise ValueError("limit exceedance requires a failed outcome")
        if not self.memory_tracking_available and self.includes_descendants:
            raise ValueError("unavailable memory tracking cannot cover descendants")
        if not self.cpu_tracking_available and self.cpu_includes_descendants:
            raise ValueError("unavailable CPU tracking cannot cover descendants")
        if self.cpu_samples > self.rss_samples:
            raise ValueError("CPU samples cannot exceed resource samples")
        if not isinstance(self.phase_metrics, tuple) or not isinstance(
            self.run_phase_metrics, tuple
        ):
            raise TypeError("phase metrics must be tuples")
        if any(
            not isinstance(metric, PhaseMetric)
            for metric in (*self.phase_metrics, *self.run_phase_metrics)
        ):
            raise TypeError("phase metrics must contain PhaseMetric values")
        phase_names = tuple(metric.name for metric in self.phase_metrics)
        run_phase_names = tuple(metric.name for metric in self.run_phase_metrics)
        duplicate_phase = len(set(phase_names)) != len(phase_names)
        duplicate_run_phase = len(set(run_phase_names)) != len(run_phase_names)
        if duplicate_phase or duplicate_run_phase:
            raise ValueError("phase metric names must be unique")
        if any(name not in phase_names for name in run_phase_names):
            raise ValueError("run phases must also exist in cumulative phases")
        cumulative_by_name = {
            metric.name: metric for metric in self.phase_metrics
        }
        for metric in self.run_phase_metrics:
            cumulative = cumulative_by_name[metric.name]
            if (
                metric.duration_ns > cumulative.duration_ns
                or metric.invocations > cumulative.invocations
                or metric.failures > cumulative.failures
            ):
                raise ValueError(
                    "run phase metrics cannot exceed cumulative metrics"
                )
        if self.run_phase_scope not in {"subprocess_call", "pipeline_baseline"}:
            raise ValueError("run_phase_scope is not recognized")
        if self.stdout is not None and not isinstance(self.stdout, (bytes, str)):
            raise TypeError("stdout must be bytes, str, or None")
        if self.stderr is not None and not isinstance(self.stderr, (bytes, str)):
            raise TypeError("stderr must be bytes, str, or None")
        if not isinstance(self.profile_id, str) or not self.profile_id:
            raise ValueError("profile_id must be a non-empty string")
        if self.finished_at_unix_ns < self.started_at_unix_ns:
            raise ValueError("finished_at_unix_ns must not precede start")
        if self.execution_time_ns + self.cleanup_time_ns != self.wall_time_ns:
            raise ValueError("execution and cleanup time must equal wall time")
        if isinstance(self.exit_code, bool) or (
            self.exit_code is not None and not isinstance(self.exit_code, int)
        ):
            raise TypeError("exit_code must be an integer or None")
        if (
            self.exit_code is not None
            and abs(self.exit_code) > _MAX_TELEMETRY_INTEGER
        ):
            raise ValueError("exit_code exceeds the telemetry range")
        allowed_causes = {
            None,
            "timeout",
            "memory_limit",
            "cpu_limit",
            "launch_setup_failure",
            "supervision_failure",
            "monitor_failure",
            "capture_failure",
            "io_failure",
            "tree_cleanup_unverified",
            "orphaned_descendants",
            "reap_failed",
        }
        if self.termination_cause not in allowed_causes:
            raise ValueError("termination_cause is not recognized")
        if self.spawn_error is not None and (
            not isinstance(self.spawn_error, str) or not self.spawn_error
        ):
            raise ValueError("spawn_error must be a non-empty string or None")
        if self.spawn_error is not None:
            if self.exit_code is not None or self.termination_cause is not None:
                raise ValueError("spawn errors cannot have process outcomes")
            if self.rss_samples or self.cpu_samples:
                raise ValueError("spawn errors cannot contain process samples")
        elif self.exit_code is None and self.termination_cause is None:
            raise ValueError("a spawned process must have an exit code")
        if self.spawn_error is not None and self.root_termination_requested:
            raise ValueError("spawn errors cannot request root termination")
        if (
            self.root_termination_requested
            and self.termination_cause is None
        ):
            raise ValueError(
                "root termination requests require a termination cause"
            )
        if self.termination_cause == "timeout" and self.wall_time_limit_ms is None:
            raise ValueError("timeout termination requires a wall-time limit")
        if (
            self.termination_cause == "memory_limit"
            and self.memory_limit_bytes is None
        ):
            raise ValueError("memory termination requires a configured limit")
        if (
            self.termination_cause == "memory_limit"
            and not self.memory_limit_exceeded
            and self.resource_snapshot_error is None
        ):
            raise ValueError("memory termination requires an exceeded limit")
        if self.termination_cause == "cpu_limit" and self.cpu_limit_ms is None:
            raise ValueError("CPU termination requires a configured limit")
        if (
            self.termination_cause == "cpu_limit"
            and not self.cpu_limit_exceeded
            and self.resource_snapshot_error is None
        ):
            raise ValueError("CPU termination requires an exceeded limit")
        if (self.termination_cause == "launch_setup_failure") != (
            self.launch_error is not None
        ):
            raise ValueError("launch setup outcome must match launch_error")
        if self.spawn_error is not None and self.launch_error is not None:
            raise ValueError("spawn and launch errors are mutually exclusive")
        if self.spawn_error is not None and self.supervision_error is not None:
            raise ValueError("spawn and supervision errors are mutually exclusive")
        if (
            self.termination_cause == "supervision_failure"
            and self.supervision_error is None
        ):
            raise ValueError("supervision failure requires supervision_error")
        if self.supervision_error is not None and self.termination_cause is None:
            raise ValueError("supervision errors require a failed outcome")
        if (
            self.termination_cause == "tree_cleanup_unverified"
            and self.tree_cleanup_verified
        ):
            raise ValueError("tree cleanup failure requires unverified cleanup")
        if self.termination_cause == "reap_failed" and self.root_reaped is not False:
            raise ValueError("reap failure requires an unreaped root process")
        if (
            self.termination_cause == "monitor_failure"
            and self.monitor_stopped
            and self.supervision_error is None
        ):
            raise ValueError(
                "a stopped failed monitor requires a supervision error"
            )
        if (
            self.termination_cause == "orphaned_descendants"
            and self.residual_tree_observed is not True
        ):
            raise ValueError("orphaned descendants require a residual-tree observation")
        if self.residual_tree_observed is True and self.termination_cause is None:
            raise ValueError("a residual process tree requires a failed outcome")
        if not isinstance(self.memory_backend, str) or not self.memory_backend:
            raise ValueError("memory_backend must be a non-empty string")
        allowed_cleanup = {
            "not_applicable",
            "posix_process_group",
            "windows_job_object",
            "windows_suspended_fail_closed",
            "root_process_only",
        }
        if self.process_tree_cleanup not in allowed_cleanup:
            raise ValueError("process_tree_cleanup is not recognized")
        if self.root_reaped is not None and not isinstance(self.root_reaped, bool):
            raise TypeError("root_reaped must be a boolean or None")
        if self.residual_tree_observed is not None and not isinstance(
            self.residual_tree_observed, bool
        ):
            raise TypeError("residual_tree_observed must be a boolean or None")
        if self.spawn_error is not None and self.root_reaped is not None:
            raise ValueError("spawn errors cannot have root reap state")
        if self.spawn_error is None and self.root_reaped is None:
            raise ValueError("spawned processes require root reap state")
        if self.spawn_error is None and self.root_reaped != (
            self.exit_code is not None
        ):
            raise ValueError("root reap state must match exit-code availability")
        if (self.process_tree_cleanup == "not_applicable") != (
            self.spawn_error is not None
        ):
            raise ValueError("tree cleanup applicability must match spawn outcome")
        if self.output_encoding is not None:
            if not isinstance(self.output_encoding, str) or not self.output_encoding:
                raise ValueError("output_encoding must be a non-empty string or None")
            codecs.lookup(self.output_encoding)
        if self.output_errors is not None:
            if not isinstance(self.output_errors, str) or not self.output_errors:
                raise ValueError("output_errors must be a non-empty string or None")
            codecs.lookup_error(self.output_errors)
        if (self.output_encoding is None) != (self.output_errors is None):
            raise ValueError("output encoding and error policy must be set together")
        for name, value in {
            "stdin_write_error": self.stdin_write_error,
            "stdout_capture_error": self.stdout_capture_error,
            "stderr_capture_error": self.stderr_capture_error,
            "stdout_decode_error": self.stdout_decode_error,
            "stderr_decode_error": self.stderr_decode_error,
            "cleanup_error": self.cleanup_error,
            "residual_tree_observation_error": (
                self.residual_tree_observation_error
            ),
            "launch_error": self.launch_error,
            "supervision_error": self.supervision_error,
            "resource_snapshot_error": self.resource_snapshot_error,
        }.items():
            if value is not None and (not isinstance(value, str) or not value):
                raise ValueError(f"{name} must be a non-empty string or None")
        if self.tree_cleanup_verified and self.cleanup_error is not None:
            raise ValueError("verified tree cleanup cannot have an error")
        if (
            self.resource_snapshot_error is not None
            and self.supervision_error is None
        ):
            raise ValueError(
                "resource snapshot errors require a supervision error"
            )
        if not self.tree_cleanup_verified and self.cleanup_error is None:
            raise ValueError("unverified tree cleanup requires an error")
        if not self.tree_cleanup_verified and self.termination_cause is None:
            raise ValueError("unverified tree cleanup requires a failed outcome")
        if (
            self.process_tree_cleanup == "root_process_only"
            and self.tree_cleanup_verified
        ):
            raise ValueError("root-only cleanup cannot verify a process tree")
        if (
            self.process_tree_cleanup == "windows_suspended_fail_closed"
            and self.launch_error is None
        ):
            raise ValueError(
                "suspended Windows cleanup requires a launch setup error"
            )
        if (
            self.residual_tree_observation_error is not None
            and self.residual_tree_observed is not None
        ):
            raise ValueError(
                "failed tree observation cannot report a residual-tree state"
            )
        if self.stdin_written_bytes > self.stdin_original_bytes:
            raise ValueError("written stdin bytes cannot exceed input bytes")
        if self.stdin_write_complete:
            if self.stdin_written_bytes != self.stdin_original_bytes:
                raise ValueError("complete stdin writes must include every byte")
            if self.stdin_write_error is not None:
                raise ValueError("complete stdin writes cannot have an error")
        elif self.stdin_write_error is None:
            raise ValueError("incomplete stdin writes require an error")
        for stream_name, original_bytes, retained_bytes, truncated, complete in (
            (
                "stdout",
                self.stdout_original_bytes,
                self.stdout_retained_bytes,
                self.stdout_truncated,
                self.stdout_capture_complete,
            ),
            (
                "stderr",
                self.stderr_original_bytes,
                self.stderr_retained_bytes,
                self.stderr_truncated,
                self.stderr_capture_complete,
            ),
        ):
            if retained_bytes > original_bytes:
                raise ValueError(f"retained {stream_name} exceeds observed bytes")
            if (
                self.capture_limit_bytes is not None
                and retained_bytes > self.capture_limit_bytes
            ):
                raise ValueError(f"retained {stream_name} exceeds capture limit")
            if truncated != (original_bytes > retained_bytes):
                raise ValueError(f"{stream_name} truncation metadata is inconsistent")
            expected_retained = (
                original_bytes
                if self.capture_limit_bytes is None
                else min(original_bytes, self.capture_limit_bytes)
            )
            if complete and retained_bytes != expected_retained:
                raise ValueError(
                    f"complete {stream_name} retained bytes are inconsistent"
                )
        for stream_name, complete, capture_error in (
            ("stdout", self.stdout_capture_complete, self.stdout_capture_error),
            ("stderr", self.stderr_capture_complete, self.stderr_capture_error),
        ):
            if complete == (capture_error is not None):
                raise ValueError(
                    f"{stream_name} capture completion must match its error state"
                )
        if self.stdout_decode_error is not None and not self.stdout_decode_lossy:
            raise ValueError("stdout decode errors must be marked lossy")
        if self.stderr_decode_error is not None and not self.stderr_decode_lossy:
            raise ValueError("stderr decode errors must be marked lossy")
        if self.termination_cause == "capture_failure" and (
            not self.output_captured
            or (self.stdout_capture_complete and self.stderr_capture_complete)
        ):
            raise ValueError("capture failure requires incomplete captured output")
        if self.termination_cause == "io_failure" and self.stdin_write_complete:
            raise ValueError("I/O failure requires incomplete stdin delivery")
        if self.stdout_capture_complete and not self.stdout_collector_stopped:
            raise ValueError("complete stdout capture requires a stopped collector")
        if self.stderr_capture_complete and not self.stderr_collector_stopped:
            raise ValueError("complete stderr capture requires a stopped collector")
        if self.success and not self.stdin_write_complete:
            raise ValueError("successful profiles require complete stdin delivery")
        if (
            self.output_captured
            and not (
                self.stdout_capture_complete and self.stderr_capture_complete
            )
            and self.termination_cause is None
        ):
            raise ValueError("incomplete captured output requires a failed outcome")
        if not self.io_threads_stopped and self.termination_cause is None:
            raise ValueError("live I/O helpers require a failed supervision outcome")
        if not self.monitor_stopped and self.termination_cause is None:
            raise ValueError("a live resource monitor requires a failed outcome")
        if self.output_captured and (self.stdout is None or self.stderr is None):
            raise ValueError("captured output must provide both stream values")
        if not self.output_captured:
            if self.capture_limit_bytes is not None:
                raise ValueError("uncaptured output cannot have a capture limit")
            if any(
                (
                    self.stdout is not None,
                    self.stderr is not None,
                    self.stdout_original_bytes,
                    self.stderr_original_bytes,
                    self.stdout_retained_bytes,
                    self.stderr_retained_bytes,
                    self.stdout_truncated,
                    self.stderr_truncated,
                    self.stdout_decode_lossy,
                    self.stderr_decode_lossy,
                    self.stdout_decode_error is not None,
                    self.stderr_decode_error is not None,
                    self.stdout_capture_error is not None,
                    self.stderr_capture_error is not None,
                )
            ):
                raise ValueError("uncaptured output must not contain capture data")
        if self.output_encoding is None:
            if isinstance(self.stdout, str) or isinstance(self.stderr, str):
                raise TypeError("binary capture must contain bytes")
            if (
                isinstance(self.stdout, bytes)
                and len(self.stdout) != self.stdout_retained_bytes
            ):
                raise ValueError("stdout bytes must match retained byte count")
            if (
                isinstance(self.stderr, bytes)
                and len(self.stderr) != self.stderr_retained_bytes
            ):
                raise ValueError("stderr bytes must match retained byte count")
            if self.stdout_decode_lossy or self.stderr_decode_lossy:
                raise ValueError("binary capture cannot be marked decode-lossy")
            if (
                self.stdout_decode_error is not None
                or self.stderr_decode_error is not None
            ):
                raise ValueError("binary capture cannot have decode errors")
        elif isinstance(self.stdout, bytes) or isinstance(self.stderr, bytes):
            raise TypeError("text capture must contain strings")
        elif self.output_encoding is not None and self.output_errors is not None:
            for stream_name, value, retained_bytes, decode_lossy in (
                (
                    "stdout",
                    self.stdout,
                    self.stdout_retained_bytes,
                    self.stdout_decode_lossy,
                ),
                (
                    "stderr",
                    self.stderr,
                    self.stderr_retained_bytes,
                    self.stderr_decode_lossy,
                ),
            ):
                if value is not None and not decode_lossy:
                    encoded = value.encode(
                        self.output_encoding,
                        errors=self.output_errors,
                    )
                    if len(encoded) != retained_bytes:
                        raise ValueError(
                            f"{stream_name} text must match retained byte count"
                        )

    @property
    def wall_time_ms(self) -> float:
        return _finite_ratio(self.wall_time_ns, 1_000_000)

    @property
    def execution_time_ms(self) -> float:
        return _finite_ratio(self.execution_time_ns, 1_000_000)

    @property
    def cleanup_time_ms(self) -> float:
        return _finite_ratio(self.cleanup_time_ns, 1_000_000)

    @property
    def cpu_time_ms(self) -> float | None:
        if self.cpu_time_ns is None:
            return None
        return _finite_ratio(self.cpu_time_ns, 1_000_000)

    @property
    def signal_number(self) -> int | None:
        if self.exit_code is None or self.exit_code >= 0:
            return None
        return -self.exit_code

    @property
    def crashed(self) -> bool:
        return (
            self.signal_number is not None
            and not self.root_termination_requested
        )

    @property
    def failed(self) -> bool:
        return not self.success

    @property
    def success(self) -> bool:
        return (
            self.spawn_error is None
            and self.exit_code == 0
            and self.termination_cause is None
        )

    @property
    def outcome(self) -> str:
        if self.spawn_error is not None:
            return "spawn_error"
        if self.termination_cause is not None:
            return self.termination_cause
        if self.exit_code == 0:
            return "success"
        if self.signal_number is not None:
            return "signal"
        return "nonzero_exit"

    @property
    def memory_limit_enforcement(self) -> str:
        if self.memory_limit_bytes is None:
            return "disabled"
        if self.memory_limit_enforced:
            if self.includes_descendants:
                return "sampled_process_tree"
            return "sampled_root_only"
        if self.memory_tracking_available:
            return "observed_not_enforced"
        return "unavailable"

    @property
    def cpu_limit_enforcement(self) -> str:
        if self.cpu_limit_ms is None:
            return "disabled"
        if self.cpu_limit_enforced:
            if self.cpu_includes_descendants:
                return "sampled_process_tree"
            return "sampled_root_only"
        if self.cpu_tracking_available:
            return "observed_not_enforced"
        return "unavailable"

    @property
    def tree_cleanup_verification_scope(self) -> str:
        """Return the operating-system boundary actually verified at cleanup."""

        return {
            "not_applicable": "not_applicable",
            "posix_process_group": "process_group",
            "windows_job_object": "job_object",
            "windows_suspended_fail_closed": "suspended_root",
            "root_process_only": "root_process",
        }[self.process_tree_cleanup]

    @property
    def descendant_escape_prevented(self) -> bool | None:
        """Whether descendants could escape the verified cleanup boundary."""

        if self.process_tree_cleanup == "not_applicable":
            return None
        return self.process_tree_cleanup in {
            "windows_job_object",
            "windows_suspended_fail_closed",
        }

    @property
    def full_descendant_cleanup_verified(self) -> bool | None:
        """Whether cleanup verified all possible descendants, not just a group."""

        escape_prevented = self.descendant_escape_prevented
        if escape_prevented is None:
            return None
        return self.tree_cleanup_verified and escape_prevented

    def performance_indices(self) -> dict[str, object]:
        """Return utilization and a 0-100 observed-limit headroom index.

        Execution time is exact for the deadline interval; full wall time also
        includes bounded telemetry cleanup.  CPU and RSS values are sampled,
        so this index is diagnostic rather than a hard capacity guarantee.
        Partial process-tree observations are omitted.
        """

        wall_utilization = None
        if self.wall_time_limit_ms is not None:
            wall_utilization = _finite_scaled_ratio(
                self.execution_time_ns,
                self.wall_time_limit_ms,
                denominator_scale=1_000_000,
            )

        memory_utilization = None
        if (
            self.memory_limit_bytes is not None
            and self.peak_rss_bytes is not None
        ):
            memory_utilization = _finite_ratio(
                self.peak_rss_bytes, self.memory_limit_bytes
            )

        cpu_utilization = None
        if self.cpu_limit_ms is not None and self.cpu_time_ms is not None:
            assert self.cpu_time_ns is not None
            cpu_utilization = _finite_scaled_ratio(
                self.cpu_time_ns,
                self.cpu_limit_ms,
                denominator_scale=1_000_000,
            )

        utilizations = [
            value
            for value in (
                wall_utilization,
                cpu_utilization
                if self.cpu_limit_enforced and self.cpu_includes_descendants
                else None,
                memory_utilization
                if self.memory_limit_enforced and self.includes_descendants
                else None,
            )
            if value is not None
        ]
        contributor_names = []
        if wall_utilization is not None:
            contributor_names.append("wall_time")
        if (
            cpu_utilization is not None
            and self.cpu_limit_enforced
            and self.cpu_includes_descendants
        ):
            contributor_names.append("sampled_cpu_time")
        if (
            memory_utilization is not None
            and self.memory_limit_enforced
            and self.includes_descendants
        ):
            contributor_names.append("sampled_peak_memory")
        headroom_index = None
        if utilizations:
            headroom_index = 100.0 * sum(
                max(0.0, 1.0 - value) for value in utilizations
            ) / len(utilizations)

        samples_per_second = (
            None
            if self.monitor_duration_ns <= 0
            else _finite_ratio(
                self.rss_samples * 1_000_000_000,
                self.monitor_duration_ns,
            )
        )
        cpu_samples_per_second = (
            None
            if self.monitor_duration_ns <= 0
            else _finite_ratio(
                self.cpu_samples * 1_000_000_000,
                self.monitor_duration_ns,
            )
        )
        phase_wall_ratios = {
            metric.name: (
                None
                if (
                    metric.invocations <= 0
                    or self.wall_time_ns <= 0
                    or not self.phase_wall_clock_comparable
                )
                else _finite_ratio(metric.duration_ns, self.wall_time_ns)
            )
            for metric in self.run_phase_metrics
        }
        aggregate_phase_ns = sum(
            metric.duration_ns
            for metric in self.run_phase_metrics
            if metric.invocations > 0
        )
        phase_aggregate_ratios = {
            metric.name: (
                None
                if metric.invocations <= 0 or aggregate_phase_ns <= 0
                else _finite_ratio(metric.duration_ns, aggregate_phase_ns)
            )
            for metric in self.run_phase_metrics
        }
        return {
            "observed_limit_headroom_index": headroom_index,
            "observed_limit_headroom_contributors": len(utilizations),
            "observed_limit_headroom_contributor_names": contributor_names,
            "sampled_cpu_limit_utilization": cpu_utilization,
            "cpu_samples_per_second": cpu_samples_per_second,
            "sampled_memory_limit_utilization": memory_utilization,
            "phase_aggregate_ratios": phase_aggregate_ratios,
            "phase_wall_time_ratios": phase_wall_ratios,
            "rss_samples_per_second": samples_per_second,
            "execution_time_limit_utilization": wall_utilization,
        }

    def to_record(
        self,
        *,
        include_output: bool = False,
        max_output_bytes: int | None = 65_536,
    ) -> dict[str, object]:
        """Return the versioned JSON-safe metrics record used by Track 10."""

        if not isinstance(include_output, bool):
            raise TypeError("include_output must be a boolean")
        _validate_output_limit(max_output_bytes, name="max_output_bytes")
        output: dict[str, object] = {
            "capture_limit_bytes": self.capture_limit_bytes,
            "captured": self.output_captured,
            "content_included": include_output,
            "io_threads_stopped": self.io_threads_stopped,
            "io_cancellation_supported": self.io_cancellation_supported,
            "stdin_writer_stopped": self.stdin_writer_stopped,
            "stdout_collector_stopped": self.stdout_collector_stopped,
            "stderr_collector_stopped": self.stderr_collector_stopped,
            "output_encoding": self.output_encoding,
            "output_errors": self.output_errors,
            "stdin_original_bytes": self.stdin_original_bytes,
            "stdin_write_complete": self.stdin_write_complete,
            "stdin_write_error": self.stdin_write_error,
            "stdin_written_bytes": self.stdin_written_bytes,
            "stderr_capture_complete": self.stderr_capture_complete,
            "stderr_capture_error": self.stderr_capture_error,
            "stderr_decode_lossy": self.stderr_decode_lossy,
            "stderr_decode_error": self.stderr_decode_error,
            "stderr_original_bytes": self.stderr_original_bytes,
            "stderr_retained_bytes": self.stderr_retained_bytes,
            "stderr_truncated_during_capture": self.stderr_truncated,
            "stdout_capture_complete": self.stdout_capture_complete,
            "stdout_capture_error": self.stdout_capture_error,
            "stdout_decode_lossy": self.stdout_decode_lossy,
            "stdout_decode_error": self.stdout_decode_error,
            "stdout_original_bytes": self.stdout_original_bytes,
            "stdout_retained_bytes": self.stdout_retained_bytes,
            "stdout_truncated_during_capture": self.stdout_truncated,
        }
        if include_output:
            stdout_record = _output_to_record(
                self.stdout, max_bytes=max_output_bytes
            )
            stderr_record = _output_to_record(
                self.stderr, max_bytes=max_output_bytes
            )
            if stdout_record is not None:
                stdout_record["captured_original_bytes"] = (
                    self.stdout_original_bytes
                )
            if stderr_record is not None:
                stderr_record["captured_original_bytes"] = (
                    self.stderr_original_bytes
                )
            output["stdout"] = stdout_record
            output["stderr"] = stderr_record

        return {
            "schema_version": PROFILE_SCHEMA_VERSION,
            "kind": "lattice.performance_profile",
            "profile_id": self.profile_id,
            "started_at_unix_ns": self.started_at_unix_ns,
            "finished_at_unix_ns": self.finished_at_unix_ns,
            "command": list(self.command),
            "phase": self.phase,
            "outcome": self.outcome,
            "success": self.success,
            "failed": self.failed,
            "crashed": self.crashed,
            "timing": {
                "wall_time_ns": self.wall_time_ns,
                "wall_time_ms": self.wall_time_ms,
                "execution_time_ns": self.execution_time_ns,
                "execution_time_ms": self.execution_time_ms,
                "cleanup_time_ns": self.cleanup_time_ns,
                "cleanup_time_ms": self.cleanup_time_ms,
                "wall_time_limit_ms": self.wall_time_limit_ms,
                "terminate_grace_ms": self.terminate_grace_ms,
                "wall_time_limit_scope": "process_execution",
                "timed_out": self.timed_out,
                "wall_clock_source": "perf_counter_ns",
                "phase_wall_clock_comparable": self.phase_wall_clock_comparable,
                "phases": [
                    metric.to_record() for metric in self.run_phase_metrics
                ],
                "run_phase_scope": self.run_phase_scope,
                "cumulative_phases": [
                    metric.to_record() for metric in self.phase_metrics
                ],
                "phase_durations_may_overlap": True,
            },
            "memory": {
                "peak_rss_bytes": self.peak_rss_bytes,
                "limit_bytes": self.memory_limit_bytes,
                "limit_exceeded": self.memory_limit_exceeded,
                "limit_enforcement": self.memory_limit_enforcement,
            },
            "cpu": {
                "time_ns": self.cpu_time_ns,
                "time_ms": self.cpu_time_ms,
                "limit_ms": self.cpu_limit_ms,
                "limit_exceeded": self.cpu_limit_exceeded,
                "limit_enforcement": self.cpu_limit_enforcement,
            },
            "process": {
                "exit_code": self.exit_code,
                "signal_number": self.signal_number,
                "spawn_error": self.spawn_error,
                "launch_error": self.launch_error,
                "supervision_error": self.supervision_error,
                "termination_cause": self.termination_cause,
                "root_termination_requested": (
                    self.root_termination_requested
                ),
                "root_reaped": self.root_reaped,
                "cleanup_error": self.cleanup_error,
                "residual_tree_observed": self.residual_tree_observed,
                "residual_tree_observation_error": (
                    self.residual_tree_observation_error
                ),
            },
            "telemetry": {
                "includes_descendants": self.includes_descendants,
                "cpu_includes_descendants": self.cpu_includes_descendants,
                "cpu_tracking_available": self.cpu_tracking_available,
                "cpu_samples": self.cpu_samples,
                "memory_backend": self.memory_backend,
                "memory_tracking_available": self.memory_tracking_available,
                "monitor_stopped": self.monitor_stopped,
                "resource_snapshot_error": self.resource_snapshot_error,
                "monitor_duration_ns": self.monitor_duration_ns,
                "process_tree_cleanup": self.process_tree_cleanup,
                "tree_cleanup_verified": self.tree_cleanup_verified,
                "tree_cleanup_verification_scope": (
                    self.tree_cleanup_verification_scope
                ),
                "descendant_escape_prevented": (
                    self.descendant_escape_prevented
                ),
                "full_descendant_cleanup_verified": (
                    self.full_descendant_cleanup_verified
                ),
                "rss_samples": self.rss_samples,
                "sample_interval_ms": self.sample_interval_ms,
            },
            "indices": self.performance_indices(),
            "output": output,
        }

    def to_json(
        self,
        *,
        include_output: bool = False,
        max_output_bytes: int | None = 65_536,
        indent: int | None = None,
    ) -> str:
        """Serialize :meth:`to_record` with strict JSON numeric handling."""

        return json.dumps(
            self.to_record(
                include_output=include_output,
                max_output_bytes=max_output_bytes,
            ),
            allow_nan=False,
            indent=indent,
            sort_keys=True,
        )

    def with_cumulative_phases(
        self,
        profiler: PerformanceProfiler,
        *,
        run_baseline: Iterable[PhaseMetric] | None = None,
    ) -> "ProcessProfile":
        """Refresh later phases, optionally spanning a whole pipeline run.

        Capture ``run_baseline = profiler.snapshot()`` before parsing and pass
        it here after export to produce one parse/compile/export run record.
        """

        if not isinstance(profiler, PerformanceProfiler):
            raise TypeError("profiler must be a PerformanceProfiler")
        phase_metrics = profiler.snapshot()
        if run_baseline is None:
            return replace(self, phase_metrics=phase_metrics)
        baseline = tuple(run_baseline)
        if any(not isinstance(metric, PhaseMetric) for metric in baseline):
            raise TypeError("run_baseline must contain PhaseMetric values")
        return replace(
            self,
            phase_metrics=phase_metrics,
            run_phase_metrics=_phase_metric_delta(baseline, phase_metrics),
            run_phase_scope="pipeline_baseline",
            phase_wall_clock_comparable=False,
        )


class _TerminationState:
    """Atomically retain the first reason supervision requested termination."""

    def __init__(self) -> None:
        self._cause: str | None = None
        self._claimed_ns: int | None = None
        self._root_termination_requested = False
        self._lock = threading.Lock()

    @property
    def cause(self) -> str | None:
        with self._lock:
            return self._cause

    @property
    def claimed_ns(self) -> int | None:
        with self._lock:
            return self._claimed_ns

    @property
    def root_termination_requested(self) -> bool:
        with self._lock:
            return self._root_termination_requested

    def mark_root_termination_requested(self) -> None:
        with self._lock:
            self._root_termination_requested = True

    def remaining_grace_s(self, grace_s: float) -> float:
        """Return the grace remaining since the first termination claim."""

        with self._lock:
            claimed_ns = self._claimed_ns
        if claimed_ns is None:
            return max(0.0, grace_s)
        deadline_ns = claimed_ns + _ceil_seconds_to_ns(grace_s)
        return max(0.0, (deadline_ns - time.perf_counter_ns()) / 1_000_000_000)

    def claim(self, cause: str) -> bool:
        with self._lock:
            if self._cause is not None:
                return False
            self._cause = cause
            self._claimed_ns = time.perf_counter_ns()
            return True


def _linux_proc_tree_rss(pid: int) -> MemorySample | None:
    """Read a Linux process tree's aggregate RSS directly from ``/proc``."""

    pending = [pid]
    scheduled = {pid}
    visited: set[int] = set()
    sampled_threads = 0
    sample_deadline_ns = time.perf_counter_ns() + _LINUX_SAMPLE_BUDGET_NS
    budget_exhausted = False
    total_rss_bytes = 0
    observed = False
    includes_descendants = True
    total_cpu_ticks = 0
    cpu_observed = False
    cpu_includes_descendants = True
    try:
        clock_ticks = int(os.sysconf("SC_CLK_TCK"))
    except (OSError, TypeError, ValueError):
        clock_ticks = 0
        cpu_includes_descendants = False

    while pending:
        if (
            len(visited) >= _LINUX_MAX_PROCESSES_PER_SAMPLE
            or time.perf_counter_ns() >= sample_deadline_ns
        ):
            includes_descendants = False
            cpu_includes_descendants = False
            break
        current_pid = pending.pop()
        if current_pid in visited:
            continue
        visited.add(current_pid)

        member_rss_observed = False
        member_is_zombie = False
        try:
            with open(
                f"/proc/{current_pid}/status", encoding="ascii", errors="replace"
            ) as status_file:
                for line in status_file:
                    if line.startswith("State:"):
                        state_fields = line.split()
                        member_is_zombie = (
                            len(state_fields) >= 2
                            and state_fields[1] == "Z"
                        )
                    if line.startswith("VmRSS:"):
                        fields = line.split()
                        if len(fields) >= 2:
                            total_rss_bytes += int(fields[1]) * 1_024
                            observed = True
                            member_rss_observed = True
                        break
        except (FileNotFoundError, ProcessLookupError):
            if not member_is_zombie:
                includes_descendants = False
                cpu_includes_descendants = False
            continue
        except (OSError, ValueError):
            includes_descendants = False
            cpu_includes_descendants = False
        if member_is_zombie and not member_rss_observed:
            observed = True
            member_rss_observed = True
        if member_is_zombie:
            # A zombie has already reparented any live children, so its empty
            # task/children files cannot prove complete descendant coverage.
            includes_descendants = False
            cpu_includes_descendants = False
        if not member_rss_observed:
            includes_descendants = False

        if clock_ticks > 0:
            try:
                with open(
                    f"/proc/{current_pid}/stat",
                    encoding="ascii",
                    errors="replace",
                ) as stat_file:
                    stat = stat_file.read()
                closing_parenthesis = stat.rfind(")")
                if closing_parenthesis < 0:
                    raise ValueError("malformed /proc stat record")
                fields = stat[closing_parenthesis + 2 :].split()
                # utime/stime cover the live process; cutime/cstime preserve
                # CPU consumed by descendants that this process has reaped.
                total_cpu_ticks += sum(int(value) for value in fields[11:15])
                cpu_observed = True
            except (FileNotFoundError, ProcessLookupError):
                cpu_includes_descendants = False
            except (IndexError, OSError, ValueError):
                cpu_includes_descendants = False

        try:
            with os.scandir(f"/proc/{current_pid}/task") as task_entries:
                thread_ids: list[str] = []
                for entry in task_entries:
                    if (
                        sampled_threads >= _LINUX_MAX_THREADS_PER_SAMPLE
                        or time.perf_counter_ns() >= sample_deadline_ns
                    ):
                        budget_exhausted = True
                        break
                    if entry.name.isdigit():
                        thread_ids.append(entry.name)
                        sampled_threads += 1
        except (FileNotFoundError, ProcessLookupError):
            if not member_is_zombie:
                includes_descendants = False
                cpu_includes_descendants = False
            continue
        except OSError:
            if not member_is_zombie:
                includes_descendants = False
                cpu_includes_descendants = False
            thread_ids = []
        if not thread_ids and not member_is_zombie:
            includes_descendants = False
            cpu_includes_descendants = False
        for thread_id in thread_ids:
            if (
                budget_exhausted
                or time.perf_counter_ns() >= sample_deadline_ns
            ):
                budget_exhausted = True
                break
            try:
                with open(
                    f"/proc/{current_pid}/task/{thread_id}/children",
                    encoding="ascii",
                    errors="replace",
                ) as children_file:
                    children_text = children_file.read(
                        _LINUX_MAX_CHILDREN_BYTES + 1
                    )
                if len(children_text) > _LINUX_MAX_CHILDREN_BYTES:
                    budget_exhausted = True
                    break
                for value in children_text.split():
                    child_pid = int(value)
                    if child_pid in scheduled:
                        continue
                    if (
                        len(scheduled) >= _LINUX_MAX_PROCESSES_PER_SAMPLE
                        or time.perf_counter_ns() >= sample_deadline_ns
                    ):
                        budget_exhausted = True
                        break
                    scheduled.add(child_pid)
                    pending.append(child_pid)
            except (FileNotFoundError, ProcessLookupError):
                includes_descendants = False
                cpu_includes_descendants = False
            except (OSError, ValueError):
                includes_descendants = False
                cpu_includes_descendants = False
            if budget_exhausted:
                break
        if budget_exhausted:
            includes_descendants = False
            cpu_includes_descendants = False
            break

    if not observed:
        return None
    cpu_time_ns = (
        total_cpu_ticks * 1_000_000_000 // clock_ticks
        if cpu_observed and clock_ticks > 0
        else None
    )
    return MemorySample(
        total_rss_bytes,
        includes_descendants,
        cpu_time_ns,
        cpu_includes_descendants if cpu_time_ns is not None else None,
    )


def _psutil_tree_rss(pid: int) -> MemorySample | None:
    """Use psutil when available without making it a package dependency."""

    try:
        import psutil  # type: ignore[import-not-found]

        sample_deadline_ns = time.perf_counter_ns() + _LINUX_SAMPLE_BUDGET_NS
        process = psutil.Process(pid)
        try:
            root_create_time = float(process.create_time())
        except (psutil.Error, OSError):
            return None

        rss_bytes = 0
        rss_observed = False
        rss_complete = True
        cpu_time_ns = 0
        cpu_observed = False
        cpu_complete = True

        def sample_stable_member(
            member_pid: int,
            *,
            expected_create_time: float | None,
            expected_parent_pid: int | None,
        ) -> tuple[bool, float | None, int | None, int | None, bool]:
            """Stage one observation and commit it only after identity checks."""

            try:
                member = psutil.Process(member_pid)
                before_create_time = float(member.create_time())
                before_parent_pid = int(member.ppid())
            except (psutil.Error, OSError):
                return False, None, None, None, False
            if (
                expected_create_time is not None
                and before_create_time != expected_create_time
            ):
                return False, None, None, None, False
            if (
                expected_parent_pid is not None
                and before_parent_pid != expected_parent_pid
            ):
                return False, None, None, None, False

            member_rss: int | None
            member_cpu_ns: int | None
            historical_cpu_complete = True
            try:
                member_rss = int(member.memory_info().rss)
            except (psutil.Error, OSError):
                member_rss = None
            try:
                cpu_times = member.cpu_times()
                children_user = getattr(cpu_times, "children_user", None)
                children_system = getattr(cpu_times, "children_system", None)
                historical_cpu_complete = (
                    os.name != "nt"
                    and children_user is not None
                    and children_system is not None
                )
                member_cpu_ns = int(
                    (
                        float(cpu_times.user)
                        + float(cpu_times.system)
                        + (
                            float(children_user)
                            if children_user is not None
                            else 0.0
                        )
                        + (
                            float(children_system)
                            if children_system is not None
                            else 0.0
                        )
                    )
                    * 1_000_000_000
                )
            except (psutil.Error, OSError):
                member_cpu_ns = None
                historical_cpu_complete = False

            try:
                current = psutil.Process(member_pid)
                after_create_time = float(current.create_time())
                after_parent_pid = int(current.ppid())
            except (psutil.Error, OSError):
                return False, None, None, None, False
            if (
                after_create_time != before_create_time
                or after_parent_pid != before_parent_pid
            ):
                return False, None, None, None, False
            return (
                True,
                before_create_time,
                member_rss,
                member_cpu_ns,
                historical_cpu_complete,
            )

        (
            root_stable,
            _,
            root_rss,
            root_cpu_ns,
            root_historical_cpu_complete,
        ) = sample_stable_member(
            pid,
            expected_create_time=root_create_time,
            expected_parent_pid=None,
        )
        if not root_stable:
            return None
        if root_rss is None:
            rss_complete = False
        else:
            rss_bytes += root_rss
            rss_observed = True
        if root_cpu_ns is None:
            cpu_complete = False
        else:
            cpu_time_ns += root_cpu_ns
            cpu_observed = True
            cpu_complete = (
                cpu_complete and root_historical_cpu_complete
            )

        children_by_parent: dict[int, list[int]] = {}
        root_seen = False
        enumeration_complete = True
        scanned_members = 0
        try:
            process_iterator = iter(psutil.process_iter(attrs=("pid", "ppid")))
            while True:
                if (
                    scanned_members >= _LINUX_MAX_PROCESSES_PER_SAMPLE
                    or time.perf_counter_ns() >= sample_deadline_ns
                ):
                    enumeration_complete = False
                    break
                try:
                    member = next(process_iterator)
                except StopIteration:
                    break
                scanned_members += 1
                try:
                    info = member.info
                    member_pid = int(info["pid"])
                    parent_pid = int(info["ppid"])
                except (psutil.Error, OSError, TypeError, ValueError):
                    enumeration_complete = False
                    continue
                if member_pid == pid:
                    root_seen = True
                    continue
                children_by_parent.setdefault(parent_pid, []).append(member_pid)
        except (psutil.Error, OSError):
            enumeration_complete = False

        rss_complete = rss_complete and enumeration_complete and root_seen
        cpu_complete = cpu_complete and enumeration_complete and root_seen
        pending = [(pid, root_create_time)]
        visited_generations = {(pid, root_create_time)}
        traversed_members = 1
        while pending:
            parent_pid, parent_create_time = pending.pop()
            for member_pid in children_by_parent.get(parent_pid, ()):
                if (
                    traversed_members >= _LINUX_MAX_PROCESSES_PER_SAMPLE
                    or time.perf_counter_ns() >= sample_deadline_ns
                ):
                    rss_complete = False
                    cpu_complete = False
                    pending.clear()
                    break
                try:
                    parent_stable = (
                        float(psutil.Process(parent_pid).create_time())
                        == parent_create_time
                    )
                except (psutil.Error, OSError):
                    parent_stable = False
                if not parent_stable:
                    rss_complete = False
                    cpu_complete = False
                    continue
                (
                    member_stable,
                    create_time,
                    member_rss,
                    member_cpu_ns,
                    historical_cpu_complete,
                ) = sample_stable_member(
                    member_pid,
                    expected_create_time=None,
                    expected_parent_pid=parent_pid,
                )
                if not member_stable or create_time is None:
                    rss_complete = False
                    cpu_complete = False
                    continue
                try:
                    parent_still_stable = (
                        float(psutil.Process(parent_pid).create_time())
                        == parent_create_time
                    )
                except (psutil.Error, OSError):
                    parent_still_stable = False
                if not parent_still_stable:
                    rss_complete = False
                    cpu_complete = False
                    continue
                generation = (member_pid, create_time)
                if generation in visited_generations:
                    continue
                visited_generations.add(generation)
                traversed_members += 1
                if member_rss is None:
                    rss_complete = False
                else:
                    rss_bytes += member_rss
                    rss_observed = True
                if member_cpu_ns is None:
                    cpu_complete = False
                else:
                    cpu_time_ns += member_cpu_ns
                    cpu_observed = True
                    cpu_complete = cpu_complete and historical_cpu_complete
                pending.append((member_pid, create_time))

        try:
            root_still_stable = (
                float(psutil.Process(pid).create_time()) == root_create_time
            )
        except (psutil.Error, OSError):
            root_still_stable = False
        rss_complete = rss_complete and root_still_stable
        cpu_complete = cpu_complete and root_still_stable
        if not rss_observed:
            return None
        return MemorySample(
            rss_bytes,
            includes_descendants=rss_complete,
            cpu_time_ns=cpu_time_ns if cpu_observed else None,
            cpu_includes_descendants=cpu_complete if cpu_observed else None,
        )
    except (ImportError, OSError):
        return None
    except Exception as exc:
        # psutil has version-specific process exceptions.  Treat only those
        # originating in its own module as a transient missing observation.
        if exc.__class__.__module__.split(".", 1)[0] == "psutil":
            return None
        raise


def _posix_ps_rss(pid: int) -> MemorySample | None:
    """Portable POSIX fallback that observes the root process only."""

    try:
        result = subprocess.run(
            ("ps", "-o", "rss=", "-p", str(pid)),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.0,
        )
        value = result.stdout.strip().splitlines()
        if not value:
            return None
        return MemorySample(int(value[-1].strip()) * 1_024, False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _select_memory_sampler(
    sampler: MemorySampler | None,
) -> tuple[str, MemorySampler]:
    if sampler is not None:
        if not callable(sampler):
            raise TypeError("memory_sampler must be callable")
        return "custom", sampler
    if os.path.isfile("/proc/self/status"):
        return "linux-proc", _linux_proc_tree_rss
    try:
        import psutil  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        if os.name == "posix":
            return "posix-ps", _posix_ps_rss
        return "unavailable", lambda pid: None
    return "psutil", _psutil_tree_rss


class _WindowsJob:
    """Own a Windows process tree through a kill-on-close Job Object."""

    def __init__(
        self,
        handle: int,
        *,
        kernel32: Any,
        ctypes_module: Any,
        accounting_type: Any,
    ) -> None:
        self._handle = handle
        self._kernel32 = kernel32
        self._ctypes = ctypes_module
        self._accounting_type = accounting_type
        self._closed = False

    @classmethod
    def attach(
        cls, process: subprocess.Popen[bytes]
    ) -> tuple["_WindowsJob | None", str | None]:
        if os.name != "nt":
            return None, None
        handle: Any = None
        kernel32: Any = None
        try:
            import ctypes
            from ctypes import wintypes

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong),
                ]

            class _BasicLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _ExtendedLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInformation),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            class _BasicAccountingInformation(ctypes.Structure):
                _fields_ = [
                    ("TotalUserTime", ctypes.c_longlong),
                    ("TotalKernelTime", ctypes.c_longlong),
                    ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                    ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                    ("TotalPageFaultCount", wintypes.DWORD),
                    ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD),
                    ("TotalTerminatedProcesses", wintypes.DWORD),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [
                wintypes.LPVOID,
                wintypes.LPCWSTR,
            ]
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [
                wintypes.HANDLE,
                wintypes.HANDLE,
            ]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            kernel32.TerminateJobObject.argtypes = [
                wintypes.HANDLE,
                wintypes.UINT,
            ]
            kernel32.TerminateJobObject.restype = wintypes.BOOL
            kernel32.QueryInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.LPVOID,
            ]
            kernel32.QueryInformationJobObject.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                error_code = ctypes.get_last_error()
                return None, f"CreateJobObjectW failed with error {error_code}"

            information = _ExtendedLimitInformation()
            information.BasicLimitInformation.LimitFlags = 0x00002000
            if not kernel32.SetInformationJobObject(
                handle,
                9,
                ctypes.byref(information),
                ctypes.sizeof(information),
            ):
                error_code = ctypes.get_last_error()
                kernel32.CloseHandle(handle)
                return None, (
                    "SetInformationJobObject failed with error "
                    f"{error_code}"
                )
            process_handle = wintypes.HANDLE(int(getattr(process, "_handle")))
            if not kernel32.AssignProcessToJobObject(handle, process_handle):
                error_code = ctypes.get_last_error()
                kernel32.CloseHandle(handle)
                return None, (
                    "AssignProcessToJobObject failed with error "
                    f"{error_code}"
                )
            return (
                cls(
                    int(handle),
                    kernel32=kernel32,
                    ctypes_module=ctypes,
                    accounting_type=_BasicAccountingInformation,
                ),
                None,
            )
        except Exception as exc:
            if handle and kernel32 is not None:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass
            return None, f"{type(exc).__name__}: {exc}"

    def cleanup(
        self,
        *,
        timeout_s: float,
    ) -> tuple[bool, int | None, str | None, str | None]:
        """Observe members, terminate them, verify zero active, and close."""

        if self._closed:
            return True, 0, None, None
        errors: list[str] = []
        active_member_count: int | None = None
        observation_error: str | None = None
        verified = False
        try:
            try:
                accounting = self._accounting_type()
                if self._kernel32.QueryInformationJobObject(
                    self._handle,
                    1,
                    self._ctypes.byref(accounting),
                    self._ctypes.sizeof(accounting),
                    None,
                ):
                    active_member_count = int(accounting.ActiveProcesses)
                else:
                    error_code = self._ctypes.get_last_error()
                    observation_error = (
                        "initial QueryInformationJobObject failed with error "
                        f"{error_code}"
                    )
            except Exception as exc:
                observation_error = f"{type(exc).__name__}: {exc}"
            if not self._kernel32.TerminateJobObject(self._handle, 1):
                error_code = self._ctypes.get_last_error()
                errors.append(
                    f"TerminateJobObject failed with error {error_code}"
                )
            deadline = time.perf_counter() + max(0.0, timeout_s)
            while True:
                accounting = self._accounting_type()
                if not self._kernel32.QueryInformationJobObject(
                    self._handle,
                    1,
                    self._ctypes.byref(accounting),
                    self._ctypes.sizeof(accounting),
                    None,
                ):
                    error_code = self._ctypes.get_last_error()
                    errors.append(
                        "QueryInformationJobObject failed with error "
                        f"{error_code}"
                    )
                    break
                if accounting.ActiveProcesses == 0:
                    verified = True
                    break
                if time.perf_counter() >= deadline:
                    errors.append(
                        "Windows Job Object still has active processes"
                    )
                    break
                time.sleep(0.01)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            try:
                if not self._kernel32.CloseHandle(self._handle):
                    error_code = self._ctypes.get_last_error()
                    errors.append(f"CloseHandle failed with error {error_code}")
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
            self._closed = True
        error = "; ".join(errors) or None
        return (
            verified and error is None,
            active_member_count,
            error,
            observation_error,
        )


class _WindowsLaunchSetupError(RuntimeError):
    """Raised internally when suspended Windows containment cannot start."""


def _resume_windows_process(pid: int) -> str | None:
    """Resume the only thread in a newly suspended Windows child."""

    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _ThreadEntry32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD),
                ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG),
                ("tpDeltaPri", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Thread32First.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ThreadEntry32),
        ]
        kernel32.Thread32First.restype = wintypes.BOOL
        kernel32.Thread32Next.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ThreadEntry32),
        ]
        kernel32.Thread32Next.restype = wintypes.BOOL
        kernel32.OpenThread.argtypes = [
            wintypes.DWORD,
            wintypes.BOOL,
            wintypes.DWORD,
        ]
        kernel32.OpenThread.restype = wintypes.HANDLE
        kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
        kernel32.ResumeThread.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000004, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if not snapshot or int(snapshot) == invalid_handle:
            error_code = ctypes.get_last_error()
            return f"CreateToolhelp32Snapshot failed with error {error_code}"
        try:
            entry = _ThreadEntry32()
            entry.dwSize = ctypes.sizeof(entry)
            found = bool(kernel32.Thread32First(snapshot, ctypes.byref(entry)))
            while found:
                if int(entry.th32OwnerProcessID) == pid:
                    thread_handle = kernel32.OpenThread(
                        0x0002,
                        False,
                        entry.th32ThreadID,
                    )
                    if not thread_handle:
                        error_code = ctypes.get_last_error()
                        return f"OpenThread failed with error {error_code}"
                    try:
                        previous_count = int(kernel32.ResumeThread(thread_handle))
                        if previous_count == 0xFFFFFFFF:
                            error_code = ctypes.get_last_error()
                            return f"ResumeThread failed with error {error_code}"
                        if previous_count != 1:
                            return (
                                "unexpected suspended-thread count "
                                f"{previous_count}"
                            )
                        return None
                    finally:
                        kernel32.CloseHandle(thread_handle)
                found = bool(kernel32.Thread32Next(snapshot, ctypes.byref(entry)))
            return "suspended process thread was not found"
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def _signal_process_group(process: subprocess.Popen[bytes], *, force: bool) -> None:
    """Signal the POSIX group or the contained Windows root process.

    Windows descendants remain owned by the Job Object and are terminated by
    its finalizer; using the root process handle here avoids numeric-PID races.
    """

    if os.name == "posix":
        # POSIX cleanup deliberately retains an exited leader as a zombie until
        # every group operation completes.  Once reaped, the numeric PGID is
        # no longer generation-safe and must never be signalled again.
        if process.returncode is not None or not getattr(
            process,
            "_lattice_posix_group_signal_safe",
            True,
        ):
            return
        try:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        except OSError:
            pass
        return
    if process.poll() is not None:
        return
    try:
        if force:
            process.kill()
        else:
            process.terminate()
    except (OSError, subprocess.SubprocessError):
        pass


@dataclass(frozen=True, slots=True)
class _ResourceSnapshot:
    peak_rss_bytes: int | None
    rss_samples: int
    memory_includes_descendants: bool
    memory_limit_exceeded: bool
    cpu_time_ns: int | None
    cpu_samples: int
    cpu_includes_descendants: bool
    cpu_limit_exceeded: bool
    monitor_duration_ns: int


class _ResourceMonitor:
    """Sample process memory/CPU and enforce configured resource limits."""

    def __init__(
        self,
        process: subprocess.Popen[bytes],
        *,
        sampler: MemorySampler,
        limit_bytes: int | None,
        cpu_limit_ns: int | None,
        interval_s: float,
        grace_s: float,
        termination_state: _TerminationState,
    ) -> None:
        self.process = process
        self.sampler = sampler
        self.limit_bytes = limit_bytes
        self.cpu_limit_ns = cpu_limit_ns
        self.interval_s = interval_s
        self.grace_ns = _ceil_seconds_to_ns(grace_s)
        self.termination_state = termination_state
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._enabled = True
        self._started_ns: int | None = None
        self._frozen_ns: int | None = None
        self.thread = threading.Thread(
            target=self._run,
            name=f"lattice-profiler-{process.pid}",
            daemon=True,
        )
        self.peak_rss_bytes: int | None = None
        self.samples = 0
        self.includes_descendants = True
        self.limit_exceeded = False
        self.cpu_time_ns: int | None = None
        self.cpu_samples = 0
        self.cpu_includes_descendants = True
        self.cpu_limit_exceeded = False
        self._termination_started_ns: int | None = None
        self._terminal_error: str | None = None

    def start(self) -> None:
        with self._lock:
            self._started_ns = time.perf_counter_ns()
        self.thread.start()

    @property
    def terminal_error(self) -> str | None:
        with self._lock:
            return self._terminal_error

    def freeze(self) -> None:
        """Disable future samples and wake the monitor without waiting."""

        with self._lock:
            if self._frozen_ns is None:
                self._frozen_ns = time.perf_counter_ns()
            self._enabled = False
        self.stop_event.set()

    def join(self) -> bool:
        """Wait a bounded time for a previously started monitor thread."""

        self.thread.join(timeout=1.25)
        return not self.thread.is_alive()

    def stop(self) -> bool:
        self.freeze()
        return self.join()

    def snapshot(self) -> _ResourceSnapshot:
        """Freeze resource peaks, sample counts, coverage, and limit state."""

        with self._lock:
            monitor_duration_ns = 0
            if self._started_ns is not None:
                finished_ns = self._frozen_ns or time.perf_counter_ns()
                monitor_duration_ns = max(0, finished_ns - self._started_ns)
            return _ResourceSnapshot(
                peak_rss_bytes=self.peak_rss_bytes,
                rss_samples=self.samples,
                memory_includes_descendants=self.includes_descendants,
                memory_limit_exceeded=self.limit_exceeded,
                cpu_time_ns=self.cpu_time_ns,
                cpu_samples=self.cpu_samples,
                cpu_includes_descendants=self.cpu_includes_descendants,
                cpu_limit_exceeded=self.cpu_limit_exceeded,
                monitor_duration_ns=monitor_duration_ns,
            )

    def _sample(self) -> None:
        try:
            if _wait_for_root_exit(self.process, 0.0):
                return
        except Exception:
            return
        try:
            sample = self.sampler(self.process.pid)
        except Exception:
            # Telemetry must never crash the compiler it observes.  A failed
            # sample remains visible through the sample count/capability data.
            return
        except BaseException as exc:
            with self._lock:
                self._terminal_error = f"{type(exc).__name__}: {exc}"
                self._enabled = False
            self.termination_state.claim("monitor_failure")
            self.stop_event.set()
            return
        if sample is None:
            return
        if not isinstance(sample, MemorySample):
            return
        try:
            if _wait_for_root_exit(self.process, 0.0):
                return
        except Exception:
            return
        should_terminate = False
        with self._lock:
            if not self._enabled:
                return
            self.samples += 1
            self.includes_descendants = (
                self.includes_descendants and sample.includes_descendants
            )
            if self.peak_rss_bytes is None or sample.rss_bytes > self.peak_rss_bytes:
                self.peak_rss_bytes = sample.rss_bytes
            if self.limit_bytes is not None and sample.rss_bytes > self.limit_bytes:
                if not self.limit_exceeded:
                    self.limit_exceeded = True
                    should_terminate = self.termination_state.claim("memory_limit")
                    if should_terminate:
                        self._termination_started_ns = (
                            self.termination_state.claimed_ns
                        )
            if sample.cpu_time_ns is not None:
                self.cpu_samples += 1
                self.cpu_includes_descendants = (
                    self.cpu_includes_descendants
                    and bool(sample.cpu_includes_descendants)
                )
                if (
                    self.cpu_time_ns is None
                    or sample.cpu_time_ns > self.cpu_time_ns
                ):
                    self.cpu_time_ns = sample.cpu_time_ns
                if (
                    self.cpu_limit_ns is not None
                    and sample.cpu_time_ns > self.cpu_limit_ns
                    and not self.cpu_limit_exceeded
                ):
                    self.cpu_limit_exceeded = True
                    if not should_terminate:
                        should_terminate = self.termination_state.claim("cpu_limit")
                    if should_terminate:
                        self._termination_started_ns = (
                            self.termination_state.claimed_ns
                        )
        if should_terminate:
            with self._lock:
                if self._enabled:
                    try:
                        root_exited = _wait_for_root_exit(self.process, 0.0)
                    except Exception:
                        root_exited = False
                    if not root_exited:
                        self.termination_state.mark_root_termination_requested()
                    _signal_process_group(self.process, force=False)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            self._sample()
            with self._lock:
                if not self._enabled:
                    break
                termination_started_ns = self._termination_started_ns
            try:
                root_exited = _wait_for_root_exit(self.process, 0.0)
            except Exception:
                root_exited = False
            if root_exited and termination_started_ns is None:
                break
            wait_s = self.interval_s
            if termination_started_ns is not None:
                remaining_ns = self.grace_ns - (
                    time.perf_counter_ns() - termination_started_ns
                )
                if remaining_ns <= 0:
                    with self._lock:
                        if self._enabled and not self.stop_event.is_set():
                            try:
                                root_exited = _wait_for_root_exit(
                                    self.process,
                                    0.0,
                                )
                            except Exception:
                                root_exited = False
                            if not root_exited:
                                self.termination_state.mark_root_termination_requested()
                            _signal_process_group(self.process, force=True)
                else:
                    wait_s = min(wait_s, remaining_ns / 1_000_000_000)
            self.stop_event.wait(wait_s)


def _schedule_deferred_posix_reap(
    process: subprocess.Popen[bytes], monitor: _ResourceMonitor
) -> str | None:
    """Reap only after an in-flight sampler releases the retained POSIX PID."""

    def reap_after_monitor() -> None:
        monitor.thread.join()
        try:
            process.wait()
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        threading.Thread(
            target=reap_after_monitor,
            name=f"lattice-profiler-reaper-{process.pid}",
            daemon=True,
        ).start()
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def _normalize_command(
    command: Sequence[os.PathLike[str] | str] | str,
) -> tuple[str, ...]:
    if isinstance(command, str):
        if not command:
            raise ValueError("command must not be empty")
        return (command,)
    normalized = tuple(os.fsdecode(os.fspath(part)) for part in command)
    if not normalized:
        raise ValueError("command must not be empty")
    if not normalized[0]:
        raise ValueError("command executable must not be empty")
    return normalized


@dataclass(frozen=True, slots=True)
class _CaptureSnapshot:
    data: bytes
    observed_bytes: int
    complete: bool
    error: str | None
    stopped: bool
    cancellable: bool

    @property
    def retained_bytes(self) -> int:
        return len(self.data)

    @property
    def truncated(self) -> bool:
        return self.observed_bytes > self.retained_bytes


class _BoundedPipeCollector:
    """Drain one child pipe while retaining only a bounded byte prefix."""

    def __init__(
        self,
        stream: BinaryIO,
        *,
        max_bytes: int | None,
        stream_name: str,
    ) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._buffer = bytearray()
        self._observed_bytes = 0
        self._complete = False
        self._error: str | None = None
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._forced_close_event = threading.Event()
        self._fd = stream.fileno()
        try:
            os.set_blocking(self._fd, False)
            self._nonblocking = True
        except (AttributeError, OSError, ValueError):
            self._nonblocking = False
        self._started = False
        self._thread = threading.Thread(
            target=self._run,
            name=f"lattice-profiler-{stream_name}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()
        self._started = True

    @property
    def healthy(self) -> bool:
        with self._lock:
            return self._error is None and (
                not self._started or self._thread.is_alive() or self._complete
            )

    def _run(self) -> None:
        try:
            while not self._cancel_event.is_set():
                try:
                    chunk = os.read(self._fd, 65_536)
                except BlockingIOError:
                    self._cancel_event.wait(0.01)
                    continue
                if not chunk:
                    forced_close_at_read = self._forced_close_event.is_set()
                    with self._lock:
                        if (
                            self._nonblocking
                            or not forced_close_at_read
                        ):
                            self._complete = True
                        else:
                            self._error = (
                                self._error
                                or "capture cancelled before EOF"
                            )
                    break
                with self._lock:
                    self._observed_bytes += len(chunk)
                    remaining = (
                        None
                        if self._max_bytes is None
                        else max(0, self._max_bytes - len(self._buffer))
                    )
                    if remaining is None:
                        self._buffer.extend(chunk)
                    elif remaining:
                        self._buffer.extend(chunk[:remaining])
            if self._cancel_event.is_set():
                with self._lock:
                    if not self._complete:
                        self._error = (
                            self._error or "capture cancelled before EOF"
                        )
        except Exception as exc:
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                self._stream.close()
            except OSError:
                pass

    def finish(self, *, timeout_s: float = 1.0) -> _CaptureSnapshot:
        if self._started:
            self._thread.join(timeout=max(0.0, timeout_s))
        if self._started and self._thread.is_alive():
            self._cancel_event.set()
            if self._nonblocking:
                self._thread.join(timeout=0.1)
        if not self._started or self._thread.is_alive():
            self._forced_close_event.set()
            try:
                self._stream.close()
            except OSError:
                pass
        if self._started and self._thread.is_alive():
            self._thread.join(timeout=0.1)
        with self._lock:
            complete = self._complete and not self._thread.is_alive()
            error = self._error
            if not self._started:
                error = error or "collector thread did not start"
            elif self._thread.is_alive():
                error = error or "collector thread did not stop"
            elif not self._complete:
                error = error or "collector thread stopped before EOF"
            return _CaptureSnapshot(
                data=bytes(self._buffer),
                observed_bytes=self._observed_bytes,
                complete=complete,
                error=error,
                stopped=self._started and not self._thread.is_alive(),
                cancellable=self._nonblocking,
            )


@dataclass(frozen=True, slots=True)
class _InputSnapshot:
    original_bytes: int
    written_bytes: int
    complete: bool
    error: str | None
    stopped: bool
    cancellable: bool


class _InputWriter:
    """Write child stdin without blocking supervision or output draining."""

    def __init__(self, stream: BinaryIO, data: bytes) -> None:
        self._stream = stream
        self._data = data
        self._written_bytes = 0
        self._complete = False
        self._error: str | None = None
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._fd = stream.fileno()
        try:
            os.set_blocking(self._fd, False)
            self._nonblocking = True
        except (AttributeError, OSError, ValueError):
            self._nonblocking = False
        self._started = False
        self._thread = threading.Thread(
            target=self._run,
            name="lattice-profiler-stdin",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()
        self._started = True

    def _run(self) -> None:
        try:
            view = memoryview(self._data)
            while (
                self._written_bytes < len(view)
                and not self._cancel_event.is_set()
            ):
                try:
                    written = os.write(
                        self._fd,
                        view[self._written_bytes :],
                    )
                except BlockingIOError:
                    self._cancel_event.wait(0.01)
                    continue
                if written is None:
                    written = 0
                if written <= 0:
                    raise OSError("stdin pipe accepted no bytes")
                with self._lock:
                    self._written_bytes += written
            if self._cancel_event.is_set():
                with self._lock:
                    self._error = self._error or "stdin write cancelled"
            else:
                with self._lock:
                    self._complete = True
        except Exception as exc:
            with self._lock:
                self._error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                self._stream.close()
            except OSError:
                pass

    def finish(self, *, timeout_s: float = 1.0) -> _InputSnapshot:
        if self._started:
            self._thread.join(timeout=max(0.0, timeout_s))
        if self._started and self._thread.is_alive():
            self._cancel_event.set()
            if self._nonblocking:
                self._thread.join(timeout=0.1)
        if not self._started or self._thread.is_alive():
            try:
                self._stream.close()
            except OSError:
                pass
        if self._started and self._thread.is_alive():
            self._thread.join(timeout=0.1)
        with self._lock:
            stopped = self._started and not self._thread.is_alive()
            error = self._error
            if not self._started:
                error = error or "stdin writer thread did not start"
            elif not stopped:
                error = error or "stdin writer thread did not stop"
            elif not self._complete:
                error = error or "stdin writer stopped before all bytes were written"
            return _InputSnapshot(
                original_bytes=len(self._data),
                written_bytes=self._written_bytes,
                complete=self._complete and stopped,
                error=error,
                stopped=stopped,
                cancellable=self._nonblocking,
            )


def _decode_capture(
    data: bytes,
    *,
    text_mode: bool,
    encoding: str,
    errors: str,
) -> tuple[bytes | str, bool, str | None]:
    """Decode retained bytes while preserving content after strict failures."""

    if not text_mode:
        return data, False, None
    try:
        decoded = data.decode(encoding, errors=errors)
    except Exception as exc:
        try:
            decoded = data.decode(encoding, errors="replace")
        except Exception:
            decoded = data.decode("utf-8", errors="replace")
        return decoded, True, f"{type(exc).__name__}: {exc}"
    try:
        lossy = decoded.encode(encoding, errors=errors) != data
    except Exception:
        lossy = True
    return decoded, lossy, None


def _close_process_pipes(process: subprocess.Popen[bytes]) -> str | None:
    errors: list[str] = []
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(process, stream_name, None)
        if stream is not None:
            try:
                stream.close()
            except Exception as exc:
                errors.append(f"{stream_name}: {type(exc).__name__}: {exc}")
    return "; ".join(errors) or None


def _posix_root_exit_observed(process: subprocess.Popen[bytes]) -> bool:
    """Observe root exit without reaping its PID/PGID generation."""

    if process.returncode is not None:
        return True
    required_names = ("P_PID", "WEXITED", "WNOWAIT", "WNOHANG")
    if not hasattr(os, "waitid") or any(
        not hasattr(os, name) for name in required_names
    ):
        raise RuntimeError("POSIX waitid WNOWAIT support is required")
    flags = os.WEXITED | os.WNOWAIT | os.WNOHANG
    while True:
        try:
            result = os.waitid(os.P_PID, process.pid, flags)
            return result is not None and result.si_pid == process.pid
        except InterruptedError:
            continue
        except ChildProcessError as exc:
            setattr(process, "_lattice_posix_group_signal_safe", False)
            raise RuntimeError(
                "root process was reaped before process-group cleanup"
            ) from exc


def _wait_for_root_exit(
    process: subprocess.Popen[bytes], timeout_s: float | None
) -> bool:
    """Wait for root exit while retaining POSIX group identity."""

    if os.name != "posix":
        try:
            process.wait(timeout=timeout_s)
            return True
        except subprocess.TimeoutExpired:
            return False
    deadline = (
        None
        if timeout_s is None
        else time.perf_counter() + max(0.0, timeout_s)
    )
    while True:
        if _posix_root_exit_observed(process):
            return True
        if deadline is not None:
            remaining_s = deadline - time.perf_counter()
            if remaining_s <= 0:
                return False
            time.sleep(min(0.01, remaining_s))
        else:
            time.sleep(0.01)


def _linux_group_has_live_descendants(
    process: subprocess.Popen[bytes], deadline_ns: int
) -> bool | None:
    """Inspect a retained leader's group, excluding dead zombie members."""

    inspected = 0
    uncertain = False
    try:
        process_entries = os.scandir("/proc")
    except OSError:
        return None
    with process_entries:
        for entry in process_entries:
            if not entry.name.isdigit():
                continue
            if (
                inspected >= _POSIX_GROUP_SCAN_MAX_PROCESSES
                or time.perf_counter_ns() >= deadline_ns
            ):
                return None
            inspected += 1
            member_pid = int(entry.name)
            if member_pid == process.pid:
                continue
            try:
                with open(
                    f"/proc/{member_pid}/stat",
                    encoding="ascii",
                    errors="replace",
                ) as stat_file:
                    stat = stat_file.read()
                closing_parenthesis = stat.rfind(")")
                if closing_parenthesis < 0:
                    raise ValueError("malformed /proc stat record")
                fields = stat[closing_parenthesis + 2 :].split()
                state = fields[0]
                process_group = int(fields[2])
            except (FileNotFoundError, ProcessLookupError):
                continue
            except (IndexError, OSError, ValueError):
                uncertain = True
                continue
            if process_group == process.pid and state != "Z":
                return True
    return None if uncertain else False


def _portable_group_has_live_descendants(
    process: subprocess.Popen[bytes], deadline_ns: int
) -> bool | None:
    """Use a bounded portable ``ps`` snapshot for POSIX group membership."""

    remaining_s = max(
        0.001,
        (deadline_ns - time.perf_counter_ns()) / 1_000_000_000,
    )
    try:
        result = subprocess.run(
            ("ps", "-axo", "pid=,pgid=,stat="),
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=remaining_s,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or len(result.stdout) > _LINUX_MAX_CHILDREN_BYTES:
        return None
    inspected = 0
    for line in result.stdout.splitlines():
        if (
            inspected >= _POSIX_GROUP_SCAN_MAX_PROCESSES
            or time.perf_counter_ns() >= deadline_ns
        ):
            return None
        inspected += 1
        fields = line.split()
        if len(fields) < 3:
            return None
        try:
            member_pid = int(fields[0])
            process_group = int(fields[1])
        except ValueError:
            return None
        if (
            member_pid != process.pid
            and process_group == process.pid
            and not fields[2].startswith("Z")
        ):
            return True
    return False


def _posix_group_has_live_descendants(
    process: subprocess.Popen[bytes], *, budget_s: float = 0.1
) -> bool | None:
    """Return live non-root group membership, or ``None`` if unverified."""

    if (
        os.name != "posix"
        or process.returncode is not None
        or not getattr(process, "_lattice_posix_group_signal_safe", True)
    ):
        return None
    deadline_ns = time.perf_counter_ns() + int(
        max(0.001, budget_s) * 1_000_000_000
    )
    if os.path.isfile("/proc/self/status"):
        return _linux_group_has_live_descendants(process, deadline_ns)
    return _portable_group_has_live_descendants(process, deadline_ns)


def _wait_for_posix_descendants(
    process: subprocess.Popen[bytes], timeout_s: float
) -> bool | None:
    """Wait once for all observable live non-root group members to exit."""

    deadline = time.perf_counter() + max(0.0, timeout_s)
    while True:
        remaining_s = max(0.0, deadline - time.perf_counter())
        observed = _posix_group_has_live_descendants(
            process,
            budget_s=min(0.1, max(0.001, remaining_s)),
        )
        if observed is not True:
            return observed
        if remaining_s <= 0:
            return True
        time.sleep(min(0.01, remaining_s))


def _force_remaining_process_tree(
    process: subprocess.Popen[bytes], *, grace_s: float
) -> None:
    """Force any descendants still alive after the graceful interval."""

    grace_s = max(0.0, grace_s)
    if os.name == "posix":
        if process.returncode is not None:
            return
        deadline = time.perf_counter() + grace_s
        while grace_s > 0:
            root_exited = _wait_for_root_exit(process, 0.0)
            descendants = _posix_group_has_live_descendants(
                process,
                budget_s=min(0.01, grace_s),
            )
            if root_exited and descendants is False:
                return
            grace_s = max(0.0, deadline - time.perf_counter())
            if grace_s <= 0:
                break
            time.sleep(min(0.01, grace_s))
        _signal_process_group(process, force=True)
        return
    if os.name == "nt":
        if process.poll() is not None:
            return
        if grace_s > 0:
            try:
                process.wait(timeout=grace_s)
                return
            except subprocess.TimeoutExpired:
                pass
            except (OSError, subprocess.SubprocessError):
                if process.poll() is not None:
                    return
    _signal_process_group(process, force=True)


def _terminate_and_wait(
    process: subprocess.Popen[bytes], *, grace_s: float
) -> bool:
    """Terminate the tree and observe root exit without touching pipes."""

    grace_deadline = time.perf_counter() + max(0.0, grace_s)
    _signal_process_group(process, force=False)
    root_exited = _wait_for_root_exit(process, max(0.0, grace_s))
    remaining_grace_s = max(0.0, grace_deadline - time.perf_counter())
    _force_remaining_process_tree(process, grace_s=remaining_grace_s)
    return root_exited or _wait_for_root_exit(process, 0.0)


def _wait_supervised(
    process: subprocess.Popen[bytes],
    *,
    deadline_ns: int | None,
    resource_limit_active: bool,
    poll_interval_s: float,
    grace_s: float,
    termination_state: _TerminationState,
    capture_health: Callable[[], bool] | None,
) -> bool:
    """Wait for the root process while enforcing supervision limits."""

    def terminate_for_claimed_cause() -> bool:
        try:
            root_exited = _wait_for_root_exit(process, 0.0)
        except Exception:
            root_exited = False
        if not root_exited:
            termination_state.mark_root_termination_requested()
        return _terminate_and_wait(
            process,
            grace_s=termination_state.remaining_grace_s(grace_s),
        )

    supervision_poll_s = (
        min(_SUPERVISION_POLL_S, max(0.01, poll_interval_s))
        if resource_limit_active or capture_health is not None
        else _SUPERVISION_POLL_S
    )

    while True:
        if capture_health is not None and not capture_health():
            termination_state.claim("capture_failure")
        if termination_state.cause in {
            "memory_limit",
            "cpu_limit",
            "monitor_failure",
        }:
            return terminate_for_claimed_cause()
        if termination_state.cause == "capture_failure":
            return terminate_for_claimed_cause()

        remaining_s: float | None = None
        if deadline_ns is not None:
            remaining_ns = deadline_ns - time.perf_counter_ns()
            if remaining_ns <= 0:
                termination_state.claim("timeout")
                return terminate_for_claimed_cause()
            remaining_s = remaining_ns / 1_000_000_000

        wait_s = supervision_poll_s
        if remaining_s is not None:
            wait_s = min(wait_s, remaining_s)

        if _wait_for_root_exit(process, wait_s):
            return True


def profile_subprocess(
    command: Sequence[os.PathLike[str] | str] | str,
    *,
    profiler: PerformanceProfiler | None = None,
    phase: str = "compile",
    limits: PerformanceLimits | None = None,
    cwd: os.PathLike[str] | str | None = None,
    env: Mapping[str, str] | None = None,
    input: bytes | str | None = None,
    text: bool = False,
    encoding: str | None = None,
    errors: str | None = None,
    capture_output: bool = True,
    max_output_bytes: int | None = 1_048_576,
    memory_sampler: MemorySampler | None = None,
    clock_ns: Clock = time.perf_counter_ns,
) -> ProcessProfile:
    """Run and profile a subprocess without raising for process failures.

    Spawn errors, nonzero exits, signals, wall-time limits, and sampled CPU/RSS
    limit violations are returned as structured outcomes.  Captured stdout and
    stderr each retain at most ``max_output_bytes`` while excess bytes continue
    to drain; ``None`` intentionally opts into unbounded retained output.
    Invalid API values still raise immediately.  ``shell=True`` is unsupported.
    """

    normalized_command = _normalize_command(command)
    canonical_phase = _canonical_phase(phase)
    if limits is None:
        limits = PerformanceLimits()
    elif not isinstance(limits, PerformanceLimits):
        raise TypeError("limits must be a PerformanceLimits instance or None")
    if not callable(clock_ns):
        raise TypeError("clock_ns must be callable")
    if profiler is None:
        profiler = PerformanceProfiler(clock_ns=clock_ns)
    elif not isinstance(profiler, PerformanceProfiler):
        raise TypeError("profiler must be a PerformanceProfiler instance or None")
    if not isinstance(text, bool):
        raise TypeError("text must be a boolean")
    if not isinstance(capture_output, bool):
        raise TypeError("capture_output must be a boolean")
    if encoding is not None:
        if not isinstance(encoding, str):
            raise TypeError("encoding must be a string or None")
        if not encoding:
            raise ValueError("encoding must not be empty")
    if errors is not None:
        if not isinstance(errors, str):
            raise TypeError("errors must be a string or None")
        if not errors:
            raise ValueError("errors must not be empty")
    _validate_output_limit(max_output_bytes, name="max_output_bytes")
    backend_name, sampler = _select_memory_sampler(memory_sampler)
    text_mode = text or encoding is not None or errors is not None
    output_encoding = (
        encoding if encoding is not None else locale.getpreferredencoding(False)
    ) if text_mode else None
    output_errors = (errors if errors is not None else "strict") if text_mode else None
    if output_encoding is not None:
        codecs.lookup(output_encoding)
    if output_errors is not None:
        codecs.lookup_error(output_errors)
    if input is not None:
        if text_mode and not isinstance(input, str):
            raise TypeError("input must be str when text mode is enabled")
        if not text_mode and not isinstance(input, bytes):
            raise TypeError("input must be bytes when text mode is disabled")
    input_bytes = (
        input.encode(output_encoding, errors=output_errors)
        if isinstance(input, str)
        else input
    )

    effective_interval_ms = limits.sample_interval_ms
    if backend_name == "posix-ps":
        effective_interval_ms = max(250.0, effective_interval_ms)
    termination_grace_s = (
        _ceil_milliseconds_to_ns(limits.terminate_grace_ms)
        / 1_000_000_000
    )

    phase_baseline = profiler.snapshot()
    profile_id = uuid.uuid4().hex
    started_at_unix_ns = time.time_ns()
    finished_at_unix_ns: int | None = None
    supervision_started_ns = time.perf_counter_ns()
    deadline_ns = (
        None
        if limits.max_wall_time_ms is None
        else supervision_started_ns
        + _ceil_milliseconds_to_ns(limits.max_wall_time_ms)
    )
    execution_finished_ns: int | None = None
    supervision_finished_ns: int | None = None
    process: subprocess.Popen[bytes] | None = None
    monitor: _ResourceMonitor | None = None
    resource_snapshot: _ResourceSnapshot | None = None
    windows_job: _WindowsJob | None = None
    monitor_started = False
    monitor_stopped = True
    resource_snapshot_error: str | None = None
    process_tree_cleanup = "not_applicable"
    root_reaped: bool | None = None
    exit_code: int | None = None
    tree_cleanup_verified = True
    cleanup_error: str | None = None
    residual_tree_observed: bool | None = None
    residual_tree_observation_error: str | None = None
    stdout_collector: _BoundedPipeCollector | None = None
    stderr_collector: _BoundedPipeCollector | None = None
    input_writer: _InputWriter | None = None
    empty_capture = _CaptureSnapshot(b"", 0, True, None, True, True)
    stdout_snapshot = empty_capture
    stderr_snapshot = empty_capture
    input_snapshot = _InputSnapshot(
        original_bytes=0 if input_bytes is None else len(input_bytes),
        written_bytes=0,
        complete=input_bytes is None,
        error=None if input_bytes is None else "process did not spawn",
        stopped=True,
        cancellable=True,
    )
    spawn_error: str | None = None
    launch_error: str | None = None
    supervision_error: str | None = None
    termination_state = _TerminationState()
    cleanup_grace_deadline_ns: int | None = None

    def remaining_cleanup_grace_s(grace_s: float) -> float:
        nonlocal cleanup_grace_deadline_ns
        if cleanup_grace_deadline_ns is None:
            anchor_ns = termination_state.claimed_ns
            if anchor_ns is None:
                anchor_ns = time.perf_counter_ns()
            cleanup_grace_deadline_ns = (
                anchor_ns + _ceil_seconds_to_ns(grace_s)
            )
        return max(
            0.0,
            (
                cleanup_grace_deadline_ns - time.perf_counter_ns()
            ) / 1_000_000_000,
        )

    def record_supervision_error(stage: str, exc: BaseException) -> str:
        nonlocal supervision_error
        detail = f"{stage}: {type(exc).__name__}: {exc}"
        if supervision_error is None:
            supervision_error = detail
        else:
            supervision_error = f"{supervision_error}; {detail}"
        termination_state.claim("supervision_failure")
        return detail

    def poll_safely(
        child: subprocess.Popen[bytes], *, stage: str
    ) -> int | None:
        try:
            if os.name == "posix" and child.returncode is None:
                return 0 if _posix_root_exit_observed(child) else None
            return child.poll()
        except Exception as exc:
            record_supervision_error(stage, exc)
            return child.returncode

    def signal_safely(
        child: subprocess.Popen[bytes], *, force: bool, stage: str
    ) -> None:
        try:
            if poll_safely(
                child,
                stage=f"{stage} root status probe",
            ) is None:
                termination_state.mark_root_termination_requested()
            _signal_process_group(child, force=force)
        except Exception as exc:
            record_supervision_error(stage, exc)

    def terminate_safely(
        child: subprocess.Popen[bytes], *, grace_s: float, stage: str
    ) -> bool:
        try:
            if poll_safely(
                child,
                stage=f"{stage} root status probe",
            ) is None:
                termination_state.mark_root_termination_requested()
            return _terminate_and_wait(
                child,
                grace_s=remaining_cleanup_grace_s(grace_s),
            )
        except Exception as exc:
            record_supervision_error(stage, exc)
            return poll_safely(child, stage=f"{stage} status probe") is not None

    def force_tree_safely(
        child: subprocess.Popen[bytes], *, grace_s: float, stage: str
    ) -> None:
        try:
            if poll_safely(
                child,
                stage=f"{stage} root status probe",
            ) is None:
                termination_state.mark_root_termination_requested()
            _force_remaining_process_tree(
                child,
                grace_s=remaining_cleanup_grace_s(grace_s),
            )
        except Exception as exc:
            record_supervision_error(stage, exc)

    def finish_capture_safely(
        collector: _BoundedPipeCollector,
        current: _CaptureSnapshot,
        *,
        timeout_s: float,
        stream_name: str,
    ) -> _CaptureSnapshot:
        try:
            return collector.finish(timeout_s=timeout_s)
        except Exception as exc:
            detail = record_supervision_error(
                f"{stream_name} collector cleanup", exc
            )
            error = (
                detail
                if current.error is None
                else f"{current.error}; {detail}"
            )
            return replace(
                current,
                complete=False,
                error=error,
                stopped=False,
                cancellable=bool(getattr(collector, "_nonblocking", False)),
            )

    def finish_input_safely(
        writer: _InputWriter,
        current: _InputSnapshot,
        *,
        timeout_s: float,
    ) -> _InputSnapshot:
        try:
            return writer.finish(timeout_s=timeout_s)
        except Exception as exc:
            detail = record_supervision_error("stdin writer cleanup", exc)
            current_error = (
                None
                if current.error == "process did not spawn"
                else current.error
            )
            error = (
                detail
                if current_error is None
                else f"{current_error}; {detail}"
            )
            return replace(
                current,
                complete=False,
                error=error,
                stopped=False,
                cancellable=bool(getattr(writer, "_nonblocking", False)),
            )

    def snapshot_monitor_safely(
        resource_monitor: _ResourceMonitor,
    ) -> _ResourceSnapshot:
        nonlocal resource_snapshot_error
        try:
            return resource_monitor.snapshot()
        except Exception as exc:
            resource_snapshot_error = record_supervision_error(
                "resource monitor snapshot", exc
            )

        rss_samples_value = resource_monitor.samples
        peak_rss_value = resource_monitor.peak_rss_bytes
        rss_samples_value = (
            rss_samples_value
            if type(rss_samples_value) is int and rss_samples_value > 0
            else 0
        )
        peak_rss_value = (
            peak_rss_value
            if type(peak_rss_value) is int and peak_rss_value >= 0
            else None
        )
        if peak_rss_value is None or rss_samples_value == 0:
            peak_rss_value = None
            rss_samples_value = 0

        cpu_samples_value = resource_monitor.cpu_samples
        cpu_time_value = resource_monitor.cpu_time_ns
        cpu_samples_value = (
            cpu_samples_value
            if type(cpu_samples_value) is int and cpu_samples_value > 0
            else 0
        )
        cpu_time_value = (
            cpu_time_value
            if type(cpu_time_value) is int and cpu_time_value >= 0
            else None
        )
        if cpu_time_value is None or cpu_samples_value == 0:
            cpu_time_value = None
            cpu_samples_value = 0
        cpu_samples_value = min(cpu_samples_value, rss_samples_value)
        if cpu_samples_value == 0:
            cpu_time_value = None

        started_ns = resource_monitor._started_ns
        frozen_ns = resource_monitor._frozen_ns
        monitor_duration_ns = (
            max(0, frozen_ns - started_ns)
            if type(started_ns) is int and type(frozen_ns) is int
            else 0
        )
        return _ResourceSnapshot(
            peak_rss_bytes=peak_rss_value,
            rss_samples=rss_samples_value,
            memory_includes_descendants=bool(
                rss_samples_value > 0
                and resource_monitor.includes_descendants
            ),
            memory_limit_exceeded=bool(
                rss_samples_value > 0
                and resource_monitor.limit_exceeded
            ),
            cpu_time_ns=cpu_time_value,
            cpu_samples=cpu_samples_value,
            cpu_includes_descendants=bool(
                cpu_samples_value > 0
                and resource_monitor.cpu_includes_descendants
            ),
            cpu_limit_exceeded=bool(
                cpu_samples_value > 0
                and resource_monitor.cpu_limit_exceeded
            ),
            monitor_duration_ns=monitor_duration_ns,
        )

    popen_options: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdin": subprocess.PIPE if input_bytes is not None else None,
        "stdout": subprocess.PIPE if capture_output else None,
        "stderr": subprocess.PIPE if capture_output else None,
        "bufsize": 0,
    }
    if os.name == "posix":
        popen_options["start_new_session"] = True
    elif os.name == "nt":
        popen_options["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | 0x00000004
        )

    with profiler.phase(canonical_phase) as phase_timer:
        try:
            process = subprocess.Popen(normalized_command, **popen_options)
        except OSError as exc:
            spawn_error = f"{type(exc).__name__}: {exc}"
            execution_finished_ns = time.perf_counter_ns()
            phase_timer.mark_failed()
        else:
            if os.name == "posix":
                setattr(process, "_lattice_posix_group_signal_safe", True)
            try:
                windows_job, job_error = _WindowsJob.attach(process)
                if job_error is not None:
                    raise _WindowsLaunchSetupError(job_error)
                if os.name == "nt" and windows_job is None:
                    raise _WindowsLaunchSetupError(
                        "Windows Job Object was not established"
                    )
                if capture_output:
                    if process.stdout is None or process.stderr is None:
                        raise RuntimeError("capture pipes were not created")
                    stdout_collector = _BoundedPipeCollector(
                        process.stdout,
                        max_bytes=max_output_bytes,
                        stream_name=f"stdout-{process.pid}",
                    )
                    stderr_collector = _BoundedPipeCollector(
                        process.stderr,
                        max_bytes=max_output_bytes,
                        stream_name=f"stderr-{process.pid}",
                    )
                    stdout_collector.start()
                    stderr_collector.start()
                if input_bytes is not None:
                    if process.stdin is None:
                        raise RuntimeError("stdin pipe was not created")
                    input_writer = _InputWriter(process.stdin, input_bytes)
                    input_writer.start()

                monitor = _ResourceMonitor(
                    process,
                    sampler=sampler,
                    limit_bytes=limits.max_peak_memory_bytes,
                    cpu_limit_ns=(
                        None
                        if limits.max_cpu_time_ms is None
                        else int(limits.max_cpu_time_ms * 1_000_000)
                    ),
                    interval_s=effective_interval_ms / 1_000,
                    grace_s=termination_grace_s,
                    termination_state=termination_state,
                )
                deadline_expired = (
                    deadline_ns is not None
                    and time.perf_counter_ns() >= deadline_ns
                )
                if deadline_expired:
                    termination_state.claim("timeout")
                else:
                    resume_error = _resume_windows_process(process.pid)
                    if resume_error is not None:
                        raise _WindowsLaunchSetupError(resume_error)
                monitor.start()
                monitor_started = True
                collectors = tuple(
                    collector
                    for collector in (stdout_collector, stderr_collector)
                    if collector is not None
                )
                root_exited = _wait_supervised(
                    process,
                    deadline_ns=deadline_ns,
                    resource_limit_active=(
                        limits.max_peak_memory_bytes is not None
                        or limits.max_cpu_time_ms is not None
                    ),
                    poll_interval_s=effective_interval_ms / 1_000,
                    grace_s=termination_grace_s,
                    termination_state=termination_state,
                    capture_health=(
                        (lambda: all(collector.healthy for collector in collectors))
                        if collectors
                        else None
                    ),
                )
                if root_exited:
                    execution_finished_ns = time.perf_counter_ns()
            except Exception as exc:
                if isinstance(exc, _WindowsLaunchSetupError):
                    launch_error = str(exc)
                    failure_cause = "launch_setup_failure"
                    failure_error = launch_error
                else:
                    supervision_error = f"{type(exc).__name__}: {exc}"
                    failure_cause = "supervision_failure"
                    failure_error = supervision_error
                termination_state.claim(failure_cause)
                phase_timer.mark_failed()
                signal_safely(
                    process,
                    force=True,
                    stage="post-spawn failure signal",
                )
                launch_exited = terminate_safely(
                    process,
                    grace_s=termination_grace_s,
                    stage="post-spawn failure termination",
                )
                if launch_exited:
                    execution_finished_ns = time.perf_counter_ns()
                if input_bytes is not None and input_writer is None:
                    input_snapshot = _InputSnapshot(
                        original_bytes=len(input_bytes),
                        written_bytes=0,
                        complete=False,
                        error=f"process supervision failed: {failure_error}",
                        stopped=True,
                        cancellable=True,
                    )
                if capture_output:
                    missing_capture = _CaptureSnapshot(
                        data=b"",
                        observed_bytes=0,
                        complete=False,
                        error=f"process supervision failed: {failure_error}",
                        stopped=True,
                        cancellable=True,
                    )
                    if stdout_collector is None:
                        stdout_snapshot = missing_capture
                    if stderr_collector is None:
                        stderr_snapshot = missing_capture
            except BaseException:
                phase_timer.mark_failed()
                signal_safely(
                    process,
                    force=True,
                    stage="exceptional-exit signal",
                )
                terminate_safely(
                    process,
                    grace_s=termination_grace_s,
                    stage="exceptional-exit termination",
                )
                raise
            finally:
                try:
                    monitor_should_join = monitor_started
                    if monitor is not None:
                        try:
                            monitor.freeze()
                            monitor_should_join = (
                                monitor_should_join
                                or monitor.thread.is_alive()
                            )
                        except Exception as exc:
                            record_supervision_error(
                                "resource monitor freeze", exc
                            )
                    if monitor is not None and monitor_should_join:
                        try:
                            monitor_stopped = monitor.join()
                        except Exception as exc:
                            monitor_stopped = False
                            record_supervision_error(
                                "resource monitor join", exc
                            )
                        if not monitor_stopped:
                            termination_state.claim("monitor_failure")
                    if monitor is not None and monitor.terminal_error is not None:
                        resource_snapshot_error = (
                            resource_snapshot_error
                            or "resource monitor terminated unexpectedly: "
                            f"{monitor.terminal_error}"
                        )
                        record_supervision_error(
                            "resource monitor terminal failure",
                            RuntimeError(monitor.terminal_error),
                        )
                    try:
                        if windows_job is not None:
                            root_exited_before_job_cleanup = (
                                poll_safely(
                                    process,
                                    stage="pre-Job cleanup status probe",
                                )
                                is not None
                            )
                            if not root_exited_before_job_cleanup:
                                termination_state.mark_root_termination_requested()
                            try:
                                (
                                    tree_cleanup_verified,
                                    active_job_members,
                                    cleanup_error,
                                    residual_tree_observation_error,
                                ) = windows_job.cleanup(
                                    timeout_s=(
                                        remaining_cleanup_grace_s(
                                            termination_grace_s
                                        )
                                        + _FORCE_SETTLE_S
                                    )
                                )
                                if active_job_members is None:
                                    residual_tree_observed = None
                                elif root_exited_before_job_cleanup:
                                    residual_tree_observed = (
                                        active_job_members > 0
                                    )
                                elif active_job_members == 0:
                                    residual_tree_observed = False
                                elif active_job_members > 1:
                                    residual_tree_observed = True
                                else:
                                    residual_tree_observed = None
                                    residual_tree_observation_error = (
                                        residual_tree_observation_error
                                        or "active Windows Job member could not "
                                        "be distinguished from the root process"
                                    )
                            except Exception as exc:
                                tree_cleanup_verified = False
                                cleanup_error = (
                                    "Windows Job cleanup: "
                                    f"{type(exc).__name__}: {exc}"
                                )
                                residual_tree_observation_error = (
                                    residual_tree_observation_error
                                    or cleanup_error
                                )
                            if (
                                root_exited_before_job_cleanup
                                and residual_tree_observed
                            ):
                                termination_state.claim(
                                    "orphaned_descendants"
                                )
                        if os.name == "posix":
                            residual_tree_observed = (
                                _posix_group_has_live_descendants(process)
                            )
                            if residual_tree_observed is None:
                                residual_tree_observation_error = (
                                    "POSIX process-group membership could not "
                                    "be verified before cleanup"
                                )
                                signal_safely(
                                    process,
                                    force=True,
                                    stage="unverified retained-group signal",
                                )
                        if (
                            termination_state.cause is None
                            and poll_safely(
                                process,
                                stage="orphan detection status probe",
                            )
                            is not None
                            and residual_tree_observed
                        ):
                            termination_state.claim("orphaned_descendants")
                        if termination_state.cause == "orphaned_descendants":
                            terminate_safely(
                                process,
                                grace_s=termination_grace_s,
                                stage="orphaned-descendant termination",
                            )
                        elif termination_state.cause is not None:
                            force_tree_safely(
                                process,
                                grace_s=termination_grace_s,
                                stage="failed-process tree cleanup",
                            )
                        if poll_safely(
                            process,
                            stage="pre-cleanup root status probe",
                        ) is None:
                            terminate_safely(
                                process,
                                grace_s=termination_grace_s,
                                stage="root-process termination",
                            )
                        root_exited = (
                            poll_safely(
                                process,
                                stage="post-cleanup root status probe",
                            )
                            is not None
                        )
                        if root_exited and execution_finished_ns is None:
                            execution_finished_ns = time.perf_counter_ns()
                    except Exception as exc:
                        detail = record_supervision_error(
                            "process-tree cleanup", exc
                        )
                        tree_cleanup_verified = False
                        cleanup_error = cleanup_error or detail
                        force_tree_safely(
                            process,
                            grace_s=termination_grace_s,
                            stage="process-tree cleanup recovery",
                        )
                finally:
                    try:
                        io_cleanup_deadline = time.perf_counter() + 1.25
                        if stdout_collector is not None:
                            stdout_snapshot = finish_capture_safely(
                                stdout_collector,
                                stdout_snapshot,
                                timeout_s=max(
                                    0.0,
                                    io_cleanup_deadline - time.perf_counter(),
                                ),
                                stream_name="stdout",
                            )
                        if stderr_collector is not None:
                            stderr_snapshot = finish_capture_safely(
                                stderr_collector,
                                stderr_snapshot,
                                timeout_s=max(
                                    0.0,
                                    io_cleanup_deadline - time.perf_counter(),
                                ),
                                stream_name="stderr",
                            )
                        if input_writer is not None:
                            input_snapshot = finish_input_safely(
                                input_writer,
                                input_snapshot,
                                timeout_s=max(
                                    0.0,
                                    io_cleanup_deadline - time.perf_counter(),
                                ),
                            )
                    finally:
                        pipe_error = _close_process_pipes(process)
                        if pipe_error is not None:
                            record_supervision_error(
                                "process pipe closure",
                                OSError(pipe_error),
                            )

            if capture_output and (
                not stdout_snapshot.complete or not stderr_snapshot.complete
            ):
                root_active = poll_safely(
                    process,
                    stage="capture-retry status probe",
                ) is None
                if os.name == "posix" or root_active:
                    signal_safely(
                        process,
                        force=True,
                        stage="capture-failure signal",
                    )
                retry_deadline = time.perf_counter() + 0.25
                if stdout_collector is not None and not stdout_snapshot.stopped:
                    stdout_snapshot = finish_capture_safely(
                        stdout_collector,
                        stdout_snapshot,
                        timeout_s=max(
                            0.0, retry_deadline - time.perf_counter()
                        ),
                        stream_name="stdout",
                    )
                if stderr_collector is not None and not stderr_snapshot.stopped:
                    stderr_snapshot = finish_capture_safely(
                        stderr_collector,
                        stderr_snapshot,
                        timeout_s=max(
                            0.0, retry_deadline - time.perf_counter()
                        ),
                        stream_name="stderr",
                    )
                if input_writer is not None and not input_snapshot.stopped:
                    input_snapshot = finish_input_safely(
                        input_writer,
                        input_snapshot,
                        timeout_s=max(
                            0.0, retry_deadline - time.perf_counter()
                        ),
                    )
                if not (
                    stdout_snapshot.complete and stderr_snapshot.complete
                ):
                    termination_state.claim("capture_failure")
            if input_writer is not None and not input_snapshot.stopped:
                input_snapshot = finish_input_safely(
                    input_writer,
                    input_snapshot,
                    timeout_s=0.25,
                )
            if input_writer is not None and not input_snapshot.stopped:
                root_active = poll_safely(
                    process,
                    stage="stdin-retry status probe",
                ) is None
                if os.name == "posix" or root_active:
                    signal_safely(
                        process,
                        force=True,
                        stage="stdin-failure signal",
                    )
                input_snapshot = finish_input_safely(
                    input_writer,
                    input_snapshot,
                    timeout_s=0.1,
                )
            if not input_snapshot.complete or not input_snapshot.stopped:
                termination_state.claim("io_failure")
            if os.name == "posix":
                root_exited_for_cleanup = poll_safely(
                    process,
                    stage="final pre-verification root status probe",
                ) is not None
                if not root_exited_for_cleanup:
                    root_exited_for_cleanup = terminate_safely(
                        process,
                        grace_s=termination_grace_s,
                        stage="final root-process termination",
                    )
                final_settle_deadline = (
                    time.perf_counter() + _FORCE_SETTLE_S
                )
                final_descendants = _posix_group_has_live_descendants(process)
                if final_descendants is not False:
                    if final_descendants is True:
                        residual_tree_observed = True
                        termination_state.claim("orphaned_descendants")
                    signal_safely(
                        process,
                        force=True,
                        stage="final retained-group signal",
                    )
                    final_descendants = _wait_for_posix_descendants(
                        process,
                        max(
                            0.0,
                            final_settle_deadline - time.perf_counter(),
                        ),
                    )
                if final_descendants is False:
                    residual_tree_observed = bool(residual_tree_observed)
                    residual_tree_observation_error = None
                elif final_descendants is True:
                    residual_tree_observed = True
                    residual_tree_observation_error = None
                    cleanup_error = cleanup_error or (
                        "POSIX process group still has live descendants"
                    )
                else:
                    if residual_tree_observed is True:
                        residual_tree_observation_error = None
                    else:
                        residual_tree_observed = None
                        residual_tree_observation_error = (
                            residual_tree_observation_error
                            or "POSIX final group membership could not be verified"
                        )
                    cleanup_error = cleanup_error or (
                        "POSIX process-group cleanup could not be verified"
                    )
                if not root_exited_for_cleanup:
                    cleanup_error = cleanup_error or (
                        "POSIX root did not exit during bounded cleanup"
                    )
                tree_cleanup_verified = bool(
                    root_exited_for_cleanup
                    and final_descendants is False
                    and cleanup_error is None
                )
                if not monitor_stopped and monitor is not None:
                    deferred_reap_error = _schedule_deferred_posix_reap(
                        process,
                        monitor,
                    )
                    if deferred_reap_error is not None:
                        record_supervision_error(
                            "deferred root-process reap",
                            RuntimeError(deferred_reap_error),
                        )
                    exit_code = None
                else:
                    try:
                        exit_code = process.wait(
                            timeout=max(
                                0.0,
                                final_settle_deadline - time.perf_counter(),
                            )
                        )
                    except subprocess.TimeoutExpired:
                        exit_code = None
                    except (OSError, subprocess.SubprocessError) as exc:
                        record_supervision_error("final root-process reap", exc)
                        exit_code = process.returncode
                root_reaped = exit_code is not None
            else:
                exit_code = poll_safely(
                    process,
                    stage="final profile status probe",
                )
                root_reaped = exit_code is not None
            if root_reaped and execution_finished_ns is None:
                execution_finished_ns = time.perf_counter_ns()
            if not root_reaped:
                termination_state.claim("reap_failed")
            if (
                os.name == "nt"
                and windows_job is None
                and launch_error is not None
            ):
                tree_cleanup_verified = root_reaped
                cleanup_error = (
                    None
                    if root_reaped
                    else "suspended Windows root could not be terminated"
                )
            if os.name == "posix":
                process_tree_cleanup = "posix_process_group"
            elif os.name == "nt" and windows_job is not None:
                process_tree_cleanup = "windows_job_object"
            elif os.name == "nt" and launch_error is not None:
                process_tree_cleanup = "windows_suspended_fail_closed"
            else:
                process_tree_cleanup = "root_process_only"
                tree_cleanup_verified = False
                cleanup_error = (
                    cleanup_error or "descendant cleanup is unavailable"
                )
                residual_tree_observation_error = (
                    residual_tree_observation_error
                    or "residual process-tree observation is unavailable"
                )
            if monitor is not None:
                resource_snapshot = snapshot_monitor_safely(monitor)
            if not tree_cleanup_verified:
                termination_state.claim("tree_cleanup_unverified")
            if termination_state.cause is not None or exit_code != 0:
                phase_timer.mark_failed()

    if supervision_finished_ns is None:
        supervision_finished_ns = time.perf_counter_ns()
    if execution_finished_ns is None:
        execution_finished_ns = supervision_finished_ns
    if finished_at_unix_ns is None:
        finished_at_unix_ns = max(started_at_unix_ns, time.time_ns())
    if resource_snapshot is None:
        peak_rss_bytes = None
        rss_samples = 0
        sampled_descendants = False
        memory_limit_exceeded = False
        cpu_time_ns = None
        cpu_samples = 0
        cpu_sampled_descendants = False
        cpu_limit_exceeded = False
        monitor_duration_ns = 0
    else:
        peak_rss_bytes = resource_snapshot.peak_rss_bytes
        rss_samples = resource_snapshot.rss_samples
        sampled_descendants = resource_snapshot.memory_includes_descendants
        memory_limit_exceeded = resource_snapshot.memory_limit_exceeded
        cpu_time_ns = resource_snapshot.cpu_time_ns
        cpu_samples = resource_snapshot.cpu_samples
        cpu_sampled_descendants = (
            resource_snapshot.cpu_includes_descendants
        )
        cpu_limit_exceeded = resource_snapshot.cpu_limit_exceeded
        monitor_duration_ns = resource_snapshot.monitor_duration_ns
    includes_descendants = bool(
        monitor and rss_samples > 0 and sampled_descendants
    )
    if capture_output:
        assert output_encoding is not None or not text_mode
        assert output_errors is not None or not text_mode
        stdout, stdout_decode_lossy, stdout_decode_error = _decode_capture(
            stdout_snapshot.data,
            text_mode=text_mode,
            encoding=output_encoding or "utf-8",
            errors=output_errors or "strict",
        )
        stderr, stderr_decode_lossy, stderr_decode_error = _decode_capture(
            stderr_snapshot.data,
            text_mode=text_mode,
            encoding=output_encoding or "utf-8",
            errors=output_errors or "strict",
        )
    else:
        stdout = None
        stderr = None
        stdout_decode_lossy = False
        stderr_decode_lossy = False
        stdout_decode_error = None
        stderr_decode_error = None
    phase_metrics = profiler.snapshot()
    termination_cause = termination_state.cause
    return ProcessProfile(
        command=normalized_command,
        profile_id=profile_id,
        started_at_unix_ns=started_at_unix_ns,
        finished_at_unix_ns=finished_at_unix_ns,
        phase=canonical_phase,
        wall_time_ns=max(0, supervision_finished_ns - supervision_started_ns),
        execution_time_ns=max(0, execution_finished_ns - supervision_started_ns),
        cleanup_time_ns=max(0, supervision_finished_ns - execution_finished_ns),
        phase_wall_clock_comparable=profiler.uses_system_monotonic_clock,
        cpu_time_ns=cpu_time_ns,
        cpu_tracking_available=cpu_samples > 0,
        cpu_samples=cpu_samples,
        cpu_includes_descendants=bool(
            cpu_samples > 0 and cpu_sampled_descendants
        ),
        cpu_limit_enforced=(
            limits.max_cpu_time_ms is not None
            and cpu_samples > 0
            and resource_snapshot_error is None
        ),
        cpu_limit_ms=limits.max_cpu_time_ms,
        cpu_limit_exceeded=cpu_limit_exceeded,
        peak_rss_bytes=peak_rss_bytes,
        rss_samples=rss_samples,
        sample_interval_ms=effective_interval_ms,
        terminate_grace_ms=limits.terminate_grace_ms,
        memory_backend=backend_name,
        process_tree_cleanup=process_tree_cleanup,
        root_reaped=root_reaped,
        tree_cleanup_verified=tree_cleanup_verified,
        cleanup_error=cleanup_error,
        residual_tree_observed=residual_tree_observed,
        residual_tree_observation_error=residual_tree_observation_error,
        includes_descendants=includes_descendants,
        memory_tracking_available=rss_samples > 0,
        memory_limit_enforced=(
            limits.max_peak_memory_bytes is not None
            and rss_samples > 0
            and resource_snapshot_error is None
        ),
        monitor_stopped=monitor_stopped,
        resource_snapshot_error=resource_snapshot_error,
        monitor_duration_ns=monitor_duration_ns,
        wall_time_limit_ms=limits.max_wall_time_ms,
        memory_limit_bytes=limits.max_peak_memory_bytes,
        exit_code=exit_code,
        termination_cause=termination_cause,
        root_termination_requested=(
            termination_state.root_termination_requested
        ),
        timed_out=termination_cause == "timeout",
        memory_limit_exceeded=memory_limit_exceeded,
        spawn_error=spawn_error,
        launch_error=launch_error,
        supervision_error=supervision_error,
        phase_metrics=phase_metrics,
        run_phase_metrics=_phase_metric_delta(phase_baseline, phase_metrics),
        run_phase_scope="subprocess_call",
        output_captured=capture_output,
        capture_limit_bytes=max_output_bytes if capture_output else None,
        output_encoding=output_encoding,
        output_errors=output_errors,
        io_threads_stopped=(
            input_snapshot.stopped
            and stdout_snapshot.stopped
            and stderr_snapshot.stopped
        ),
        io_cancellation_supported=(
            input_snapshot.cancellable
            and stdout_snapshot.cancellable
            and stderr_snapshot.cancellable
        ),
        stdin_writer_stopped=input_snapshot.stopped,
        stdout_collector_stopped=stdout_snapshot.stopped,
        stderr_collector_stopped=stderr_snapshot.stopped,
        stdin_original_bytes=input_snapshot.original_bytes,
        stdin_written_bytes=input_snapshot.written_bytes,
        stdin_write_complete=input_snapshot.complete,
        stdin_write_error=input_snapshot.error,
        stdout_original_bytes=stdout_snapshot.observed_bytes,
        stdout_retained_bytes=stdout_snapshot.retained_bytes,
        stderr_original_bytes=stderr_snapshot.observed_bytes,
        stderr_retained_bytes=stderr_snapshot.retained_bytes,
        stdout_truncated=stdout_snapshot.truncated,
        stderr_truncated=stderr_snapshot.truncated,
        stdout_capture_complete=stdout_snapshot.complete,
        stderr_capture_complete=stderr_snapshot.complete,
        stdout_capture_error=stdout_snapshot.error,
        stderr_capture_error=stderr_snapshot.error,
        stdout_decode_lossy=stdout_decode_lossy,
        stderr_decode_lossy=stderr_decode_lossy,
        stdout_decode_error=stdout_decode_error,
        stderr_decode_error=stderr_decode_error,
        stdout=stdout,
        stderr=stderr,
    )


class MetricsLedger:
    """Thread-safe bounded ledger of strict JSON performance records.

    Records are stored internally as serialized JSON so callers cannot mutate
    historical entries after append.  ``max_records=None`` keeps an unbounded
    ledger; otherwise the oldest entry is evicted when the limit is reached.
    """

    def __init__(
        self,
        *,
        max_records: int | None = 1_000,
        include_output: bool = False,
        max_output_bytes: int | None = 65_536,
    ) -> None:
        if max_records is not None:
            if isinstance(max_records, bool) or not isinstance(max_records, int):
                raise TypeError("max_records must be an integer or None")
            if max_records <= 0:
                raise ValueError("max_records must be greater than zero")
            if max_records > sys.maxsize:
                raise ValueError("max_records exceeds native ledger capacity")
        if not isinstance(include_output, bool):
            raise TypeError("include_output must be a boolean")
        _validate_output_limit(max_output_bytes, name="max_output_bytes")
        self._records: deque[str] = deque(maxlen=max_records)
        self._include_output = include_output
        self._max_output_bytes = max_output_bytes
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def _serialize(self, profile: ProcessProfile) -> str:
        if not isinstance(profile, ProcessProfile):
            raise TypeError("profile must be a ProcessProfile")
        record = profile.to_record(
            include_output=self._include_output,
            max_output_bytes=self._max_output_bytes,
        )
        return json.dumps(
            record,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    def append(self, profile: ProcessProfile) -> dict[str, object]:
        """Append one profile and return an isolated JSON-safe record."""

        serialized = self._serialize(profile)
        with self._lock:
            self._records.append(serialized)
        return json.loads(serialized)

    def extend(
        self, profiles: Iterable[ProcessProfile]
    ) -> tuple[dict[str, object], ...]:
        """Validate then atomically append one capacity-bounded batch."""

        batch_limit = self._records.maxlen
        serialized_batch: list[str] = []
        for profile in profiles:
            if batch_limit is not None and len(serialized_batch) >= batch_limit:
                raise ValueError("ledger batch exceeds max_records")
            serialized_batch.append(self._serialize(profile))
        serialized = tuple(serialized_batch)
        with self._lock:
            self._records.extend(serialized)
        return tuple(json.loads(record) for record in serialized)

    def snapshot(self) -> tuple[dict[str, object], ...]:
        """Return isolated decoded records in ledger order."""

        with self._lock:
            serialized = tuple(self._records)
        return tuple(json.loads(record) for record in serialized)

    def latest(self) -> dict[str, object] | None:
        """Return the newest isolated record, if any."""

        with self._lock:
            if not self._records:
                return None
            serialized = self._records[-1]
        return json.loads(serialized)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def to_json(self, *, indent: int | None = None) -> str:
        """Serialize the full ledger as one JSON array."""

        with self._lock:
            serialized = tuple(self._records)
        if indent is None:
            return "[" + ",".join(serialized) + "]"
        return json.dumps(
            [json.loads(record) for record in serialized],
            allow_nan=False,
            indent=indent,
            sort_keys=True,
        )

    def to_json_lines(self) -> str:
        """Serialize the ledger as newline-delimited JSON."""

        with self._lock:
            return "\n".join(self._records)


__all__ = [
    "MemorySample",
    "MemorySampler",
    "MetricsLedger",
    "PerformanceProfiler",
    "PerformanceLimits",
    "PhaseMetric",
    "PROFILE_SCHEMA_VERSION",
    "ProcessProfile",
    "ResourceSample",
    "ResourceSampler",
    "STANDARD_PHASES",
    "profile_subprocess",
]
