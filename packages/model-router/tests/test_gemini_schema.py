"""Tests for model_router.gemini_schema.

Gemini's ``responseSchema`` accepts a subset of OpenAPI 3.0, and Pydantic emits
several things it rejects with a bare ``400 INVALID_ARGUMENT`` that names no
field. These tests pin the conversion so a schema regression is caught here
rather than as an unexplained 400 at run time.
"""

from __future__ import annotations

import json

import pytest

from model_router.gemini_schema import RecursiveSchemaError, to_response_schema


def test_refs_are_inlined():
    schema = {
        "type": "object",
        "properties": {"node": {"$ref": "#/$defs/Node"}},
        "required": ["node"],
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            }
        },
    }
    out = to_response_schema(schema)
    assert out["properties"]["node"]["properties"]["key"] == {"type": "string"}
    assert "$defs" not in json.dumps(out)
    assert "$ref" not in json.dumps(out)


def test_refs_inside_array_items_are_inlined():
    schema = {
        "type": "object",
        "properties": {"nodes": {"type": "array", "items": {"$ref": "#/$defs/N"}}},
        "$defs": {"N": {"type": "object", "properties": {"a": {"type": "string"}}}},
    }
    out = to_response_schema(schema)
    assert out["properties"]["nodes"]["items"]["properties"]["a"] == {"type": "string"}


@pytest.mark.parametrize(
    "keyword",
    ["title", "additionalProperties", "default", "$schema", "examples"],
)
def test_unsupported_structural_keywords_are_dropped(keyword):
    schema = {
        "type": "object",
        keyword: "whatever",
        "properties": {"a": {"type": "string", keyword: "whatever"}},
    }
    out = to_response_schema(schema)
    assert keyword not in out
    assert keyword not in out["properties"]["a"]


@pytest.mark.parametrize(
    "keyword",
    ["maxLength", "minLength", "pattern", "minimum", "maximum", "maxItems", "minItems"],
)
def test_value_constraints_on_scalars_are_kept(keyword):
    """Constraints are what stop the model producing rejected output.

    A 14-part graph was refused for a `requirement_terms` list of 63 against a
    limit of 16 because this keyword had been stripped. Telling the model the
    bound is far cheaper than rejecting its answer afterwards.
    """

    schema = {
        "type": "object",
        "properties": {"a": {"type": "array", "items": {"type": "string"}, keyword: 3}},
    }
    out = to_response_schema(schema)
    assert out["properties"]["a"][keyword] == 3


@pytest.mark.parametrize("keyword", ["maxItems", "minItems"])
def test_item_counts_are_dropped_only_for_arrays_of_objects(keyword):
    """The one measured incompatibility, scoped as narrowly as it really is.

    Gemini rejects an item-count bound on an array of objects with a bare 400
    naming no field, but accepts it on an array of scalars. An earlier blanket
    removal fixed the 400 and immediately caused the 63-item rejection above.
    """

    of_objects = {
        "type": "object",
        "properties": {
            "a": {
                "type": "array",
                "items": {"type": "object", "properties": {"k": {"type": "string"}}},
                keyword: 5,
            }
        },
    }
    assert keyword not in to_response_schema(of_objects)["properties"]["a"]

    of_scalars = {
        "type": "object",
        "properties": {"a": {"type": "array", "items": {"type": "string"}, keyword: 5}},
    }
    assert to_response_schema(of_scalars)["properties"]["a"][keyword] == 5


def test_optional_field_becomes_nullable_not_a_null_branch():
    # Pydantic writes `str | None` as anyOf[str, null]. Gemini has no null type,
    # so a literal null branch is a branch the model cannot satisfy.
    schema = {
        "type": "object",
        "properties": {
            "parent": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
    }
    out = to_response_schema(schema)
    assert out["properties"]["parent"] == {"type": "string", "nullable": True}


def test_multi_branch_optional_keeps_anyof_and_marks_nullable():
    schema = {
        "type": "object",
        "properties": {
            "v": {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
        },
    }
    out = to_response_schema(schema)
    assert out["properties"]["v"]["nullable"] is True
    assert {"type": "null"} not in out["properties"]["v"]["anyOf"]
    assert len(out["properties"]["v"]["anyOf"]) == 2


def test_enum_and_description_survive():
    schema = {
        "type": "object",
        "description": "a thing",
        "properties": {"k": {"type": "string", "enum": ["a", "b"], "description": "d"}},
        "required": ["k"],
    }
    out = to_response_schema(schema)
    assert out["description"] == "a thing"
    assert out["properties"]["k"]["enum"] == ["a", "b"]
    assert out["properties"]["k"]["description"] == "d"
    assert out["required"] == ["k"]


def test_propertyless_object_is_left_unconstrained():
    # Gemini rejects an object with no declared properties. Leaving the field
    # unconstrained is honest; describing it as an empty object is not.
    schema = {"type": "object", "properties": {"meta": {"type": "object"}}}
    out = to_response_schema(schema)
    assert "type" not in out["properties"]["meta"]


def test_recursive_schema_raises_rather_than_being_truncated():
    """A cycle cannot be inlined, and a depth-limited approximation would lie.

    Emitting a truncated version would hand the model a schema that does not
    describe the target type, and the damage would surface later as unexplained
    validation failures rather than here as a clear refusal.
    """

    schema = {
        "type": "object",
        "properties": {"child": {"$ref": "#/$defs/Node"}},
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"child": {"$ref": "#/$defs/Node"}},
            }
        },
    }
    with pytest.raises(RecursiveSchemaError):
        to_response_schema(schema)


