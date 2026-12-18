from __future__ import annotations

import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
import recipe_library.database as database_module

from recipe_library.db.ingestion_attestations import INGESTION_ATTESTATION_MIGRATIONS
from recipe_library.database import (
    CURRENT_PRODUCTION_ATTESTATION_ID,
    SCHEMA_VERSION,
    AttestationContractConflict,
    IngestionAttestation,
    IngestedRecipe,
    RecipeDatabase,
    RecipeDatabaseBusy,
    RecipeDatabaseSchemaError,
    RecipeHashCollision,
    compute_recipe_id,
    validate_attestation_contract_version,
    validate_attestation_identity,
)


def _recipe(seed: str = "a", **changes: object) -> IngestedRecipe:
    values: dict[str, object] = {
        "intent_description": f"Make a {seed} bracket",
        "tags": "bracket,mount",
        "parameter_schema": {"width": {"default": 10.0, "type": "number"}},
        "source_code": "import cadquery as cq\nresult = cq.Workplane().box(10, 5, 2)\n",
        "provenance": "text_to_cadquery_seed",
    }
    values.update(changes)
    if "id" not in changes:
        values["id"] = compute_recipe_id(
            values["intent_description"],  # type: ignore[arg-type]
            values["source_code"],  # type: ignore[arg-type]
        )
    return IngestedRecipe(**values)  # type: ignore[arg-type]


def test_compute_recipe_id_uses_direct_utf8_concatenation() -> None:
    assert compute_recipe_id("intent", "source") == hashlib.sha256(
        b"intentsource"
    ).hexdigest()


def test_v1_attestation_migration_checksum_is_frozen() -> None:
    assert INGESTION_ATTESTATION_MIGRATIONS[0].checksum == (
        "8b1d86cf00cca7992a265fc88f81342b925c6649f95bdfae4b7dde7c57d3dd11"
    )


def test_v2_attestation_migration_checksum_is_frozen() -> None:
    assert INGESTION_ATTESTATION_MIGRATIONS[1].checksum == (
        "ba8332108b316d04fab2d5f46fba4f0991ba9ef1e906922f41d20c4f0b309c9c"
    )


def test_initialize_creates_versioned_schema_and_indices(tmp_path) -> None:
    path = tmp_path / "nested" / "recipes.db"
    database = RecipeDatabase(path)

    database.initialize()
    database.initialize()
    database.close()
    reopened = RecipeDatabase(path)
    reopened.initialize()
    reopened.close()

    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = tuple(row[1] for row in connection.execute("PRAGMA table_info(recipes)"))
        attestation_columns = tuple(
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(recipe_ingestion_attestations)"
            )
        )
        attestation_migrations = tuple(
            connection.execute(
                """
                SELECT version, name
                FROM ingestion_attestation_migrations
                ORDER BY version
                """
            ).fetchall()
        )
        indices = {
            row[1] for row in connection.execute("PRAGMA index_list(recipes)").fetchall()
        }
    assert columns == (
        "id",
        "intent_description",
        "tags",
        "parameter_schema",
        "source_code",
        "pass_count",
        "fail_count",
        "provenance",
    )
    assert attestation_columns == (
        "recipe_id",
        "attestation_id",
        "contract_version",
        "attested_at_utc",
    )
    assert attestation_migrations == (
        (1, "durable_validator_attestations"),
        (2, "monotonic_attestation_contract_versions"),
    )
    assert {"idx_recipes_provenance", "idx_recipes_validation_counts"} <= indices


