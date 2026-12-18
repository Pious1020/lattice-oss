"""Deterministic scale benchmark for script-store reconciliation."""

from __future__ import annotations

import json
import math
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .benchmark import synthetic_recipe
from .database import RecipeDatabase
from .maintenance import DEFAULT_REPORT_DETAIL_LIMIT, audit_script_store


DEFAULT_MAINTENANCE_BENCHMARK_ROWS = 1_000
DEFAULT_MAINTENANCE_BENCHMARK_CHUNK_SIZE = 500
MAX_MAINTENANCE_BENCHMARK_ROWS = 170_000
MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE = 1_000


class MaintenanceBenchmarkConfigurationError(ValueError):
    """Raised when a benchmark would exceed its bounded operating limits."""


@dataclass(frozen=True, slots=True)
class MaintenanceBenchmarkMetrics:
    """JSON-serializable measurements from one script-store audit."""

    rows: int
    database_bytes: int
    script_bytes: int
    audit_elapsed_seconds: float
    scripts_per_second: float
    healthy: bool
    root_path: Path
    retained: bool
    script_file_count: int = 0
    script_allocated_bytes: int = 0
    database_allocated_bytes: int = 0
    retained_details: int = 0
    report_json_bytes: int = 0
    report_detail_limit: int | None = DEFAULT_REPORT_DETAIL_LIMIT

    def as_dict(self) -> dict[str, object]:
        return {
            "audit_elapsed_seconds": self.audit_elapsed_seconds,
            "database_bytes": self.database_bytes,
            "database_allocated_bytes": self.database_allocated_bytes,
            "healthy": self.healthy,
            "retained": self.retained,
            "retained_details": self.retained_details,
            "root_path": str(self.root_path),
            "rows": self.rows,
            "script_bytes": self.script_bytes,
            "script_allocated_bytes": self.script_allocated_bytes,
            "script_file_count": self.script_file_count,
            "scripts_per_second": self.scripts_per_second,
            "report_detail_limit": self.report_detail_limit,
            "report_json_bytes": self.report_json_bytes,
        }


def _validate_size(
    *,
    rows: int,
    chunk_size: int,
    report_detail_limit: int | None,
) -> None:
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 1:
        raise MaintenanceBenchmarkConfigurationError("rows must be a positive integer")
    if rows > MAX_MAINTENANCE_BENCHMARK_ROWS:
        raise MaintenanceBenchmarkConfigurationError(
            f"rows must not exceed {MAX_MAINTENANCE_BENCHMARK_ROWS}"
        )
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise MaintenanceBenchmarkConfigurationError(
            "chunk_size must be a positive integer"
        )
    if chunk_size > MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE:
        raise MaintenanceBenchmarkConfigurationError(
            f"chunk_size must not exceed {MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE}"
        )
    if report_detail_limit is not None and (
        isinstance(report_detail_limit, bool)
        or not isinstance(report_detail_limit, int)
        or report_detail_limit < 0
    ):
        raise MaintenanceBenchmarkConfigurationError(
            "report_detail_limit must be a non-negative integer or None"
        )


