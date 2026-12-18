from __future__ import annotations

import copy
import json

import pytest
from pydantic import ValidationError

from design_planner import UniversalPlanProposal, UniversalPlanner


def _valid_proposal() -> dict[str, object]:
    return {
        "summary": "A materializable proposal",
        "nodes": [
            {
                "key": "project",
                "node_type": "project",
                "name": "Project",
            },
            {
                "key": "assembly",
                "node_type": "assembly",
                "name": "Assembly",
                "parent_key": "project",
            },
            {
                "key": "part",
                "node_type": "part",
                "name": "Part",
                "parent_key": "assembly",
            },
        ],
        "requirements": ["The mechanism must work."],
        "tasks": [
            {
                "key": "calculate",
                "task_type": "calculation",
                "target_node_keys": ["assembly"],
                "method": "unit-safe calculation",
            },
            {
                "key": "verify",
                "task_type": "requirement_verification",
                "target_node_keys": ["project"],
                "dependencies": ["calculate"],
                "method": "evidence review",
            },
            {
                "key": "verify-independent",
                "task_type": "requirement_verification",
                "target_node_keys": ["project"],
                "dependencies": ["calculate"],
                "method": "independent evidence review",
            },
        ],
        "next_action": "Calculate, then verify.",
    }


def _without_requirements() -> dict[str, object]:
    proposal = _valid_proposal()
    proposal["requirements"] = []
    return proposal


def _without_project_root() -> dict[str, object]:
    proposal = _valid_proposal()
    proposal["nodes"] = [
        {
            "key": "assembly",
            "node_type": "assembly",
            "name": "Assembly",
        }
    ]
    proposal["tasks"] = [
        {
            "key": "verify",
            "task_type": "requirement_verification",
            "target_node_keys": ["assembly"],
            "method": "evidence review",
        }
    ]
    return proposal


def _without_verification_task() -> dict[str, object]:
    proposal = _valid_proposal()
    proposal["tasks"] = [
        {
            "key": "calculate",
            "task_type": "calculation",
            "target_node_keys": ["assembly"],
            "method": "unit-safe calculation",
        }
    ]
    return proposal


def _with_node_cycle() -> dict[str, object]:
    proposal = _valid_proposal()
    nodes = proposal["nodes"]
    assert isinstance(nodes, list)
    nodes[1]["parent_key"] = "part"
    return proposal


def _with_task_cycle() -> dict[str, object]:
    proposal = _valid_proposal()
    tasks = proposal["tasks"]
    assert isinstance(tasks, list)
    tasks[0]["dependencies"] = ["verify"]
    return proposal


@pytest.mark.parametrize(
    ("proposal", "error"),
    [
        (_without_requirements(), "at least one requirement"),
        (_without_project_root(), "project root"),
        (_without_verification_task(), "requirement_verification"),
        (_with_node_cycle(), "node parent graph contains a cycle"),
        (_with_task_cycle(), "task dependency graph contains a cycle"),
    ],
)
def test_non_materializable_proposals_are_rejected_before_state_mutation(
    proposal: dict[str, object],
    error: str,
) -> None:
    with pytest.raises(ValidationError, match=error):
        UniversalPlanProposal.model_validate(proposal)


def test_valid_proposal_allows_multiple_requirement_verification_tasks() -> None:
    proposal = UniversalPlanProposal.model_validate(_valid_proposal())

    assert [
        task.key
        for task in proposal.tasks
        if task.task_type == "requirement_verification"
    ] == ["verify", "verify-independent"]


class _InvalidThenValidModel:
    def __init__(self, invalid_proposal: dict[str, object]) -> None:
        self._invalid_proposal = invalid_proposal
        self.calls = 0

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        del prompt, max_tokens
        self.calls += 1
        proposal = self._invalid_proposal if self.calls == 1 else _valid_proposal()
        return json.dumps(proposal), 1, 1


@pytest.mark.parametrize(
    "invalid_proposal",
    [
        _without_requirements(),
        _without_project_root(),
        _without_verification_task(),
        _with_node_cycle(),
        _with_task_cycle(),
    ],
)
def test_schema_valid_but_non_materializable_output_gets_one_bounded_repair(
    invalid_proposal: dict[str, object],
) -> None:
    model = _InvalidThenValidModel(copy.deepcopy(invalid_proposal))

    state = UniversalPlanner(model=model).plan("Design a bounded mechanism.")

    assert model.calls == 2
    assert state.spec.normalized_engineering_intent == "A materializable proposal"


class _AlwaysInvalidModel:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        del prompt, max_tokens
        self.calls += 1
        return json.dumps(_without_requirements()), 1, 1


def test_persistently_non_materializable_output_uses_deterministic_fallback() -> None:
    model = _AlwaysInvalidModel()

    state = UniversalPlanner(model=model).plan("Design a bounded mechanism.")

    assert model.calls == 2
    assert state.spec.creating_actor == "lattice-universal-planner:deterministic"
    assert state.spec.requirements
