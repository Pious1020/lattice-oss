"""Durable feedback storage for verified recipe outcomes.

Every public operation is fail-soft. Writes are acknowledged only after SQLite
commits them, serialized through one in-process writer, and retried when another
process temporarily owns the database write lock.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .db import DatabaseBusyError, RecipeDatabaseError, SQLiteConnectionPool
from .proofs import recompute_verification_report


_DB_ENV_VAR = "LATTICE_RECIPES_DB_PATH"
_DEFAULT_DB_PATH = Path(__file__).resolve().parents[3] / "db" / "recipes.db"
_BUSY_TIMEOUT_MS = 1_000
_LOCK_RETRY_DELAYS_SECONDS = (0.02, 0.05, 0.10, 0.20, 0.40)
_ACKNOWLEDGEMENT_TIMEOUT_SECONDS = 10.0
_QUEUE_START_TIMEOUT_SECONDS = 60.0
_SCHEMA_VERSION = "7"
_MAX_SQLITE_INTEGER = (1 << 63) - 1
_POOL_MAX_PATHS = 4
_POOL_CONNECTIONS_PER_PATH = 4
_REGISTRY_STATS_MARKER_COLUMNS = frozenset(
    {
        "attempt_count",
        "pass_rate",
        "last_pass_at_utc",
    }
)

_INDEX_CONTRACTS = {
    "uq_recipe_learning_stats_recipe_id": (
        "recipe_learning_stats",
        True,
        ("recipe_id",),
    ),
    "uq_recipe_learning_run_results_id": (
        "recipe_learning_run_results",
        True,
        ("id",),
    ),
    "uq_recipe_learning_run_results_event_id": (
        "recipe_learning_run_results",
        True,
        ("event_id",),
    ),
    "idx_recipe_learning_run_results_recipe_id": (
        "recipe_learning_run_results",
        False,
        ("recipe_id", "id"),
    ),
    "uq_recipe_learning_validation_errors_id": (
        "recipe_learning_validation_errors",
        True,
        ("id",),
    ),
    "idx_recipe_learning_validation_errors_recipe_id": (
        "recipe_learning_validation_errors",
        False,
        ("recipe_id", "id"),
    ),
}

_INDEX_SQL = (
    """
        CREATE UNIQUE INDEX uq_recipe_learning_stats_recipe_id
        ON recipe_learning_stats(recipe_id COLLATE BINARY ASC)
    """,
    """
        CREATE UNIQUE INDEX uq_recipe_learning_run_results_id
        ON recipe_learning_run_results(id COLLATE BINARY ASC)
    """,
    """
        CREATE UNIQUE INDEX uq_recipe_learning_run_results_event_id
        ON recipe_learning_run_results(event_id COLLATE BINARY ASC)
    """,
    """
        CREATE INDEX idx_recipe_learning_run_results_recipe_id
        ON recipe_learning_run_results(
            recipe_id COLLATE BINARY ASC,
            id COLLATE BINARY ASC
        )
    """,
    """
        CREATE UNIQUE INDEX uq_recipe_learning_validation_errors_id
        ON recipe_learning_validation_errors(id COLLATE BINARY ASC)
    """,
    """
        CREATE INDEX idx_recipe_learning_validation_errors_recipe_id
        ON recipe_learning_validation_errors(
            recipe_id COLLATE BINARY ASC,
            id COLLATE BINARY ASC
        )
    """,
)

_META_TABLE_SQL = """
    CREATE TABLE recipe_learning_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
