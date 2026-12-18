from __future__ import annotations

import copy
import json

import pytest

from design_state import check_integrity
from design_planner import DesignPlan, DesignPlanner, RefusalReport, postcheck_plan
from generation_loop import PartBrief
from model_router.router import Router


class CannedModel:
    def __init__(self, *responses: dict | str) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []
        self.max_tokens: list[int] = []

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        self.prompts.append(prompt)
        self.max_tokens.append(max_tokens)
        response = self.responses.pop(0)
        text = response if isinstance(response, str) else json.dumps(response)
        return text, len(prompt) // 4, len(text) // 4


def canned_plan(brief: str, *, slug: str = "body") -> dict:
    component_id = f"cmp-{slug}"
    return {
        "result_type": "plan",
        "plan": {
            "project": {
                "id": "prj-canned",
                "title": "Canned mechanical design",
                "created_at": "1970-01-01T00:00:00Z",
                "job_class": "adapter_plate",
                "components": [component_id],
            },
            "brief": {
                "id": f"brf-{slug}",
                "project": "prj-canned",
                "text": brief,
                "product_family": "adapter_plate",
            },
            "frames": [
                {
                    "id": f"frm-{slug}",
                    "name": f"{slug.replace('-', ' ').title()} datum",
                }
            ],
            "components": [
                {
                    "id": component_id,
                    "name": slug.replace("-", " ").title(),
                    "kind": "generated",
                    "frame": f"frm-{slug}",
                    "role": "primary structure",
                    "approximate_envelope": {
                        "min": [0.0, 0.0, 0.0],
                        "max": [100.0, 60.0, 20.0],
                    },
                    "quantity": 1,
                    "generation_brief_id": slug,
                }
            ],
            "interfaces": [],
            "part_briefs": [
                {
                    "brief_id": slug,
                    "title": slug.replace("-", " ").title(),
                    "category": "adapter_plate",
                    "description": (
                        "Generate one FDM primary structure inside a 100 x 60 x 20 mm "
                        "envelope. Use 2.4 mm nominal walls and 1.2 mm edge fillets. "
                        "Verify a watertight positive-volume solid and the stated envelope."
                    ),
                    "parameters": {
                        "width_mm": 100.0,
                        "depth_mm": 60.0,
                        "height_mm": 20.0,
                        "wall_thickness_mm": 2.4,
                    },
                    "assertions": [
                        {
                            "fact": "bbox_size_x_mm",
                            "operator": "within",
                            "expected": 100.0,
                            "tolerance": 0.5,
                        },
                        {
                            "fact": "bbox_size_y_mm",
                            "operator": "within",
                            "expected": 60.0,
                            "tolerance": 0.5,
                        },
                        {
                            "fact": "bbox_size_z_mm",
                            "operator": "within",
                            "expected": 20.0,
                            "tolerance": 0.5,
                        },
                    ],
                    "fasteners": [],
                    "process": "FDM",
                }
            ],
            "assembly_pose_plan": [],
            "assumptions": [
                {
                    "id": f"asu-{slug}-wall",
                    "text": "Nominal wall thickness is 2.4 mm.",
                    "reason": "No manufacturing wall thickness was supplied.",
                    "confidence": "high",
                    "affects": [component_id, f"spec-{slug}"],
                }
            ],
        },
    }


@pytest.mark.parametrize(
    ("brief", "slug"),
    [
        ("wall-mounted headphone stand", "headphone-stand"),
        ("desk organizer with two drawers", "desk-organizer"),
        ("case for this PCB", "pcb-case"),
        ("desk phone dock with cable slot", "phone-dock"),
        ("bicycle light mount for a 31.8 mm handlebar", "bicycle-mount"),
        ("wall hook rated for a coat", "wall-hook"),
        ("hinged small-parts box", "hinged-box"),
        ("monitor stand riser", "monitor-riser"),
        ("build me a house", "house"),
        ("perpetual motion machine", "perpetual-motion"),
    ],
)
def test_ten_canned_briefs_never_produce_garbage(brief: str, slug: str) -> None:
    fake = CannedModel(canned_plan(brief, slug=slug))

    result = DesignPlanner(model=fake).plan(brief)

    if brief in {"build me a house", "perpetual motion machine"}:
        assert isinstance(result, RefusalReport)
        assert result.questions
        assert result.suggested_scope
        assert fake.prompts == []
    else:
        assert isinstance(result, DesignPlan)
        assert postcheck_plan(result) == []
        assert check_integrity(result.state_entities()) == []
        assert all(isinstance(item, PartBrief) for item in result.part_briefs)
        assert result.assumptions
        assert all(
            assumption.confidence in {"low", "medium", "high"} for assumption in result.assumptions
        )
        assert fake.max_tokens == [8192]


