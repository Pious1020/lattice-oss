"""Dependency-free canonical JSON helpers for immutable evidence records."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import fields, is_dataclass
from enum import Enum


class CanonicalValueError(ValueError):
    """Raised when a value cannot be represented by the v1 canonical JSON contract."""


class FrozenJsonObject(Mapping[str, object]):
    """A recursively immutable JSON object with deterministic key order."""

    __slots__ = ("_items",)

    def __init__(self, value: Mapping[str, object] | None = None) -> None:
        items: list[tuple[str, object]] = []
        for key, item in (value or {}).items():
            if not isinstance(key, str):
                raise CanonicalValueError("JSON object keys must be strings")
            items.append((key, freeze_json(item)))
        object.__setattr__(self, "_items", tuple(sorted(items)))

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("FrozenJsonObject is immutable")

    def __getitem__(self, key: str) -> object:
        for candidate, value in self._items:
            if candidate == key:
                return value
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return (key for key, _ in self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __hash__(self) -> int:
        return hash(self._items)

    def __repr__(self) -> str:
        return f"FrozenJsonObject({dict(self._items)!r})"


def freeze_json(value: object) -> object:
    """Return a recursively immutable, finite JSON value.

    Lists become tuples and objects become :class:`FrozenJsonObject`. Bytes,
    sets, non-string mapping keys, NaN, and infinities are rejected instead of
    being silently coerced into a lossy representation.
    """

    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalValueError("JSON numbers must be finite")
        return 0.0 if value == 0.0 else value
    if isinstance(value, Mapping):
        return FrozenJsonObject(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return tuple(freeze_json(item) for item in value)
    raise CanonicalValueError(f"unsupported JSON value type: {type(value).__name__}")


def thaw_json(value: object) -> object:
    """Convert a frozen JSON value into ordinary JSON-compatible containers."""

    if isinstance(value, FrozenJsonObject):
        return {key: thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw_json(item) for item in value]
    return value


def to_primitive(value: object) -> object:
    """Convert supported schema objects into canonical JSON primitives."""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, FrozenJsonObject):
        return {key: to_primitive(item) for key, item in value.items()}
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: to_primitive(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise CanonicalValueError("canonical mapping keys must be strings")
        return {key: to_primitive(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [to_primitive(item) for item in value]
    return thaw_json(freeze_json(value))


def canonical_json_bytes(value: object) -> bytes:
    """Serialize a schema object with the stable v1 canonical JSON profile."""

    primitive = to_primitive(value)
    return json.dumps(
        primitive,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def canonical_json(value: object) -> str:
    """Return canonical UTF-8 JSON as text."""

    return canonical_json_bytes(value).decode("utf-8")


def digest_sha256(value: object) -> str:
    """Hash the canonical serialization of a schema object."""

    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()
