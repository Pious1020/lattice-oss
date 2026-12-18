"""Bounded thread-safe SQLite connections with WAL and protected transactions."""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Iterator, Literal

from .errors import (
    DatabaseBusyError,
    DatabaseClosedError,
    DatabaseCorruptionError,
    DatabaseIntegrityError,
    RecipeDatabaseError,
    TransactionNestingError,
)


TransactionMode = Literal["read", "write"]
CheckpointMode = Literal["PASSIVE", "FULL", "RESTART", "TRUNCATE"]
JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024
_BROKEN_CONNECTION_CODES = frozenset({sqlite3.SQLITE_IOERR})


@dataclass(frozen=True)
class PoolStats:
    created: int
    idle: int
    checked_out: int
    max_connections: int
    closed: bool


@dataclass(frozen=True)
class WalCheckpointResult:
    busy: int
    log_frames: int
    checkpointed_frames: int


def _primary_sqlite_code(error: sqlite3.Error) -> int | None:
    code = getattr(error, "sqlite_errorcode", None)
    return code & 0xFF if isinstance(code, int) else None


def _translated_sqlite_error(error: sqlite3.Error) -> RecipeDatabaseError:
    primary_code = _primary_sqlite_code(error)
    message = str(error).casefold()
    if primary_code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} or any(
        marker in message
        for marker in (
            "database is locked",
            "database table is locked",
            "database schema is locked",
            "database is busy",
        )
    ):
        return DatabaseBusyError("SQLite lock acquisition exceeded the configured timeout")
    if primary_code in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB} or any(
        marker in message
        for marker in (
            "database disk image is malformed",
            "file is not a database",
            "database corruption",
            "malformed database schema",
        )
    ):
        return DatabaseCorruptionError("SQLite reported a corrupt or invalid database")
    if isinstance(error, sqlite3.IntegrityError) or primary_code == sqlite3.SQLITE_CONSTRAINT:
        return DatabaseIntegrityError(f"SQLite integrity constraint failed: {error}")
    return RecipeDatabaseError(f"SQLite operation failed: {error}")