"""

_TABLE_SQL = {
    "recipe_learning_stats": """
        CREATE TABLE recipe_learning_stats (
            recipe_id TEXT PRIMARY KEY,
            pass_count INTEGER NOT NULL DEFAULT 0,
            fail_count INTEGER NOT NULL DEFAULT 0,
            verified_pass_rate REAL NOT NULL DEFAULT 0.0,
            quarantined INTEGER NOT NULL DEFAULT 0,
            latest_event_id TEXT,
            updated_at TEXT NOT NULL
        )
    """,
    "recipe_learning_run_results": """
        CREATE TABLE recipe_learning_run_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            recipe_id TEXT NOT NULL,
            success INTEGER NOT NULL,
            validation_errors TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
    """,
    "recipe_learning_validation_errors": """
        CREATE TABLE recipe_learning_validation_errors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_result_id INTEGER NOT NULL,
            recipe_id TEXT NOT NULL,
            error TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            FOREIGN KEY (run_result_id) REFERENCES recipe_learning_run_results(id)
        )
    """,
}
_REBUILD_TABLES = {
    table: f"{table}_rebuild_v{_SCHEMA_VERSION}"
    for table in _TABLE_SQL
}

_LEGACY_LEARNING_TABLES = {
    "recipe_stats": (
        "recipe_learning_stats",
        frozenset(
            {
                "recipe_id",
                "pass_count",
                "fail_count",
            }
        ),
    ),
    "recipe_run_results": (
        "recipe_learning_run_results",
        frozenset(
            {
                "recipe_id",
                "success",
            }
        ),
    ),
    "recipe_validation_errors": (
        "recipe_learning_validation_errors",
        frozenset(
            {
                "run_result_id",
                "error",
            }
        ),
    ),
}

_TRIGGER_SQL = {
    "trg_recipe_learning_run_results_no_replace": """
        CREATE TRIGGER trg_recipe_learning_run_results_no_replace
        BEFORE INSERT ON recipe_learning_run_results
        WHEN EXISTS (
            SELECT 1
            FROM recipe_learning_run_results
            WHERE id = NEW.id OR event_id = NEW.event_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'recipe_learning_run_results is immutable');
        END
    """,
    "trg_recipe_learning_run_results_no_update": """
        CREATE TRIGGER trg_recipe_learning_run_results_no_update
        BEFORE UPDATE ON recipe_learning_run_results
        BEGIN
            SELECT RAISE(ABORT, 'recipe_learning_run_results is immutable');
        END
    """,
    "trg_recipe_learning_run_results_no_delete": """
        CREATE TRIGGER trg_recipe_learning_run_results_no_delete
        BEFORE DELETE ON recipe_learning_run_results
        BEGIN
            SELECT RAISE(ABORT, 'recipe_learning_run_results is immutable');
        END
    """,
    "trg_recipe_learning_validation_errors_no_update": """
        CREATE TRIGGER trg_recipe_learning_validation_errors_no_update
        BEFORE UPDATE ON recipe_learning_validation_errors
        BEGIN
            SELECT RAISE(ABORT, 'recipe_learning_validation_errors is immutable');
        END
    """,
    "trg_recipe_learning_validation_errors_no_delete": """
        CREATE TRIGGER trg_recipe_learning_validation_errors_no_delete
        BEFORE DELETE ON recipe_learning_validation_errors
        BEGIN
            SELECT RAISE(ABORT, 'recipe_learning_validation_errors is immutable');
        END
    """,
    "trg_recipe_learning_validation_errors_no_replace": """
        CREATE TRIGGER trg_recipe_learning_validation_errors_no_replace
        BEFORE INSERT ON recipe_learning_validation_errors
        WHEN EXISTS (
            SELECT 1
            FROM recipe_learning_validation_errors
            WHERE id = NEW.id
        )
        BEGIN
            SELECT RAISE(ABORT, 'recipe_learning_validation_errors is immutable');
        END
    """,
    "trg_recipe_learning_validation_errors_require_result": """
        CREATE TRIGGER trg_recipe_learning_validation_errors_require_result
        BEFORE INSERT ON recipe_learning_validation_errors
        WHEN NOT EXISTS (
            SELECT 1
            FROM recipe_learning_run_results
            WHERE id = NEW.run_result_id
              AND recipe_id = NEW.recipe_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'validation error requires a run result');
        END
    """,
}


@dataclass
class _WriteRequest:
    event_id: str
    recipe_id: str
    success: bool
    validation_errors: list[str]
    db_path: Path
    acknowledged: threading.Event = field(default_factory=threading.Event)
    started: threading.Event = field(default_factory=threading.Event)
    cancelled: threading.Event = field(default_factory=threading.Event)
    resolution_lock: threading.Lock = field(default_factory=threading.Lock)
    resolved: bool = False
    committed: bool = False


@dataclass
class _DrainRequest:
    acknowledged: threading.Event = field(default_factory=threading.Event)


@dataclass
class _PoolEntry:
    pool: SQLiteConnectionPool
    borrowers: int = 0
    retired: bool = False


_QueueItem = _WriteRequest | _DrainRequest
_WRITE_QUEUE: queue.Queue[_QueueItem] = queue.Queue()
_WRITER_LOCK = threading.Lock()
_WRITER_THREAD: threading.Thread | None = None
_WRITER_PID = os.getpid()
_POOL_CONDITION = threading.Condition(threading.RLock())
_POOL_REGISTRY: OrderedDict[Path, _PoolEntry] = OrderedDict()
_POOL_PID = os.getpid()


def _database_path() -> Path:
    override = os.environ.get(_DB_ENV_VAR)
    if not override:
        return _DEFAULT_DB_PATH

    path = Path(override).expanduser()
    if not path.is_absolute():
        path = _DEFAULT_DB_PATH.parents[1] / path
    return Path(os.path.abspath(path))


def _reset_writer_after_fork() -> None:
    """Discard process-bound queues, locks, threads, and SQLite pool handles."""

    global _POOL_CONDITION, _POOL_PID, _POOL_REGISTRY
    global _WRITE_QUEUE, _WRITER_LOCK, _WRITER_THREAD, _WRITER_PID

    _WRITE_QUEUE = queue.Queue()
    _WRITER_LOCK = threading.Lock()
    _WRITER_THREAD = None
    _WRITER_PID = os.getpid()
    # SQLite connections and synchronization primitives must never cross a
    # fork. Do not acquire or close the inherited pool locks here: another
    # parent thread may have owned them when fork() copied the process.
    for entry in _POOL_REGISTRY.values():
        entry.retired = True
    _POOL_CONDITION = threading.Condition(threading.RLock())
    _POOL_REGISTRY = OrderedDict()
    _POOL_PID = os.getpid()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_writer_after_fork)


def _ensure_process_writer_state() -> None:
    if _WRITER_PID != os.getpid() or _POOL_PID != os.getpid():
        _reset_writer_after_fork()


def _ensure_process_pool_state() -> None:
    if _POOL_PID != os.getpid() or _WRITER_PID != os.getpid():
        _reset_writer_after_fork()


def _writer_loop(write_queue: queue.Queue[_QueueItem]) -> None:
    while True:
        request = write_queue.get()
        committed = False
        try:
            if isinstance(request, _WriteRequest):
                request.started.set()
                committed = (
                    False if request.cancelled.is_set() else _write_with_retry(request)
                )
        except Exception:  # noqa: BLE001 - writer must acknowledge every request
            if isinstance(request, _WriteRequest):
                committed = False
        finally:
            if isinstance(request, _WriteRequest):
                _resolve_request(request, committed)
            request.acknowledged.set()
            write_queue.task_done()


def _resolve_request(request: _WriteRequest, committed: bool) -> None:
    with request.resolution_lock:
        if request.resolved:
            return
        request.committed = committed
        request.resolved = True


def _ensure_writer() -> None:
    global _WRITER_THREAD

    _ensure_process_writer_state()
    with _WRITER_LOCK:
        if _WRITER_THREAD is not None and _WRITER_THREAD.is_alive():
            return
        _WRITER_THREAD = threading.Thread(
            target=_writer_loop,
            args=(_WRITE_QUEUE,),
            name="lattice-recipe-learning-writer",
            daemon=True,
        )
        _WRITER_THREAD.start()


def _new_connection_pool(path: Path) -> SQLiteConnectionPool:
    return SQLiteConnectionPool(
        path,
        max_connections=_POOL_CONNECTIONS_PER_PATH,
        busy_timeout_ms=_BUSY_TIMEOUT_MS,
        acquire_timeout_s=_ACKNOWLEDGEMENT_TIMEOUT_SECONDS,
    )


def _pool_path_key(path: Path) -> Path:
    """Normalize aliases without following a symlink past the pool's guard."""

    return Path(os.path.abspath(path.expanduser()))


