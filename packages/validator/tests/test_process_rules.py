"""Tests for the process rules validation module."""

from __future__ import annotations

import pytest
from validator.process_rules import load_rules, rule


def test_load_rules_valid():
    """Test that all expected process packs load and have the correct structure."""
    expected_keys = {
        "process",
        "min_wall_mm",
        "min_hole_dia_mm",
        "max_overhang_deg",
        "min_internal_radius_mm",
        "min_feature_mm",
        "notes",
    }

    for proc in ["FDM", "SLA", "CNC", "fdm", "sla", "cnc"]:
        rules = load_rules(proc)
        assert isinstance(rules, dict)
        assert set(rules.keys()) == expected_keys
        assert rules["process"].lower() == proc.lower()


def test_load_rules_unknown():
    """Test that loading an unknown process raises ValueError."""
    with pytest.raises(ValueError, match="Unknown process"):
        load_rules("invalid_process")


def test_rule_retrieval():
    """Test retrieving individual rules with fallback."""
    # Test retrieving existing rules
    assert rule("FDM", "min_wall_mm") == 1.6
    assert rule("SLA", "min_hole_dia_mm") == 0.75
    assert rule("CNC", "min_internal_radius_mm") == 2.0

    # Test default fallback for non-existent keys
    assert rule("FDM", "non_existent_key", "default_val") == "default_val"
    assert rule("FDM", "another_missing_key") is None


def test_rule_unknown_process():
    """Test that rule retrieval on an unknown process raises ValueError."""
    with pytest.raises(ValueError, match="Unknown process"):
        rule("invalid_process", "min_wall_mm")
