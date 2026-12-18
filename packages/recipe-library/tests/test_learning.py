"""Focused contract tests for the recipe feedback/learning loop."""

# ruff: noqa: SLF001 - concurrency tests intentionally exercise queue internals

from __future__ import annotations

import concurrent.futures
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import recipe_library.learning as learning
from recipe_library.hashing import sha256_bytes
from recipe_library.learning import (
    get_recipe_stats,
    get_retrievable_recipe_ids,
    record_run_result as _record_run_result,
)


def _verification_evidence(success: bool) -> dict[str, object]:
    measured_count = 3 if success else 4
    status = "verified_correct" if success else "verified_wrong"
    return {
        "proof_contract_version": "lattice.recipe-measured-proof/2",
        "brief": "Create a part with 3 radial blades.",
        "exact_inputs_sha256": "0" * 64,
        "facts_sha256": "1" * 64,
        "generation_id": "test-generation",
        "geometry_sha256": "2" * 64,
        "license_sha256": "3" * 64,
        "provenance_sha256": "4" * 64,
        "recipe_source_sha256": "5" * 64,
        "requires_geometry_evidence": True,
        "script_sha256": "6" * 64,
        "verdict": status,
        "verification_report": {
            "contract_version": "lattice.cad-verification/2",
            "status": "pass" if success else "fail",
            "iteration": 1,
            "max_iterations": 1,
            "required_feature_ids": ["whole_artifact"],
            "required_check_ids": ["radial_blade_pattern"],
            "rendered_views": [
                {
                    "view_id": view_id,
                    "media_type": "image/png",
                    "sha256": sha256_bytes(view_id.encode("ascii")),
                    "byte_count": 1,
                }
                for view_id in (
                    "iso",
                    "front",
                    "back",
                    "left",
                    "right",
                    "top",
                    "bottom",
                )
            ],
            "feature_inspections": [
                {"feature_id": "whole_artifact", "status": "pass", "note": "visible"}
            ],
            "measured_checks": [
                {
                    "check_id": "radial_blade_pattern",
                    "tool_id": "radial_blade_pattern",
                    "status": status,
                    "expected": {"blade_count": 3},
                    "actual": {"blade_count": measured_count},
                    "method": "test-kernel-measurement",
                    "message": "",
                    "failure_location_mm": None,
                }
            ],
            "missing_or_failed": ([] if success else ["check:radial_blade_pattern:verified_wrong"]),
            "model_usage": [
                {
                    "provider": "test",
                    "model_id": "test-vision",
                    "purpose": "vision_inspection",
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "input_usd_per_mtok": 0.0,
                    "output_usd_per_mtok": 0.0,
                    "usd": 0.0,
                }
            ],
            "total_cost_usd": 0.0,
        },
    }


def record_run_result(
    recipe_id: str,
    success: bool,
    validation_errors: list[str] | None = None,
    *,
    event_id: str | None = None,
) -> bool:
    if type(success) is not bool:
        return _record_run_result(  # type: ignore[arg-type]
            recipe_id,
            success,
            validation_errors,
            event_id=event_id,
        )
    return _record_run_result(
        recipe_id,
        _verification_evidence(success),
        validation_errors,
        event_id=event_id,
    )


