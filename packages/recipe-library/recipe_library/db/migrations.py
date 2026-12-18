"""Checksummed, forward-only schema registry for the SQLite recipe database."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final, Mapping

from .audit import (
    SHA256,
    AuditSeed,
    AuditSequenceError,
    AuditState,
    ValidatedEventRow,
    replay_validated_events,
    validate_event_rows,
    validate_utc_second,
)
from .connection import SQLiteConnectionPool
from .errors import (
    DatabaseCorruptionError,
    DatabaseIntegrityError,
    MigrationChecksumError,
    MigrationError,
    RecipeDatabaseError,
    SchemaVersionError,
)


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]
    hook_revision: str | None = None

    @property
    def checksum(self) -> str:
        payload = "\n\n".join(statement.strip() for statement in self.statements)
        if self.hook_revision is not None:
            payload = f"{payload}\n\n-- python-hook:{self.hook_revision}"
        return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class MigrationStatus:
    current_version: int
    latest_version: int
    applied_versions: tuple[int, ...]


@dataclass(frozen=True)
class MigrationResult:
    previous_version: int
    current_version: int
    applied_versions: tuple[int, ...]


@dataclass(frozen=True)
class _CutoverFailureOverrun:
    recipe_id: str
    cutover_at_utc: str
    cutover_revision: int
    cutover_sha256: str
    failed_attempt_count: int
    cutoff_event_id: int
    prefix_failure_count: int
    total_failure_count: int
    pass_count: int | None
    attempt_count: int | None
    validation_count: int
    record_revision: int | None
    record_sha256: str | None
    terminal_revision: int
    terminal_sha256: str
    reason: str
    anchor_exists: bool
    baseline_exists: bool


_SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    name TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 128),
    checksum TEXT NOT NULL CHECK (
        length(checksum) = 64 AND checksum NOT GLOB '*[^0-9a-f]*'
    ),
    applied_at_utc TEXT NOT NULL CHECK (length(applied_at_utc) = 20),
    duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0)
) STRICT
"""

_AUDIT_REPLAY_RECONCILIATION_V1: Final = "audit_replay_reconciliation_v1"
_KNOWN_HOOK_REVISIONS: Final = frozenset({_AUDIT_REPLAY_RECONCILIATION_V1})


