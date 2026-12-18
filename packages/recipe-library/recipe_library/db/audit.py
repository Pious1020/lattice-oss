"""Shared structural validation and replay rules for recipe audit events."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Iterable

from ..hashing import decode_canonical_json
from .errors import DatabaseCorruptionError, DatabaseIntegrityError


CANONICAL_FAILURE_CODE = re.compile(r"^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
VALIDATION_ID = re.compile(r"^val-[a-z0-9]+(?:-[a-z0-9]+)*$")
EVENT_TYPES = frozenset(
    {
        "inserted",
        "imported",
        "replaced",
        "rejected",
        "admitted",
        "validation_failed",
    }
)
MUTATING_EVENT_TYPES = frozenset({"replaced", "rejected", "admitted"})


class AuditSequenceError(DatabaseIntegrityError):
    """Structurally valid events cannot form the claimed state sequence."""


@dataclass(frozen=True)
class ValidatedEventRow:
    event_id: int
    recipe_id: str
    event_type: str
    occurred_at_utc: str
    occurred_at: datetime
    record_sha256: str
    revision: int
    details: dict[str, Any]


@dataclass(frozen=True)
class AuditState:
    revision: int
    record_sha256: str
    occurred_at: datetime


@dataclass(frozen=True)
class AuditSeed:
    recipe_id: str
    state: AuditState
    failed_attempt_count: int = 0
    cutoff_event_id: int | None = None


@dataclass(frozen=True)
class AuditReplay:
    final_state: AuditState | None
    final_failure_count: int
    retained_event_count: int
    retained_failure_count: int
    replayed_event_count: int
    replayed_failure_count: int


def validate_event_details(
    event_type: str,
    details: object,
    *,
    event_id: int | str,
) -> dict[str, Any]:
    label = f"database event {event_id}"
    if type(details) is not dict:
        raise DatabaseIntegrityError(f"{label} details must be a JSON object")
    if event_type in {"inserted", "imported"}:
        if details:
            raise DatabaseIntegrityError(f"{label} creation details must be empty")
    elif event_type == "replaced":
        if details != {"source": "legacy_import"}:
            raise DatabaseIntegrityError(f"{label} has invalid replacement details")
    elif event_type == "rejected":
        if set(details) != {"containment_backend"}:
            raise DatabaseIntegrityError(f"{label} has invalid rejection details")
        backend = details["containment_backend"]
        if type(backend) is not str or not 1 <= len(backend) <= 128:
            raise DatabaseIntegrityError(f"{label} has an invalid containment backend")
    elif event_type == "admitted":
        if set(details) != {"containment_backend", "validation_id"}:
            raise DatabaseIntegrityError(f"{label} has invalid admission details")
        backend = details["containment_backend"]
        validation_id = details["validation_id"]
        if type(backend) is not str or not 1 <= len(backend) <= 128:
            raise DatabaseIntegrityError(f"{label} has an invalid containment backend")
        if (
            type(validation_id) is not str
            or not 5 <= len(validation_id) <= 64
            or VALIDATION_ID.fullmatch(validation_id) is None
        ):
            raise DatabaseIntegrityError(f"{label} has an invalid validation ID")
    elif event_type == "validation_failed":
        if set(details) != {"failure_code"}:
            raise DatabaseIntegrityError(f"{label} has invalid failure details")
        failure_code = details["failure_code"]
        if (
            type(failure_code) is not str
            or not 1 <= len(failure_code) <= 64
            or CANONICAL_FAILURE_CODE.fullmatch(failure_code) is None
        ):
            raise DatabaseIntegrityError(f"{label} has an invalid failure code")
    else:
        raise DatabaseIntegrityError(f"{label} has an unknown event type")
    return details


def validate_utc_second(value: object, *, label: str) -> tuple[str, datetime]:
    if type(value) is not str:
        raise DatabaseIntegrityError(f"{label} has an invalid timestamp")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as error:
        raise DatabaseIntegrityError(f"{label} has an invalid timestamp") from error
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise DatabaseIntegrityError(f"{label} has an invalid timestamp")
    return value, parsed


def validate_event_row(row: sqlite3.Row) -> ValidatedEventRow:
    event_id = row["event_id"]
    if type(event_id) is not int or event_id < 1:
        raise DatabaseIntegrityError("database event ID is outside its valid range")
    recipe_id = row["recipe_id"]
    if type(recipe_id) is not str or not recipe_id:
        raise DatabaseIntegrityError(
            f"database event {event_id} has an invalid recipe ID"
        )
    event_type = row["event_type"]
    if type(event_type) is not str or event_type not in EVENT_TYPES:
        raise DatabaseIntegrityError(
            f"database event {event_id} has an unknown event type"
        )
    occurred_at_utc, occurred_at = validate_utc_second(
        row["occurred_at_utc"],
        label=f"database event {event_id}",
    )
    record_sha256 = row["record_sha256"]
    if type(record_sha256) is not str or SHA256.fullmatch(record_sha256) is None:
        raise DatabaseIntegrityError(f"database event {event_id} has an invalid SHA-256")
    revision = row["revision"]
    if type(revision) is not int or revision < 1:
        raise DatabaseIntegrityError(f"database event {event_id} has an invalid revision")
    try:
        details = decode_canonical_json(bytes(row["details_json"]), require_object=False)
    except (TypeError, ValueError) as error:
        raise DatabaseCorruptionError(
            f"database event {event_id} has invalid canonical details"
        ) from error
    return ValidatedEventRow(
        event_id=event_id,
        recipe_id=recipe_id,
        event_type=event_type,
        occurred_at_utc=occurred_at_utc,
        occurred_at=occurred_at,
        record_sha256=record_sha256,
        revision=revision,
        details=validate_event_details(
            event_type,
            details,
            event_id=event_id,
        ),
    )


def validate_event_rows(rows: Iterable[sqlite3.Row]) -> tuple[ValidatedEventRow, ...]:
    """Materialize every structural check before semantic replay can be cut over."""

    return tuple(validate_event_row(row) for row in rows)


def advance_event_state(
    previous: AuditState | None,
    event: ValidatedEventRow,
) -> AuditState:
    if previous is None:
        if event.event_type not in {"inserted", "imported"} or event.revision != 1:
            raise AuditSequenceError(
                f"recipe {event.recipe_id!r} audit log lacks a valid creation event"
            )
    else:
        if event.occurred_at < previous.occurred_at:
            raise AuditSequenceError(
                f"recipe {event.recipe_id!r} audit timestamps are not monotonic"
            )
        if event.event_type in MUTATING_EVENT_TYPES:
            if event.revision != previous.revision + 1:
                raise AuditSequenceError(
                    f"recipe {event.recipe_id!r} audit revisions contain a gap"
                )
        elif event.event_type == "validation_failed":
            if (
                event.revision != previous.revision
                or event.record_sha256 != previous.record_sha256
            ):
                raise AuditSequenceError(
                    f"recipe {event.recipe_id!r} failed-attempt event changed record state"
                )
        else:
            raise AuditSequenceError(
                f"recipe {event.recipe_id!r} audit log contains an invalid transition"
            )
    return AuditState(
        revision=event.revision,
        record_sha256=event.record_sha256,
        occurred_at=event.occurred_at,
    )


def replay_validated_events(
    events: Iterable[ValidatedEventRow],
    *,
    seed: AuditSeed | None = None,
) -> AuditReplay:
    materialized = tuple(events)
    state = None if seed is None else seed.state
    failure_count = 0 if seed is None else seed.failed_attempt_count
    cutoff_event_id = None if seed is None else seed.cutoff_event_id
    recipe_id = None if seed is None else seed.recipe_id
    if type(failure_count) is not int or failure_count < 0:
        raise DatabaseIntegrityError("audit seed has an invalid failure count")
    if recipe_id is not None and (type(recipe_id) is not str or not recipe_id):
        raise DatabaseIntegrityError("audit seed has an invalid recipe ID")
    if cutoff_event_id is not None and (
        type(cutoff_event_id) is not int or cutoff_event_id < 1
    ):
        raise DatabaseIntegrityError("audit seed has an invalid event cutoff")

    retained_event_count = 0
    retained_failure_count = 0
    replayed_event_count = 0
    replayed_failure_count = 0
    anchor_exists = cutoff_event_id is None
    previous_event_id = 0
    for event in materialized:
        if recipe_id is None:
            recipe_id = event.recipe_id
        elif event.recipe_id != recipe_id:
            raise AuditSequenceError("audit replay mixed multiple recipe IDs")
        if event.event_id <= previous_event_id:
            raise AuditSequenceError("audit event IDs are not strictly increasing")
        previous_event_id = event.event_id
        if cutoff_event_id is not None and event.event_id <= cutoff_event_id:
            if event.event_id == cutoff_event_id:
                anchor_exists = True
            retained_event_count += 1
            if event.event_type == "validation_failed":
                retained_failure_count += 1
            continue

        replayed_event_count += 1
        state = advance_event_state(state, event)
        if event.event_type == "validation_failed":
            replayed_failure_count += 1
            failure_count += 1

    if not anchor_exists:
        raise AuditSequenceError("audit cutover event anchor is missing")
    if retained_failure_count > failure_count - replayed_failure_count:
        raise AuditSequenceError("audit cutover masks retained failure evidence")
    return AuditReplay(
        final_state=state,
        final_failure_count=failure_count,
        retained_event_count=retained_event_count,
        retained_failure_count=retained_failure_count,
        replayed_event_count=replayed_event_count,
        replayed_failure_count=replayed_failure_count,
    )
