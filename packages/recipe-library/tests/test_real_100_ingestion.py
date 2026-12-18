from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from recipe_library.database import IngestionAttestation, RecipeDatabase
from recipe_library.ingest import (
    CURRENT_VALIDATOR_ATTESTATION,
    CURRENT_VALIDATOR_CONTRACT_VERSION,
    ingest_dataset,
)
from recipe_library.maintenance import audit_script_store
from recipe_library.validation import CadQueryValidator


RUN_REAL_100 = os.environ.get("LATTICE_RUN_REAL_100_INGESTION") == "1"


@pytest.mark.skipif(
    not RUN_REAL_100,
    reason="set LATTICE_RUN_REAL_100_INGESTION=1 for the contained 100-row assurance",
)
def test_real_100_row_dataset_is_validated_stored_queried_and_resumable(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "real-100.jsonl"
    rows = []
    for index in range(100):
        width = 1 + index % 10
        depth = 2 + index % 7
        height = 3 + index % 5
        source = (
            "import cadquery as cq\n\n"
            "def build(params):\n"
            f"    return cq.Workplane(\"XY\").box({width}, {depth}, {height})\n"
        )
        rows.append(
            json.dumps(
                {
                    "description": f"Contained validation box {index}",
                    "source_code": source,
                    "tags": ["assurance", "box"],
                },
                sort_keys=True,
            )
        )
    dataset.write_text("\n".join(rows) + "\n", encoding="utf-8")

    database_path = tmp_path / "index" / "recipes.db"
    database = RecipeDatabase(database_path)
    report = ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        chunk_size=20,
    )

    assert report.stats.rows_seen == 100
    assert report.stats.parsed == 100
    assert report.stats.validated == 100
    assert report.stats.rejected == 0
    assert report.stats.inserted == 100
    assert database.count() == 100
    recipes = database.list_recipes(limit=100)
    assert len(recipes) == 100
    assert all(database.get(recipe.id) == recipe for recipe in recipes)
    assert database.get_attestation_records(recipe.id for recipe in recipes) == (
        IngestionAttestation(
            CURRENT_VALIDATOR_ATTESTATION,
            CURRENT_VALIDATOR_CONTRACT_VERSION,
        ),
    ) * 100
    script_report = audit_script_store(database, orphan_grace_seconds=0)
    assert script_report.healthy is True
    assert script_report.valid_scripts == 100

    resume_validator = CadQueryValidator()

    resumed = ingest_dataset(
        dataset,
        database=database,
        validator=resume_validator,
        parameter_extractor=lambda source: (_ for _ in ()).throw(
            AssertionError("resume must not re-extract already indexed recipes")
        ),
        chunk_size=25,
    )
    assert resumed.stats.existing == 100
    assert resumed.stats.inserted == 0
    assert resumed.stats.rejected == 0
    assert resume_validator.runner_overhead_seconds is None
    assert database.get_attestation_records(recipe.id for recipe in recipes) == (
        IngestionAttestation(
            CURRENT_VALIDATOR_ATTESTATION,
            CURRENT_VALIDATOR_CONTRACT_VERSION,
        ),
    ) * 100
