"""Production host adapters for bounded untrusted research documents."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import research_tools
from cad_runner.containment import (
    ContainedProcessResult,
    ContainmentCapabilities,
    ContainmentUnavailable,
    ResourceLimits,
    _run_contained,
    detect_capabilities,
)
from research_tools.document_contracts import (
    DocumentIssue,
    DocumentIssueCode,
    DocumentSourceKind,
    DocumentStage,
)
from research_tools.document_parser import (
    BoundedProcessRequest,
    BoundedProcessResult,
)
from research_tools.document_service import DocumentReservationFailure


ContainedRunner = Callable[..., ContainedProcessResult]


def _document_runtime_paths() -> tuple[Path, ...]:
    package_file = getattr(research_tools, "__file__", None)
    if not isinstance(package_file, str) or not package_file:
        return ()
    package_root = Path(package_file).resolve().parent
    return (package_root,) if package_root.is_dir() else ()


class ContainedPDFProcessRunner:
    """Adapt Lattice's proven no-network process boundary to PDF parsing."""

    def __init__(
        self,
        *,
        capabilities: ContainmentCapabilities | None = None,
        runner: ContainedRunner = _run_contained,
        monotonic: Callable[[], float] = time.monotonic,
        runtime_readable_paths: tuple[Path, ...] | None = None,
    ) -> None:
        if not callable(runner) or not callable(monotonic):
            raise TypeError("contained runner and monotonic clock must be callable")
        self._capabilities = capabilities or detect_capabilities()
        self._runner = runner
        self._monotonic = monotonic
        supplied_runtime = (
            _document_runtime_paths()
            if runtime_readable_paths is None
            else runtime_readable_paths
        )
        self._runtime_readable_paths = tuple(
            Path(path).resolve(strict=True) for path in supplied_runtime
        )
        if any(not path.is_dir() for path in self._runtime_readable_paths):
            raise ValueError("PDF parser runtime paths must be existing directories")

    @property
    def operational(self) -> bool:
        capability = self._capabilities
        return bool(
            capability.strong_untrusted_document
            and capability.resource_limits
            and capability.network_enforced
            and capability.filesystem_write_enforced
            and self._runtime_readable_paths
        )

    @property
    def backend(self) -> str:
        return f"cad-runner:{self._capabilities.backend}"

    def run(
        self,
        request: BoundedProcessRequest,
        *,
        cancel,
        deadline: float | None,
    ) -> BoundedProcessResult:
        if not isinstance(request, BoundedProcessRequest):
            raise TypeError("request must be a BoundedProcessRequest")
        if request.network_allowed or request.writable_paths:
            raise ValueError("PDF parser containment must deny network and writes")
        if not request.kill_process_tree or request.process_count != 1:
            raise ValueError("PDF parser must use a single bounded process tree")
        if not self.operational:
            raise ContainmentUnavailable(
                "strong untrusted PDF parser containment is unavailable"
            )
        if cancel is not None and cancel.is_cancelled():
            return BoundedProcessResult(
                returncode=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                backend=self.backend,
                canceled=True,
            )

        started = self._monotonic()
        if deadline is not None:
            if (
                isinstance(deadline, bool)
                or not isinstance(deadline, (int, float))
                or not math.isfinite(deadline)
            ):
                raise ValueError("deadline must be a finite monotonic timestamp")
        if deadline is not None and float(deadline) <= started:
            return BoundedProcessResult(
                returncode=-1,
                stdout="",
                stderr="",
                duration_ms=0,
                backend=self.backend,
                timed_out=True,
            )

        limits = ResourceLimits(
            cpu_seconds=request.cpu_seconds,
            address_space_bytes=request.memory_bytes,
            file_size_bytes=request.output_bytes,
            open_files=request.open_files,
            process_count=request.process_count,
            output_bytes=request.output_bytes,
        )
        result = self._runner(
            request.argv,
            timeout_s=float(request.timeout_seconds),
            writable_paths=(),
            readable_paths=request.readable_paths,
            runtime_readable_paths=self._runtime_readable_paths,
            trust_mode="untrusted_document",
            limits=limits,
            env=dict(request.environment),
            capabilities=self._capabilities,
            cancel_probe=cancel.is_cancelled if cancel is not None else None,
            deadline=float(deadline) if deadline is not None else None,
            monotonic=self._monotonic,
        )
        duration_ms = max(0, round((self._monotonic() - started) * 1_000))
        canceled = result.canceled or (
            cancel is not None and cancel.is_cancelled()
        )
        return BoundedProcessResult(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            duration_ms=duration_ms,
            backend=f"cad-runner:{result.backend}",
            timed_out=result.timed_out,
            canceled=canceled,
            output_truncated=result.output_truncated,
            resource_limit="output" if result.output_truncated else None,
        )


@dataclass(slots=True)
class _DocumentReservation:
    governor: "BoundedDocumentGovernor"
    operation_id: str
    entered: bool = False

    def __enter__(self) -> None:
        if self.entered:
            raise RuntimeError("document reservation is not reentrant")
        self.entered = True

    def __exit__(self, _exc_type, _exc, _traceback) -> None:
        if self.entered:
            self.entered = False
            self.governor._release(self.operation_id)


class BoundedDocumentGovernor:
    """Hold a finite parser/fetch slot for one complete document operation."""

    def __init__(
        self,
        *,
        max_active: int = 3,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            isinstance(max_active, bool)
            or not isinstance(max_active, int)
            or not 1 <= max_active <= 5
        ):
            raise ValueError("document max_active must be within 1..5")
        if not callable(monotonic):
            raise TypeError("monotonic clock must be callable")
        self._capacity = threading.BoundedSemaphore(max_active)
        self._active: set[str] = set()
        self._lock = threading.Lock()
        self._monotonic = monotonic
        self.max_active = max_active

    @property
    def operational(self) -> bool:
        return True

    @property
    def backend(self) -> str:
        return "bounded-in-process-admission/v1"

    def reserve(
        self,
        operation_id: str,
        *,
        source_kind: DocumentSourceKind,
        deadline: float,
    ) -> _DocumentReservation:
        if not isinstance(source_kind, DocumentSourceKind):
            raise TypeError("source_kind must be DocumentSourceKind")
        if (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline)
            or deadline <= self._monotonic()
        ):
            raise DocumentReservationFailure(
                DocumentIssue(
                    DocumentIssueCode.DEADLINE_EXCEEDED,
                    DocumentStage.ADMISSION,
                    "Document admission deadline has elapsed.",
                    True,
                )
            )
        with self._lock:
            if operation_id in self._active:
                raise DocumentReservationFailure(
                    DocumentIssue(
                        DocumentIssueCode.RESOURCE_LIMIT,
                        DocumentStage.ADMISSION,
                        "Document operation identity is already active.",
                    )
                )
            if not self._capacity.acquire(blocking=False):
                raise DocumentReservationFailure(
                    DocumentIssue(
                        DocumentIssueCode.RESOURCE_LIMIT,
                        DocumentStage.ADMISSION,
                        "Document operation capacity is exhausted.",
                        True,
                    )
                )
            self._active.add(operation_id)
        return _DocumentReservation(self, operation_id)

    def _release(self, operation_id: str) -> None:
        with self._lock:
            if operation_id not in self._active:
                raise RuntimeError("document reservation ownership was lost")
            self._active.remove(operation_id)
            self._capacity.release()


__all__ = ["BoundedDocumentGovernor", "ContainedPDFProcessRunner"]
