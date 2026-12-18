"""Deterministic local benchmark for the Text-to-CadQuery recipe database.

The benchmark deliberately exercises the public :class:`RecipeDatabase` API
instead of issuing benchmark-only SQL.  Its default database is temporary, so
an ordinary run does not leave generated artifacts in the source tree.  Pass an
explicit ``database_path`` when a database should be retained for inspection.
"""

from __future__ import annotations

import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator

from .database import IngestedRecipe, RecipeDatabase, compute_recipe_id


DEFAULT_ROWS = 1_000
DEFAULT_CHUNK_SIZE = 500
MAX_CHUNK_SIZE = 1_000
FULL_DATASET_ROWS = 170_000
SYNTHETIC_PROVENANCE = "synthetic_text_to_cadquery_benchmark"
SYNTHETIC_ATTESTATION_ID = "benchmark/text-to-cadquery/trusted-codegen/v1"
SYNTHETIC_ATTESTATION_CONTRACT_VERSION = 1
_SQLITE_FOOTPRINT_SUFFIXES = ("", "-wal", "-shm", "-journal")


@dataclass(frozen=True, slots=True)
class InsertBenchmarkMetrics:
    """Measurements and outcomes for one complete insertion pass."""

    elapsed_seconds: float
    rows_per_second: float
    batches: int
    attempted: int
    inserted: int
    existing: int
    generation_seconds: float = 0.0
    database_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class QueryBenchmarkMetrics:
    """Measurements for reading the complete synthetic dataset in pages."""

    elapsed_seconds: float
    rows_per_second: float
    batches: int
    rows_read: int
    generation_seconds: float = 0.0
    database_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class LookupBenchmarkMetrics:
    """Measurements for chunked identity lookup during an ingestion resume."""

    elapsed_seconds: float
    rows_per_second: float
    batches: int
    requested: int
    found: int
    missing: int
    generation_seconds: float = 0.0
    database_seconds: float = 0.0
    # Appended defaults preserve positional construction compatibility.
    attestations_current: int = 0
    attestations_stale: int = 0
    attestations_missing: int = 0


@dataclass(frozen=True, slots=True)
class BenchmarkMetrics:
    """Structured result for a fresh insert, query, and resume benchmark."""

    rows: int
    chunk_size: int
    database_path: str
    database_retained: bool
    database_size_bytes: int
    final_row_count: int
    fresh_insert: InsertBenchmarkMetrics
    query: QueryBenchmarkMetrics
    resume: InsertBenchmarkMetrics
    # Appended with a default to preserve positional construction compatibility.
    resume_lookup: LookupBenchmarkMetrics | None = None
    attestation_id: str = SYNTHETIC_ATTESTATION_ID
    final_attested_count: int = 0
    attestation_contract_version: int = SYNTHETIC_ATTESTATION_CONTRACT_VERSION

    def as_dict(self) -> dict[str, object]:
        """Return JSON-serializable nested metrics."""

        return asdict(self)


def synthetic_recipe(index: int) -> IngestedRecipe:
    """Build one deterministic, syntactically valid CadQuery dataset row."""

    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ValueError("index must be a non-negative integer")

    width = 10.0 + float(index % 91)
    depth = 8.0 + float((index * 7) % 83)
    height = 2.0 + float((index * 11) % 47)
    intent_description = (
        f"Create benchmark rectangular prism {index:08d} with dimensions "
        f"{width:.1f} by {depth:.1f} by {height:.1f} millimeters."
    )
    source_code = (
        "import cadquery as cq\n\n"
        f"width = {width:.1f}\n"
        f"depth = {depth:.1f}\n"
        f"height = {height:.1f}\n"
        'result = cq.Workplane("XY").box(width, depth, height)\n'
    )
    recipe_id = compute_recipe_id(intent_description, source_code)
    return IngestedRecipe(
        id=recipe_id,
        intent_description=intent_description,
        tags="benchmark,primitive,rectangular-prism,synthetic",
        parameter_schema={
            "width": {"type": "float", "default": width},
            "depth": {"type": "float", "default": depth},
            "height": {"type": "float", "default": height},
        },
        source_code=source_code,
        provenance=SYNTHETIC_PROVENANCE,
    )


def _recipe_chunks(rows: int, chunk_size: int) -> Iterator[tuple[IngestedRecipe, ...]]:
    for start in range(0, rows, chunk_size):
        stop = min(start + chunk_size, rows)
        yield tuple(synthetic_recipe(index) for index in range(start, stop))


