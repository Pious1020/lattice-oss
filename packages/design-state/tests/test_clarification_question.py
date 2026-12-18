import pytest

from design_state.models import ClarificationQuestion, parse_entity


def test_id_prefix_enforced():
    with pytest.raises(ValueError):
        ClarificationQuestion(
            id="cq-wrong-prefix",
            question="Which interface should be treated as primary?",
        )


def test_round_trip_and_depends_on():
    q = ClarificationQuestion(
        id="clq-primary-interface",
        question="Which interface should be treated as primary?",
        context={"field": "interface"},
        options=["left", "right"],
        answer="left",
        status="answered",
        related_entities=["ifc-left", "ifc-right"],
    )
    again = parse_entity(q.model_dump())
    assert again == q
    assert set(q.depends_on()) == {"ifc-left", "ifc-right"}
