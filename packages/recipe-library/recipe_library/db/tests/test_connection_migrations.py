"""Deterministic contract tests for the file-backed SQLite registry.

These tests intentionally use real temporary files: SQLite cannot exercise WAL,
cross-connection locking, or corruption handling faithfully with ``:memory:``
databases.
"""

from __future__ import annotations

import concurrent.futures
import tempfile
import threading
import unittest
from pathlib import Path

from recipe_library.db import (
    DatabaseIntegrityError,
    MIGRATIONS,
    RecipeDatabaseError,
    SQLiteConnectionPool,
    SQLiteRecipeRepository,
    latest_schema_version,
    migrate_database,
    migration_status,
    validate_database,
)
from recipe_library.db.errors import (
    DatabaseBusyError,
    DatabaseClosedError,
    DatabaseCorruptionError,
    MigrationChecksumError,
    SchemaVersionError,
    TransactionNestingError,
)
from recipe_library.db.records import EncodedRecord, encode_record
from recipe_library.fixtures import hand_authored_fixtures
from recipe_library.schema import RecipeRecord


class _RollbackSignal(Exception):
    """Sentinel used to force transaction and savepoint rollback paths."""


def _status_version(status: object) -> int:
    """Read the public current-version field without prescribing a container type."""

    if isinstance(status, int) and not isinstance(status, bool):
        return status
    if isinstance(status, dict):
        value = status.get("current_version")
    else:
        value = getattr(status, "current_version", None)
    if not isinstance(value, int) or isinstance(value, bool):
        raise AssertionError("migration_status() must expose an integer current_version")
    return value


def _validation_succeeded(result: object) -> bool:
    """Accept either a raising validator or a small explicit success report."""

    if result is None or result is True or result == "ok":
        return True
    if isinstance(result, (tuple, list)):
        return tuple(result) in (("ok",), (("ok",),))
    if isinstance(result, dict):
        return result.get("ok") is True
    return getattr(result, "ok", False) is True


