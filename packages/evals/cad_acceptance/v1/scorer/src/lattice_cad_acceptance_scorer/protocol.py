"""Strict JSON protocol primitives and bounded public errors."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from pathlib import Path
from typing import Any

MAX_CONTROL_BYTES = 4 * 1024 * 1024
MAX_DIAGNOSTIC_CHARS = 320
SHA256_HEX_LENGTH = 64


class ScorerError(Exception):
    """Expected protocol, evidence, parsing, or oracle error."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.public_message = bounded_text(message)
        super().__init__(self.public_message)


def bounded_text(value: object, limit: int = MAX_DIAGNOSTIC_CHARS) -> str:
    text = " ".join(str(value).split())
    return text[:limit]


def canonical_json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def strict_json_loads(data: bytes, *, source: str) -> Any:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ScorerError("invalid_json", f"{source} is not UTF-8") from exc

    def reject_duplicate(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ScorerError("invalid_json", f"{source} contains duplicate key {key!r}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ScorerError("invalid_json", f"{source} contains non-finite number {value}")

    try:
        value = json.loads(
            text,
            object_pairs_hook=reject_duplicate,
            parse_constant=reject_constant,
        )
    except ScorerError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ScorerError("invalid_json", f"{source} is not strict JSON") from exc
    validate_json_value(value, source=source)
    return value


def validate_json_value(value: Any, *, source: str, depth: int = 0) -> None:
    if depth > 64:
        raise ScorerError("invalid_json", f"{source} exceeds JSON nesting limit")
    if isinstance(value, dict):
        if len(value) > 20_000:
            raise ScorerError("invalid_json", f"{source} has too many object fields")
        for key, child in value.items():
            if not isinstance(key, str):
                raise ScorerError("invalid_json", f"{source} has a non-string object key")
            validate_json_value(child, source=source, depth=depth + 1)
    elif isinstance(value, list):
        if len(value) > 100_000:
            raise ScorerError("invalid_json", f"{source} has too many array items")
        for child in value:
            validate_json_value(child, source=source, depth=depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ScorerError("invalid_json", f"{source} contains a non-finite number")
    elif value is not None and not isinstance(value, (str, int, float, bool)):
        raise ScorerError("invalid_json", f"{source} contains unsupported JSON value")


def read_control_file(path_value: str, *, expected_sha256: str | None, source: str) -> bytes:
    path = Path(path_value)
    if not path.is_absolute():
        raise ScorerError("invalid_path", f"{source} path must be absolute")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ScorerError("control_file_unreadable", f"cannot open {source}") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise ScorerError("invalid_path", f"{source} must be a regular file")
        if before.st_size > MAX_CONTROL_BYTES:
            raise ScorerError("control_file_too_large", f"{source} exceeds size limit")
        chunks: list[bytes] = []
        remaining = MAX_CONTROL_BYTES + 1
        while remaining:
            chunk = os.read(fd, min(remaining, 64 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        after = os.fstat(fd)
        if _identity(before) != _identity(after) or len(data) != before.st_size:
            raise ScorerError("control_file_changed", f"{source} changed while being read")
    finally:
        os.close(fd)
    if expected_sha256 is not None:
        require_sha256(expected_sha256, field=f"{source}_sha256")
        if sha256_bytes(data) != expected_sha256:
            raise ScorerError("control_hash_mismatch", f"{source} SHA-256 does not match request")
    return data


def require_object(value: Any, *, source: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ScorerError("invalid_schema", f"{source} must be an object")
    return value


def require_exact_keys(value: dict[str, Any], expected: set[str], *, source: str) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ScorerError(
            "invalid_schema",
            f"{source} keys differ; missing={missing}, extra={extra}",
        )


def require_string(value: Any, *, field: str, max_length: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise ScorerError("invalid_schema", f"{field} must be a non-empty bounded string")
    if any(ord(character) < 32 for character in value):
        raise ScorerError("invalid_schema", f"{field} contains a control character")
    return value


def require_sha256(value: Any, *, field: str) -> str:
    text = require_string(value, field=field, max_length=SHA256_HEX_LENGTH)
    if len(text) != SHA256_HEX_LENGTH or any(char not in "0123456789abcdef" for char in text):
        raise ScorerError("invalid_schema", f"{field} must be lowercase SHA-256 hex")
    return text


def _identity(info: os.stat_result) -> tuple[int, int, int, int, int]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)
