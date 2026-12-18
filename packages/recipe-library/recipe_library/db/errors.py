"""Stable failures exposed by the SQLite recipe registry."""

from __future__ import annotations


class RecipeDatabaseError(RuntimeError):
    """Base class for database failures safe to surface to callers."""


class DatabaseClosedError(RecipeDatabaseError):
    """The connection pool has already been closed."""


class DatabaseBusyError(RecipeDatabaseError):
    """SQLite could not obtain a lock before the configured timeout."""


class DatabaseCorruptionError(RecipeDatabaseError):
    """SQLite or the canonical record integrity checks found corruption."""


class DatabaseIntegrityError(RecipeDatabaseError):
    """Persisted relational data disagrees with the canonical recipe record."""


class TransactionNestingError(RecipeDatabaseError):
    """A nested transaction requested an unsafe lock-mode escalation."""


class MigrationError(RecipeDatabaseError):
    """The migration registry could not be applied safely."""


class SchemaVersionError(MigrationError):
    """The database schema version is unknown or unsupported."""


class MigrationChecksumError(MigrationError):
    """An applied migration no longer matches its registered checksum."""


class ConcurrentWriteError(RecipeDatabaseError):
    """Optimistic locking detected another committed recipe update."""
