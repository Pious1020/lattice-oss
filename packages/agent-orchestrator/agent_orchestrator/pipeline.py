"""Design-run orchestrator.

v0 tonight: DeterministicPipeline — the scripted stage sequence proven in
examples/camera_mount/run.py, generalized. AI stages (requirements extraction,
CAD generation, repair prompts) attach at the marked seams once MB-01 clears;
the stage machine, caps, and ledger do not change.

Stages: intake -> requirements -> layout -> part_gen -> validate -> repair* ->
export -> report   (lattice_ops/ARCHITECTURE.md)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from design_state import DesignRun, RunCaps, StageRecord
from model_router.router import Ledger, Router


@dataclass
class RunContext:
    run: DesignRun
    router: Router
    data: dict[str, Any] = field(default_factory=dict)  # inter-stage scratch


Stage = Callable[[RunContext], None]


@dataclass(frozen=True)
class EnclosureFootprint:
    """Outer footprint and PCB offset for a rectangular enclosure, in mm."""

    outer_x_mm: float
    outer_y_mm: float
    pcb_offset_x_mm: float
    pcb_offset_y_mm: float


def rectangular_enclosure_footprint(
    pcb_x_mm: float,
    pcb_y_mm: float,
    *,
    left_clearance_mm: float,
    right_clearance_mm: float,
    front_clearance_mm: float,
    back_clearance_mm: float,
    wall_mm: float,
) -> EnclosureFootprint:
    """Solve enclosure extents from PCB size, asymmetric clearances, and walls."""
    values = (pcb_x_mm, pcb_y_mm, left_clearance_mm, right_clearance_mm,
              front_clearance_mm, back_clearance_mm, wall_mm)
    if pcb_x_mm <= 0 or pcb_y_mm <= 0 or any(value < 0 for value in values[2:]) or wall_mm <= 0:
        raise ValueError("PCB dimensions and wall must be positive; clearances cannot be negative")
    return EnclosureFootprint(
        outer_x_mm=pcb_x_mm + left_clearance_mm + right_clearance_mm + 2 * wall_mm,
        outer_y_mm=pcb_y_mm + front_clearance_mm + back_clearance_mm + 2 * wall_mm,
        pcb_offset_x_mm=(right_clearance_mm - left_clearance_mm) / 2,
        pcb_offset_y_mm=(back_clearance_mm - front_clearance_mm) / 2,
    )


@dataclass
class Orchestrator:
    stages: list[tuple[str, Stage]]
    caps: RunCaps = field(default_factory=RunCaps)

    def execute(self, run_id: str, project_id: str, trigger: dict[str, str]) -> RunContext:
        run = DesignRun(id=run_id, project=project_id, trigger=trigger, caps=self.caps)
        ctx = RunContext(run=run, router=Router(ledger=Ledger(cap_usd=self.caps.max_cost_usd)))
        for name, stage in self.stages:
            try:
                stage(ctx)
                run.stages.append(StageRecord(stage=name, status="ok",
                                              cost_usd=ctx.router.ledger.spent_usd))
            except Exception as e:
                run.stages.append(StageRecord(stage=name, status="failed", notes=str(e)[:500]))
                run.result = "failed"
                return ctx
        run.result = "success"
        run.totals = {"cost_usd": round(ctx.router.ledger.spent_usd, 4),
                      "model_calls": len(ctx.router.ledger.calls)}
        return ctx
