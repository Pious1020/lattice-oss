import pytest
from design_state import (
    BUILTIN_CLARIFICATION_SCHEMAS,
    ClarificationSchema,
    FactDefinition,
    answer_question,
    apply_safe_defaults,
    blocking_questions,
    plan_schema_clarifications,
)


@pytest.mark.parametrize(
    "request_kind",
    [
        "hinge",
        "shaft_hub",
        "bracket",
        "enclosure",
        "adapter",
        "ergonomic_shell",
        "fastener",
        "load_case",
        "cam_setup",
    ],
)
def test_underspecified_engineering_requests_block_before_spend(request_kind):
    questions = plan_schema_clarifications(
        BUILTIN_CLARIFICATION_SCHEMAS[request_kind],
        {},
        generation="ver-request-one",
    )
    assert questions
    assert blocking_questions(questions, generation="ver-request-one")
    assert all(question.why_needed for question in questions)
    assert all(question.affected_tools for question in questions)
    assert all(question.question_generation == "ver-request-one" for question in questions)


def test_arbitrary_schema_is_supported_without_family_eligibility_list():
    schema = ClarificationSchema(
        schema_id="custom-optical-bench",
        facts=[
            FactDefinition(
                key="datum",
                question="Which measured datum anchors the optical path?",
                why_needed="The datum changes every downstream interface.",
                materiality="interface",
                affected_tools=["optical-layout"],
                accepted_options=["mirror-a", "lens-b"],
            )
        ],
    )
    [question] = plan_schema_clarifications(schema, {}, generation="ver-optical-one")
    assert question.context["schema_id"] == "custom-optical-bench"
    assert question.blocking


def test_contradictions_are_recorded_and_blocking():
    schema = BUILTIN_CLARIFICATION_SCHEMAS["shaft_hub"]
    questions = plan_schema_clarifications(
        schema,
        {"shaft_diameter": {"value": 10, "unit": "mm"}},
        generation="ver-shaft-one",
        contradictions={"shaft_diameter": ["10 mm", "12 mm"]},
    )
    diameter = next(question for question in questions if "shaft_diameter" in question.context.values())
    assert diameter.missing_facts == []
    assert diameter.contradictory_facts == ["10 mm", "12 mm"]
    assert diameter.blocking


def test_answer_revisions_are_immutable_and_reject_stale_generations():
    [question] = plan_schema_clarifications(
        ClarificationSchema(
            schema_id="fit",
            facts=[
                FactDefinition(
                    key="diameter",
                    question="What is the measured diameter?",
                    why_needed="It materially changes fit.",
                    materiality="fit",
                    accepted_units=["mm"],
                )
            ],
        ),
        {},
        generation="ver-fit-one",
    )
    answered, first = answer_question(
        question,
        {"value": 10, "unit": "mm"},
        generation="ver-fit-one",
        provenance={"actor": "user"},
    )
    revised, second = answer_question(
        answered,
        {"value": 10.02, "unit": "mm"},
        generation="ver-fit-one",
        provenance={"actor": "user"},
        previous_answers=[first],
    )
    assert first.value == {"value": 10, "unit": "mm"}
    assert second.revision == 2
    assert second.supersedes == first.id
    assert revised.answer_id == second.id
    with pytest.raises(ValueError, match="stale clarification answer"):
        answer_question(
            question,
            {"value": 10, "unit": "mm"},
            generation="ver-fit-two",
            provenance={"actor": "user"},
        )


def test_autopilot_defaults_are_advisory_reversible_and_recorded():
    schema = ClarificationSchema(
        schema_id="report",
        facts=[
            FactDefinition(
                key="report_sort",
                question="How should findings be sorted?",
                why_needed="Affects display only.",
                materiality="preference",
                blocking=False,
                safe_default="severity",
                safe_reversible=True,
                provenance={"policy": "ui-defaults@1"},
            )
        ],
    )
    questions = plan_schema_clarifications(schema, {}, generation="ver-report-one")
    facts, assumptions = apply_safe_defaults(questions, {}, generation="ver-report-one")
    assert facts == {"report_sort": "severity"}
    assert assumptions[0].safe_reversible
    assert assumptions[0].status == "unconfirmed"


def test_material_defaults_are_rejected_at_schema_definition():
    with pytest.raises(ValueError, match="geometry facts cannot receive autopilot defaults"):
        FactDefinition(
            key="width",
            question="Width?",
            why_needed="Changes geometry.",
            materiality="geometry",
            safe_default=10,
            safe_reversible=True,
            provenance={"policy": "unsafe"},
        )