def _run_benchmark(
    root_path: Path,
    *,
    rows: int,
    chunk_size: int,
    retained: bool,
    report_detail_limit: int | None,
) -> MaintenanceBenchmarkMetrics:
    database_path = root_path / "recipes.db"
    scripts_path = root_path / "scripts"
    scripts_path.mkdir()
    script_bytes = 0
    script_allocated_bytes = 0
    script_file_count = 0

    with RecipeDatabase(database_path) as database:
        for start in range(0, rows, chunk_size):
            recipes = tuple(
                synthetic_recipe(index)
                for index in range(start, min(rows, start + chunk_size))
            )
            database.insert_many(recipes)
            for recipe in recipes:
                source_bytes = recipe.source_code.encode("utf-8")
                script_path = scripts_path / f"recipe_{recipe.id}.py"
                script_path.write_bytes(source_bytes)
                metadata = script_path.stat()
                script_bytes += len(source_bytes)
                script_allocated_bytes += int(
                    getattr(metadata, "st_blocks", math.ceil(metadata.st_size / 512))
                ) * 512
                script_file_count += 1

        started = time.perf_counter()
        report = audit_script_store(
            database,
            database_page_size=chunk_size,
            report_detail_limit=report_detail_limit,
        )
        audit_elapsed_seconds = time.perf_counter() - started

    retained_details = sum(
        len(details)
        for details in (
            report.missing,
            report.corrupt,
            report.orphans,
            report.temporary,
            report.prune_candidates,
            report.pruned,
            report.prune_skipped,
        )
    )
    report_json_bytes = len(
        json.dumps(
            report.as_dict(),
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    )

    database_bytes = 0
    database_allocated_bytes = 0
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(f"{database_path}{suffix}")
        try:
            metadata = candidate.stat()
        except FileNotFoundError:
            continue
        database_bytes += metadata.st_size
        database_allocated_bytes += int(
            getattr(metadata, "st_blocks", math.ceil(metadata.st_size / 512))
        ) * 512
    scripts_per_second = (
        rows / audit_elapsed_seconds if audit_elapsed_seconds > 0 else 0.0
    )
    if not math.isfinite(scripts_per_second):
        scripts_per_second = 0.0
    healthy = bool(
        report.healthy
        and report.database_rows == rows
        and report.valid_scripts == rows
    )
    return MaintenanceBenchmarkMetrics(
        rows=rows,
        database_bytes=database_bytes,
        script_bytes=script_bytes,
        audit_elapsed_seconds=audit_elapsed_seconds,
        scripts_per_second=scripts_per_second,
        healthy=healthy,
        root_path=root_path,
        retained=retained,
        script_file_count=script_file_count,
        script_allocated_bytes=script_allocated_bytes,
        database_allocated_bytes=database_allocated_bytes,
        retained_details=retained_details,
        report_json_bytes=report_json_bytes,
        report_detail_limit=report_detail_limit,
    )


def benchmark_script_store(
    *,
    rows: int = DEFAULT_MAINTENANCE_BENCHMARK_ROWS,
    chunk_size: int = DEFAULT_MAINTENANCE_BENCHMARK_CHUNK_SIZE,
    retained_root: str | Path | None = None,
    report_detail_limit: int | None = DEFAULT_REPORT_DETAIL_LIMIT,
) -> MaintenanceBenchmarkMetrics:
    """Build and audit a deterministic script store, cleaning it by default.

    Supplying ``retained_root`` opts into keeping the generated database and
    scripts.  The path must be fresh so unrelated data is never overwritten.
    Report retention and serialized size are captured using the requested
    ``report_detail_limit``.
    """

    _validate_size(
        rows=rows,
        chunk_size=chunk_size,
        report_detail_limit=report_detail_limit,
    )
    if retained_root is None:
        with tempfile.TemporaryDirectory(
            prefix="recipe-library-maintenance-benchmark-"
        ) as temporary_directory:
            return _run_benchmark(
                Path(temporary_directory),
                rows=rows,
                chunk_size=chunk_size,
                retained=False,
                report_detail_limit=report_detail_limit,
            )

    root_path = Path(retained_root)
    try:
        root_path.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise MaintenanceBenchmarkConfigurationError(
            f"retained_root must not already exist: {root_path}"
        ) from exc
    return _run_benchmark(
        root_path,
        rows=rows,
        chunk_size=chunk_size,
        retained=True,
        report_detail_limit=report_detail_limit,
    )


__all__ = [
    "DEFAULT_MAINTENANCE_BENCHMARK_CHUNK_SIZE",
    "DEFAULT_MAINTENANCE_BENCHMARK_ROWS",
    "MAX_MAINTENANCE_BENCHMARK_CHUNK_SIZE",
    "MAX_MAINTENANCE_BENCHMARK_ROWS",
    "MaintenanceBenchmarkConfigurationError",
    "MaintenanceBenchmarkMetrics",
    "benchmark_script_store",
]
