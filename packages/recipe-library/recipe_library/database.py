"""Transactional SQLite storage for validated Text-to-CadQuery recipes."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TypeVar

from .db.connection import SQLiteConnectionPool
from .db.errors import (
    DatabaseBusyError as PoolBusyError,
    MigrationError as PoolMigrationError,
    RecipeDatabaseError as PoolDatabaseError,
)
from .db.ingestion_attestations import migrate_ingestion_attestations
from .db.migrations import latest_schema_version, migrate_database
from .db.paths import DEFAULT_DATABASE_PATH


SCHEMA_VERSION = latest_schema_version()

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LOOKUP_BATCH_SIZE = 900
MAX_ATTESTATION_ID_LENGTH = 256
MAX_ATTESTATION_CONTRACT_VERSION = (1 << 63) - 1
_PRODUCTION_ATTESTATION_PREFIX = "CadQueryValidator/"
CURRENT_PRODUCTION_ATTESTATION_ID = (
    "CadQueryValidator/v2|untrusted_recipe-screen/v1|cad-verification/2-required"
)
CURRENT_PRODUCTION_ATTESTATION_CONTRACT_VERSION = 1
_PRODUCTION_ATTESTATION_CAPABILITY = object()
_T = TypeVar("_T")


class RecipeDatabaseError(RuntimeError):
    """Base error for the ingestion database."""


class RecipeDatabaseBusy(RecipeDatabaseError):
    """Raised after all configured lock retries are exhausted."""


class RecipeDatabaseSchemaError(RecipeDatabaseError):
    """Raised when the on-disk schema is incompatible with this code."""


class RecipeHashCollision(RecipeDatabaseError):
    """Raised when one recipe hash is associated with different immutable data."""


class AttestationContractConflict(RecipeDatabaseError):
    """Raised when one contract version is claimed by different validators."""


class IngestedRecipeNotFound(RecipeDatabaseError):
    """Raised when a counter update targets a recipe that is not present."""


def compute_recipe_id(intent_description: str, source_code: str) -> str:
    """Return the Track 6 identity hash for one recipe's immutable inputs."""

    if not isinstance(intent_description, str) or not isinstance(source_code, str):
        raise TypeError("recipe identity inputs must be strings")
    try:
        payload = (intent_description + source_code).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("recipe identity inputs must be valid UTF-8") from exc
    return hashlib.sha256(payload).hexdigest()


def _canonicalize_tags(*tag_lists: str) -> str:
    """Return the deterministic union of comma-separated tag lists."""

    tags: set[str] = set()
    for tag_list in tag_lists:
        if not isinstance(tag_list, str):
            raise TypeError("tags must be comma-separated strings")
        if "\x00" in tag_list:
            raise ValueError("tags cannot contain NUL bytes")
        try:
            tag_list.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("tags must be valid UTF-8") from exc
        for raw_tag in tag_list.split(","):
            tag = unicodedata.normalize("NFC", raw_tag.strip().casefold())
            if tag:
                tags.add(tag)
    return ",".join(sorted(tags))


def validate_attestation_identity(value: object) -> str:
    """Validate one durable validator+policy identity before SQLite binding."""

    if not isinstance(value, str):
        raise TypeError("attestation identity must be a string")
    if not value or value != value.strip():
        raise ValueError("attestation identity must be non-empty without outer whitespace")
    if len(value) > MAX_ATTESTATION_ID_LENGTH:
        raise ValueError(
            f"attestation identity cannot exceed {MAX_ATTESTATION_ID_LENGTH} characters"
        )
    if "\x00" in value:
        raise ValueError("attestation identity cannot contain NUL bytes")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("attestation identity must be valid UTF-8") from exc
    return value