MIGRATIONS = (
    Migration(
        version=1,
        name="legacy_ingestion_registry",
        statements=(
            """
            CREATE TABLE IF NOT EXISTS recipes (
                id TEXT PRIMARY KEY
                    CHECK(length(id) = 64 AND id NOT GLOB '*[^0-9a-f]*'),
                intent_description TEXT NOT NULL CHECK(length(intent_description) > 0),
                tags TEXT NOT NULL,
                parameter_schema TEXT NOT NULL CHECK(length(parameter_schema) >= 2),
                source_code TEXT NOT NULL CHECK(length(source_code) > 0),
                pass_count INTEGER NOT NULL DEFAULT 0 CHECK(pass_count >= 0),
                fail_count INTEGER NOT NULL DEFAULT 0 CHECK(fail_count >= 0),
                provenance TEXT NOT NULL CHECK(length(provenance) > 0)
            ) WITHOUT ROWID
            """,
            "CREATE INDEX IF NOT EXISTS idx_recipes_provenance ON recipes(provenance)",
            """
            CREATE INDEX IF NOT EXISTS idx_recipes_validation_counts
            ON recipes(fail_count, pass_count DESC)
            """,
        ),
    ),
    Migration(
        version=2,
        name="canonical_recipe_registry",
        statements=(
            """
            CREATE TABLE recipe_records (
                recipe_id TEXT PRIMARY KEY CHECK (
                    length(recipe_id) BETWEEN 5 AND 64 AND recipe_id LIKE 'rcp-%'
                ),
                schema_version TEXT NOT NULL CHECK (schema_version = 'lattice.recipe.v1'),
                display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 256),
                part_family TEXT NOT NULL CHECK (length(part_family) BETWEEN 1 AND 64),
                admission_status TEXT NOT NULL CHECK (
                    admission_status IN ('quarantined', 'admitted', 'rejected')
                ),
                source_sha256 TEXT NOT NULL CHECK (
                    length(source_sha256) = 64
                    AND source_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                license_id TEXT NOT NULL CHECK (length(license_id) BETWEEN 1 AND 128),
                license_approval_status TEXT NOT NULL CHECK (
                    license_approval_status IN ('pending', 'approved', 'rejected')
                ),
                redistribution TEXT NOT NULL CHECK (
                    redistribution IN ('unknown', 'allowed', 'prohibited')
                ),
                provenance_origin TEXT NOT NULL CHECK (
                    provenance_origin IN ('local_hand_authored', 'measured_learning')
                ),
                created_at_utc TEXT NOT NULL CHECK (length(created_at_utc) = 20),
                record_json BLOB NOT NULL CHECK (typeof(record_json) = 'blob'),
                record_sha256 TEXT NOT NULL CHECK (
                    length(record_sha256) = 64
                    AND record_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                revision INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
                updated_at_utc TEXT NOT NULL CHECK (length(updated_at_utc) = 20)
            ) STRICT
            """,
            """
            CREATE TABLE recipe_compatibility_tags (
                recipe_id TEXT NOT NULL,
                tag_kind TEXT NOT NULL CHECK (tag_kind IN ('interface', 'feature', 'process')),
                tag TEXT NOT NULL CHECK (length(tag) BETWEEN 1 AND 64),
                PRIMARY KEY (recipe_id, tag_kind, tag),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            CREATE TABLE recipe_parameters (
                recipe_id TEXT NOT NULL,
                ordinal INTEGER NOT NULL CHECK (ordinal BETWEEN 0 AND 31),
                parameter_key TEXT NOT NULL CHECK (length(parameter_key) BETWEEN 1 AND 64),
                parameter_kind TEXT NOT NULL CHECK (
                    parameter_kind IN ('number', 'integer', 'boolean', 'enum')
                ),
                required INTEGER NOT NULL CHECK (required IN (0, 1)),
                spec_json BLOB NOT NULL CHECK (typeof(spec_json) = 'blob'),
                PRIMARY KEY (recipe_id, parameter_key),
                UNIQUE (recipe_id, ordinal),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            CREATE TABLE recipe_expected_outputs (
                recipe_id TEXT NOT NULL,
                ordinal INTEGER NOT NULL CHECK (ordinal BETWEEN 0 AND 2),
                output_kind TEXT NOT NULL CHECK (
                    output_kind IN ('geometry_facts', 'step', 'stl')
                ),
                PRIMARY KEY (recipe_id, output_kind),
                UNIQUE (recipe_id, ordinal),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            CREATE TABLE recipe_rejection_reasons (
                recipe_id TEXT NOT NULL,
                reason TEXT NOT NULL CHECK (length(reason) BETWEEN 1 AND 64),
                PRIMARY KEY (recipe_id, reason),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            CREATE TABLE recipe_validations (
                validation_id TEXT PRIMARY KEY CHECK (
                    length(validation_id) BETWEEN 5 AND 64 AND validation_id LIKE 'val-%'
                ),
                recipe_id TEXT NOT NULL,
                result TEXT NOT NULL CHECK (result = 'PASS'),
                measurement_mode TEXT NOT NULL CHECK (measurement_mode = 'geometry-derived'),
                source_generation_id TEXT NOT NULL CHECK (
                    length(source_generation_id) BETWEEN 5 AND 96
                    AND source_generation_id LIKE 'gen-%'
                ),
                measured_at_utc TEXT NOT NULL CHECK (length(measured_at_utc) = 20),
                recipe_source_sha256 TEXT NOT NULL CHECK (
                    length(recipe_source_sha256) = 64
                    AND recipe_source_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                generation_manifest_sha256 TEXT NOT NULL CHECK (
                    length(generation_manifest_sha256) = 64
                    AND generation_manifest_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                exact_inputs_sha256 TEXT NOT NULL CHECK (
                    length(exact_inputs_sha256) = 64
                    AND exact_inputs_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                script_sha256 TEXT NOT NULL CHECK (
                    length(script_sha256) = 64
                    AND script_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                facts_sha256 TEXT NOT NULL CHECK (
                    length(facts_sha256) = 64
                    AND facts_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                geometry_sha256 TEXT NOT NULL CHECK (
                    length(geometry_sha256) = 64
                    AND geometry_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                evidence_sha256 TEXT NOT NULL CHECK (
                    length(evidence_sha256) = 64
                    AND evidence_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                license_sha256 TEXT NOT NULL CHECK (
                    length(license_sha256) = 64
                    AND license_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                provenance_sha256 TEXT NOT NULL CHECK (
                    length(provenance_sha256) = 64
                    AND provenance_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            CREATE TABLE recipe_stats (
                recipe_id TEXT PRIMARY KEY,
                pass_count INTEGER NOT NULL CHECK (pass_count >= 0),
                attempt_count INTEGER NOT NULL CHECK (
                    attempt_count >= 0 AND attempt_count >= pass_count
                ),
                pass_rate REAL NOT NULL CHECK (pass_rate >= 0.0 AND pass_rate <= 1.0),
                last_pass_at_utc TEXT,
                CHECK (
                    (attempt_count = 0 AND pass_count = 0 AND pass_rate = 0.0)
                    OR (
                        attempt_count > 0
                        AND abs(
                            pass_rate - (CAST(pass_count AS REAL) / attempt_count)
                        ) < 0.000000000001
                    )
                ),
                CHECK (
                    (pass_count = 0 AND last_pass_at_utc IS NULL)
                    OR (pass_count > 0 AND length(last_pass_at_utc) = 20)
                ),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
        ),
    ),
    Migration(
        version=3,
        name="indexed_queries_and_audit_events",
        statements=(
            """
            CREATE TABLE recipe_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipe_id TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (
                    event_type IN (
                        'inserted', 'imported', 'replaced', 'rejected',
                        'admitted', 'validation_failed'
                    )
                ),
                occurred_at_utc TEXT NOT NULL CHECK (length(occurred_at_utc) = 20),
                record_sha256 TEXT NOT NULL CHECK (
                    length(record_sha256) = 64
                    AND record_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                revision INTEGER NOT NULL CHECK (revision >= 1),
                details_json BLOB NOT NULL CHECK (typeof(details_json) = 'blob'),
                FOREIGN KEY (recipe_id) REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            CREATE INDEX idx_recipe_records_admitted_family
            ON recipe_records(part_family, recipe_id)
            WHERE admission_status = 'admitted'
            """,
            """
            CREATE INDEX idx_recipe_records_source_sha256
            ON recipe_records(source_sha256, recipe_id)
            """,
            """
            CREATE INDEX idx_recipe_compatibility_tag_lookup
            ON recipe_compatibility_tags(tag_kind, tag, recipe_id)
            """,
            """
            CREATE INDEX idx_recipe_validations_recency
            ON recipe_validations(recipe_id, measured_at_utc DESC, validation_id)
            """,
            """
            CREATE INDEX idx_recipe_stats_pass_rate
            ON recipe_stats(pass_rate DESC, pass_count DESC, recipe_id)
            """,
            """
            CREATE INDEX idx_recipe_events_recipe_time
            ON recipe_events(recipe_id, occurred_at_utc DESC, event_id DESC)
            """,
        ),
    ),
    Migration(
        version=4,
        name="audit_sequence_lookup",
        statements=(
            """
            CREATE INDEX idx_recipe_events_recipe_sequence
            ON recipe_events(recipe_id, event_id DESC)
            """,
        ),
    ),
    Migration(
        version=5,
        name="pre_audit_record_baselines",
        statements=(
            """
            CREATE TABLE recipe_audit_baselines (
                recipe_id TEXT PRIMARY KEY,
                baseline_at_utc TEXT NOT NULL CHECK (length(baseline_at_utc) = 20),
                record_sha256 TEXT NOT NULL CHECK (
                    length(record_sha256) = 64
                    AND record_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                revision INTEGER NOT NULL CHECK (revision >= 1),
                failed_attempt_count INTEGER NOT NULL CHECK (failed_attempt_count >= 0),
                reason TEXT NOT NULL DEFAULT 'pre_audit_registry' CHECK (
                    reason = 'pre_audit_registry'
                ),
                FOREIGN KEY (recipe_id)
                    REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            INSERT INTO recipe_audit_baselines (
                recipe_id,
                baseline_at_utc,
                record_sha256,
                revision,
                failed_attempt_count
            )
            SELECT records.recipe_id,
                   records.updated_at_utc,
                   records.record_sha256,
                   records.revision,
                   stats.attempt_count - stats.pass_count
            FROM recipe_records AS records
            JOIN recipe_stats AS stats USING (recipe_id)
            WHERE NOT EXISTS (
                SELECT 1
                FROM recipe_events AS events
                WHERE events.recipe_id = records.recipe_id
            )
            """,
        ),
    ),
    Migration(
        version=6,
        name="pre_audit_event_cutovers",
        statements=(
            """
            CREATE TABLE recipe_migration_v6_guard (
                ok INTEGER PRIMARY KEY CHECK (ok = 1)
            ) STRICT
            """,
            """
            INSERT INTO recipe_migration_v6_guard (ok)
            SELECT CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM recipe_records AS records
                    LEFT JOIN recipe_stats AS stats USING (recipe_id)
                    WHERE stats.recipe_id IS NULL
                ) OR EXISTS (
                    SELECT 1
                    FROM schema_migrations
                    WHERE substr(applied_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(applied_at_utc)
                            ) = applied_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_records
                    WHERE substr(created_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(created_at_utc)
                            ) = created_at_utc,
                            0
                       ) = 0
                       OR substr(updated_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(updated_at_utc)
                            ) = updated_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_validations
                    WHERE substr(measured_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(measured_at_utc)
                            ) = measured_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_stats
                    WHERE last_pass_at_utc IS NOT NULL
                      AND (
                          substr(last_pass_at_utc, 1, 4)
                              NOT BETWEEN '0001' AND '9999'
                          OR coalesce(
                              strftime(
                                  '%Y-%m-%dT%H:%M:%SZ', julianday(last_pass_at_utc)
                              ) = last_pass_at_utc,
                              0
                          ) = 0
                      )
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_events
                    WHERE substr(occurred_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(occurred_at_utc)
                            ) = occurred_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_audit_baselines
                    WHERE substr(baseline_at_utc, 1, 4)
                              NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(baseline_at_utc)
                            ) = baseline_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_records AS records
                    JOIN recipe_stats AS stats USING (recipe_id)
                    JOIN (
                        SELECT recipe_id, count(*) AS logged_failures
                        FROM recipe_events
                        WHERE event_type = 'validation_failed'
                        GROUP BY recipe_id
                    ) AS failures USING (recipe_id)
                    WHERE failures.logged_failures
                        > stats.attempt_count - stats.pass_count
                )
                THEN 0
                ELSE 1
            END
            """,
            "DROP TABLE recipe_migration_v6_guard",
            """
            INSERT INTO recipe_audit_baselines (
                recipe_id,
                baseline_at_utc,
                record_sha256,
                revision,
                failed_attempt_count
            )
            SELECT records.recipe_id,
                   records.updated_at_utc,
                   records.record_sha256,
                   records.revision,
                   stats.attempt_count - stats.pass_count
            FROM recipe_records AS records
            JOIN recipe_stats AS stats USING (recipe_id)
            WHERE NOT EXISTS (
                SELECT 1
                FROM recipe_audit_baselines AS baselines
                WHERE baselines.recipe_id = records.recipe_id
            )
            AND NOT EXISTS (
                SELECT 1
                FROM recipe_events AS events
                WHERE events.recipe_id = records.recipe_id
            )
            """,
            """
            WITH first_events AS (
                SELECT events.*
                FROM recipe_events AS events
                JOIN (
                    SELECT recipe_id, min(event_id) AS event_id
                    FROM recipe_events
                    GROUP BY recipe_id
                ) AS first_event USING (recipe_id, event_id)
            ), failure_counts AS (
                SELECT recipe_id, count(*) AS logged_failures
                FROM recipe_events
                WHERE event_type = 'validation_failed'
                GROUP BY recipe_id
            )
            INSERT INTO recipe_audit_baselines (
                recipe_id,
                baseline_at_utc,
                record_sha256,
                revision,
                failed_attempt_count
            )
            SELECT records.recipe_id,
                   first_events.occurred_at_utc,
                   first_events.record_sha256,
                   first_events.revision,
                   stats.attempt_count - stats.pass_count
                       - failure_counts.logged_failures
            FROM recipe_records AS records
            JOIN recipe_stats AS stats USING (recipe_id)
            JOIN first_events USING (recipe_id)
            JOIN failure_counts USING (recipe_id)
            WHERE first_events.event_type = 'validation_failed'
              AND NOT EXISTS (
                  SELECT 1
                  FROM recipe_audit_baselines AS baselines
                  WHERE baselines.recipe_id = records.recipe_id
              )
            """,
            """
            CREATE TABLE recipe_audit_cutovers (
                recipe_id TEXT PRIMARY KEY,
                cutover_at_utc TEXT NOT NULL CHECK (
                    length(cutover_at_utc) = 20
                    AND substr(cutover_at_utc, 1, 4) BETWEEN '0001' AND '9999'
                    AND coalesce(
                        strftime(
                            '%Y-%m-%dT%H:%M:%SZ', julianday(cutover_at_utc)
                        ) = cutover_at_utc,
                        0
                    ) = 1
                ),
                record_sha256 TEXT NOT NULL CHECK (
                    length(record_sha256) = 64
                    AND record_sha256 NOT GLOB '*[^0-9a-f]*'
                ),
                revision INTEGER NOT NULL CHECK (revision >= 1),
                failed_attempt_count INTEGER NOT NULL CHECK (failed_attempt_count >= 0),
                cutoff_event_id INTEGER NOT NULL CHECK (cutoff_event_id > 0),
                reason TEXT NOT NULL DEFAULT 'pre_audit_events' CHECK (
                    reason = 'pre_audit_events'
                ),
                FOREIGN KEY (recipe_id)
                    REFERENCES recipe_records(recipe_id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            INSERT INTO recipe_audit_cutovers (
                recipe_id,
                cutover_at_utc,
                record_sha256,
                revision,
                failed_attempt_count,
                cutoff_event_id
            )
            SELECT records.recipe_id,
                   strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   records.record_sha256,
                   records.revision,
                   stats.attempt_count - stats.pass_count,
                   event_bounds.cutoff_event_id
            FROM recipe_records AS records
            JOIN recipe_stats AS stats USING (recipe_id)
            JOIN (
                SELECT recipe_id, max(event_id) AS cutoff_event_id
                FROM recipe_events
                GROUP BY recipe_id
            ) AS event_bounds USING (recipe_id)
            WHERE NOT EXISTS (
                SELECT 1
                FROM recipe_audit_baselines AS baselines
                WHERE baselines.recipe_id = records.recipe_id
            )
            AND NOT EXISTS (
                SELECT 1
                FROM recipe_events AS first_event
                WHERE first_event.recipe_id = records.recipe_id
                  AND first_event.event_id = (
                      SELECT min(candidate.event_id)
                      FROM recipe_events AS candidate
                      WHERE candidate.recipe_id = records.recipe_id
                  )
                  AND first_event.event_type IN ('inserted', 'imported')
                  AND first_event.revision = 1
            )
            """,
            """
            CREATE TABLE recipe_migration_v6_post_guard (
                ok INTEGER PRIMARY KEY CHECK (ok = 1)
            ) STRICT
            """,
            """
            INSERT INTO recipe_migration_v6_post_guard (ok)
            SELECT CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM recipe_audit_baselines AS baselines
                    JOIN recipe_audit_cutovers AS cutovers USING (recipe_id)
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_records AS records
                    LEFT JOIN recipe_audit_baselines AS baselines USING (recipe_id)
                    LEFT JOIN recipe_audit_cutovers AS cutovers USING (recipe_id)
                    WHERE baselines.recipe_id IS NULL
                      AND cutovers.recipe_id IS NULL
                      AND NOT EXISTS (
                          SELECT 1
                          FROM recipe_events AS first_event
                          WHERE first_event.recipe_id = records.recipe_id
                            AND first_event.event_id = (
                                SELECT min(candidate.event_id)
                                FROM recipe_events AS candidate
                                WHERE candidate.recipe_id = records.recipe_id
                            )
                            AND first_event.event_type IN ('inserted', 'imported')
                            AND first_event.revision = 1
                      )
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_audit_baselines AS baselines
                    JOIN recipe_events AS events USING (recipe_id)
                    WHERE events.event_type IN ('inserted', 'imported')
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_audit_baselines AS baselines
                    JOIN recipe_stats AS stats USING (recipe_id)
                    WHERE baselines.failed_attempt_count + (
                        SELECT count(*)
                        FROM recipe_events AS failures
                        WHERE failures.recipe_id = baselines.recipe_id
                          AND failures.event_type = 'validation_failed'
                    ) != stats.attempt_count - stats.pass_count
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_audit_cutovers AS cutovers
                    JOIN recipe_records AS records USING (recipe_id)
                    JOIN recipe_stats AS stats USING (recipe_id)
                    WHERE cutovers.record_sha256 != records.record_sha256
                       OR cutovers.revision != records.revision
                       OR cutovers.cutoff_event_id != (
                            SELECT max(events.event_id)
                            FROM recipe_events AS events
                            WHERE events.recipe_id = cutovers.recipe_id
                       )
                       OR NOT EXISTS (
                            SELECT 1
                            FROM recipe_events AS anchor
                            WHERE anchor.recipe_id = cutovers.recipe_id
                              AND anchor.event_id = cutovers.cutoff_event_id
                       )
                       OR cutovers.failed_attempt_count + (
                            SELECT count(*)
                            FROM recipe_events AS failures
                            WHERE failures.recipe_id = cutovers.recipe_id
                              AND failures.event_type = 'validation_failed'
                              AND failures.event_id > cutovers.cutoff_event_id
                       ) != stats.attempt_count - stats.pass_count
                )
                THEN 0
                ELSE 1
            END
            """,
            "DROP TABLE recipe_migration_v6_post_guard",
        ),
    ),
    Migration(
        version=7,
        name="timestamp_guards_and_audit_reconciliation",
        statements=(
            """
            WITH event_bounds AS (
                SELECT recipe_id,
                       min(event_id) AS first_event_id,
                       max(event_id) AS cutoff_event_id
                FROM recipe_events
                GROUP BY recipe_id
            )
            INSERT INTO recipe_audit_cutovers (
                recipe_id,
                cutover_at_utc,
                record_sha256,
                revision,
                failed_attempt_count,
                cutoff_event_id
            )
            SELECT records.recipe_id,
                   strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   records.record_sha256,
                   records.revision,
                   stats.attempt_count - stats.pass_count,
                   event_bounds.cutoff_event_id
            FROM recipe_records AS records
            JOIN recipe_stats AS stats USING (recipe_id)
            JOIN event_bounds USING (recipe_id)
            JOIN recipe_events AS first_event
              ON first_event.recipe_id = records.recipe_id
             AND first_event.event_id = event_bounds.first_event_id
            WHERE first_event.event_type IN ('inserted', 'imported')
              AND first_event.revision = 1
              AND (
                  SELECT count(*)
                  FROM recipe_events AS failures
                  WHERE failures.recipe_id = records.recipe_id
                    AND failures.event_type = 'validation_failed'
              ) != stats.attempt_count - stats.pass_count
              AND NOT EXISTS (
                  SELECT 1
                  FROM recipe_audit_baselines AS baselines
                  WHERE baselines.recipe_id = records.recipe_id
              )
              AND NOT EXISTS (
                  SELECT 1
                  FROM recipe_audit_cutovers AS cutovers
                  WHERE cutovers.recipe_id = records.recipe_id
              )
            """,
            """
            CREATE TABLE recipe_migration_v7_timestamp_guard (
                ok INTEGER PRIMARY KEY CHECK (ok = 1)
            ) STRICT
            """,
            """
            INSERT INTO recipe_migration_v7_timestamp_guard (ok)
            SELECT CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM schema_migrations
                    WHERE substr(applied_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(applied_at_utc)
                            ) = applied_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_records
                    WHERE substr(created_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(created_at_utc)
                            ) = created_at_utc,
                            0
                       ) = 0
                       OR substr(updated_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(updated_at_utc)
                            ) = updated_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_validations
                    WHERE substr(measured_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(measured_at_utc)
                            ) = measured_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_stats
                    WHERE last_pass_at_utc IS NOT NULL
                      AND (
                          substr(last_pass_at_utc, 1, 4)
                              NOT BETWEEN '0001' AND '9999'
                          OR coalesce(
                              strftime(
                                  '%Y-%m-%dT%H:%M:%SZ', julianday(last_pass_at_utc)
                              ) = last_pass_at_utc,
                              0
                          ) = 0
                      )
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_events
                    WHERE substr(occurred_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(occurred_at_utc)
                            ) = occurred_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_audit_baselines
                    WHERE substr(baseline_at_utc, 1, 4)
                              NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(baseline_at_utc)
                            ) = baseline_at_utc,
                            0
                       ) = 0
                ) OR EXISTS (
                    SELECT 1
                    FROM recipe_audit_cutovers
                    WHERE substr(cutover_at_utc, 1, 4)
                              NOT BETWEEN '0001' AND '9999'
                       OR coalesce(
                            strftime(
                                '%Y-%m-%dT%H:%M:%SZ', julianday(cutover_at_utc)
                            ) = cutover_at_utc,
                            0
                       ) = 0
                )
                THEN 0
                ELSE 1
            END
            """,
            "DROP TABLE recipe_migration_v7_timestamp_guard",
            """
            CREATE TRIGGER trg_schema_migrations_timestamp_insert
            BEFORE INSERT ON schema_migrations
            FOR EACH ROW
            WHEN substr(NEW.applied_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.applied_at_utc)
                  ) = NEW.applied_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'schema_migrations.applied_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_schema_migrations_timestamp_update
            BEFORE UPDATE OF applied_at_utc ON schema_migrations
            FOR EACH ROW
            WHEN substr(NEW.applied_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.applied_at_utc)
                  ) = NEW.applied_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'schema_migrations.applied_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_records_timestamps_insert
            BEFORE INSERT ON recipe_records
            FOR EACH ROW
            WHEN substr(NEW.created_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.created_at_utc)
                  ) = NEW.created_at_utc,
                  0
              ) = 0
              OR substr(NEW.updated_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.updated_at_utc)
                  ) = NEW.updated_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_records timestamps must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_records_timestamps_update
            BEFORE UPDATE OF created_at_utc, updated_at_utc ON recipe_records
            FOR EACH ROW
            WHEN substr(NEW.created_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.created_at_utc)
                  ) = NEW.created_at_utc,
                  0
              ) = 0
              OR substr(NEW.updated_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.updated_at_utc)
                  ) = NEW.updated_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_records timestamps must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_validations_timestamp_insert
            BEFORE INSERT ON recipe_validations
            FOR EACH ROW
            WHEN substr(NEW.measured_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.measured_at_utc)
                  ) = NEW.measured_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_validations.measured_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_validations_timestamp_update
            BEFORE UPDATE OF measured_at_utc ON recipe_validations
            FOR EACH ROW
            WHEN substr(NEW.measured_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.measured_at_utc)
                  ) = NEW.measured_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_validations.measured_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_stats_last_pass_timestamp_insert
            BEFORE INSERT ON recipe_stats
            FOR EACH ROW
            WHEN NEW.last_pass_at_utc IS NOT NULL
             AND (
                 substr(NEW.last_pass_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                 OR coalesce(
                     strftime(
                         '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.last_pass_at_utc)
                     ) = NEW.last_pass_at_utc,
                     0
                 ) = 0
             )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_stats.last_pass_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_stats_last_pass_timestamp_update
            BEFORE UPDATE OF last_pass_at_utc ON recipe_stats
            FOR EACH ROW
            WHEN NEW.last_pass_at_utc IS NOT NULL
             AND (
                 substr(NEW.last_pass_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
                 OR coalesce(
                     strftime(
                         '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.last_pass_at_utc)
                     ) = NEW.last_pass_at_utc,
                     0
                 ) = 0
             )
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_stats.last_pass_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_events_timestamp_insert
            BEFORE INSERT ON recipe_events
            FOR EACH ROW
            WHEN substr(NEW.occurred_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.occurred_at_utc)
                  ) = NEW.occurred_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_events.occurred_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_events_timestamp_update
            BEFORE UPDATE OF occurred_at_utc ON recipe_events
            FOR EACH ROW
            WHEN substr(NEW.occurred_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.occurred_at_utc)
                  ) = NEW.occurred_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_events.occurred_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_audit_baselines_timestamp_insert
            BEFORE INSERT ON recipe_audit_baselines
            FOR EACH ROW
            WHEN substr(NEW.baseline_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.baseline_at_utc)
                  ) = NEW.baseline_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_audit_baselines.baseline_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_audit_baselines_timestamp_update
            BEFORE UPDATE OF baseline_at_utc ON recipe_audit_baselines
            FOR EACH ROW
            WHEN substr(NEW.baseline_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.baseline_at_utc)
                  ) = NEW.baseline_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_audit_baselines.baseline_at_utc must use canonical UTC seconds'
                );
            END
            """,
        ),
    ),
    Migration(
        version=8,
        name="creation_rooted_cutover_failure_guard",
        statements=(
            """
            CREATE TABLE recipe_migration_v8_audit_guard (
                ok INTEGER PRIMARY KEY CHECK (ok = 1)
            ) STRICT
            """,
            """
            INSERT INTO recipe_migration_v8_audit_guard (ok)
            SELECT CASE
                WHEN EXISTS (
                    SELECT 1
                    FROM recipe_audit_cutovers AS cutovers
                    JOIN recipe_events AS creation_root
                      ON creation_root.recipe_id = cutovers.recipe_id
                     AND creation_root.event_id = (
                         SELECT min(events.event_id)
                         FROM recipe_events AS events
                         WHERE events.recipe_id = cutovers.recipe_id
                     )
                    WHERE creation_root.event_type IN ('inserted', 'imported')
                      AND creation_root.revision = 1
                      AND (
                          SELECT count(*)
                          FROM recipe_events AS failures
                          WHERE failures.recipe_id = cutovers.recipe_id
                            AND failures.event_type = 'validation_failed'
                            AND failures.event_id <= cutovers.cutoff_event_id
                      ) > cutovers.failed_attempt_count
                )
                THEN 0
                ELSE 1
            END
            """,
            "DROP TABLE recipe_migration_v8_audit_guard",
        ),
    ),
    Migration(
        version=9,
        name="audit_replay_reconciliation_v1",
        hook_revision=_AUDIT_REPLAY_RECONCILIATION_V1,
        statements=(
            """
            CREATE TRIGGER trg_recipe_audit_cutovers_timestamp_insert
            BEFORE INSERT ON recipe_audit_cutovers
            FOR EACH ROW
            WHEN substr(NEW.cutover_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.cutover_at_utc)
                  ) = NEW.cutover_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_audit_cutovers.cutover_at_utc must use canonical UTC seconds'
                );
            END
            """,
            """
            CREATE TRIGGER trg_recipe_audit_cutovers_timestamp_update
            BEFORE UPDATE OF cutover_at_utc ON recipe_audit_cutovers
            FOR EACH ROW
            WHEN substr(NEW.cutover_at_utc, 1, 4) NOT BETWEEN '0001' AND '9999'
              OR coalesce(
                  strftime(
                      '%Y-%m-%dT%H:%M:%SZ', julianday(NEW.cutover_at_utc)
                  ) = NEW.cutover_at_utc,
                  0
              ) = 0
            BEGIN
                SELECT RAISE(
                    ABORT,
                    'recipe_audit_cutovers.cutover_at_utc must use canonical UTC seconds'
                );
            END
            """,
        ),
    ),
)


def _normalize_sql(statement: object) -> str:
    normalized = " ".join(str(statement).casefold().split())
    normalized = normalized.replace("create index if not exists ", "create index ", 1)
    return normalized.replace("create table if not exists ", "create table ", 1)


def _registered_index_sql(index: str) -> str:
    for migration in MIGRATIONS:
        for statement in migration.statements:
            normalized = _normalize_sql(statement)
            if index.casefold() in normalized.split():
                return normalized
    raise RuntimeError(f"index {index!r} has no registered SQL statement")


def _registered_table_sql(table: str) -> str:
    for migration in MIGRATIONS:
        for statement in migration.statements:
            normalized = _normalize_sql(statement)
            if (
                normalized.startswith("create table ")
                and table.casefold() in normalized.split()
            ):
                return normalized
    raise RuntimeError(f"table {table!r} has no registered SQL statement")


def _registered_trigger_sql(trigger: str) -> str:
    prefix = f"create trigger {trigger.casefold()} "
    for migration in MIGRATIONS:
        for statement in migration.statements:
            normalized = _normalize_sql(statement)
            if normalized.startswith(prefix):
                return normalized
    raise RuntimeError(f"trigger {trigger!r} has no registered SQL statement")


_CORE_TABLES = {
    "schema_migrations",
    "recipes",
    "recipe_records",
    "recipe_compatibility_tags",
    "recipe_parameters",
    "recipe_expected_outputs",
    "recipe_rejection_reasons",
    "recipe_validations",
    "recipe_stats",
}
_CURRENT_TABLES = _CORE_TABLES | {
    "recipe_events",
    "recipe_audit_baselines",
    "recipe_audit_cutovers",
}
_CURRENT_TABLE_SQL = {
    "schema_migrations": _normalize_sql(_SCHEMA_MIGRATIONS_SQL),
    **{
        table: _registered_table_sql(table)
        for table in _CURRENT_TABLES - {"schema_migrations", "recipes"}
    },
}
_CURRENT_TABLE_OPTIONS = {
    "schema_migrations": (False, True),
    "recipes": (True, False),
    "recipe_records": (False, True),
    "recipe_compatibility_tags": (False, True),
    "recipe_parameters": (False, True),
    "recipe_expected_outputs": (False, True),
    "recipe_rejection_reasons": (False, True),
    "recipe_validations": (False, True),
    "recipe_stats": (False, True),
    "recipe_events": (False, True),
    "recipe_audit_baselines": (False, True),
    "recipe_audit_cutovers": (False, True),
}
_RECIPE_RECORD_FOREIGN_KEY = (
    ("recipe_id", "recipe_id", "recipe_records", "NO ACTION", "CASCADE", "NONE"),
)
_CURRENT_FOREIGN_KEYS = {
    "schema_migrations": (),
    "recipes": (),
    "recipe_records": (),
    "recipe_compatibility_tags": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_parameters": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_expected_outputs": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_rejection_reasons": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_validations": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_stats": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_events": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_audit_baselines": _RECIPE_RECORD_FOREIGN_KEY,
    "recipe_audit_cutovers": _RECIPE_RECORD_FOREIGN_KEY,
}
_CURRENT_TRIGGERS = {
    "trg_schema_migrations_timestamp_insert",
    "trg_schema_migrations_timestamp_update",
    "trg_recipe_records_timestamps_insert",
    "trg_recipe_records_timestamps_update",
    "trg_recipe_validations_timestamp_insert",
    "trg_recipe_validations_timestamp_update",
    "trg_recipe_stats_last_pass_timestamp_insert",
    "trg_recipe_stats_last_pass_timestamp_update",
    "trg_recipe_events_timestamp_insert",
    "trg_recipe_events_timestamp_update",
    "trg_recipe_audit_baselines_timestamp_insert",
    "trg_recipe_audit_baselines_timestamp_update",
    "trg_recipe_audit_cutovers_timestamp_insert",
    "trg_recipe_audit_cutovers_timestamp_update",
}
_CURRENT_TRIGGER_SQL = {
    trigger: _registered_trigger_sql(trigger)
    for trigger in _CURRENT_TRIGGERS
}
_CURRENT_INDEX_CONTRACTS = {
    "idx_recipes_provenance": (
        "recipes",
        False,
        False,
        (("provenance", False, "BINARY"),),
    ),
    "idx_recipes_validation_counts": (
        "recipes",
        False,
        False,
        (("fail_count", False, "BINARY"), ("pass_count", True, "BINARY")),
    ),
    "idx_recipe_records_admitted_family": (
        "recipe_records",
        False,
        True,
        (("part_family", False, "BINARY"), ("recipe_id", False, "BINARY")),
    ),
    "idx_recipe_records_source_sha256": (
        "recipe_records",
        False,
        False,
        (("source_sha256", False, "BINARY"), ("recipe_id", False, "BINARY")),
    ),
    "idx_recipe_compatibility_tag_lookup": (
        "recipe_compatibility_tags",
        False,
        False,
        (
            ("tag_kind", False, "BINARY"),
            ("tag", False, "BINARY"),
            ("recipe_id", False, "BINARY"),
        ),
    ),
    "idx_recipe_validations_recency": (
        "recipe_validations",
        False,
        False,
        (
            ("recipe_id", False, "BINARY"),
            ("measured_at_utc", True, "BINARY"),
            ("validation_id", False, "BINARY"),
        ),
    ),
    "idx_recipe_stats_pass_rate": (
        "recipe_stats",
        False,
        False,
        (
            ("pass_rate", True, "BINARY"),
            ("pass_count", True, "BINARY"),
            ("recipe_id", False, "BINARY"),
        ),
    ),
    "idx_recipe_events_recipe_time": (
        "recipe_events",
        False,
        False,
        (
            ("recipe_id", False, "BINARY"),
            ("occurred_at_utc", True, "BINARY"),
            ("event_id", True, "BINARY"),
        ),
    ),
    "idx_recipe_events_recipe_sequence": (
        "recipe_events",
        False,
        False,
        (("recipe_id", False, "BINARY"), ("event_id", True, "BINARY")),
    ),
}
_CURRENT_INDEXES = set(_CURRENT_INDEX_CONTRACTS)
_CURRENT_INDEX_SQL = {
    index: _registered_index_sql(index)
    for index in _CURRENT_INDEXES
}
_CURRENT_COLUMNS = {
    "schema_migrations": (
        "version",
        "name",
        "checksum",
        "applied_at_utc",
        "duration_ms",
    ),
    "recipes": (
        "id",
        "intent_description",
        "tags",
        "parameter_schema",
        "source_code",
        "pass_count",
        "fail_count",
        "provenance",
    ),
    "recipe_records": (
        "recipe_id",
        "schema_version",
        "display_name",
        "part_family",
        "admission_status",
        "source_sha256",
        "license_id",
        "license_approval_status",
        "redistribution",
        "provenance_origin",
        "created_at_utc",
        "record_json",
        "record_sha256",
        "revision",
        "updated_at_utc",
    ),
    "recipe_compatibility_tags": ("recipe_id", "tag_kind", "tag"),
    "recipe_parameters": (
        "recipe_id",
        "ordinal",
        "parameter_key",
        "parameter_kind",
        "required",
        "spec_json",
    ),
    "recipe_expected_outputs": ("recipe_id", "ordinal", "output_kind"),
    "recipe_rejection_reasons": ("recipe_id", "reason"),
    "recipe_validations": (
        "validation_id",
        "recipe_id",
        "result",
        "measurement_mode",
        "source_generation_id",
        "measured_at_utc",
        "recipe_source_sha256",
        "generation_manifest_sha256",
        "exact_inputs_sha256",
        "script_sha256",
        "facts_sha256",
        "geometry_sha256",
        "evidence_sha256",
        "license_sha256",
        "provenance_sha256",
    ),
    "recipe_stats": (
        "recipe_id",
        "pass_count",
        "attempt_count",
        "pass_rate",
        "last_pass_at_utc",
    ),
    "recipe_events": (
        "event_id",
        "recipe_id",
        "event_type",
        "occurred_at_utc",
        "record_sha256",
        "revision",
        "details_json",
    ),
    "recipe_audit_baselines": (
        "recipe_id",
        "baseline_at_utc",
        "record_sha256",
        "revision",
        "failed_attempt_count",
        "reason",
    ),
    "recipe_audit_cutovers": (
        "recipe_id",
        "cutover_at_utc",
        "record_sha256",
        "revision",
        "failed_attempt_count",
        "cutoff_event_id",
        "reason",
    ),
}
_HOT_QUERY_PLANS = (
    (
        """
        SELECT recipe_id
        FROM recipe_records INDEXED BY idx_recipe_records_admitted_family
        WHERE admission_status = 'admitted' AND part_family = 'enclosure'
        """,
        "idx_recipe_records_admitted_family",
    ),
    (
        """
        SELECT recipe_id
        FROM recipe_compatibility_tags
            INDEXED BY idx_recipe_compatibility_tag_lookup
        WHERE tag_kind = 'feature' AND tag = 'rectangular_prism'
        """,
        "idx_recipe_compatibility_tag_lookup",
    ),
    (
        """
        SELECT recipe_id
        FROM recipe_stats INDEXED BY idx_recipe_stats_pass_rate
        ORDER BY pass_rate DESC, pass_count DESC, recipe_id
        LIMIT 10
        """,
        "idx_recipe_stats_pass_rate",
    ),
    (
        """
        SELECT event_id
        FROM recipe_events INDEXED BY idx_recipe_events_recipe_sequence
        WHERE recipe_id = 'rcp-query-plan-probe'
        ORDER BY event_id DESC
        LIMIT 100
        """,
        "idx_recipe_events_recipe_sequence",
    ),
)
_EQP_NAMED_INDEX = re.compile(
    r"(?:^|\s)USING\s+(?:COVERING\s+)?INDEX\s+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?=\s|\(|$)",
    re.ASCII | re.IGNORECASE,
)
_LEGACY_RECIPE_COLUMNS = (
    ("id", "TEXT", 1, None, 1),
    ("intent_description", "TEXT", 1, None, 0),
    ("tags", "TEXT", 1, None, 0),
    ("parameter_schema", "TEXT", 1, None, 0),
    ("source_code", "TEXT", 1, None, 0),
    ("pass_count", "INTEGER", 1, "0", 0),
    ("fail_count", "INTEGER", 1, "0", 0),
    ("provenance", "TEXT", 1, None, 0),
)
_FROZEN_MIGRATION_CHECKSUMS: Final[Mapping[int, str]] = MappingProxyType(
    {
        1: "7e821fd34efe9371c820f1f4086ab56533d656230ae5c21f8de60a66057ab787",
        2: "13a5331186d59936bbcb4ecfc252d0e5d2c18468e4751347047a00be2369701b",
        3: "95053c6e01d403cbc4b8728a4a00400ee47b7a8b32ff84fe28e8a3382f227e67",
        4: "c12e9dec8bc222fded686c30e49b70fc6abdbd6d0f8f8eda04382acd63116139",
        5: "0fbf0f4a4a89690dba1cd5d8cb8da8386f6ad2f001d7816bde4ee1e4b817a9a6",
        6: "12c9041f7c049bb1a88949d365c3b25713295f1ed8d0356ef5a3989091047b3d",
        7: "234f1339c21142c0e57de36cec9ce3c8a21e370a0b427448942fa55ac4d45776",
        8: "9f81b28273466cd156ddfbb38f95f5d3b4b055841cf0bce94cc18c0956325075",
        9: "21e15a5897b1e08b10b80f686b292156bf6945783980f386304b7c0ea7867d6a",
    }
)


def _validate_registry() -> None:
    versions = tuple(migration.version for migration in MIGRATIONS)
    if versions != tuple(range(1, len(MIGRATIONS) + 1)):
        raise RuntimeError("migration registry versions must be contiguous and start at one")
    names = tuple(migration.name for migration in MIGRATIONS)
    if len(set(names)) != len(names):
        raise RuntimeError("migration registry names must be unique")
    if any(not migration.statements for migration in MIGRATIONS):
        raise RuntimeError("every registered migration must contain SQL statements")
    if any(
        migration.hook_revision is not None
        and re.fullmatch(r"[a-z0-9_]{1,64}", migration.hook_revision, re.ASCII)
        is None
        for migration in MIGRATIONS
    ):
        raise RuntimeError("migration hook revisions must be stable identifiers")
    if any(
        migration.hook_revision is not None
        and migration.hook_revision not in _KNOWN_HOOK_REVISIONS
        for migration in MIGRATIONS
    ):
        raise RuntimeError("migration registry contains an unknown hook revision")
    if set(_FROZEN_MIGRATION_CHECKSUMS) != set(versions):
        raise RuntimeError(
            "migration registry and frozen checksum manifest differ"
        )
    for migration in MIGRATIONS:
        expected = _FROZEN_MIGRATION_CHECKSUMS[migration.version]
        if re.fullmatch(r"[0-9a-f]{64}", expected, re.ASCII) is None:
            raise RuntimeError(
                f"migration {migration.version} has an invalid frozen checksum"
            )
        if migration.checksum != expected:
            raise RuntimeError(
                f"migration {migration.version} was edited "
                f"(expected {expected}, actual {migration.checksum}); "
                "add a forward migration instead"
            )


def _query_plan_indexes(details: Iterable[object]) -> frozenset[str]:
    return frozenset(
        match.group("name").casefold()
        for detail in details
        for match in _EQP_NAMED_INDEX.finditer(str(detail))
    )


_validate_registry()


def latest_schema_version() -> int:
    return MIGRATIONS[-1].version


def _bootstrap(connection: sqlite3.Connection) -> None:
    connection.execute(_SCHEMA_MIGRATIONS_SQL)


def _legacy_recipe_columns(
    connection: sqlite3.Connection,
) -> tuple[tuple[str, str, int, str | None, int], ...]:
    return tuple(
        (
            str(row["name"]),
            str(row["type"]).upper(),
            int(row["notnull"]),
            None if row["dflt_value"] is None else str(row["dflt_value"]),
            int(row["pk"]),
        )
        for row in connection.execute("PRAGMA table_info(recipes)").fetchall()
    )


def _validate_legacy_layout(connection: sqlite3.Connection) -> None:
    columns = _legacy_recipe_columns(connection)
    if columns != _LEGACY_RECIPE_COLUMNS:
        raise SchemaVersionError(
            "legacy recipes table has an incompatible column layout"
        )
    table_row = connection.execute(
        """
        SELECT sql
        FROM sqlite_schema
        WHERE type = 'table' AND name = 'recipes'
        """
    ).fetchone()
    table_sql = "" if table_row is None else str(table_row["sql"]).casefold()
    if "without rowid" not in " ".join(table_sql.split()):
        raise SchemaVersionError("legacy recipes table must retain WITHOUT ROWID semantics")


def _adopt_legacy_v1(connection: sqlite3.Connection) -> None:
    """Ledger an exact Track 6 v1 database without rewriting any recipe rows."""

    ledger_count = int(
        connection.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    )
    user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if ledger_count or user_version != 1:
        return
    _validate_legacy_layout(connection)
    legacy = MIGRATIONS[0]
    for statement in legacy.statements:
        connection.execute(statement)
    connection.execute(
        """
        INSERT INTO schema_migrations
            (version, name, checksum, applied_at_utc, duration_ms)
        VALUES (?, ?, ?, ?, 0)
        """,
        (legacy.version, legacy.name, legacy.checksum, _utc_now()),
    )


def _validated_status(connection: sqlite3.Connection) -> MigrationStatus:
    rows = connection.execute(
        """
        SELECT version, name, checksum
        FROM schema_migrations
        ORDER BY version
        """
    ).fetchall()
    versions = tuple(int(row["version"]) for row in rows)
    current_version = versions[-1] if versions else 0
    if versions != tuple(range(1, current_version + 1)):
        raise SchemaVersionError("applied migration versions contain a gap")

    registry = {migration.version: migration for migration in MIGRATIONS}
    for row in rows:
        version = int(row["version"])
        migration = registry.get(version)
        if migration is None:
            raise SchemaVersionError(
                f"database contains unknown future migration version {version}"
            )
        if row["name"] != migration.name:
            raise MigrationChecksumError(
                f"migration {version} name disagrees with the registered migration"
            )
        if row["checksum"] != migration.checksum:
            raise MigrationChecksumError(
                f"migration {version} checksum disagrees with the registered SQL"
            )

    user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if user_version != current_version:
        raise SchemaVersionError(
            "PRAGMA user_version disagrees with the migration ledger"
        )
    return MigrationStatus(
        current_version=current_version,
        latest_version=latest_schema_version(),
        applied_versions=versions,
    )


def _status_requires_write(connection: sqlite3.Connection) -> bool:
    ledger_exists = connection.execute(
        """
        SELECT 1
        FROM sqlite_schema
        WHERE type = 'table' AND name = 'schema_migrations'
        """
    ).fetchone()
    if ledger_exists is None:
        return True
    user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if user_version != 1:
        return False
    ledger_has_rows = bool(
        connection.execute(
            "SELECT EXISTS(SELECT 1 FROM schema_migrations)"
        ).fetchone()[0]
    )
    return not ledger_has_rows


def migration_status(pool: SQLiteConnectionPool) -> MigrationStatus:
    with pool.transaction() as connection:
        if not _status_requires_write(connection):
            return _validated_status(connection)
    with pool.transaction(write=True) as connection:
        _bootstrap(connection)
        _adopt_legacy_v1(connection)
        return _validated_status(connection)


def _validated_recipe_events(
    connection: sqlite3.Connection,
    recipe_id: str,
) -> tuple[ValidatedEventRow, ...]:
    rows = connection.execute(
        """
        SELECT event_id, recipe_id, event_type, occurred_at_utc,
               record_sha256, revision, details_json
        FROM recipe_events
        WHERE recipe_id = ?
        ORDER BY event_id
        """,
        (recipe_id,),
    ).fetchall()
    return validate_event_rows(rows)


def _creation_rooted_cutover_overruns(
    connection: sqlite3.Connection,
) -> tuple[_CutoverFailureOverrun, ...]:
    rows = connection.execute(
        """
        SELECT cutovers.recipe_id,
               cutovers.cutover_at_utc,
               cutovers.revision AS cutover_revision,
               cutovers.record_sha256 AS cutover_sha256,
               cutovers.failed_attempt_count,
               cutovers.cutoff_event_id,
               cutovers.reason,
               (
                   SELECT count(*)
                   FROM recipe_events AS failures
                   WHERE failures.recipe_id = cutovers.recipe_id
                     AND failures.event_type = 'validation_failed'
                     AND failures.event_id <= cutovers.cutoff_event_id
               ) AS prefix_failure_count,
               (
                   SELECT count(*)
                   FROM recipe_events AS failures
                   WHERE failures.recipe_id = cutovers.recipe_id
                     AND failures.event_type = 'validation_failed'
               ) AS total_failure_count,
               stats.pass_count,
               stats.attempt_count,
               (
                   SELECT count(*)
                   FROM recipe_validations AS validations
                   WHERE validations.recipe_id = cutovers.recipe_id
               ) AS validation_count,
               records.revision AS record_revision,
               records.record_sha256,
               coalesce(
                   (
                       SELECT suffix.revision
                       FROM recipe_events AS suffix
                       WHERE suffix.recipe_id = cutovers.recipe_id
                         AND suffix.event_id > cutovers.cutoff_event_id
                       ORDER BY suffix.event_id DESC
                       LIMIT 1
                   ),
                   cutovers.revision
               ) AS terminal_revision,
               coalesce(
                   (
                       SELECT suffix.record_sha256
                       FROM recipe_events AS suffix
                       WHERE suffix.recipe_id = cutovers.recipe_id
                         AND suffix.event_id > cutovers.cutoff_event_id
                       ORDER BY suffix.event_id DESC
                       LIMIT 1
                   ),
                   cutovers.record_sha256
               ) AS terminal_sha256,
               EXISTS (
                   SELECT 1
                   FROM recipe_events AS anchor
                   WHERE anchor.recipe_id = cutovers.recipe_id
                     AND anchor.event_id = cutovers.cutoff_event_id
               ) AS anchor_exists,
               EXISTS (
                   SELECT 1
                   FROM recipe_audit_baselines AS baselines
                   WHERE baselines.recipe_id = cutovers.recipe_id
               ) AS baseline_exists
        FROM recipe_audit_cutovers AS cutovers
        JOIN recipe_events AS creation_root
          ON creation_root.recipe_id = cutovers.recipe_id
         AND creation_root.event_id = (
             SELECT min(events.event_id)
             FROM recipe_events AS events
             WHERE events.recipe_id = cutovers.recipe_id
         )
        LEFT JOIN recipe_records AS records USING (recipe_id)
        LEFT JOIN recipe_stats AS stats USING (recipe_id)
        WHERE creation_root.event_type IN ('inserted', 'imported')
          AND creation_root.revision = 1
          AND (
              SELECT count(*)
              FROM recipe_events AS failures
              WHERE failures.recipe_id = cutovers.recipe_id
                AND failures.event_type = 'validation_failed'
                AND failures.event_id <= cutovers.cutoff_event_id
          ) > cutovers.failed_attempt_count
        ORDER BY cutovers.recipe_id COLLATE BINARY
        """
    ).fetchall()
    return tuple(
        _CutoverFailureOverrun(
            recipe_id=row["recipe_id"],
            cutover_at_utc=row["cutover_at_utc"],
            cutover_revision=row["cutover_revision"],
            cutover_sha256=row["cutover_sha256"],
            failed_attempt_count=row["failed_attempt_count"],
            cutoff_event_id=row["cutoff_event_id"],
            prefix_failure_count=row["prefix_failure_count"],
            total_failure_count=row["total_failure_count"],
            pass_count=row["pass_count"],
            attempt_count=row["attempt_count"],
            validation_count=row["validation_count"],
            record_revision=row["record_revision"],
            record_sha256=row["record_sha256"],
            terminal_revision=row["terminal_revision"],
            terminal_sha256=row["terminal_sha256"],
            reason=row["reason"],
            anchor_exists=bool(row["anchor_exists"]),
            baseline_exists=bool(row["baseline_exists"]),
        )
        for row in rows
    )


def _assert_baseline_consistency(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT baselines.recipe_id, baselines.baseline_at_utc,
               baselines.record_sha256 AS baseline_sha256,
               baselines.revision AS baseline_revision,
               baselines.failed_attempt_count, baselines.reason,
               records.record_sha256, records.revision AS record_revision,
               stats.pass_count, stats.attempt_count,
               (
                   SELECT count(*)
                   FROM recipe_validations AS validations
                   WHERE validations.recipe_id = baselines.recipe_id
               ) AS validation_count,
               EXISTS (
                   SELECT 1
                   FROM recipe_audit_cutovers AS cutovers
                   WHERE cutovers.recipe_id = baselines.recipe_id
               ) AS cutover_exists
        FROM recipe_audit_baselines AS baselines
        LEFT JOIN recipe_records AS records USING (recipe_id)
        LEFT JOIN recipe_stats AS stats USING (recipe_id)
        ORDER BY baselines.recipe_id COLLATE BINARY
        """
    ).fetchall()
    for row in rows:
        recipe_id = row["recipe_id"]
        integer_values = (
            row["baseline_revision"],
            row["failed_attempt_count"],
            row["record_revision"],
            row["pass_count"],
            row["attempt_count"],
            row["validation_count"],
        )
        if (
            type(recipe_id) is not str
            or not recipe_id
            or any(type(value) is not int for value in integer_values)
            or row["baseline_revision"] < 1
            or row["failed_attempt_count"] < 0
            or row["record_revision"] < 1
            or row["pass_count"] < 0
            or row["attempt_count"] < row["pass_count"]
            or row["validation_count"] != row["pass_count"]
            or type(row["baseline_sha256"]) is not str
            or SHA256.fullmatch(row["baseline_sha256"]) is None
            or type(row["record_sha256"]) is not str
            or SHA256.fullmatch(row["record_sha256"]) is None
            or row["reason"] != "pre_audit_registry"
            or row["cutover_exists"] != 0
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has an invalid audit baseline"
            )
        _, baseline_at = validate_utc_second(
            row["baseline_at_utc"],
            label=f"recipe {recipe_id!r} audit baseline",
        )
        events = _validated_recipe_events(connection, recipe_id)
        if any(event.event_type in {"inserted", "imported"} for event in events):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has conflicting audit roots"
            )
        try:
            replay = replay_validated_events(
                events,
                seed=AuditSeed(
                    recipe_id=recipe_id,
                    state=AuditState(
                        revision=row["baseline_revision"],
                        record_sha256=row["baseline_sha256"],
                        occurred_at=baseline_at,
                    ),
                    failed_attempt_count=row["failed_attempt_count"],
                ),
            )
        except AuditSequenceError as error:
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has an invalid audit baseline replay"
            ) from error
        if (
            replay.final_state is None
            or replay.final_state.revision != row["record_revision"]
            or replay.final_state.record_sha256 != row["record_sha256"]
            or replay.final_failure_count
                != row["attempt_count"] - row["pass_count"]
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} audit baseline disagrees with current state"
            )


