"""Narrow command contract tests for schema migration and validation."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from recipe_library.cli import main
from recipe_library.db import (
    DatabaseBusyError,
    DatabaseIntegrityError,
    latest_schema_version,
)


class DatabaseCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self.path = f"{self._temporary_directory.name}/recipes.sqlite3"

    def tearDown(self) -> None:
        self._temporary_directory.cleanup()

    def run_cli(self, *arguments: str) -> tuple[int, dict[str, object]]:
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(arguments)
        return result, json.loads(output.getvalue())

    def test_db_migrate_validate_and_status_are_machine_readable(self) -> None:
        return_code, migrated = self.run_cli("db-migrate", "--database", self.path)
        self.assertEqual(return_code, 0)
        self.assertEqual(migrated["status"], "ok")
        self.assertEqual(migrated["database"], "recipes.sqlite3")
        self.assertEqual(len(migrated["database_id"]), 16)
        self.assertEqual(migrated["current_version"], latest_schema_version())
        self.assertEqual(migrated["validation"]["quick_check"], "ok")

        return_code, validated = self.run_cli("db-validate", "--database", self.path)
        self.assertEqual(return_code, 0)
        self.assertEqual(validated["schema_version"], latest_schema_version())

        return_code, status = self.run_cli("db-status", "--database", self.path)
        self.assertEqual(return_code, 0)
        self.assertEqual(status["current_version"], latest_schema_version())

        return_code, checkpoint = self.run_cli(
            "db-checkpoint", "--database", self.path, "--mode", "TRUNCATE"
        )
        self.assertEqual(return_code, 0)
        self.assertEqual(checkpoint["status"], "ok")
        self.assertEqual(checkpoint["mode"], "TRUNCATE")
        self.assertEqual(checkpoint["busy"], 0)

    def test_invalid_database_returns_typed_error_without_replacing_bytes(self) -> None:
        invalid_database_bytes = b"not a database\n" * 8
        with open(self.path, "wb") as database_file:
            database_file.write(invalid_database_bytes)

        with self.assertLogs("recipe_library.db", level="ERROR") as captured:
            return_code, result = self.run_cli(
                "db-migrate", "--database", self.path
            )
        self.assertEqual(return_code, 2)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["command"], "db-migrate")
        self.assertEqual(result["database"], "recipes.sqlite3")
        self.assertEqual(result["phase"], "migrate")
        self.assertIs(result["retryable"], False)
        self.assertNotIn(self._temporary_directory.name, result["message"])
        log_output = "\n".join(captured.output)
        self.assertIn("command=db-migrate", log_output)
        self.assertIn("phase=migrate", log_output)
        self.assertIn("status=error", log_output)
        self.assertIn("retryable=false", log_output)
        self.assertIn("database=recipes.sqlite3", log_output)
        self.assertNotIn(self._temporary_directory.name, log_output)
        record = captured.records[-1]
        self.assertEqual(record.recipe_db_command, "db-migrate")
        self.assertEqual(record.recipe_db_phase, "migrate")
        self.assertEqual(record.recipe_db_status, "error")
        self.assertIs(record.recipe_db_retryable, False)
        self.assertEqual(record.recipe_db_database, "recipes.sqlite3")
        self.assertEqual(record.recipe_db_database_id, result["database_id"])
        self.assertEqual(record.recipe_db_error, result["error"])
        self.assertEqual(record.recipe_db_details, {})
        with open(self.path, "rb") as database_file:
            self.assertEqual(database_file.read(), invalid_database_bytes)

    def test_busy_checkpoint_reports_retryable_checkpoint_phase(self) -> None:
        with patch(
            "recipe_library.cli.SQLiteConnectionPool.checkpoint",
            side_effect=DatabaseBusyError("checkpoint remains busy"),
        ):
            return_code, result = self.run_cli(
                "db-checkpoint", "--database", self.path, "--mode", "TRUNCATE"
            )

        self.assertEqual(return_code, 2)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"], "DatabaseBusyError")
        self.assertEqual(result["phase"], "checkpoint")
        self.assertIs(result["retryable"], True)

    def test_partial_migration_failure_exposes_committed_progress(self) -> None:
        error = DatabaseIntegrityError("later migration rejected stored data")
        error.__dict__.update(
            migration_previous_version=5,
            migration_current_version=7,
            migration_applied_versions=(6, 7),
            migration_target_version=8,
        )
        with patch(
            "recipe_library.cli.migrate_database",
            side_effect=error,
        ):
            return_code, result = self.run_cli(
                "db-migrate", "--database", self.path
            )

        self.assertEqual(return_code, 2)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["phase"], "migrate")
        self.assertEqual(result["previous_version"], 5)
        self.assertEqual(result["current_version"], 7)
        self.assertEqual(result["applied_versions"], [6, 7])
        self.assertEqual(result["target_version"], 8)

    def test_database_log_outcome_uses_safe_structured_fields(self) -> None:
        self.run_cli("db-migrate", "--database", self.path)

        with self.assertLogs("recipe_library.db", level="INFO") as captured:
            return_code, result = self.run_cli(
                "--log-level", "INFO", "db-status", "--database", self.path
            )

        self.assertEqual(return_code, 0)
        self.assertEqual(result["status"], "ok")
        log_output = "\n".join(captured.output)
        self.assertIn("command=db-status", log_output)
        self.assertIn("phase=complete", log_output)
        self.assertIn("status=ok", log_output)
        self.assertIn("retryable=false", log_output)
        self.assertIn("database=recipes.sqlite3", log_output)
        self.assertNotIn(self._temporary_directory.name, log_output)


if __name__ == "__main__":
    unittest.main()
