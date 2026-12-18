"""Tests for evals leaderboard reporting (T18 / U42).

Covers: load_results from synthetic result files, leaderboard aggregate
correctness, markdown table contents, and write_leaderboard JSON round-trip.
"""

from __future__ import annotations

import json

import pytest

from evals.report import leaderboard, load_results, report_markdown, write_leaderboard

SYNTHETIC_RECORDS = [
    {
        "benchmark": "bkt-01-bracket",
        "passed": True,
        "state": "DONE",
        "checks": {},
        "attempts": 1,
        "repairs": 0,
        "wall_s": 2.5,
    },
    {
        "benchmark": "cam-01-picam-rail",
        "passed": True,
        "state": "DONE",
        "checks": {},
        "attempts": 2,
        "repairs": 1,
        "wall_s": 5.0,
    },
    {
        "benchmark": "adp-01-nema17-cam",
        "passed": False,
        "state": "FAILED",
        "checks": {},
        "attempts": 3,
        "repairs": 2,
        "wall_s": 7.5,
    },
]


def _write_synthetic_results(results_dir):
    results_dir.mkdir(parents=True, exist_ok=True)
    for rec in SYNTHETIC_RECORDS:
        (results_dir / f"{rec['benchmark']}.json").write_text(json.dumps(rec))
    return results_dir


# ---------------------------------------------------------------------------
# load_results
# ---------------------------------------------------------------------------


def test_load_results_reads_all_and_sorts(tmp_path):
    results_dir = _write_synthetic_results(tmp_path / "results")
    records = load_results(results_dir)
    assert len(records) == 3
    ids = [r["benchmark"] for r in records]
    assert ids == sorted(ids)


def test_load_results_missing_dir_returns_empty(tmp_path):
    assert load_results(tmp_path / "does-not-exist") == []


# ---------------------------------------------------------------------------
# leaderboard
# ---------------------------------------------------------------------------


def test_leaderboard_by_benchmark_shape():
    lb = leaderboard(SYNTHETIC_RECORDS)
    assert set(lb["by_benchmark"]) == {r["benchmark"] for r in SYNTHETIC_RECORDS}
    row = lb["by_benchmark"]["cam-01-picam-rail"]
    assert row["passed"] is True
    assert row["attempts"] == 2
    assert row["repairs"] == 1
    assert row["wall_s"] == 5.0


def test_leaderboard_aggregate_rates():
    lb = leaderboard(SYNTHETIC_RECORDS)
    agg = lb["aggregate"]
    # 2 of 3 passed
    assert agg["pass_rate"] == 2 / 3
    assert agg["mean_attempts"] == (1 + 2 + 3) / 3
    assert agg["mean_wall_s"] == (2.5 + 5.0 + 7.5) / 3
    assert agg["total_repairs"] == 0 + 1 + 2


def test_leaderboard_empty_records():
    lb = leaderboard([])
    assert lb["by_benchmark"] == {}
    agg = lb["aggregate"]
    assert agg["denominator"] == 0
    assert agg["pass_rate"] is None
    assert agg["mean_attempts"] is None
    assert agg["mean_wall_s"] is None
    assert agg["total_repairs"] == 0


def test_leaderboard_deterministic_ordering():
    lb1 = leaderboard(SYNTHETIC_RECORDS)
    lb2 = leaderboard(list(reversed(SYNTHETIC_RECORDS)))
    assert list(lb1["by_benchmark"]) == list(lb2["by_benchmark"])


def test_break_result_does_not_overwrite_normal_result():
    normal = dict(SYNTHETIC_RECORDS[1], mode="normal")
    broken = dict(SYNTHETIC_RECORDS[1], mode="break", attempts=3, repairs=1)
    lb = leaderboard([normal, broken])
    assert set(lb["by_benchmark"]) == {
        "cam-01-picam-rail",
        "cam-01-picam-rail[break]",
    }
    assert lb["by_benchmark"]["cam-01-picam-rail[break]"]["repairs"] == 1
    assert lb["aggregate"]["denominator"] == 1
    assert lb["aggregate"]["mean_attempts"] == 2
    assert lb["aggregate"]["total_repairs"] == 1
    assert lb["by_mode"]["break"]["aggregate"]["denominator"] == 1
    assert lb["by_mode"]["break"]["aggregate"]["mean_attempts"] == 3
    assert lb["by_mode"]["break"]["aggregate"]["total_repairs"] == 1


def test_duplicate_result_ids_are_rejected():
    duplicate = dict(SYNTHETIC_RECORDS[0])
    with pytest.raises(ValueError, match="duplicate eval result id"):
        leaderboard([duplicate, duplicate])


# ---------------------------------------------------------------------------
# report_markdown
# ---------------------------------------------------------------------------


def test_report_markdown_contains_rows_and_aggregate():
    md = report_markdown(SYNTHETIC_RECORDS)
    assert "| benchmark | passed | state | attempts | repairs | wall_s |" in md
    for rec in SYNTHETIC_RECORDS:
        assert rec["benchmark"] in md
    assert "## Baseline aggregate" in md
    assert "pass_rate" in md
    assert "total_repairs: 3" in md


# ---------------------------------------------------------------------------
# write_leaderboard
# ---------------------------------------------------------------------------


def test_write_leaderboard_round_trip(tmp_path):
    results_dir = _write_synthetic_results(tmp_path / "results")
    out_path = tmp_path / "out" / "leaderboard.json"
    written = write_leaderboard(results_dir, out_path)
    assert written == out_path
    assert out_path.exists()
    data = json.loads(out_path.read_text())
    assert data == leaderboard(SYNTHETIC_RECORDS)
