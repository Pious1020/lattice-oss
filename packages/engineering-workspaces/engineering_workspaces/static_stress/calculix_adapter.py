"""Real CalculiX execution adapter behind a contained executor."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
import re

from .artifacts import ContainedExecutor, EngineeringBoundaryError, MAX_PROCESS_OUTPUT_BYTES
from .calculix_parser import CalculixResults, parse_calculix_outputs
from .capabilities import StaticStressCapability
from .contracts import StaticStressRequest
from .deck import DeckBuild, build_calculix_deck
from .mesh import TetraMesh


class SolverError(EngineeringBoundaryError):
    """CalculiX was unavailable, failed, or returned inadmissible evidence."""


@dataclass(frozen=True)
class SolverRun:
    results: CalculixResults
    deck: DeckBuild
    deck_path: Path
    frd_path: Path
    dat_path: Path
    sta_path: Path
    backend_version: str


class CalculixAdapter:
    def __init__(self, capability: StaticStressCapability, executor: ContainedExecutor) -> None:
        if not capability.available or capability.calculix_binary is None:
            raise SolverError(capability.reason or "CalculiX capability is unavailable")
        self.binary = capability.calculix_binary
        self.executor = executor

    def solve(
        self,
        mesh: TetraMesh,
        request: StaticStressRequest,
        workspace: Path,
        *,
        checkpoint: Callable[[], None],
    ) -> SolverRun:
        checkpoint()
        deck = build_calculix_deck(mesh, request)
        deck_path = workspace / "analysis.inp"
        deck_path.write_text(deck.text, encoding="ascii")
        checkpoint()
        result = self.executor.run(
            (str(self.binary), "analysis"),
            cwd=workspace,
            timeout_s=180.0,
            max_output_bytes=MAX_PROCESS_OUTPUT_BYTES,
        )
        checkpoint()
        if len(result.stdout.encode()) + len(result.stderr.encode()) > MAX_PROCESS_OUTPUT_BYTES:
            raise SolverError("CalculiX process output exceeded its byte bound")
        if result.returncode != 0 or result.timed_out or result.output_truncated:
            raise SolverError("CalculiX exited without a successful solution")
        process_text = result.stdout + result.stderr
        version_match = re.search(r"CalculiX\s+Version\s+([^\s,]+)", process_text, re.IGNORECASE)
        if version_match is None:
            raise SolverError("CalculiX output did not identify its backend version")
        frd_path = workspace / "analysis.frd"
        dat_path = workspace / "analysis.dat"
        sta_path = workspace / "analysis.sta"
        parsed = parse_calculix_outputs(frd_path, dat_path, sta_path)
        parsed = replace(
            parsed,
            reaction_force_n=tuple(
                parsed.reaction_force_n[index] - deck.support_applied_force_n[index]
                for index in range(3)
            ),
        )
        return SolverRun(
            results=parsed,
            deck=deck,
            deck_path=deck_path,
            frd_path=frd_path,
            dat_path=dat_path,
            sta_path=sta_path,
            backend_version=version_match.group(1),
        )
