from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from design_planner import (
    CAPABILITY_REGISTRY,
    CapabilityPlan,
    CapabilityPlanner,
    ToolPlanNode,
    capability_descriptor,
    validate_tool_arguments,
)


class FakeModel:
    def __init__(self, *responses: dict) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        self.prompts.append(prompt)
        payload = json.dumps(self.responses.pop(0))
        return payload, 0, len(payload) // 4


def _response(brief: str, nodes: list[dict], *, method: str = "freeform") -> dict:
    node_ids = [node["id"] for node in nodes]
    return {
        "result_type": "plan",
        "plan": {
            "brief": brief,
            "components": [
                {
                    "id": "cmp-primary",
                    "name": "Primary component",
                    "function": "satisfy the stated brief",
                    "feature_ids": ["feat-primary"],
                }
            ],
            "features": [
                {
                    "id": "feat-primary",
                    "component_id": "cmp-primary",
                    "description": "primary geometry and validation",
                    "method": method,
                    "tool_node_ids": node_ids,
                }
            ],
            "tool_nodes": nodes,
            "readiness": "ready",
        },
    }


@pytest.mark.parametrize(
    ("brief", "nodes", "method"),
    [
        (
            "sculpt an ergonomic handle with bilateral symmetry",
            [
                {
                    "id": "tool-sculpt-handle",
                    "tool_id": 22,
                    "arguments": {
                        "component_id": "cmp-primary",
                        "cage": {"vertices": [], "edges": [], "faces": []},
                        "subdivision_level": 3,
                        "symmetry": "x",
                    },
                    "expected_evidence": ["serialized cage", "conversion error"],
                    "capability_tier": "approximate",
                }
            ],
            "freeform",
        ),
        (
            "patch the nonplanar housing gap and thicken outward by 2 mm",
            [
                {
                    "id": "tool-patch-gap",
                    "tool_id": 25,
                    "arguments": {
                        "boundary_refs": ["housing/free-edge-loop"],
                        "continuity": "tangent",
                    },
                    "expected_evidence": ["gap residual", "continuity achieved"],
                    "capability_tier": "approximate",
                },
                {
                    "id": "tool-thicken-shell",
                    "tool_id": 24,
                    "depends_on": ["tool-patch-gap"],
                    "arguments": {
                        "surface_node_id": "tool-patch-gap",
                        "thickness_mm": 2.0,
                        "direction": "outward",
                    },
                    "expected_evidence": ["topology check", "free edge count"],
                    "capability_tier": "approximate",
                },
            ],
            "hybrid",
        ),
        (
            "make a revolute hinge and sample its motion from 0 to 90 degrees",
            [
                {
                    "id": "tool-hinge-axis",
                    "tool_id": 35,
                    "arguments": {
                        "method": "cylinder",
                        "references": ["hinge/barrel"],
                    },
                    "expected_evidence": ["stable reference axis"],
                    "capability_tier": "exact",
                },
                {
                    "id": "tool-hinge-joint",
                    "tool_id": 27,
                    "depends_on": ["tool-hinge-axis"],
                    "arguments": {
                        "component_a": "cmp-primary",
                        "component_b": "cmp-lid",
                        "joint_type": "revolute",
                        "interface_a": "base-axis",
                        "interface_b": "lid-axis",
                        "lower_limit": 0,
                        "upper_limit": 90,
                    },
                    "expected_evidence": ["DOF", "joint limits"],
                    "capability_tier": "exact",
                },
                {
                    "id": "tool-drive-hinge",
                    "tool_id": 29,
                    "depends_on": ["tool-hinge-joint"],
                    "arguments": {
                        "joint_node_id": "tool-hinge-joint",
                        "start": 0,
                        "stop": 90,
                        "samples": 19,
                    },
                    "expected_evidence": ["sampled transforms"],
                    "capability_tier": "exact",
                },
            ],
            "parametric",
        ),
    ],
)
def test_fake_model_plans_arbitrary_non_recipe_briefs(brief, nodes, method) -> None:
    fake = FakeModel(_response(brief, nodes, method=method))

    response = CapabilityPlanner(model=fake).plan(brief)

    assert response.plan is not None
    assert response.plan.features[0].method == method
    assert [node.tool_id for node in response.plan.tool_nodes] == [
        node["tool_id"] for node in nodes
    ]
    assert "CAPABILITY REGISTRY" in fake.prompts[0]


def test_registry_is_canonical_for_every_advanced_tool_id() -> None:
    assert tuple(CAPABILITY_REGISTRY) == tuple(range(22, 37))
    assert capability_descriptor(22).name == "form_sculpt"
    assert capability_descriptor(31).tier == "inspection_only"
    with pytest.raises(ValueError, match="unknown advanced CAD tool ID"):
        capability_descriptor(37)


