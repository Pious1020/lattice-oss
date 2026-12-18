from __future__ import annotations

from pathlib import Path

import pytest

from design_intent import evaluate_rules
from design_state import DesignBrief, PartSpec
from generation_loop import PartBrief
from validator.checks import CheckContext, chk_wall_thickness

from agent_orchestrator.adapter_intake import plan_adapter_plate_state
from agent_orchestrator.enclosure_intake import plan_enclosure_state
from agent_orchestrator.generated_cad import GeneratedCadRequest
from agent_orchestrator.manufacturing import infer_manufacturing_process


def _generated_brief(text: str) -> PartBrief:
    return GeneratedCadRequest.from_text(text).to_part_brief(output_root=Path("runs"))


def _wall_spec(*, process: str, wall_mm: float) -> PartSpec:
    return PartSpec(
        id=f"spec-{process.casefold().replace('_', '-')}",
        component="cmp-part",
        description="wall process fixture",
        must_satisfy_interfaces=[],
        parameters={"wall_mm": wall_mm},
        process=process,
    )


def test_process_inference_requires_explicit_unambiguous_language() -> None:
    assert infer_manufacturing_process("CNC machined aluminum piston").process == "CNC"
    assert infer_manufacturing_process("FDM printed PLA bracket").process == "FDM"
    assert infer_manufacturing_process("SLA resin-printed housing").process == "SLA"
    assert infer_manufacturing_process("sheet metal laser-cut and bent cover").process == (
        "sheet"
    )
    assert infer_manufacturing_process("injection molded ABS housing").process == (
        "injection_molded"
    )

    material_only = infer_manufacturing_process("forged aluminum engine piston")
    assert material_only.process == "unknown"
    assert material_only.status == "unspecified"

    generic_print = infer_manufacturing_process("3D printed prototype bracket")
    assert generic_print.process == "unknown"
    assert generic_print.status == "unspecified"

    ambiguous = infer_manufacturing_process("make this by FDM or CNC machining")
    assert ambiguous.process == "unknown"
    assert ambiguous.status == "ambiguous"
    assert ambiguous.evidence


def test_generated_brief_carries_process_and_provenance_without_defaulting() -> None:
    piston = _generated_brief(
        "Experimental generated CAD: an engine piston with three ring grooves"
    )
    assert piston.process == "unknown"
    assert piston.process_source == "unspecified"
    assert piston.process_evidence == ()

    machined = _generated_brief(
        "Experimental generated CAD: CNC machine an aluminum engine piston"
    )
    assert machined.process == "CNC"
    assert machined.process_source == "explicit"
    assert machined.process_evidence

    default_brief = PartBrief(
        brief_id="unknown-process",
        title="Unknown process",
        category="fixture",
        description="No manufacturing process is stated.",
        parameters={},
        assertions=(),
        allow_no_assertions=True,
    )
    assert default_brief.process == "unknown"
    assert default_brief.process_source == "unspecified"


def test_unknown_process_is_visible_and_does_not_run_fdm_rules() -> None:
    findings = evaluate_rules(
        {
            "process": "unknown",
            "process_source": "unspecified",
            "minimum_wall_mm": 1.003,
        }
    )
    by_check = {item.check: item for item in findings}

    assert by_check["design-intent-manufacturing-process"].status == "not_evaluated"
    assert "design-intent-fdm-min-wall" not in by_check

    result = chk_wall_thickness(
        CheckContext(spec=_wall_spec(process="unknown", wall_mm=1.003))
    )[0]
    assert result.status == "not_evaluated"
    assert result.measured["minimum_required_mm"] is None
    assert result.measured["process"] == "unknown"


