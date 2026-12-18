"""Tests for requirement/interface trace integrity checks."""

from __future__ import annotations


from design_state.models import (
    Component,
    Frame,
    Interface,
    Requirement,
    ValidationResult,
)
from design_state.integrity import check_integrity


def test_validation_result_trace_clean():
    """Verify that a clean setup with correctly traced ValidationResult passes."""
    frm_world = Frame(id="frm-world", name="world")
    req = Requirement(id="req-0001", text="Must support 5kg", kind="load")
    comp = Component(
        id="cmp-bracket",
        name="bracket",
        kind="generated",
        interfaces=["ifc-mount"],
        frame="frm-world",
    )
    ifc = Interface(
        id="ifc-mount",
        component="cmp-bracket",
        kind="hole_pattern",
        frame="frm-world",
        stable_key="bracket/mount",
    )
    vr = ValidationResult(
        id="vr-0001",
        check="load_rating",
        severity="hard",
        target={"requirement": "req-0001", "interface": "ifc-mount", "component": "cmp-bracket"},
        status="pass",
    )
    
    issues = check_integrity([frm_world, req, comp, ifc, vr])
    assert issues == []


def test_validation_result_trace_missing_target():
    """Verify check_integrity reports error for missing requirement/interface trace targets."""
    # Tracing to a non-existent requirement ID
    vr_bad_req = ValidationResult(
        id="vr-0001",
        check="load_rating",
        severity="hard",
        target={"requirement": "req-missing"},
        status="pass",
    )
    issues = check_integrity([vr_bad_req])
    assert len(issues) > 0
    assert any("depends on non-existent entity 'req-missing'" in iss["message"] for iss in issues)

    # Tracing to a non-existent interface ID
    vr_bad_ifc = ValidationResult(
        id="vr-0002",
        check="load_rating",
        severity="hard",
        target={"interface": "ifc-missing"},
        status="pass",
    )
    issues = check_integrity([vr_bad_ifc])
    assert len(issues) > 0
    assert any("depends on non-existent entity 'ifc-missing'" in iss["message"] for iss in issues)


def test_validation_result_trace_type_mismatch():
    """Verify check_integrity reports error for type mismatch in requirement/interface traces."""
    frm_world = Frame(id="frm-world", name="world")
    req = Requirement(id="req-0001", text="Must support 5kg", kind="load")
    comp = Component(
        id="cmp-bracket",
        name="bracket",
        kind="generated",
        interfaces=["ifc-mount"],
        frame="frm-world",
    )
    ifc = Interface(
        id="ifc-mount",
        component="cmp-bracket",
        kind="hole_pattern",
        frame="frm-world",
        stable_key="bracket/mount",
    )

    # validation result targets 'requirement' but references an 'interface'
    vr_bad_req_type = ValidationResult(
        id="vr-0001",
        check="load_rating",
        severity="hard",
        target={"requirement": "ifc-mount"},
        status="pass",
    )
    issues = check_integrity([frm_world, req, comp, ifc, vr_bad_req_type])
    assert len(issues) > 0
    assert any(
        "target 'requirement' references entity 'ifc-mount' which is not a Requirement (got interface)"
        in iss["message"] for iss in issues
    )

    # validation result targets 'interface' but references a 'requirement'
    vr_bad_ifc_type = ValidationResult(
        id="vr-0002",
        check="load_rating",
        severity="hard",
        target={"interface": "req-0001"},
        status="pass",
    )
    issues = check_integrity([frm_world, req, comp, ifc, vr_bad_ifc_type])
    assert len(issues) > 0
    assert any(
        "target 'interface' references entity 'req-0001' which is not an Interface (got requirement)"
        in iss["message"] for iss in issues
    )

    # validation result targets 'component' but references a 'requirement'
    vr_bad_comp_type = ValidationResult(
        id="vr-0003",
        check="load_rating",
        severity="hard",
        target={"component": "req-0001"},
        status="pass",
    )
    issues = check_integrity([frm_world, req, comp, ifc, vr_bad_comp_type])
    assert len(issues) > 0
    assert any(
        "target 'component' references entity 'req-0001' which is not a Component (got requirement)"
        in iss["message"] for iss in issues
    )
