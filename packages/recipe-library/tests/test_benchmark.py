from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from recipe_library.benchmark import (
    DEFAULT_CHUNK_SIZE,
    DEFAULT_ROWS,
    FULL_DATASET_ROWS,
    MAX_CHUNK_SIZE,
    SYNTHETIC_ATTESTATION_CONTRACT_VERSION,
    SYNTHETIC_ATTESTATION_ID,
    SYNTHETIC_PROVENANCE,
    _measure_resume_lookup,
    _sqlite_footprint_bytes,
    run_benchmark,
    synthetic_recipe,
)
from recipe_library.database import IngestionAttestation, RecipeDatabase


def test_synthetic_recipe_is_deterministic_unique_and_valid_python() -> None:
    first = synthetic_recipe(17)

    assert first == synthetic_recipe(17)
    assert first.id != synthetic_recipe(18).id
    assert first.id == hashlib.sha256(
        (first.intent_description + first.source_code).encode("utf-8")
    ).hexdigest()
    assert first.provenance == SYNTHETIC_PROVENANCE
    assert set(first.parameter_schema) == {"width", "depth", "height"}
    compile(first.source_code, f"recipe_{first.id}.py", "exec")


@pytest.mark.parametrize("index", [-1, True, 1.5, "1"])
def test_synthetic_recipe_rejects_invalid_indices(index: object) -> None:
    with pytest.raises(ValueError, match="non-negative integer"):
        synthetic_recipe(index)  # type: ignore[arg-type]


def test_benchmark_reports_fresh_query_and_resume_metrics(tmp_path: Path) -> None:
    database_path = tmp_path / "benchmark.db"

    metrics = run_benchmark(rows=11, chunk_size=4, database_path=database_path)

    assert metrics.rows == 11
    assert metrics.chunk_size == 4
    assert metrics.database_path == str(database_path)
    assert metrics.database_retained is True
    assert metrics.database_size_bytes > 0
    assert metrics.final_row_count == 11
    assert metrics.attestation_id == SYNTHETIC_ATTESTATION_ID
    assert (
        metrics.attestation_contract_version
        == SYNTHETIC_ATTESTATION_CONTRACT_VERSION
    )
    assert metrics.final_attested_count == 11

    assert metrics.fresh_insert.batches == 3
    assert metrics.fresh_insert.attempted == 11
    assert metrics.fresh_insert.inserted == 11
    assert metrics.fresh_insert.existing == 0
    assert metrics.fresh_insert.elapsed_seconds > 0
    assert metrics.fresh_insert.rows_per_second > 0

    assert metrics.query.batches == 3
    assert metrics.query.rows_read == 11
    assert metrics.query.elapsed_seconds > 0
    assert metrics.query.rows_per_second > 0

    assert metrics.resume_lookup is not None
    assert metrics.resume_lookup.batches == 3
    assert metrics.resume_lookup.requested == 11
    assert metrics.resume_lookup.found == 11
    assert metrics.resume_lookup.missing == 0
    assert metrics.resume_lookup.attestations_current == 11
    assert metrics.resume_lookup.attestations_stale == 0
    assert metrics.resume_lookup.attestations_missing == 0
    assert metrics.resume_lookup.elapsed_seconds > 0
    assert metrics.resume_lookup.rows_per_second > 0

    assert metrics.resume.batches == 3
    assert metrics.resume.attempted == 11
    assert metrics.resume.inserted == 0
    assert metrics.resume.existing == 11
    assert metrics.resume.elapsed_seconds > 0
    assert metrics.resume.rows_per_second > 0

    generated_phases = (
        metrics.fresh_insert,
        metrics.resume_lookup,
        metrics.resume,
    )
    for phase in generated_phases:
        assert phase is not None
        assert phase.generation_seconds > 0
        assert phase.database_seconds > 0
        assert (
            phase.generation_seconds + phase.database_seconds
            <= phase.elapsed_seconds + 1e-9
        )
    assert metrics.query.generation_seconds == 0.0
    assert metrics.query.database_seconds > 0
    assert metrics.query.database_seconds <= metrics.query.elapsed_seconds + 1e-9

    payload = metrics.as_dict()
    assert payload["fresh_insert"]["inserted"] == 11  # type: ignore[index]
    assert payload["fresh_insert"]["generation_seconds"] > 0  # type: ignore[index,operator]
    assert payload["query"]["database_seconds"] > 0  # type: ignore[index,operator]
    assert payload["resume_lookup"]["found"] == 11  # type: ignore[index]
    assert payload["resume_lookup"]["attestations_current"] == 11  # type: ignore[index]
    assert payload["attestation_id"] == SYNTHETIC_ATTESTATION_ID
    assert (
        payload["attestation_contract_version"]
        == SYNTHETIC_ATTESTATION_CONTRACT_VERSION
    )
    assert payload["final_attested_count"] == 11
    json.dumps(payload)

    with RecipeDatabase(database_path) as database:
        assert database.count() == 11
        recipes = database.list_recipes(limit=11, provenance=SYNTHETIC_PROVENANCE)
        attestations = database.get_attestation_records(
            recipe.id for recipe in recipes
        )
    assert len(recipes) == 11
    assert all(recipe.provenance == SYNTHETIC_PROVENANCE for recipe in recipes)
    assert attestations == (
        IngestionAttestation(
            SYNTHETIC_ATTESTATION_ID,
            SYNTHETIC_ATTESTATION_CONTRACT_VERSION,
        ),
    ) * 11


