"""Tests for requirement coverage and redaction functionality."""

import json
from design_state import Requirement, ValidationResult
from design_state.coverage import requirement_coverage
from design_state.redact import redact_entities


def test_requirement_coverage_splits():
    """Test that requirement_coverage correctly splits requirements into covered, uncovered, and unverifiable."""
    # 1. Covered requirement (has validation result check in its verified_by)
    req_cov = Requirement(
        id="req-geom-1",
        text="Clearance must be > 5mm",
        kind="geometric",
        verified_by=["check_clearance", "check_collision"],
        unverifiable=False,
    )

    # 2. Uncovered requirement (no matching validation results)
    req_uncov = Requirement(
        id="req-cost-1",
        text="Cost must be < $100",
        kind="cost",
        verified_by=["check_bom_cost"],
        unverifiable=False,
    )

    # 3. Unverifiable requirement (marked unverifiable=True)
    req_unver = Requirement(
        id="req-aest-1",
        text="Looks sleek",
        kind="aesthetic",
        verified_by=[],
        unverifiable=True,
    )

    # Validation results
    vr_1 = ValidationResult(
        id="vr-1",
        check="check_clearance",
        severity="hard",
        status="pass",
    )
    vr_unrelated = ValidationResult(
        id="vr-2",
        check="check_mass",
        severity="soft",
        status="fail",
    )

    entities = [req_cov, req_uncov, req_unver, vr_1, vr_unrelated]

    result = requirement_coverage(entities)

    assert result["covered"] == {"req-geom-1": ["check_clearance"]}
    assert "req-cost-1" in result["uncovered"]
    assert "req-aest-1" in result["unverifiable"]


def test_requirement_coverage_by_target():
    """Test that requirement_coverage covers requirement when targeted directly by ValidationResult."""
    req = Requirement(
        id="req-target-1",
        text="Interface alignment",
        kind="interface",
        verified_by=[],  # Empty verified_by, but targeted
        unverifiable=False,
    )
    vr = ValidationResult(
        id="vr-1",
        check="check_align",
        severity="hard",
        status="pass",
        target={"requirement": "req-target-1"},
    )

    result = requirement_coverage([req, vr])
    assert result["covered"] == {"req-target-1": ["check_align"]}
    assert "req-target-1" not in result["uncovered"]


def test_redact_entities_scrubbing():
    """Test that redact_entities scrubs emails, API keys, slack keys, and AWS keys, leaving non-strings untouched."""
    req = Requirement(
        id="req-scrub-1",
        text="Email dev@lattice.com or use Slack key xoxb-12345-abcde or AWS key AKIA1234567890ABCDEF",
        kind="geometric",
        params={
            "api_key": "sk-" + "1234567890abcdef",
            "unrelated_number": 42.5,
            "unrelated_bool": True,
        },
    )

    # Entity as a raw dictionary containing a JSON string field
    json_data = json.dumps({"secret_key": "sk-abcdefghij123", "email": "test@example.com"})
    dict_entity = {
        "id": "req-scrub-2",
        "type": "requirement",
        "text": json_data,
        "kind": "interface",
    }

    entities = [req, dict_entity]
    redacted = redact_entities(entities)

    assert len(redacted) == 2

    # Check Pydantic model redaction
    redacted_req = redacted[0]
    assert isinstance(redacted_req, Requirement)
    assert redacted_req.text == "Email [redacted] or use Slack key [redacted] or AWS key [redacted]"
    assert redacted_req.params["api_key"] == "[redacted]"
    assert redacted_req.params["unrelated_number"] == 42.5
    assert redacted_req.params["unrelated_bool"] is True

    # Original requirement should remain unmodified (deep-copied)
    assert "dev@lattice.com" in req.text
    assert req.params["api_key"] == "sk-" + "1234567890abcdef"

    # Check Dict / JSON string field redaction
    redacted_dict = redacted[1]
    assert isinstance(redacted_dict, dict)
    # The JSON string field was parsed, redacted, and re-serialized
    redacted_json = json.loads(redacted_dict["text"])
    assert redacted_json["secret_key"] == "[redacted]"
    assert redacted_json["email"] == "[redacted]"


def test_redact_entities_custom_patterns():
    """Test redact_entities with custom regex patterns."""
    req = Requirement(
        id="req-custom-1",
        text="My secret is password123 and IP is 192.168.1.1",
        kind="geometric",
    )

    custom_patterns = [r"password\d+", r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}"]
    redacted = redact_entities([req], patterns=custom_patterns)

    assert redacted[0].text == "My secret is [redacted] and IP is [redacted]"