def test_insert_query_duplicate_resume_and_counts(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipe = _recipe()

    first = database.insert_many([recipe])
    resumed = database.insert_many([recipe])
    database.increment_counts(recipe.id, passed=True)
    database.increment_counts(recipe.id, passed=False)

    assert first.attempted == first.inserted == 1
    assert first.existing == 0
    assert resumed.attempted == resumed.existing == 1
    assert resumed.inserted == 0
    assert database.count() == 1
    stored = database.get(recipe.id)
    assert stored is not None
    assert stored.parameter_schema == recipe.parameter_schema
    assert stored.pass_count == stored.fail_count == 1
    assert database.list_recipes(provenance=recipe.provenance) == (stored,)


def test_hash_collision_rolls_back_entire_batch(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(path)
    database.initialize()
    original = _recipe()
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            INSERT INTO recipes (
                id, intent_description, tags, parameter_schema, source_code,
                pass_count, fail_count, provenance
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                original.id,
                "Different immutable description",
                original.tags,
                "{}",
                original.source_code,
                0,
                0,
                original.provenance,
            ),
        )
    new_recipe = _recipe("b")

    with pytest.raises(RecipeHashCollision, match="different content"):
        database.insert_many(
            [new_recipe, original],
            attestation_id="validator/current-policy/v1",
        )

    assert database.count() == 1
    assert database.get(new_recipe.id) is None
    assert database.get_attestations([new_recipe.id, original.id]) == (None, None)


def test_same_hash_inputs_resume_when_derived_metadata_changes(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    original = _recipe()
    database.insert_many([original])

    result = database.insert_many(
        [
            _recipe(
                tags="bracket,fixture,mount",
                parameter_schema={"width": {"default": 12.0, "type": "number"}},
                provenance="text_to_cadquery_seed_v2",
            )
        ]
    )

    assert result.inserted == 0
    assert result.existing == 1
    assert database.get(original.id) == _recipe(tags="bracket,fixture,mount")


def test_duplicate_identity_inside_batch_uses_first_derived_metadata(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    original = _recipe()
    derived_variant = _recipe(
        tags="bracket,fixture,mount",
        parameter_schema={"width": {"default": 12.0, "type": "number"}},
        provenance="text_to_cadquery_seed_v2",
    )

    result = database.insert_many([original, derived_variant])

    assert result.attempted == 2
    assert result.inserted == result.existing == 1
    assert database.count() == 1
    assert database.get(original.id) == _recipe(tags="bracket,fixture,mount")


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_identity_tag_union_is_canonical_in_forward_and_reverse_order(
    tmp_path,
    reverse,
) -> None:
    database = RecipeDatabase(tmp_path / f"recipes-{reverse}.db")
    variants = [
        _recipe(tags=" Gamma, alpha,ALPHA "),
        _recipe(
            tags="beta, GAMMA",
            parameter_schema={"later": {"default": True, "type": "boolean"}},
            provenance="later_provenance",
        ),
    ]
    if reverse:
        variants.reverse()

    result = database.insert_many(variants)

    stored = database.get(variants[0].id)
    assert result == database_module.InsertResult(attempted=2, inserted=1, existing=1)
    assert stored is not None
    assert stored.tags == "alpha,beta,gamma"
    assert stored.parameter_schema == variants[0].parameter_schema
    assert stored.provenance == variants[0].provenance


def test_resume_canonicalizes_and_unions_legacy_noncanonical_tags(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    original = _recipe(tags="original")
    database = RecipeDatabase(path)
    database.insert_many([original])
    database.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE recipes SET tags = ? WHERE id = ?",
            (" Mount,BRACKET,, bracket , Fixture ", original.id),
        )

    reopened = RecipeDatabase(path)
    result = reopened.insert_many([_recipe(tags="fixture, NEW ")])

    stored = reopened.get(original.id)
    assert result == database_module.InsertResult(attempted=1, inserted=0, existing=1)
    assert stored is not None
    assert stored.tags == "bracket,fixture,mount,new"
    assert stored.parameter_schema == original.parameter_schema
    assert stored.provenance == original.provenance


def test_tag_union_is_idempotent(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipe = _recipe(tags=" Beta,alpha,beta ")

    first = database.insert_many([recipe])
    first_stored = database.get(recipe.id)
    resumed = database.insert_many([_recipe(tags="ALPHA, beta")])
    second_stored = database.get(recipe.id)

    assert first == database_module.InsertResult(attempted=1, inserted=1, existing=0)
    assert resumed == database_module.InsertResult(attempted=1, inserted=0, existing=1)
    assert first_stored == second_stored
    assert second_stored is not None
    assert second_stored.tags == "alpha,beta"


def test_tag_union_normalizes_canonically_equivalent_unicode(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    composed = "caf\N{LATIN SMALL LETTER E WITH ACUTE}"
    decomposed = "cafe\N{COMBINING ACUTE ACCENT}"

    database.insert_many([_recipe(tags=f"{composed},{decomposed.upper()}")])

    stored = database.list_recipes(limit=1)[0]
    assert stored.tags == composed


@pytest.mark.parametrize("mutated_tags", ["unsafe\x00tag", 7])
def test_insert_revalidates_mutated_tags_at_storage_boundary(
    tmp_path,
    mutated_tags,
) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipe = _recipe()
    object.__setattr__(recipe, "tags", mutated_tags)

    with pytest.raises((TypeError, ValueError), match="tags"):
        database.insert_many([recipe])

    assert database.count() == 0


def test_tag_union_is_scoped_per_identity_in_mixed_batch(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    existing = _recipe("existing", tags="base")
    database.insert_many([existing])
    new_first = _recipe("new", tags=" First ")
    new_second = _recipe(
        "new",
        tags="second,FIRST",
        parameter_schema={"later": {"default": True, "type": "boolean"}},
    )

    result = database.insert_many(
        [
            _recipe("existing", tags="shared,old"),
            new_first,
            _recipe("existing", tags="SHARED,new"),
            new_second,
        ]
    )

    stored_existing = database.get(existing.id)
    stored_new = database.get(new_first.id)
    assert result == database_module.InsertResult(attempted=4, inserted=1, existing=3)
    assert stored_existing is not None
    assert stored_existing.tags == "base,new,old,shared"
    assert stored_new is not None
    assert stored_new.tags == "first,second"
    assert stored_new.parameter_schema == new_first.parameter_schema


def test_attestation_conflict_rolls_back_tag_union_and_new_rows(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    protected = _recipe("tag-protected", tags="base")
    database.insert_many(
        [protected],
        attestation_id=CURRENT_PRODUCTION_ATTESTATION_ID,
        attestation_contract_version=1,
        _production_attestation_capability=(
            database_module._PRODUCTION_ATTESTATION_CAPABILITY
        ),
    )
    new_recipe = _recipe("tag-new", tags="new")

    with pytest.raises(AttestationContractConflict, match="cannot replace a production"):
        database.insert_many(
            [_recipe("tag-protected", tags="must-roll-back"), new_recipe],
            attestation_id="test-validator/conflict",
            attestation_contract_version=2,
        )

    stored = database.get(protected.id)
    assert stored is not None
    assert stored.tags == "base"
    assert database.get(new_recipe.id) is None


def test_concurrent_database_writers_do_not_lose_disjoint_tags(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    seed = _recipe("concurrent-tags", tags="base")
    first = RecipeDatabase(path, max_retries=10, retry_delay_seconds=0.01)
    second = RecipeDatabase(path, max_retries=10, retry_delay_seconds=0.01)
    first.insert_many([seed])
    second.initialize()
    barrier = threading.Barrier(2)

    def add_tag(database: RecipeDatabase, tag: str) -> None:
        barrier.wait(timeout=5)
        result = database.insert_many([_recipe("concurrent-tags", tags=tag)])
        assert result.inserted == 0
        assert result.existing == 1

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = (
            executor.submit(add_tag, first, "alpha"),
            executor.submit(add_tag, second, "beta"),
        )
        for future in futures:
            future.result(timeout=10)

    stored = first.get(seed.id)
    assert stored is not None
    assert stored.tags == "alpha,base,beta"


def test_bulk_insert_counts_mixed_existing_and_duplicate_rows(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    existing = _recipe("existing")
    database.insert_many([existing])
    first_new = _recipe("new")
    duplicate_new = _recipe(
        "new",
        tags="later,derived,metadata",
        parameter_schema={"later": {"default": True, "type": "boolean"}},
        provenance="later_provenance",
    )

    result = database.insert_many(
        [existing, first_new, duplicate_new],
        attestation_id="validator/current-policy/v1",
    )

    assert result.attempted == 3
    assert result.inserted == 1
    assert result.existing == 2
    assert database.count() == 2
    assert database.get(first_new.id) == _recipe(
        "new",
        tags="bracket,derived,later,metadata,mount",
    )
    assert database.get_attestations([existing.id, first_new.id]) == (
        "validator/current-policy/v1",
        "validator/current-policy/v1",
    )

    resumed = database.insert_many(
        [existing],
        attestation_id="validator/current-policy/v2",
        attestation_contract_version=2,
    )
    assert resumed.inserted == 0
    assert resumed.existing == 1
    assert database.get_attestations([existing.id]) == (
        "validator/current-policy/v2",
    )


def test_bulk_insert_identity_verification_batches_above_sqlite_limit(
    tmp_path,
    monkeypatch,
) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipes = tuple(_recipe(f"bulk-{index}") for index in range(905))
    original_run_with_retry = database._run_with_retry

    def run_with_900_variable_limit(operation, *, write=False):
        def limited_operation(connection):
            connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 900)
            return operation(connection)

        return original_run_with_retry(limited_operation, write=write)

    monkeypatch.setattr(database, "_run_with_retry", run_with_900_variable_limit)

    result = database.insert_many(
        recipes,
        attestation_id="validator/current-policy/v1",
    )

    assert result.attempted == result.inserted == len(recipes)
    assert result.existing == 0
    assert database.count() == len(recipes)
    assert database.get(recipes[0].id) == recipes[0]
    assert database.get(recipes[-1].id) == recipes[-1]
    assert database.get_attestations(recipe.id for recipe in recipes) == (
        "validator/current-policy/v1",
    ) * len(recipes)


def test_empty_bulk_insert_preserves_initialized_empty_database(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(path)

    result = database.insert_many(iter(()))

    assert result.attempted == result.inserted == result.existing == 0
    assert path.exists()
    assert database.count() == 0


def test_existing_database_migrates_to_empty_attestation_registry(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    recipe = _recipe()
    database = RecipeDatabase(path)
    database.insert_many([recipe])
    database.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE recipe_ingestion_attestations")
        connection.execute("DROP TABLE ingestion_attestation_migrations")

    migrated = RecipeDatabase(path)
    migrated.initialize()

    assert migrated.get(recipe.id) == recipe
    assert migrated.get_attestations([recipe.id]) == (None,)


def test_v1_attestation_database_migrates_markers_as_untrusted_legacy_zero(
    tmp_path,
) -> None:
    path = tmp_path / "recipes.db"
    recipe = _recipe()
    database = RecipeDatabase(path)
    database.insert_many([recipe])
    database.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE recipe_ingestion_attestations")
        connection.execute(INGESTION_ATTESTATION_MIGRATIONS[0].statements[0])
        connection.execute(
            "DELETE FROM ingestion_attestation_migrations WHERE version = 2"
        )
        connection.execute(
            """
            INSERT INTO recipe_ingestion_attestations (
                recipe_id, attestation_id, attested_at_utc
            ) VALUES (?, ?, '2026-07-14T00:00:00Z')
            """,
            (recipe.id, CURRENT_PRODUCTION_ATTESTATION_ID),
        )

    migrated = RecipeDatabase(path)
    migrated.initialize()

    assert migrated.get_attestation_records([recipe.id]) == (
        IngestionAttestation(CURRENT_PRODUCTION_ATTESTATION_ID, 0),
    )
    assert migrated.get_attestations([recipe.id]) == (None,)


def test_attestation_migration_checksum_tampering_fails_closed(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(path)
    database.initialize()
    database.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE ingestion_attestation_migrations SET checksum = ? WHERE version = 1",
            ("0" * 64,),
        )

    with pytest.raises(RecipeDatabaseSchemaError, match="attestation migration"):
        RecipeDatabase(path).initialize()


def test_attestation_schema_comparison_preserves_quoted_constraint_case(
    tmp_path,
) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(path)
    database.initialize()
    database.close()
    with sqlite3.connect(path) as connection:
        schema_sql = connection.execute(
            """
            SELECT sql FROM sqlite_schema
            WHERE type = 'table' AND name = 'recipe_ingestion_attestations'
            """
        ).fetchone()[0]
        tampered_sql = schema_sql.replace("[^0-9a-f]", "[^0-9A-f]", 1)
        assert tampered_sql != schema_sql
        connection.execute("PRAGMA writable_schema = ON")
        connection.execute(
            """
            UPDATE sqlite_schema SET sql = ?
            WHERE type = 'table' AND name = 'recipe_ingestion_attestations'
            """,
            (tampered_sql,),
        )

    with pytest.raises(RecipeDatabaseSchemaError, match="incompatible definition"):
        RecipeDatabase(path).initialize()


@pytest.mark.parametrize(
    "attestation_id",
    [
        "",
        " outer-space ",
        "bad\x00identity",
        "bad\ud800identity",
        "x" * 257,
    ],
)
def test_attestation_identity_rejects_unbindable_or_ambiguous_values(
    attestation_id,
) -> None:
    with pytest.raises(ValueError):
        validate_attestation_identity(attestation_id)


@pytest.mark.parametrize("contract_version", [True, 0, -1, 1 << 63, 1.5, "1"])
def test_attestation_contract_version_rejects_invalid_values(contract_version) -> None:
    with pytest.raises((TypeError, ValueError)):
        validate_attestation_contract_version(contract_version)


@pytest.mark.parametrize(
    "attestation_id",
    [CURRENT_PRODUCTION_ATTESTATION_ID, "CadQueryValidator/future-policy/v999"],
)
def test_generic_database_writes_cannot_claim_production_attestations(
    tmp_path,
    attestation_id,
) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(path)

    with pytest.raises(ValueError, match="exact production validator"):
        database.insert_many(
            [_recipe()],
            attestation_id=attestation_id,
            attestation_contract_version=1,
        )

    assert not path.exists()


def test_arbitrary_object_cannot_substitute_for_production_capability(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")

    with pytest.raises(ValueError, match="invalid production attestation capability"):
        database.insert_many(
            [_recipe()],
            attestation_id=CURRENT_PRODUCTION_ATTESTATION_ID,
            attestation_contract_version=1,
            _production_attestation_capability=object(),
        )


def test_attestation_contract_writes_are_monotonic_and_lateral_safe(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipe = _recipe()
    database.insert_many(
        [recipe],
        attestation_id="test-validator/newer",
        attestation_contract_version=2,
    )

    with pytest.raises(AttestationContractConflict, match="newer than requested"):
        database.insert_many(
            [recipe],
            attestation_id="test-validator/older",
            attestation_contract_version=1,
        )
    assert database.get_attestation_records([recipe.id]) == (
        IngestionAttestation("test-validator/newer", 2),
    )

    database.insert_many(
        [recipe],
        attestation_id="test-validator/newer",
        attestation_contract_version=2,
    )
    lateral_batch_recipe = _recipe("lateral-batch")
    with pytest.raises(AttestationContractConflict, match="conflicting identities"):
        database.insert_many(
            [recipe, lateral_batch_recipe],
            attestation_id="test-validator/lateral",
            attestation_contract_version=2,
        )
    assert database.get(lateral_batch_recipe.id) is None
    assert database.get_attestation_records([recipe.id]) == (
        IngestionAttestation("test-validator/newer", 2),
    )

    database.insert_many(
        [recipe],
        attestation_id="test-validator/newest",
        attestation_contract_version=3,
    )
    assert database.get_attestation_records([recipe.id]) == (
        IngestionAttestation("test-validator/newest", 3),
    )


def test_production_attestation_trust_scope_cannot_be_poisoned_by_test_versions(
    tmp_path,
) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    protected = _recipe("production-protected")
    database.insert_many(
        [protected],
        attestation_id=CURRENT_PRODUCTION_ATTESTATION_ID,
        attestation_contract_version=1,
        _production_attestation_capability=(
            database_module._PRODUCTION_ATTESTATION_CAPABILITY
        ),
    )

    with pytest.raises(AttestationContractConflict, match="cannot replace a production"):
        database.insert_many(
            [protected],
            attestation_id="test-validator/poison",
            attestation_contract_version=999,
        )
    assert database.get_attestation_records([protected.id]) == (
        IngestionAttestation(CURRENT_PRODUCTION_ATTESTATION_ID, 1),
    )

    promoted = _recipe("production-promoted")
    database.insert_many(
        [promoted],
        attestation_id="test-validator/high-version",
        attestation_contract_version=999,
    )
    database.insert_many(
        [promoted],
        attestation_id=CURRENT_PRODUCTION_ATTESTATION_ID,
        attestation_contract_version=1,
        _production_attestation_capability=(
            database_module._PRODUCTION_ATTESTATION_CAPABILITY
        ),
    )
    assert database.get_attestation_records([promoted.id]) == (
        IngestionAttestation(CURRENT_PRODUCTION_ATTESTATION_ID, 1),
    )


def test_generic_mixed_batch_cannot_partially_insert_before_production_conflict(
    tmp_path,
) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    protected = _recipe("production-protected-mixed-batch")
    new_recipe = _recipe("must-roll-back")
    database.insert_many(
        [protected],
        attestation_id=CURRENT_PRODUCTION_ATTESTATION_ID,
        attestation_contract_version=1,
        _production_attestation_capability=(
            database_module._PRODUCTION_ATTESTATION_CAPABILITY
        ),
    )

    with pytest.raises(AttestationContractConflict, match="cannot replace a production"):
        database.insert_many(
            [new_recipe, protected],
            attestation_id="test-validator/poison",
            attestation_contract_version=999,
        )

    assert database.get(new_recipe.id) is None
    assert database.get_attestation_records([new_recipe.id, protected.id]) == (
        None,
        IngestionAttestation(CURRENT_PRODUCTION_ATTESTATION_ID, 1),
    )


@pytest.mark.parametrize(
    "incoming_identity",
    ["test-validator/newer", "test-validator/older-runtime"],
)
def test_newer_generic_attestation_fails_closed_and_rolls_back_batch(
    tmp_path,
    incoming_identity,
) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    protected = _recipe("generic-newer-marker")
    new_recipe = _recipe("generic-downgrade-must-roll-back")
    database.insert_many(
        [protected],
        attestation_id="test-validator/newer",
        attestation_contract_version=2,
    )

    with pytest.raises(AttestationContractConflict, match="newer than requested"):
        database.insert_many(
            [new_recipe, protected],
            attestation_id=incoming_identity,
            attestation_contract_version=1,
        )

    assert database.get(new_recipe.id) is None
    assert database.get_attestation_records([protected.id]) == (
        IngestionAttestation("test-validator/newer", 2),
    )


def test_newer_production_attestation_fails_closed(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(path)
    recipe = _recipe("production-newer-marker")
    database.insert_many([recipe])
    database.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            INSERT INTO recipe_ingestion_attestations (
                recipe_id, attestation_id, contract_version, attested_at_utc
            ) VALUES (?, ?, 2, '2026-07-14T00:00:00Z')
            """,
            (recipe.id, CURRENT_PRODUCTION_ATTESTATION_ID),
        )

    reopened = RecipeDatabase(path)
    with pytest.raises(AttestationContractConflict, match="newer than requested"):
        reopened.insert_many(
            [recipe],
            attestation_id=CURRENT_PRODUCTION_ATTESTATION_ID,
            attestation_contract_version=1,
            _production_attestation_capability=(
                database_module._PRODUCTION_ATTESTATION_CAPABILITY
            ),
        )

    assert reopened.get_attestation_records([recipe.id]) == (
        IngestionAttestation(CURRENT_PRODUCTION_ATTESTATION_ID, 2),
    )


def test_keyset_pagination_preserves_order_and_provenance_filter(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipes = (
        _recipe("alpha", provenance="target"),
        _recipe("beta", provenance="other"),
        _recipe("gamma", provenance="target"),
        _recipe("delta", provenance="target"),
        _recipe("epsilon", provenance="other"),
    )
    database.insert_many(recipes)
    expected = tuple(sorted(recipes, key=lambda recipe: recipe.id))

    first = database.list_recipes_after(limit=2)
    second = database.list_recipes_after(limit=2, after_id=first[-1].id)
    third = database.list_recipes_after(limit=2, after_id=second[-1].id)

    assert first + second + third == expected
    target = tuple(recipe for recipe in expected if recipe.provenance == "target")
    target_first = database.list_recipes_after(limit=1, provenance="target")
    target_rest = database.list_recipes_after(
        limit=10,
        after_id=target_first[-1].id,
        provenance="target",
    )
    assert target_first + target_rest == target


def test_get_many_batches_large_lookup_and_preserves_input_semantics(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipes = (_recipe("first"), _recipe("second"), _recipe("third"))
    database.insert_many(recipes)
    missing_ids = tuple(
        compute_recipe_id(f"Missing recipe {index}", "result = None\n")
        for index in range(1_005)
    )
    requested_ids = (
        recipes[2].id,
        *missing_ids[:501],
        recipes[0].id,
        *missing_ids[501:],
        recipes[2].id,
    )
    expected_by_id = {recipe.id: recipe for recipe in recipes}

    result = database.get_many(recipe_id for recipe_id in requested_ids)

    assert result == tuple(expected_by_id.get(recipe_id) for recipe_id in requested_ids)
    assert database.get_many([]) == ()


def test_get_many_retries_transient_pool_lock(tmp_path, monkeypatch) -> None:
    database = RecipeDatabase(
        tmp_path / "recipes.db",
        max_retries=1,
        retry_delay_seconds=0,
    )
    recipe = _recipe()
    database.insert_many([recipe])
    real_pool = database._connection_pool()
    attempts = 0

    class FlakyPool:
        closed = False

        @contextmanager
        def transaction(self, *, write: bool = False):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise database_module.PoolBusyError("transient lock")
            with real_pool.transaction(write=write) as connection:
                yield connection

    monkeypatch.setattr(database, "_connection_pool", lambda: FlakyPool())
    monkeypatch.setattr(database_module.time, "sleep", lambda _delay: None)

    assert database.get_many([recipe.id]) == (recipe,)
    assert attempts == 2


def test_locked_write_retries_whole_batch_without_dropping_rows(tmp_path, monkeypatch) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(
        path,
        max_retries=2,
        retry_delay_seconds=0,
        connect_timeout_seconds=0,
    )
    database.initialize()
    locker = sqlite3.connect(path, timeout=0, isolation_level=None)
    locker.execute("BEGIN IMMEDIATE")
    sleeps = 0

    def release_after_first_retry(_delay: float) -> None:
        nonlocal sleeps
        sleeps += 1
        locker.commit()

    monkeypatch.setattr("recipe_library.database.time.sleep", release_after_first_retry)

    result = database.insert_many([_recipe(), _recipe("b")])
    locker.close()

    assert sleeps == 1
    assert result.inserted == 2
    assert database.count() == 2


def test_exhausted_lock_reports_busy_and_preserves_batch(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    database = RecipeDatabase(
        path,
        max_retries=1,
        retry_delay_seconds=0,
        connect_timeout_seconds=0,
    )
    database.initialize()
    locker = sqlite3.connect(path, timeout=0, isolation_level=None)
    locker.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(RecipeDatabaseBusy, match="1 retries"):
            database.insert_many([_recipe(), _recipe("b")])
    finally:
        locker.rollback()
        locker.close()

    assert database.count() == 0


def test_newer_database_version_fails_closed(tmp_path) -> None:
    path = tmp_path / "recipes.db"
    with sqlite3.connect(path) as connection:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")

    with pytest.raises(
        RecipeDatabaseSchemaError,
        match="newer than supported|migration ledger",
    ):
        RecipeDatabase(path).initialize()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"id": "not-a-hash"}, "SHA-256"),
        ({"parameter_schema": {"bad": float("nan")}}, "finite JSON"),
        ({"pass_count": -1}, "non-negative"),
        ({"tags": "bad\ud800tag"}, "UTF-8"),
        ({"provenance": "bad\udfffprovenance"}, "UTF-8"),
    ],
)
def test_ingested_recipe_rejects_invalid_storage_values(changes, message) -> None:
    with pytest.raises(ValueError, match=message):
        _recipe(**changes)


def test_ingested_recipe_rejects_identity_that_does_not_match_inputs() -> None:
    with pytest.raises(ValueError, match="intent_description \\+ source_code"):
        _recipe(id="a" * 64)


def test_insert_rechecks_identity_at_database_boundary(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipe = _recipe()
    object.__setattr__(recipe, "source_code", "result = 'mutated after construction'\n")

    with pytest.raises(ValueError, match="intent_description \\+ source_code"):
        database.insert_many([recipe])

    assert database.count() == 0


@pytest.mark.parametrize(
    "parameter_schema",
    [
        {"nested": {"value": "contains\x00nul"}},
        {"bad\x00key": "value"},
        {"nested": ["lone surrogate: \ud800"]},
        {"bad\udfffkey": "value"},
    ],
)
def test_parameter_schema_rejects_unbindable_text(parameter_schema) -> None:
    with pytest.raises(ValueError, match="NUL|UTF-8"):
        _recipe(parameter_schema=parameter_schema)


def test_insert_rechecks_parameter_schema_text_at_database_boundary(tmp_path) -> None:
    database = RecipeDatabase(tmp_path / "recipes.db")
    recipe = _recipe()
    recipe.parameter_schema["nested"] = {"bad": "\ud800"}

    with pytest.raises(ValueError, match="UTF-8"):
        database.insert_many([recipe])

    assert database.count() == 0
