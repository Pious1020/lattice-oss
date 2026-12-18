"""Small fail-closed validator for the provider's published schema subset.

The provider does not need a general JSON Schema engine.  It uses a deliberately
small, deterministic subset and validates it before both dry runs and geometry
execution so the descriptor cannot promise a stronger contract than execution.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .contracts import MAX_PROTOCOL_DEPTH, MAX_PROTOCOL_ITEMS, MAX_PROTOCOL_STRING


class SchemaValidationError(ValueError):
    def __init__(self, message: str, *, path: str) -> None:
        self.path = path
        super().__init__(message)


def validate_schema(value: Any, schema: Mapping[str, Any], *, path: str = "call") -> None:
    _validate(value, schema, path=path, depth=0)


def _fail(message: str, *, path: str) -> None:
    raise SchemaValidationError(message, path=path)


def _validate(
    value: Any,
    schema: Mapping[str, Any],
    *,
    path: str,
    depth: int,
) -> None:
    if depth > MAX_PROTOCOL_DEPTH:
        _fail("protocol value exceeds maximum nesting depth", path=path)

    if "const" in schema and value != schema["const"]:
        _fail("value does not match the required constant", path=path)
    if "enum" in schema and value not in schema["enum"]:
        _fail("value is not one of the allowed values", path=path)

    expected_type = schema.get("type")
    if expected_type is not None:
        allowed = [expected_type] if isinstance(expected_type, str) else list(expected_type)
        if not any(_matches_type(value, candidate) for candidate in allowed):
            _fail(f"value must have JSON type {' or '.join(allowed)}", path=path)

    if isinstance(value, Mapping):
        _validate_object(value, schema, path=path, depth=depth)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        _validate_array(value, schema, path=path, depth=depth)
    elif isinstance(value, str):
        _validate_string(value, schema, path=path)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        _validate_number(value, schema, path=path)

    if "oneOf" in schema:
        matches = 0
        failures: list[SchemaValidationError] = []
        for branch in schema["oneOf"]:
            try:
                _validate(value, branch, path=path, depth=depth + 1)
            except SchemaValidationError as exc:
                failures.append(exc)
                continue
            matches += 1
        if matches != 1:
            if matches == 0 and failures:
                most_specific = max(
                    failures,
                    key=lambda failure: (failure.path.count(".") + failure.path.count("["), len(failure.path)),
                )
                raise SchemaValidationError(str(most_specific), path=most_specific.path)
            _fail("value must match exactly one schema branch", path=path)

    for branch in schema.get("allOf", ()):
        _validate(value, branch, path=path, depth=depth + 1)


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return type(value) is bool
    if expected == "integer":
        return type(value) is int
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, (list, tuple))
    if expected == "object":
        return isinstance(value, Mapping)
    return False


def _validate_object(
    value: Mapping[Any, Any],
    schema: Mapping[str, Any],
    *,
    path: str,
    depth: int,
) -> None:
    if len(value) > MAX_PROTOCOL_ITEMS:
        _fail("object contains too many fields", path=path)
    if any(not isinstance(key, str) for key in value):
        _fail("object keys must be strings", path=path)
    properties = schema.get("properties", {})
    required = schema.get("required", ())
    for field in required:
        if field not in value:
            _fail(f"object is missing required field {field!r}", path=f"{path}.{field}")
    if schema.get("additionalProperties") is False:
        unknown = sorted(set(value) - set(properties))
        if unknown:
            _fail("object contains an unsupported field", path=f"{path}.{unknown[0]}")
    for key, item in value.items():
        child_schema = properties.get(key)
        if isinstance(child_schema, Mapping):
            _validate(item, child_schema, path=f"{path}.{key}", depth=depth + 1)
        else:
            _validate(item, {}, path=f"{path}.{key}", depth=depth + 1)


def _validate_array(
    value: Sequence[Any],
    schema: Mapping[str, Any],
    *,
    path: str,
    depth: int,
) -> None:
    maximum = min(int(schema.get("maxItems", MAX_PROTOCOL_ITEMS)), MAX_PROTOCOL_ITEMS)
    minimum = int(schema.get("minItems", 0))
    if len(value) < minimum:
        _fail(f"array must contain at least {minimum} items", path=path)
    if len(value) > maximum:
        _fail(f"array must contain at most {maximum} items", path=path)
    prefix = schema.get("prefixItems", ())
    item_schema = schema.get("items")
    for index, item in enumerate(value):
        if index < len(prefix):
            child_schema = prefix[index]
        else:
            child_schema = item_schema
        if isinstance(child_schema, Mapping):
            _validate(item, child_schema, path=f"{path}[{index}]", depth=depth + 1)
        else:
            _validate(item, {}, path=f"{path}[{index}]", depth=depth + 1)


def _validate_string(value: str, schema: Mapping[str, Any], *, path: str) -> None:
    maximum = min(int(schema.get("maxLength", MAX_PROTOCOL_STRING)), MAX_PROTOCOL_STRING)
    minimum = int(schema.get("minLength", 0))
    if len(value) < minimum:
        _fail(f"string must have at least {minimum} characters", path=path)
    if len(value) > maximum:
        _fail(f"string must have at most {maximum} characters", path=path)
    pattern = schema.get("pattern")
    if isinstance(pattern, str) and re.fullmatch(pattern, value) is None:
        _fail("string does not match the required pattern", path=path)


def _validate_number(value: int | float, schema: Mapping[str, Any], *, path: str) -> None:
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        _fail("number cannot be represented within protocol bounds", path=path)
    if not math.isfinite(number):
        _fail("number must be finite", path=path)
    if "minimum" in schema and number < float(schema["minimum"]):
        _fail("number is below the minimum", path=path)
    if "exclusiveMinimum" in schema and number <= float(schema["exclusiveMinimum"]):
        _fail("number is not greater than the exclusive minimum", path=path)
    if "maximum" in schema and number > float(schema["maximum"]):
        _fail("number exceeds the maximum", path=path)
    if "exclusiveMaximum" in schema and number >= float(schema["exclusiveMaximum"]):
        _fail("number is not below the exclusive maximum", path=path)


__all__ = ["SchemaValidationError", "validate_schema"]
