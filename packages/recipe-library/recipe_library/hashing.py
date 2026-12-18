"""Canonical bytes and hashes used by the recipe store and proof bindings."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel


class CanonicalJSONError(ValueError):
    """JSON is ambiguous, non-canonical, or outside the supported value set."""


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CanonicalJSONError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def canonical_json_bytes(value: Any) -> bytes:
    """Return one stable UTF-8 representation with no NaN or insignificant space."""

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise CanonicalJSONError("value is not canonical JSON") from exc
    return encoded.encode("utf-8")


def decode_canonical_json(payload: bytes, *, require_object: bool = True) -> Any:
    """Decode exact canonical JSON, rejecting duplicate keys and alternate encodings."""

    try:
        text = payload.decode("utf-8")
        value = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=lambda token: (_ for _ in ()).throw(
                CanonicalJSONError(f"non-finite number {token!r}")
            ),
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CanonicalJSONError("payload is not valid UTF-8 JSON") from exc
    if require_object and not isinstance(value, Mapping):
        raise CanonicalJSONError("payload must be a JSON object")
    if canonical_json_bytes(value) != payload:
        raise CanonicalJSONError("payload is not in exact canonical JSON form")
    return value


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def model_sha256(model: BaseModel) -> str:
    return sha256_bytes(canonical_json_bytes(model))
