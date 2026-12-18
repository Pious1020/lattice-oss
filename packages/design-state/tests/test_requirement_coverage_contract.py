"""Tests verifying requirement coverage contract for dict and model-shaped entities, uncovered requirements, and unverifiable requirements."""

from design_state import Requirement, ValidationResult
from design_state.coverage import requirement_coverage


# Custom model-shaped classes that are not dicts
class MockRequirement:
    def __init__(self, id: str, verified_by: list[str] = None, unverifiable: bool = False):
        self.type = "requirement"
        self.id = id
        self.verified_by = verified_by
        self.unverifiable = unverifiable


class MockValidationResult:
    def __init__(self, check: str, target: dict = None):
        self.type = "validation_result"
        self.check = check
        self.target = target or {}


def test_requirement_coverage_dict_entities():
    """Test requirement coverage calculations with dict-shaped entities."""
    # Covered by check in verified_by list
    req_dict_covered = {
        "type": "requirement",
        "id": "req-1",
        "verified_by": ["check_1"],
        "unverifiable": False,
    }
    # Covered by targeting via 'requirement' key
    req_dict_targeted = {
        "type": "requirement",
        "id": "req-2",
        "verified_by": [],
        "unverifiable": False,
    }
    # Covered by targeting via 'req' key
    req_dict_targeted_req = {
        "type": "requirement",
        "id": "req-3",
        "verified_by": [],
        "unverifiable": False,
    }

    vr_1 = {
        "type": "validation_result",
        "check": "check_1",
        "target": {},
    }
    vr_2 = {
        "type": "validation_result",
        "check": "check_2",
        "target": {"requirement": "req-2"},
    }
    vr_3 = {
        "type": "validation_result",
        "check": "check_3",
        "target": {"req": "req-3"},
    }

    entities = [req_dict_covered, req_dict_targeted, req_dict_targeted_req, vr_1, vr_2, vr_3]
    result = requirement_coverage(entities)

    assert result["covered"] == {
        "req-1": ["check_1"],
        "req-2": ["check_2"],
        "req-3": ["check_3"],
    }
    assert not result["uncovered"]
    assert not result["unverifiable"]


def test_requirement_coverage_model_entities():
    """Test requirement coverage calculations with Pydantic and custom model-shaped entities."""
    # Using actual Pydantic models from design_state
    req_model_1 = Requirement(
        id="req-m1",
        text="Rule 1",
        kind="geometric",
        verified_by=["check_m1"],
        unverifiable=False,
    )
    req_model_2 = Requirement(
        id="req-m2",
        text="Rule 2",
        kind="geometric",
        verified_by=[],
        unverifiable=False,
    )
    
    # Custom Mock classes representing model-shaped entities (non-Pydantic models)
    req_mock_3 = MockRequirement(id="req-mock3", verified_by=[], unverifiable=False)

    vr_model_1 = ValidationResult(
        id="vr-m1",
        check="check_m1",
        severity="hard",
        status="pass",
    )
    vr_model_2 = ValidationResult(
        id="vr-m2",
        check="check_m2",
        severity="hard",
        status="pass",
        target={"requirement": "req-m2"},
    )
    vr_mock_3 = MockValidationResult(
        check="check_mock3",
        target={"req": "req-mock3"},
    )

    entities = [req_model_1, req_model_2, req_mock_3, vr_model_1, vr_model_2, vr_mock_3]
    result = requirement_coverage(entities)

    assert result["covered"] == {
        "req-m1": ["check_m1"],
        "req-m2": ["check_m2"],
        "req-mock3": ["check_mock3"],
    }
    assert not result["uncovered"]
    assert not result["unverifiable"]


def test_requirement_coverage_uncovered_requirements():
    """Test requirement coverage with uncovered requirements (both dict and model types)."""
    req_dict_uncovered = {
        "type": "requirement",
        "id": "req-dict-uncov",
        "verified_by": ["check_not_present"],
        "unverifiable": False,
    }
    req_model_uncovered = Requirement(
        id="req-model-uncov",
        text="Uncovered rule",
        kind="geometric",
        verified_by=[],
        unverifiable=False,
    )

    result = requirement_coverage([req_dict_uncovered, req_model_uncovered])
    assert not result["covered"]
    assert "req-dict-uncov" in result["uncovered"]
    assert "req-model-uncov" in result["uncovered"]
    assert not result["unverifiable"]


def test_requirement_coverage_unverifiable_requirements():
    """Test requirement coverage with unverifiable requirements (both dict and model types)."""
    req_dict_unverifiable = {
        "type": "requirement",
        "id": "req-dict-unver",
        "verified_by": ["check_ignored_since_unverifiable"],
        "unverifiable": True,
    }
    req_model_unverifiable = Requirement(
        id="req-model-unver",
        text="Aesthetic rule",
        kind="aesthetic",
        verified_by=[],
        unverifiable=True,
    )

    result = requirement_coverage([req_dict_unverifiable, req_model_unverifiable])
    assert not result["covered"]
    assert not result["uncovered"]
    assert "req-dict-unver" in result["unverifiable"]
    assert "req-model-unver" in result["unverifiable"]