def test_one_retry_feeds_pydantic_validation_error_back() -> None:
    invalid = {"result_type": "plan", "plan": {"components": []}}
    fake = CannedModel(invalid, canned_plan("simple bracket", slug="bracket"))

    result = DesignPlanner(model=fake).plan("simple bracket")

    assert isinstance(result, DesignPlan)
    assert len(fake.prompts) == 2
    assert "VALIDATION RETRY" in fake.prompts[1]
    assert "Field required" in fake.prompts[1]


def test_router_layout_proposal_route_is_used_offline() -> None:
    fake = CannedModel(canned_plan("simple bracket", slug="routed-bracket"))
    router = Router(models={"mid": fake})

    result = DesignPlanner(router=router).plan("simple bracket")

    assert isinstance(result, DesignPlan)
    assert router.ledger.calls[0]["task"] == "layout_proposal"
    assert router.ledger.calls[0]["tier"] == "mid"


def test_invalid_json_twice_returns_refusal_instead_of_raising() -> None:
    fake = CannedModel("not json", "still not json")

    result = DesignPlanner(model=fake).plan("small tray")

    assert isinstance(result, RefusalReport)
    assert len(fake.prompts) == 2
    assert result.validation_errors


def test_postcheck_rejects_nonfinite_or_nonpositive_envelopes() -> None:
    raw = canned_plan("tray", slug="tray")["plan"]
    raw["components"][0]["approximate_envelope"]["max"][0] = float("inf")
    raw["components"][0]["approximate_envelope"]["max"][2] = 0.0
    plan = DesignPlan.model_validate(raw)

    errors = postcheck_plan(plan)

    assert any("finite" in error for error in errors)
    assert any("positive X, Y, and Z" in error for error in errors)


def test_generation_brief_is_directly_consumable_and_runtime_paths_are_caller_owned(
    tmp_path,
) -> None:
    plan = DesignPlan.model_validate(canned_plan("tray", slug="tray")["plan"])

    brief = plan.part_briefs[0]
    assert PartBrief.from_mapping(brief.spec_dict()).spec_dict() == brief.spec_dict()
    executable = plan.executable_part_briefs(
        output_root=tmp_path / "runs",
        recipe_db_path=tmp_path / "recipes.db",
    )
    assert executable[0].output_root == tmp_path / "runs"
    assert executable[0].recipe_db_path == tmp_path / "recipes.db"


def test_postcheck_rejects_model_authored_runtime_paths_and_envelope_drift() -> None:
    raw = canned_plan("tray", slug="tray")["plan"]
    raw["part_briefs"][0]["output_root"] = "/tmp/model-controlled"
    raw["part_briefs"][0]["assertions"][0]["expected"] = 80.0
    plan = DesignPlan.model_validate(raw)

    errors = postcheck_plan(plan)

    assert any("model-authored runtime paths" in error for error in errors)
    assert any("does not agree with its component envelope" in error for error in errors)


def test_postcheck_rejects_unknown_component_reference() -> None:
    raw = canned_plan("two plates", slug="plate")["plan"]
    raw["interfaces"] = [
        {
            "a": {
                "id": "ifc-plate-top",
                "component": "cmp-plate",
                "kind": "plane_contact",
                "frame": "frm-plate",
                "stable_key": "plate/top",
            },
            "b": {
                "id": "ifc-ghost-bottom",
                "component": "cmp-ghost",
                "kind": "plane_contact",
                "frame": "frm-ghost",
                "stable_key": "ghost/bottom",
            },
            "mate": {
                "id": "mate-plate-ghost",
                "kind": "plane_on_plane",
                "a": {"component": "cmp-plate", "interface": "ifc-plate-top"},
                "b": {"component": "cmp-ghost", "interface": "ifc-ghost-bottom"},
            },
            "clearance_mm": 0.2,
        }
    ]
    plan = DesignPlan.model_validate(raw)

    assert any("missing component cmp-ghost" in error for error in postcheck_plan(plan))