class _DatabaseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self._pools: list[SQLiteConnectionPool] = []

    def tearDown(self) -> None:
        for pool in reversed(self._pools):
            try:
                pool.close()
            except DatabaseClosedError:
                pass
        self._temporary_directory.cleanup()

    def database_path(self, name: str = "recipes.sqlite3") -> str:
        return f"{self._temporary_directory.name}/{name}"

    def make_pool(
        self,
        *,
        name: str = "recipes.sqlite3",
        max_connections: int = 8,
        busy_timeout_ms: int = 5_000,
        acquire_timeout_s: float = 5.0,
    ) -> SQLiteConnectionPool:
        pool = SQLiteConnectionPool(
            self.database_path(name),
            max_connections=max_connections,
            busy_timeout_ms=busy_timeout_ms,
            acquire_timeout_s=acquire_timeout_s,
        )
        self._pools.append(pool)
        return pool

    def create_probe_table(self, pool: SQLiteConnectionPool) -> None:
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                CREATE TABLE concurrency_probe (
                    probe_key TEXT PRIMARY KEY,
                    writer_id INTEGER NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    UNIQUE (writer_id, sequence_no)
                )
                """
            )

    def schema_snapshot(self, pool: SQLiteConnectionPool) -> tuple[object, object]:
        with pool.transaction(mode="read") as connection:
            objects = connection.execute(
                """
                SELECT type, name, tbl_name, sql
                FROM sqlite_schema
                WHERE name NOT LIKE 'sqlite_%'
                ORDER BY type, name
                """
            ).fetchall()
            migrations = connection.execute(
                "SELECT * FROM schema_migrations ORDER BY version"
            ).fetchall()
        return objects, migrations


class ConnectionAndTransactionTests(_DatabaseTestCase):
    def test_every_connection_enables_wal_normal_sync_foreign_keys_and_timeout(self) -> None:
        pool = self.make_pool(busy_timeout_ms=1_250)

        with pool.transaction(mode="read") as connection:
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
            synchronous = connection.execute("PRAGMA synchronous").fetchone()[0]
            foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
            busy_timeout = connection.execute("PRAGMA busy_timeout").fetchone()[0]
            journal_size_limit = connection.execute(
                "PRAGMA journal_size_limit"
            ).fetchone()[0]

        self.assertEqual(str(journal_mode).casefold(), "wal")
        self.assertEqual(synchronous, 1, "SQLite numeric value for NORMAL is 1")
        self.assertEqual(foreign_keys, 1)
        self.assertEqual(busy_timeout, 1_250)
        self.assertEqual(journal_size_limit, 64 * 1024 * 1024)

    def test_commit_outer_rollback_nested_savepoint_and_write_escalation(self) -> None:
        pool = self.make_pool()
        with pool.transaction(mode="write") as connection:
            connection.execute(
                "CREATE TABLE transaction_probe (value TEXT PRIMARY KEY)"
            )

        with pool.transaction(mode="write") as connection:
            connection.execute("INSERT INTO transaction_probe VALUES ('committed')")

        with self.assertRaises(_RollbackSignal):
            with pool.transaction(mode="write") as connection:
                connection.execute("INSERT INTO transaction_probe VALUES ('outer-rollback')")
                raise _RollbackSignal

        with pool.transaction(mode="write") as outer:
            outer.execute("INSERT INTO transaction_probe VALUES ('outer-before')")
            with self.assertRaises(_RollbackSignal):
                with pool.transaction(mode="write") as nested:
                    self.assertIs(nested, outer)
                    nested.execute("INSERT INTO transaction_probe VALUES ('inner-rollback')")
                    raise _RollbackSignal
            outer.execute("INSERT INTO transaction_probe VALUES ('outer-after')")

        with pool.transaction(mode="read") as outer:
            with self.assertRaises(TransactionNestingError):
                with pool.transaction(mode="write"):
                    self.fail("read-to-write escalation must fail before entering the scope")
            self.assertEqual(outer.execute("SELECT 1").fetchone()[0], 1)

        with pool.transaction(mode="read") as connection:
            values = connection.execute(
                "SELECT value FROM transaction_probe ORDER BY value"
            ).fetchall()
        self.assertEqual(
            [tuple(row) for row in values],
            [("committed",), ("outer-after",), ("outer-before",)],
        )

    def test_read_transaction_rejects_writes_and_restores_connection_mode(self) -> None:
        pool = self.make_pool(max_connections=1)
        with pool.transaction(mode="write") as connection:
            connection.execute("CREATE TABLE read_only_probe (value TEXT PRIMARY KEY)")

        with self.assertRaises(RecipeDatabaseError):
            with pool.transaction(mode="read") as connection:
                connection.execute("INSERT INTO read_only_probe VALUES ('forbidden')")

        with pool.transaction(mode="read") as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM read_only_probe").fetchone()[0],
                0,
            )

        with pool.transaction(mode="write") as connection:
            connection.execute("INSERT INTO read_only_probe VALUES ('allowed')")
        with pool.transaction(mode="read") as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM read_only_probe").fetchone()[0],
                1,
            )

    def test_pool_rejects_non_integral_and_non_finite_limits(self) -> None:
        for invalid in (True, 1.5, 0, 65):
            with self.subTest(max_connections=invalid):
                with self.assertRaises(ValueError):
                    SQLiteConnectionPool(
                        self.database_path(f"max-{invalid}.sqlite3"),
                        max_connections=invalid,
                    )
        for invalid in (float("nan"), float("inf"), 0.0, 601.0):
            with self.subTest(acquire_timeout_s=invalid):
                with self.assertRaises(ValueError):
                    SQLiteConnectionPool(
                        self.database_path("invalid-acquire.sqlite3"),
                        acquire_timeout_s=invalid,
                    )

    def test_database_parent_filesystem_errors_are_typed(self) -> None:
        parent_file = Path(self.database_path("not-a-directory"))
        parent_file.write_text("blocking file", encoding="utf-8")
        with self.assertRaises(RecipeDatabaseError):
            SQLiteConnectionPool(parent_file / "recipes.sqlite3")

    def test_pool_is_bounded_reuses_connections_and_close_waits_for_a_lease(self) -> None:
        pool = self.make_pool(max_connections=2, acquire_timeout_s=1.0)
        migrate_database(pool)
        both_leased = threading.Barrier(3)
        release_leases = threading.Event()

        def hold_lease() -> int:
            with pool.transaction(mode="read") as connection:
                identity = id(connection)
                both_leased.wait(timeout=2.0)
                if not release_leases.wait(timeout=2.0):
                    raise AssertionError("lease release signal was not delivered")
                return identity

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            leases = [executor.submit(hold_lease) for _ in range(2)]
            both_leased.wait(timeout=2.0)
            release_leases.set()
            leased_identities = {future.result(timeout=2.0) for future in leases}

        self.assertEqual(len(leased_identities), 2)
        reused_identities: set[int] = set()
        for _ in range(12):
            with pool.transaction(mode="read") as connection:
                reused_identities.add(id(connection))
        self.assertTrue(reused_identities <= leased_identities)
        self.assertLessEqual(len(reused_identities), 2)

        lease_entered = threading.Event()
        release_final_lease = threading.Event()
        close_started = threading.Event()
        close_finished = threading.Event()

        def hold_final_lease() -> None:
            with pool.transaction(mode="read"):
                lease_entered.set()
                if not release_final_lease.wait(timeout=3.0):
                    raise AssertionError("final lease was never released")

        def close_pool() -> None:
            close_started.set()
            pool.close(wait=True, timeout_s=3.0)
            close_finished.set()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            holder = executor.submit(hold_final_lease)
            self.assertTrue(lease_entered.wait(timeout=2.0))
            closer = executor.submit(close_pool)
            self.assertTrue(close_started.wait(timeout=2.0))
            self.assertFalse(close_finished.wait(timeout=0.05))
            release_final_lease.set()
            holder.result(timeout=2.0)
            closer.result(timeout=2.0)

        self.assertTrue(close_finished.is_set())
        with self.assertRaises(DatabaseClosedError):
            with pool.transaction(mode="read"):
                self.fail("closed pools must reject new leases")

    def test_wal_reader_snapshot_does_not_block_a_writer(self) -> None:
        pool = self.make_pool(max_connections=2, busy_timeout_ms=1_000)
        self.create_probe_table(pool)
        reader_has_snapshot = threading.Event()
        writer_committed = threading.Event()

        def reader() -> tuple[int, int]:
            with pool.transaction(mode="read") as connection:
                before = connection.execute(
                    "SELECT COUNT(*) FROM concurrency_probe"
                ).fetchone()[0]
                reader_has_snapshot.set()
                if not writer_committed.wait(timeout=2.0):
                    raise AssertionError("writer failed to commit while reader held a snapshot")
                during = connection.execute(
                    "SELECT COUNT(*) FROM concurrency_probe"
                ).fetchone()[0]
                return before, during

        def writer() -> None:
            if not reader_has_snapshot.wait(timeout=2.0):
                raise AssertionError("reader did not establish its snapshot")
            with pool.transaction(mode="write") as connection:
                connection.execute(
                    "INSERT INTO concurrency_probe VALUES ('writer-row', 1, 1)"
                )
            writer_committed.set()

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            reader_future = executor.submit(reader)
            writer_future = executor.submit(writer)
            writer_future.result(timeout=3.0)
            self.assertEqual(reader_future.result(timeout=3.0), (0, 0))

        with pool.transaction(mode="read") as connection:
            after = connection.execute(
                "SELECT COUNT(*) FROM concurrency_probe"
            ).fetchone()[0]
        self.assertEqual(after, 1)

    def test_busy_writer_is_typed_then_connection_recovers_after_lock_release(self) -> None:
        owner = self.make_pool(name="contended.sqlite3", max_connections=1)
        contender = self.make_pool(
            name="contended.sqlite3",
            max_connections=1,
            busy_timeout_ms=25,
        )
        self.create_probe_table(owner)
        with contender.transaction(mode="read") as connection:
            contender_handle = connection

        with owner.transaction(mode="write") as connection:
            connection.execute("INSERT INTO concurrency_probe VALUES ('owner', 1, 1)")
            with self.assertRaises(DatabaseBusyError):
                with contender.transaction(mode="write") as blocked:
                    blocked.execute(
                        "INSERT INTO concurrency_probe VALUES ('blocked', 2, 1)"
                    )

        with contender.transaction(mode="write") as connection:
            self.assertIs(connection, contender_handle)
            connection.execute("INSERT INTO concurrency_probe VALUES ('retry', 2, 2)")
        with owner.transaction(mode="read") as connection:
            keys = tuple(
                row[0]
                for row in connection.execute(
                    "SELECT probe_key FROM concurrency_probe ORDER BY probe_key"
                ).fetchall()
            )
        self.assertEqual(keys, ("owner", "retry"))

    def test_constraint_failure_rolls_back_and_reuses_healthy_connection(self) -> None:
        pool = self.make_pool(max_connections=1)
        self.create_probe_table(pool)
        with pool.transaction(mode="write") as connection:
            healthy_handle = connection
            connection.execute("INSERT INTO concurrency_probe VALUES ('unique', 1, 1)")

        with self.assertRaises(DatabaseIntegrityError):
            with pool.transaction(mode="write") as connection:
                self.assertIs(connection, healthy_handle)
                connection.execute(
                    "INSERT INTO concurrency_probe VALUES ('unique', 2, 2)"
                )

        with pool.transaction(mode="read") as connection:
            self.assertIs(connection, healthy_handle)
            count = connection.execute(
                "SELECT count(*) FROM concurrency_probe"
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_domain_corruption_error_poison_closes_pool_handles(self) -> None:
        pool = self.make_pool(max_connections=1)
        with pool.transaction(mode="write") as connection:
            connection.execute("CREATE TABLE corruption_fence (value TEXT)")

        with self.assertRaises(DatabaseCorruptionError):
            with pool.transaction(mode="write") as connection:
                connection.execute("INSERT INTO corruption_fence VALUES ('unsafe')")
                with self.assertRaises(DatabaseCorruptionError):
                    with pool.connection():
                        raise DatabaseCorruptionError(
                            "canonical record checksum mismatch"
                        )

        self.assertEqual(pool.stats.created, 0)
        self.assertEqual(pool.stats.idle, 0)
        with self.assertRaises(DatabaseCorruptionError):
            with pool.transaction(mode="read"):
                self.fail("a poisoned pool must reject every future lease")

        observer = self.make_pool(max_connections=1)
        with observer.transaction(mode="read") as connection:
            count = connection.execute(
                "SELECT count(*) FROM corruption_fence"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_wal_checkpoint_is_bounded_typed_and_forbidden_inside_transaction(self) -> None:
        pool = self.make_pool(max_connections=2)
        self.create_probe_table(pool)
        with pool.transaction(mode="write") as connection:
            for sequence in range(20):
                connection.execute(
                    "INSERT INTO concurrency_probe VALUES (?, 1, ?)",
                    (f"checkpoint-{sequence}", sequence),
                )

        passive = pool.checkpoint("PASSIVE")
        self.assertEqual(passive.busy, 0)
        self.assertGreaterEqual(passive.log_frames, passive.checkpointed_frames)
        with pool.transaction(mode="read"):
            with self.assertRaises(TransactionNestingError):
                pool.checkpoint("TRUNCATE")
        truncated = pool.checkpoint("TRUNCATE")
        self.assertEqual(truncated.busy, 0)
        with self.assertRaises(ValueError):
            pool.checkpoint("invalid")

    def test_blocked_truncate_checkpoint_raises_a_typed_busy_error(self) -> None:
        reader_pool = self.make_pool(
            name="checkpoint-busy.sqlite3",
            max_connections=1,
            busy_timeout_ms=50,
        )
        writer_pool = self.make_pool(
            name="checkpoint-busy.sqlite3",
            max_connections=2,
            busy_timeout_ms=50,
        )
        self.create_probe_table(writer_pool)
        with writer_pool.transaction(mode="write") as connection:
            connection.execute(
                "INSERT INTO concurrency_probe VALUES ('before-snapshot', 1, 1)"
            )

        with reader_pool.transaction(mode="read") as reader:
            self.assertEqual(
                reader.execute("SELECT count(*) FROM concurrency_probe").fetchone()[0],
                1,
            )
            with writer_pool.transaction(mode="write") as writer:
                writer.execute(
                    "INSERT INTO concurrency_probe VALUES ('after-snapshot', 1, 2)"
                )
            with self.assertRaises(DatabaseBusyError):
                writer_pool.checkpoint("TRUNCATE")

        checkpoint = writer_pool.checkpoint("TRUNCATE")
        self.assertEqual(checkpoint.busy, 0)


class MigrationTests(_DatabaseTestCase):
    def insert_v2_fixture_record(
        self,
        pool: SQLiteConnectionPool,
        *,
        include_children: bool = True,
        failed_attempt_count: int = 2,
        updated_at_utc: str = "2026-07-14T00:00:00Z",
    ) -> tuple[RecipeRecord, EncodedRecord]:
        record = hand_authored_fixtures()[0]
        encoded = encode_record(record)
        projection = SQLiteRecipeRepository._main_projection(record)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_records (
                    recipe_id, schema_version, display_name, part_family,
                    admission_status, source_sha256, license_id,
                    license_approval_status, redistribution, provenance_origin,
                    created_at_utc, record_json, record_sha256, revision,
                    updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 3, ?)
                """,
                (
                    projection["recipe_id"],
                    projection["schema_version"],
                    projection["display_name"],
                    projection["part_family"],
                    projection["admission_status"],
                    projection["source_sha256"],
                    projection["license_id"],
                    projection["license_approval_status"],
                    projection["redistribution"],
                    projection["provenance_origin"],
                    projection["created_at_utc"],
                    encoded.payload,
                    encoded.sha256,
                    updated_at_utc,
                ),
            )
            if include_children:
                SQLiteRecipeRepository._insert_children(
                    connection,
                    record,
                    attempt_count=(
                        len(record.validation_history) + failed_attempt_count
                    ),
                )
        return record, encoded

    def test_migration_zero_to_one_to_latest_is_idempotent(self) -> None:
        pool = self.make_pool()
        latest = latest_schema_version()
        self.assertGreaterEqual(latest, 1)
        self.assertEqual(_status_version(migration_status(pool)), 0)

        migrate_database(pool, target_version=1)
        self.assertEqual(_status_version(migration_status(pool)), 1)

        migrate_database(pool)
        self.assertEqual(_status_version(migration_status(pool)), latest)
        first_snapshot = self.schema_snapshot(pool)

        migrate_database(pool)
        self.assertEqual(_status_version(migration_status(pool)), latest)
        self.assertEqual(self.schema_snapshot(pool), first_snapshot)

    def test_changed_checksum_is_rejected_without_repair(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        invalid_checksum = "0" * 64
        with pool.transaction(mode="write") as connection:
            connection.execute(
                "UPDATE schema_migrations SET checksum = ? WHERE version = 1",
                (invalid_checksum,),
            )

        with self.assertRaises(MigrationChecksumError):
            migrate_database(pool)

        with pool.transaction(mode="read") as connection:
            stored = connection.execute(
                "SELECT checksum FROM schema_migrations WHERE version = 1"
            ).fetchone()[0]
        self.assertEqual(stored, invalid_checksum)

    def test_future_schema_version_is_rejected_without_downgrade(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        future = latest_schema_version() + 1
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO schema_migrations
                    (version, name, checksum, applied_at_utc, duration_ms)
                VALUES (?, ?, ?, ?, 0)
                """,
                (future, "future-test-only", "f" * 64, "2099-01-01T00:00:00Z"),
            )

        with self.assertRaises(SchemaVersionError):
            migrate_database(pool)

        with pool.transaction(mode="read") as connection:
            versions = connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertIn((future,), [tuple(row) for row in versions])

    def test_simultaneous_migrators_apply_each_version_once(self) -> None:
        worker_count = 6
        pool = self.make_pool(max_connections=worker_count, busy_timeout_ms=5_000)
        start = threading.Barrier(worker_count)

        def migrate() -> None:
            start.wait(timeout=3.0)
            migrate_database(pool)

        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(migrate) for _ in range(worker_count)]
            for future in futures:
                future.result(timeout=10.0)

        latest = latest_schema_version()
        self.assertEqual(_status_version(migration_status(pool)), latest)
        with pool.transaction(mode="read") as connection:
            versions = connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertEqual(
            [tuple(row) for row in versions],
            [(version,) for version in range(1, latest + 1)],
        )

    def test_initialized_status_remains_readable_during_an_active_writer(self) -> None:
        owner = self.make_pool(
            name="status-reader.sqlite3",
            max_connections=1,
            busy_timeout_ms=50,
        )
        contender = self.make_pool(
            name="status-reader.sqlite3",
            max_connections=1,
            busy_timeout_ms=50,
        )
        migrate_database(owner)
        self.create_probe_table(owner)

        with owner.transaction(mode="write") as connection:
            connection.execute(
                "INSERT INTO concurrency_probe VALUES ('uncommitted', 1, 1)"
            )
            status = migration_status(contender)

        self.assertEqual(status.current_version, latest_schema_version())

    def test_simultaneous_pristine_status_bootstrap_is_atomic(self) -> None:
        worker_count = 6
        pool = self.make_pool(max_connections=worker_count, busy_timeout_ms=5_000)
        start = threading.Barrier(worker_count)

        def read_status() -> int:
            start.wait(timeout=3.0)
            return migration_status(pool).current_version

        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(read_status) for _ in range(worker_count)]
            versions = tuple(future.result(timeout=10.0) for future in futures)

        self.assertEqual(versions, (0,) * worker_count)
        with pool.transaction(mode="read") as connection:
            self.assertEqual(
                connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0],
                0,
            )

    def test_exact_legacy_v1_is_adopted_without_rewriting_rows(self) -> None:
        pool = self.make_pool()
        legacy_id = "a" * 64
        with pool.transaction(mode="write") as connection:
            for statement in MIGRATIONS[0].statements:
                connection.execute(statement)
            connection.execute(
                """
                INSERT INTO recipes (
                    id, intent_description, tags, parameter_schema, source_code,
                    pass_count, fail_count, provenance
                ) VALUES (?, 'legacy row', 'box', '{}', 'result = 1', 3, 1, 'legacy')
                """,
                (legacy_id,),
            )
            connection.execute("PRAGMA user_version=1")

        self.assertEqual(_status_version(migration_status(pool)), 1)
        migrate_database(pool)
        with pool.transaction(mode="read") as connection:
            row = connection.execute(
                "SELECT intent_description, pass_count, fail_count FROM recipes WHERE id = ?",
                (legacy_id,),
            ).fetchone()
            ledger = connection.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()
        self.assertEqual(tuple(row), ("legacy row", 3, 1))
        self.assertEqual(
            [tuple(item) for item in ledger],
            [(migration.version, migration.name) for migration in MIGRATIONS],
        )

    def test_nonempty_v2_receives_an_honest_audit_baseline(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=2)
        record, encoded = self.insert_v2_fixture_record(pool)

        migrate_database(pool)
        repository = SQLiteRecipeRepository(pool)
        self.assertEqual(repository.get(record.recipe_id), record)
        self.assertEqual(repository.verify_event_log(), 0)
        with pool.transaction(mode="read") as connection:
            baseline = connection.execute(
                """
                SELECT revision, record_sha256, failed_attempt_count, reason
                FROM recipe_audit_baselines
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
        self.assertIsNotNone(baseline)
        assert baseline is not None
        self.assertEqual(
            tuple(baseline),
            (3, encoded.sha256, 2, "pre_audit_registry"),
        )

    def test_v6_reconciles_a_creationless_failure_stream(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=2)
        record, encoded = self.insert_v2_fixture_record(pool)
        migrate_database(pool, target_version=4)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'validation_failed', '2026-07-14T00:00:01Z', ?, 3, ?)
                """,
                (
                    record.recipe_id,
                    encoded.sha256,
                    b'{"failure_code":"pre_audit_failure"}',
                ),
            )

        migrate_database(pool, target_version=5)
        with pool.transaction(mode="read") as connection:
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM recipe_audit_baselines WHERE recipe_id = ?",
                    (record.recipe_id,),
                ).fetchone()
            )

        migrate_database(pool)
        repository = SQLiteRecipeRepository(pool)
        self.assertEqual(repository.verify_event_log(), 1)
        with pool.transaction(mode="read") as connection:
            baseline = connection.execute(
                """
                SELECT baseline_at_utc, record_sha256, revision,
                       failed_attempt_count, reason
                FROM recipe_audit_baselines
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
            cutover = connection.execute(
                "SELECT 1 FROM recipe_audit_cutovers WHERE recipe_id = ?",
                (record.recipe_id,),
            ).fetchone()
        self.assertEqual(
            tuple(baseline),
            (
                "2026-07-14T00:00:01Z",
                encoded.sha256,
                3,
                1,
                "pre_audit_registry",
            ),
        )
        self.assertIsNone(cutover)

    def test_v6_cutover_preserves_unverifiable_mutation_history(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=2)
        record, encoded = self.insert_v2_fixture_record(pool)
        migrate_database(pool, target_version=4)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'replaced', '2026-07-14T00:00:01Z', ?, 3, ?)
                """,
                (
                    record.recipe_id,
                    encoded.sha256,
                    b'{"source":"legacy_import"}',
                ),
            )
        migrate_database(pool)
        repository = SQLiteRecipeRepository(pool)
        self.assertEqual(repository.verify_event_log(), 1)
        report = repository.validate()
        self.assertEqual(report["event_log"], "ok_with_cutovers")
        self.assertEqual(report["event_count"], 1)
        self.assertEqual(report["fully_verified_event_count"], 0)
        self.assertEqual(report["retained_pre_cutover_event_count"], 1)
        self.assertEqual(report["cutover_count"], 1)

    def test_v7_cuts_over_creation_history_with_unlogged_failures(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=6)
        record, encoded = self.insert_v2_fixture_record(pool)
        with pool.transaction(mode="write") as connection:
            cursor = connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                """,
                (record.recipe_id, encoded.sha256, b"{}"),
            )
            cutoff_event_id = cursor.lastrowid

        migrate_database(pool, target_version=7)
        with pool.transaction(mode="read") as connection:
            cutover = connection.execute(
                """
                SELECT record_sha256, revision, failed_attempt_count,
                       cutoff_event_id, reason
                FROM recipe_audit_cutovers
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
        self.assertEqual(
            tuple(cutover),
            (encoded.sha256, 3, 2, cutoff_event_id, "pre_audit_events"),
        )
        migrate_database(pool, target_version=8)
        repository = SQLiteRecipeRepository(pool)
        report = repository.validate()
        self.assertEqual(report["event_log"], "ok_with_cutovers")
        self.assertEqual(report["fully_verified_event_count"], 0)
        self.assertEqual(report["retained_pre_cutover_event_count"], 1)

    def test_v7_guard_rolls_back_creation_cutover_with_excess_failures(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=6)
        record, encoded = self.insert_v2_fixture_record(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                """,
                (record.recipe_id, encoded.sha256, b"{}"),
            )
            for sequence in range(3):
                connection.execute(
                    """
                    INSERT INTO recipe_events (
                        recipe_id, event_type, occurred_at_utc,
                        record_sha256, revision, details_json
                    ) VALUES (?, 'validation_failed', ?, ?, 1, ?)
                    """,
                    (
                        record.recipe_id,
                        f"2026-07-14T00:00:0{sequence + 2}Z",
                        encoded.sha256,
                        b'{"failure_code":"excess_pre_cutover_failure"}',
                    ),
                )

        with self.assertRaises(DatabaseIntegrityError) as caught:
            migrate_database(pool, target_version=7)

        error = caught.exception
        self.assertEqual(getattr(error, "migration_previous_version"), 6)
        self.assertEqual(getattr(error, "migration_current_version"), 6)
        self.assertEqual(getattr(error, "migration_applied_versions"), ())
        self.assertEqual(getattr(error, "migration_target_version"), 7)
        self.assertEqual(_status_version(migration_status(pool)), 6)
        with pool.transaction(mode="read") as connection:
            cutover = connection.execute(
                "SELECT 1 FROM recipe_audit_cutovers WHERE recipe_id = ?",
                (record.recipe_id,),
            ).fetchone()
            timestamp_trigger = connection.execute(
                """
                SELECT 1
                FROM sqlite_schema
                WHERE type = 'trigger'
                  AND name = 'trg_recipe_events_timestamp_insert'
                """
            ).fetchone()
        self.assertIsNone(cutover)
        self.assertIsNone(timestamp_trigger)

    def test_v7_cuts_over_matching_failure_counts_with_stale_state(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=6)
        record, encoded = self.insert_v2_fixture_record(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                """,
                (record.recipe_id, encoded.sha256, b"{}"),
            )
            for sequence in range(2):
                cursor = connection.execute(
                    """
                    INSERT INTO recipe_events (
                        recipe_id, event_type, occurred_at_utc,
                        record_sha256, revision, details_json
                    ) VALUES (?, 'validation_failed', ?, ?, 1, ?)
                    """,
                    (
                        record.recipe_id,
                        f"2026-07-14T00:00:0{sequence + 2}Z",
                        encoded.sha256,
                        b'{"failure_code":"matched_pre_cutover_failure"}',
                    ),
                )
            cutoff_event_id = cursor.lastrowid

        migrate_database(pool, target_version=7)
        with pool.transaction(mode="read") as connection:
            cutover = connection.execute(
                """
                SELECT record_sha256, revision, failed_attempt_count,
                       cutoff_event_id
                FROM recipe_audit_cutovers
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
        self.assertEqual(
            tuple(cutover),
            (encoded.sha256, 3, 2, cutoff_event_id),
        )

        migrate_database(pool, target_version=8)
        report = SQLiteRecipeRepository(pool).validate()
        self.assertEqual(report["retained_pre_cutover_event_count"], 3)
        self.assertEqual(report["fully_verified_event_count"], 0)

    def test_v8_recovers_a_stranded_v7_cutover_without_dropping_evidence(
        self,
    ) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=6)
        record, encoded = self.insert_v2_fixture_record(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                """,
                (record.recipe_id, encoded.sha256, b"{}"),
            )
            for sequence in range(3):
                connection.execute(
                    """
                    INSERT INTO recipe_events (
                        recipe_id, event_type, occurred_at_utc,
                        record_sha256, revision, details_json
                    ) VALUES (?, 'validation_failed', ?, ?, 1, ?)
                    """,
                    (
                        record.recipe_id,
                        f"2026-07-14T00:00:0{sequence + 2}Z",
                        encoded.sha256,
                        b'{"failure_code":"excess_pre_cutover_failure"}',
                    ),
                )

            migration = next(item for item in MIGRATIONS if item.version == 7)
            for statement in migration.statements:
                connection.execute(statement)
            connection.execute(
                """
                INSERT INTO schema_migrations
                    (version, name, checksum, applied_at_utc, duration_ms)
                VALUES (?, ?, ?, '2026-07-14T00:00:05Z', 0)
                """,
                (migration.version, migration.name, migration.checksum),
            )
            connection.execute("PRAGMA user_version=7")

        result = migrate_database(pool, target_version=8)
        self.assertEqual(result.previous_version, 7)
        self.assertEqual(result.current_version, 8)
        self.assertEqual(result.applied_versions, (8,))
        with pool.transaction(mode="read") as connection:
            cutover = connection.execute(
                """
                SELECT failed_attempt_count, cutoff_event_id
                FROM recipe_audit_cutovers
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
            stats = connection.execute(
                """
                SELECT pass_count, attempt_count, pass_rate
                FROM recipe_stats
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
            retained_event_count = int(
                connection.execute(
                    "SELECT count(*) FROM recipe_events WHERE recipe_id = ?",
                    (record.recipe_id,),
                ).fetchone()[0]
            )
        self.assertEqual(cutover[0], 3)
        expected_pass_count = len(record.validation_history)
        expected_attempt_count = expected_pass_count + 3
        self.assertEqual(
            tuple(stats[:2]),
            (expected_pass_count, expected_attempt_count),
        )
        self.assertAlmostEqual(
            stats[2],
            expected_pass_count / expected_attempt_count,
        )
        self.assertEqual(retained_event_count, 4)

        repository = SQLiteRecipeRepository(pool)
        report = repository.validate()
        self.assertEqual(report["event_log"], "ok_with_cutovers")
        self.assertEqual(report["event_count"], 4)
        self.assertEqual(report["fully_verified_event_count"], 0)
        self.assertEqual(report["retained_pre_cutover_event_count"], 4)
        self.assertEqual(report["cutover_count"], 1)

        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                UPDATE recipe_audit_cutovers
                SET failed_attempt_count = 2
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)
        with self.assertRaises(DatabaseIntegrityError):
            repository.verify_event_log()

    def test_v9_reconciles_an_already_ledgered_v8_without_python_hooks(
        self,
    ) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=6)
        record, encoded = self.insert_v2_fixture_record(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                """,
                (record.recipe_id, encoded.sha256, b"{}"),
            )
            for sequence in range(2):
                cursor = connection.execute(
                    """
                    INSERT INTO recipe_events (
                        recipe_id, event_type, occurred_at_utc,
                        record_sha256, revision, details_json
                    ) VALUES (?, 'validation_failed', ?, ?, 1, ?)
                    """,
                    (
                        record.recipe_id,
                        f"2026-07-14T00:00:0{sequence + 2}Z",
                        encoded.sha256,
                        b'{"failure_code":"pre_v9_failure"}',
                    ),
                )
            cutoff_event_id = cursor.lastrowid
            for version in (7, 8):
                migration = next(
                    item for item in MIGRATIONS if item.version == version
                )
                for statement in migration.statements:
                    connection.execute(statement)
                connection.execute(
                    """
                    INSERT INTO schema_migrations
                        (version, name, checksum, applied_at_utc, duration_ms)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (
                        migration.version,
                        migration.name,
                        migration.checksum,
                        f"2026-07-14T00:00:0{version}Z",
                    ),
                )
                connection.execute(f"PRAGMA user_version={version}")

        self.assertEqual(_status_version(migration_status(pool)), 8)
        with pool.transaction(mode="read") as connection:
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM recipe_audit_cutovers WHERE recipe_id = ?",
                    (record.recipe_id,),
                ).fetchone()
            )

        result = migrate_database(pool, target_version=9)
        self.assertEqual(result.previous_version, 8)
        self.assertEqual(result.current_version, 9)
        self.assertEqual(result.applied_versions, (9,))
        with pool.transaction(mode="read") as connection:
            cutover = connection.execute(
                """
                SELECT record_sha256, revision, failed_attempt_count,
                       cutoff_event_id, reason
                FROM recipe_audit_cutovers
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()
            ledger_checksum = connection.execute(
                "SELECT checksum FROM schema_migrations WHERE version = 9"
            ).fetchone()[0]
            triggers = connection.execute(
                """
                SELECT name
                FROM sqlite_schema
                WHERE type = 'trigger'
                  AND name IN (
                      'trg_recipe_audit_cutovers_timestamp_insert',
                      'trg_recipe_audit_cutovers_timestamp_update'
                  )
                ORDER BY name
                """
            ).fetchall()
        self.assertEqual(
            tuple(cutover),
            (
                encoded.sha256,
                3,
                2,
                cutoff_event_id,
                "pre_audit_events",
            ),
        )
        self.assertEqual(
            ledger_checksum,
            next(item for item in MIGRATIONS if item.version == 9).checksum,
        )
        self.assertEqual(
            [row[0] for row in triggers],
            [
                "trg_recipe_audit_cutovers_timestamp_insert",
                "trg_recipe_audit_cutovers_timestamp_update",
            ],
        )

    def test_current_schema_rejects_a_deleted_creation_root(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        record, encoded = self.insert_v2_fixture_record(pool)
        with pool.transaction(mode="write") as connection:
            creation = connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                """,
                (record.recipe_id, encoded.sha256, b"{}"),
            )
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'replaced', '2026-07-14T00:00:02Z', ?, 2, ?)
                """,
                (
                    record.recipe_id,
                    encoded.sha256,
                    b'{"source":"legacy_import"}',
                ),
            )
            connection.execute(
                """
                INSERT INTO recipe_events (
                    recipe_id, event_type, occurred_at_utc,
                    record_sha256, revision, details_json
                ) VALUES (?, 'admitted', '2026-07-14T00:00:03Z', ?, 3, ?)
                """,
                (
                    record.recipe_id,
                    encoded.sha256,
                    b'{"containment_backend":"test","validation_id":"val-test"}',
                ),
            )
            for sequence in range(2):
                connection.execute(
                    """
                    INSERT INTO recipe_events (
                        recipe_id, event_type, occurred_at_utc,
                        record_sha256, revision, details_json
                    ) VALUES (?, 'validation_failed', ?, ?, 3, ?)
                    """,
                    (
                        record.recipe_id,
                        f"2026-07-14T00:00:0{sequence + 4}Z",
                        encoded.sha256,
                        b'{"failure_code":"creation_root_test"}',
                    ),
                )

        self.assertTrue(_validation_succeeded(validate_database(pool)))
        with pool.transaction(mode="write") as connection:
            connection.execute(
                "DELETE FROM recipe_events WHERE event_id = ?",
                (creation.lastrowid,),
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def test_v8_unsafe_second_candidate_rolls_back_first_repair(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=6)
        template, encoded = self.insert_v2_fixture_record(pool)
        migration = next(item for item in MIGRATIONS if item.version == 7)
        candidates = ("rcp-a-safe", "rcp-z-unsafe")
        with pool.transaction(mode="write") as connection:
            for recipe_id in candidates:
                connection.execute(
                    """
                    INSERT INTO recipe_records (
                        recipe_id, schema_version, display_name, part_family,
                        admission_status, source_sha256, license_id,
                        license_approval_status, redistribution,
                        provenance_origin, created_at_utc, record_json,
                        record_sha256, revision, updated_at_utc
                    )
                    SELECT ?, schema_version, display_name, part_family,
                           admission_status, source_sha256, license_id,
                           license_approval_status, redistribution,
                           provenance_origin, created_at_utc, record_json,
                           record_sha256, revision, updated_at_utc
                    FROM recipe_records
                    WHERE recipe_id = ?
                    """,
                    (recipe_id, template.recipe_id),
                )
                connection.execute(
                    """
                    INSERT INTO recipe_stats (
                        recipe_id, pass_count, attempt_count,
                        pass_rate, last_pass_at_utc
                    ) VALUES (?, 0, 2, 0.0, NULL)
                    """,
                    (recipe_id,),
                )
                connection.execute(
                    """
                    INSERT INTO recipe_events (
                        recipe_id, event_type, occurred_at_utc,
                        record_sha256, revision, details_json
                    ) VALUES (?, 'inserted', '2026-07-14T00:00:01Z', ?, 1, ?)
                    """,
                    (recipe_id, encoded.sha256, b"{}"),
                )
                for sequence in range(3):
                    cursor = connection.execute(
                        """
                        INSERT INTO recipe_events (
                            recipe_id, event_type, occurred_at_utc,
                            record_sha256, revision, details_json
                        ) VALUES (?, 'validation_failed', ?, ?, 1, ?)
                        """,
                        (
                            recipe_id,
                            f"2026-07-14T00:00:0{sequence + 2}Z",
                            encoded.sha256,
                            b'{"failure_code":"stranded_v7_failure"}',
                        ),
                    )
                connection.execute(
                    """
                    INSERT INTO recipe_audit_cutovers (
                        recipe_id, cutover_at_utc, record_sha256, revision,
                        failed_attempt_count, cutoff_event_id
                    ) VALUES (?, '2026-07-14T00:00:05Z', ?, 3, 2, ?)
                    """,
                    (recipe_id, encoded.sha256, cursor.lastrowid),
                )

            connection.execute(
                """
                UPDATE recipe_stats
                SET attempt_count = 3
                WHERE recipe_id = 'rcp-z-unsafe'
                """
            )
            for statement in migration.statements:
                connection.execute(statement)
            connection.execute(
                """
                INSERT INTO schema_migrations
                    (version, name, checksum, applied_at_utc, duration_ms)
                VALUES (?, ?, ?, '2026-07-14T00:00:06Z', 0)
                """,
                (migration.version, migration.name, migration.checksum),
            )
            connection.execute("PRAGMA user_version=7")

        def recovery_snapshot() -> tuple[tuple[object, ...], ...]:
            with pool.transaction(mode="read") as connection:
                rows = connection.execute(
                    """
                    SELECT cutovers.recipe_id,
                           cutovers.failed_attempt_count,
                           stats.pass_count, stats.attempt_count, stats.pass_rate
                    FROM recipe_audit_cutovers AS cutovers
                    JOIN recipe_stats AS stats USING (recipe_id)
                    WHERE cutovers.recipe_id IN ('rcp-a-safe', 'rcp-z-unsafe')
                    ORDER BY cutovers.recipe_id
                    """
                ).fetchall()
            return tuple(tuple(row) for row in rows)

        before = recovery_snapshot()
        with self.assertRaises(DatabaseIntegrityError) as caught:
            migrate_database(pool, target_version=8)
        self.assertEqual(_status_version(migration_status(pool)), 7)
        self.assertEqual(recovery_snapshot(), before)
        self.assertEqual(
            getattr(caught.exception, "migration_applied_versions"),
            (),
        )
        with pool.transaction(mode="read") as connection:
            version_eight = connection.execute(
                "SELECT 1 FROM schema_migrations WHERE version = 8"
            ).fetchone()
            guard = connection.execute(
                """
                SELECT 1
                FROM sqlite_schema
                WHERE name = 'recipe_migration_v8_audit_guard'
                """
            ).fetchone()
        self.assertIsNone(version_eight)
        self.assertIsNone(guard)

    def test_v6_missing_statistics_failure_is_atomic(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=2)
        record, _ = self.insert_v2_fixture_record(pool, include_children=False)
        migrate_database(pool, target_version=5)

        with self.assertRaises(DatabaseIntegrityError):
            migrate_database(pool)

        self.assertEqual(_status_version(migration_status(pool)), 5)
        with pool.transaction(mode="read") as connection:
            row = connection.execute(
                "SELECT recipe_id FROM recipe_records WHERE recipe_id = ?",
                (record.recipe_id,),
            ).fetchone()
            objects = {
                item[0]
                for item in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_schema
                    WHERE type = 'table'
                    """
                ).fetchall()
            }
        self.assertEqual(row[0], record.recipe_id)
        self.assertNotIn("recipe_audit_cutovers", objects)
        self.assertNotIn("recipe_migration_v6_guard", objects)

    def test_v6_malformed_baseline_timestamp_failure_is_atomic(self) -> None:
        pool = self.make_pool()
        migrate_database(pool, target_version=2)
        record, _ = self.insert_v2_fixture_record(
            pool,
            updated_at_utc="2026-13-01T00:00:00Z",
        )
        migrate_database(pool, target_version=5)

        with self.assertRaises(DatabaseIntegrityError):
            migrate_database(pool)

        self.assertEqual(_status_version(migration_status(pool)), 5)
        with pool.transaction(mode="read") as connection:
            baseline_at_utc = connection.execute(
                """
                SELECT baseline_at_utc
                FROM recipe_audit_baselines
                WHERE recipe_id = ?
                """,
                (record.recipe_id,),
            ).fetchone()[0]
            objects = {
                item[0]
                for item in connection.execute(
                    """
                    SELECT name
                    FROM sqlite_schema
                    WHERE type = 'table'
                    """
                ).fetchall()
            }
        self.assertEqual(baseline_at_utc, "2026-13-01T00:00:00Z")
        self.assertNotIn("recipe_audit_cutovers", objects)
        self.assertNotIn("recipe_migration_v6_guard", objects)


class ConcurrencyTests(_DatabaseTestCase):
    def test_many_readers_and_writers_finish_without_lock_errors(self) -> None:
        writer_count = 4
        reader_count = 4
        rows_per_writer = 20
        reads_per_reader = 40
        pool = self.make_pool(
            max_connections=writer_count + reader_count,
            busy_timeout_ms=5_000,
        )
        self.create_probe_table(pool)
        start = threading.Barrier(writer_count + reader_count)

        def writer(writer_id: int) -> None:
            start.wait(timeout=3.0)
            for sequence_no in range(rows_per_writer):
                with pool.transaction(mode="write") as connection:
                    connection.execute(
                        "INSERT INTO concurrency_probe VALUES (?, ?, ?)",
                        (f"writer-{writer_id}-row-{sequence_no}", writer_id, sequence_no),
                    )

        def reader() -> tuple[int, ...]:
            start.wait(timeout=3.0)
            counts: list[int] = []
            for _ in range(reads_per_reader):
                with pool.transaction(mode="read") as connection:
                    counts.append(
                        connection.execute(
                            "SELECT COUNT(*) FROM concurrency_probe"
                        ).fetchone()[0]
                    )
            return tuple(counts)

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=writer_count + reader_count
        ) as executor:
            writer_futures = [
                executor.submit(writer, writer_id) for writer_id in range(writer_count)
            ]
            reader_futures = [executor.submit(reader) for _ in range(reader_count)]
            for future in writer_futures:
                future.result(timeout=15.0)
            samples = [future.result(timeout=15.0) for future in reader_futures]

        expected_rows = writer_count * rows_per_writer
        with pool.transaction(mode="read") as connection:
            count, distinct_keys, distinct_pairs = connection.execute(
                """
                SELECT
                    COUNT(*),
                    COUNT(DISTINCT probe_key),
                    COUNT(DISTINCT printf('%d:%d', writer_id, sequence_no))
                FROM concurrency_probe
                """
            ).fetchone()
        self.assertEqual((count, distinct_keys, distinct_pairs), (expected_rows,) * 3)
        for reader_samples in samples:
            self.assertEqual(tuple(sorted(reader_samples)), reader_samples)
            self.assertTrue(all(0 <= value <= expected_rows for value in reader_samples))


class ValidationAndCorruptionTests(_DatabaseTestCase):
    def test_validate_database_runs_a_successful_quick_check(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        report = validate_database(pool)
        self.assertTrue(_validation_succeeded(report))
        self.assertEqual(len(report["query_indexes"]), 4)
        self.assertEqual(report["trigger_count"], 14)

        with pool.transaction(mode="read") as connection:
            quick_check = connection.execute("PRAGMA quick_check").fetchall()
        self.assertEqual([tuple(row) for row in quick_check], [("ok",)])

    def test_timestamp_guard_trigger_definition_is_required(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute(
                "DROP TRIGGER trg_recipe_events_timestamp_update"
            )
            connection.execute(
                """
                CREATE TRIGGER trg_recipe_events_timestamp_update
                BEFORE UPDATE OF occurred_at_utc ON recipe_events
                BEGIN
                    SELECT 1;
                END
                """
            )

        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def test_registered_index_usability_survives_analyze_statistics(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        before = validate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute("ANALYZE")
        after = validate_database(pool)
        expected = (
            "idx_recipe_records_admitted_family",
            "idx_recipe_compatibility_tag_lookup",
            "idx_recipe_stats_pass_rate",
            "idx_recipe_events_recipe_sequence",
        )
        self.assertEqual(before["query_indexes"], expected)
        self.assertEqual(after["query_indexes"], expected)

    def test_validation_rejects_same_columns_without_declared_foreign_key(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute("DROP TABLE recipe_stats")
            connection.execute(
                """
                CREATE TABLE recipe_stats (
                    recipe_id TEXT PRIMARY KEY,
                    pass_count INTEGER NOT NULL,
                    attempt_count INTEGER NOT NULL,
                    pass_rate REAL NOT NULL,
                    last_pass_at_utc TEXT
                ) STRICT
                """
            )
            connection.execute(
                """
                CREATE INDEX idx_recipe_stats_pass_rate
                ON recipe_stats(pass_rate DESC, pass_count DESC, recipe_id)
                """
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def test_validation_rejects_same_columns_without_strict_storage(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute("DROP TABLE recipe_events")
            connection.execute(
                """
                CREATE TABLE recipe_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recipe_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    occurred_at_utc TEXT NOT NULL,
                    record_sha256 TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    details_json BLOB NOT NULL,
                    FOREIGN KEY (recipe_id)
                        REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX idx_recipe_events_recipe_time
                ON recipe_events(recipe_id, occurred_at_utc DESC, event_id DESC)
                """
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def test_validation_rejects_same_columns_without_registered_checks(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute("DROP TABLE recipe_stats")
            connection.execute(
                """
                CREATE TABLE recipe_stats (
                    recipe_id TEXT PRIMARY KEY,
                    pass_count INTEGER NOT NULL,
                    attempt_count INTEGER NOT NULL,
                    pass_rate REAL NOT NULL,
                    last_pass_at_utc TEXT,
                    FOREIGN KEY (recipe_id)
                        REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
                ) STRICT
                """
            )
            connection.execute(
                """
                CREATE INDEX idx_recipe_stats_pass_rate
                ON recipe_stats(pass_rate DESC, pass_count DESC, recipe_id)
                """
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def test_validation_rejects_wrong_partial_index_predicate(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute("DROP INDEX idx_recipe_records_admitted_family")
            connection.execute(
                """
                CREATE INDEX idx_recipe_records_admitted_family
                ON recipe_records(part_family, recipe_id)
                WHERE admission_status = 'rejected'
                """
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def test_validation_rejects_wrong_index_sort_direction(self) -> None:
        pool = self.make_pool()
        migrate_database(pool)
        with pool.transaction(mode="write") as connection:
            connection.execute("DROP INDEX idx_recipe_events_recipe_time")
            connection.execute(
                """
                CREATE INDEX idx_recipe_events_recipe_time
                ON recipe_events(recipe_id, occurred_at_utc, event_id)
                """
            )
        with self.assertRaises(DatabaseIntegrityError):
            validate_database(pool)

    def assert_corruption_fails_soft(self, path: str, expected_bytes: bytes) -> None:
        pool: SQLiteConnectionPool | None = None
        try:
            with self.assertRaises(DatabaseCorruptionError):
                pool = SQLiteConnectionPool(
                    path,
                    max_connections=2,
                    busy_timeout_ms=250,
                    acquire_timeout_s=1.0,
                )
                validate_database(pool)
        finally:
            if pool is not None:
                try:
                    pool.close()
                except (DatabaseClosedError, DatabaseCorruptionError):
                    pass

        with open(path, "rb") as database_file:
            self.assertEqual(database_file.read(), expected_bytes)

    def test_not_a_database_is_typed_and_never_recreated(self) -> None:
        path = self.database_path("not-a-database.sqlite3")
        invalid_bytes = b"this is deliberately not a SQLite database\n" * 16
        with open(path, "wb") as database_file:
            database_file.write(invalid_bytes)

        self.assert_corruption_fails_soft(path, invalid_bytes)

    def test_corrupt_existing_database_is_typed_and_preserved(self) -> None:
        path = self.database_path("corrupt-existing.sqlite3")
        pool = self.make_pool(name="corrupt-existing.sqlite3")
        migrate_database(pool)
        pool.close()

        with open(path, "rb") as database_file:
            valid_bytes = database_file.read()
        self.assertGreater(len(valid_bytes), 100)
        corrupt_bytes = (b"X" * 16) + valid_bytes[16:]
        with open(path, "wb") as database_file:
            database_file.write(corrupt_bytes)

        self.assert_corruption_fails_soft(path, corrupt_bytes)


if __name__ == "__main__":
    unittest.main()