def _timed_recipe_chunks(
    rows: int,
    chunk_size: int,
) -> Iterator[tuple[tuple[IngestedRecipe, ...], float]]:
    """Generate and time one bounded chunk at a time."""

    chunks = iter(_recipe_chunks(rows, chunk_size))
    while True:
        started = time.perf_counter()
        try:
            recipes = next(chunks)
        except StopIteration:
            return
        yield recipes, time.perf_counter() - started


def _rate(rows: int, elapsed_seconds: float) -> float:
    return rows / max(elapsed_seconds, 1e-12)


def _measure_insert(
    database: RecipeDatabase,
    *,
    rows: int,
    chunk_size: int,
) -> InsertBenchmarkMetrics:
    attempted = 0
    inserted = 0
    existing = 0
    batches = 0
    generation_seconds = 0.0
    database_seconds = 0.0
    started = time.perf_counter()
    for recipes, chunk_generation_seconds in _timed_recipe_chunks(rows, chunk_size):
        generation_seconds += chunk_generation_seconds
        database_started = time.perf_counter()
        result = database.insert_many(
            recipes,
            attestation_id=SYNTHETIC_ATTESTATION_ID,
            attestation_contract_version=SYNTHETIC_ATTESTATION_CONTRACT_VERSION,
        )
        database_seconds += time.perf_counter() - database_started
        attempted += result.attempted
        inserted += result.inserted
        existing += result.existing
        batches += 1
    elapsed_seconds = time.perf_counter() - started
    return InsertBenchmarkMetrics(
        elapsed_seconds=elapsed_seconds,
        rows_per_second=_rate(attempted, elapsed_seconds),
        batches=batches,
        attempted=attempted,
        inserted=inserted,
        existing=existing,
        generation_seconds=generation_seconds,
        database_seconds=database_seconds,
    )


def _measure_resume_lookup(
    database: RecipeDatabase,
    *,
    rows: int,
    chunk_size: int,
) -> LookupBenchmarkMetrics:
    requested = 0
    found = 0
    missing = 0
    attestations_current = 0
    attestations_stale = 0
    attestations_missing = 0
    batches = 0
    generation_seconds = 0.0
    database_seconds = 0.0
    started = time.perf_counter()
    for recipes, chunk_generation_seconds in _timed_recipe_chunks(rows, chunk_size):
        generation_seconds += chunk_generation_seconds
        recipe_ids = tuple(recipe.id for recipe in recipes)
        database_started = time.perf_counter()
        stored_recipes = database.get_many(recipe_ids)
        attestations = database.get_attestation_records(recipe_ids)
        database_seconds += time.perf_counter() - database_started
        for expected, stored, attestation in zip(
            recipes,
            stored_recipes,
            attestations,
            strict=True,
        ):
            requested += 1
            if stored is None:
                missing += 1
            else:
                found += 1
                if (
                    stored.id != expected.id
                    or stored.intent_description != expected.intent_description
                    or stored.source_code != expected.source_code
                ):
                    raise RuntimeError("resume lookup returned the wrong recipe identity")
            if attestation is None:
                attestations_missing += 1
            elif (
                attestation.attestation_id == SYNTHETIC_ATTESTATION_ID
                and attestation.contract_version
                == SYNTHETIC_ATTESTATION_CONTRACT_VERSION
            ):
                attestations_current += 1
            else:
                attestations_stale += 1
        batches += 1
    elapsed_seconds = time.perf_counter() - started
    return LookupBenchmarkMetrics(
        elapsed_seconds=elapsed_seconds,
        rows_per_second=_rate(requested, elapsed_seconds),
        batches=batches,
        requested=requested,
        found=found,
        missing=missing,
        generation_seconds=generation_seconds,
        database_seconds=database_seconds,
        attestations_current=attestations_current,
        attestations_stale=attestations_stale,
        attestations_missing=attestations_missing,
    )


def _measure_query(
    database: RecipeDatabase,
    *,
    rows: int,
    chunk_size: int,
) -> QueryBenchmarkMetrics:
    rows_read = 0
    batches = 0
    previous_id: str | None = None
    database_seconds = 0.0
    started = time.perf_counter()
    while rows_read < rows:
        database_started = time.perf_counter()
        page = database.list_recipes_after(
            limit=min(chunk_size, rows - rows_read),
            after_id=previous_id,
            provenance=SYNTHETIC_PROVENANCE,
        )
        database_seconds += time.perf_counter() - database_started
        if not page:
            break
        page_ids = tuple(recipe.id for recipe in page)
        if page_ids != tuple(sorted(page_ids)) or len(page_ids) != len(set(page_ids)):
            raise RuntimeError("query benchmark returned a non-monotonic recipe page")
        if previous_id is not None and page[0].id <= previous_id:
            raise RuntimeError("query benchmark returned non-monotonic recipe pages")
        if any(recipe.provenance != SYNTHETIC_PROVENANCE for recipe in page):
            raise RuntimeError("query benchmark returned a non-synthetic recipe")
        previous_id = page[-1].id
        rows_read += len(page)
        batches += 1
    elapsed_seconds = time.perf_counter() - started
    if rows_read != rows:
        raise RuntimeError(f"query benchmark read {rows_read} rows; expected {rows}")
    return QueryBenchmarkMetrics(
        elapsed_seconds=elapsed_seconds,
        rows_per_second=_rate(rows_read, elapsed_seconds),
        batches=batches,
        rows_read=rows_read,
        generation_seconds=0.0,
        database_seconds=database_seconds,
    )


