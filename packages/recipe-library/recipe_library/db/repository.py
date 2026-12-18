"""Transactional SQLite repository and indexed recipe query layer."""

from __future__ import annotations

import heapq
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from ..admission import AdmissionDecision
from ..hashing import canonical_json_bytes
from ..proofs import MeasuredArtifactBundle, MeasuredPassClaim, verify_measured_pass
from ..retrieval import RecipeQuery, RetrievalCandidate
from ..schema import RecipeRecord
from ..store import DuplicateRecipe, RecipeNotFound, RecipeStoreError
from .audit import (
    AuditState as _AuditState,
    CANONICAL_FAILURE_CODE as _CANONICAL_FAILURE_CODE,
    SHA256 as _SHA256,
    advance_event_state as _advance_event_state,
    validate_event_details as _validate_event_details,
    validate_event_row as _validated_event_row,
    validate_event_rows as _validated_event_rows,
    validate_utc_second as _validated_utc_second,
)
from .connection import SQLiteConnectionPool
from .errors import ConcurrentWriteError, DatabaseIntegrityError
from .migrations import migrate_database, validate_database
from .records import (
    VALIDATION_COLUMNS,
    compatibility_rows,
    decode_record,
    encode_record,
    last_pass_at_utc,
    output_rows,
    parameter_rows,
    rejection_rows,
    validation_rows,
)


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class _EventVerificationReport:
    total_event_count: int
    fully_verified_event_count: int
    retained_pre_cutover_event_count: int
    cutover_count: int


@dataclass(frozen=True)
class RecipeStatistics:
    recipe_id: str
    pass_count: int
    attempt_count: int
    pass_rate: float
    last_pass_at_utc: str | None


@dataclass(frozen=True)
class RecipeDatabaseEvent:
    event_id: int
    recipe_id: str
    event_type: str
    occurred_at_utc: str
    record_sha256: str
    revision: int
    details: Mapping[str, Any]


