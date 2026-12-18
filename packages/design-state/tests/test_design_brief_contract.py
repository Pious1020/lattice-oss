import pytest
from design_state.models import DesignBrief

def test_design_brief_valid():
    brief = DesignBrief(id="brf-001", project="prj-123", text="Provide a valid design brief.")
    assert brief.id == "brf-001"
    assert brief.project == "prj-123"
    assert brief.text == "Provide a valid design brief."
    assert brief.depends_on() == ["prj-123"]

def test_design_brief_invalid_project():
    with pytest.raises(ValueError, match="project id must start with 'prj-'"):
        DesignBrief(id="brf-001", project="notprj-123", text="A test design brief.")

def test_design_brief_empty_text():
    with pytest.raises(ValueError, match="text must not be empty or blank"):
        DesignBrief(id="brf-001", project="prj-123", text="")

    with pytest.raises(ValueError, match="text must not be empty or blank"):
        DesignBrief(id="brf-001", project="prj-123", text="   ")

def test_design_brief_dependency_contract():
    brief = DesignBrief(id="brf-999", project="prj-abc", text="A dependency test.")
    assert brief.depends_on() == ["prj-abc"]
