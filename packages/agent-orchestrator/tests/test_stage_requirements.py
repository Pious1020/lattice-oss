"""Tests for agent_orchestrator.stage_requirements (Task U03).

Runs entirely offline: a scripted mock model (MockModel) drives complete_json
by returning canned JSON or a deliberate invalid response.

North-star brief:
    "Design an enclosure for this PCB with USB-C access, four standoffs,
     M3 screws, a removable lid"

Acceptance criteria:
  1. Returns 4+ Requirements including kinds 'interface' and 'manufacturing'.
  2. Returns 1+ Assumptions.
  3. All Requirement ids follow the req-auto-<n> pattern.
  4. All Assumption ids follow the asu-auto-<n> pattern.
  5. invalid-then-valid mock exercises the retry path (complete_json retries).
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

# ---------------------------------------------------------------------------
# Import deliverable by full path (no __init__ re-exports)
# ---------------------------------------------------------------------------
from agent_orchestrator.stage_requirements import (
    REQUIREMENTS_SCHEMA,
    requirements_from_text,
)
from design_state.models import Assumption, Requirement

# ---------------------------------------------------------------------------
# Canned JSON for the north-star brief
# ---------------------------------------------------------------------------

_NORTH_STAR_BRIEF = (
    "Design an enclosure for this PCB with USB-C access, four standoffs,"
    " M3 screws, a removable lid"
)

_CANNED_RESPONSE: dict[str, Any] = {
    "requirements": [
        {
            "text": "Enclosure must provide a USB-C connector access port aligned to the PCB connector.",
            "kind": "interface",
            "params": {"connector_type": "USB-C", "clearance_mm": 2.0},
        },
        {
            "text": "Enclosure base must incorporate four M3 brass standoffs at PCB mounting holes.",
            "kind": "manufacturing",
            "params": {"thread": "M3", "count": 4, "standoff_height_mm": 5.0},
        },
        {
            "text": "All fasteners to be M3 cap-head screws (ISO 4762).",
            "kind": "manufacturing",
            "params": {"thread": "M3", "standard": "ISO 4762"},
        },
        {
            "text": "Enclosure lid must be removable without tools; secured by M3 screws in captured nuts.",
            "kind": "geometric",
            "params": {"thread": "M3", "fastener_count": 4},
        },
        {
            "text": "Wall thickness must be at least 2 mm; minimum FDM feature size 1 mm.",
            "kind": "geometric",
            "params": {"wall_thickness_min_mm": 2.0, "min_feature_mm": 1.0},
        },
    ],
    "assumptions": [
        {
            "text": "PCB outline is rectangular, approximately 100 mm × 80 mm.",
            "reason": "No PCB dimensions provided in the brief; a common hobbyist PCB size is assumed.",
            "confidence": "medium",
        },
        {
            "text": "Enclosure material is PLA; FDM process assumed.",
            "reason": "No material or process specified; FDM PLA is the most common rapid-prototype choice.",
            "confidence": "high",
        },
    ],
}

_CANNED_JSON_STR = json.dumps(_CANNED_RESPONSE)


# ---------------------------------------------------------------------------
# Mock models
# ---------------------------------------------------------------------------


class _AlwaysValidModel:
    """Returns the canned north-star JSON on every call."""

    def __init__(self) -> None:
        self.call_count = 0

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        self.call_count += 1
        return _CANNED_JSON_STR, len(prompt) // 4, len(_CANNED_JSON_STR) // 4


class _InvalidThenValidModel:
    """Returns non-JSON text on the first call, valid JSON on subsequent calls.

    This exercises the retry path inside complete_json: the first response
    contains no parseable JSON object, so complete_json appends a RETRY prompt
    and calls the model again.
    """

    def __init__(self) -> None:
        self.call_count = 0

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        self.call_count += 1
        if self.call_count == 1:
            # Deliberately unparseable — no JSON object at all.
            return "Sorry, I cannot produce JSON right now.", 10, 10
        return _CANNED_JSON_STR, len(prompt) // 4, len(_CANNED_JSON_STR) // 4


class _AlwaysBadModel:
    """Always returns unparseable gibberish – used to verify error propagation."""

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        return "Not JSON at all.", 5, 5


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_REQ_ID_RE = re.compile(r"^req-auto-\d+$")
_ASU_ID_RE = re.compile(r"^asu-auto-\d+$")


def _req_kinds(reqs: list[Requirement]) -> set[str]:
    return {r.kind for r in reqs}


# ---------------------------------------------------------------------------
# Tests – happy path (north-star brief)
# ---------------------------------------------------------------------------


class TestNorthStarBrief:
    def setup_method(self):
        self.model = _AlwaysValidModel()
        self.reqs, self.assumptions = requirements_from_text(_NORTH_STAR_BRIEF, self.model)

    def test_returns_four_or_more_requirements(self):
        assert len(self.reqs) >= 4, f"Expected ≥4 requirements, got {len(self.reqs)}"

    def test_includes_interface_kind(self):
        assert "interface" in _req_kinds(self.reqs), (
            f"Missing 'interface' kind; got {_req_kinds(self.reqs)}"
        )

    def test_includes_manufacturing_kind(self):
        assert "manufacturing" in _req_kinds(self.reqs), (
            f"Missing 'manufacturing' kind; got {_req_kinds(self.reqs)}"
        )

    def test_at_least_one_assumption(self):
        assert len(self.assumptions) >= 1, "Expected ≥1 assumption"

    def test_requirement_ids_follow_pattern(self):
        for r in self.reqs:
            assert _REQ_ID_RE.match(r.id), f"Bad requirement id: {r.id!r}"

    def test_assumption_ids_follow_pattern(self):
        for a in self.assumptions:
            assert _ASU_ID_RE.match(a.id), f"Bad assumption id: {a.id!r}"

    def test_requirement_ids_are_sequential_from_one(self):
        for n, r in enumerate(self.reqs, start=1):
            assert r.id == f"req-auto-{n}"

    def test_assumption_ids_are_sequential_from_one(self):
        for n, a in enumerate(self.assumptions, start=1):
            assert a.id == f"asu-auto-{n}"

    def test_returns_requirement_instances(self):
        assert all(isinstance(r, Requirement) for r in self.reqs)

    def test_returns_assumption_instances(self):
        assert all(isinstance(a, Assumption) for a in self.assumptions)

    def test_model_called_exactly_once(self):
        # Happy path must not waste calls.
        assert self.model.call_count == 1

    def test_requirement_source_is_agent_assumption(self):
        for r in self.reqs:
            assert r.source == "agent_assumption"

    def test_requirement_status_is_active(self):
        for r in self.reqs:
            assert r.status == "active"

    def test_assumption_status_is_unconfirmed(self):
        for a in self.assumptions:
            assert a.status == "unconfirmed"


# ---------------------------------------------------------------------------
# Tests – retry path (invalid-then-valid mock)
# ---------------------------------------------------------------------------


class TestRetryPath:
    def setup_method(self):
        self.model = _InvalidThenValidModel()
        self.reqs, self.assumptions = requirements_from_text(
            _NORTH_STAR_BRIEF, self.model, max_retries=2
        )

    def test_model_called_more_than_once(self):
        # The first response was invalid; at least one retry must have occurred.
        assert self.model.call_count >= 2, (
            f"Expected ≥2 model calls (retry), got {self.model.call_count}"
        )

    def test_still_returns_valid_requirements(self):
        assert len(self.reqs) >= 4

    def test_still_returns_valid_assumptions(self):
        assert len(self.assumptions) >= 1

    def test_retry_produces_correctly_typed_entities(self):
        assert all(isinstance(r, Requirement) for r in self.reqs)
        assert all(isinstance(a, Assumption) for a in self.assumptions)


# ---------------------------------------------------------------------------
# Tests – exhausted retries raises StructuredOutputError
# ---------------------------------------------------------------------------


def test_always_bad_model_raises_structured_output_error():
    from model_router.structured import StructuredOutputError

    model = _AlwaysBadModel()
    with pytest.raises(StructuredOutputError):
        requirements_from_text("build something", model, max_retries=1)


# ---------------------------------------------------------------------------
# Tests – REQUIREMENTS_SCHEMA structure
# ---------------------------------------------------------------------------


class TestSchemaStructure:
    def test_schema_has_requirements_key(self):
        assert "requirements" in REQUIREMENTS_SCHEMA["properties"]

    def test_schema_has_assumptions_key(self):
        assert "assumptions" in REQUIREMENTS_SCHEMA["properties"]

    def test_requirements_items_require_text_kind_params(self):
        req_schema = REQUIREMENTS_SCHEMA["properties"]["requirements"]["items"]
        assert set(req_schema["required"]) >= {"text", "kind", "params"}

    def test_assumptions_items_require_text_reason_confidence(self):
        asu_schema = REQUIREMENTS_SCHEMA["properties"]["assumptions"]["items"]
        assert set(asu_schema["required"]) >= {"text", "reason", "confidence"}

    def test_kind_enum_contains_interface_and_manufacturing(self):
        kind_enum = (
            REQUIREMENTS_SCHEMA["properties"]["requirements"]["items"]
            ["properties"]["kind"]["enum"]
        )
        assert "interface" in kind_enum
        assert "manufacturing" in kind_enum

    def test_confidence_enum_present(self):
        conf_enum = (
            REQUIREMENTS_SCHEMA["properties"]["assumptions"]["items"]
            ["properties"]["confidence"]["enum"]
        )
        assert set(conf_enum) >= {"low", "medium", "high"}