class LearningLoopTests(unittest.TestCase):
    """Exercise the public learning API against an isolated SQLite store."""

    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary_directory.cleanup)
        self.db_path = os.path.join(self._temporary_directory.name, "recipes.sqlite3")
        self._environment = mock.patch.dict(
            os.environ,
            {"LATTICE_RECIPES_DB_PATH": self.db_path},
        )
        self._environment.start()
        self.addCleanup(self._environment.stop)

    def _stats(self, recipe_id: str) -> dict[str, object]:
        stats = get_recipe_stats(recipe_id)
        self.assertIsInstance(stats, dict)
        self.assertEqual(
            set(stats),
            {
                "recipe_id",
                "pass_count",
                "fail_count",
                "verified_pass_rate",
                "quarantined",
                "validation_errors",
            },
        )
        return stats

    def _assert_stats(
        self,
        recipe_id: str,
        *,
        pass_count: int,
        fail_count: int,
        pass_rate: float,
        quarantined: bool,
        validation_errors: list[str] | None = None,
    ) -> None:
        stats = self._stats(recipe_id)
        self.assertEqual(stats["recipe_id"], recipe_id)
        self.assertEqual(stats["pass_count"], pass_count)
        self.assertEqual(stats["fail_count"], fail_count)
        self.assertAlmostEqual(stats["verified_pass_rate"], pass_rate)
        self.assertIs(stats["quarantined"], quarantined)
        self.assertEqual(stats["validation_errors"], validation_errors or [])

    def test_caller_boolean_cannot_create_a_verified_statistic(self) -> None:
        self.assertIs(_record_run_result("self-certified", True), False)  # type: ignore[arg-type]
        self.assertIsNone(get_recipe_stats("self-certified"))

    def test_unbound_report_cannot_create_a_verified_statistic(self) -> None:
        evidence = _verification_evidence(True)
        evidence.pop("geometry_sha256")
        self.assertIs(_record_run_result("unbound-report", evidence), False)
        self.assertIsNone(get_recipe_stats("unbound-report"))

    def test_result_counters_rate_and_error_rows_are_exact(self) -> None:
        recipe_id = "recipe-with-errors"
        errors = ["missing expected output", "checksum mismatch"]

        self.assertIs(record_run_result(recipe_id, True), True)
        self.assertIs(record_run_result(recipe_id, False, errors), True)

        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=errors,
        )

        with sqlite3.connect(self.db_path) as connection:
            run_rows = connection.execute(
                """
                SELECT id, recipe_id, success, validation_errors
                FROM recipe_learning_run_results
                ORDER BY id
                """
            ).fetchall()
            error_rows = connection.execute(
                """
                SELECT id, run_result_id, recipe_id, error
                FROM recipe_learning_validation_errors
                ORDER BY id
                """
            ).fetchall()

        self.assertEqual(
            run_rows,
            [
                (1, recipe_id, 1, "[]"),
                (2, recipe_id, 0, json.dumps(errors)),
            ],
        )
        self.assertEqual(
            error_rows,
            [
                (1, 2, recipe_id, errors[0]),
                (2, 2, recipe_id, errors[1]),
            ],
        )

    def test_fail_count_must_be_strictly_greater_than_ten(self) -> None:
        recipe_id = "ten-failures"

        for _ in range(10):
            record_run_result(recipe_id, False, ["validation failed"])

        self._assert_stats(
            recipe_id,
            pass_count=0,
            fail_count=10,
            pass_rate=0.0,
            quarantined=False,
            validation_errors=["validation failed"],
        )
        self.assertIn(recipe_id, get_retrievable_recipe_ids())

        self.assertIs(
            record_run_result(recipe_id, False, ["eleventh failure"]),
            True,
        )

        self._assert_stats(
            recipe_id,
            pass_count=0,
            fail_count=11,
            pass_rate=0.0,
            quarantined=True,
            validation_errors=["eleventh failure"],
        )
        self.assertNotIn(recipe_id, get_retrievable_recipe_ids())

    def test_pass_rate_must_be_strictly_below_twenty_percent(self) -> None:
        recipe_id = "twenty-percent-boundary"

        for _ in range(3):
            record_run_result(recipe_id, True)
        for _ in range(11):
            record_run_result(recipe_id, False, ["failed"])

        self._assert_stats(
            recipe_id,
            pass_count=3,
            fail_count=11,
            pass_rate=3 / 14,
            quarantined=False,
            validation_errors=["failed"],
        )
        self.assertIn(recipe_id, get_retrievable_recipe_ids())

        self.assertIs(
            record_run_result(recipe_id, False, ["exactly twenty percent"]),
            True,
        )
        self._assert_stats(
            recipe_id,
            pass_count=3,
            fail_count=12,
            pass_rate=0.20,
            quarantined=False,
            validation_errors=["exactly twenty percent"],
        )
        self.assertIn(recipe_id, get_retrievable_recipe_ids())

        self.assertIs(
            record_run_result(recipe_id, False, ["below twenty percent"]),
            True,
        )
        self._assert_stats(
            recipe_id,
            pass_count=3,
            fail_count=13,
            pass_rate=3 / 16,
            quarantined=True,
            validation_errors=["below twenty percent"],
        )
        self.assertNotIn(recipe_id, get_retrievable_recipe_ids())

    def test_quarantine_is_sticky_and_excluded_from_retrieval(self) -> None:
        quarantined_id = "quarantined-recipe"
        healthy_id = "healthy-recipe"

        for _ in range(11):
            record_run_result(quarantined_id, False, ["failed"])
        record_run_result(healthy_id, True)

        self.assertTrue(self._stats(quarantined_id)["quarantined"])
        self.assertIn(healthy_id, get_retrievable_recipe_ids())
        self.assertNotIn(quarantined_id, get_retrievable_recipe_ids())

        for _ in range(100):
            record_run_result(quarantined_id, True)

        recovered_stats = self._stats(quarantined_id)
        self.assertGreater(recovered_stats["verified_pass_rate"], 0.20)
        self.assertIs(recovered_stats["quarantined"], True)
        self.assertNotIn(quarantined_id, get_retrievable_recipe_ids())

    def test_concurrent_updates_have_no_lock_errors_or_lost_results(self) -> None:
        recipe_id = "concurrently-updated-recipe"
        result_count = 240

        def save_result(index: int) -> None:
            success = index % 3 != 0
            errors = None if success else [f"failure-{index}"]
            committed = record_run_result(recipe_id, success, errors)
            if committed is not True:
                raise AssertionError(f"write {index} was not committed")

        with concurrent.futures.ThreadPoolExecutor(max_workers=24) as executor:
            futures = [
                executor.submit(save_result, index)
                for index in range(result_count)
            ]
            for future in futures:
                future.result()

        expected_failures = len(
            [index for index in range(result_count) if index % 3 == 0]
        )
        expected_passes = result_count - expected_failures
        stats = self._stats(recipe_id)
        self.assertEqual(stats["pass_count"], expected_passes)
        self.assertEqual(stats["fail_count"], expected_failures)
        self.assertAlmostEqual(
            stats["verified_pass_rate"],
            expected_passes / result_count,
        )

        with sqlite3.connect(self.db_path) as connection:
            run_count = connection.execute(
                "SELECT COUNT(*) FROM recipe_learning_run_results WHERE recipe_id = ?",
                (recipe_id,),
            ).fetchone()[0]
            error_count = connection.execute(
                "SELECT COUNT(*) FROM recipe_learning_validation_errors WHERE recipe_id = ?",
                (recipe_id,),
            ).fetchone()[0]
            run_columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(recipe_learning_run_results)"
                ).fetchall()
            }
            event_ids = (
                [
                    row[0]
                    for row in connection.execute(
                        """
                        SELECT event_id
                        FROM recipe_learning_run_results
                        WHERE recipe_id = ?
                        ORDER BY id
                        """,
                        (recipe_id,),
                    ).fetchall()
                ]
                if "event_id" in run_columns
                else None
            )

        self.assertEqual(run_count, result_count)
        self.assertEqual(error_count, expected_failures)
        if event_ids is not None:
            self.assertEqual(len(event_ids), result_count)
            self.assertTrue(
                all(
                    isinstance(event_id, str) and event_id
                    for event_id in event_ids
                )
            )
            self.assertEqual(len(set(event_ids)), result_count)

    def test_stable_event_id_makes_caller_retries_idempotent(self) -> None:
        event_id = "run-final-version-001"
        self.assertIs(
            record_run_result("idempotent-recipe", True, event_id=event_id),
            True,
        )
        self.assertIs(
            record_run_result("idempotent-recipe", True, event_id=event_id),
            True,
        )
        self.assertIs(
            record_run_result("idempotent-recipe", False, event_id=event_id),
            False,
        )

        self._assert_stats(
            "idempotent-recipe",
            pass_count=1,
            fail_count=0,
            pass_rate=1.0,
            quarantined=False,
        )
        with sqlite3.connect(self.db_path) as connection:
            event_count = connection.execute(
                """
                SELECT COUNT(*)
                FROM recipe_learning_run_results
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()[0]
        self.assertEqual(event_count, 1)

    def test_queued_write_is_cancelled_before_it_can_start(self) -> None:
        ready = threading.Event()
        release = threading.Event()
        original_write = learning._write_result

        def delayed_write(
            connection: sqlite3.Connection,
            request: learning._WriteRequest,
        ) -> None:
            ready.set()
            release.wait(1.0)
            original_write(connection, request)

        with (
            mock.patch.object(learning, "_write_result", delayed_write),
            concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor,
        ):
            future = executor.submit(
                record_run_result,
                "blocking-recipe",
                True,
            )
            self.assertTrue(ready.wait(1.0))
            try:
                with mock.patch.object(
                    learning,
                    "_QUEUE_START_TIMEOUT_SECONDS",
                    0.01,
                ):
                    self.assertIs(
                        record_run_result(
                            "cancelled-recipe",
                            False,
                            ["failed"],
                        ),
                        False,
                    )
            finally:
                release.set()
            self.assertIs(future.result(timeout=1.0), True)

        self.assertTrue(learning.drain_learning_writes())
        self.assertIsNone(get_recipe_stats("cancelled-recipe"))
        self._assert_stats(
            "blocking-recipe",
            pass_count=1,
            fail_count=0,
            pass_rate=1.0,
            quarantined=False,
        )

    def test_started_write_waits_for_commit_resolution(self) -> None:
        entered_commit = threading.Event()
        release_commit = threading.Event()
        original_write = learning._write_result

        def held_write(
            connection: sqlite3.Connection,
            request: learning._WriteRequest,
        ) -> None:
            entered_commit.set()
            release_commit.wait(1.0)
            original_write(connection, request)

        with (
            mock.patch.object(
                learning,
                "_ACKNOWLEDGEMENT_TIMEOUT_SECONDS",
                0.01,
            ),
            mock.patch.object(learning, "_write_result", held_write),
            concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor,
        ):
            future = executor.submit(
                record_run_result,
                "committed-recipe",
                True,
            )
            self.assertTrue(entered_commit.wait(1.0))
            try:
                time.sleep(0.03)
                self.assertFalse(future.done())
            finally:
                release_commit.set()
            self.assertIs(future.result(timeout=1.0), True)

        self._assert_stats(
            "committed-recipe",
            pass_count=1,
            fail_count=0,
            pass_rate=1.0,
            quarantined=False,
        )

    def test_stats_are_isolated_from_future_recipes_table_key_variants(self) -> None:
        for key_column in ("id", "recipe_id"):
            with self.subTest(key_column=key_column):
                db_path = os.path.join(
                    self._temporary_directory.name,
                    f"recipes-{key_column}.sqlite3",
                )
                recipe_id = f"future-schema-{key_column}"
                quarantined_id = f"future-schema-quarantined-{key_column}"
                never_run_id = f"future-schema-never-run-{key_column}"
                with sqlite3.connect(db_path) as connection:
                    connection.execute(
                        f"""
                        CREATE TABLE recipes (
                            {key_column} TEXT PRIMARY KEY,
                            pass_count INTEGER NOT NULL DEFAULT 0,
                            fail_count INTEGER NOT NULL DEFAULT 0,
                            verified_pass_rate REAL NOT NULL DEFAULT 0,
                            quarantined INTEGER NOT NULL DEFAULT 0
                        )
                        """
                    )
                    connection.execute(
                        f"INSERT INTO recipes ({key_column}) VALUES (?)",
                        (recipe_id,),
                    )
                    connection.execute(
                        f"INSERT INTO recipes ({key_column}) VALUES (?)",
                        (never_run_id,),
                    )
                    connection.execute(
                        f"""
                        INSERT INTO recipes (
                            {key_column},
                            pass_count,
                            fail_count,
                            verified_pass_rate,
                            quarantined
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (quarantined_id, 0, 11, 0.0, 1),
                    )

                with mock.patch.dict(
                    os.environ,
                    {"LATTICE_RECIPES_DB_PATH": db_path},
                ):
                    self.assertIs(record_run_result(recipe_id, True), True)
                    self.assertIs(
                        record_run_result(recipe_id, False, ["failed"]),
                        True,
                    )
                    retrievable = get_retrievable_recipe_ids()

                with sqlite3.connect(db_path) as connection:
                    mirrored = connection.execute(
                        f"""
                        SELECT pass_count, fail_count, verified_pass_rate, quarantined
                        FROM recipes
                        WHERE {key_column} = ?
                        """,
                        (recipe_id,),
                    ).fetchone()

                self.assertEqual(mirrored[:2], (0, 0))
                self.assertAlmostEqual(mirrored[2], 0.0)
                self.assertEqual(mirrored[3], 0)
                self.assertIn(recipe_id, retrievable)
                self.assertIn(never_run_id, retrievable)
                self.assertNotIn(quarantined_id, retrievable)

    def test_nocase_recipe_store_updates_only_exact_identifier(self) -> None:
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE TABLE recipes (
                    id TEXT COLLATE NOCASE,
                    pass_count INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    verified_pass_rate REAL NOT NULL DEFAULT 0,
                    quarantined INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipes VALUES (?, ?, ?, ?, ?)",
                [
                    ("CaseRecipe", 10, 1, 10 / 11, 0),
                    ("caserecipe", 2, 3, 2 / 5, 0),
                ],
            )

        self.assertIs(record_run_result("caserecipe", True), True)

        with sqlite3.connect(self.db_path) as connection:
            mirrored = connection.execute(
                """
                SELECT id, pass_count, fail_count
                FROM recipes
                ORDER BY id COLLATE BINARY
                """
            ).fetchall()

        self.assertEqual(
            mirrored,
            [("CaseRecipe", 10, 1), ("caserecipe", 2, 3)],
        )
        self._assert_stats(
            "caserecipe",
            pass_count=3,
            fail_count=3,
            pass_rate=0.5,
            quarantined=False,
        )

    def test_dual_key_store_uses_the_identifier_that_matches_stats(self) -> None:
        db_path = os.path.join(
            self._temporary_directory.name,
            "recipes-dual-key.sqlite3",
        )
        healthy_id = "canonical-healthy"
        quarantined_id = "canonical-quarantined"
        with sqlite3.connect(db_path) as connection:
            connection.execute(
                """
                CREATE TABLE recipes (
                    id TEXT PRIMARY KEY,
                    recipe_id TEXT,
                    quarantined INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipes (id, recipe_id) VALUES (?, ?)",
                [
                    (healthy_id, "healthy-alias"),
                    (quarantined_id, "quarantined-alias"),
                ],
            )

        with mock.patch.dict(
            os.environ,
            {"LATTICE_RECIPES_DB_PATH": db_path},
        ):
            self.assertIs(record_run_result(healthy_id, True), True)
            for _ in range(11):
                self.assertIs(
                    record_run_result(quarantined_id, False, ["failed"]),
                    True,
                )
            retrievable = get_retrievable_recipe_ids()

        self.assertIn(healthy_id, retrievable)
        self.assertNotIn("healthy-alias", retrievable)
        self.assertNotIn(quarantined_id, retrievable)
        self.assertNotIn("quarantined-alias", retrievable)

    def test_outcome_history_is_database_enforced_immutable(self) -> None:
        recipe_id = "immutable-history"
        self.assertIs(
            record_run_result(recipe_id, False, ["exact failure"]),
            True,
        )

        blocked_statements = [
            "UPDATE recipe_learning_run_results SET success = 1",
            "DELETE FROM recipe_learning_run_results",
            """
            INSERT OR REPLACE INTO recipe_learning_run_results
                (id, event_id, recipe_id, success, validation_errors, recorded_at)
            SELECT id, event_id, recipe_id, success, validation_errors, recorded_at
            FROM recipe_learning_run_results
            """,
            "UPDATE recipe_learning_validation_errors SET error = 'changed'",
            "DELETE FROM recipe_learning_validation_errors",
            """
            INSERT OR REPLACE INTO recipe_learning_validation_errors
                (id, run_result_id, recipe_id, error, recorded_at)
            SELECT id, run_result_id, recipe_id, error, recorded_at
            FROM recipe_learning_validation_errors
            """,
        ]
        with sqlite3.connect(self.db_path) as connection:
            for statement in blocked_statements:
                with self.subTest(statement=statement):
                    with self.assertRaises(sqlite3.IntegrityError):
                        connection.execute(statement)
                    connection.rollback()
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """
                    INSERT INTO recipe_learning_validation_errors (
                        id,
                        run_result_id,
                        recipe_id,
                        error,
                        recorded_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (2, 1, "different-recipe", "mismatched", "now"),
                )
            connection.rollback()
            run_count = connection.execute(
                "SELECT COUNT(*) FROM recipe_learning_run_results"
            ).fetchone()[0]
            error_count = connection.execute(
                "SELECT COUNT(*) FROM recipe_learning_validation_errors"
            ).fetchone()[0]

        self.assertEqual(run_count, 1)
        self.assertEqual(error_count, 1)

    def test_current_schema_marker_does_not_skip_structural_repair(self) -> None:
        recipe_id = "repair-structure"
        self.assertIs(record_run_result(recipe_id, True), True)
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("DROP INDEX uq_recipe_learning_run_results_event_id")
            connection.execute(
                """
                CREATE UNIQUE INDEX uq_recipe_learning_run_results_event_id
                ON recipe_learning_run_results(event_id COLLATE NOCASE DESC)
                """
            )
            connection.execute("DROP TRIGGER trg_recipe_learning_run_results_no_delete")
            connection.execute(
                """
                CREATE TRIGGER trg_recipe_learning_run_results_no_delete
                BEFORE DELETE ON recipe_learning_run_results
                BEGIN
                    SELECT 1;
                END
                """
            )

        self.assertIs(record_run_result(recipe_id, False, ["failed"]), True)

        with sqlite3.connect(self.db_path) as connection:
            matching_index = next(
                row
                for row in connection.execute(
                    "PRAGMA index_list(recipe_learning_run_results)"
                ).fetchall()
                if row[1] == "uq_recipe_learning_run_results_event_id"
            )
            index_columns = connection.execute(
                "PRAGMA index_xinfo(uq_recipe_learning_run_results_event_id)"
            ).fetchall()
            trigger_sql = connection.execute(
                """
                SELECT sql FROM sqlite_master
                WHERE type = 'trigger'
                  AND name = 'trg_recipe_learning_run_results_no_delete'
                """
            ).fetchone()[0]
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("DELETE FROM recipe_learning_run_results")

        self.assertEqual(matching_index[2], 1)
        key_columns = [row for row in index_columns if row[5]]
        self.assertEqual([row[2] for row in key_columns], ["event_id"])
        self.assertEqual([row[3] for row in key_columns], [0])
        self.assertEqual([row[4] for row in key_columns], ["BINARY"])
        self.assertIn("RAISE(ABORT", trigger_sql)
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["failed"],
        )

    def test_unexpected_unique_index_alone_forces_rebuild(self) -> None:
        recipe_id = "repair-extra-unique"
        self.assertIs(record_run_result(recipe_id, True), True)
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE UNIQUE INDEX unexpected_unique_recipe_id
                ON recipe_learning_run_results(recipe_id COLLATE NOCASE)
                """
            )

        self.assertIs(record_run_result(recipe_id, False, ["failed"]), True)

        with sqlite3.connect(self.db_path) as connection:
            unexpected_index = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'index'
                  AND name = 'unexpected_unique_recipe_id'
                """
            ).fetchone()

        self.assertIsNone(unexpected_index)
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["failed"],
        )

    def test_unexpected_trigger_alone_forces_rebuild(self) -> None:
        recipe_id = "repair-extra-trigger"
        self.assertIs(record_run_result(recipe_id, True), True)
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE TRIGGER unexpected_blocking_trigger
                BEFORE INSERT ON recipe_learning_run_results
                BEGIN
                    SELECT RAISE(ABORT, 'unexpected legacy trigger');
                END
                """
            )

        self.assertIs(record_run_result(recipe_id, False, ["failed"]), True)

        with sqlite3.connect(self.db_path) as connection:
            unexpected_trigger = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'trigger'
                  AND name = 'unexpected_blocking_trigger'
                """
            ).fetchone()

        self.assertIsNone(unexpected_trigger)
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["failed"],
        )

    def test_current_marker_with_noncanonical_table_ddl_is_rebuilt(self) -> None:
        recipe_id = "repair-table-ddl"
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(learning._META_TABLE_SQL)
            connection.execute(
                learning._TABLE_SQL["recipe_learning_stats"].replace(
                    "recipe_id TEXT PRIMARY KEY",
                    "recipe_id TEXT COLLATE NOCASE PRIMARY KEY",
                )
            )
            connection.execute(learning._TABLE_SQL["recipe_learning_run_results"])
            connection.execute(
                learning._TABLE_SQL["recipe_learning_validation_errors"]
            )
            for sql in learning._INDEX_SQL:
                connection.execute(sql)
            for sql in learning._TRIGGER_SQL.values():
                connection.execute(sql)
            connection.execute(
                "INSERT INTO recipe_learning_meta VALUES ('schema_version', ?)",
                (learning._SCHEMA_VERSION,),
            )

        self.assertIs(record_run_result(recipe_id, True), True)

        with sqlite3.connect(self.db_path) as connection:
            table_sql = connection.execute(
                """
                SELECT sql FROM sqlite_master
                WHERE type = 'table' AND name = 'recipe_learning_stats'
                """
            ).fetchone()[0]

        self.assertEqual(
            learning._normalize_sql(table_sql),
            learning._normalize_sql(learning._TABLE_SQL["recipe_learning_stats"]),
        )
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=0,
            pass_rate=1.0,
            quarantined=False,
        )

    def test_views_using_legacy_learning_names_are_preserved(self) -> None:
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE VIEW recipe_stats AS
                SELECT '' AS recipe_id,
                       0 AS pass_count,
                       0 AS fail_count,
                       0.0 AS verified_pass_rate,
                       0 AS quarantined,
                       '' AS updated_at
                """
            )
            connection.execute(
                """
                CREATE VIEW recipe_run_results AS
                SELECT 0 AS id,
                       '' AS event_id,
                       '' AS recipe_id,
                       0 AS success,
                       '[]' AS validation_errors,
                       '' AS recorded_at
                """
            )
            connection.execute(
                """
                CREATE VIEW recipe_validation_errors AS
                SELECT 0 AS id,
                       0 AS run_result_id,
                       '' AS recipe_id,
                       '' AS error,
                       '' AS recorded_at
                """
            )

        self.assertIs(record_run_result("view-repair", True), True)

        with sqlite3.connect(self.db_path) as connection:
            object_types = dict(
                connection.execute(
                    """
                    SELECT name, type
                    FROM sqlite_master
                    WHERE name IN (
                        'recipe_stats',
                        'recipe_run_results',
                        'recipe_validation_errors'
                    )
                    """
                ).fetchall()
            )

        self.assertEqual(
            object_types,
            {
                "recipe_stats": "view",
                "recipe_run_results": "view",
                "recipe_validation_errors": "view",
            },
        )
        self._assert_stats(
            "view-repair",
            pass_count=1,
            fail_count=0,
            pass_rate=1.0,
            quarantined=False,
        )

    def test_case_varied_legacy_identifiers_are_canonicalized(self) -> None:
        recipe_id = "case-varied-schema"
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE TABLE Recipe_Stats (
                    Recipe_ID TEXT,
                    Pass_Count INTEGER,
                    Fail_Count INTEGER,
                    Quarantined INTEGER,
                    Updated_At TEXT
                )
                """
            )
            connection.execute(
                "INSERT INTO Recipe_Stats VALUES (?, ?, ?, ?, ?)",
                (recipe_id, 2, 3, 0, "old"),
            )
            connection.execute(
                """
                CREATE TABLE Recipe_Run_Results (
                    ID TEXT,
                    Event_ID TEXT,
                    Recipe_ID TEXT,
                    Success INTEGER,
                    Validation_Errors TEXT,
                    Recorded_At TEXT
                )
                """
            )
            connection.execute(
                "INSERT INTO Recipe_Run_Results VALUES (?, ?, ?, ?, ?, ?)",
                ("old", "old-event", recipe_id, 0, '["old"]', "old"),
            )
            connection.execute(
                """
                CREATE TABLE Recipe_Validation_Errors (
                    ID TEXT,
                    Run_Result_ID TEXT,
                    Recipe_ID TEXT,
                    Error TEXT,
                    Recorded_At TEXT
                )
                """
            )
            connection.execute(
                """
                INSERT INTO Recipe_Validation_Errors
                VALUES (?, ?, ?, ?, ?)
                """,
                ("old", "old", recipe_id, "old", "old"),
            )

        self.assertIs(record_run_result(recipe_id, True), True)

        with sqlite3.connect(self.db_path) as connection:
            canonical_names = {
                row[0]
                for row in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_master
                    WHERE type = 'table'
                      AND name COLLATE NOCASE IN (
                          'recipe_learning_stats',
                          'recipe_learning_run_results',
                          'recipe_learning_validation_errors'
                      )
                    """
                ).fetchall()
            }

        self.assertEqual(
            canonical_names,
            {
                "recipe_learning_stats",
                "recipe_learning_run_results",
                "recipe_learning_validation_errors",
            },
        )
        self._assert_stats(
            recipe_id,
            pass_count=3,
            fail_count=3,
            pass_rate=0.5,
            quarantined=False,
        )

    def test_recipes_table_missing_metric_columns_stays_isolated(self) -> None:
        for key_column in ("id", "recipe_id"):
            with self.subTest(key_column=key_column):
                db_path = os.path.join(
                    self._temporary_directory.name,
                    f"recipes-migration-{key_column}.sqlite3",
                )
                recipe_id = f"migration-{key_column}"
                with sqlite3.connect(db_path) as connection:
                    connection.execute(
                        f"CREATE TABLE recipes ({key_column} TEXT PRIMARY KEY)"
                    )
                    connection.execute(
                        f"INSERT INTO recipes ({key_column}) VALUES (?)",
                        (recipe_id,),
                    )

                with mock.patch.dict(
                    os.environ,
                    {"LATTICE_RECIPES_DB_PATH": db_path},
                ):
                    self.assertIs(
                        record_run_result(recipe_id, False, ["first failure"]),
                        True,
                    )
                    stats = get_recipe_stats(recipe_id)

                with sqlite3.connect(db_path) as connection:
                    columns = {
                        row[1]
                        for row in connection.execute(
                            "PRAGMA table_info(recipes)"
                        ).fetchall()
                    }
                self.assertEqual(columns, {key_column})
                self.assertIsInstance(stats, dict)
                self.assertEqual(stats["pass_count"], 0)
                self.assertEqual(stats["fail_count"], 1)

    def test_legacy_learning_rows_are_aggregated_cast_and_remapped(self) -> None:
        db_path = os.path.join(
            self._temporary_directory.name,
            "legacy-learning.sqlite3",
        )
        recipe_id = "legacy-recipe"
        with sqlite3.connect(db_path) as connection:
            connection.execute(
                """
                CREATE TABLE recipe_stats (
                    recipe_id TEXT COLLATE NOCASE,
                    pass_count TEXT,
                    fail_count TEXT,
                    quarantined TEXT,
                    updated_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_stats VALUES (?, ?, ?, ?, ?)",
                [
                    (recipe_id, "2", "3", "0", "2026-01-01T00:00:00Z"),
                    (recipe_id, "4", "5", "-1", "2026-01-02T00:00:00Z"),
                    ("", "1", "2", "0", "2026-01-03T00:00:00Z"),
                    ("", "3", "4", "0", "2026-01-04T00:00:00Z"),
                    ("CaseRecipe", "1", "0", "0", "2026-01-05T00:00:00Z"),
                    ("caserecipe", "2", "1", "0", "2026-01-06T00:00:00Z"),
                ],
            )
            connection.execute(
                """
                CREATE TABLE recipe_run_results (
                    id TEXT,
                    event_id TEXT COLLATE NOCASE,
                    recipe_id TEXT,
                    success TEXT,
                    validation_errors TEXT,
                    recorded_at TEXT,
                    UNIQUE(recorded_at)
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_run_results VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        "legacy-run",
                        "legacy-event-a",
                        recipe_id,
                        "0",
                        json.dumps(["old failure"], indent=2),
                        None,
                    ),
                    (
                        "legacy-run",
                        "legacy-event-b",
                        "legacy-recipe-b",
                        "0",
                        json.dumps(["other failure"]),
                        None,
                    ),
                    (
                        "case-run-a",
                        "CaseEvent",
                        "CaseRecipe",
                        "-1",
                        "[]",
                        "2026-01-02T00:00:00Z",
                    ),
                    (
                        "case-run-b",
                        "caseevent",
                        "caserecipe",
                        "1",
                        "[]",
                        "2026-01-03T00:00:00Z",
                    ),
                ],
            )
            connection.execute(
                """
                CREATE UNIQUE INDEX legacy_unique_event_recipe
                ON recipe_run_results(event_id, recipe_id)
                """
            )
            connection.execute(
                """
                CREATE TABLE recipe_validation_errors (
                    id TEXT,
                    run_result_id TEXT,
                    recipe_id TEXT,
                    error TEXT,
                    recorded_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_validation_errors VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        "legacy-error-a",
                        "legacy-run",
                        recipe_id,
                        "old failure",
                        "2026-01-01T00:00:00Z",
                    ),
                    (
                        "legacy-error-b",
                        "legacy-run",
                        "legacy-recipe-b",
                        "other failure",
                        "2026-01-01T00:00:00Z",
                    ),
                ],
            )

        with mock.patch.dict(
            os.environ,
            {"LATTICE_RECIPES_DB_PATH": db_path},
        ):
            self.assertIs(
                record_run_result(
                    recipe_id,
                    False,
                    ["old failure"],
                    event_id="legacy-event-a",
                ),
                True,
            )
            self.assertIs(record_run_result(recipe_id, True), True)
            self.assertIs(
                record_run_result(
                    "CaseRecipe",
                    True,
                    event_id="CaseEvent",
                ),
                True,
            )
            self.assertIs(
                record_run_result(
                    "caserecipe",
                    True,
                    event_id="caseevent",
                ),
                True,
            )
            stats = get_recipe_stats(recipe_id)

        self.assertIsInstance(stats, dict)
        self.assertEqual(stats["pass_count"], 7)
        self.assertEqual(stats["fail_count"], 8)
        self.assertAlmostEqual(stats["verified_pass_rate"], 7 / 15)
        self.assertIs(stats["quarantined"], True)
        self.assertEqual(stats["validation_errors"], [])

        with sqlite3.connect(db_path) as connection:
            stats_rows = connection.execute(
                "SELECT COUNT(*) FROM recipe_learning_stats WHERE recipe_id = ?",
                (recipe_id,),
            ).fetchone()[0]
            joined_errors = connection.execute(
                """
                SELECT COUNT(*)
                FROM recipe_learning_validation_errors AS errors
                JOIN recipe_learning_run_results AS results
                  ON results.id = errors.run_result_id
                WHERE errors.recipe_id = ?
                """,
                (recipe_id,),
            ).fetchone()[0]
            mismatched_errors = connection.execute(
                """
                SELECT COUNT(*)
                FROM recipe_learning_validation_errors AS errors
                JOIN recipe_learning_run_results AS results
                  ON results.id = errors.run_result_id
                WHERE results.recipe_id != errors.recipe_id
                """
            ).fetchone()[0]
            other_joined_errors = connection.execute(
                """
                SELECT COUNT(*)
                FROM recipe_learning_validation_errors AS errors
                JOIN recipe_learning_run_results AS results
                  ON results.id = errors.run_result_id
                WHERE errors.recipe_id = 'legacy-recipe-b'
                  AND results.recipe_id = errors.recipe_id
                """
            ).fetchone()[0]
            anonymous_counts = connection.execute(
                """
                SELECT pass_count, fail_count
                FROM recipe_learning_stats
                WHERE recipe_id LIKE 'legacy-recipe-%'
                ORDER BY pass_count
                """
            ).fetchall()
            case_counts = connection.execute(
                """
                SELECT recipe_id, pass_count, fail_count
                FROM recipe_learning_stats
                WHERE recipe_id IN ('CaseRecipe', 'caserecipe')
                ORDER BY recipe_id COLLATE BINARY
                """
            ).fetchall()
            canonical_table_sql = dict(
                connection.execute(
                    """
                    SELECT name, sql
                    FROM sqlite_master
                    WHERE type = 'table'
                      AND name IN (
                          'recipe_learning_stats',
                          'recipe_learning_run_results',
                          'recipe_learning_validation_errors'
                      )
                    """
                ).fetchall()
            )
            legacy_index = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'index' AND name = 'legacy_unique_event_recipe'
                """
            ).fetchone()

        self.assertEqual(stats_rows, 1)
        self.assertEqual(joined_errors, 1)
        self.assertEqual(other_joined_errors, 1)
        self.assertEqual(mismatched_errors, 0)
        self.assertEqual(anonymous_counts, [(1, 2), (3, 4)])
        self.assertEqual(
            case_counts,
            [("CaseRecipe", 1, 0), ("caserecipe", 2, 1)],
        )
        self.assertIsNone(legacy_index)
        for table, expected_sql in learning._TABLE_SQL.items():
            with self.subTest(table=table):
                self.assertEqual(
                    learning._normalize_sql(canonical_table_sql[table]),
                    learning._normalize_sql(expected_sql),
                )

    def test_without_rowid_legacy_tables_are_canonicalized(self) -> None:
        db_path = os.path.join(
            self._temporary_directory.name,
            "without-rowid-legacy.sqlite3",
        )
        recipe_id = "without-rowid-recipe"
        with sqlite3.connect(db_path) as connection:
            connection.execute(
                """
                CREATE TABLE recipe_stats (
                    recipe_id TEXT,
                    shard TEXT,
                    pass_count TEXT,
                    fail_count TEXT,
                    quarantined TEXT,
                    updated_at TEXT,
                    PRIMARY KEY (recipe_id, shard)
                ) WITHOUT ROWID
                """
            )
            connection.executemany(
                "INSERT INTO recipe_stats VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (recipe_id, "a", "2", "3", "0", "old-a"),
                    (recipe_id, "b", "4", "5", "0", "old-b"),
                ],
            )
            connection.execute(
                """
                CREATE TABLE recipe_run_results (
                    id TEXT PRIMARY KEY,
                    event_id TEXT,
                    recipe_id TEXT,
                    success TEXT,
                    validation_errors TEXT,
                    recorded_at TEXT
                ) WITHOUT ROWID
                """
            )
            connection.execute(
                "INSERT INTO recipe_run_results VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "legacy-run-id",
                    "without-rowid-event",
                    recipe_id,
                    "0",
                    '["old failure"]',
                    "old",
                ),
            )
            connection.execute(
                """
                CREATE TABLE recipe_validation_errors (
                    id TEXT PRIMARY KEY,
                    run_result_id TEXT,
                    recipe_id TEXT,
                    error TEXT,
                    recorded_at TEXT,
                    FOREIGN KEY (run_result_id)
                        REFERENCES recipe_run_results(id)
                ) WITHOUT ROWID
                """
            )
            connection.execute(
                "INSERT INTO recipe_validation_errors VALUES (?, ?, ?, ?, ?)",
                (
                    "legacy-error-id",
                    "legacy-run-id",
                    recipe_id,
                    "old failure",
                    "old",
                ),
            )

        with mock.patch.dict(
            os.environ,
            {"LATTICE_RECIPES_DB_PATH": db_path},
        ):
            self.assertIs(
                record_run_result(
                    recipe_id,
                    False,
                    ["old failure"],
                    event_id="without-rowid-event",
                ),
                True,
            )
            self.assertIs(record_run_result(recipe_id, True), True)
            stats = get_recipe_stats(recipe_id)

        self.assertIsInstance(stats, dict)
        self.assertEqual(stats["pass_count"], 7)
        self.assertEqual(stats["fail_count"], 8)
        self.assertEqual(stats["validation_errors"], [])
        with sqlite3.connect(db_path) as connection:
            table_sql = dict(
                connection.execute(
                    """
                    SELECT name, sql
                    FROM sqlite_master
                    WHERE type = 'table'
                      AND name IN (
                          'recipe_learning_stats',
                          'recipe_learning_run_results',
                          'recipe_learning_validation_errors'
                      )
                    """
                ).fetchall()
            )
            joined_errors = connection.execute(
                """
                SELECT COUNT(*)
                FROM recipe_learning_validation_errors AS errors
                JOIN recipe_learning_run_results AS results
                  ON results.id = errors.run_result_id
                 AND results.recipe_id = errors.recipe_id
                """
            ).fetchone()[0]

        self.assertEqual(joined_errors, 1)
        for table, expected_sql in learning._TABLE_SQL.items():
            with self.subTest(table=table):
                self.assertEqual(
                    learning._normalize_sql(table_sql[table]),
                    learning._normalize_sql(expected_sql),
                )

    def test_storage_distinct_legacy_parent_ids_keep_error_ownership(self) -> None:
        recipe_id = "storage-distinct-ids"
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE TABLE recipe_stats (
                    recipe_id TEXT,
                    pass_count INTEGER,
                    fail_count INTEGER,
                    quarantined INTEGER,
                    updated_at TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE recipe_run_results (
                    id,
                    event_id TEXT,
                    recipe_id TEXT,
                    success INTEGER,
                    validation_errors TEXT,
                    recorded_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_run_results VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        1,
                        "integer-id-event",
                        recipe_id,
                        0,
                        '["integer-id-error"]',
                        "a",
                    ),
                    (
                        "1",
                        "text-id-event",
                        recipe_id,
                        0,
                        '["text-id-error"]',
                        "b",
                    ),
                ],
            )
            connection.execute(
                """
                CREATE TABLE recipe_validation_errors (
                    id TEXT,
                    run_result_id,
                    recipe_id TEXT,
                    error TEXT,
                    recorded_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_validation_errors VALUES (?, ?, ?, ?, ?)",
                [
                    ("a", 1, recipe_id, "integer-id-error", "a"),
                    ("b", "1", recipe_id, "text-id-error", "b"),
                ],
            )

        self.assertIs(record_run_result(recipe_id, True), True)

        with sqlite3.connect(self.db_path) as connection:
            ownership = connection.execute(
                """
                SELECT results.event_id, errors.error
                FROM recipe_learning_validation_errors AS errors
                JOIN recipe_learning_run_results AS results
                  ON results.id = errors.run_result_id
                 AND results.recipe_id = errors.recipe_id
                ORDER BY results.event_id
                """
            ).fetchall()

        self.assertEqual(
            ownership,
            [
                ("integer-id-event", "integer-id-error"),
                ("text-id-event", "text-id-error"),
            ],
        )
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=0,
            pass_rate=1.0,
            quarantined=False,
        )

    def test_malformed_meta_table_is_rebuilt_before_version_lookup(self) -> None:
        variants = ("missing-value", "duplicate-key")
        for variant in variants:
            with self.subTest(variant=variant):
                db_path = os.path.join(
                    self._temporary_directory.name,
                    f"malformed-meta-{variant}.sqlite3",
                )
                with sqlite3.connect(db_path) as connection:
                    if variant == "missing-value":
                        connection.execute(
                            "CREATE TABLE recipe_learning_meta (key TEXT)"
                        )
                        connection.execute(
                            "INSERT INTO recipe_learning_meta VALUES ('old')"
                        )
                    else:
                        connection.execute(
                            """
                            CREATE TABLE recipe_learning_meta (
                                key TEXT,
                                value TEXT
                            )
                            """
                        )
                        connection.executemany(
                            "INSERT INTO recipe_learning_meta VALUES (?, ?)",
                            [
                                ("schema_version", "old-a"),
                                ("schema_version", "old-b"),
                            ],
                        )

                with mock.patch.dict(
                    os.environ,
                    {"LATTICE_RECIPES_DB_PATH": db_path},
                ):
                    self.assertIs(record_run_result("meta-repair", True), True)

                with sqlite3.connect(db_path) as connection:
                    table_info = {
                        row[1]: row
                        for row in connection.execute(
                            "PRAGMA table_info(recipe_learning_meta)"
                        ).fetchall()
                    }
                    version_rows = connection.execute(
                        """
                        SELECT value
                        FROM recipe_learning_meta
                        WHERE key = 'schema_version'
                        """
                    ).fetchall()
                    table_sql = connection.execute(
                        """
                        SELECT sql FROM sqlite_master
                        WHERE type = 'table'
                          AND name = 'recipe_learning_meta'
                        """
                    ).fetchone()[0]

                self.assertEqual(set(table_info), {"key", "value"})
                self.assertEqual(table_info["key"][5], 1)
                self.assertEqual(table_info["value"][3], 1)
                self.assertEqual(version_rows, [(learning._SCHEMA_VERSION,)])
                self.assertEqual(
                    learning._normalize_sql(table_sql),
                    learning._normalize_sql(learning._META_TABLE_SQL),
                )

    def test_duplicate_current_version_meta_rows_cannot_skip_repair(self) -> None:
        recipe_id = "duplicate-current-meta"
        self.assertIs(record_run_result(recipe_id, True), True)
        with sqlite3.connect(self.db_path) as connection:
            connection.execute("DROP TABLE recipe_learning_meta")
            connection.execute(
                "CREATE TABLE recipe_learning_meta (key TEXT, value TEXT)"
            )
            connection.executemany(
                "INSERT INTO recipe_learning_meta VALUES (?, ?)",
                [
                    ("schema_version", learning._SCHEMA_VERSION),
                    ("schema_version", learning._SCHEMA_VERSION),
                ],
            )

        self.assertIs(record_run_result(recipe_id, False, ["failed"]), True)

        with sqlite3.connect(self.db_path) as connection:
            version_rows = connection.execute(
                """
                SELECT value
                FROM recipe_learning_meta
                WHERE key = 'schema_version'
                """
            ).fetchall()
            table_sql = connection.execute(
                """
                SELECT sql FROM sqlite_master
                WHERE type = 'table' AND name = 'recipe_learning_meta'
                """
            ).fetchone()[0]

        self.assertEqual(version_rows, [(learning._SCHEMA_VERSION,)])
        self.assertEqual(
            learning._normalize_sql(table_sql),
            learning._normalize_sql(learning._META_TABLE_SQL),
        )
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["failed"],
        )

    def test_metadata_trigger_cannot_block_version_update(self) -> None:
        recipe_id = "metadata-trigger"
        self.assertIs(record_run_result(recipe_id, True), True)
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE TRIGGER unexpected_meta_trigger
                BEFORE UPDATE ON recipe_learning_meta
                BEGIN
                    SELECT RAISE(ABORT, 'blocked metadata update');
                END
                """
            )
            connection.execute("DROP INDEX idx_recipe_learning_run_results_recipe_id")

        self.assertIs(record_run_result(recipe_id, False, ["failed"]), True)

        with sqlite3.connect(self.db_path) as connection:
            unexpected_trigger = connection.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE name = 'unexpected_meta_trigger'
                """
            ).fetchone()
            version_rows = connection.execute(
                """
                SELECT value
                FROM recipe_learning_meta
                WHERE key = 'schema_version'
                """
            ).fetchall()

        self.assertIsNone(unexpected_trigger)
        self.assertEqual(version_rows, [(learning._SCHEMA_VERSION,)])
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["failed"],
        )

    def test_metadata_explicit_index_marks_schema_noncanonical(self) -> None:
        recipe_id = "metadata-index"
        self.assertIs(record_run_result(recipe_id, True), True)
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(
                """
                CREATE INDEX unexpected_meta_index
                ON recipe_learning_meta(value)
                """
            )

        self.assertIs(record_run_result(recipe_id, False, ["failed"]), True)

        with sqlite3.connect(self.db_path) as connection:
            unexpected_index = connection.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE name = 'unexpected_meta_index'
                """
            ).fetchone()

        self.assertIsNone(unexpected_index)
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["failed"],
        )

    def test_metadata_name_collision_preserves_unrelated_objects(self) -> None:
        variants = ("index", "trigger")
        for variant in variants:
            with self.subTest(variant=variant):
                db_path = os.path.join(
                    self._temporary_directory.name,
                    f"metadata-{variant}-collision.sqlite3",
                )
                with sqlite3.connect(db_path) as connection:
                    connection.execute(
                        "CREATE TABLE unrelated (value TEXT)"
                    )
                    if variant == "index":
                        connection.execute(
                            "CREATE INDEX recipe_learning_meta "
                            "ON unrelated(value)"
                        )
                    else:
                        connection.execute(
                            """
                            CREATE TRIGGER recipe_learning_meta
                            AFTER INSERT ON unrelated
                            BEGIN
                                SELECT 1;
                            END
                            """
                        )

                with mock.patch.dict(
                    os.environ,
                    {"LATTICE_RECIPES_DB_PATH": db_path},
                ):
                    self.assertIs(record_run_result("collision", True), False)

                with sqlite3.connect(db_path) as connection:
                    schema_object = connection.execute(
                        """
                        SELECT type, tbl_name
                        FROM sqlite_master
                        WHERE name = 'recipe_learning_meta'
                        """
                    ).fetchone()

                self.assertEqual(schema_object, (variant, "unrelated"))

    def test_nonfinite_legacy_values_are_reassigned_fail_soft(self) -> None:
        db_path = os.path.join(
            self._temporary_directory.name,
            "nonfinite-legacy.sqlite3",
        )
        recipe_id = "nonfinite-recipe"
        with sqlite3.connect(db_path) as connection:
            connection.execute(
                """
                CREATE TABLE recipe_stats (
                    recipe_id TEXT,
                    pass_count REAL,
                    fail_count REAL,
                    quarantined REAL,
                    updated_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_stats VALUES (?, ?, ?, ?, ?)",
                [
                    (recipe_id, float("inf"), float("-inf"), 0, "old-a"),
                    (recipe_id, float("nan"), float("inf"), 0, "old-b"),
                ],
            )
            connection.execute(
                """
                CREATE TABLE recipe_run_results (
                    id INTEGER,
                    event_id TEXT,
                    recipe_id TEXT,
                    success INTEGER,
                    validation_errors TEXT,
                    recorded_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_run_results VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        float("inf"),
                        "nonfinite-event-a",
                        recipe_id,
                        0,
                        '["old failure"]',
                        "old-a",
                    ),
                    (
                        float("-inf"),
                        "nonfinite-event-b",
                        "other-recipe",
                        1,
                        "[]",
                        "old-b",
                    ),
                    (
                        learning._MAX_SQLITE_INTEGER - 1,
                        "high-id-event",
                        "high-id-recipe",
                        0,
                        '["high ID failure"]',
                        "old-c",
                    ),
                ],
            )
            connection.execute(
                """
                CREATE TABLE recipe_validation_errors (
                    id INTEGER,
                    run_result_id INTEGER,
                    recipe_id TEXT,
                    error TEXT,
                    recorded_at TEXT
                )
                """
            )
            connection.executemany(
                "INSERT INTO recipe_validation_errors VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        float("inf"),
                        float("inf"),
                        recipe_id,
                        "old failure",
                        "old-a",
                    ),
                    (
                        learning._MAX_SQLITE_INTEGER - 1,
                        learning._MAX_SQLITE_INTEGER - 1,
                        "high-id-recipe",
                        "high ID failure",
                        "old-c",
                    ),
                ],
            )

        with mock.patch.dict(
            os.environ,
            {"LATTICE_RECIPES_DB_PATH": db_path},
        ):
            self.assertIs(record_run_result(recipe_id, True), True)
            self.assertIs(
                record_run_result(recipe_id, False, ["new-a", "new-b"]),
                True,
            )
            stats = get_recipe_stats(recipe_id)

        self.assertIsInstance(stats, dict)
        self.assertEqual(stats["pass_count"], 1)
        self.assertEqual(stats["fail_count"], 1)
        with sqlite3.connect(db_path) as connection:
            run_rows = [
                (row[0], row[1])
                for row in connection.execute(
                    "SELECT id, event_id FROM recipe_learning_run_results ORDER BY id"
                ).fetchall()
            ]
            error_ids = [
                row[0]
                for row in connection.execute(
                    "SELECT id FROM recipe_learning_validation_errors ORDER BY id"
                ).fetchall()
            ]
            joined_errors = connection.execute(
                """
                SELECT COUNT(*)
                FROM recipe_learning_validation_errors AS errors
                JOIN recipe_learning_run_results AS results
                  ON results.id = errors.run_result_id
                 AND results.recipe_id = errors.recipe_id
                """
            ).fetchone()[0]

        run_ids = [row[0] for row in run_rows]
        self.assertEqual(len(run_rows), 5)
        self.assertEqual(
            run_ids,
            [1, 2, 3, 4, 5],
        )
        self.assertTrue(
            {
                "nonfinite-event-a",
                "nonfinite-event-b",
                "high-id-event",
            }.issubset(
                {row[1] for row in run_rows}
            )
        )
        self.assertTrue(
            all(isinstance(value, int) and value > 0 for value in run_ids)
        )
        self.assertEqual(len(run_ids), len(set(run_ids)))
        self.assertEqual(len(error_ids), 4)
        self.assertEqual(
            error_ids,
            [1, 2, 3, 4],
        )
        self.assertTrue(
            all(isinstance(value, int) and value > 0 for value in error_ids)
        )
        self.assertEqual(joined_errors, 4)

    def test_current_schema_reuses_low_id_gaps_after_integer_max(self) -> None:
        recipe_id = "max-id-recipe"
        with sqlite3.connect(self.db_path) as connection:
            connection.execute(learning._META_TABLE_SQL)
            for sql in learning._TABLE_SQL.values():
                connection.execute(sql)
            connection.execute(
                """
                INSERT INTO recipe_learning_run_results VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    learning._MAX_SQLITE_INTEGER - 1,
                    "legacy-high-event",
                    "legacy-high-recipe",
                    0,
                    '["legacy high failure"]',
                    "old",
                ),
            )
            connection.execute(
                """
                INSERT INTO recipe_learning_validation_errors VALUES (?, ?, ?, ?, ?)
                """,
                (
                    learning._MAX_SQLITE_INTEGER - 1,
                    learning._MAX_SQLITE_INTEGER - 1,
                    "legacy-high-recipe",
                    "legacy high failure",
                    "old",
                ),
            )
            for sql in learning._INDEX_SQL:
                connection.execute(sql)
            for sql in learning._TRIGGER_SQL.values():
                connection.execute(sql)
            connection.execute(
                "INSERT INTO recipe_learning_meta VALUES ('schema_version', ?)",
                (learning._SCHEMA_VERSION,),
            )

        self.assertIs(record_run_result(recipe_id, True), True)
        self.assertIs(
            record_run_result(recipe_id, False, ["new-a", "new-b"]),
            True,
        )

        with sqlite3.connect(self.db_path) as connection:
            run_ids = [
                row[0]
                for row in connection.execute(
                    "SELECT id FROM recipe_learning_run_results ORDER BY id"
                ).fetchall()
            ]
            error_ids = [
                row[0]
                for row in connection.execute(
                    "SELECT id FROM recipe_learning_validation_errors ORDER BY id"
                ).fetchall()
            ]
            latest_run_id = connection.execute(
                """
                SELECT results.id
                FROM recipe_learning_stats AS stats
                JOIN recipe_learning_run_results AS results
                  ON results.event_id = stats.latest_event_id
                 AND results.recipe_id = stats.recipe_id
                WHERE stats.recipe_id = ?
                """,
                (recipe_id,),
            ).fetchone()[0]

        self.assertEqual(
            run_ids,
            [
                1,
                learning._MAX_SQLITE_INTEGER - 1,
                learning._MAX_SQLITE_INTEGER,
            ],
        )
        self.assertEqual(
            error_ids,
            [1, 2, learning._MAX_SQLITE_INTEGER - 1],
        )
        self.assertEqual(latest_run_id, 1)
        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["new-a", "new-b"],
        )

        with sqlite3.connect(self.db_path) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DROP INDEX idx_recipe_learning_run_results_recipe_id")
            learning._ensure_learning_schema(connection)
            connection.commit()

        self._assert_stats(
            recipe_id,
            pass_count=1,
            fail_count=1,
            pass_rate=0.5,
            quarantined=False,
            validation_errors=["new-a", "new-b"],
        )

    def test_existing_recipe_counters_and_sticky_quarantine_seed_stats(self) -> None:
        for key_column in ("id", "recipe_id"):
            with self.subTest(key_column=key_column):
                db_path = os.path.join(
                    self._temporary_directory.name,
                    f"recipes-seeding-{key_column}.sqlite3",
                )
                active_id = f"seeded-active-{key_column}"
                sticky_id = f"seeded-sticky-{key_column}"
                with sqlite3.connect(db_path) as connection:
                    connection.execute(
                        f"""
                        CREATE TABLE recipes (
                            {key_column} TEXT PRIMARY KEY,
                            pass_count INTEGER NOT NULL DEFAULT 0,
                            fail_count INTEGER NOT NULL DEFAULT 0,
                            verified_pass_rate REAL NOT NULL DEFAULT 0,
                            quarantined INTEGER NOT NULL DEFAULT 0
                        )
                        """
                    )
                    connection.executemany(
                        f"""
                        INSERT INTO recipes (
                            {key_column},
                            pass_count,
                            fail_count,
                            verified_pass_rate,
                            quarantined
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        [
                            (active_id, 5, 7, 5 / 12, 0),
                            (sticky_id, 50, 11, 50 / 61, -1),
                        ],
                    )

                with mock.patch.dict(
                    os.environ,
                    {"LATTICE_RECIPES_DB_PATH": db_path},
                ):
                    self.assertIs(
                        record_run_result(active_id, False, ["new failure"]),
                        True,
                    )
                    self.assertIs(record_run_result(sticky_id, True), True)
                    active_stats = get_recipe_stats(active_id)
                    sticky_stats = get_recipe_stats(sticky_id)
                    retrievable = get_retrievable_recipe_ids()

                self.assertIsInstance(active_stats, dict)
                self.assertIsInstance(sticky_stats, dict)
                self.assertEqual(active_stats["pass_count"], 5)
                self.assertEqual(active_stats["fail_count"], 8)
                self.assertAlmostEqual(
                    active_stats["verified_pass_rate"],
                    5 / 13,
                )
                self.assertIs(active_stats["quarantined"], False)
                self.assertEqual(
                    active_stats["validation_errors"],
                    ["new failure"],
                )

                self.assertEqual(sticky_stats["pass_count"], 51)
                self.assertEqual(sticky_stats["fail_count"], 11)
                self.assertAlmostEqual(
                    sticky_stats["verified_pass_rate"],
                    51 / 62,
                )
                self.assertIs(sticky_stats["quarantined"], True)
                self.assertEqual(sticky_stats["validation_errors"], [])
                self.assertIn(active_id, retrievable)
                self.assertNotIn(sticky_id, retrievable)

    def test_latest_errors_reset_after_success_but_history_is_immutable(self) -> None:
        recipe_id = "duplicate-unicode-errors"
        errors = ["duplicate", "duplicate", "snowman ☃ and 雪"]

        self.assertIs(record_run_result(recipe_id, False, errors), True)
        self.assertEqual(self._stats(recipe_id)["validation_errors"], errors)
        self.assertIs(record_run_result(recipe_id, True), True)
        self.assertEqual(self._stats(recipe_id)["validation_errors"], [])

        with sqlite3.connect(self.db_path) as connection:
            run_rows = connection.execute(
                """
                SELECT id, success, validation_errors
                FROM recipe_learning_run_results
                WHERE recipe_id = ?
                ORDER BY id
                """,
                (recipe_id,),
            ).fetchall()
            error_rows = connection.execute(
                """
                SELECT run_result_id, recipe_id, error
                FROM recipe_learning_validation_errors
                WHERE recipe_id = ?
                ORDER BY id
                """,
                (recipe_id,),
            ).fetchall()

        self.assertEqual(len(run_rows), 2)
        self.assertEqual(run_rows[0][:2], (1, 0))
        self.assertEqual(json.loads(run_rows[0][2]), errors)
        self.assertEqual(run_rows[1][:2], (2, 1))
        self.assertEqual(json.loads(run_rows[1][2]), [])
        self.assertEqual(
            error_rows,
            [(1, recipe_id, error) for error in errors],
        )

    def test_invalid_inputs_fail_soft_without_creating_a_database(self) -> None:
        invalid_calls = [
            ("", True, None),
            (123, True, None),
            ("recipe", 1, None),
            ("recipe", "true", None),
            ("recipe", None, None),
            ("recipe", False, ("not", "a", "list")),
            ("recipe", False, "not-a-list"),
            ("recipe", False, ["valid", 42]),
        ]

        for recipe_id, success, validation_errors in invalid_calls:
            with self.subTest(
                recipe_id=recipe_id,
                success=success,
                validation_errors=validation_errors,
            ):
                self.assertIs(
                    record_run_result(recipe_id, success, validation_errors),
                    False,
                )

        self.assertIs(get_recipe_stats(""), None)
        self.assertIs(get_recipe_stats(123), None)
        self.assertIs(
            record_run_result("recipe", True, event_id=""),
            False,
        )
        self.assertIs(
            record_run_result("recipe", True, event_id=123),
            False,
        )
        self.assertFalse(os.path.exists(self.db_path))

    def test_database_path_is_resolved_for_each_call(self) -> None:
        first_path = os.path.join(self._temporary_directory.name, "first.sqlite3")
        second_path = os.path.join(self._temporary_directory.name, "second.sqlite3")

        with mock.patch.dict(os.environ, {"LATTICE_RECIPES_DB_PATH": first_path}):
            record_run_result("first-recipe", True)
        with mock.patch.dict(os.environ, {"LATTICE_RECIPES_DB_PATH": second_path}):
            record_run_result("second-recipe", False, ["failed"])

        with sqlite3.connect(first_path) as connection:
            first_rows = connection.execute(
                "SELECT recipe_id FROM recipe_learning_stats ORDER BY recipe_id"
            ).fetchall()
        with sqlite3.connect(second_path) as connection:
            second_rows = connection.execute(
                "SELECT recipe_id FROM recipe_learning_stats ORDER BY recipe_id"
            ).fetchall()

        self.assertEqual(first_rows, [("first-recipe",)])
        self.assertEqual(second_rows, [("second-recipe",)])

    def test_invalid_database_path_fails_soft(self) -> None:
        invalid_path = os.path.join(self._temporary_directory.name, "not-a-database")
        os.mkdir(invalid_path)

        with mock.patch.dict(
            os.environ,
            {"LATTICE_RECIPES_DB_PATH": invalid_path},
        ):
            try:
                record_result = record_run_result("recipe", False, ["failed"])
                stats_result = get_recipe_stats("recipe")
                retrievable_result = get_retrievable_recipe_ids()
            except Exception as error:  # pragma: no cover - assertion reports the API leak
                self.fail(f"learning API leaked database error: {error!r}")

        self.assertIn(record_result, (None, False))
        self.assertTrue(stats_result is None or stats_result == {})
        self.assertEqual(retrievable_result, [])


if __name__ == "__main__":
    unittest.main()
