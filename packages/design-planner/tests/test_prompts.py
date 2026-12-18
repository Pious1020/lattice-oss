from design_state import check_integrity
from generation_loop import PartBrief

from design_planner.prompts import FEW_SHOT_PLANS, SYSTEM_INSTRUCTIONS, build_prompt
from design_planner.models import PlannerResponse, PlanningRequest
from design_planner.postcheck import postcheck_plan


def test_five_required_handwritten_few_shot_families_are_present() -> None:
    assert [shot["family"] for shot in FEW_SHOT_PLANS] == [
        "enclosure",
        "bracket assembly",
        "stand/holder",
        "hinged box",
        "multi-part organizer",
    ]
    assert all("Assumptions:" in shot["plan"] for shot in FEW_SHOT_PLANS)
    responses = [PlannerResponse.model_validate(shot["response"]) for shot in FEW_SHOT_PLANS]
    assert all(response.plan is not None for response in responses)
    assert all(postcheck_plan(response.plan) == [] for response in responses if response.plan)
    assert all(
        check_integrity(response.plan.state_entities()) == []
        for response in responses
        if response.plan
    )
    assert all(
        all(isinstance(brief, PartBrief) for brief in response.plan.part_briefs)
        for response in responses
        if response.plan
    )


def test_prompt_contains_full_schema_hardware_boundary_and_request() -> None:
    prompt = build_prompt(
        PlanningRequest(
            brief="wall-mounted headphone stand",
            dimensions_mm={"headband_width": 45.0},
        )
    )

    assert "PlannerResponse" in prompt
    assert '"headband_width":45.0' in prompt
    assert "M2, M2.5, M3, M4, or M5" in SYSTEM_INSTRUCTIONS
    assert "generation_loop.PartBrief" in SYSTEM_INSTRUCTIONS
    assert "runtime-only output_root and recipe_db_path" in SYSTEM_INSTRUCTIONS