def test_tool_args_fail_closed_on_unknown_or_invalid_arguments() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        validate_tool_arguments(
            24,
            {
                "surface_node_id": "tool-surface",
                "thickness_mm": 2.0,
                "direction": "outward",
                "invented": True,
            },
        )
    with pytest.raises(ValidationError, match="greater than 0"):
        validate_tool_arguments(
            24,
            {
                "surface_node_id": "tool-surface",
                "thickness_mm": -1.0,
                "direction": "outward",
            },
        )


def test_node_rejects_dishonest_tier_and_plan_rejects_cycles() -> None:
    with pytest.raises(ValidationError, match="capability tier must be"):
        ToolPlanNode.model_validate(
            {
                "id": "tool-measure",
                "tool_id": 31,
                "arguments": {"measurement": "volume", "references": ["body"]},
                "expected_evidence": ["volume"],
                "capability_tier": "exact",
            }
        )
    raw = _response(
        "cyclic inspection",
        [
            {
                "id": "tool-measure-a",
                "tool_id": 31,
                "depends_on": ["tool-measure-b"],
                "arguments": {"measurement": "area", "references": ["a"]},
                "expected_evidence": ["area"],
                "capability_tier": "inspection_only",
            },
            {
                "id": "tool-measure-b",
                "tool_id": 31,
                "depends_on": ["tool-measure-a"],
                "arguments": {"measurement": "volume", "references": ["b"]},
                "expected_evidence": ["volume"],
                "capability_tier": "inspection_only",
            },
        ],
        method="reference_only",
    )["plan"]
    with pytest.raises(ValidationError, match="contains a cycle"):
        CapabilityPlan.model_validate(raw)


def test_missing_engineering_inputs_are_clarifications_not_refusal() -> None:
    brief = "design a moving load-bearing assembly"
    payload = _response(
        brief,
        [
            {
                "id": "tool-joint",
                "tool_id": 27,
                "arguments": {
                    "component_a": "cmp-primary",
                    "component_b": "cmp-secondary",
                    "joint_type": "slider",
                    "interface_a": "primary-guide",
                    "interface_b": "secondary-guide",
                },
                "expected_evidence": ["DOF"],
                "capability_tier": "exact",
            }
        ],
        method="parametric",
    )
    categories = [
        "interfaces",
        "dimensions",
        "materials",
        "process",
        "motion",
        "loads",
        "tolerances",
    ]
    payload["plan"]["readiness"] = "needs_clarification"
    payload["plan"]["clarification_needs"] = [
        {
            "category": category,
            "question": f"What {category} evidence applies?",
            "blocks_node_ids": ["tool-joint"],
        }
        for category in categories
    ]

    response = CapabilityPlanner(model=FakeModel(payload)).plan(brief)

    assert response.result_type == "plan"
    assert response.plan is not None
    assert [need.category for need in response.plan.clarification_needs] == categories


def test_invalid_first_response_is_retried_with_exact_validation_error() -> None:
    brief = "measure a housing"
    invalid = _response(
        brief,
        [
            {
                "id": "tool-invalid",
                "tool_id": 99,
                "arguments": {},
                "expected_evidence": ["nothing"],
                "capability_tier": "exact",
            }
        ],
    )
    valid = _response(
        brief,
        [
            {
                "id": "tool-measure",
                "tool_id": 31,
                "arguments": {"measurement": "bounding_box", "references": ["housing"]},
                "expected_evidence": ["bounding box"],
                "capability_tier": "inspection_only",
            }
        ],
        method="reference_only",
    )
    fake = FakeModel(invalid, valid)

    response = CapabilityPlanner(model=fake).plan(brief)

    assert response.plan is not None
    assert len(fake.prompts) == 2
    assert "unknown advanced CAD tool ID 99" in fake.prompts[1]


def test_all_tool_node_references_require_declared_dependencies() -> None:
    raw = _response(
        "section a body on a constructed plane",
        [
            {
                "id": "tool-plane",
                "tool_id": 34,
                "arguments": {"method": "offset", "references": ["base-plane"]},
                "expected_evidence": ["reference plane"],
                "capability_tier": "exact",
            },
            {
                "id": "tool-section",
                "tool_id": 32,
                "arguments": {"body_refs": ["body"], "plane_ref": "tool-plane"},
                "expected_evidence": ["section loops"],
                "capability_tier": "inspection_only",
            },
        ],
        method="reference_only",
    )["plan"]

    with pytest.raises(ValidationError, match="undeclared dependencies"):
        CapabilityPlan.model_validate(raw)
