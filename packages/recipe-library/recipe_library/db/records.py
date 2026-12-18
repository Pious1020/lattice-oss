"""Canonical record encoding and normalized SQLite projection helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..hashing import canonical_json_bytes, decode_canonical_json, sha256_bytes
from ..schema import RecipeRecord
from ..store import MAX_RECORD_BYTES
from .errors import DatabaseCorruptionError


@dataclass(frozen=True)
class EncodedRecord:
    payload: bytes
    sha256: str


def encode_record(record: RecipeRecord) -> EncodedRecord:
    """Encode one immutable record using the package's canonical JSON contract."""

    payload = canonical_json_bytes(record)
    if len(payload) > MAX_RECORD_BYTES:
        raise ValueError("canonical recipe record exceeds the database byte bound")
    return EncodedRecord(payload=payload, sha256=sha256_bytes(payload))


def decode_record(
    payload: bytes | bytearray | memoryview,
    *,
    expected_sha256: str,
    expected_recipe_id: str,
) -> RecipeRecord:
    """Fail softly when persisted bytes do not reproduce the exact domain record."""

    exact = bytes(payload)
    if not exact or len(exact) > MAX_RECORD_BYTES:
        raise DatabaseCorruptionError("canonical recipe payload is empty or over its byte bound")
    if sha256_bytes(exact) != expected_sha256:
        raise DatabaseCorruptionError("canonical recipe payload hash does not match its row")
    try:
        decode_canonical_json(exact)
        record = RecipeRecord.model_validate_json(exact)
    except ValueError as exc:
        raise DatabaseCorruptionError("canonical recipe payload failed schema validation") from exc
    if record.recipe_id != expected_recipe_id:
        raise DatabaseCorruptionError("canonical recipe payload belongs to another recipe ID")
    if encode_record(record).payload != exact:
        raise DatabaseCorruptionError("canonical recipe payload does not round-trip exactly")
    return record


def compatibility_rows(record: RecipeRecord) -> tuple[tuple[str, str, str], ...]:
    rows = [
        (record.recipe_id, "interface", token)
        for token in record.compatibility.interface_kinds
    ]
    rows.extend(
        (record.recipe_id, "feature", token) for token in record.compatibility.features
    )
    rows.extend(
        (record.recipe_id, "process", token) for token in record.compatibility.processes
    )
    return tuple(sorted(rows))


def parameter_rows(record: RecipeRecord) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        (
            record.recipe_id,
            ordinal,
            parameter.key,
            parameter.kind,
            int(parameter.required),
            canonical_json_bytes(parameter),
        )
        for ordinal, parameter in enumerate(record.parameters)
    )


def output_rows(record: RecipeRecord) -> tuple[tuple[str, int, str], ...]:
    return tuple(
        (record.recipe_id, ordinal, output.kind)
        for ordinal, output in enumerate(record.expected_outputs)
    )


def rejection_rows(record: RecipeRecord) -> tuple[tuple[str, str], ...]:
    return tuple((record.recipe_id, reason) for reason in record.rejection_reasons)


VALIDATION_COLUMNS = (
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
)


def validation_rows(record: RecipeRecord) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(str(getattr(validation, column)) for column in VALIDATION_COLUMNS)
        for validation in record.validation_history
    )


def last_pass_at_utc(record: RecipeRecord) -> str | None:
    if not record.validation_history:
        return None
    return max(validation.measured_at_utc for validation in record.validation_history)