def test_postcheck_rejects_fastener_absent_from_recipe_hardware_table() -> None:
    raw = copy.deepcopy(canned_plan("clamp", slug="clamp")["plan"])
    raw["components"][0]["fastener"] = {
        "standard": "DIN 912",
        "thread": "M6",
        "length_mm": 20.0,
    }
    plan = DesignPlan.model_validate(raw)

    errors = postcheck_plan(plan)

    assert any("unsupported fastener 'M6'" in error for error in errors)


def test_postcheck_failure_is_returned_as_structured_refusal() -> None:
    response = canned_plan("clamp", slug="clamp")
    response["plan"]["components"][0]["fastener"] = {
        "standard": "DIN 912",
        "thread": "M8",
        "length_mm": 20.0,
    }

    result = DesignPlanner(model=CannedModel(response)).plan("clamp")

    assert isinstance(result, RefusalReport)
    assert "deterministic buildability" in result.reasons[0]
    assert any("M8" in error for error in result.validation_errors)


def test_dimensions_must_be_finite_and_positive() -> None:
    result = DesignPlanner(model=CannedModel()).plan(
        "small tray", dimensions_mm={"width": float("nan")}
    )

    assert isinstance(result, RefusalReport)
    assert "planning request is invalid" in result.reasons[0]


def test_worked_example_in_the_prompt_validates():
    """The prompt's worked example must pass the validator it teaches.

    An invalid example would train the model to produce output the host rejects,
    which is worse than no example. It is asserted rather than trusted so it
    cannot drift as the contract changes.
    """

    from design_planner.universal_prompt import UNIVERSAL_PLANNER_WORKED_EXAMPLE
    from design_planner.universal_planner import UniversalPlanProposal

    proposal = UniversalPlanProposal.model_validate(UNIVERSAL_PLANNER_WORKED_EXAMPLE)
    # It must actually demonstrate the things that were being got wrong:
    # more than one part, and an interface with two real part endpoints.
    parts = [n for n in proposal.nodes if n.node_type == "part"]
    interfaces = [n for n in proposal.nodes if n.node_type == "interface"]
    assert len(parts) >= 2
    assert interfaces, "the example must demonstrate an interface node"
    for node in interfaces:
        assert len(node.endpoint_keys) == 2
        assert node.relationship_type
        endpoints = {n.key for n in parts}
        assert set(node.endpoint_keys) <= endpoints
    # And a verification task, the other invariant that was omitted.
    assert any(t.task_type == "requirement_verification" for t in proposal.tasks)


def test_prompt_hash_covers_every_instruction_sent():
    """Provenance must not report "unchanged" for changed instructions.

    The recorded hash previously covered only the system prompt while the built
    prompt also carried the graph contract and worked example, so a run whose
    instructions had changed recorded an unchanged hash.
    """

    from design_planner.universal_prompt import (
        UNIVERSAL_PLANNER_GRAPH_CONTRACT,
        UNIVERSAL_PLANNER_PROMPT_HASH,
        UNIVERSAL_PLANNER_SYSTEM_PROMPT,
        build_universal_prompt,
    )
    from design_state import content_sha256

    built = build_universal_prompt("a 10 mm shaft", {"type": "object"})
    assert UNIVERSAL_PLANNER_SYSTEM_PROMPT in built
    assert UNIVERSAL_PLANNER_GRAPH_CONTRACT in built
    # A hash over the system prompt alone would not change when the contract
    # does; assert it is not that.
    assert UNIVERSAL_PLANNER_PROMPT_HASH != content_sha256(
        UNIVERSAL_PLANNER_SYSTEM_PROMPT
    )
