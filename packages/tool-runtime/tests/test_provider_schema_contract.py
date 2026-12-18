from __future__ import annotations

import pytest

from tool_runtime.contracts import ContractError, validate_json, validate_schema


PROVIDER_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["point", "distance", "mode"],
    "properties": {
        "point": {
            "type": "array",
            "prefixItems": [{"type": "number"}, {"type": "number"}],
            "minItems": 2,
            "maxItems": 2,
        },
        "distance": {"type": "number", "exclusiveMinimum": 0},
        "mode": {"oneOf": [{"const": "add"}, {"const": "subtract"}]},
        "optional": {"type": ["object", "null"]},
    },
    "allOf": [
        {
            "oneOf": [
                {"required": ["optional"], "properties": {"mode": {"const": "add"}}},
                {"properties": {"optional": {"const": None}}},
            ]
        }
    ],
}


class IntSubclass(int):
    pass


def test_provider_schema_subset_admits_structural_draft_2020_contracts() -> None:
    validate_schema(PROVIDER_SCHEMA)
    validate_json(
        {
            "point": [1.0, 2.0],
            "distance": 3.0,
            "mode": "add",
            "optional": {},
        },
        PROVIDER_SCHEMA,
    )
    validate_json(
        {"point": [1.0, 2.0], "distance": 3.0, "mode": "subtract"},
        PROVIDER_SCHEMA,
    )


@pytest.mark.parametrize(
    "value",
    [
        {"point": [1.0], "distance": 3.0, "mode": "subtract"},
        {"point": [1.0, 2.0], "distance": 0.0, "mode": "subtract"},
        {"point": [1.0, 2.0], "distance": 3.0, "mode": "unknown"},
        {
            "point": [1.0, 2.0],
            "distance": 3.0,
            "mode": "subtract",
            "optional": {},
        },
    ],
)
def test_provider_schema_subset_fails_closed(value: dict[str, object]) -> None:
    with pytest.raises(ContractError):
        validate_json(value, PROVIDER_SCHEMA)


@pytest.mark.parametrize(
    "value",
    [10**1000, float("nan"), float("inf"), float("-inf"), IntSubclass(2_000_000)],
)
def test_numeric_admission_fails_closed_without_overflow(value: int | float) -> None:
    with pytest.raises(ContractError):
        validate_json(value, {"maximum": 1_000_000, "type": "number"})
