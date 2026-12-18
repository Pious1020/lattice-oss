"""Versioned public contracts for the parametric CAD tool provider."""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

PROTOCOL_VERSION = 1
PROVIDER_ID = "lattice.parametric.cadquery"
TOOL_VERSION = "1.0.0"
MAX_ERROR_MESSAGE = 512
MAX_PROTOCOL_DEPTH = 16
MAX_PROTOCOL_ITEMS = 256
MAX_PROTOCOL_STRING = 4096


def bounded_error(
    code: str,
    message: object,
    *,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a JSON-safe error without tracebacks or unbounded exception text."""

    normalized = _safe_message(message)
    payload: dict[str, Any] = {"code": code, "message": normalized}
    if details:
        payload["details"] = {
            key[:80]: _bounded_json_value(value)
            for key, value in sorted(
                (
                    (key, value)
                    for key, value in details.items()
                    if isinstance(key, str)
                ),
                key=lambda item: item[0],
            )
        }
    return payload


def _safe_message(value: object) -> str:
    if isinstance(value, str):
        message = value
    elif isinstance(value, BaseException):
        safe_arguments = [
            argument
            for argument in value.args[:4]
            if isinstance(argument, (str, int, float, bool)) or argument is None
        ]
        message = " ".join(str(argument) for argument in safe_arguments)
        if not message:
            message = type(value).__name__
    elif isinstance(value, (int, float, bool)) or value is None:
        message = str(value)
    else:
        message = type(value).__name__
    return " ".join(message.split())[:MAX_ERROR_MESSAGE]


def _bounded_json_value(value: Any, *, depth: int = 0) -> Any:
    if depth >= MAX_PROTOCOL_DEPTH:
        return "depth_limit"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else "non_finite_number"
    if isinstance(value, str):
        return value[:MAX_PROTOCOL_STRING]
    if isinstance(value, Mapping):
        return {
            key[:80]: _bounded_json_value(item, depth=depth + 1)
            for key, item in list(
                sorted(
                    ((key, item) for key, item in value.items() if isinstance(key, str)),
                    key=lambda pair: pair[0],
                )
            )[:MAX_PROTOCOL_ITEMS]
        }
    if isinstance(value, (list, tuple)):
        return [
            _bounded_json_value(item, depth=depth + 1)
            for item in value[:MAX_PROTOCOL_ITEMS]
        ]
    return type(value).__name__