@contextmanager
def _connection_pool(path: Path) -> Iterator[SQLiteConnectionPool]:
    """Borrow one of a bounded set of process-local, path-keyed pools."""

    _ensure_process_pool_state()
    key = _pool_path_key(path)
    deadline = time.monotonic() + _ACKNOWLEDGEMENT_TIMEOUT_SECONDS
    entry: _PoolEntry | None = None
    retired_pool: SQLiteConnectionPool | None = None

    with _POOL_CONDITION:
        while True:
            entry = _POOL_REGISTRY.get(key)
            if entry is not None and not entry.pool.closed:
                entry.borrowers += 1
                _POOL_REGISTRY.move_to_end(key)
                break
            if entry is not None:
                _POOL_REGISTRY.pop(key, None)
                entry.retired = True
                if entry.borrowers == 0:
                    retired_pool = entry.pool

            if len(_POOL_REGISTRY) < _POOL_MAX_PATHS:
                try:
                    new_pool = _new_connection_pool(key)
                except Exception:
                    if retired_pool is not None:
                        retired_pool.close(wait=False)
                    raise
                entry = _PoolEntry(pool=new_pool, borrowers=1)
                _POOL_REGISTRY[key] = entry
                break

            idle_key = next(
                (
                    candidate_key
                    for candidate_key, candidate in _POOL_REGISTRY.items()
                    if candidate.borrowers == 0
                ),
                None,
            )
            if idle_key is not None:
                idle_entry = _POOL_REGISTRY.pop(idle_key)
                idle_entry.retired = True
                retired_pool = idle_entry.pool
                try:
                    new_pool = _new_connection_pool(key)
                except Exception:
                    retired_pool.close(wait=False)
                    raise
                entry = _PoolEntry(pool=new_pool, borrowers=1)
                _POOL_REGISTRY[key] = entry
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DatabaseBusyError(
                    "no learning SQLite pool path became available before timeout"
                )
            _POOL_CONDITION.wait(remaining)

    if retired_pool is not None:
        retired_pool.close(wait=False)
    assert entry is not None
    try:
        yield entry.pool
    finally:
        close_pool: SQLiteConnectionPool | None = None
        with _POOL_CONDITION:
            entry.borrowers -= 1
            if entry.borrowers < 0:
                entry.borrowers = 0
                entry.retired = True
            if entry.retired and entry.borrowers == 0:
                close_pool = entry.pool
            _POOL_CONDITION.notify_all()
        if close_pool is not None:
            close_pool.close(wait=False)


def _close_connection_pools(path: Path | None = None) -> None:
    """Retire cached pools, deferring close until active borrowers return."""

    pools_to_close: list[SQLiteConnectionPool] = []
    key = _pool_path_key(path) if path is not None else None
    with _POOL_CONDITION:
        if key is None:
            entries = list(_POOL_REGISTRY.values())
            _POOL_REGISTRY.clear()
        else:
            selected = _POOL_REGISTRY.pop(key, None)
            entries = [] if selected is None else [selected]
        for entry in entries:
            entry.retired = True
            if entry.borrowers == 0:
                pools_to_close.append(entry.pool)
        _POOL_CONDITION.notify_all()
    for pool in pools_to_close:
        pool.close(wait=False)


atexit.register(_close_connection_pools)


def _write_with_retry(request: _WriteRequest) -> bool:
    try:
        request.db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    delays = (0.0, *_LOCK_RETRY_DELAYS_SECONDS)
    for attempt, delay in enumerate(delays):
        if request.cancelled.is_set():
            return False
        if delay:
            time.sleep(delay)
        if request.cancelled.is_set():
            return False

        try:
            with _connection_pool(request.db_path) as pool:
                # The caller can cancel an unstarted queue item. Once this lock
                # is held, resolution and the transaction commit are atomic.
                with request.resolution_lock:
                    if request.cancelled.is_set():
                        return False
                    with pool.transaction(write=True) as connection:
                        _write_result(connection, request)
                    request.committed = True
                    request.resolved = True
                    return True
        except DatabaseBusyError:
            if attempt == len(delays) - 1:
                return False
        except (OSError, RecipeDatabaseError, sqlite3.Error, TypeError, ValueError):
            return False

    return False


def _write_result(connection: sqlite3.Connection, request: _WriteRequest) -> None:
    _ensure_learning_schema(connection)
    validation_errors_json = json.dumps(
        request.validation_errors,
        ensure_ascii=False,
    )

    # A retry after an ambiguous commit must not count the same outcome twice.
    already_committed = connection.execute(
        """
        SELECT recipe_id, success, validation_errors
        FROM recipe_learning_run_results
        WHERE event_id = ?
        """,
        (request.event_id,),
    ).fetchone()
    if already_committed is not None:
        try:
            stored_errors = json.loads(str(already_committed[2]))
        except (TypeError, ValueError):
            stored_errors = None
        stored_success = _nonnegative_integer(already_committed[1]) != 0
        if (
            str(already_committed[0]) != request.recipe_id
            or stored_success is not request.success
            or stored_errors != request.validation_errors
        ):
            raise ValueError("event_id already belongs to a different outcome")
        return

    recorded_at = _utc_timestamp()
    run_result_id = _next_integer_id(connection, "recipe_learning_run_results")
    connection.execute(
        """
        INSERT INTO recipe_learning_run_results (
            id,
            event_id,
            recipe_id,
            success,
            validation_errors,
            recorded_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            run_result_id,
            request.event_id,
            request.recipe_id,
            int(request.success),
            validation_errors_json,
            recorded_at,
        ),
    )

    if request.validation_errors:
        first_error_id = _next_integer_id(
            connection,
            "recipe_learning_validation_errors",
            span=len(request.validation_errors),
        )
        connection.executemany(
            """
            INSERT INTO recipe_learning_validation_errors (
                id,
                run_result_id,
                recipe_id,
                error,
                recorded_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                (
                    first_error_id + offset,
                    run_result_id,
                    request.recipe_id,
                    error,
                    recorded_at,
                )
                for offset, error in enumerate(request.validation_errors)
            ),
        )

    pass_increment = int(request.success)
    fail_increment = int(not request.success)
    existing = connection.execute(
        """
        SELECT pass_count, fail_count, quarantined
        FROM recipe_learning_stats
        WHERE recipe_id = ?
        """,
        (request.recipe_id,),
    ).fetchone()
    if existing is None:
        mirrored = _existing_mirrored_stats(connection, request.recipe_id)
        existing_passes, existing_failures, was_quarantined = mirrored or (
            0,
            0,
            False,
        )
        pass_count = min(
            _MAX_SQLITE_INTEGER,
            _nonnegative_integer(existing_passes) + pass_increment,
        )
        fail_count = min(
            _MAX_SQLITE_INTEGER,
            _nonnegative_integer(existing_failures) + fail_increment,
        )
    else:
        pass_count = min(
            _MAX_SQLITE_INTEGER,
            _nonnegative_integer(existing[0]) + pass_increment,
        )
        fail_count = min(
            _MAX_SQLITE_INTEGER,
            _nonnegative_integer(existing[1]) + fail_increment,
        )
        was_quarantined = bool(existing[2])

    total = pass_count + fail_count
    verified_pass_rate = pass_count / total if total else 0.0
    quarantined = was_quarantined or (
        fail_count > 10 and verified_pass_rate < 0.20
    )
    connection.execute(
        """
        INSERT INTO recipe_learning_stats (
            recipe_id,
            pass_count,
            fail_count,
            verified_pass_rate,
            quarantined,
            latest_event_id,
            updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(recipe_id COLLATE BINARY) DO UPDATE SET
            pass_count = excluded.pass_count,
            fail_count = excluded.fail_count,
            verified_pass_rate = excluded.verified_pass_rate,
            quarantined = excluded.quarantined,
            latest_event_id = excluded.latest_event_id,
            updated_at = excluded.updated_at
        """,
        (
            request.recipe_id,
            pass_count,
            fail_count,
            verified_pass_rate,
            int(quarantined),
            request.event_id,
            recorded_at,
        ),
    )