def _assert_cutover_consistency(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT cutovers.recipe_id, cutovers.cutover_at_utc,
               cutovers.record_sha256 AS cutover_sha256,
               cutovers.revision AS cutover_revision,
               cutovers.failed_attempt_count,
               cutovers.cutoff_event_id, cutovers.reason,
               records.record_sha256, records.revision AS record_revision,
               stats.pass_count, stats.attempt_count,
               (
                   SELECT count(*)
                   FROM recipe_validations AS validations
                   WHERE validations.recipe_id = cutovers.recipe_id
               ) AS validation_count,
               EXISTS (
                   SELECT 1
                   FROM recipe_audit_baselines AS baselines
                   WHERE baselines.recipe_id = cutovers.recipe_id
               ) AS baseline_exists
        FROM recipe_audit_cutovers AS cutovers
        LEFT JOIN recipe_records AS records USING (recipe_id)
        LEFT JOIN recipe_stats AS stats USING (recipe_id)
        ORDER BY cutovers.recipe_id COLLATE BINARY
        """
    ).fetchall()
    for row in rows:
        recipe_id = row["recipe_id"]
        integer_values = (
            row["cutover_revision"],
            row["failed_attempt_count"],
            row["cutoff_event_id"],
            row["record_revision"],
            row["pass_count"],
            row["attempt_count"],
            row["validation_count"],
        )
        if (
            type(recipe_id) is not str
            or not recipe_id
            or any(type(value) is not int for value in integer_values)
            or row["cutover_revision"] < 1
            or row["failed_attempt_count"] < 0
            or row["cutoff_event_id"] < 1
            or row["record_revision"] < 1
            or row["pass_count"] < 0
            or row["attempt_count"] < row["pass_count"]
            or row["validation_count"] != row["pass_count"]
            or type(row["cutover_sha256"]) is not str
            or SHA256.fullmatch(row["cutover_sha256"]) is None
            or type(row["record_sha256"]) is not str
            or SHA256.fullmatch(row["record_sha256"]) is None
            or row["reason"] != "pre_audit_events"
            or row["baseline_exists"] != 0
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has an invalid audit cutover"
            )
        _, cutover_at = validate_utc_second(
            row["cutover_at_utc"],
            label=f"recipe {recipe_id!r} audit cutover",
        )
        events = _validated_recipe_events(connection, recipe_id)
        try:
            replay = replay_validated_events(
                events,
                seed=AuditSeed(
                    recipe_id=recipe_id,
                    state=AuditState(
                        revision=row["cutover_revision"],
                        record_sha256=row["cutover_sha256"],
                        occurred_at=cutover_at,
                    ),
                    failed_attempt_count=row["failed_attempt_count"],
                    cutoff_event_id=row["cutoff_event_id"],
                ),
            )
        except AuditSequenceError as error:
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has an invalid audit cutover replay"
            ) from error
        if (
            replay.final_state is None
            or replay.final_state.revision != row["record_revision"]
            or replay.final_state.record_sha256 != row["record_sha256"]
            or replay.final_failure_count
                != row["attempt_count"] - row["pass_count"]
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} audit cutover disagrees with current state"
            )


def _assert_creation_root_consistency(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT records.recipe_id, records.record_sha256,
               records.revision AS record_revision,
               stats.pass_count, stats.attempt_count,
               (
                   SELECT count(*)
                   FROM recipe_validations AS validations
                   WHERE validations.recipe_id = records.recipe_id
               ) AS validation_count
        FROM recipe_records AS records
        LEFT JOIN recipe_stats AS stats USING (recipe_id)
        WHERE NOT EXISTS (
            SELECT 1
            FROM recipe_audit_baselines AS baselines
            WHERE baselines.recipe_id = records.recipe_id
        )
          AND NOT EXISTS (
              SELECT 1
              FROM recipe_audit_cutovers AS cutovers
              WHERE cutovers.recipe_id = records.recipe_id
          )
        ORDER BY records.recipe_id COLLATE BINARY
        """
    ).fetchall()
    for row in rows:
        recipe_id = row["recipe_id"]
        integer_values = (
            row["record_revision"],
            row["pass_count"],
            row["attempt_count"],
            row["validation_count"],
        )
        if (
            type(recipe_id) is not str
            or not recipe_id
            or any(type(value) is not int for value in integer_values)
            or row["record_revision"] < 1
            or row["pass_count"] < 0
            or row["attempt_count"] < row["pass_count"]
            or row["validation_count"] != row["pass_count"]
            or type(row["record_sha256"]) is not str
            or SHA256.fullmatch(row["record_sha256"]) is None
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has invalid creation-rooted state"
            )
        events = _validated_recipe_events(connection, recipe_id)
        try:
            replay = replay_validated_events(events)
        except AuditSequenceError as error:
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has an invalid creation-rooted replay"
            ) from error
        if (
            replay.final_state is None
            or replay.final_state.revision != row["record_revision"]
            or replay.final_state.record_sha256 != row["record_sha256"]
            or replay.final_failure_count
                != row["attempt_count"] - row["pass_count"]
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} creation root disagrees with current state"
            )


