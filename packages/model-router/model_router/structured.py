"""Structured JSON output from model completions.

complete_json() drives a model.complete() call, extracts the last JSON object
from the response (handles ```json fences), validates against a minimal JSON-
schema subset (type / required / enum / properties), and re-prompts with the
validation error on failure. Raises StructuredOutputError after retries.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .guard import assert_clean
from .router import normalize_completion


class StructuredOutputError(ValueError):
    """Raised when JSON output cannot be obtained after retries."""


# ---------------------------------------------------------------------------
# Minimal JSON-schema validator (type / required / enum / properties only)
# ---------------------------------------------------------------------------

_TYPE_MAP: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}


def _validate(value: Any, schema: dict, path: str = "") -> list[str]:
    """Return a list of human-readable validation errors (empty = valid)."""
    errors: list[str] = []
    loc = path or "<root>"

    # type check
    if "type" in schema:
        expected = schema["type"]
        py_type = _TYPE_MAP.get(expected)
        if py_type is None:
            errors.append(f"{loc}: unknown schema type '{expected}'")
        elif not isinstance(value, py_type):
            errors.append(
                f"{loc}: expected {expected}, got {type(value).__name__}"
            )

    # enum
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{loc}: {value!r} not in enum {schema['enum']!r}")

    # properties + required (only when value is a dict)
    if isinstance(value, dict):
        if "required" in schema:
            for key in schema["required"]:
                if key not in value:
                    errors.append(f"{loc}: missing required field '{key}'")

        if "properties" in schema:
            for prop, sub_schema in schema["properties"].items():
                if prop in value:
                    errors.extend(_validate(value[prop], sub_schema, f"{loc}.{prop}"))

    # array items validation
    if isinstance(value, list) and "items" in schema:
        for idx, item in enumerate(value):
            errors.extend(_validate(item, schema["items"], f"{loc}[{idx}]"))

    return errors


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_DECODER = json.JSONDecoder()


def _scan_json_objects(text: str) -> list[Any]:
    """Return all top-level JSON objects/arrays found anywhere in *text*."""
    results: list[Any] = []
    idx = 0
    length = len(text)
    while idx < length:
        # skip whitespace
        while idx < length and text[idx] in " \t\n\r":
            idx += 1
        if idx >= length:
            break
        if text[idx] in "{[":
            try:
                value, end_idx = _DECODER.raw_decode(text, idx)
                results.append(value)
                idx = end_idx
                continue
            except json.JSONDecodeError:
                pass
        idx += 1
    return results


def _extract_json(text: str) -> Any:
    """Return the last JSON object found in *text* (fenced or bare)."""
    # 1. Try fenced blocks first (last fenced block wins)
    fenced_blocks = _JSON_FENCE_RE.findall(text)
    for raw in reversed(fenced_blocks):
        try:
            return json.loads(raw.strip())
        except json.JSONDecodeError:
            pass

    # 2. Fall back to scanning all bare JSON objects in text; return last
    objects = _scan_json_objects(text)
    if objects:
        return objects[-1]

    raise ValueError("No valid JSON object found in model output.")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def complete_json(model: Any, prompt: str, schema: dict, max_retries: int = 2) -> dict:
    """Call *model*.complete() and return a validated dict matching *schema*.

    Parameters
    ----------
    model:
        Any object with a ``complete(prompt, max_tokens) -> (text, in_tok, out_tok)``
        method (compatible with ``Model`` protocol in router.py).
    prompt:
        The user/system prompt to send.
    schema:
        A JSON-schema-like dict supporting ``type``, ``required``, ``enum``,
        and ``properties``.
    max_retries:
        Number of re-prompt attempts after the first failure (total attempts =
        max_retries + 1).

    Returns
    -------
    dict
        Validated JSON object.

    Raises
    ------
    StructuredOutputError
        When the model fails to produce valid JSON after all attempts.
    """
    current_prompt = prompt
    last_error: str = ""

    # A provider that can constrain generation to the schema is used that way.
    # Scraping JSON out of free-form prose is what made a large object fail with
    # "no valid JSON object found" and "expected object, got list" -- the model
    # was free to answer in any shape. The 2,048-token text budget below is also
    # too small for a large constrained object once thinking tokens are charged
    # against it, so the structured path carries its own larger default.
    structured = getattr(model, "structured_output_version", None)
    complete_structured: Any = getattr(model, "complete_structured", None)
    use_structured = structured == 1 and callable(complete_structured)

    for attempt in range(max_retries + 1):
        assert_clean(current_prompt)
        if use_structured:
            text, _in_tok, _out_tok, _cache_read_tokens = normalize_completion(
                complete_structured(current_prompt, schema)
            )
        else:
            text, _in_tok, _out_tok, _cache_read_tokens = normalize_completion(
                model.complete(current_prompt, max_tokens=2048)
            )

        try:
            parsed = _extract_json(text)
        except ValueError as exc:
            last_error = str(exc)
        else:
            validation_errors = _validate(parsed, schema)
            if not validation_errors:
                return parsed  # type: ignore[return-value]
            last_error = "; ".join(validation_errors)

        if attempt < max_retries:
            current_prompt = (
                f"{current_prompt}\n\n"
                f"[RETRY {attempt + 1}] Previous response was invalid: {last_error}. "
                "Please respond with a single valid JSON object matching the schema."
            )

    raise StructuredOutputError(
        f"Model failed to produce valid structured output after "
        f"{max_retries + 1} attempt(s). Last error: {last_error}"
    )
