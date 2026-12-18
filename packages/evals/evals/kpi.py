"""KPI data model for authoritative release evaluations.

Each result records the exact request and immutable run closure.  The runner
does not create a baseline while evaluating it: without a separately reviewed,
committed baseline, such a comparison cannot detect a regression.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EVALS_PKG = Path(__file__).resolve().parents[1]
RESULTS_DIR = EVALS_PKG / "results"


# ---------------------------------------------------------------------------
# KPI record
# ---------------------------------------------------------------------------


@dataclass
class KpiRecord:
    benchmark: str
    passed: bool
    state: str  # RunState value as string
    checks: dict[str, Any]  # summarize() output from validator
    attempts: int  # count of att-*.json in the run state dir
    repairs: int  # count of rep-*.json in the run state dir
    wall_s: float
    mode: str = "normal"
    execution: dict[str, Any] | None = None
    requirement_trace: dict[str, Any] | None = None
    diagnostics: dict[str, Any] | None = None

    @property
    def result_id(self) -> str:
        return self.benchmark if self.mode == "normal" else f"{self.benchmark}[{self.mode}]"

    def to_dict(self) -> dict:
        d = {
            "result_id": self.result_id,
            "benchmark": self.benchmark,
            "mode": self.mode,
            "passed": self.passed,
            "state": self.state,
            "checks": self.checks,
            "attempts": self.attempts,
            "repairs": self.repairs,
            "wall_s": round(self.wall_s, 3),
        }
        if self.execution is not None:
            d["execution"] = self.execution
        if self.requirement_trace is not None:
            d["requirement_trace"] = self.requirement_trace
        if self.diagnostics is not None:
            d["diagnostics"] = self.diagnostics
        return d


def format_failure_diagnostics(kpi: KpiRecord) -> str:
    """Render actionable CAD and validation evidence for one failed KPI."""

    lines = [
        f"benchmark {kpi.result_id} finished {kpi.state} with checks {kpi.checks}",
    ]
    diagnostics = kpi.diagnostics
    if not isinstance(diagnostics, dict):
        lines.append("failure diagnostics were not captured")
        return "\n".join(lines)

    lines.append(f"run directory: {diagnostics.get('run_dir') or 'unknown'}")
    retained = diagnostics.get("retained_run_dir")
    if retained:
        lines.append(f"retained failure directory: {retained}")
    lines.append("CAD execution attempts:")
    cad_executions = diagnostics.get("cad_executions")
    if isinstance(cad_executions, list) and cad_executions:
        for execution in cad_executions:
            if not isinstance(execution, dict):
                continue
            lines.append(
                "  "
                f"part={execution.get('part', 'unknown')} "
                f"status={execution.get('status', 'unknown')} "
                f"error_type={execution.get('error_type') or 'none'} "
                f"error={execution.get('error') or 'none'} "
                f"wall_s={execution.get('wall_s', 'unknown')} "
                f"attempt_dir={execution.get('attempt_dir') or 'unknown'}"
            )
    else:
        lines.append("  none captured")

    lines.append("Failed validation results:")
    failed_results = diagnostics.get("failed_validation_results")
    if isinstance(failed_results, list) and failed_results:
        for result in failed_results:
            if not isinstance(result, dict):
                continue
            parts = result.get("parts")
            part_text = (
                ",".join(str(part) for part in parts)
                if isinstance(parts, list) and parts
                else "unknown"
            )
            lines.append(
                "  "
                f"id={result.get('id', 'unknown')} "
                f"part={part_text} "
                f"check={result.get('check', 'unknown')} "
                f"status={result.get('status', 'unknown')} "
                f"severity={result.get('severity', 'unknown')} "
                f"target={json.dumps(result.get('target', {}), sort_keys=True)} "
                f"measured={json.dumps(result.get('measured', {}), sort_keys=True)} "
                f"message={result.get('message') or 'none'}"
            )
    else:
        lines.append("  none captured")
    return "\n".join(lines)


def compute_requirement_trace_kpi(run_dir: Path) -> dict[str, Any]:
    """Calculate the requirement tracing/coverage KPI for a given run directory.

    Reads active Requirement entities and chk-requirement-coverage validation results.
    Returns a dict summarizing:
      - total_active_requirements: int
      - covered_requirements: int
      - coverage_rate: float | None (``None`` when the denominator is zero)
    """
    state_entities = run_dir / "state" / "entities"
    if not state_entities.is_dir():
        return {
            "total_active_requirements": 0,
            "covered_requirements": 0,
            "coverage_rate": None,
        }

    requirements = []
    validation_results = []

    for p in state_entities.iterdir():
        if not p.name.endswith(".json"):
            continue
        try:
            data = json.loads(p.read_text())
            ent_type = data.get("type")
            if ent_type == "requirement":
                requirements.append(data)
            elif ent_type == "validation_result" or data.get("check") is not None:
                validation_results.append(data)
        except Exception:
            continue

    active_reqs = [r for r in requirements if r.get("status") == "active" and r.get("verified_by")]
    if not active_reqs:
        return {
            "total_active_requirements": 0,
            "covered_requirements": 0,
            "coverage_rate": None,
        }

    covered_count = 0
    for req in active_reqs:
        req_id = req.get("id")
        is_covered = False
        for vr in validation_results:
            if vr.get("check") == "chk-requirement-coverage":
                target = vr.get("target") or {}
                if target.get("requirement") == req_id and vr.get("status") == "pass":
                    is_covered = True
                    break
        if is_covered:
            covered_count += 1

    return {
        "total_active_requirements": len(active_reqs),
        "covered_requirements": covered_count,
        "coverage_rate": round(covered_count / len(active_reqs), 3),
    }


# ---------------------------------------------------------------------------
# Counting helpers (att-*.json / rep-*.json in state/entities/)
# ---------------------------------------------------------------------------


def count_state_files(run_dir: Path, prefix: str) -> int:
    """Count files matching state/entities/<prefix>-*.json in *run_dir*."""
    state_entities = run_dir / "state" / "entities"
    if not state_entities.is_dir():
        return 0
    return sum(1 for p in state_entities.iterdir() if p.name.startswith(f"{prefix}-") and p.suffix == ".json")


def count_attempts(run_dir: Path) -> int:
    return count_state_files(run_dir, "att")


def count_repairs(run_dir: Path) -> int:
    return count_state_files(run_dir, "rep")


# ---------------------------------------------------------------------------
# Persist / load result
# ---------------------------------------------------------------------------


def save_result(kpi: KpiRecord) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = "" if kpi.mode == "normal" else f"--{kpi.mode}"
    path = RESULTS_DIR / f"{kpi.benchmark}{suffix}.json"
    path.write_text(json.dumps(kpi.to_dict(), indent=2) + "\n")
    return path
