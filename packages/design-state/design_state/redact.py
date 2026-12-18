"""Redaction logic for Lattice design state entities."""

import copy
import json
import re
from typing import Any, Iterable
from pydantic import BaseModel

DEFAULT_PATTERNS = [
    re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"),
    re.compile(r"sk-[A-Za-z0-9]{10,}"),
    re.compile(r"xoxb-[A-Za-z0-9-]+"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]


def _redact_string(s: str, compiled_patterns: list[re.Pattern]) -> str:
    """Redacts emails and API keys from a string, parsing JSON if applicable."""
    # Attempt to parse as JSON if it looks like a JSON container (object or array)
    stripped = s.strip()
    if (stripped.startswith("{") and stripped.endswith("}")) or (
        stripped.startswith("[") and stripped.endswith("]")
    ):
        try:
            parsed = json.loads(s)
            if isinstance(parsed, (dict, list)):
                redacted_parsed = _redact_value(parsed, compiled_patterns)
                return json.dumps(redacted_parsed)
        except Exception:
            pass

    # Fallback to regex replacement
    redacted = s
    for pat in compiled_patterns:
        redacted = pat.sub("[redacted]", redacted)
    return redacted


def _redact_value(val: Any, compiled_patterns: list[re.Pattern]) -> Any:
    """Recursively traverses and redacts a value."""
    if isinstance(val, str):
        return _redact_string(val, compiled_patterns)
    elif isinstance(val, dict):
        return {k: _redact_value(v, compiled_patterns) for k, v in val.items()}
    elif isinstance(val, list):
        return [_redact_value(v, compiled_patterns) for v in val]
    elif isinstance(val, tuple):
        return tuple(_redact_value(v, compiled_patterns) for v in val)
    else:
        return val


def redact_entities(entities: Iterable[Any], patterns: Iterable[Any] | None = None) -> list[Any]:
    """Deep-copies entities and redacts emails and API-key-looking strings.

    Non-string fields are left untouched.
    If the string field contains serialized JSON dumps, it parses, redacts, and re-dumps them.
    """
    if patterns is not None:
        compiled_patterns = [
            re.compile(p) if isinstance(p, str) else p for p in patterns
        ]
    else:
        compiled_patterns = DEFAULT_PATTERNS

    redacted_list = []
    for entity in entities:
        if isinstance(entity, BaseModel):
            # Convert to dictionary, redact, and re-validate/re-parse into the same class
            entity_dict = entity.model_dump()
            redacted_dict = _redact_value(entity_dict, compiled_patterns)
            redacted_list.append(type(entity).model_validate(redacted_dict))
        elif isinstance(entity, dict):
            # Recursively redact dictionary
            redacted_list.append(_redact_value(copy.deepcopy(entity), compiled_patterns))
        else:
            # Deep-copy and recursively redact any other types
            redacted_list.append(_redact_value(copy.deepcopy(entity), compiled_patterns))

    return redacted_list
