import pytest

from design_state.models import SourceCitation, parse_entity


def test_source_citation_id_prefix_enforced():
    with pytest.raises(ValueError):
        SourceCitation(id="cmp-wrong-prefix", source="doc-spec-a")


def test_source_citation_round_trip_and_depends_on():
    citation = SourceCitation(
        id="src-spec-note-1",
        source="doc-spec-a",
        quote="Clearance is 2.0 mm.",
        page="12",
        note="Supports the enclosure clearance requirement.",
        metadata={"section": "clearance"},
    )

    again = parse_entity(citation.model_dump())

    assert again == citation
    assert citation.depends_on() == ["doc-spec-a"]
    assert citation.metadata == {"section": "clearance"}
