"""Convert a JSON Schema into Gemini's ``responseSchema`` dialect.

Gemini constrains generation to a schema, which is the difference between
"ask for JSON and hope" and "the response cannot be the wrong shape". It is the
single most valuable thing available for getting a large validated object -- for
example a multi-part decomposition graph -- out of a model reliably.

But it accepts only a subset of OpenAPI 3.0, and Pydantic's
``model_json_schema()`` emits things it rejects outright with HTTP 400:

  * ``$defs`` / ``$ref``  -- every nested model is emitted by reference
  * ``additionalProperties``
  * ``title``, ``default``, ``$schema``, ``examples``

So references are inlined and unsupported keywords dropped. Two rules are
deliberate:

1. **A recursive schema raises rather than being silently truncated.** Inlining a
   cycle cannot terminate. Emitting a depth-limited approximation would hand the
   model a schema that does not describe the target type, and the failure would
   surface later as unexplained validation errors.
2. **Nothing is invented.** Unsupported keywords are dropped, never translated
   into an approximation that changes what is being asked for.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# Keywords Gemini's responseSchema understands. Anything else is dropped.
#
# Value constraints are KEPT. They are what stops the model returning output the
# host will reject: without `maxItems` on a string array, a 14-part graph was
# refused for a `requirement_terms` list of 63 against a limit of 16, and without
# `pattern` the model wrote `bore_diameter` where the contract requires
# `bore-diameter`. Telling the model the limit up front is far cheaper than
# rejecting its answer afterwards.
#
# Measured 2026-07-29, by bisecting the real plan schema against the live API:
# every one of these is accepted, EXCEPT `maxItems`/`minItems` on an array whose
# items are objects, which returns a bare `400 INVALID_ARGUMENT` naming no field.
# That single case is handled in `_convert` rather than by dropping the keyword
# everywhere -- an earlier blanket removal fixed the 400 and immediately caused
# the 63-item rejection above.
_SUPPORTED = frozenset(
    {
        "type",
        "format",
        "description",
        "nullable",
        "enum",
        "items",
        "properties",
        "required",
        "propertyOrdering",
        "anyOf",
        "minimum",
        "maximum",
        "minItems",
        "maxItems",
        "minLength",
        "maxLength",
        "pattern",
    }
)

# Array item-count bounds are rejected when the items are objects.
_ARRAY_COUNT_KEYWORDS = ("minItems", "maxItems")

# Item-count bounds are also capacity-limited, by TWO independent rules measured
# against the live API on 2026-07-29 by bisection:
#
#   per array   256 accepted, 500 rejected
#   cumulative  two arrays at 256 each (total 512) rejected, 200+200 accepted,
#               256+128 accepted -- so the ceiling is on the SUM, somewhere
#               between 400 and 511, not on any single field
#
# Both failures are a bare `400 INVALID_ARGUMENT` naming no field, so this cost
# an hour of bisection to establish and is recorded rather than re-derived.
#
# Clamped to a value low enough that the cumulative rule cannot be hit by a
# realistic schema: eight bounded arrays still total 512... so keep it well under.
# Clamping rather than dropping, because a TIGHTER bound cannot cause invalid
# output -- it can only under-constrain the upper range -- while dropping the
# bound loses the signal entirely, which is what produced a 63-item rejection
# earlier the same day. Pydantic remains the authority and still accepts the full
# declared range.
#
# Arrays of OBJECTS have their bound dropped instead (see below), and those are
# the ones that legitimately need to be long -- a 400-part decomposition is an
# object array. So this ceiling constrains only short scalar lists.
_MAX_ARRAY_COUNT_BOUND = 64


def _items_are_objects(items: object) -> bool:
    if not isinstance(items, Mapping):
        return False
    return items.get("type") == "object" or "properties" in items

_MAX_DEPTH = 64


class RecursiveSchemaError(ValueError):
    """A schema references itself, so it cannot be inlined for Gemini."""


def _resolve_ref(ref: str, defs: Mapping[str, Any]) -> Mapping[str, Any]:
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise ValueError(f"unsupported schema reference {ref!r}")
    name = ref[len(prefix) :]
    target = defs.get(name)
    if not isinstance(target, Mapping):
        raise ValueError(f"schema reference {ref!r} has no definition")
    return target


def _convert(
    node: Any,
    defs: Mapping[str, Any],
    seen: tuple[str, ...],
    depth: int,
) -> Any:
    if depth > _MAX_DEPTH:
        raise RecursiveSchemaError("schema nests deeper than Gemini can be given")
    if isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        return [_convert(item, defs, seen, depth + 1) for item in node]
    if not isinstance(node, Mapping):
        return node

    ref = node.get("$ref")
    if isinstance(ref, str):
        if ref in seen:
            raise RecursiveSchemaError(
                f"schema is recursive at {ref!r}; Gemini responseSchema cannot "
                "express a cycle, and a depth-limited approximation would not "
                "describe the target type"
            )
        target = _resolve_ref(ref, defs)
        # Sibling keywords alongside a $ref (e.g. a description) are preserved,
        # with the referenced definition supplying the shape.
        merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
        return _convert(merged, defs, seen + (ref,), depth + 1)

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key not in _SUPPORTED:
            continue
        if key == "properties" and isinstance(value, Mapping):
            out[key] = {
                name: _convert(sub, defs, seen, depth + 1) for name, sub in value.items()
            }
        elif key in ("items", "anyOf"):
            out[key] = _convert(value, defs, seen, depth + 1)
        else:
            out[key] = value

    # Pydantic expresses `X | None` as anyOf[X, null]. Gemini has no null type,
    # so collapse it to the non-null branch marked nullable. Without this the
    # model is handed a branch it cannot satisfy.
    any_of = out.get("anyOf")
    if isinstance(any_of, list):
        non_null = [b for b in any_of if not (isinstance(b, Mapping) and b.get("type") == "null")]
        if len(non_null) < len(any_of):
            if len(non_null) == 1 and isinstance(non_null[0], Mapping):
                collapsed = dict(non_null[0])
                collapsed["nullable"] = True
                for key in ("description",):
                    if key in out and key not in collapsed:
                        collapsed[key] = out[key]
                return collapsed
            out["anyOf"] = non_null
            out["nullable"] = True

    # An object with no declared properties is rejected. Drop the type so the
    # field is left unconstrained rather than described as an empty object.
    if out.get("type") == "object" and not out.get("properties"):
        out.pop("type", None)
        out.pop("required", None)

    # The one measured incompatibility: item-count bounds on an array of objects
    # are rejected with a 400 that names no field. Dropped only here. Pydantic
    # still enforces the bound after generation, so this loses validation on
    # nothing -- it only stops the model being told a limit it would otherwise
    # have respected.
    if out.get("type") == "array":
        if _items_are_objects(out.get("items")):
            for keyword in _ARRAY_COUNT_KEYWORDS:
                out.pop(keyword, None)
        else:
            for keyword in _ARRAY_COUNT_KEYWORDS:
                bound = out.get(keyword)
                if (
                    isinstance(bound, int)
                    and not isinstance(bound, bool)
                    and bound > _MAX_ARRAY_COUNT_BOUND
                ):
                    out[keyword] = _MAX_ARRAY_COUNT_BOUND

    return out


def _require_expressible_optionals(node: Any) -> None:
    """Require every property whose absence the model can state explicitly.

    A field the model may omit is a field it *will* omit. Measured repeatedly:
    ``ProposedNode.endpoint_keys`` defaults to ``[]`` and so appears optional, and
    the model returned interface nodes with ``relationship_type`` set and
    ``endpoint_keys`` missing -- rejected by the host every time. Four rounds of
    prompt instruction, up to a full worked example, did not change it, because a
    schema signal outweighs a prose one.

    Only properties with an unambiguous "empty" representation are promoted:
    arrays (``[]``) and nullable fields (``null``). A required non-nullable
    scalar with no natural empty value is left alone -- forcing one would make
    the model invent a value, which is worse than omission.
    """

    if not isinstance(node, dict):
        return
    properties = node.get("properties")
    if isinstance(properties, dict):
        required = list(node.get("required", []))
        for name, sub in properties.items():
            if name in required or not isinstance(sub, Mapping):
                continue
            if sub.get("type") == "array" or sub.get("nullable") is True:
                required.append(name)
        if required:
            node["required"] = required
        for sub in properties.values():
            _require_expressible_optionals(sub)
    items = node.get("items")
    if isinstance(items, dict):
        _require_expressible_optionals(items)
    any_of = node.get("anyOf")
    if isinstance(any_of, list):
        for branch in any_of:
            _require_expressible_optionals(branch)


def to_response_schema(
    json_schema: Mapping[str, Any],
    *,
    require_expressible_optionals: bool = True,
) -> dict[str, Any]:
    """Return a Gemini-acceptable ``responseSchema`` for *json_schema*.

    Raises ``RecursiveSchemaError`` for a self-referential schema, because such a
    schema cannot be expressed in this dialect and approximating it would be
    worse than refusing.
    """

    if not isinstance(json_schema, Mapping):
        raise TypeError("json_schema must be a mapping")
    defs = json_schema.get("$defs")
    definitions: Mapping[str, Any] = defs if isinstance(defs, Mapping) else {}
    converted = _convert(json_schema, definitions, (), 0)
    if not isinstance(converted, dict):
        raise ValueError("schema root must be an object")
    if "type" not in converted:
        converted["type"] = "object"
    if require_expressible_optionals:
        _require_expressible_optionals(converted)
    return converted


__all__ = ["RecursiveSchemaError", "to_response_schema"]