def test_each_known_process_keeps_its_own_wall_rejection() -> None:
    fdm = chk_wall_thickness(
        CheckContext(spec=_wall_spec(process="FDM", wall_mm=1.5))
    )[0]
    cnc_too_thin = chk_wall_thickness(
        CheckContext(spec=_wall_spec(process="CNC", wall_mm=0.9))
    )[0]
    cnc_above_threshold = chk_wall_thickness(
        CheckContext(
            spec=_wall_spec(process="CNC", wall_mm=1.003),
            facts={"min_wall_mm_est": 1.003},
        )
    )[0]

    assert fdm.status == "fail"
    assert fdm.measured["minimum_required_mm"] == 1.6
    assert cnc_too_thin.status == "fail"
    assert cnc_too_thin.measured["minimum_required_mm"] == 1.0
    assert cnc_above_threshold.status != "fail"

    fdm_intent = {
        item.check: item
        for item in evaluate_rules({"process": "FDM", "minimum_wall_mm": 1.5})
    }
    cnc_failing_intent = {
        item.check: item
        for item in evaluate_rules({"process": "CNC", "minimum_wall_mm": 0.9})
    }
    cnc_passing_intent = {
        item.check: item
        for item in evaluate_rules({"process": "CNC", "minimum_wall_mm": 1.003})
    }
    assert fdm_intent["design-intent-fdm-min-wall"].status == "fail"
    assert cnc_failing_intent["design-intent-cnc-min-wall"].status == "fail"
    assert cnc_passing_intent["design-intent-cnc-min-wall"].status == "pass"


def test_adapter_intake_derives_process_and_leaves_unknown_explicit() -> None:
    cnc_brief = DesignBrief(
        id="brf-cnc-adapter",
        project="prj-process",
        text="CNC machine an adapter plate",
        product_family="adapter_plate",
        params={"plate_thickness_mm": 1.1},
    )
    cnc_entities, _ = plan_adapter_plate_state(cnc_brief)
    cnc_spec = next(item for item in cnc_entities if isinstance(item, PartSpec))
    assert cnc_spec.process == "CNC"
    assert cnc_spec.process_source == "explicit"

    unknown_brief = DesignBrief(
        id="brf-unknown-adapter",
        project="prj-process",
        text="make an adapter plate",
        product_family="adapter_plate",
        params={"plate_thickness_mm": 1.1},
    )
    unknown_entities, _ = plan_adapter_plate_state(unknown_brief)
    unknown_spec = next(item for item in unknown_entities if isinstance(item, PartSpec))
    assert unknown_spec.process == "unknown"
    assert unknown_spec.process_source == "unspecified"
    assert chk_wall_thickness(CheckContext(spec=unknown_spec))[0].status == (
        "not_evaluated"
    )

    fdm_brief = DesignBrief(
        id="brf-fdm-adapter",
        project="prj-process",
        text="FDM print an adapter plate",
        product_family="adapter_plate",
        params={"plate_thickness_mm": 1.1},
    )
    fdm_entities, _ = plan_adapter_plate_state(fdm_brief)
    fdm_spec = next(item for item in fdm_entities if isinstance(item, PartSpec))
    result = chk_wall_thickness(CheckContext(spec=fdm_spec))[0]
    assert result.status == "fail"
    assert result.measured["minimum_required_mm"] == 1.6


def test_enclosure_template_declares_fdm_without_restoring_a_global_default() -> None:
    brief = DesignBrief(
        id="brf-template-enclosure",
        project="prj-process",
        text="Design an electronics enclosure",
        product_family="electronics_enclosure",
        params={},
    )

    entities, _ = plan_enclosure_state(brief)
    specs = [item for item in entities if isinstance(item, PartSpec)]

    assert len(specs) == 2
    assert {item.process for item in specs} == {"FDM"}
    assert {item.process_source for item in specs} == {"template"}
    assert all(
        "electronics_enclosure canonical template" in item.process_evidence
        for item in specs
    )
    assert infer_manufacturing_process("an engine piston").process == "unknown"


def test_enclosure_template_rejects_an_incompatible_explicit_process() -> None:
    brief = DesignBrief(
        id="brf-cnc-enclosure",
        project="prj-process",
        text="CNC machine an electronics enclosure",
        product_family="electronics_enclosure",
        params={},
    )

    with pytest.raises(
        ValueError,
        match="electronics_enclosure template supports only FDM; brief requested CNC",
    ):
        plan_enclosure_state(brief)
