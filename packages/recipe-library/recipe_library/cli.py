"""Recipe-library command line entry points."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .benchmark import (
    DEFAULT_CHUNK_SIZE as DEFAULT_BENCHMARK_CHUNK_SIZE,
    DEFAULT_ROWS as DEFAULT_BENCHMARK_ROWS,
    FULL_DATASET_ROWS,
    run_benchmark,
)
from .db import (
    DatabaseBusyError,
    RecipeDatabaseError,
    SQLiteConnectionPool,
    SQLiteRecipeRepository,
    latest_schema_version,
    migrate_database,
    migration_status,
)
from .db.paths import DEFAULT_DATABASE_PATH
from .database import RecipeDatabaseError as IngestionDatabaseError
from .ingest import (
    DEFAULT_CHUNK_BYTES,
    DEFAULT_CHUNK_SIZE,
    DatasetIngestionError,
    ingest_dataset,
)
from .maintenance import (
    DEFAULT_DATABASE_PAGE_SIZE,
    DEFAULT_ORPHAN_GRACE_SECONDS,
    ScriptMaintenanceError,
    reconcile_script_store,
)


LOGGER = logging.getLogger("recipe_library.db")


def _default_database() -> str:
    return os.environ.get("RECIPE_LIBRARY_DB", str(DEFAULT_DATABASE_PATH))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="recipe-library")
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="WARNING",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    migrate = subcommands.add_parser("db-migrate", help="apply SQLite schema migrations")
    migrate.add_argument("--database", default=_default_database())
    migrate.add_argument("--target-version", type=int)

    validate = subcommands.add_parser("db-validate", help="validate SQLite integrity")
    validate.add_argument("--database", default=_default_database())

    status = subcommands.add_parser("db-status", help="show the SQLite schema version")
    status.add_argument("--database", default=_default_database())

    checkpoint = subcommands.add_parser("db-checkpoint", help="checkpoint SQLite WAL frames")
    checkpoint.add_argument("--database", default=_default_database())
    checkpoint.add_argument(
        "--mode",
        choices=("PASSIVE", "FULL", "RESTART", "TRUNCATE"),
        default="PASSIVE",
    )

    ingest = subcommands.add_parser(
        "ingest",
        help="stream, validate, and store a Text-to-CadQuery JSONL dataset",
    )
    ingest.add_argument("dataset", type=Path, help="path to the source JSONL file")
    ingest.add_argument(
        "--database",
        type=Path,
        default=DEFAULT_DATABASE_PATH,
        help=f"SQLite output path (default: {DEFAULT_DATABASE_PATH})",
    )
    ingest.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    ingest.add_argument("--max-chunk-bytes", type=int, default=DEFAULT_CHUNK_BYTES)
    ingest.add_argument("--max-retries", type=int, default=5)
    ingest.add_argument("--retry-delay-seconds", type=float, default=0.05)
    ingest.add_argument("--max-reported-rejections", type=int, default=20)
    ingest.add_argument(
        "--fail-on-rejection",
        action="store_true",
        help="return status 1 when any input row is rejected",
    )

    benchmark = subcommands.add_parser(
        "db-benchmark",
        help="benchmark deterministic local recipe insert, query, and resume workloads",
    )
    benchmark.add_argument(
        "--rows",
        type=int,
        default=DEFAULT_BENCHMARK_ROWS,
        help=(
            f"synthetic recipe count (default: {DEFAULT_BENCHMARK_ROWS}; "
            f"full dataset scale: {FULL_DATASET_ROWS})"
        ),
    )
    benchmark.add_argument(
        "--chunk-size",
        type=int,
        default=DEFAULT_BENCHMARK_CHUNK_SIZE,
        help=f"insert and query page size (default: {DEFAULT_BENCHMARK_CHUNK_SIZE})",
    )
    benchmark.add_argument(
        "--database",
        type=Path,
        help="retain a fresh benchmark database at this path (must not already exist)",
    )

    scripts_audit = subcommands.add_parser(
        "scripts-audit",
        help="audit persisted recipe scripts (read-only unless --prune is explicit)",
    )
    scripts_audit.add_argument("--database", type=Path, default=DEFAULT_DATABASE_PATH)
    scripts_audit.add_argument("--scripts-directory", type=Path)
    scripts_audit.add_argument(
        "--orphan-grace-seconds",
        type=float,
        default=DEFAULT_ORPHAN_GRACE_SECONDS,
    )
    scripts_audit.add_argument(
        "--database-page-size",
        type=int,
        default=DEFAULT_DATABASE_PAGE_SIZE,
    )
    scripts_audit.add_argument(
        "--prune",
        action="store_true",
        help="explicitly remove only stale canonical orphan candidates",
    )
    return parser


def _emit(payload: object) -> None:
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))


def _database_display(database: str | os.PathLike[str]) -> str:
    """Return a stable database identifier without exposing its parent path."""

    raw_path = os.fspath(database)
    if raw_path.startswith("file:"):
        raw_path = (
            raw_path.removeprefix("file:").split("?", 1)[0].split("#", 1)[0]
        )
    basename = Path(raw_path).name or "<database>"
    sanitized = "".join(
        character
        if character.isascii() and (character.isalnum() or character in "._-:")
        else "_"
        for character in basename
    )
    return sanitized[:128] or "<database>"


def _database_id(database: str | os.PathLike[str]) -> str:
    """Return a non-reversible identifier that distinguishes same-named files."""

    raw_path = os.fspath(database)
    if raw_path == ":memory:":
        identity = raw_path
    elif raw_path.startswith("file:"):
        uri_path = unquote(urlsplit(raw_path).path)
        identity = str(Path(uri_path).expanduser().absolute())
    else:
        identity = str(Path(raw_path).expanduser().absolute())
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def _redact_database_path(message: str, database: str | os.PathLike[str]) -> str:
    """Remove the configured database path from a machine-readable error message."""

    raw_path = os.fspath(database)
    display = _database_display(database)
    candidates = {raw_path}
    if raw_path:
        candidates.add(str(Path(raw_path).absolute()))
    if raw_path.startswith("file:"):
        uri_path = unquote(urlsplit(raw_path).path)
        candidates.add(uri_path)
        if uri_path:
            candidates.add(str(Path(uri_path).absolute()))
    for candidate in sorted(candidates, key=len, reverse=True):
        if candidate and candidate != display:
            message = message.replace(candidate, display)
    return message


def _log_database_outcome(
    *,
    command: str,
    phase: str,
    status: str,
    database: str | os.PathLike[str],
    retryable: bool,
    error: str = "none",
    details: Mapping[str, object] | None = None,
) -> None:
    level = logging.ERROR if status == "error" else logging.INFO
    safe_details = dict(details or {})
    LOGGER.log(
        level,
        (
            "recipe database command outcome command=%s phase=%s status=%s "
            "retryable=%s database=%s error=%s details=%s"
        ),
        command,
        phase,
        status,
        str(retryable).lower(),
        _database_display(database),
        error,
        json.dumps(safe_details, sort_keys=True, separators=(",", ":")),
        extra={
            "recipe_db_command": command,
            "recipe_db_phase": phase,
            "recipe_db_status": status,
            "recipe_db_retryable": retryable,
            "recipe_db_database": _database_display(database),
            "recipe_db_database_id": _database_id(database),
            "recipe_db_error": error,
            "recipe_db_details": safe_details,
        },
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=getattr(logging, args.log_level))
    if args.command == "ingest":
        try:
            report = ingest_dataset(
                args.dataset,
                database_path=args.database,
                chunk_size=args.chunk_size,
                max_chunk_bytes=args.max_chunk_bytes,
                max_retries=args.max_retries,
                retry_delay_seconds=args.retry_delay_seconds,
                max_reported_rejections=args.max_reported_rejections,
            )
        except (DatasetIngestionError, IngestionDatabaseError, OSError, ValueError) as exc:
            print(f"recipe-library: {exc}", file=sys.stderr)
            return 2
        _emit(report.as_dict())
        return 1 if args.fail_on_rejection and report.stats.rejected else 0

    if args.command == "db-benchmark":
        try:
            metrics = run_benchmark(
                rows=args.rows,
                chunk_size=args.chunk_size,
                database_path=args.database,
            )
        except (IngestionDatabaseError, OSError, ValueError, RuntimeError) as exc:
            _emit(
                {
                    "command": args.command,
                    "error": type(exc).__name__,
                    "message": str(exc),
                    "status": "error",
                }
            )
            return 2
        _emit({"status": "ok", **metrics.as_dict()})
        return 0

    if args.command == "scripts-audit":
        try:
            report = reconcile_script_store(
                args.database,
                scripts_directory=args.scripts_directory,
                orphan_grace_seconds=args.orphan_grace_seconds,
                dry_run=not args.prune,
                database_page_size=args.database_page_size,
            )
        except (IngestionDatabaseError, ScriptMaintenanceError, OSError, ValueError) as exc:
            _emit(
                {
                    "command": args.command,
                    "error": type(exc).__name__,
                    "message": str(exc),
                    "status": "error",
                }
            )
            return 2
        _emit({"status": "ok", **report.as_dict()})
        return 0

    phase = {
        "db-migrate": "migrate",
        "db-validate": "validate",
        "db-status": "status",
        "db-checkpoint": "migrate",
    }[args.command]
    outcome_details: dict[str, object] = {}
    try:
        with SQLiteConnectionPool(args.database) as pool:
            if args.command == "db-migrate":
                result = migrate_database(pool, target_version=args.target_version)
                outcome_details.update(
                    previous_version=result.previous_version,
                    current_version=result.current_version,
                    applied_versions=result.applied_versions,
                )
                phase = "validate"
                validation = (
                    dict(SQLiteRecipeRepository(pool).validate())
                    if result.current_version == latest_schema_version()
                    else None
                )
                outcome_details["validation"] = (
                    "ok" if validation is not None else "not_requested"
                )
                _emit(
                    {
                        "applied_versions": result.applied_versions,
                        "current_version": result.current_version,
                        "database": _database_display(args.database),
                        "database_id": _database_id(args.database),
                        "latest_version": latest_schema_version(),
                        "previous_version": result.previous_version,
                        "status": "ok",
                        "validation": validation,
                    }
                )
            elif args.command == "db-validate":
                report = dict(SQLiteRecipeRepository(pool).validate())
                outcome_details.update(
                    schema_version=report["schema_version"],
                    journal_mode=report["journal_mode"],
                    quick_check=report["quick_check"],
                    event_log=report["event_log"],
                )
                _emit(
                    {
                        "database": _database_display(args.database),
                        "database_id": _database_id(args.database),
                        "status": "ok",
                        **report,
                    }
                )
            elif args.command == "db-status":
                status = migration_status(pool)
                outcome_details.update(
                    current_version=status.current_version,
                    latest_version=status.latest_version,
                    applied_versions=status.applied_versions,
                )
                _emit(
                    {
                        "applied_versions": status.applied_versions,
                        "current_version": status.current_version,
                        "database": _database_display(args.database),
                        "database_id": _database_id(args.database),
                        "latest_version": status.latest_version,
                        "status": "ok",
                    }
                )
            else:
                migration = migrate_database(pool)
                outcome_details.update(
                    current_version=migration.current_version,
                    applied_versions=migration.applied_versions,
                )
                phase = "checkpoint"
                checkpoint = pool.checkpoint(args.mode)
                outcome_details.update(
                    mode=args.mode,
                    log_frames=checkpoint.log_frames,
                    checkpointed_frames=checkpoint.checkpointed_frames,
                )
                _emit(
                    {
                        "busy": checkpoint.busy,
                        "checkpointed_frames": checkpoint.checkpointed_frames,
                        "database": _database_display(args.database),
                        "database_id": _database_id(args.database),
                        "log_frames": checkpoint.log_frames,
                        "mode": args.mode,
                        "status": "ok",
                    }
                )
        _log_database_outcome(
            command=args.command,
            phase="complete",
            status="ok",
            database=args.database,
            retryable=False,
            details=outcome_details,
        )
    except RecipeDatabaseError as error:
        retryable = isinstance(error, DatabaseBusyError)
        migration_progress = {
            output_name: getattr(error, attribute_name)
            for output_name, attribute_name in (
                ("previous_version", "migration_previous_version"),
                ("current_version", "migration_current_version"),
                ("applied_versions", "migration_applied_versions"),
                ("target_version", "migration_target_version"),
            )
            if hasattr(error, attribute_name)
        }
        outcome_details.update(migration_progress)
        _log_database_outcome(
            command=args.command,
            phase=phase,
            status="error",
            database=args.database,
            retryable=retryable,
            error=type(error).__name__,
            details=outcome_details,
        )
        payload = {
            "command": args.command,
            "database": _database_display(args.database),
            "database_id": _database_id(args.database),
            "error": type(error).__name__,
            "message": _redact_database_path(str(error), args.database),
            "phase": phase,
            "retryable": retryable,
            "status": "error",
        }
        payload.update(migration_progress)
        _emit(payload)
        return 2
    return 0


__all__ = ["main"]