def test_unresolvable_reference_is_an_error():
    with pytest.raises(ValueError):
        to_response_schema(
            {"type": "object", "properties": {"a": {"$ref": "#/$defs/Missing"}}}
        )


def test_root_gets_an_object_type_when_absent():
    assert to_response_schema({"properties": {"a": {"type": "string"}}})["type"] == "object"


def test_non_mapping_input_is_rejected():
    with pytest.raises(TypeError):
        to_response_schema(["not", "a", "schema"])  # type: ignore[arg-type]


def test_the_real_plan_schema_converts_and_is_ref_free():
    """The schema this exists for.

    ``UniversalPlanProposal`` is the multi-part decomposition contract; if this
    cannot be converted, schema-constrained planning is unavailable and the
    planner falls back to scraping JSON out of prose.
    """

    from design_planner.universal_planner import UniversalPlanProposal

    out = to_response_schema(UniversalPlanProposal.model_json_schema())
    text = json.dumps(out)
    assert "$ref" not in text
    assert "$defs" not in text
    assert "additionalProperties" not in text
    # requirement_terms is an array of strings, so its bound is kept -- that is
    # what stops the model returning 63 terms where 16 are allowed.
    assert out["properties"]["nodes"]["items"]["properties"]["requirement_terms"][
        "maxItems"
    ]
    # dimension_assignments is an array of objects, so its bound is dropped.
    assert "maxItems" not in out["properties"]["dimension_assignments"]
    assert out["type"] == "object"
    assert out["properties"]["nodes"]["items"]["properties"]["node_type"]["type"] == "string"


# ---- required-optionals: the fix prose could not achieve --------------------


def test_arrays_and_nullables_are_promoted_to_required():
    """A field the model may omit is a field it will omit.

    `ProposedNode.endpoint_keys` defaults to [] and so reads as optional. The
    model returned interface nodes with relationship_type set and endpoint_keys
    missing, rejected by the host every time, through four rounds of increasingly
    explicit prompt instruction including a full worked example. Marking it
    required closed it immediately.
    """

    schema = {
        "type": "object",
        "properties": {
            "key": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "parent": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        },
        "required": ["key"],
    }
    out = to_response_schema(schema)
    assert set(out["required"]) == {"key", "tags", "parent"}


def test_non_nullable_scalars_are_not_forced():
    """Forcing a value the model must invent is worse than allowing omission.

    A non-nullable string with no default has no unambiguous "empty" form, so
    promoting it would make the model fabricate one.
    """

    schema = {
        "type": "object",
        "properties": {"note": {"type": "string"}, "count": {"type": "integer"}},
        "required": [],
    }
    out = to_response_schema(schema)
    assert out.get("required", []) == []


def test_promotion_reaches_nested_array_items():
    schema = {
        "type": "object",
        "properties": {
            "nodes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string"},
                        "endpoint_keys": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["key"],
                },
            }
        },
    }
    out = to_response_schema(schema)
    assert "endpoint_keys" in out["properties"]["nodes"]["items"]["required"]


def test_promotion_can_be_disabled():
    schema = {
        "type": "object",
        "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
        "required": [],
    }
    out = to_response_schema(schema, require_expressible_optionals=False)
    assert out.get("required", []) == []


def test_the_real_node_schema_requires_interface_endpoints():
    from design_planner.universal_planner import UniversalPlanProposal

    out = to_response_schema(UniversalPlanProposal.model_json_schema())
    node_required = out["properties"]["nodes"]["items"]["required"]
    assert "endpoint_keys" in node_required
    assert "relationship_type" in node_required


def test_large_item_counts_are_clamped_not_dropped():
    """Gemini rejects an item-count bound above 256 with a bare 400.

    Measured 2026-07-29: 256 accepted, 500 rejected. Clamping keeps a usable
    bound -- a tighter hint cannot produce invalid output -- whereas dropping it
    loses the signal, which is what caused a 63-item rejection earlier that day.
    """

    schema = {
        "type": "object",
        "properties": {
            "keys": {"type": "array", "items": {"type": "string"}, "maxItems": 512}
        },
    }
    assert to_response_schema(schema)["properties"]["keys"]["maxItems"] == 64


def test_item_counts_within_the_bound_are_untouched():
    schema = {
        "type": "object",
        "properties": {
            "keys": {"type": "array", "items": {"type": "string"}, "maxItems": 16}
        },
    }
    assert to_response_schema(schema)["properties"]["keys"]["maxItems"] == 16


def test_the_real_placement_schema_converts_within_provider_bounds():
    from design_planner.spatial_placement import SpatialPlacement

    out = to_response_schema(SpatialPlacement.model_json_schema())
    for name in ("initially_installed", "assembly_order"):
        assert out["properties"][name]["maxItems"] <= 64
    # placements is an array of objects, so its bound is dropped entirely.
    assert "maxItems" not in out["properties"]["placements"]
