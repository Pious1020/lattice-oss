import json

import pytest
from agent_orchestrator.clarification_service import ClarificationService
from agent_orchestrator.cli import main
from design_state import (
    Assumption,
    BUILTIN_CLARIFICATION_SCHEMAS,
    StateStore,
    plan_schema_clarifications,
)


def _seed(state_root):
    [question, *rest] = plan_schema_clarifications(
        BUILTIN_CLARIFICATION_SCHEMAS["adapter"],
        {},
        generation="ver-adapter-one",
    )
    store = StateStore(state_root)
    store.save_many(
        [
            question,
            *rest,
            Assumption(
                id="asu-display-order",
                text="Sort reports by severity.",
                safe_reversible=True,
                default_value="severity",
                generation="ver-adapter-one",
                provenance={"policy": "ui-defaults@1"},
            ),
        ]
    )
    return question


def test_service_inspect_answer_revise_reject_and_resume(tmp_path):
    state_root = tmp_path / "state"
    question = _seed(state_root)
    service = ClarificationService(state_root)

    assert not service.resume_status(generation="ver-adapter-one")["ready"]
    updated, first, _version = service.answer(
        question.id,
        "interface-a",
        generation="ver-adapter-one",
        provenance={"actor": "owner", "source": "test"},
    )
    assert updated.answer_id == first.id
    _updated, second, _version = service.answer(
        question.id,
        "interface-a-revised",
        generation="ver-adapter-one",
        provenance={"actor": "owner", "source": "test"},
    )
    assert second.revision == 2
    assert second.supersedes == first.id

    assumption, _version = service.reject_assumption(
        "asu-display-order",
        generation="ver-adapter-one",
        provenance={"actor": "owner"},
    )
    assert assumption.status == "rejected"
    assert assumption.revision == 2

    with pytest.raises(ValueError, match="stale clarification answer"):
        service.answer(
            question.id,
            "interface-b",
            generation="ver-adapter-two",
            provenance={"actor": "owner"},
        )


def test_cli_inspect_and_resume_operations(tmp_path, capsys):
    state_root = tmp_path / "state"
    _seed(state_root)
    common = ["--state", str(state_root), "--generation", "ver-adapter-one"]

    assert main(["clarifications", "inspect", *common]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert len(inspected) == 3

    assert main(["clarifications", "resume", *common]) == 2
    status = json.loads(capsys.readouterr().out)
    assert status["ready"] is False
