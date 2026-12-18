from __future__ import annotations

import json
from pathlib import Path

from design_planner import UniversalPlanner, allocate_task_competencies
from design_state import (
    DEFAULT_COMPETENCY_TAXONOMY,
    NORMATIVE_ENGINEERING_AREAS,
    competency_taxonomy_json,
)


def test_universal_planner_populates_program_from_canonical_ids() -> None:
    state = UniversalPlanner().plan(
        "Design a weather-exposed mechanical system with service access and 2 kN load.",
        use_model=False,
        created_at="2026-07-25T12:34:56Z",
    )
    program = state.engineering_program
    assert program is not None

    assert program.project_id == state.spec.project_id
    assert program.revision_id == state.spec.revision_id
    assert set(program.requirement_graph.requirement_ids) == {
        requirement.id for requirement in state.spec.requirements
    }
    assert set(program.analysis_graph.task_ids) == {
        task.id for task in state.spec.tasks
    }
    assert set(program.product_definition_graph.node_ids) <= {
        node.id for node in state.graph.nodes
    }
    assert set(program.product_definition_graph.edge_ids) <= {
        edge.id for edge in state.graph.edges
    }
    assert program.capability_registry.records
    capability = program.capability_registry.records[0]
    assert capability.applicability.stages
    assert capability.version
    assert capability.provenance.source_identity
    assert capability.tests
    assert capability.security.containment
    assert capability.limits
    assert capability.acquisition.mode == "built_in"


def test_taxonomy_covers_every_declared_normative_area_without_object_gates() -> None:
    taxonomy = DEFAULT_COMPETENCY_TAXONOMY
    covered = {
        area
        for competency in taxonomy.competencies
        for area in competency.normative_areas
    }
    assert covered >= set(NORMATIVE_ENGINEERING_AREAS)
    forbidden_object_families = {
        "bracket",
        "enclosure",
        "gearbox",
        "hinge",
        "robot",
        "vehicle",
        "widget",
    }
    for competency in taxonomy.competencies:
        gate_text = " ".join(
            (
                competency.id,
                competency.name,
                *competency.stage_signals,
                *competency.method_signals,
                *competency.output_signals,
                *competency.risk_signals,
            )
        ).casefold()
        assert not any(noun in gate_text for noun in forbidden_object_families)


def test_task_allocator_consumes_stage_method_outputs_and_risks() -> None:
    allocation = allocate_task_competencies(
        {
            "id": "task-structural-proof",
            "stage": "analysis_and_simulation",
            "method": "finite element stress analysis with mesh convergence",
            "expected_outputs": ["stress report", "margin of safety"],
            "risks": ["fatigue crack", "catastrophic strength failure"],
        },
        available_proficiency={
            "competency-stress-strength-stability": 2,
            "competency-structural-simulation": 3,
        },
    )
    by_id = {
        requirement.competency_id: requirement
        for requirement in allocation.requirements
    }

    assert "competency-stress-strength-stability" in by_id
    assert "competency-structural-simulation" in by_id
    assert "competency-fatigue-fracture" in by_id
    assert by_id["competency-stress-strength-stability"].matched_signals
    assert by_id["competency-fatigue-fracture"].risk_drivers
    assert by_id["competency-fatigue-fracture"].required_level >= 3
    assert by_id["competency-fatigue-fracture"].gap >= 3
    assert by_id["competency-structural-simulation"].gap == 0


def test_checked_in_taxonomy_is_deterministic_export() -> None:
    contract = (
        Path(__file__).resolve().parents[3]
        / "contracts"
        / "mechanical-engineering-competencies.v1.json"
    )
    encoded = competency_taxonomy_json()

    assert contract.read_text(encoding="utf-8") == encoded
    assert json.loads(encoded)["version"] == "1.0.0"
