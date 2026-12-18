import pytest
from design_state.enclosure_fixtures import load_enclosure_fixture
from design_state.contradictions import detect_contradictions

def test_load_enclosure_fixture_valid():
    # Test loading normal
    normal_spec = load_enclosure_fixture("normal")
    assert normal_spec["variant"] == "normal"
    assert "requirements" in normal_spec
    conflicts = detect_contradictions(normal_spec["requirements"])
    assert conflicts == []

    # Test loading ambiguous
    ambiguous_spec = load_enclosure_fixture("ambiguous")
    assert ambiguous_spec["variant"] == "ambiguous"
    assert "requirements" in ambiguous_spec

    # Test loading impossible
    impossible_spec = load_enclosure_fixture("impossible")
    assert impossible_spec["variant"] == "impossible"
    assert "requirements" in impossible_spec
    conflicts = detect_contradictions(impossible_spec["requirements"])
    assert len(conflicts) > 0

def test_load_enclosure_fixture_invalid():
    with pytest.raises(ValueError) as exc:
        load_enclosure_fixture("invalid_variant")
    assert "Allowed variants" in str(exc.value)
    
    with pytest.raises(ValueError):
        load_enclosure_fixture(123)  # type: ignore
