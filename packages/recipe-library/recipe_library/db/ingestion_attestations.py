"""Independent checksummed migrations for ingestion validator attestations.

This registry is deliberately separate from the canonical recipe registry's
migration history. Existing ingestion databases receive an empty
attestation table, so no legacy row is silently treated as currently validated.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass

from .connection import SQLiteConnectionPool
from .errors import MigrationError


_ASCII_LOWER_TRANSLATION = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS ingestion_attestation_migrations (
    version INTEGER PRIMARY KEY CHECK (version > 0),
    name TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 128),
    checksum TEXT NOT NULL CHECK (
        length(checksum) = 64 AND checksum NOT GLOB '*[^0-9a-f]*'
    ),
    applied_at_utc TEXT NOT NULL CHECK (length(applied_at_utc) = 20)
) STRICT
"""


@dataclass(frozen=True, slots=True)
class IngestionAttestationMigration:
    version: int
    name: str
    statements: tuple[str, ...]

    @property
    def checksum(self) -> str:
        payload = "\n\n".join(
            statement.strip() for statement in self.statements
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()


INGESTION_ATTESTATION_MIGRATIONS = (
    IngestionAttestationMigration(
        version=1,
        name="durable_validator_attestations",
        statements=(
            """
            CREATE TABLE recipe_ingestion_attestations (
                recipe_id TEXT PRIMARY KEY CHECK (
                    length(recipe_id) = 64
                    AND recipe_id NOT GLOB '*[^0-9a-f]*'
                ),
                attestation_id TEXT NOT NULL CHECK (
                    length(attestation_id) BETWEEN 1 AND 256
                    AND instr(attestation_id, char(0)) = 0
                ),
                attested_at_utc TEXT NOT NULL CHECK (length(attested_at_utc) = 20),
                FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
            ) STRICT
            """,
        ),
    ),
    IngestionAttestationMigration(
        version=2,
        name="monotonic_attestation_contract_versions",
        statements=(
            """
            ALTER TABLE recipe_ingestion_attestations
            RENAME TO recipe_ingestion_attestations_v1
            """,
            """
            CREATE TABLE recipe_ingestion_attestations (
                recipe_id TEXT PRIMARY KEY CHECK (
                    length(recipe_id) = 64
                    AND recipe_id NOT GLOB '*[^0-9a-f]*'
                ),
                attestation_id TEXT NOT NULL CHECK (
                    length(attestation_id) BETWEEN 1 AND 256
                    AND instr(attestation_id, char(0)) = 0
                ),
                contract_version INTEGER NOT NULL CHECK (contract_version >= 0),
                attested_at_utc TEXT NOT NULL CHECK (length(attested_at_utc) = 20),
                FOREIGN KEY (recipe_id) REFERENCES recipes(id) ON DELETE CASCADE
            ) STRICT
            """,
            """
            INSERT INTO recipe_ingestion_attestations (
                recipe_id, attestation_id, contract_version, attested_at_utc
            )
            SELECT recipe_id, attestation_id, 0, attested_at_utc
            FROM recipe_ingestion_attestations_v1
            """,
            "DROP TABLE recipe_ingestion_attestations_v1",
        ),
    ),
)


def latest_ingestion_attestation_schema_version() -> int:
    return INGESTION_ATTESTATION_MIGRATIONS[-1].version


def _normalize_sql(statement: object) -> str:
    """Normalize insignificant SQL syntax without changing quoted contents."""

    sql = str(statement).strip()
    normalized: list[str] = []
    index = 0
    pending_space = False
    while index < len(sql):
        character = sql[index]
        if character.isspace():
            pending_space = True
            index += 1
            continue
        if pending_space and normalized:
            normalized.append(" ")
        pending_space = False
        if character not in "'\"`[":
            start = index
            while index < len(sql):
                candidate = sql[index]
                if candidate.isspace() or candidate in "'\"`[":
                    break
                index += 1
            normalized.append(sql[start:index].translate(_ASCII_LOWER_TRANSLATION))
            continue

        closing = "]" if character == "[" else character
        start = index
        index += 1
        while index < len(sql):
            if sql[index] != closing:
                index += 1
                continue
            if closing != "]" and index + 1 < len(sql) and sql[index + 1] == closing:
                index += 2
                continue
            index += 1
            break
        normalized.append(sql[start:index])

    result = "".join(normalized)
    prefix = "create table if not exists "
    if result.startswith(prefix):
        result = "create table " + result[len(prefix) :]
    return result


def _validate_registry() -> None:
    versions = tuple(
        migration.version for migration in INGESTION_ATTESTATION_MIGRATIONS
    )
    if versions != tuple(range(1, len(versions) + 1)):
        raise RuntimeError(
            "ingestion attestation migrations must be contiguous and start at one"
        )
    if len({migration.name for migration in INGESTION_ATTESTATION_MIGRATIONS}) != len(
        INGESTION_ATTESTATION_MIGRATIONS
    ):
        raise RuntimeError("ingestion attestation migration names must be unique")


def _validate_ledger(connection: sqlite3.Connection) -> int:
    rows = connection.execute(
        """
        SELECT version, name, checksum
        FROM ingestion_attestation_migrations
        ORDER BY version
        """
    ).fetchall()
    versions = tuple(int(row["version"]) for row in rows)
    current = versions[-1] if versions else 0
    if versions != tuple(range(1, current + 1)):
        raise MigrationError("ingestion attestation migration versions contain a gap")
    registry = {
        migration.version: migration
        for migration in INGESTION_ATTESTATION_MIGRATIONS
    }
    for row in rows:
        version = int(row["version"])
        migration = registry.get(version)
        if migration is None:
            raise MigrationError(
                "database contains an unknown ingestion attestation migration"
            )
        if row["name"] != migration.name or row["checksum"] != migration.checksum:
            raise MigrationError(
                f"ingestion attestation migration {version} disagrees with its registry"
            )
    return current


def _validate_schema(connection: sqlite3.Connection, version: int) -> None:
    expected_sql = {
        "ingestion_attestation_migrations": _normalize_sql(_LEDGER_SQL),
    }
    expected_columns = {
        "ingestion_attestation_migrations": (
            "version",
            "name",
            "checksum",
            "applied_at_utc",
        ),
    }
    if version == 1:
        expected_sql["recipe_ingestion_attestations"] = _normalize_sql(
            INGESTION_ATTESTATION_MIGRATIONS[0].statements[0]
        )
        expected_columns["recipe_ingestion_attestations"] = (
            "recipe_id",
            "attestation_id",
            "attested_at_utc",
        )
    elif version >= 2:
        expected_sql["recipe_ingestion_attestations"] = _normalize_sql(
            INGESTION_ATTESTATION_MIGRATIONS[1].statements[1]
        )
        expected_columns["recipe_ingestion_attestations"] = (
            "recipe_id",
            "attestation_id",
            "contract_version",
            "attested_at_utc",
        )
    table_options = {
        str(row["name"]): (bool(row["wr"]), bool(row["strict"]))
        for row in connection.execute("PRAGMA main.table_list").fetchall()
        if row["schema"] == "main" and row["type"] == "table"
    }
    for table, columns in expected_columns.items():
        actual_columns = tuple(
            str(row["name"])
            for row in connection.execute(
                f'PRAGMA table_info("{table}")'
            ).fetchall()
        )
        if actual_columns != columns:
            raise MigrationError(
                f"ingestion attestation table {table!r} has incompatible columns"
            )
        schema_row = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        actual_sql = "" if schema_row is None else _normalize_sql(schema_row["sql"])
        if actual_sql != expected_sql[table]:
            raise MigrationError(
                f"ingestion attestation table {table!r} has an incompatible definition"
            )
        if table_options.get(table) != (False, True):
            raise MigrationError(
                f"ingestion attestation table {table!r} must use STRICT storage"
            )

    if version == 0:
        return

    foreign_keys = tuple(
        (
            str(row["from"]),
            str(row["to"]),
            str(row["table"]),
            str(row["on_update"]).upper(),
            str(row["on_delete"]).upper(),
            str(row["match"]).upper(),
        )
        for row in connection.execute(
            'PRAGMA foreign_key_list("recipe_ingestion_attestations")'
        ).fetchall()
    )
    if foreign_keys != (
        ("recipe_id", "id", "recipes", "NO ACTION", "CASCADE", "NONE"),
    ):
        raise MigrationError(
            "recipe ingestion attestations must reference immutable recipe ids"
        )


def migrate_ingestion_attestations(pool: SQLiteConnectionPool) -> None:
    """Apply and validate the isolated ingestion-attestation schema."""

    with pool.transaction(write=True) as connection:
        connection.execute(_LEDGER_SQL)
        current = _validate_ledger(connection)
        _validate_schema(connection, current)
        for migration in INGESTION_ATTESTATION_MIGRATIONS:
            if migration.version <= current:
                continue
            if migration.version != current + 1:
                raise MigrationError(
                    "ingestion attestation registry cannot advance from current version"
                )
            for statement in migration.statements:
                connection.execute(statement)
            connection.execute(
                """
                INSERT INTO ingestion_attestation_migrations (
                    version, name, checksum, applied_at_utc
                ) VALUES (
                    ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                )
                """,
                (migration.version, migration.name, migration.checksum),
            )
            current = migration.version
            _validate_schema(connection, current)
        if current != latest_ingestion_attestation_schema_version():
            raise MigrationError(
                "ingestion attestation migration did not reach latest version"
            )
        _validate_schema(connection, current)


_validate_registry()


__all__ = [
    "INGESTION_ATTESTATION_MIGRATIONS",
    "latest_ingestion_attestation_schema_version",
    "migrate_ingestion_attestations",
]