class SQLiteRecipeRepository:
    """Drop-in recipe persistence backed by one migrated, pooled SQLite file."""

    def __init__(
        self,
        database: str | Path | SQLiteConnectionPool,
        *,
        max_connections: int = 8,
        busy_timeout_ms: int = 5_000,
        acquire_timeout_s: float = 10.0,
    ) -> None:
        if isinstance(database, SQLiteConnectionPool):
            self._pool = database
            self._owns_pool = False
        else:
            self._pool = SQLiteConnectionPool(
                database,
                max_connections=max_connections,
                busy_timeout_ms=busy_timeout_ms,
                acquire_timeout_s=acquire_timeout_s,
            )
            self._owns_pool = True
        try:
            migrate_database(self._pool)
            validate_database(self._pool)
        except Exception:
            if self._owns_pool:
                self._pool.close()
            raise

    @property
    def connection_pool(self) -> SQLiteConnectionPool:
        return self._pool

    def close(self) -> None:
        if self._owns_pool:
            self._pool.close()

    def __enter__(self) -> SQLiteRecipeRepository:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _main_projection(record: RecipeRecord) -> dict[str, str]:
        return {
            "recipe_id": record.recipe_id,
            "schema_version": record.schema_version,
            "display_name": record.display_name,
            "part_family": record.compatibility.part_family,
            "admission_status": record.admission_status,
            "source_sha256": record.source.sha256,
            "license_id": record.license.license_id,
            "license_approval_status": record.license.approval_status,
            "redistribution": record.license.redistribution,
            "provenance_origin": record.provenance.origin,
            "created_at_utc": record.provenance.created_at_utc,
        }

    def _record_from_row(self, connection: sqlite3.Connection, row: sqlite3.Row) -> RecipeRecord:
        record = decode_record(
            row["record_json"],
            expected_sha256=row["record_sha256"],
            expected_recipe_id=row["recipe_id"],
        )
        for column, expected in self._main_projection(record).items():
            if row[column] != expected:
                raise DatabaseIntegrityError(
                    f"recipe {record.recipe_id!r} has a divergent {column} projection"
                )
        if not isinstance(row["revision"], int) or row["revision"] < 1:
            raise DatabaseIntegrityError("recipe revision is outside its valid range")
        self._verify_child_projections(connection, record)
        return record

    @staticmethod
    def _rows(
        connection: sqlite3.Connection, sql: str, recipe_id: str
    ) -> tuple[tuple[Any, ...], ...]:
        return tuple(tuple(row) for row in connection.execute(sql, (recipe_id,)).fetchall())

    def _verify_child_projections(
        self, connection: sqlite3.Connection, record: RecipeRecord
    ) -> None:
        recipe_id = record.recipe_id
        tags = self._rows(
            connection,
            """
            SELECT recipe_id, tag_kind, tag
            FROM recipe_compatibility_tags
            WHERE recipe_id = ?
            ORDER BY recipe_id, tag_kind, tag
            """,
            recipe_id,
        )
        if tags != compatibility_rows(record):
            raise DatabaseIntegrityError("compatibility tag projection disagrees with record")

        parameters = self._rows(
            connection,
            """
            SELECT recipe_id, ordinal, parameter_key, parameter_kind, required, spec_json
            FROM recipe_parameters
            WHERE recipe_id = ?
            ORDER BY ordinal
            """,
            recipe_id,
        )
        normalized_parameters = tuple(
            (*row[:-1], bytes(row[-1])) for row in parameters
        )
        if normalized_parameters != parameter_rows(record):
            raise DatabaseIntegrityError("parameter projection disagrees with record")

        outputs = self._rows(
            connection,
            """
            SELECT recipe_id, ordinal, output_kind
            FROM recipe_expected_outputs
            WHERE recipe_id = ?
            ORDER BY ordinal
            """,
            recipe_id,
        )
        if outputs != output_rows(record):
            raise DatabaseIntegrityError("expected-output projection disagrees with record")

        reasons = self._rows(
            connection,
            """
            SELECT recipe_id, reason
            FROM recipe_rejection_reasons
            WHERE recipe_id = ?
            ORDER BY reason
            """,
            recipe_id,
        )
        if reasons != rejection_rows(record):
            raise DatabaseIntegrityError("rejection-reason projection disagrees with record")

        validation_columns = ", ".join(VALIDATION_COLUMNS)
        validations = self._rows(
            connection,
            f"""
            SELECT {validation_columns}
            FROM recipe_validations
            WHERE recipe_id = ?
            ORDER BY validation_id
            """,
            recipe_id,
        )
        if validations != validation_rows(record):
            raise DatabaseIntegrityError("validation projection disagrees with record")

        stats = connection.execute(
            """
            SELECT pass_count, attempt_count, pass_rate, last_pass_at_utc
            FROM recipe_stats
            WHERE recipe_id = ?
            """,
            (recipe_id,),
        ).fetchone()
        if stats is None:
            raise DatabaseIntegrityError("recipe statistics projection is missing")
        pass_count = len(record.validation_history)
        attempt_count = stats["attempt_count"]
        expected_rate = pass_count / attempt_count if attempt_count else 0.0
        if (
            stats["pass_count"] != pass_count
            or not isinstance(attempt_count, int)
            or attempt_count < pass_count
            or abs(float(stats["pass_rate"]) - expected_rate) > 1e-12
            or stats["last_pass_at_utc"] != last_pass_at_utc(record)
        ):
            raise DatabaseIntegrityError("recipe statistics projection disagrees with record")

    def _select_row(self, connection: sqlite3.Connection, recipe_id: str) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM recipe_records WHERE recipe_id = ?",
            (recipe_id,),
        ).fetchone()

    def get(self, recipe_id: str) -> RecipeRecord:
        with self._pool.transaction() as connection:
            row = self._select_row(connection, recipe_id)
            if row is None:
                raise RecipeNotFound(recipe_id)
            return self._record_from_row(connection, row)

    def _list_from_connection(
        self, connection: sqlite3.Connection
    ) -> tuple[RecipeRecord, ...]:
        rows = connection.execute(
            "SELECT * FROM recipe_records ORDER BY recipe_id"
        ).fetchall()
        return tuple(self._record_from_row(connection, row) for row in rows)

    def list(self) -> tuple[RecipeRecord, ...]:
        with self._pool.transaction() as connection:
            return self._list_from_connection(connection)

    @staticmethod
    def _insert_children(
        connection: sqlite3.Connection,
        record: RecipeRecord,
        *,
        attempt_count: int,
    ) -> None:
        connection.executemany(
            """
            INSERT INTO recipe_compatibility_tags (recipe_id, tag_kind, tag)
            VALUES (?, ?, ?)
            """,
            compatibility_rows(record),
        )
        connection.executemany(
            """
            INSERT INTO recipe_parameters
                (recipe_id, ordinal, parameter_key, parameter_kind, required, spec_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            parameter_rows(record),
        )
        connection.executemany(
            """
            INSERT INTO recipe_expected_outputs (recipe_id, ordinal, output_kind)
            VALUES (?, ?, ?)
            """,
            output_rows(record),
        )
        connection.executemany(
            """
            INSERT INTO recipe_rejection_reasons (recipe_id, reason)
            VALUES (?, ?)
            """,
            rejection_rows(record),
        )
        placeholders = ", ".join("?" for _ in VALIDATION_COLUMNS)
        connection.executemany(
            f"""
            INSERT INTO recipe_validations ({", ".join(VALIDATION_COLUMNS)})
            VALUES ({placeholders})
            """,
            validation_rows(record),
        )
        pass_count = len(record.validation_history)
        bounded_attempts = max(pass_count, attempt_count)
        pass_rate = pass_count / bounded_attempts if bounded_attempts else 0.0
        connection.execute(
            """
            INSERT INTO recipe_stats
                (recipe_id, pass_count, attempt_count, pass_rate, last_pass_at_utc)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                record.recipe_id,
                pass_count,
                bounded_attempts,
                pass_rate,
                last_pass_at_utc(record),
            ),
        )

    @staticmethod
    def _delete_children(connection: sqlite3.Connection, recipe_id: str) -> None:
        for table in (
            "recipe_compatibility_tags",
            "recipe_parameters",
            "recipe_expected_outputs",
            "recipe_rejection_reasons",
            "recipe_validations",
            "recipe_stats",
        ):
            connection.execute(f"DELETE FROM {table} WHERE recipe_id = ?", (recipe_id,))

    @staticmethod
    def _write_event(
        connection: sqlite3.Connection,
        *,
        recipe_id: str,
        event_type: str,
        record_sha256: str,
        revision: int,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        try:
            validated_details = _validate_event_details(
                event_type,
                dict(details) if details is not None else {},
                event_id="new",
            )
        except DatabaseIntegrityError as error:
            raise RecipeStoreError("invalid database event details") from error
        connection.execute(
            """
            INSERT INTO recipe_events
                (recipe_id, event_type, occurred_at_utc, record_sha256, revision, details_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                recipe_id,
                event_type,
                _utc_now(),
                record_sha256,
                revision,
                canonical_json_bytes(validated_details),
            ),
        )

    def _insert_record(
        self,
        connection: sqlite3.Connection,
        record: RecipeRecord,
        *,
        event_type: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if self._select_row(connection, record.recipe_id) is not None:
            raise DuplicateRecipe(record.recipe_id)
        encoded = encode_record(record)
        now = _utc_now()
        projection = self._main_projection(record)
        connection.execute(
            """
            INSERT INTO recipe_records (
                recipe_id, schema_version, display_name, part_family, admission_status,
                source_sha256, license_id, license_approval_status, redistribution,
                provenance_origin, created_at_utc, record_json, record_sha256, revision,
                updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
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
                now,
            ),
        )
        self._insert_children(connection, record, attempt_count=len(record.validation_history))
        self._write_event(
            connection,
            recipe_id=record.recipe_id,
            event_type=event_type,
            record_sha256=encoded.sha256,
            revision=1,
            details=details,
        )

    def _replace_record(
        self,
        connection: sqlite3.Connection,
        record: RecipeRecord,
        *,
        expected_sha256: str,
        event_type: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        old_stats = connection.execute(
            """
            SELECT pass_count, attempt_count
            FROM recipe_stats
            WHERE recipe_id = ?
            """,
            (record.recipe_id,),
        ).fetchone()
        if old_stats is None:
            raise DatabaseIntegrityError("cannot update a recipe with missing statistics")
        failed_attempts = max(0, old_stats["attempt_count"] - old_stats["pass_count"])
        encoded = encode_record(record)
        projection = self._main_projection(record)
        cursor = connection.execute(
            """
            UPDATE recipe_records
            SET schema_version = ?, display_name = ?, part_family = ?, admission_status = ?,
                source_sha256 = ?, license_id = ?, license_approval_status = ?,
                redistribution = ?, provenance_origin = ?, created_at_utc = ?,
                record_json = ?, record_sha256 = ?, revision = revision + 1,
                updated_at_utc = ?
            WHERE recipe_id = ? AND record_sha256 = ?
            """,
            (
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
                _utc_now(),
                record.recipe_id,
                expected_sha256,
            ),
        )
        if cursor.rowcount != 1:
            raise ConcurrentWriteError(f"recipe {record.recipe_id!r} changed during update")
        self._delete_children(connection, record.recipe_id)
        self._insert_children(
            connection,
            record,
            attempt_count=failed_attempts + len(record.validation_history),
        )
        revision = connection.execute(
            "SELECT revision FROM recipe_records WHERE recipe_id = ?", (record.recipe_id,)
        ).fetchone()[0]
        self._write_event(
            connection,
            recipe_id=record.recipe_id,
            event_type=event_type,
            record_sha256=encoded.sha256,
            revision=revision,
            details=details,
        )

    def put_quarantined(self, record: RecipeRecord) -> None:
        if record.admission_status != "quarantined":
            raise RecipeStoreError("new records must enter through quarantine")
        with self._pool.transaction(write=True) as connection:
            self._insert_record(connection, record, event_type="inserted")

    def record_rejection(self, recipe_id: str, decision: AdmissionDecision) -> RecipeRecord:
        if decision.admitted or not decision.reasons:
            raise RecipeStoreError("only a rejected gate decision can be persisted")
        with self._pool.transaction(write=True) as connection:
            row = self._select_row(connection, recipe_id)
            if row is None:
                raise RecipeNotFound(recipe_id)
            current = self._record_from_row(connection, row)
            updated = RecipeRecord.model_validate(
                {
                    **current.model_dump(mode="python"),
                    "admission_status": "rejected",
                    "rejection_reasons": tuple(sorted(set(decision.reasons))),
                }
            )
            self._replace_record(
                connection,
                updated,
                expected_sha256=row["record_sha256"],
                event_type="rejected",
                details={"containment_backend": decision.containment_backend},
            )
            return updated

    def persist_measured_pass(
        self,
        recipe_id: str,
        *,
        decision: AdmissionDecision,
        claim: MeasuredPassClaim,
        bundle: MeasuredArtifactBundle,
    ) -> RecipeRecord:
        if not decision.admitted or decision.reasons:
            raise RecipeStoreError("recipe gate did not authorize measured admission")
        with self._pool.transaction(write=True) as connection:
            row = self._select_row(connection, recipe_id)
            if row is None:
                raise RecipeNotFound(recipe_id)
            current = self._record_from_row(connection, row)
            if current.admission_status != "quarantined":
                raise RecipeStoreError("measured admission requires a quarantined current record")
            measured = verify_measured_pass(current, claim, bundle)
            if any(
                item.validation_id == measured.validation_id
                for item in current.validation_history
            ):
                raise RecipeStoreError("measured validation ID was already used")
            history = tuple(
                sorted(
                    (*current.validation_history, measured),
                    key=lambda item: item.validation_id,
                )
            )
            updated = RecipeRecord.model_validate(
                {
                    **current.model_dump(mode="python"),
                    "admission_status": "admitted",
                    "rejection_reasons": (),
                    "validation_history": history,
                }
            )
            self._replace_record(
                connection,
                updated,
                expected_sha256=row["record_sha256"],
                event_type="admitted",
                details={
                    "containment_backend": decision.containment_backend,
                    "validation_id": measured.validation_id,
                },
            )
            return updated

    def import_records(
        self,
        records: Iterable[RecipeRecord],
        *,
        on_conflict: Literal["error", "skip", "replace"] = "error",
    ) -> int:
        """Atomically import canonical records from the legacy file-store boundary."""

        if on_conflict not in {"error", "skip", "replace"}:
            raise ValueError("on_conflict must be 'error', 'skip', or 'replace'")
        batch = tuple(records)
        recipe_ids = tuple(record.recipe_id for record in batch)
        if len(set(recipe_ids)) != len(recipe_ids):
            raise DuplicateRecipe("import batch contains duplicate recipe IDs")
        imported = 0
        with self._pool.transaction(write=True) as connection:
            for record in batch:
                row = self._select_row(connection, record.recipe_id)
                if row is None:
                    self._insert_record(connection, record, event_type="imported")
                    imported += 1
                elif on_conflict == "skip":
                    continue
                elif on_conflict == "error":
                    raise DuplicateRecipe(record.recipe_id)
                else:
                    self._record_from_row(connection, row)
                    self._replace_record(
                        connection,
                        record,
                        expected_sha256=row["record_sha256"],
                        event_type="replaced",
                        details={"source": "legacy_import"},
                    )
                    imported += 1
        return imported

    def record_validation_failure(self, recipe_id: str, failure_code: str) -> RecipeStatistics:
        """Record a bounded failed attempt without manufacturing a measured PASS claim."""

        if (
            not isinstance(failure_code, str)
            or len(failure_code) > 64
            or _CANONICAL_FAILURE_CODE.fullmatch(failure_code) is None
        ):
            raise ValueError("failure_code must be a bounded canonical token")
        with self._pool.transaction(write=True) as connection:
            row = self._select_row(connection, recipe_id)
            if row is None:
                raise RecipeNotFound(recipe_id)
            self._record_from_row(connection, row)
            stats = connection.execute(
                """
                SELECT pass_count, attempt_count, last_pass_at_utc
                FROM recipe_stats
                WHERE recipe_id = ?
                """,
                (recipe_id,),
            ).fetchone()
            attempts = stats["attempt_count"] + 1
            rate = stats["pass_count"] / attempts
            connection.execute(
                """
                UPDATE recipe_stats
                SET attempt_count = ?, pass_rate = ?
                WHERE recipe_id = ?
                """,
                (attempts, rate, recipe_id),
            )
            self._write_event(
                connection,
                recipe_id=recipe_id,
                event_type="validation_failed",
                record_sha256=row["record_sha256"],
                revision=row["revision"],
                details={"failure_code": failure_code},
            )
            return RecipeStatistics(
                recipe_id=recipe_id,
                pass_count=stats["pass_count"],
                attempt_count=attempts,
                pass_rate=rate,
                last_pass_at_utc=stats["last_pass_at_utc"],
            )

    def statistics(self, recipe_id: str) -> RecipeStatistics:
        with self._pool.transaction() as connection:
            row = connection.execute(
                """
                SELECT recipe_id, pass_count, attempt_count, pass_rate, last_pass_at_utc
                FROM recipe_stats
                WHERE recipe_id = ?
                """,
                (recipe_id,),
            ).fetchone()
            if row is None:
                raise RecipeNotFound(recipe_id)
            return RecipeStatistics(**dict(row))

    def retrieve_candidates(
        self, query: RecipeQuery, *, limit: int = 10
    ) -> tuple[RetrievalCandidate, ...]:
        """Use indexed relational projections, then revalidate canonical records."""

        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("retrieval limit must be an integer from 1 through 100")
        clauses = ["r.admission_status = 'admitted'", "r.part_family = ?"]
        arguments: list[Any] = [query.part_family]
        required = (
            ("interface", query.required_interfaces),
            ("feature", query.required_features),
            ("process", query.required_processes),
        )
        for tag_kind, tokens in required:
            for token in tokens:
                clauses.append(
                    """
                    EXISTS (
                        SELECT 1
                        FROM recipe_compatibility_tags AS required_tag
                        WHERE required_tag.recipe_id = r.recipe_id
                          AND required_tag.tag_kind = ?
                          AND required_tag.tag = ?
                    )
                    """
                )
                arguments.extend((tag_kind, token))
        sql = f"""
            SELECT r.*
            FROM recipe_records AS r
            WHERE {" AND ".join(clauses)}
        """
        required_interfaces = set(query.required_interfaces)
        required_features = set(query.required_features)
        required_processes = set(query.required_processes)

        def validated_candidates() -> Iterable[RetrievalCandidate]:
            with self._pool.transaction() as connection:
                for row in connection.execute(sql, arguments):
                    record = self._record_from_row(connection, row)
                    try:
                        record.validate_parameters(query.parameters)
                    except ValueError:
                        continue
                    interfaces = set(record.compatibility.interface_kinds)
                    features = set(record.compatibility.features)
                    processes = set(record.compatibility.processes)
                    exact_matches = sum(
                        (
                            interfaces == required_interfaces,
                            features == required_features,
                            processes == required_processes,
                        )
                    )
                    extras = (
                        len(interfaces - required_interfaces)
                        + len(features - required_features)
                        + len(processes - required_processes)
                    )
                    yield RetrievalCandidate(
                        recipe_id=record.recipe_id,
                        compatibility_score=1_000 + (exact_matches * 100) - extras,
                        measured_pass_count=len(record.validation_history),
                    )

        return tuple(
            heapq.nsmallest(
                limit,
                validated_candidates(),
                key=lambda candidate: (
                    -candidate.compatibility_score,
                    -candidate.measured_pass_count,
                    candidate.recipe_id,
                ),
            )
        )

    def events(
        self, *, recipe_id: str | None = None, limit: int = 100
    ) -> tuple[RecipeDatabaseEvent, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1_000:
            raise ValueError("event limit must be an integer from 1 through 1000")
        where = "WHERE recipe_id = ?" if recipe_id is not None else ""
        arguments: tuple[Any, ...] = (recipe_id, limit) if recipe_id is not None else (limit,)
        with self._pool.transaction() as connection:
            rows = connection.execute(
                f"""
                SELECT event_id, recipe_id, event_type, occurred_at_utc,
                       record_sha256, revision, details_json
                FROM recipe_events
                {where}
                ORDER BY event_id DESC
                LIMIT ?
                """,
                arguments,
            ).fetchall()
            events: list[RecipeDatabaseEvent] = []
            for row in rows:
                validated = _validated_event_row(row)
                events.append(
                    RecipeDatabaseEvent(
                        event_id=validated.event_id,
                        recipe_id=validated.recipe_id,
                        event_type=validated.event_type,
                        occurred_at_utc=validated.occurred_at_utc,
                        record_sha256=validated.record_sha256,
                        revision=validated.revision,
                        details=validated.details,
                    )
                )
            return tuple(events)

    @staticmethod
    def _verify_event_rows(
        connection: sqlite3.Connection,
    ) -> _EventVerificationReport:
        baseline_rows = connection.execute(
            """
            SELECT recipe_id, baseline_at_utc, record_sha256, revision,
                   failed_attempt_count, reason
            FROM recipe_audit_baselines
            ORDER BY recipe_id
            """
        ).fetchall()
        cutover_rows = connection.execute(
            """
            SELECT cutovers.recipe_id, cutovers.cutover_at_utc,
                   cutovers.record_sha256, cutovers.revision,
                   cutovers.failed_attempt_count, cutovers.cutoff_event_id,
                   cutovers.reason,
                   EXISTS (
                       SELECT 1
                       FROM recipe_events AS anchor
                       WHERE anchor.recipe_id = cutovers.recipe_id
                         AND anchor.event_id = cutovers.cutoff_event_id
                   ) AS anchor_exists
            FROM recipe_audit_cutovers AS cutovers
            ORDER BY cutovers.recipe_id
            """
        ).fetchall()
        rows = connection.execute(
            """
            SELECT event_id, recipe_id, event_type, occurred_at_utc,
                   record_sha256, revision, details_json
            FROM recipe_events
            ORDER BY recipe_id, event_id
            """
        ).fetchall()
        state: dict[str, _AuditState] = {}
        failed_event_counts: dict[str, int] = {}
        event_cutoffs: dict[str, int] = {}
        cutover_failed_attempt_counts: dict[str, int] = {}
        retained_cutover_failure_counts: dict[str, int] = {}
        fully_verified_event_count = 0
        retained_pre_cutover_event_count = 0
        for row in baseline_rows:
            recipe_id = row["recipe_id"]
            if type(recipe_id) is not str or not recipe_id:
                raise DatabaseIntegrityError("audit baseline has an invalid recipe ID")
            _, baseline_at = _validated_utc_second(
                row["baseline_at_utc"],
                label=f"recipe {recipe_id!r} audit baseline",
            )
            record_sha256 = row["record_sha256"]
            revision = row["revision"]
            failed_attempt_count = row["failed_attempt_count"]
            reason = row["reason"]
            if (
                type(record_sha256) is not str
                or _SHA256.fullmatch(record_sha256) is None
                or type(revision) is not int
                or revision < 1
                or type(failed_attempt_count) is not int
                or failed_attempt_count < 0
                or reason != "pre_audit_registry"
            ):
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} has an invalid audit baseline"
                )
            state[recipe_id] = _AuditState(revision, record_sha256, baseline_at)
            failed_event_counts[recipe_id] = failed_attempt_count
        for row in cutover_rows:
            recipe_id = row["recipe_id"]
            if type(recipe_id) is not str or not recipe_id:
                raise DatabaseIntegrityError("audit cutover has an invalid recipe ID")
            if recipe_id in state:
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} has conflicting audit roots"
                )
            _, cutover_at = _validated_utc_second(
                row["cutover_at_utc"],
                label=f"recipe {recipe_id!r} audit cutover",
            )
            record_sha256 = row["record_sha256"]
            revision = row["revision"]
            failed_attempt_count = row["failed_attempt_count"]
            cutoff_event_id = row["cutoff_event_id"]
            reason = row["reason"]
            if (
                type(record_sha256) is not str
                or _SHA256.fullmatch(record_sha256) is None
                or type(revision) is not int
                or revision < 1
                or type(failed_attempt_count) is not int
                or failed_attempt_count < 0
                or type(cutoff_event_id) is not int
                or cutoff_event_id < 1
                or reason != "pre_audit_events"
                or row["anchor_exists"] != 1
            ):
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} has an invalid audit cutover"
                )
            state[recipe_id] = _AuditState(revision, record_sha256, cutover_at)
            failed_event_counts[recipe_id] = failed_attempt_count
            event_cutoffs[recipe_id] = cutoff_event_id
            cutover_failed_attempt_counts[recipe_id] = failed_attempt_count
            retained_cutover_failure_counts[recipe_id] = 0
        validated_events = _validated_event_rows(rows)
        for event in validated_events:
            recipe_id = event.recipe_id
            cutoff_event_id = event_cutoffs.get(recipe_id)
            if cutoff_event_id is not None and event.event_id <= cutoff_event_id:
                retained_pre_cutover_event_count += 1
                if event.event_type == "validation_failed":
                    retained_cutover_failure_counts[recipe_id] += 1
                continue
            fully_verified_event_count += 1
            previous = state.get(recipe_id)
            state[recipe_id] = _advance_event_state(previous, event)
            if event.event_type == "validation_failed":
                failed_event_counts[recipe_id] = failed_event_counts.get(recipe_id, 0) + 1

        for recipe_id, retained_failure_count in (
            retained_cutover_failure_counts.items()
        ):
            if retained_failure_count > cutover_failed_attempt_counts[recipe_id]:
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} audit cutover masks retained failures"
                )

        current_rows = connection.execute(
            """
            SELECT records.recipe_id, records.revision, records.record_sha256,
                   stats.pass_count, stats.attempt_count,
                   (
                       SELECT count(*)
                       FROM recipe_validations AS validations
                       WHERE validations.recipe_id = records.recipe_id
                   ) AS validation_count
            FROM recipe_records AS records
            LEFT JOIN recipe_stats AS stats USING (recipe_id)
            ORDER BY records.recipe_id
            """
        ).fetchall()
        if len(current_rows) != len(state):
            raise DatabaseIntegrityError("audit log does not cover every canonical recipe")
        for row in current_rows:
            recipe_id = str(row["recipe_id"])
            current_revision = row["revision"]
            current_sha256 = row["record_sha256"]
            if (
                type(current_revision) is not int
                or current_revision < 1
                or type(current_sha256) is not str
                or _SHA256.fullmatch(current_sha256) is None
            ):
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} has invalid current audit state"
                )
            final_state = state.get(recipe_id)
            if final_state is None or (
                final_state.revision,
                final_state.record_sha256,
            ) != (current_revision, current_sha256):
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} final audit event disagrees with current state"
                )
            pass_count = row["pass_count"]
            attempt_count = row["attempt_count"]
            validation_count = row["validation_count"]
            if (
                type(pass_count) is not int
                or type(attempt_count) is not int
                or type(validation_count) is not int
                or pass_count < 0
                or attempt_count < pass_count
                or pass_count != validation_count
            ):
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} has invalid audit statistics"
                )
            if attempt_count - pass_count != failed_event_counts.get(recipe_id, 0):
                raise DatabaseIntegrityError(
                    f"recipe {recipe_id!r} failed-attempt audit count disagrees with statistics"
                )
        return _EventVerificationReport(
            total_event_count=len(rows),
            fully_verified_event_count=fully_verified_event_count,
            retained_pre_cutover_event_count=retained_pre_cutover_event_count,
            cutover_count=len(cutover_rows),
        )

    def verify_event_log(self) -> int:
        """Validate auditable sequences and return the total retained event count.

        Rows at or before an explicit migration cutover are validated structurally,
        but their unreconstructable predecessor sequence is not claimed as verified.
        """

        with self._pool.transaction() as connection:
            return self._verify_event_rows(connection).total_event_count

    def validate(self) -> Mapping[str, Any]:
        report = dict(validate_database(self._pool))
        with self._pool.transaction() as connection:
            records = self._list_from_connection(connection)
            event_verification = self._verify_event_rows(connection)
        report["record_count"] = len(records)
        report["record_projections"] = "ok"
        report["event_count"] = event_verification.total_event_count
        report["fully_verified_event_count"] = (
            event_verification.fully_verified_event_count
        )
        report["retained_pre_cutover_event_count"] = (
            event_verification.retained_pre_cutover_event_count
        )
        report["cutover_count"] = event_verification.cutover_count
        report["event_log"] = (
            "ok_with_cutovers" if event_verification.cutover_count else "ok"
        )
        return report


SQLiteRecipeStore = SQLiteRecipeRepository
