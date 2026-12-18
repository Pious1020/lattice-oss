"""Compatibility tests for the Track 6 ingestion API on the shared pool."""

from __future__ import annotations

import concurrent.futures
import hashlib
import tempfile
import unittest

from recipe_library.database import IngestedRecipe, RecipeDatabase
from recipe_library.db import SQLiteConnectionPool, latest_schema_version, migration_status


class LegacyFacadeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self.path = f"{self._temporary_directory.name}/recipes.sqlite3"
        self.database = RecipeDatabase(self.path)

    def tearDown(self) -> None:
        self.database.close()
        self._temporary_directory.cleanup()

    @staticmethod
    def recipe() -> IngestedRecipe:
        intent_description = "legacy enclosure recipe"
        source_code = "result = build(params)"
        return IngestedRecipe(
            id=hashlib.sha256((intent_description + source_code).encode()).hexdigest(),
            intent_description=intent_description,
            tags="enclosure,default",
            parameter_schema={"length_mm": {"type": "number"}},
            source_code=source_code,
        )

    def test_legacy_crud_uses_latest_shared_schema_without_row_rewrite(self) -> None:
        self.database.initialize()
        result = self.database.insert_many((self.recipe(),))
        self.assertEqual((result.attempted, result.inserted, result.existing), (1, 1, 0))
        self.database.increment_counts(self.recipe().id, passed=True)
        self.database.increment_counts(self.recipe().id, passed=False)
        stored = self.database.get(self.recipe().id)
        self.assertIsNotNone(stored)
        self.assertEqual((stored.pass_count, stored.fail_count), (1, 1))
        self.assertEqual(self.database.count(), 1)
        self.assertEqual(self.database.list_recipes(), (stored,))

        self.database.close()
        with SQLiteConnectionPool(self.path) as pool:
            status = migration_status(pool)
            with pool.transaction() as connection:
                columns = tuple(
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(recipes)").fetchall()
                )
        self.assertEqual(status.current_version, latest_schema_version())
        self.assertEqual(
            columns,
            (
                "id",
                "intent_description",
                "tags",
                "parameter_schema",
                "source_code",
                "pass_count",
                "fail_count",
                "provenance",
            ),
        )

    def test_concurrent_counter_updates_have_no_lost_writes(self) -> None:
        self.database.insert_many((self.recipe(),))
        workers = 4
        writes_per_worker = 15

        def increment() -> None:
            for _ in range(writes_per_worker):
                self.database.increment_counts(self.recipe().id, passed=True)

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(increment) for _ in range(workers)]
            for future in futures:
                future.result(timeout=20.0)

        stored = self.database.get(self.recipe().id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.pass_count, workers * writes_per_worker)


if __name__ == "__main__":
    unittest.main()
