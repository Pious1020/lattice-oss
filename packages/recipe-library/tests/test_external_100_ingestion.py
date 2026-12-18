from __future__ import annotations

import os
from pathlib import Path

import pytest

from recipe_library.database import IngestionAttestation, RecipeDatabase
from recipe_library.ingest import (
    CURRENT_VALIDATOR_ATTESTATION,
    CURRENT_VALIDATOR_CONTRACT_VERSION,
    MAX_JSONL_ROW_BYTES,
    ingest_dataset,
)
from recipe_library.maintenance import audit_script_store


_DATASET_ENVIRONMENT_VARIABLE = "LATTICE_TEXT_TO_CADQUERY_DATASET"
_SAMPLE_ROWS = 100


def _copy_first_nonblank_rows(
    source_path: Path,
    destination_path: Path,
    *,
    row_count: int,
) -> None:
    copied = 0
    physical_row_number = 0
    with source_path.open("rb") as source, destination_path.open("wb") as destination:
        while copied < row_count:
            physical_row = source.readline(MAX_JSONL_ROW_BYTES + 1)
            if not physical_row:
                break
            physical_row_number += 1
            if len(physical_row) > MAX_JSONL_ROW_BYTES:
                pytest.fail(
                    f"dataset physical row {physical_row_number} exceeds "
                    f"MAX_JSONL_ROW_BYTES={MAX_JSONL_ROW_BYTES}"
                )
            if not physical_row.strip():
                continue
            destination.write(physical_row)
            copied += 1

    if copied < row_count:
        pytest.fail(
            f"dataset contains only {copied} nonblank physical rows; "
            f"{row_count} are required"
        )


def test_external_text_to_cadquery_first_100_ingests_with_production_runner(
    tmp_path: Path,
) -> None:
    configured_path = os.environ.get(_DATASET_ENVIRONMENT_VARIABLE)
    if not configured_path:
        pytest.skip(
            f"set {_DATASET_ENVIRONMENT_VARIABLE} to a local Text-to-CadQuery JSONL file"
        )

    source_path = Path(configured_path).expanduser()
    if not source_path.is_file():
        pytest.fail(
            f"{_DATASET_ENVIRONMENT_VARIABLE} is not a file: {source_path}"
        )

    sample_path = tmp_path / "text_to_cadquery_first_100.jsonl"
    database_path = tmp_path / "recipes.db"
    _copy_first_nonblank_rows(source_path, sample_path, row_count=_SAMPLE_ROWS)

    report = ingest_dataset(sample_path, database_path=database_path)
    stats = report.stats

    assert stats.rows_seen == _SAMPLE_ROWS
    assert stats.rows_seen == stats.rejected + stats.attempted
    assert stats.attempted == stats.inserted + stats.existing
    assert stats.inserted > 0

    with RecipeDatabase(database_path) as database:
        assert database.count() == stats.inserted
        recipes = database.list_recipes(limit=stats.inserted)
        assert database.get_attestation_records(
            recipe.id for recipe in recipes
        ) == (
            IngestionAttestation(
                CURRENT_VALIDATOR_ATTESTATION,
                CURRENT_VALIDATOR_CONTRACT_VERSION,
            ),
        ) * stats.inserted
        audit = audit_script_store(database)

    assert audit.valid_scripts == stats.inserted
    assert audit.healthy