def _assert_audit_root_consistency(connection: sqlite3.Connection) -> None:
    _assert_baseline_consistency(connection)
    _assert_cutover_consistency(connection)
    _assert_creation_root_consistency(connection)


def _complete_v7_creation_histories(connection: sqlite3.Connection) -> None:
    """Cut over well-formed legacy rows whose predecessor sequence is unknowable."""

    rows = connection.execute(
        """
        SELECT records.recipe_id, records.record_sha256,
               records.revision AS record_revision,
               stats.pass_count, stats.attempt_count,
               (
                   SELECT count(*)
                   FROM recipe_validations AS validations
                   WHERE validations.recipe_id = records.recipe_id
               ) AS validation_count
        FROM recipe_records AS records
        JOIN recipe_events AS creation_root
          ON creation_root.recipe_id = records.recipe_id
         AND creation_root.event_id = (
             SELECT min(events.event_id)
             FROM recipe_events AS events
             WHERE events.recipe_id = records.recipe_id
         )
        LEFT JOIN recipe_stats AS stats USING (recipe_id)
        WHERE creation_root.event_type IN ('inserted', 'imported')
          AND creation_root.revision = 1
          AND NOT EXISTS (
              SELECT 1
              FROM recipe_audit_baselines AS baselines
              WHERE baselines.recipe_id = records.recipe_id
          )
          AND NOT EXISTS (
              SELECT 1
              FROM recipe_audit_cutovers AS cutovers
              WHERE cutovers.recipe_id = records.recipe_id
          )
        ORDER BY records.recipe_id COLLATE BINARY
        """
    ).fetchall()
    for row in rows:
        recipe_id = row["recipe_id"]
        integer_values = (
            row["record_revision"],
            row["pass_count"],
            row["attempt_count"],
            row["validation_count"],
        )
        if (
            type(recipe_id) is not str
            or not recipe_id
            or any(type(value) is not int for value in integer_values)
            or row["record_revision"] < 1
            or row["pass_count"] < 0
            or row["attempt_count"] < row["pass_count"]
            or row["validation_count"] != row["pass_count"]
            or type(row["record_sha256"]) is not str
            or SHA256.fullmatch(row["record_sha256"]) is None
        ):
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} cannot establish a safe audit root"
            )
        events = _validated_recipe_events(connection, recipe_id)
        if not events:
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has no retained audit events"
            )
        retained_failure_count = sum(
            event.event_type == "validation_failed" for event in events
        )
        recorded_failure_count = row["attempt_count"] - row["pass_count"]
        if retained_failure_count > recorded_failure_count:
            raise DatabaseIntegrityError(
                f"recipe {recipe_id!r} has excess retained failure events"
            )
        try:
            replay = replay_validated_events(events)
        except AuditSequenceError:
            replay = None
        terminal_matches = (
            replay is not None
            and replay.final_state is not None
            and replay.final_state.revision == row["record_revision"]
            and replay.final_state.record_sha256 == row["record_sha256"]
            and replay.final_failure_count == recorded_failure_count
        )
        if terminal_matches:
            continue

        cutover_at_utc = max(
            _utc_now(),
            *(event.occurred_at_utc for event in events),
        )
        connection.execute(
            """
            INSERT INTO recipe_audit_cutovers (
                recipe_id, cutover_at_utc, record_sha256, revision,
                failed_attempt_count, cutoff_event_id
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                recipe_id,
                cutover_at_utc,
                row["record_sha256"],
                row["record_revision"],
                recorded_failure_count,
                events[-1].event_id,
            ),
        )

def _recover_stranded_v7_cutovers(connection: sqlite3.Connection) -> None:
    """Reconcile only the unsafe cutovers an older v7 runner could commit."""

    for item in _creation_rooted_cutover_overruns(connection):
        values = (
            item.recipe_id,
            item.cutover_revision,
            item.failed_attempt_count,
            item.cutoff_event_id,
            item.prefix_failure_count,
            item.total_failure_count,
            item.pass_count,
            item.attempt_count,
            item.validation_count,
            item.record_revision,
            item.terminal_revision,
        )
        if (
            any(isinstance(value, bool) for value in values[1:])
            or not isinstance(item.recipe_id, str)
            or not item.recipe_id
            or any(not isinstance(value, int) for value in values[1:])
            or not isinstance(item.cutover_at_utc, str)
            or not isinstance(item.cutover_sha256, str)
            or SHA256.fullmatch(item.cutover_sha256) is None
            or item.cutover_revision < 1
            or item.failed_attempt_count < 0
            or item.cutoff_event_id < 1
            or item.prefix_failure_count < 1
            or item.total_failure_count < item.prefix_failure_count
            or item.pass_count is None
            or item.pass_count < 0
            or item.attempt_count is None
            or item.attempt_count < item.pass_count
            or item.validation_count != item.pass_count
            or item.record_revision is None
            or not isinstance(item.record_sha256, str)
            or not isinstance(item.terminal_sha256, str)
            or item.record_sha256 != item.terminal_sha256
            or item.record_revision != item.terminal_revision
            or item.reason != "pre_audit_events"
            or not item.anchor_exists
            or item.baseline_exists
        ):
            raise DatabaseIntegrityError(
                "stranded v7 audit cutover is not safe to reconcile"
            )

        _, cutover_at = validate_utc_second(
            item.cutover_at_utc,
            label=f"recipe {item.recipe_id!r} audit cutover",
        )
        events = _validated_recipe_events(connection, item.recipe_id)
        try:
            replay = replay_validated_events(
                events,
                seed=AuditSeed(
                    recipe_id=item.recipe_id,
                    state=AuditState(
                        revision=item.cutover_revision,
                        record_sha256=item.cutover_sha256,
                        occurred_at=cutover_at,
                    ),
                    failed_attempt_count=item.prefix_failure_count,
                    cutoff_event_id=item.cutoff_event_id,
                ),
            )
        except AuditSequenceError as error:
            raise DatabaseIntegrityError(
                "stranded v7 audit suffix is not safe to reconcile"
            ) from error

        post_cutoff_failures = (
            item.total_failure_count - item.prefix_failure_count
        )
        if (
            replay.retained_failure_count != item.prefix_failure_count
            or replay.replayed_failure_count != post_cutoff_failures
            or replay.final_state is None
            or replay.final_state.revision != item.record_revision
            or replay.final_state.record_sha256 != item.record_sha256
        ):
            raise DatabaseIntegrityError(
                "stranded v7 audit replay disagrees with canonical state"
            )
        existing_failure_count = item.attempt_count - item.pass_count
        if existing_failure_count != (
            item.failed_attempt_count + post_cutoff_failures
        ):
            raise DatabaseIntegrityError(
                "stranded v7 audit counters have unrelated inconsistencies"
            )
        reconciled_cutover_failures = item.prefix_failure_count
        reconciled_failure_count = item.total_failure_count
        reconciled_attempt_count = item.pass_count + reconciled_failure_count
        if reconciled_attempt_count > (1 << 63) - 1:
            raise DatabaseIntegrityError(
                "stranded v7 audit counters exceed SQLite integer capacity"
            )
        reconciled_pass_rate = (
            item.pass_count / reconciled_attempt_count
            if reconciled_attempt_count
            else 0.0
        )
        cutover_update = connection.execute(
            """
            UPDATE recipe_audit_cutovers
            SET failed_attempt_count = ?
            WHERE recipe_id = ?
              AND failed_attempt_count = ?
              AND cutoff_event_id = ?
            """,
            (
                reconciled_cutover_failures,
                item.recipe_id,
                item.failed_attempt_count,
                item.cutoff_event_id,
            ),
        )
        stats_update = connection.execute(
            """
            UPDATE recipe_stats
            SET attempt_count = ?, pass_rate = ?
            WHERE recipe_id = ?
              AND pass_count = ?
              AND attempt_count = ?
            """,
            (
                reconciled_attempt_count,
                reconciled_pass_rate,
                item.recipe_id,
                item.pass_count,
                item.attempt_count,
            ),
        )
        if cutover_update.rowcount != 1 or stats_update.rowcount != 1:
            raise DatabaseIntegrityError(
                "stranded v7 audit recovery lost its write snapshot"
            )
        postcondition = connection.execute(
            """
            SELECT cutovers.failed_attempt_count,
                   stats.pass_count,
                   stats.attempt_count,
                   stats.pass_rate
            FROM recipe_audit_cutovers AS cutovers
            JOIN recipe_stats AS stats USING (recipe_id)
            WHERE cutovers.recipe_id = ?
            """,
            (item.recipe_id,),
        ).fetchone()
        if (
            postcondition is None
            or postcondition["failed_attempt_count"]
                != item.prefix_failure_count
            or postcondition["pass_count"] != item.pass_count
            or postcondition["attempt_count"] != reconciled_attempt_count
            or postcondition["pass_rate"] != reconciled_pass_rate
            or replay.final_failure_count != reconciled_failure_count
        ):
            raise DatabaseIntegrityError(
                "stranded v7 audit recovery failed its postcondition"
            )
    _assert_audit_root_consistency(connection)


def migrate_database(
    pool: SQLiteConnectionPool,
    target_version: int | None = None,
) -> MigrationResult:
    latest = latest_schema_version()
    target = latest if target_version is None else target_version
    if isinstance(target, bool) or not isinstance(target, int) or not 0 <= target <= latest:
        raise SchemaVersionError(f"target schema version must be between 0 and {latest}")

    initial = migration_status(pool)
    if target < initial.current_version:
        raise SchemaVersionError("forward-only migrations cannot downgrade a database")
    applied: list[int] = []
    observed_version = initial.current_version
    try:
        for migration in MIGRATIONS:
            if migration.version > target:
                break
            applied_current = False
            with pool.transaction(write=True) as connection:
                _bootstrap(connection)
                status = _validated_status(connection)
                observed_version = max(observed_version, status.current_version)
                if status.current_version < migration.version:
                    if status.current_version != migration.version - 1:
                        raise MigrationError(
                            "migration registry cannot advance from the current version"
                        )
                    started = time.monotonic()
                    if (
                        migration.version == 8
                        or migration.hook_revision
                        == _AUDIT_REPLAY_RECONCILIATION_V1
                    ):
                        _complete_v7_creation_histories(connection)
                        _recover_stranded_v7_cutovers(connection)
                    for statement in migration.statements:
                        connection.execute(statement)
                    if migration.version == 1:
                        _validate_legacy_layout(connection)
                    if migration.version == 7:
                        _complete_v7_creation_histories(connection)
                        _assert_audit_root_consistency(connection)
                    duration_ms = max(
                        0,
                        round((time.monotonic() - started) * 1_000),
                    )
                    connection.execute(
                        """
                        INSERT INTO schema_migrations
                            (version, name, checksum, applied_at_utc, duration_ms)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            migration.version,
                            migration.name,
                            migration.checksum,
                            _utc_now(),
                            duration_ms,
                        ),
                    )
                    connection.execute(f"PRAGMA user_version={migration.version}")
                    applied_current = True
            if applied_current:
                applied.append(migration.version)
                observed_version = migration.version

        final = migration_status(pool)
        observed_version = final.current_version
        if final.current_version != target:
            raise MigrationError(
                "migration run did not reach its requested target version"
            )
    except RecipeDatabaseError as error:
        error.__dict__.update(
            migration_previous_version=initial.current_version,
            migration_current_version=observed_version,
            migration_applied_versions=tuple(applied),
            migration_target_version=target,
        )
        raise
    return MigrationResult(
        previous_version=initial.current_version,
        current_version=final.current_version,
        applied_versions=tuple(applied),
    )