def validate_attestation_contract_version(
    value: object,
    *,
    _allow_legacy_zero: bool = False,
) -> int:
    """Validate one monotonic validator-contract version for SQLite storage."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("attestation contract version must be an integer")
    minimum = 0 if _allow_legacy_zero else 1
    if value < minimum or value > MAX_ATTESTATION_CONTRACT_VERSION:
        raise ValueError(
            f"attestation contract version must be between {minimum} and "
            f"{MAX_ATTESTATION_CONTRACT_VERSION}"
        )
    return value


def _require_valid_recipe_id(
    recipe_id: str,
    intent_description: str,
    source_code: str,
) -> None:
    if not isinstance(recipe_id, str) or _SHA256_RE.fullmatch(recipe_id) is None:
        raise ValueError("id must be a lowercase SHA-256 hex digest")
    if recipe_id != compute_recipe_id(intent_description, source_code):
        raise ValueError(
            "id must equal the SHA-256 of intent_description + source_code"
        )


@dataclass(frozen=True, slots=True)
class IngestedRecipe:
    """One executable dataset row in the ingestion database."""

    id: str
    intent_description: str
    tags: str
    parameter_schema: dict[str, object]
    source_code: str
    pass_count: int = 0
    fail_count: int = 0
    provenance: str = "text_to_cadquery_seed"

    def __post_init__(self) -> None:
        for field, value in (
            ("intent_description", self.intent_description),
            ("source_code", self.source_code),
            ("provenance", self.provenance),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string")
            if "\x00" in value:
                raise ValueError(f"{field} cannot contain NUL bytes")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError(f"{field} must be valid UTF-8") from exc
        _require_valid_recipe_id(
            self.id,
            self.intent_description,
            self.source_code,
        )
        if not isinstance(self.tags, str) or "\x00" in self.tags:
            raise ValueError("tags must be a comma-separated string without NUL bytes")
        try:
            self.tags.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("tags must be valid UTF-8") from exc
        if not isinstance(self.parameter_schema, dict):
            raise ValueError("parameter_schema must be a JSON object")
        _encode_parameter_schema(self.parameter_schema)
        for field, value in (("pass_count", self.pass_count), ("fail_count", self.fail_count)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field} must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class InsertResult:
    attempted: int
    inserted: int
    existing: int


@dataclass(frozen=True, slots=True)
class IngestionAttestation:
    """One validator identity paired with its monotonic contract version."""

    attestation_id: str
    contract_version: int

    def __post_init__(self) -> None:
        validate_attestation_identity(self.attestation_id)
        validate_attestation_contract_version(
            self.contract_version,
            _allow_legacy_zero=True,
        )


def _validate_attestation_write(
    attestation_id: object,
    contract_version: object,
    *,
    production_capability: object | None,
) -> IngestionAttestation:
    """Authorize one attestation pair before it reaches the write transaction."""

    if (
        production_capability is not None
        and production_capability is not _PRODUCTION_ATTESTATION_CAPABILITY
    ):
        raise ValueError("invalid production attestation capability")
    identity = validate_attestation_identity(attestation_id)
    version = validate_attestation_contract_version(contract_version)
    if (
        identity.startswith(_PRODUCTION_ATTESTATION_PREFIX)
        and production_capability is not _PRODUCTION_ATTESTATION_CAPABILITY
    ):
        raise ValueError(
            "production attestation identities require the exact production validator"
        )
    if (
        production_capability is _PRODUCTION_ATTESTATION_CAPABILITY
        and (
            identity != CURRENT_PRODUCTION_ATTESTATION_ID
            or version != CURRENT_PRODUCTION_ATTESTATION_CONTRACT_VERSION
        )
    ):
        raise ValueError(
            "production capability can only attest the current production identity"
        )
    return IngestionAttestation(identity, version)


def _encode_parameter_schema(value: dict[str, object]) -> str:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("parameter_schema must contain only finite JSON values") from exc
    if _json_text_contains_nul(value):
        raise ValueError("parameter_schema strings and keys cannot contain NUL bytes")
    try:
        encoded.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError(
            "parameter_schema strings and keys must be valid UTF-8"
        ) from exc
    return encoded


def _json_text_contains_nul(value: object) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(
            (isinstance(key, str) and "\x00" in key) or _json_text_contains_nul(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_json_text_contains_nul(item) for item in value)
    return False


class RecipeDatabase:
    """Backward-compatible ingestion facade over the shared WAL connection pool."""

    def __init__(
        self,
        path: str | Path = DEFAULT_DATABASE_PATH,
        *,
        max_retries: int = 5,
        retry_delay_seconds: float = 0.05,
        connect_timeout_seconds: float = 0.1,
    ) -> None:
        self.path = Path(path)
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer")
        if retry_delay_seconds < 0 or connect_timeout_seconds < 0:
            raise ValueError("retry and connection timeouts cannot be negative")
        self.max_retries = max_retries
        self.retry_delay_seconds = float(retry_delay_seconds)
        self.connect_timeout_seconds = float(connect_timeout_seconds)
        self._pool: SQLiteConnectionPool | None = None
        self._pool_guard = Lock()
        self._initialize_guard = Lock()
        self._initialized = False

    def _connection_pool(self) -> SQLiteConnectionPool:
        with self._pool_guard:
            if self._pool is None or self._pool.closed:
                busy_timeout_ms = max(
                    1,
                    min(600_000, round(self.connect_timeout_seconds * 1_000)),
                )
                self._pool = SQLiteConnectionPool(
                    self.path,
                    max_connections=8,
                    busy_timeout_ms=busy_timeout_ms,
                    acquire_timeout_s=max(1.0, self.connect_timeout_seconds),
                )
            return self._pool

    def _run_with_retry(
        self,
        operation: Callable[[sqlite3.Connection], _T],
        *,
        write: bool = False,
    ) -> _T:
        for attempt in range(self.max_retries + 1):
            try:
                with self._connection_pool().transaction(write=write) as connection:
                    return operation(connection)
            except PoolBusyError as exc:
                if attempt >= self.max_retries:
                    raise RecipeDatabaseBusy(
                        f"database remained locked after {self.max_retries} retries"
                    ) from exc
                delay = self.retry_delay_seconds * (2**attempt)
                time.sleep(delay)
            except PoolMigrationError as exc:
                raise RecipeDatabaseSchemaError(str(exc)) from exc
            except PoolDatabaseError as exc:
                raise RecipeDatabaseError(str(exc)) from exc
        raise AssertionError("unreachable retry state")

    def initialize(self) -> None:
        """Create or migrate the database, safely repeatable across processes."""
        with self._initialize_guard:
            if self._initialized and self._pool is not None and not self._pool.closed:
                return
            for attempt in range(self.max_retries + 1):
                try:
                    pool = self._connection_pool()
                    migrate_database(pool)
                    migrate_ingestion_attestations(pool)
                    self._initialized = True
                    return
                except PoolBusyError as exc:
                    if attempt >= self.max_retries:
                        raise RecipeDatabaseBusy(
                            "database remained locked after "
                            f"{self.max_retries} migration retries"
                        ) from exc
                    time.sleep(self.retry_delay_seconds * (2**attempt))
                except PoolMigrationError as exc:
                    raise RecipeDatabaseSchemaError(str(exc)) from exc
                except PoolDatabaseError as exc:
                    raise RecipeDatabaseError(str(exc)) from exc

    def close(self) -> None:
        with self._initialize_guard:
            with self._pool_guard:
                pool = self._pool
                self._pool = None
                self._initialized = False
                if pool is not None:
                    pool.close()

    def __enter__(self) -> RecipeDatabase:
        self.initialize()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _recipe_values(recipe: IngestedRecipe) -> tuple[object, ...]:
        _require_valid_recipe_id(
            recipe.id,
            recipe.intent_description,
            recipe.source_code,
        )
        return (
            recipe.id,
            recipe.intent_description,
            _canonicalize_tags(recipe.tags),
            _encode_parameter_schema(recipe.parameter_schema),
            recipe.source_code,
            recipe.pass_count,
            recipe.fail_count,
            recipe.provenance,
        )

    @staticmethod
    def _identity_values(recipe: IngestedRecipe) -> tuple[object, ...]:
        """Return exactly the description+code fields bound by the recipe hash."""

        return (
            recipe.intent_description,
            recipe.source_code,
        )

    @staticmethod
    def _row_to_recipe(row: sqlite3.Row) -> IngestedRecipe:
        try:
            parameter_schema = json.loads(row["parameter_schema"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise RecipeDatabaseSchemaError("stored parameter_schema is not valid JSON") from exc
        if not isinstance(parameter_schema, dict):
            raise RecipeDatabaseSchemaError("stored parameter_schema is not a JSON object")
        return IngestedRecipe(
            id=row["id"],
            intent_description=row["intent_description"],
            tags=row["tags"],
            parameter_schema=parameter_schema,
            source_code=row["source_code"],
            pass_count=row["pass_count"],
            fail_count=row["fail_count"],
            provenance=row["provenance"],
        )

    def insert_many(
        self,
        recipes: Iterable[IngestedRecipe],
        *,
        attestation_id: str | None = None,
        attestation_contract_version: int | None = None,
        _production_attestation_capability: object | None = None,
    ) -> InsertResult:
        """Insert one atomic batch; exact duplicates are resume-safe no-ops."""

        batch = tuple(recipes)
        if any(not isinstance(recipe, IngestedRecipe) for recipe in batch):
            raise TypeError("insert_many accepts only IngestedRecipe values")
        if attestation_id is None:
            if (
                attestation_contract_version is not None
                or _production_attestation_capability is not None
            ):
                raise ValueError(
                    "attestation identity is required with its contract version or capability"
                )
            attestation = None
        else:
            attestation = _validate_attestation_write(
                attestation_id,
                1
                if attestation_contract_version is None
                else attestation_contract_version,
                production_capability=_production_attestation_capability,
            )
        self.initialize()
        if not batch:
            return InsertResult(attempted=0, inserted=0, existing=0)

        recipe_values = tuple(self._recipe_values(recipe) for recipe in batch)
        expected_identities: dict[str, tuple[object, ...]] = {}
        incoming_tags: dict[str, str] = {}
        for recipe in batch:
            identity = self._identity_values(recipe)
            previous = expected_identities.setdefault(recipe.id, identity)
            if previous != identity:
                raise RecipeHashCollision(
                    f"recipe id {recipe.id} maps to different content within the batch"
                )
            incoming_tags[recipe.id] = _canonicalize_tags(
                incoming_tags.get(recipe.id, ""),
                recipe.tags,
            )
        unique_ids = tuple(expected_identities)

        def operation(connection: sqlite3.Connection) -> InsertResult:
            changes_before_insert = connection.total_changes
            connection.executemany(
                """
                INSERT INTO recipes (
                    id, intent_description, tags, parameter_schema, source_code,
                    pass_count, fail_count, provenance
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING
                """,
                recipe_values,
            )
            inserted = connection.total_changes - changes_before_insert

            stored_identities: dict[str, tuple[object, ...]] = {}
            stored_tags: dict[str, str] = {}
            for start in range(0, len(unique_ids), _LOOKUP_BATCH_SIZE):
                id_batch = unique_ids[start : start + _LOOKUP_BATCH_SIZE]
                placeholders = ",".join("?" for _ in id_batch)
                rows = connection.execute(
                    f"""
                    SELECT id, intent_description, source_code, tags
                    FROM recipes
                    WHERE id IN ({placeholders})
                    """,
                    id_batch,
                ).fetchall()
                for row in rows:
                    stored_identities[row["id"]] = (
                        row["intent_description"],
                        row["source_code"],
                    )
                    stored_tags[row["id"]] = row["tags"]

            for recipe_id, expected_identity in expected_identities.items():
                if stored_identities.get(recipe_id) != expected_identity:
                    raise RecipeHashCollision(
                        f"recipe id {recipe_id} already maps to different content "
                        "in its hash identity"
                    )

            tag_updates = tuple(
                (canonical_tags, recipe_id)
                for recipe_id, incoming in incoming_tags.items()
                if (
                    canonical_tags := _canonicalize_tags(
                        stored_tags[recipe_id],
                        incoming,
                    )
                )
                != stored_tags[recipe_id]
            )
            connection.executemany(
                "UPDATE recipes SET tags = ? WHERE id = ?",
                tag_updates,
            )

            if attestation is not None:
                incoming_is_production = (
                    _production_attestation_capability
                    is _PRODUCTION_ATTESTATION_CAPABILITY
                )
                for start in range(0, len(unique_ids), _LOOKUP_BATCH_SIZE):
                    id_batch = unique_ids[start : start + _LOOKUP_BATCH_SIZE]
                    placeholders = ",".join("?" for _ in id_batch)
                    rows = connection.execute(
                        f"""
                        SELECT recipe_id, attestation_id, contract_version
                        FROM recipe_ingestion_attestations
                        WHERE recipe_id IN ({placeholders})
                        """,
                        id_batch,
                    ).fetchall()
                    for row in rows:
                        existing_identity = str(row["attestation_id"])
                        existing_version = int(row["contract_version"])
                        existing_is_production = existing_identity.startswith(
                            _PRODUCTION_ATTESTATION_PREFIX
                        )
                        if existing_is_production and not incoming_is_production:
                            raise AttestationContractConflict(
                                "generic attestations cannot replace a production "
                                f"attestation for recipe {row['recipe_id']}"
                            )
                        if (
                            existing_is_production == incoming_is_production
                            and existing_version > attestation.contract_version
                        ):
                            raise AttestationContractConflict(
                                "stored attestation contract version "
                                f"{existing_version} is newer than requested version "
                                f"{attestation.contract_version} for recipe "
                                f"{row['recipe_id']}"
                            )
                        if (
                            existing_is_production == incoming_is_production
                            and existing_version == attestation.contract_version
                            and existing_identity != attestation.attestation_id
                        ):
                            raise AttestationContractConflict(
                                "attestation contract version "
                                f"{attestation.contract_version} maps to conflicting "
                                f"identities for recipe {row['recipe_id']}"
                            )
                monotonic_predicate = (
                    """
                    recipe_ingestion_attestations.attestation_id
                        NOT GLOB 'CadQueryValidator/*'
                    OR excluded.contract_version
                        > recipe_ingestion_attestations.contract_version
                    OR (
                        excluded.contract_version
                            = recipe_ingestion_attestations.contract_version
                        AND excluded.attestation_id
                            = recipe_ingestion_attestations.attestation_id
                    )
                    """
                    if incoming_is_production
                    else """
                    recipe_ingestion_attestations.attestation_id
                        NOT GLOB 'CadQueryValidator/*'
                    AND (
                        excluded.contract_version
                            > recipe_ingestion_attestations.contract_version
                        OR (
                            excluded.contract_version
                                = recipe_ingestion_attestations.contract_version
                            AND excluded.attestation_id
                                = recipe_ingestion_attestations.attestation_id
                        )
                    )
                    """
                )
                connection.executemany(
                    f"""
                    INSERT INTO recipe_ingestion_attestations (
                        recipe_id, attestation_id, contract_version, attested_at_utc
                    ) VALUES (
                        ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                    )
                    ON CONFLICT(recipe_id) DO UPDATE SET
                        attestation_id = excluded.attestation_id,
                        contract_version = excluded.contract_version,
                        attested_at_utc = excluded.attested_at_utc
                    WHERE {monotonic_predicate}
                    """,
                    (
                        (
                            recipe_id,
                            attestation.attestation_id,
                            attestation.contract_version,
                        )
                        for recipe_id in unique_ids
                    ),
                )

            return InsertResult(
                attempted=len(batch),
                inserted=inserted,
                existing=len(batch) - inserted,
            )

        return self._run_with_retry(operation, write=True)

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        self.initialize()

        def operation(connection: sqlite3.Connection) -> IngestedRecipe | None:
            row = connection.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            return None if row is None else self._row_to_recipe(row)

        return self._run_with_retry(operation)

    def get_many(
        self,
        recipe_ids: Iterable[str],
    ) -> tuple[IngestedRecipe | None, ...]:
        """Look up ids in bulk while retaining input order, duplicates, and misses."""

        requested_ids = tuple(recipe_ids)
        if any(not isinstance(recipe_id, str) for recipe_id in requested_ids):
            raise TypeError("get_many accepts only string recipe ids")
        self.initialize()
        if not requested_ids:
            return ()
        unique_ids = tuple(dict.fromkeys(requested_ids))

        def operation(
            connection: sqlite3.Connection,
        ) -> tuple[IngestedRecipe | None, ...]:
            found: dict[str, IngestedRecipe] = {}
            for start in range(0, len(unique_ids), _LOOKUP_BATCH_SIZE):
                batch = unique_ids[start : start + _LOOKUP_BATCH_SIZE]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"SELECT * FROM recipes WHERE id IN ({placeholders})",
                    batch,
                ).fetchall()
                for row in rows:
                    recipe = self._row_to_recipe(row)
                    found[recipe.id] = recipe
            return tuple(found.get(recipe_id) for recipe_id in requested_ids)

        return self._run_with_retry(operation)

    def get_attestations(
        self,
        recipe_ids: Iterable[str],
    ) -> tuple[str | None, ...]:
        """Return durable validator identities in input order, including misses."""

        return tuple(
            None
            if record is None or record.contract_version == 0
            else record.attestation_id
            for record in self.get_attestation_records(recipe_ids)
        )

    def get_attestation_records(
        self,
        recipe_ids: Iterable[str],
    ) -> tuple[IngestionAttestation | None, ...]:
        """Return atomic identity+contract-version pairs in input order."""

        requested_ids = tuple(recipe_ids)
        if any(not isinstance(recipe_id, str) for recipe_id in requested_ids):
            raise TypeError("get_attestation_records accepts only string recipe ids")
        self.initialize()
        if not requested_ids:
            return ()
        unique_ids = tuple(dict.fromkeys(requested_ids))

        def operation(
            connection: sqlite3.Connection,
        ) -> tuple[IngestionAttestation | None, ...]:
            found: dict[str, IngestionAttestation] = {}
            for start in range(0, len(unique_ids), _LOOKUP_BATCH_SIZE):
                batch = unique_ids[start : start + _LOOKUP_BATCH_SIZE]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"""
                    SELECT recipe_id, attestation_id, contract_version
                    FROM recipe_ingestion_attestations
                    WHERE recipe_id IN ({placeholders})
                    """,
                    batch,
                ).fetchall()
                for row in rows:
                    try:
                        record = IngestionAttestation(
                            attestation_id=str(row["attestation_id"]),
                            contract_version=row["contract_version"],
                        )
                    except (TypeError, ValueError) as exc:
                        raise RecipeDatabaseSchemaError(
                            "stored ingestion attestation is invalid"
                        ) from exc
                    found[str(row["recipe_id"])] = record
            return tuple(found.get(recipe_id) for recipe_id in requested_ids)

        return self._run_with_retry(operation)

    def count(self) -> int:
        self.initialize()
        return self._run_with_retry(
            lambda connection: int(connection.execute("SELECT count(*) FROM recipes").fetchone()[0])
        )

    def list_recipes(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        self.initialize()

        def operation(connection: sqlite3.Connection) -> tuple[IngestedRecipe, ...]:
            if provenance is None:
                rows = connection.execute(
                    "SELECT * FROM recipes ORDER BY id LIMIT ? OFFSET ?", (limit, offset)
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM recipes
                    WHERE provenance = ?
                    ORDER BY id LIMIT ? OFFSET ?
                    """,
                    (provenance, limit, offset),
                ).fetchall()
            return tuple(self._row_to_recipe(row) for row in rows)

        return self._run_with_retry(operation)

    def list_recipes_after(
        self,
        *,
        limit: int = 100,
        after_id: str | None = None,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        """Return an id-ordered keyset page without growing ``OFFSET`` scans."""

        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if after_id is not None and (
            not isinstance(after_id, str) or _SHA256_RE.fullmatch(after_id) is None
        ):
            raise ValueError("after_id must be a lowercase SHA-256 hex digest or None")
        self.initialize()

        def operation(connection: sqlite3.Connection) -> tuple[IngestedRecipe, ...]:
            if provenance is None and after_id is None:
                rows = connection.execute(
                    "SELECT * FROM recipes ORDER BY id LIMIT ?",
                    (limit,),
                ).fetchall()
            elif provenance is None:
                rows = connection.execute(
                    "SELECT * FROM recipes WHERE id > ? ORDER BY id LIMIT ?",
                    (after_id, limit),
                ).fetchall()
            elif after_id is None:
                rows = connection.execute(
                    """
                    SELECT * FROM recipes
                    WHERE provenance = ?
                    ORDER BY id LIMIT ?
                    """,
                    (provenance, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM recipes
                    WHERE provenance = ? AND id > ?
                    ORDER BY id LIMIT ?
                    """,
                    (provenance, after_id, limit),
                ).fetchall()
            return tuple(self._row_to_recipe(row) for row in rows)

        return self._run_with_retry(operation)

    def increment_counts(self, recipe_id: str, *, passed: bool) -> None:
        if not isinstance(passed, bool):
            raise TypeError("passed must be boolean")
        self.initialize()
        column = "pass_count" if passed else "fail_count"

        def operation(connection: sqlite3.Connection) -> None:
            cursor = connection.execute(
                f"UPDATE recipes SET {column} = {column} + 1 WHERE id = ?",
                (recipe_id,),
            )
            if cursor.rowcount != 1:
                raise IngestedRecipeNotFound(recipe_id)

        self._run_with_retry(operation, write=True)
