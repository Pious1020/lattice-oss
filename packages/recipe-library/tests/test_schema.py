from __future__ import annotations

import pytest
from pydantic import ValidationError

from recipe_library import ParameterSpec, RecipeRecord, RecipeSource, hand_authored_fixtures
from recipe_library.schema import MAX_PARAMETERS


def test_hand_authored_fixtures_are_bounded_quarantined_and_unique() -> None:
    fixtures = hand_authored_fixtures()
    assert [record.recipe_id for record in fixtures] == ["rcp-local-box", "rcp-local-plate"]
    assert all(record.admission_status == "quarantined" for record in fixtures)
    assert all(record.license.approval_status == "pending" for record in fixtures)
    assert len({record.source.sha256 for record in fixtures}) == 2


@pytest.mark.parametrize("recipe_id", ["RCP-local-box", "rcp-local-ß", "../rcp-box", "rcp_box"])
def test_recipe_ids_reject_case_unicode_and_traversal(recipe_id: str) -> None:
    fixture = hand_authored_fixtures()[0]
    with pytest.raises(ValidationError):
        RecipeRecord.model_validate(
            {**fixture.model_dump(mode="python"), "recipe_id": recipe_id}
        )


def test_source_hash_and_size_are_exact_and_immutable() -> None:
    source = hand_authored_fixtures()[0].source
    with pytest.raises(ValidationError, match="sha256"):
        RecipeSource(
            text=source.text + " ",
            sha256=source.sha256,
            size_bytes=source.size_bytes + 1,
        )
    with pytest.raises(ValidationError, match="size_bytes"):
        RecipeSource(text=source.text, sha256=source.sha256, size_bytes=1)


def test_parameter_schema_rejects_duplicates_and_hard_bound_overflow() -> None:
    fixture = hand_authored_fixtures()[0]
    duplicate = (fixture.parameters[0], fixture.parameters[0])
    with pytest.raises(ValidationError, match="duplicate"):
        RecipeRecord.model_validate(
            {**fixture.model_dump(mode="python"), "parameters": duplicate}
        )

    too_many = tuple(
        ParameterSpec(key=f"p{index:02d}", kind="integer", minimum=0, maximum=10)
        for index in range(MAX_PARAMETERS + 1)
    )
    with pytest.raises(ValidationError):
        RecipeRecord.model_validate(
            {**fixture.model_dump(mode="python"), "parameters": too_many}
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"key": "bad", "kind": "number", "minimum": 2.0, "maximum": 1.0},
        {"key": "bad", "kind": "integer", "minimum": 0.5, "maximum": 2},
        {"key": "bad", "kind": "enum", "enum_values": ("b", "a")},
        {"key": "bad", "kind": "boolean", "minimum": 0, "maximum": 1},
        {"key": "bad", "kind": "number", "minimum": 0.0, "maximum": float("inf")},
        {
            "key": "bad",
            "kind": "number",
            "minimum": 0.0,
            "maximum": 1.0,
            "required": False,
        },
    ],
)
def test_parameter_shapes_are_fail_closed(kwargs) -> None:
    with pytest.raises(ValidationError):
        ParameterSpec(**kwargs)


def test_external_dataset_provenance_is_not_representable() -> None:
    fixture = hand_authored_fixtures()[0]
    provenance = {**fixture.provenance.model_dump(mode="python"), "origin": "external_dataset"}
    with pytest.raises(ValidationError):
        RecipeRecord.model_validate(
            {**fixture.model_dump(mode="python"), "provenance": provenance}
        )


def test_exact_parameter_validation_rejects_unknown_missing_and_out_of_range() -> None:
    recipe = hand_authored_fixtures()[0]
    valid = recipe.validate_parameters(
        {"height_mm": 20.0, "length_mm": 40.0, "width_mm": 30.0}
    )
    assert valid["height_mm"] == 20.0
    with pytest.raises(ValueError, match="missing"):
        recipe.validate_parameters({"height_mm": 20.0})
    with pytest.raises(ValueError, match="unknown"):
        recipe.validate_parameters({**valid, "filename_hint": "box"})
    with pytest.raises(ValueError, match="bounds"):
        recipe.validate_parameters({**valid, "height_mm": 999.0})