def validate_database(pool: SQLiteConnectionPool) -> dict[str, Any]:
    status = migration_status(pool)
    if status.current_version != status.latest_version:
        raise SchemaVersionError(
            f"database is at schema {status.current_version}, expected {status.latest_version}"
        )
    with pool.transaction() as connection:
        journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0]).casefold()
        synchronous = int(connection.execute("PRAGMA synchronous").fetchone()[0])
        foreign_keys = int(connection.execute("PRAGMA foreign_keys").fetchone()[0])
        quick_check = tuple(
            str(row[0]) for row in connection.execute("PRAGMA quick_check").fetchall()
        )
        if quick_check != ("ok",):
            raise DatabaseCorruptionError(
                "SQLite quick_check failed: " + "; ".join(quick_check)
            )
        foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_errors:
            raise DatabaseIntegrityError("SQLite foreign_key_check reported violations")
        objects = connection.execute(
            """
            SELECT type, name, tbl_name
            FROM sqlite_schema
            WHERE type IN ('table', 'index', 'trigger') AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()
        tables = {row["name"] for row in objects if row["type"] == "table"}
        indexes = {row["name"] for row in objects if row["type"] == "index"}
        triggers = {row["name"] for row in objects if row["type"] == "trigger"}
        missing_tables = _CURRENT_TABLES - tables
        missing_indexes = _CURRENT_INDEXES - indexes
        missing_triggers = _CURRENT_TRIGGERS - triggers
        unexpected_registry_triggers = {
            row["name"]
            for row in objects
            if row["type"] == "trigger"
            and row["tbl_name"] in _CURRENT_TABLES
            and row["name"] not in _CURRENT_TRIGGERS
        }
        if (
            missing_tables
            or missing_indexes
            or missing_triggers
            or unexpected_registry_triggers
        ):
            raise DatabaseIntegrityError(
                "database schema objects are missing: "
                f"tables={sorted(missing_tables)!r}, "
                f"indexes={sorted(missing_indexes)!r}, "
                f"triggers={sorted(missing_triggers)!r}, "
                "unexpected_registry_triggers="
                f"{sorted(unexpected_registry_triggers)!r}"
            )
        for table, expected_columns in _CURRENT_COLUMNS.items():
            actual_columns = tuple(
                str(row["name"])
                for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
            )
            if actual_columns != expected_columns:
                raise DatabaseIntegrityError(
                    f"database table {table!r} has an incompatible column layout"
                )
        for table, expected_sql in _CURRENT_TABLE_SQL.items():
            schema_row = connection.execute(
                "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?",
                (table,),
            ).fetchone()
            actual_sql = "" if schema_row is None else _normalize_sql(schema_row["sql"])
            if actual_sql != expected_sql:
                raise DatabaseIntegrityError(
                    f"database table {table!r} has an incompatible definition"
                )
        table_options = {
            str(row["name"]): (bool(row["wr"]), bool(row["strict"]))
            for row in connection.execute("PRAGMA main.table_list").fetchall()
            if row["schema"] == "main" and row["type"] == "table"
        }
        for table, expected_options in _CURRENT_TABLE_OPTIONS.items():
            if table_options.get(table) != expected_options:
                raise DatabaseIntegrityError(
                    f"database table {table!r} has incompatible storage options"
                )
        for table, expected_foreign_keys in _CURRENT_FOREIGN_KEYS.items():
            actual_foreign_keys = tuple(
                sorted(
                    (
                        str(row["from"]),
                        str(row["to"]),
                        str(row["table"]),
                        str(row["on_update"]).upper(),
                        str(row["on_delete"]).upper(),
                        str(row["match"]).upper(),
                    )
                    for row in connection.execute(
                        f'PRAGMA foreign_key_list("{table}")'
                    ).fetchall()
                )
            )
            if actual_foreign_keys != expected_foreign_keys:
                raise DatabaseIntegrityError(
                    f"database table {table!r} has incompatible foreign keys"
                )
        for index, contract in _CURRENT_INDEX_CONTRACTS.items():
            table, expected_unique, expected_partial, expected_columns = contract
            index_row = next(
                (
                    row
                    for row in connection.execute(
                        f'PRAGMA index_list("{table}")'
                    ).fetchall()
                    if row["name"] == index
                ),
                None,
            )
            if (
                index_row is None
                or bool(index_row["unique"]) is not expected_unique
                or bool(index_row["partial"]) is not expected_partial
                or str(index_row["origin"]) != "c"
            ):
                raise DatabaseIntegrityError(
                    f"database index {index!r} has incompatible options"
                )
            actual_columns = tuple(
                (
                    str(row["name"]),
                    bool(row["desc"]),
                    str(row["coll"]).upper(),
                )
                for row in connection.execute(
                    f'PRAGMA index_xinfo("{index}")'
                ).fetchall()
                if row["key"] == 1
            )
            if actual_columns != expected_columns:
                raise DatabaseIntegrityError(
                    f"database index {index!r} has an incompatible key layout"
                )
            schema_row = connection.execute(
                "SELECT sql FROM sqlite_schema WHERE type = 'index' AND name = ?",
                (index,),
            ).fetchone()
            actual_sql = "" if schema_row is None else _normalize_sql(schema_row["sql"])
            if actual_sql != _CURRENT_INDEX_SQL[index]:
                raise DatabaseIntegrityError(
                    f"database index {index!r} has an incompatible definition"
                )
        for trigger, expected_sql in _CURRENT_TRIGGER_SQL.items():
            schema_row = connection.execute(
                "SELECT sql FROM sqlite_schema WHERE type = 'trigger' AND name = ?",
                (trigger,),
            ).fetchone()
            actual_sql = "" if schema_row is None else _normalize_sql(schema_row["sql"])
            if actual_sql != expected_sql:
                raise DatabaseIntegrityError(
                    f"database trigger {trigger!r} has an incompatible definition"
                )
        _assert_audit_root_consistency(connection)
        verified_query_indexes: list[str] = []
        for statement, expected_index in _HOT_QUERY_PLANS:
            plan_details = tuple(
                row["detail"]
                for row in connection.execute(
                    f"EXPLAIN QUERY PLAN {statement}"
                ).fetchall()
            )
            if expected_index.casefold() not in _query_plan_indexes(plan_details):
                raise DatabaseIntegrityError(
                    "hot query cannot use registered index "
                    f"{expected_index!r}: details={plan_details!r}"
                )
            verified_query_indexes.append(expected_index)
        if journal_mode != "wal":
            raise DatabaseIntegrityError("database is not operating in WAL journal mode")
        if synchronous != 1:
            raise DatabaseIntegrityError("database synchronous mode is not NORMAL")
        if foreign_keys != 1:
            raise DatabaseIntegrityError("database foreign-key enforcement is disabled")
    return {
        "ok": True,
        "schema_version": status.current_version,
        "latest_schema_version": status.latest_version,
        "journal_mode": journal_mode,
        "synchronous": "normal",
        "foreign_keys": "enabled",
        "quick_check": "ok",
        "query_indexes": tuple(verified_query_indexes),
        "table_count": len(tables),
        "index_count": len(indexes),
        "trigger_count": len(triggers),
    }