def _ensure_meta_schema(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        """
        SELECT type
        FROM sqlite_master
        WHERE name = 'recipe_learning_meta' COLLATE NOCASE
        ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END
        LIMIT 1
        """
    ).fetchone()
    if row is not None:
        object_type = str(row[0])
        if object_type == "table" and _meta_schema_is_current(connection):
            return
        if object_type in {"index", "trigger"}:
            raise sqlite3.OperationalError(
                "metadata schema name is owned by an unrelated object"
            )
        drop_statements = {
            "table": "DROP TABLE recipe_learning_meta",
            "view": "DROP VIEW recipe_learning_meta",
        }
        drop_statement = drop_statements.get(object_type)
        if drop_statement is None:
            raise sqlite3.OperationalError("unsupported metadata schema object")
        connection.execute(drop_statement)
    connection.execute(_META_TABLE_SQL)


def _meta_schema_is_current(connection: sqlite3.Connection) -> bool:
    if not _table_sql_matches(
        connection,
        "recipe_learning_meta",
        _META_TABLE_SQL,
    ):
        return False
    trigger = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'trigger' AND tbl_name = 'recipe_learning_meta'
        LIMIT 1
        """
    ).fetchone()
    if trigger is not None:
        return False
    return not any(
        len(row) > 3 and str(row[3]) == "c"
        for row in connection.execute(
            "PRAGMA index_list(recipe_learning_meta)"
        ).fetchall()
    )


def _promote_legacy_learning_schema(connection: sqlite3.Connection) -> None:
    """Rename only the v1-v6 private schema, never the registry's stats table."""

    version = _learning_schema_version(connection)
    if version is None and not _legacy_learning_schema_is_owned(connection):
        # Unowned objects using the former generic names belong to the registry
        # or another caller. The prefixed v7 schema can coexist with them.
        return
    if version is not None and version >= int(_SCHEMA_VERSION):
        return
    if not _legacy_learning_schema_is_owned(connection):
        if _legacy_learning_artifacts_present(connection):
            raise sqlite3.OperationalError(
                "incomplete legacy learning schema requires explicit recovery"
            )
        raise sqlite3.OperationalError(
            "legacy learning metadata has no complete owned schema"
        )
    for new_table, _ in _LEGACY_LEARNING_TABLES.values():
        row = connection.execute(
            """
            SELECT type
            FROM sqlite_master
            WHERE name = ? COLLATE NOCASE
            LIMIT 1
            """,
            (new_table,),
        ).fetchone()
        if row is not None:
            raise sqlite3.OperationalError(
                "legacy learning schema cannot be merged with prefixed tables"
            )
    for old_table, (new_table, _) in _LEGACY_LEARNING_TABLES.items():
        connection.execute(
            f'ALTER TABLE "{old_table}" RENAME TO "{new_table}"'
        )


def _legacy_learning_artifacts_present(connection: sqlite3.Connection) -> bool:
    for old_table in _LEGACY_LEARNING_TABLES:
        row = connection.execute(
            """
            SELECT type
            FROM sqlite_master
            WHERE name = ? COLLATE NOCASE
            LIMIT 1
            """,
            (old_table,),
        ).fetchone()
        if row is None:
            continue
        if (
            old_table == "recipe_stats"
            and str(row[0]) == "table"
            and _recipe_stats_is_registry_owned(connection)
        ):
            continue
        return True
    return False


def _recipe_stats_is_registry_owned(connection: sqlite3.Connection) -> bool:
    """Recognize canonical registry stats before considering legacy promotion."""

    if not _table_exists(connection, "recipe_stats"):
        return False
    if _REGISTRY_STATS_MARKER_COLUMNS & _table_columns(
        connection,
        "recipe_stats",
    ):
        return True
    return any(
        str(row[2]).casefold() == "recipe_records"
        for row in connection.execute(
            'PRAGMA foreign_key_list("recipe_stats")'
        ).fetchall()
    )


