from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from recipe_library.benchmark import synthetic_recipe
from recipe_library.database import RecipeDatabase
from recipe_library.maintenance_benchmark import (
    DEFAULT_MAINTENANCE_BENCHMARK_CHUNK_SIZE,
    DEFAULT_MAINTENANCE_BENCHMARK_ROWS,
    MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE,
    MAX_MAINTENANCE_BENCHMARK_ROWS,
    MaintenanceBenchmarkConfigurationError,
    benchmark_script_store,
)


def test_benchmark_reports_json_safe_metrics_and_cleans_temporary_data() -> None:
    rows = 9
    metrics = benchmark_script_store(rows=rows, chunk_size=4)

    expected_script_bytes = sum(
        len(synthetic_recipe(index).source_code.encode("utf-8"))
        for index in range(rows)
    )
    assert metrics.rows == rows
    assert metrics.database_bytes > 0
    assert metrics.database_allocated_bytes > 0
    assert metrics.script_bytes == expected_script_bytes
    assert metrics.script_allocated_bytes > 0
    assert metrics.script_file_count == rows
    assert metrics.retained_details == 0
    assert metrics.report_detail_limit == 1_000
    assert 0 < metrics.report_json_bytes < 4_096
    assert metrics.audit_elapsed_seconds >= 0
    assert metrics.scripts_per_second >= 0
    assert metrics.healthy is True
    assert metrics.retained is False
    assert not metrics.root_path.exists()
    json.dumps(metrics.as_dict(), allow_nan=False)


def test_benchmark_retains_only_an_explicit_fresh_root(tmp_path: Path) -> None:
    retained_root = tmp_path / "retained-benchmark"
    metrics = benchmark_script_store(
        rows=7,
        chunk_size=3,
        retained_root=retained_root,
    )

    assert metrics.root_path == retained_root
    assert metrics.retained is True
    assert metrics.healthy is True
    assert metrics.script_file_count == 7
    assert len(tuple((retained_root / "scripts").glob("recipe_*.py"))) == 7
    with RecipeDatabase(retained_root / "recipes.db") as database:
        assert database.count() == 7

    with pytest.raises(
        MaintenanceBenchmarkConfigurationError,
        match="must not already exist",
    ):
        benchmark_script_store(rows=1, retained_root=retained_root)


@pytest.mark.parametrize(
    ("rows", "chunk_size"),
    [
        (0, 1),
        (True, 1),
        (MAX_MAINTENANCE_BENCHMARK_ROWS + 1, 1),
        (1, 0),
        (1, True),
        (1, MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE + 1),
    ],
)
def test_benchmark_rejects_unsafe_sizes(rows: int, chunk_size: int) -> None:
    with pytest.raises(MaintenanceBenchmarkConfigurationError):
        benchmark_script_store(rows=rows, chunk_size=chunk_size)


@pytest.mark.parametrize("invalid_limit", [-1, True, 1.5, "1"])
def test_benchmark_rejects_invalid_report_detail_limits(invalid_limit: object) -> None:
    with pytest.raises(
        MaintenanceBenchmarkConfigurationError,
        match="report_detail_limit must be a non-negative integer or None",
    ):
        benchmark_script_store(
            rows=1,
            report_detail_limit=invalid_limit,  # type: ignore[arg-type]
        )


def test_benchmark_reports_explicit_summary_only_limit() -> None:
    metrics = benchmark_script_store(rows=3, chunk_size=2, report_detail_limit=0)

    assert metrics.report_detail_limit == 0
    assert metrics.retained_details == 0
    assert metrics.report_json_bytes > 0
    serialized = metrics.as_dict()
    assert serialized["report_detail_limit"] == 0
    assert serialized["retained_details"] == 0
    assert serialized["report_json_bytes"] == metrics.report_json_bytes


def test_benchmark_defaults_are_safe_and_full_scale_is_supported() -> None:
    assert 0 < DEFAULT_MAINTENANCE_BENCHMARK_ROWS < MAX_MAINTENANCE_BENCHMARK_ROWS
    assert (
        0
        < DEFAULT_MAINTENANCE_BENCHMARK_CHUNK_SIZE
        <= MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE
    )
    assert MAX_MAINTENANCE_BENCHMARK_ROWS == 170_000


@pytest.mark.skipif(
    os.environ.get("LATTICE_RUN_170K_MAINTENANCE_BENCHMARK") != "1",
    reason="set LATTICE_RUN_170K_MAINTENANCE_BENCHMARK=1 for the full-scale run",
)
def test_full_170k_script_store_benchmark() -> None:
    metrics = benchmark_script_store(
        rows=MAX_MAINTENANCE_BENCHMARK_ROWS,
        chunk_size=MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE,
    )

    assert metrics.rows == 170_000
    assert metrics.healthy is True
    assert metrics.script_bytes > 0
    assert metrics.database_bytes > 0
    assert metrics.database_allocated_bytes > 0
    assert metrics.script_allocated_bytes > 0
    assert metrics.script_file_count == 170_000
