"""Thread-safe SQLite schema, migrations, and recipe query services."""

from .connection import PoolStats, SQLiteConnectionPool, WalCheckpointResult
from .errors import (
    ConcurrentWriteError,
    DatabaseBusyError,
    DatabaseClosedError,
    DatabaseCorruptionError,
    DatabaseIntegrityError,
    MigrationChecksumError,
    MigrationError,
    RecipeDatabaseError,
    SchemaVersionError,
    TransactionNestingError,
)
from .migrations import (
    MIGRATIONS,
    Migration,
    MigrationResult,
    MigrationStatus,
    latest_schema_version,
    migrate_database,
    migration_status,
    validate_database,
)
from .paths import DEFAULT_DATABASE_PATH
from .repository import (
    RecipeDatabaseEvent,
    RecipeStatistics,
    SQLiteRecipeRepository,
    SQLiteRecipeStore,
)

__all__ = [
    "ConcurrentWriteError",
    "DatabaseBusyError",
    "DatabaseClosedError",
    "DatabaseCorruptionError",
    "DatabaseIntegrityError",
    "DEFAULT_DATABASE_PATH",
    "MIGRATIONS",
    "Migration",
    "MigrationChecksumError",
    "MigrationError",
    "MigrationResult",
    "MigrationStatus",
    "PoolStats",
    "RecipeDatabaseError",
    "RecipeDatabaseEvent",
    "RecipeStatistics",
    "SQLiteConnectionPool",
    "SQLiteRecipeRepository",
    "SQLiteRecipeStore",
    "SchemaVersionError",
    "TransactionNestingError",
    "WalCheckpointResult",
    "latest_schema_version",
    "migrate_database",
    "migration_status",
    "validate_database",
]