def _learning_schema_version(connection: sqlite3.Connection) -> int | None:
    """Return validated private metadata without repairing or downgrading it."""

    meta = connection.execute(
        """
        SELECT type
        FROM sqlite_master
        WHERE name = 'recipe_learning_meta' COLLATE NOCASE
        LIMIT 1
        """
    ).fetchone()
    if meta is None:
        return None
    if str(meta[0]) != "table" or not _meta_schema_is_current(connection):
        raise sqlite3.OperationalError("invalid learning schema metadata table")
    rows = connection.execute(
        "SELECT value FROM recipe_learning_meta WHERE key = 'schema_version'"
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise sqlite3.OperationalError("invalid learning schema version metadata")
    text = str(rows[0][0])
    try:
        version = int(text)
    except (TypeError, ValueError) as error:
        raise sqlite3.OperationalError(
            "invalid learning schema version metadata"
        ) from error
    if version < 1 or text != str(version):
        raise sqlite3.OperationalError("invalid learning schema version metadata")
    if version > int(_SCHEMA_VERSION):
        raise sqlite3.OperationalError(
            "learning schema is newer than this library"
        )
    return version


def _legacy_learning_schema_is_owned(connection: sqlite3.Connection) -> bool:
    legacy_version = _learning_schema_version(connection)
    if legacy_version is not None and not 1 <= legacy_version < int(_SCHEMA_VERSION):
        return False
    if _recipe_stats_is_registry_owned(connection):
        return False
    return all(
        _table_exists(connection, old_table)
        and required_columns <= _table_columns(connection, old_table)
        for old_table, (_, required_columns) in _LEGACY_LEARNING_TABLES.items()
    )


def _learning_tables_for_read(
    connection: sqlite3.Connection,
) -> tuple[str, str] | None:
    version = _learning_schema_version(connection)
    if (
        version == int(_SCHEMA_VERSION)
        and _learning_schema_is_current(connection)
    ):
        return (
            "recipe_learning_stats",
            "recipe_learning_run_results",
        )
    if _legacy_learning_schema_is_owned(connection):
        return "recipe_stats", "recipe_run_results"
    return None


def _ensure_learning_schema(connection: sqlite3.Connection) -> None:
    if any(
        _schema_object_exists(connection, name)
        for name in _REBUILD_TABLES.values()
    ):
        raise sqlite3.OperationalError(
            "preexisting learning rebuild artifacts require explicit recovery"
        )

    try:
        version = _learning_schema_version(connection)
    except sqlite3.OperationalError:
        # Metadata is repairable state, not an ownership signal. Rebuild it
        # before inspecting the isolated prefixed tables.
        _ensure_meta_schema(connection)
        version = None
    prefixed_artifacts_present = any(
        _schema_object_exists(connection, table) for table in _TABLE_SQL
    )
    prefixed_table_count = sum(
        _table_exists(connection, table) for table in _TABLE_SQL
    )
    if version is not None and version < int(_SCHEMA_VERSION):
        if (
            prefixed_artifacts_present
            or not _legacy_learning_schema_is_owned(connection)
        ):
            raise sqlite3.OperationalError(
                "incomplete or ambiguous legacy learning schema"
            )
    elif version is not None and prefixed_table_count != len(_TABLE_SQL):
        raise sqlite3.OperationalError(
            "incomplete or ambiguous current learning schema"
        )

    _promote_legacy_learning_schema(connection)
    _ensure_meta_schema(connection)
    version_row = connection.execute(
        "SELECT value FROM recipe_learning_meta WHERE key = 'schema_version'"
    ).fetchone()
    if (
        version_row is not None
        and str(version_row[0]) == _SCHEMA_VERSION
        and _learning_schema_is_current(connection)
    ):
        return

    # A future migration may need to repair immutable event columns. Remove the
    # guards inside this already-isolated migration transaction, then recreate
    # them only after the schema and legacy rows are consistent.
    _normalize_learning_table_objects(connection)
    _drop_learning_triggers(connection)
    _drop_learning_indexes(connection)
    connection.execute("PRAGMA defer_foreign_keys = ON")

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS recipe_learning_stats (
            recipe_id TEXT PRIMARY KEY,
            pass_count INTEGER NOT NULL DEFAULT 0,
            fail_count INTEGER NOT NULL DEFAULT 0,
            verified_pass_rate REAL NOT NULL DEFAULT 0.0,
            quarantined INTEGER NOT NULL DEFAULT 0,
            latest_event_id TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    _ensure_columns(
        connection,
        "recipe_learning_stats",
        {
            "recipe_id": "TEXT NOT NULL DEFAULT ''",
            "pass_count": "INTEGER NOT NULL DEFAULT 0",
            "fail_count": "INTEGER NOT NULL DEFAULT 0",
            "verified_pass_rate": "REAL NOT NULL DEFAULT 0.0",
            "quarantined": "INTEGER NOT NULL DEFAULT 0",
            "latest_event_id": "TEXT",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
        },
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS recipe_learning_run_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            recipe_id TEXT NOT NULL,
            success INTEGER NOT NULL,
            validation_errors TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
        """
    )
    _ensure_columns(
        connection,
        "recipe_learning_run_results",
        {
            "id": "INTEGER",
            "event_id": "TEXT",
            "recipe_id": "TEXT NOT NULL DEFAULT ''",
            "success": "INTEGER NOT NULL DEFAULT 0",
            "validation_errors": "TEXT NOT NULL DEFAULT '[]'",
            "recorded_at": "TEXT NOT NULL DEFAULT ''",
        },
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS recipe_learning_validation_errors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_result_id INTEGER NOT NULL,
            recipe_id TEXT NOT NULL,
            error TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            FOREIGN KEY (run_result_id) REFERENCES recipe_learning_run_results(id)
        )
        """
    )
    _ensure_columns(
        connection,
        "recipe_learning_validation_errors",
        {
            "id": "INTEGER",
            "run_result_id": "INTEGER NOT NULL DEFAULT 0",
            "recipe_id": "TEXT NOT NULL DEFAULT ''",
            "error": "TEXT NOT NULL DEFAULT ''",
            "recorded_at": "TEXT NOT NULL DEFAULT ''",
        },
    )
    _rebuild_learning_tables(connection)
    _create_learning_indexes(connection)
    _create_immutability_triggers(connection)
    connection.execute(
        """
        INSERT INTO recipe_learning_meta (key, value)
        VALUES ('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (_SCHEMA_VERSION,),
    )


def _learning_schema_is_current(connection: sqlite3.Connection) -> bool:
    for table, expected_sql in _TABLE_SQL.items():
        if not _table_sql_matches(connection, table, expected_sql):
            return False
        expected_unique_indexes = {
            name
            for name, (index_table, unique, _) in _INDEX_CONTRACTS.items()
            if index_table == table and unique
        }
        created_unique_indexes = {
            str(row[1])
            for row in connection.execute(
                f'PRAGMA index_list("{table}")'
            ).fetchall()
            if bool(row[2]) and len(row) > 3 and str(row[3]) == "c"
        }
        if created_unique_indexes != expected_unique_indexes:
            return False

    for name, (table, unique, columns) in _INDEX_CONTRACTS.items():
        if not _index_matches(
            connection,
            table=table,
            name=name,
            unique=unique,
            columns=columns,
        ):
            return False
    actual_triggers = {
        str(row[0])
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'trigger'
              AND tbl_name COLLATE NOCASE IN (
                  'recipe_learning_stats',
                  'recipe_learning_run_results',
                  'recipe_learning_validation_errors'
              )
            """
        ).fetchall()
    }
    if actual_triggers != set(_TRIGGER_SQL):
        return False
    return all(
        _trigger_matches(connection, name, sql)
        for name, sql in _TRIGGER_SQL.items()
    )


def _index_matches(
    connection: sqlite3.Connection,
    *,
    table: str,
    name: str,
    unique: bool,
    columns: tuple[str, ...],
) -> bool:
    indexes = connection.execute(f'PRAGMA index_list("{table}")').fetchall()
    matching = next((row for row in indexes if str(row[1]) == name), None)
    if (
        matching is None
        or bool(matching[2]) != unique
        or (len(matching) > 4 and bool(matching[4]))
    ):
        return False
    key_rows = [
        row
        for row in connection.execute(f'PRAGMA index_xinfo("{name}")').fetchall()
        if bool(row[5])
    ]
    if any(
        row[2] is None
        or bool(row[3])
        or str(row[4]).upper() != "BINARY"
        for row in key_rows
    ):
        return False
    actual_columns = tuple(str(row[2]) for row in key_rows)
    return actual_columns == columns


def _trigger_matches(
    connection: sqlite3.Connection,
    name: str,
    expected_sql: str,
) -> bool:
    row = connection.execute(
        """
        SELECT sql
        FROM sqlite_master
        WHERE type = 'trigger' AND name = ?
        """,
        (name,),
    ).fetchone()
    if row is None or row[0] is None:
        return False
    return _normalize_sql(str(row[0])) == _normalize_sql(expected_sql)


def _table_sql_matches(
    connection: sqlite3.Connection,
    table: str,
    expected_sql: str,
) -> bool:
    row = connection.execute(
        """
        SELECT sql
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (table,),
    ).fetchone()
    if row is None or row[0] is None:
        return False
    return _normalize_sql(str(row[0])) == _normalize_sql(expected_sql)


def _normalize_sql(sql: str) -> str:
    return "".join(sql.lower().replace('"', "").split()).rstrip(";")


def _create_immutability_triggers(connection: sqlite3.Connection) -> None:
    for sql in _TRIGGER_SQL.values():
        connection.execute(sql)


def _drop_learning_triggers(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'trigger'
          AND tbl_name COLLATE NOCASE IN (
              'recipe_learning_stats',
              'recipe_learning_run_results',
              'recipe_learning_validation_errors'
          )
        """
    ).fetchall()
    for (name,) in rows:
        quoted_name = str(name).replace('"', '""')
        connection.execute(f'DROP TRIGGER "{quoted_name}"')


def _normalize_learning_table_objects(connection: sqlite3.Connection) -> None:
    for table in _TABLE_SQL:
        row = connection.execute(
            """
            SELECT type, name
            FROM sqlite_master
            WHERE type IN ('table', 'view')
              AND name = ? COLLATE NOCASE
            LIMIT 1
            """,
            (table,),
        ).fetchone()
        if row is None or str(row[0]) == "table":
            continue
        object_name = str(row[1]).replace('"', '""')
        connection.execute(f'DROP VIEW "{object_name}"')


def _create_learning_indexes(connection: sqlite3.Connection) -> None:
    for sql in _INDEX_SQL:
        connection.execute(sql)


def _drop_learning_indexes(connection: sqlite3.Connection) -> None:
    for name, (expected_table, _, _) in _INDEX_CONTRACTS.items():
        row = connection.execute(
            """
            SELECT tbl_name
            FROM sqlite_master
            WHERE type = 'index' AND name = ? COLLATE NOCASE
            """,
            (name,),
        ).fetchone()
        if row is None:
            continue
        if str(row[0]).casefold() != expected_table.casefold():
            raise sqlite3.OperationalError(
                f'learning index "{name}" belongs to another table'
            )
        connection.execute(f'DROP INDEX "{name}"')


def _legacy_text(value: object, *, default: str = "") -> str:
    return default if value is None else str(value)


def _legacy_storage_key(value: object) -> tuple[str, str]:
    return type(value).__name__, repr(value)


def _legacy_integer(value: object) -> int | None:
    try:
        return int(value)
    except (OverflowError, TypeError, ValueError):
        return None


def _legacy_boolean(value: object) -> bool:
    integer = _legacy_integer(value)
    return integer is not None and integer != 0


def _rebuild_learning_tables(connection: sqlite3.Connection) -> None:
    """Replace permissive legacy DDL with the exact durable table contract."""

    stats_by_recipe: dict[str, tuple[int, int, bool, str, str | None]] = {}
    stats_rows = connection.execute(
        """
        SELECT recipe_id,
               pass_count,
               fail_count,
               quarantined,
               updated_at,
               latest_event_id
        FROM recipe_learning_stats
        ORDER BY CAST(recipe_id AS TEXT),
                 CAST(updated_at AS TEXT),
                 CAST(pass_count AS TEXT),
                 CAST(fail_count AS TEXT)
        """
    ).fetchall()
    for ordinal, row in enumerate(stats_rows, start=1):
        recipe_id = _legacy_text(row[0])
        if not recipe_id:
            recipe_id = f"legacy-recipe-{ordinal}-{uuid.uuid4().hex}"
        pass_count = _nonnegative_integer(row[1])
        fail_count = _nonnegative_integer(row[2])
        quarantined = _legacy_boolean(row[3])
        updated_at = _legacy_text(row[4])
        latest_event_id = _legacy_text(row[5]) or None
        existing = stats_by_recipe.get(recipe_id)
        if existing is not None:
            pass_count = min(
                _MAX_SQLITE_INTEGER,
                existing[0] + pass_count,
            )
            fail_count = min(
                _MAX_SQLITE_INTEGER,
                existing[1] + fail_count,
            )
            quarantined = existing[2] or quarantined
            updated_at = max(existing[3], updated_at)
            latest_event_id = latest_event_id or existing[4]
        stats_by_recipe[recipe_id] = (
            pass_count,
            fail_count,
            quarantined,
            updated_at,
            latest_event_id,
        )

    exact_parents: dict[tuple[tuple[str, str], str], int] = {}
    text_parents: dict[tuple[str, str], int] = {}
    integer_parents: dict[tuple[int, str], int] = {}
    latest_event_by_recipe: dict[str, str] = {}
    used_event_ids: set[str] = set()
    canonical_runs: list[tuple[int, str, str, int, str, str]] = []
    run_rows = connection.execute(
        """
        SELECT id,
               event_id,
               recipe_id,
               success,
               validation_errors,
               recorded_at
        FROM recipe_learning_run_results
        ORDER BY CAST(id AS INTEGER),
                 CAST(recorded_at AS TEXT),
                 CAST(event_id AS TEXT),
                 CAST(recipe_id AS TEXT)
        """
    ).fetchall()
    for ordinal, row in enumerate(run_rows, start=1):
        raw_id = row[0]
        event_id = _legacy_text(row[1])
        recipe_id = _legacy_text(row[2])
        if not event_id or event_id in used_event_ids:
            event_id = f"legacy-event-{ordinal}-{uuid.uuid4().hex}"
        used_event_ids.add(event_id)
        latest_event_by_recipe[recipe_id] = event_id
        canonical_runs.append(
            (
                ordinal,
                event_id,
                recipe_id,
                int(_legacy_boolean(row[3])),
                _legacy_text(row[4], default="[]"),
                _legacy_text(row[5]),
            )
        )
        exact_parents.setdefault(
            (_legacy_storage_key(raw_id), recipe_id),
            ordinal,
        )
        if raw_id is not None:
            text_parents.setdefault((_legacy_text(raw_id), recipe_id), ordinal)
        integer_id = _legacy_integer(raw_id)
        if integer_id is not None:
            integer_parents.setdefault((integer_id, recipe_id), ordinal)

    valid_recipe_events = {(run[2], run[1]) for run in canonical_runs}
    canonical_stats: list[tuple[str, int, int, float, int, str | None, str]] = []
    for recipe_id, values in stats_by_recipe.items():
        (
            pass_count,
            fail_count,
            was_quarantined,
            updated_at,
            preferred_latest_event_id,
        ) = values
        total = pass_count + fail_count
        pass_rate = pass_count / total if total else 0.0
        quarantined = was_quarantined or (
            fail_count > 10 and pass_rate < 0.20
        )
        latest_event_id = preferred_latest_event_id
        if (
            latest_event_id is None
            or (recipe_id, latest_event_id) not in valid_recipe_events
        ):
            latest_event_id = latest_event_by_recipe.get(recipe_id)
        canonical_stats.append(
            (
                recipe_id,
                pass_count,
                fail_count,
                pass_rate,
                int(quarantined),
                latest_event_id,
                updated_at,
            )
        )

    canonical_errors: list[tuple[int, int, str, str, str]] = []
    error_rows = connection.execute(
        """
        SELECT id, run_result_id, recipe_id, error, recorded_at
        FROM recipe_learning_validation_errors
        ORDER BY CAST(id AS INTEGER),
                 CAST(recorded_at AS TEXT),
                 CAST(error AS TEXT),
                 CAST(recipe_id AS TEXT)
        """
    ).fetchall()
    for row in error_rows:
        raw_parent_id = row[1]
        recipe_id = _legacy_text(row[2])
        parent_id = exact_parents.get(
            (_legacy_storage_key(raw_parent_id), recipe_id)
        )
        if parent_id is None and raw_parent_id is not None:
            parent_id = text_parents.get(
                (_legacy_text(raw_parent_id), recipe_id)
            )
        integer_parent_id = _legacy_integer(raw_parent_id)
        if parent_id is None and integer_parent_id is not None:
            parent_id = integer_parents.get((integer_parent_id, recipe_id))
        if parent_id is None:
            raise sqlite3.IntegrityError(
                "orphan learning validation error requires explicit recovery"
            )
        canonical_errors.append(
            (
                len(canonical_errors) + 1,
                parent_id,
                recipe_id,
                _legacy_text(row[3]),
                _legacy_text(row[4]),
            )
        )

    temporary_tables = _REBUILD_TABLES

    for table, sql in _TABLE_SQL.items():
        temporary_table = temporary_tables[table]
        temporary_sql = sql.replace(
            f"CREATE TABLE {table}",
            f'CREATE TABLE "{temporary_table}"',
            1,
        )
        if table == "recipe_learning_validation_errors":
            temporary_sql = temporary_sql.replace(
                "REFERENCES recipe_learning_run_results(id)",
                f'REFERENCES "{temporary_tables["recipe_learning_run_results"]}"(id)',
                1,
            )
        connection.execute(temporary_sql)

    connection.executemany(
        f"""
        INSERT INTO "{temporary_tables['recipe_learning_stats']}" (
            recipe_id,
            pass_count,
            fail_count,
            verified_pass_rate,
            quarantined,
            latest_event_id,
            updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        canonical_stats,
    )
    connection.executemany(
        f"""
        INSERT INTO "{temporary_tables['recipe_learning_run_results']}" (
            id,
            event_id,
            recipe_id,
            success,
            validation_errors,
            recorded_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        canonical_runs,
    )
    connection.executemany(
        f"""
        INSERT INTO "{temporary_tables['recipe_learning_validation_errors']}" (
            id,
            run_result_id,
            recipe_id,
            error,
            recorded_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        canonical_errors,
    )

    connection.execute("DROP TABLE recipe_learning_validation_errors")
    connection.execute("DROP TABLE recipe_learning_run_results")
    connection.execute("DROP TABLE recipe_learning_stats")
    for table in (
        "recipe_learning_stats",
        "recipe_learning_run_results",
        "recipe_learning_validation_errors",
    ):
        connection.execute(
            f'ALTER TABLE "{temporary_tables[table]}" RENAME TO "{table}"'
        )

    foreign_key_errors = connection.execute(
        'PRAGMA foreign_key_check("recipe_learning_validation_errors")'
    ).fetchall()
    if foreign_key_errors:
        raise sqlite3.IntegrityError("learning schema rebuild broke foreign keys")


def _ensure_columns(
    connection: sqlite3.Connection,
    table: str,
    required: dict[str, str],
) -> None:
    existing = _table_columns(connection, table)
    for column, declaration in required.items():
        if column.casefold() not in existing:
            connection.execute(
                f'ALTER TABLE "{table}" ADD COLUMN "{column}" {declaration}'
            )


def _nonnegative_integer(value: object) -> int:
    try:
        return min(_MAX_SQLITE_INTEGER, max(0, int(value)))
    except (OverflowError, TypeError, ValueError):
        return 0


def _next_integer_id(
    connection: sqlite3.Connection,
    table: str,
    *,
    span: int = 1,
) -> int:
    if span < 1 or span > _MAX_SQLITE_INTEGER:
        raise OverflowError("invalid SQLite integer ID span")

    row = connection.execute(
        f'SELECT MAX(CAST(id AS INTEGER)) FROM "{table}"'
    ).fetchone()
    try:
        maximum = max(0, int(row[0])) if row[0] is not None else 0
    except (OverflowError, TypeError, ValueError):
        maximum = _MAX_SQLITE_INTEGER
    if maximum <= _MAX_SQLITE_INTEGER - span:
        return maximum + 1

    next_available = 1
    rows = connection.execute(
        f'SELECT CAST(id AS INTEGER) FROM "{table}" ORDER BY 1'
    ).fetchall()
    for (raw_id,) in rows:
        try:
            existing_id = int(raw_id)
        except (OverflowError, TypeError, ValueError):
            continue
        if existing_id < next_available:
            continue
        if existing_id - next_available >= span:
            return next_available
        next_available = existing_id + 1
    if next_available <= _MAX_SQLITE_INTEGER - span + 1:
        return next_available
    raise OverflowError("learning table exhausted SQLite integer IDs")


def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        str(row[1]).casefold()
        for row in connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    }


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ? COLLATE NOCASE
        """,
        (table,),
    ).fetchone()
    return row is not None


def _schema_object_exists(connection: sqlite3.Connection, name: str) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE name = ? COLLATE NOCASE
        LIMIT 1
        """,
        (name,),
    ).fetchone()
    return row is not None


def _matching_recipe_key(
    connection: sqlite3.Connection,
    columns: set[str],
    recipe_id: str,
) -> str | None:
    candidates = [key for key in ("recipe_id", "id") if key in columns]
    for key in candidates:
        matching = connection.execute(
            f"""
            SELECT 1
            FROM "recipes"
            WHERE "{key}" COLLATE BINARY = ?
            LIMIT 1
            """,
            (recipe_id,),
        ).fetchone()
        if matching is not None:
            return key
    return candidates[0] if candidates else None


def _existing_mirrored_stats(
    connection: sqlite3.Connection,
    recipe_id: str,
) -> tuple[int, int, bool] | None:
    """Seed canonical stats without discarding counters from an older store."""

    if not _table_exists(connection, "recipes"):
        return None
    columns = _table_columns(connection, "recipes")
    key_column = _matching_recipe_key(connection, columns, recipe_id)
    if key_column is None:
        return None

    pass_expression = (
        "CAST(COALESCE(pass_count, 0) AS INTEGER)"
        if "pass_count" in columns
        else "0"
    )
    fail_expression = (
        "CAST(COALESCE(fail_count, 0) AS INTEGER)"
        if "fail_count" in columns
        else "0"
    )
    quarantine_expression = (
        "CAST(COALESCE(quarantined, 0) AS INTEGER)"
        if "quarantined" in columns
        else "0"
    )
    row = connection.execute(
        f"""
        SELECT {pass_expression}, {fail_expression}, {quarantine_expression}
        FROM "recipes"
        WHERE "{key_column}" COLLATE BINARY = ?
        """,
        (recipe_id,),
    ).fetchone()
    if row is None:
        return None
    return (
        _nonnegative_integer(row[0]),
        _nonnegative_integer(row[1]),
        _legacy_boolean(row[2]),
    )


def _utc_timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def record_run_result(
    recipe_id: str,
    verification_evidence: Mapping[str, Any],
    validation_errors: list[str] | None = None,
    *,
    event_id: str | None = None,
) -> bool:
    """Persist one outcome derived only from a recomputed proof-bound v2 report."""

    try:
        if not isinstance(recipe_id, str) or not recipe_id:
            return False
        if not isinstance(verification_evidence, Mapping):
            return False
        verdict = recompute_verification_report(
            verification_evidence,
            require_verified_correct=False,
        )
        success = verdict == "verified_correct"
        if validation_errors is None:
            errors: list[str] = []
        elif isinstance(validation_errors, list) and all(
            isinstance(error, str) for error in validation_errors
        ):
            errors = list(validation_errors)
        else:
            return False
        if event_id is not None and (not isinstance(event_id, str) or not event_id):
            return False

        request = _WriteRequest(
            event_id=event_id or uuid.uuid4().hex,
            recipe_id=recipe_id,
            success=success,
            validation_errors=errors,
            db_path=_database_path(),
        )
        _ensure_writer()
        _WRITE_QUEUE.put(request)
        if not request.started.wait(_QUEUE_START_TIMEOUT_SECONDS):
            with request.resolution_lock:
                if request.resolved:
                    return request.committed
                request.cancelled.set()
                return False
        request.acknowledged.wait()
        return request.committed
    except Exception:  # noqa: BLE001 - public telemetry writes are fail-soft
        return False


def drain_learning_writes() -> bool:
    """Wait, with a bound, until every previously queued write is processed."""

    try:
        _ensure_writer()
        request = _DrainRequest()
        _WRITE_QUEUE.put(request)
        return request.acknowledged.wait(_ACKNOWLEDGEMENT_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - public queue drains are fail-soft
        return False


def get_recipe_stats(recipe_id: str) -> dict[str, Any] | None:
    """Return verified counters and the latest run's exact validation errors."""

    try:
        if not isinstance(recipe_id, str) or not recipe_id:
            return None
        path = _database_path()
        if not path.is_file():
            return None
        with _connection_pool(path) as pool, pool.transaction() as connection:
            learning_tables = _learning_tables_for_read(connection)
            if learning_tables is None:
                return None
            stats_table, results_table = learning_tables
            row = connection.execute(
                f"""
                SELECT stats.recipe_id,
                       stats.pass_count,
                       stats.fail_count,
                       stats.verified_pass_rate,
                       stats.quarantined,
                       (
                           SELECT results.validation_errors
                           FROM "{results_table}" AS results
                           WHERE results.event_id COLLATE BINARY =
                                 stats.latest_event_id COLLATE BINARY
                             AND results.recipe_id COLLATE BINARY =
                                 stats.recipe_id COLLATE BINARY
                           LIMIT 1
                       ) AS latest_validation_errors
                FROM "{stats_table}" AS stats
                WHERE stats.recipe_id = ?
                """,
                (recipe_id,),
            ).fetchone()
        if row is None:
            return None

        validation_errors: list[str] = []
        if row["latest_validation_errors"] is not None:
            try:
                decoded = json.loads(str(row["latest_validation_errors"]))
            except (TypeError, ValueError):
                decoded = []
            if isinstance(decoded, list) and all(
                isinstance(error, str) for error in decoded
            ):
                validation_errors = decoded

        return {
            "recipe_id": str(row["recipe_id"]),
            "pass_count": int(row["pass_count"]),
            "fail_count": int(row["fail_count"]),
            "verified_pass_rate": float(row["verified_pass_rate"]),
            "quarantined": bool(row["quarantined"]),
            "validation_errors": validation_errors,
        }
    except Exception:  # noqa: BLE001 - public telemetry reads are fail-soft
        return None


def get_retrievable_recipe_ids() -> list[str]:
    """Return store recipes that are not quarantined by either stats source."""

    try:
        path = _database_path()
        if not path.is_file():
            return []
        with _connection_pool(path) as pool, pool.transaction() as connection:
            learning_tables = _learning_tables_for_read(connection)
            stats_table = (
                learning_tables[0] if learning_tables is not None else None
            )
            if _table_exists(connection, "recipes"):
                columns = _table_columns(connection, "recipes")
                key_columns = [
                    key for key in ("recipe_id", "id") if key in columns
                ]
                if key_columns:
                    selected_columns = ", ".join(
                        f'CAST(r."{key}" AS TEXT)' for key in key_columns
                    )
                    mirror_quarantine = (
                        "CAST(COALESCE(r.quarantined, 0) AS INTEGER)"
                        if "quarantined" in columns
                        else "0"
                    )
                    rows = connection.execute(
                        f"""
                        SELECT {selected_columns}, {mirror_quarantine}
                        FROM "recipes" AS r
                        """
                    ).fetchall()
                    learning_quarantine: dict[str, bool] = {}
                    if stats_table is not None:
                        learning_quarantine = {
                            str(row[0]): bool(row[1])
                            for row in connection.execute(
                                f"""
                                SELECT recipe_id, quarantined
                                FROM "{stats_table}"
                                """
                            ).fetchall()
                        }

                    retrievable: set[str] = set()
                    for row in rows:
                        candidates = [
                            str(value)
                            for value in row[: len(key_columns)]
                            if value is not None and str(value)
                        ]
                        if not candidates or bool(row[len(key_columns)]):
                            continue
                        recipe_id = next(
                            (
                                candidate
                                for candidate in candidates
                                if candidate in learning_quarantine
                            ),
                            candidates[0],
                        )
                        if not learning_quarantine.get(recipe_id, False):
                            retrievable.add(recipe_id)
                    return sorted(retrievable)

            if stats_table is None:
                return []
            rows = connection.execute(
                f"""
                SELECT recipe_id
                FROM "{stats_table}"
                WHERE quarantined = 0
                ORDER BY recipe_id
                """
            ).fetchall()
            return [str(row[0]) for row in rows]
    except Exception:  # noqa: BLE001 - public telemetry reads are fail-soft
        return []


__all__ = [
    "drain_learning_writes",
    "get_recipe_stats",
    "get_retrievable_recipe_ids",
    "record_run_result",
]