def _sqlite_footprint_bytes(path: Path) -> int:
    """Measure the main database plus any SQLite sidecars remaining after close."""

    total = 0
    for suffix in _SQLITE_FOOTPRINT_SUFFIXES:
        candidate = Path(f"{path}{suffix}")
        try:
            total += candidate.stat().st_size
        except FileNotFoundError:
            continue
    return total


def _run_at_path(
    path: Path,
    *,
    rows: int,
    chunk_size: int,
    retained: bool,
) -> BenchmarkMetrics:
    if path.exists():
        raise FileExistsError(f"benchmark database already exists: {path}")
    if not path.parent.is_dir():
        raise FileNotFoundError(f"benchmark database parent does not exist: {path.parent}")

    with RecipeDatabase(path) as database:
        fresh_insert = _measure_insert(database, rows=rows, chunk_size=chunk_size)
        if (
            fresh_insert.attempted != rows
            or fresh_insert.inserted != rows
            or fresh_insert.existing != 0
        ):
            raise RuntimeError("fresh benchmark insert did not create every requested row")

        query = _measure_query(database, rows=rows, chunk_size=chunk_size)
        resume_lookup = _measure_resume_lookup(
            database,
            rows=rows,
            chunk_size=chunk_size,
        )
        if (
            resume_lookup.requested != rows
            or resume_lookup.found != rows
            or resume_lookup.missing != 0
            or resume_lookup.attestations_current != rows
            or resume_lookup.attestations_stale != 0
            or resume_lookup.attestations_missing != 0
        ):
            raise RuntimeError(
                "resume lookup did not find every benchmark row with current attestation"
            )
        resume = _measure_insert(database, rows=rows, chunk_size=chunk_size)
        if resume.attempted != rows or resume.inserted != 0 or resume.existing != rows:
            raise RuntimeError("resume benchmark was not idempotent")

        final_row_count = database.count()
        if final_row_count != rows:
            raise RuntimeError(
                f"benchmark database contains {final_row_count} rows; expected {rows}"
            )

    return BenchmarkMetrics(
        rows=rows,
        chunk_size=chunk_size,
        database_path=str(path),
        database_retained=retained,
        database_size_bytes=_sqlite_footprint_bytes(path),
        final_row_count=final_row_count,
        fresh_insert=fresh_insert,
        query=query,
        resume=resume,
        resume_lookup=resume_lookup,
        attestation_id=SYNTHETIC_ATTESTATION_ID,
        final_attested_count=resume_lookup.attestations_current,
        attestation_contract_version=SYNTHETIC_ATTESTATION_CONTRACT_VERSION,
    )


def run_benchmark(
    *,
    rows: int = DEFAULT_ROWS,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    database_path: str | Path | None = None,
) -> BenchmarkMetrics:
    """Run the benchmark locally and return structured phase metrics.

    ``rows=FULL_DATASET_ROWS`` exercises the approximate 170k-row dataset
    scale.  The default is intentionally smaller so an accidental invocation is
    quick.  ``chunk_size`` is capped at ``MAX_CHUNK_SIZE`` so recipe generation,
    database calls, and resume lookup remain memory-bounded.  Supplying
    ``database_path`` retains the fresh database; otherwise it is removed
    immediately after its size and metrics have been recorded.
    """

    for name, value in (("rows", rows), ("chunk_size", chunk_size)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    if chunk_size > MAX_CHUNK_SIZE:
        raise ValueError(f"chunk_size cannot exceed {MAX_CHUNK_SIZE}")

    if database_path is not None:
        return _run_at_path(
            Path(database_path),
            rows=rows,
            chunk_size=chunk_size,
            retained=True,
        )

    with tempfile.TemporaryDirectory(prefix="recipe-library-benchmark-") as temp_directory:
        return _run_at_path(
            Path(temp_directory) / "recipes.db",
            rows=rows,
            chunk_size=chunk_size,
            retained=False,
        )