class SQLiteConnectionPool:
    """Lease a bounded set of connections; a connection is never shared concurrently."""

    def __init__(
        self,
        database: str | Path,
        *,
        max_connections: int = 8,
        busy_timeout_ms: int = 5_000,
        acquire_timeout_s: float = 10.0,
    ) -> None:
        if (
            isinstance(max_connections, bool)
            or not isinstance(max_connections, int)
            or not 1 <= max_connections <= 64
        ):
            raise ValueError("max_connections must be an integer from 1 through 64")
        if (
            isinstance(busy_timeout_ms, bool)
            or not isinstance(busy_timeout_ms, int)
            or not 1 <= busy_timeout_ms <= 600_000
        ):
            raise ValueError("busy_timeout_ms must be an integer from 1 through 600000")
        if (
            isinstance(acquire_timeout_s, bool)
            or not isinstance(acquire_timeout_s, (int, float))
            or not math.isfinite(float(acquire_timeout_s))
            or not 0 < float(acquire_timeout_s) <= 600.0
        ):
            raise ValueError("acquire_timeout_s must be a positive number at most 600")

        self._database = str(database)
        self._uri = self._database.startswith("file:")
        self._memory = self._database == ":memory:"
        if self._memory and max_connections != 1:
            raise ValueError(":memory: databases require max_connections=1")
        if not self._uri and not self._memory:
            path = Path(self._database)
            try:
                if path.is_symlink():
                    raise RecipeDatabaseError(
                        "database path must not be a symbolic link"
                    )
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise RecipeDatabaseError(
                    f"unable to prepare SQLite database path: {error}"
                ) from error

        self._max_connections = max_connections
        self._busy_timeout_ms = busy_timeout_ms
        self._acquire_timeout_s = float(acquire_timeout_s)
        self._commit_gate = threading.RLock()
        self._condition = threading.Condition(threading.RLock())
        self._idle: list[sqlite3.Connection] = []
        self._created = 0
        self._checked_out = 0
        self._closing_connections = 0
        self._closed = False
        self._fatal_error: DatabaseCorruptionError | None = None
        self._local = threading.local()

        # Open one connection immediately so invalid/corrupt input fails before the
        # pool is handed to consumers. Additional connections remain lazy.
        connection = self._open_connection(initialize_wal=True)
        self._idle.append(connection)
        self._created = 1

    @property
    def path(self) -> str:
        return self._database

    @property
    def closed(self) -> bool:
        with self._condition:
            return self._closed

    @property
    def stats(self) -> PoolStats:
        with self._condition:
            return PoolStats(
                created=self._created,
                idle=len(self._idle),
                checked_out=self._checked_out,
                max_connections=self._max_connections,
                closed=self._closed,
            )

    @property
    def journal_mode(self) -> str:
        with self.connection() as connection:
            return str(connection.execute("PRAGMA journal_mode").fetchone()[0]).casefold()

    def _poison(self, error: DatabaseCorruptionError) -> None:
        """Make corruption pool-fatal and physically close every idle handle."""

        with self._commit_gate:
            with self._condition:
                if self._fatal_error is None:
                    self._fatal_error = error
                idle = self._idle
                self._idle = []
                self._closing_connections += len(idle)
                self._condition.notify_all()
        for connection in idle:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        with self._condition:
            self._created -= len(idle)
            self._closing_connections -= len(idle)
            self._condition.notify_all()

    def _mark_sqlite_failure(
        self,
        error: sqlite3.Error,
        *,
        force_broken: bool = False,
    ) -> RecipeDatabaseError:
        translated = _translated_sqlite_error(error)
        message = str(error).casefold()
        connection_is_broken = (
            force_broken
            or isinstance(translated, DatabaseCorruptionError)
            or _primary_sqlite_code(error) in _BROKEN_CONNECTION_CODES
            or "disk i/o error" in message
            or "cannot operate on a closed database" in message
        )
        if (
            connection_is_broken
            and getattr(self._local, "connection", None) is not None
        ):
            self._local.broken = True
        if isinstance(translated, DatabaseCorruptionError):
            self._poison(translated)
        return translated

    def _open_connection(self, *, initialize_wal: bool = False) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                self._database,
                timeout=self._busy_timeout_ms / 1_000,
                isolation_level=None,
                check_same_thread=False,
                uri=self._uri,
            )
            connection.row_factory = sqlite3.Row
            connection.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
            connection.execute("PRAGMA foreign_keys=ON")
            if initialize_wal:
                quick_check = connection.execute("PRAGMA quick_check(1)").fetchone()
                if quick_check is None or str(quick_check[0]).casefold() != "ok":
                    raise DatabaseCorruptionError(
                        "SQLite quick_check failed while opening database"
                    )
            journal_pragma = "PRAGMA journal_mode=WAL" if initialize_wal else "PRAGMA journal_mode"
            journal_mode = str(connection.execute(journal_pragma).fetchone()[0]).casefold()
            if journal_mode != "wal" and not (self._memory and journal_mode == "memory"):
                raise RecipeDatabaseError(
                    f"SQLite refused WAL mode for database (reported {journal_mode!r})"
                )
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA wal_autocheckpoint=1000")
            connection.execute(f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT_BYTES}")
            return connection
        except sqlite3.Error as error:
            if connection is not None:
                try:
                    connection.close()
                except Exception as close_error:
                    error.add_note(
                        f"SQLite connection cleanup also failed: {close_error}"
                    )
            raise _translated_sqlite_error(error) from error
        except Exception as error:
            if connection is not None:
                try:
                    connection.close()
                except Exception as close_error:
                    error.add_note(
                        f"SQLite connection cleanup also failed: {close_error}"
                    )
            raise

    def _commit_transaction(
        self,
        connection: sqlite3.Connection,
        *,
        write: bool,
    ) -> None:
        """Fence durable commits against corruption without blocking pool leases."""

        if write:
            with self._commit_gate:
                self._finish_transaction(connection)
            return
        self._finish_transaction(connection)

    def _finish_transaction(self, connection: sqlite3.Connection) -> None:
        """Commit a safe lease or roll back one already marked unusable."""

        with self._condition:
            fatal_error = self._fatal_error
            connection_broken = bool(getattr(self._local, "broken", False))
        if fatal_error is None and not connection_broken:
            connection.commit()
            return

        if fatal_error is not None:
            fence_error: RecipeDatabaseError = DatabaseCorruptionError(
                str(fatal_error)
            )
        else:
            fence_error = RecipeDatabaseError(
                "SQLite connection became unsafe before transaction commit"
            )
        try:
            connection.rollback()
        except sqlite3.Error as rollback_error:
            cleanup_error = self._mark_sqlite_failure(
                rollback_error,
                force_broken=True,
            )
            if isinstance(cleanup_error, DatabaseCorruptionError):
                raise cleanup_error from fence_error
            fence_error.add_note(f"SQLite rollback also failed: {cleanup_error}")
        raise fence_error

    def _checkout(self) -> sqlite3.Connection:
        deadline = time.monotonic() + self._acquire_timeout_s
        create_connection = False
        with self._condition:
            while True:
                if self._fatal_error is not None:
                    raise DatabaseCorruptionError(str(self._fatal_error))
                if self._closed:
                    raise DatabaseClosedError("SQLite connection pool is closed")
                if self._idle:
                    self._checked_out += 1
                    return self._idle.pop()
                if self._created < self._max_connections:
                    self._created += 1
                    self._checked_out += 1
                    create_connection = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DatabaseBusyError(
                        "no SQLite connection became available before the pool timeout"
                    )
                self._condition.wait(remaining)

        assert create_connection
        try:
            connection = self._open_connection()
        except Exception as error:
            with self._condition:
                self._created -= 1
                self._checked_out -= 1
                self._condition.notify_all()
            if isinstance(error, DatabaseCorruptionError):
                self._poison(error)
            raise
        with self._condition:
            unavailable = self._closed or self._fatal_error is not None
        if unavailable:
            self._checkin(connection, broken=True)
            with self._condition:
                if self._fatal_error is not None:
                    raise DatabaseCorruptionError(str(self._fatal_error))
            raise DatabaseClosedError("SQLite connection pool closed during checkout")
        return connection

    def _checkin(self, connection: sqlite3.Connection, *, broken: bool) -> None:
        with self._condition:
            close_connection = self._closed or broken or self._fatal_error is not None
            if not close_connection:
                self._checked_out -= 1
                self._idle.append(connection)
                self._condition.notify_all()
                return
        close_error: RecipeDatabaseError | None = None
        try:
            connection.close()
        except sqlite3.Error as error:
            close_error = _translated_sqlite_error(error)
        finally:
            with self._condition:
                self._checked_out -= 1
                self._created -= 1
                self._condition.notify_all()
        if isinstance(close_error, DatabaseCorruptionError):
            self._poison(close_error)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Lease one connection, reusing the active thread's lease when nested."""

        active = getattr(self._local, "connection", None)
        if active is not None:
            self._local.lease_depth += 1
            try:
                yield active
            except sqlite3.Error as error:
                raise self._mark_sqlite_failure(error) from error
            except DatabaseCorruptionError as error:
                self._local.broken = True
                self._poison(error)
                raise
            finally:
                self._local.lease_depth -= 1
            return

        leased = self._checkout()
        self._local.connection = leased
        self._local.lease_depth = 1
        self._local.transaction_modes = []
        self._local.savepoint_counter = 0
        self._local.broken = False
        escaped_error: BaseException | None = None
        cleanup_error: RecipeDatabaseError | None = None
        try:
            yield leased
        except sqlite3.Error as error:
            escaped_error = self._mark_sqlite_failure(error)
            raise escaped_error from error
        except DatabaseCorruptionError as error:
            escaped_error = error
            self._local.broken = True
            self._poison(error)
            raise
        except BaseException as error:
            escaped_error = error
            raise
        finally:
            broken = bool(getattr(self._local, "broken", False))
            try:
                if leased.in_transaction:
                    leased.rollback()
            except sqlite3.Error as rollback_error:
                broken = True
                cleanup_error = self._mark_sqlite_failure(
                    rollback_error,
                    force_broken=True,
                )
            finally:
                for attribute in (
                    "connection",
                    "lease_depth",
                    "transaction_modes",
                    "savepoint_counter",
                    "broken",
                ):
                    try:
                        delattr(self._local, attribute)
                    except AttributeError:
                        pass
                self._checkin(leased, broken=broken)
            if cleanup_error is not None:
                if escaped_error is None:
                    raise cleanup_error
                if isinstance(cleanup_error, DatabaseCorruptionError):
                    raise cleanup_error from escaped_error
                escaped_error.add_note(f"SQLite cleanup also failed: {cleanup_error}")

    @contextmanager
    def transaction(
        self,
        *,
        write: bool = False,
        mode: TransactionMode | None = None,
    ) -> Iterator[sqlite3.Connection]:
        """Open a protected transaction, using savepoints for safe nesting."""

        if mode not in {None, "read", "write"}:
            raise ValueError("mode must be 'read' or 'write'")
        if mode is not None:
            requested_write = mode == "write"
            if write and not requested_write:
                raise ValueError("write=True conflicts with mode='read'")
            write = requested_write
        requested_mode: TransactionMode = "write" if write else "read"

        with self.connection() as connection:
            modes: list[TransactionMode] = self._local.transaction_modes
            if modes:
                if requested_mode == "write" and modes[0] == "read":
                    raise TransactionNestingError(
                        "cannot escalate a read transaction to a nested write"
                    )
                self._local.savepoint_counter += 1
                savepoint = (
                    f"recipe_sp_{threading.get_ident()}_{self._local.savepoint_counter}"
                )
                connection.execute(f"SAVEPOINT {savepoint}")
                modes.append(requested_mode)
                try:
                    yield connection
                except BaseException as original_error:
                    try:
                        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                    except sqlite3.Error as rollback_error:
                        cleanup_error = self._mark_sqlite_failure(
                            rollback_error,
                            force_broken=True,
                        )
                        if isinstance(cleanup_error, DatabaseCorruptionError):
                            raise cleanup_error from original_error
                        original_error.add_note(
                            f"SQLite savepoint cleanup also failed: {cleanup_error}"
                        )
                    raise
                else:
                    try:
                        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
                    except sqlite3.Error as release_error:
                        raise self._mark_sqlite_failure(
                            release_error,
                            force_broken=True,
                        ) from release_error
                finally:
                    modes.pop()
                return

            read_only = not write
            if read_only:
                connection.execute("PRAGMA query_only=ON")
            try:
                connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            except BaseException as original_error:
                if read_only:
                    try:
                        connection.execute("PRAGMA query_only=OFF")
                    except sqlite3.Error as restore_error:
                        cleanup_error = self._mark_sqlite_failure(
                            restore_error,
                            force_broken=True,
                        )
                        if isinstance(cleanup_error, DatabaseCorruptionError):
                            raise cleanup_error from original_error
                        original_error.add_note(
                            f"SQLite query-only cleanup also failed: {cleanup_error}"
                        )
                raise
            modes.append(requested_mode)
            escaped_error: BaseException | None = None
            try:
                yield connection
            except BaseException as original_error:
                escaped_error = original_error
                try:
                    connection.rollback()
                except sqlite3.Error as rollback_error:
                    cleanup_error = self._mark_sqlite_failure(
                        rollback_error,
                        force_broken=True,
                    )
                    if isinstance(cleanup_error, DatabaseCorruptionError):
                        raise cleanup_error from original_error
                    original_error.add_note(
                        f"SQLite rollback also failed: {cleanup_error}"
                    )
                raise
            else:
                try:
                    self._commit_transaction(connection, write=write)
                except BaseException as commit_error:
                    escaped_error = commit_error
                    raise
            finally:
                modes.pop()
                if read_only:
                    try:
                        connection.execute("PRAGMA query_only=OFF")
                    except sqlite3.Error as restore_error:
                        cleanup_error = self._mark_sqlite_failure(
                            restore_error,
                            force_broken=True,
                        )
                        if escaped_error is None:
                            raise cleanup_error from restore_error
                        if isinstance(cleanup_error, DatabaseCorruptionError):
                            raise cleanup_error from escaped_error
                        escaped_error.add_note(
                            f"SQLite query-only cleanup also failed: {cleanup_error}"
                        )

    def checkpoint(self, mode: CheckpointMode = "PASSIVE") -> WalCheckpointResult:
        """Checkpoint WAL frames through an exclusively leased autocommit connection."""

        normalized = str(mode).upper()
        if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
            raise ValueError("checkpoint mode must be PASSIVE, FULL, RESTART, or TRUNCATE")
        with self.connection() as connection:
            if connection.in_transaction:
                raise TransactionNestingError("WAL checkpoint cannot run inside a transaction")
            row = connection.execute(f"PRAGMA wal_checkpoint({normalized})").fetchone()
            if row is None or len(row) != 3:
                raise RecipeDatabaseError("SQLite returned an invalid WAL checkpoint result")
            result = WalCheckpointResult(
                busy=int(row[0]),
                log_frames=int(row[1]),
                checkpointed_frames=int(row[2]),
            )
            if result.busy:
                raise DatabaseBusyError(
                    f"SQLite WAL checkpoint {normalized} remained busy "
                    f"(busy={result.busy}, log_frames={result.log_frames}, "
                    f"checkpointed_frames={result.checkpointed_frames})"
                )
            return result

    def close(self, *, wait: bool = True, timeout_s: float | None = None) -> None:
        """Reject new leases and close all connections, optionally awaiting borrowers."""

        if wait and getattr(self._local, "connection", None) is not None:
            raise RecipeDatabaseError("cannot wait for pool shutdown from an active lease")
        if timeout_s is not None:
            if (
                isinstance(timeout_s, bool)
                or not isinstance(timeout_s, (int, float))
                or not math.isfinite(float(timeout_s))
                or not 0 <= float(timeout_s) <= 600.0
            ):
                raise ValueError("timeout_s must be a finite number from 0 through 600")
        deadline = None if timeout_s is None else time.monotonic() + float(timeout_s)
        idle: list[sqlite3.Connection]
        with self._condition:
            self._closed = True
            idle = self._idle
            self._idle = []
            self._closing_connections += len(idle)
            self._condition.notify_all()
        for connection in idle:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        with self._condition:
            self._created -= len(idle)
            self._closing_connections -= len(idle)
            self._condition.notify_all()

        if not wait:
            return
        with self._condition:
            while self._checked_out or self._closing_connections:
                if deadline is None:
                    self._condition.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DatabaseBusyError(
                        "active SQLite leases did not return before shutdown timeout"
                    )
                self._condition.wait(remaining)

    def __enter__(self) -> SQLiteConnectionPool:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
