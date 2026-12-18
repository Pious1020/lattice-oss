"""Extract generator-authored construction-witness locators from CAD source."""

from __future__ import annotations

import ast
import json
from collections.abc import Mapping, Sequence
from typing import Any


WITNESS_SOURCE_MARKER = "LATTICE_CONSTRUCTION_WITNESSES_V1"
_MAX_DECLARATION_BYTES = 256 * 1024
_MAX_WITNESSES = 128


class ConstructionWitnessDeclarationError(ValueError):
    """A marked source module contains malformed witness declarations."""


def _source_tree(source: str) -> ast.Module:
    if not isinstance(source, str):
        raise TypeError("generated CAD source must be text")
    try:
        return ast.parse(source, mode="exec")
    except (SyntaxError, ValueError) as exc:
        raise ConstructionWitnessDeclarationError(
            "generated CAD source could not be parsed for witness declarations"
        ) from exc


def _marked_docstring(tree: ast.Module) -> tuple[ast.Expr, str] | None:
    if not tree.body:
        return None
    statement = tree.body[0]
    if (
        not isinstance(statement, ast.Expr)
        or not isinstance(statement.value, ast.Constant)
        or not isinstance(statement.value.value, str)
    ):
        return None
    docstring = statement.value.value
    marker, _, _ = docstring.partition("\n")
    if marker != WITNESS_SOURCE_MARKER:
        return None
    return statement, docstring


def extract_construction_witnesses(source: str) -> tuple[dict[str, Any], ...]:
    """Return locator declarations from the module docstring, or none if absent.

    The marked payload deliberately contains only witness geometry. Artifact and
    construction-record bindings are added by the publication host after both
    artifacts exist. Unmarked module docstrings remain ordinary recipe prose.
    """

    marked = _marked_docstring(_source_tree(source))
    if marked is None:
        return ()
    _, docstring = marked
    _, separator, encoded = docstring.partition("\n")
    if not separator or not encoded.strip():
        raise ConstructionWitnessDeclarationError("construction witness marker has no JSON payload")
    if len(encoded.encode("utf-8")) > _MAX_DECLARATION_BYTES:
        raise ConstructionWitnessDeclarationError(
            "construction witness declarations exceed their byte bound"
        )
    try:
        payload = json.loads(encoded)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ConstructionWitnessDeclarationError(
            "construction witness declarations are not valid JSON"
        ) from exc
    if not isinstance(payload, Mapping) or set(payload) != {"witnesses"}:
        raise ConstructionWitnessDeclarationError(
            "construction witness declaration fields do not match the source contract"
        )
    raw_witnesses = payload.get("witnesses")
    if not isinstance(raw_witnesses, Sequence) or isinstance(
        raw_witnesses, (str, bytes, bytearray)
    ):
        raise ConstructionWitnessDeclarationError(
            "construction witness `witnesses` field must be a JSON array"
        )
    if not raw_witnesses:
        raise ConstructionWitnessDeclarationError(
            "construction witness `witnesses` array is empty; omit the marked "
            "docstring when no supported locator exists"
        )
    if len(raw_witnesses) > _MAX_WITNESSES:
        raise ConstructionWitnessDeclarationError(
            f"construction witness declarations exceed the {_MAX_WITNESSES}-witness bound"
        )
    witnesses: list[dict[str, Any]] = []
    for item in raw_witnesses:
        if not isinstance(item, Mapping):
            raise ConstructionWitnessDeclarationError(
                "each construction witness declaration must be an object"
            )
        witness = dict(item)
        try:
            json.dumps(
                witness,
                allow_nan=False,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise ConstructionWitnessDeclarationError(
                "construction witness declaration is not canonical JSON data"
            ) from exc
        witnesses.append(witness)
    return tuple(witnesses)


def construction_source_without_witnesses(source: str) -> str:
    """Replace the inert declaration so the construction record stays separate."""

    marked = _marked_docstring(_source_tree(source))
    if marked is None:
        return source
    statement, _ = marked
    if statement.end_lineno is None or statement.end_col_offset is None:
        raise ConstructionWitnessDeclarationError(
            "construction witness declaration has no bounded source span"
        )
    encoded = source.encode("utf-8")
    lines = encoded.splitlines(keepends=True)
    start = sum(len(line) for line in lines[: statement.lineno - 1]) + statement.col_offset
    end = sum(len(line) for line in lines[: statement.end_lineno - 1]) + statement.end_col_offset
    try:
        return (encoded[:start] + b'""' + encoded[end:]).decode("utf-8")
    except UnicodeDecodeError as exc:  # pragma: no cover - AST offsets should preserve UTF-8
        raise ConstructionWitnessDeclarationError(
            "construction witness declaration source span is invalid"
        ) from exc


__all__ = [
    "ConstructionWitnessDeclarationError",
    "WITNESS_SOURCE_MARKER",
    "construction_source_without_witnesses",
    "extract_construction_witnesses",
]
