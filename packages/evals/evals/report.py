"""Leaderboard reporting for evals v2 (T18).

Reads KpiRecord.to_dict() JSON files from a results dir (see evals/kpi.py
save_result) and aggregates them into a leaderboard: per-benchmark rows plus
overall aggregate stats. Also renders a markdown report and can write the
leaderboard to a JSON file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_results(results_dir: Path) -> list[dict]:
    """Load every *.json result file in *results_dir* as a dict.

    Returns records sorted by benchmark id for deterministic ordering.
    Missing directory yields an empty list.
    """
    results_dir = Path(results_dir)
    if not results_dir.is_dir():
        return []
    records = [json.loads(p.read_text()) for p in sorted(results_dir.glob("*.json"))]
    records.sort(key=_result_id)
    return records


def leaderboard(records: list[dict]) -> dict[str, Any]:
    """Aggregate records without mixing baseline, mutation, and break modes.

    The top-level ``aggregate`` remains the compatibility view for normal
    (baseline) records.  Mode-specific aggregates are available under
    ``by_mode``.  Empty denominators are represented by ``None``.
    """
    by_benchmark: dict[str, dict] = {}
    for r in sorted(records, key=_result_id):
        result_id = _result_id(r)
        if result_id in by_benchmark:
            raise ValueError(f"duplicate eval result id {result_id!r}")
        by_benchmark[result_id] = {
            "benchmark": r.get("benchmark", r.get("case_id", "")),
            "mode": r.get("mode", "normal"),
            "passed": _record_passed(r),
            "state": r.get("state", ""),
            "attempts": r.get("attempts", 0),
            "repairs": r.get("repairs", 0),
            "wall_s": r.get("wall_s", 0.0),
        }

    records_by_mode: dict[str, list[dict]] = {
        "baseline": [],
        "mutation": [],
        "break": [],
    }
    for record in records:
        records_by_mode.setdefault(_mode_bucket(record), []).append(record)
    by_mode = {
        mode: {
            "by_benchmark": {
                result_id: by_benchmark[result_id]
                for result_id in sorted(
                    _result_id(record) for record in mode_records
                )
            },
            "aggregate": _aggregate(mode_records),
        }
        for mode, mode_records in records_by_mode.items()
    }

    return {
        "by_benchmark": by_benchmark,
        "aggregate": by_mode["baseline"]["aggregate"],
        "by_mode": by_mode,
    }


def _result_id(record: dict) -> str:
    explicit = record.get("result_id")
    if isinstance(explicit, str) and explicit:
        return explicit
    benchmark = str(record.get("benchmark", record.get("case_id", "")))
    mode = record.get("mode", "normal")
    return benchmark if mode == "normal" else f"{benchmark}[{mode}]"


def _record_passed(record: dict) -> bool:
    outcome = record.get("outcome")
    if outcome is not None:
        return outcome == "pass"
    return bool(record.get("passed", False))


def _mode_bucket(record: dict) -> str:
    mode = str(record.get("mode", "normal"))
    return "baseline" if mode in {"normal", "baseline"} else mode


def _aggregate(records: list[dict]) -> dict[str, Any]:
    denominator = len(records)
    passed = sum(1 for record in records if _record_passed(record))
    return {
        "denominator": denominator,
        "passed": passed,
        "pass_rate": passed / denominator if denominator else None,
        "mean_attempts": (
            sum(record.get("attempts", 0) for record in records) / denominator
            if denominator
            else None
        ),
        "mean_wall_s": (
            sum(record.get("wall_s", 0.0) for record in records) / denominator
            if denominator
            else None
        ),
        "total_repairs": sum(record.get("repairs", 0) for record in records),
    }


def report_markdown(records: list[dict]) -> str:
    """Render *records* as a markdown table + aggregate summary section."""
    lb = leaderboard(records)
    lines = [
        "# Evals Leaderboard",
        "",
        "| benchmark | passed | state | attempts | repairs | wall_s |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for benchmark, row in lb["by_benchmark"].items():
        lines.append(
            f"| {benchmark} | {'Y' if row['passed'] else 'N'} | {row['state']} | "
            f"{row['attempts']} | {row['repairs']} | {row['wall_s']:.2f} |"
        )

    agg = lb["aggregate"]
    pass_rate = agg["pass_rate"]
    mean_attempts = agg["mean_attempts"]
    mean_wall_s = agg["mean_wall_s"]
    lines += [
        "",
        "## Baseline aggregate",
        "",
        f"- denominator: {agg['denominator']}",
        f"- pass_rate: {pass_rate:.2%}" if pass_rate is not None else "- pass_rate: n/a",
        (
            f"- mean_attempts: {mean_attempts:.2f}"
            if mean_attempts is not None
            else "- mean_attempts: n/a"
        ),
        f"- mean_wall_s: {mean_wall_s:.2f}" if mean_wall_s is not None else "- mean_wall_s: n/a",
        f"- total_repairs: {agg['total_repairs']}",
    ]
    return "\n".join(lines) + "\n"


def write_leaderboard(results_dir: Path, out_path: Path) -> Path:
    """Load results from *results_dir*, build the leaderboard, write JSON to *out_path*."""
    records = load_results(results_dir)
    lb = leaderboard(records)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(lb, indent=2) + "\n")
    return out_path
