"""Schema-contract tests for agent_orchestrator.stage_requirements.

These tests validate the public JSON schema only. They do not call any model.
"""

from __future__ import annotations

from agent_orchestrator.stage_requirements import REQUIREMENTS_SCHEMA


def test_schema_is_an_object_with_required_top_level_keys():
    assert REQUIREMENTS_SCHEMA["type"] == "object"
    assert set(REQUIREMENTS_SCHEMA["required"]) == {"requirements", "assumptions"}


def test_schema_exposes_requirements_and_assumptions_properties():
    properties = REQUIREMENTS_SCHEMA["properties"]
    assert set(properties) == {"requirements", "assumptions"}


def test_requirement_items_have_expected_shape():
    req_schema = REQUIREMENTS_SCHEMA["properties"]["requirements"]["items"]

    assert req_schema["type"] == "object"
    assert set(req_schema["required"]) == {"text", "kind", "params"}
    assert req_schema["properties"]["text"]["type"] == "string"
    assert req_schema["properties"]["kind"]["type"] == "string"
    assert req_schema["properties"]["params"]["type"] == "object"
    assert req_schema["properties"]["kind"]["enum"] == [
        "geometric",
        "interface",
        "material",
        "manufacturing",
        "load",
        "cost",
        "aesthetic",
    ]


def test_assumption_items_have_expected_shape():
    asu_schema = REQUIREMENTS_SCHEMA["properties"]["assumptions"]["items"]

    assert asu_schema["type"] == "object"
    assert set(asu_schema["required"]) == {"text", "reason", "confidence"}
    assert asu_schema["properties"]["text"]["type"] == "string"
    assert asu_schema["properties"]["reason"]["type"] == "string"
    assert asu_schema["properties"]["confidence"]["type"] == "string"
    assert asu_schema["properties"]["confidence"]["enum"] == ["low", "medium", "high"]
