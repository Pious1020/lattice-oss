"""Narrow execution protocol for real solver adapters."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence


@dataclass(frozen=True)
class ExecutionResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    backend: str
    output_truncated: bool = False


class ContainedExecutor(Protocol):
    """Execute fixed host-owned argv under OS containment and process-group kill."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout_s: float,
        max_output_bytes: int,
    ) -> ExecutionResult: ...


class ContainedExecutionUnavailable(RuntimeError):
    """The host cannot prove the solver's required no-network/write boundary."""


class CadRunnerContainedExecutor:
    """Adapter over cad-runner's process-group containment implementation."""

    def __init__(
        self,
        *,
        capability_detector: Callable[[], Any] | None = None,
        runner: Callable[..., Any] | None = None,
    ) -> None:
        if capability_detector is None:
            from cad_runner.containment import detect_capabilities

            capability_detector = detect_capabilities
        if runner is None:
            from cad_runner.containment import _run_contained

            runner = _run_contained
        self._capability_detector = capability_detector
        self._runner = runner

    def capability(self) -> dict[str, object]:
        return self._capability_mapping(self._capability_detector())

    @staticmethod
    def _capability_mapping(capabilities: Any) -> dict[str, object]:
        available = bool(
            getattr(capabilities, "resource_limits", False)
            and getattr(capabilities, "network_enforced", False)
            and getattr(capabilities, "filesystem_write_enforced", False)
        )
        return {
            "available": available,
            "backend": str(getattr(capabilities, "backend", "unknown")),
            "network_enforced": bool(getattr(capabilities, "network_enforced", False)),
            "filesystem_write_enforced": bool(
                getattr(capabilities, "filesystem_write_enforced", False)
            ),
            "resource_limits": bool(getattr(capabilities, "resource_limits", False)),
        }

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout_s: float,
        max_output_bytes: int,
    ) -> ExecutionResult:
        capabilities = self._capability_detector()
        capability = self._capability_mapping(capabilities)
        if not capability["available"]:
            raise ContainedExecutionUnavailable(
                "solver containment requires resource, no-network, and write enforcement"
            )
        command = tuple(argv)
        if (
            not command
            or not all(isinstance(item, str) and item and "\x00" not in item for item in command)
            or not Path(command[0]).is_absolute()
        ):
            raise ValueError("contained solver command must be a fixed absolute argv")
        workspace = Path(cwd)
        if not workspace.is_absolute() or workspace.is_symlink() or not workspace.is_dir():
            raise ValueError("contained solver workspace must be a real absolute directory")
        if (
            not isinstance(timeout_s, (int, float))
            or isinstance(timeout_s, bool)
            or not 0 < timeout_s <= 300
        ):
            raise ValueError("contained solver timeout is invalid")
        if (
            isinstance(max_output_bytes, bool)
            or not isinstance(max_output_bytes, int)
            or not 1 <= max_output_bytes <= 8 * 1024 * 1024
        ):
            raise ValueError("contained solver output bound is invalid")
        executable_parent = Path(command[0]).resolve(strict=True).parent
        from cad_runner.containment import ResourceLimits

        limits = ResourceLimits(
            cpu_seconds=max(1, math.ceil(timeout_s)),
            address_space_bytes=4 * 1024 * 1024 * 1024,
            file_size_bytes=512 * 1024 * 1024,
            open_files=128,
            process_count=64,
            output_bytes=max_output_bytes,
        )
        result = self._runner(
            command,
            timeout_s=max(1, math.ceil(timeout_s)),
            writable_paths=(workspace,),
            readable_paths=(executable_parent,),
            trust_mode="trusted_codegen",
            limits=limits,
            capabilities=capabilities,
        )
        return ExecutionResult(
            returncode=int(result.returncode),
            stdout=str(result.stdout),
            stderr=str(result.stderr),
            timed_out=bool(result.timed_out),
            backend=str(result.backend),
            output_truncated=bool(getattr(result, "output_truncated", False)),
        )