def test_resume_lookup_reports_current_stale_and_missing_attestations(tmp_path: Path) -> None:
    current, stale_identity, stale_version, _missing = (
        synthetic_recipe(index) for index in range(4)
    )
    with RecipeDatabase(tmp_path / "attestations.db") as database:
        database.insert_many(
            [current],
            attestation_id=SYNTHETIC_ATTESTATION_ID,
            attestation_contract_version=SYNTHETIC_ATTESTATION_CONTRACT_VERSION,
        )
        database.insert_many(
            [stale_identity],
            attestation_id="benchmark/stale-validator/v0",
            attestation_contract_version=SYNTHETIC_ATTESTATION_CONTRACT_VERSION,
        )
        database.insert_many(
            [stale_version],
            attestation_id=SYNTHETIC_ATTESTATION_ID,
            attestation_contract_version=(
                SYNTHETIC_ATTESTATION_CONTRACT_VERSION + 1
            ),
        )

        metrics = _measure_resume_lookup(database, rows=4, chunk_size=2)

    assert metrics.batches == 2
    assert metrics.requested == 4
    assert metrics.found == 3
    assert metrics.missing == 1
    assert metrics.attestations_current == 1
    assert metrics.attestations_stale == 2
    assert metrics.attestations_missing == 1


def test_benchmark_uses_and_removes_a_temporary_database_by_default() -> None:
    metrics = run_benchmark(rows=3, chunk_size=2)

    assert metrics.database_retained is False
    assert metrics.final_row_count == 3
    assert metrics.final_attested_count == 3
    assert metrics.fresh_insert.batches == 2
    assert not Path(metrics.database_path).exists()


@pytest.mark.parametrize(
    ("rows", "chunk_size", "message"),
    [
        (0, 1, "rows"),
        (-1, 1, "rows"),
        (True, 1, "rows"),
        (1, 0, "chunk_size"),
        (1, True, "chunk_size"),
        (1, MAX_CHUNK_SIZE + 1, "chunk_size"),
    ],
)
def test_benchmark_rejects_invalid_sizes(rows: object, chunk_size: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run_benchmark(rows=rows, chunk_size=chunk_size)  # type: ignore[arg-type]


def test_benchmark_refuses_to_overwrite_an_existing_database(tmp_path: Path) -> None:
    database_path = tmp_path / "existing.db"
    database_path.write_bytes(b"do not replace")

    with pytest.raises(FileExistsError, match="already exists"):
        run_benchmark(rows=1, chunk_size=1, database_path=database_path)

    assert database_path.read_bytes() == b"do not replace"


def test_sqlite_footprint_includes_present_sidecars(tmp_path: Path) -> None:
    database_path = tmp_path / "recipes.db"
    database_path.write_bytes(b"db")
    Path(f"{database_path}-wal").write_bytes(b"wal")
    Path(f"{database_path}-shm").write_bytes(b"shm!")
    Path(f"{database_path}-journal").write_bytes(b"journal")

    assert _sqlite_footprint_bytes(database_path) == 2 + 3 + 4 + 7


def test_defaults_are_safe_but_expose_full_dataset_scale() -> None:
    assert 0 < DEFAULT_CHUNK_SIZE <= MAX_CHUNK_SIZE
    assert 0 < DEFAULT_ROWS < FULL_DATASET_ROWS
    assert FULL_DATASET_ROWS == 170_000


@pytest.mark.skipif(
    os.environ.get("LATTICE_RUN_170K_DB_BENCHMARK") != "1",
    reason="set LATTICE_RUN_170K_DB_BENCHMARK=1 to exercise full dataset scale",
)
def test_full_dataset_scale_benchmark(tmp_path: Path) -> None:
    """Exercise fresh insert, complete query, and idempotent resume at 170k rows."""

    metrics = run_benchmark(
        rows=FULL_DATASET_ROWS,
        chunk_size=1_000,
        database_path=tmp_path / "recipes-170k.db",
    )

    assert metrics.final_row_count == FULL_DATASET_ROWS
    assert metrics.fresh_insert.inserted == FULL_DATASET_ROWS
    assert metrics.query.rows_read == FULL_DATASET_ROWS
    assert metrics.resume_lookup is not None
    assert metrics.resume_lookup.found == FULL_DATASET_ROWS
    assert metrics.resume_lookup.missing == 0
    assert metrics.resume_lookup.attestations_current == FULL_DATASET_ROWS
    assert metrics.resume_lookup.attestations_stale == 0
    assert metrics.resume_lookup.attestations_missing == 0
    assert metrics.resume.existing == FULL_DATASET_ROWS
    assert metrics.final_attested_count == FULL_DATASET_ROWS
    assert metrics.attestation_id == SYNTHETIC_ATTESTATION_ID
    assert (
        metrics.attestation_contract_version
        == SYNTHETIC_ATTESTATION_CONTRACT_VERSION
    )
    assert metrics.database_size_bytes > 0
