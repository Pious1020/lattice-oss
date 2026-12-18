import pytest
from pydantic import ValidationError
from design_state.design_brief import DesignBrief


def test_design_brief_success():
    brief = DesignBrief(
        id="brf-001",
        project="prj-001",
        text="Design a compact bracket.",
    )
    assert brief.id == "brf-001"
    assert brief.project == "prj-001"
    assert brief.text == "Design a compact bracket."
    assert brief.type == "design_brief"
    assert brief.depends_on() == ["prj-001"]

    # Round-trip serialization/parsing
    data = brief.model_dump()
    parsed = DesignBrief.model_validate(data)
    assert parsed.id == brief.id
    assert parsed.project == brief.project
    assert parsed.text == brief.text
    assert parsed.type == brief.type
    assert parsed == brief


def test_design_brief_invalid_project():
    with pytest.raises(ValidationError):
        DesignBrief(
            id="brf-001",
            project="invalid-prj",
            text="Design a compact bracket.",
        )


def test_design_brief_empty_text():
    with pytest.raises(ValidationError):
        DesignBrief(
            id="brf-001",
            project="prj-001",
            text="",
        )

    with pytest.raises(ValidationError):
        DesignBrief(
            id="brf-001",
            project="prj-001",
            text="   ",
        )
