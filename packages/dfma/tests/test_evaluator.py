from dfma import (
    DesignInput,
    OperationInput,
    PartInput,
    ToleranceInput,
    ToleranceStackInput,
    Status,
    evaluate,
)


def test_theoretical_minimum_and_boothroyd_questions():
    design = DesignInput(parts=(
        PartInput("base", relative_motion_required=False, fundamentally_different_material_required=False, separate_for_assembly_or_service=False, evidence_ref="design-state-1"),
        PartInput("shaft", relative_motion_required=True, fundamentally_different_material_required=False, separate_for_assembly_or_service=True, evidence_ref="design-state-1"),
    ))
    result = evaluate(design)
    assert result.theoretical_min_part_count == 2
    assert result.by_rule("boothroyd_relative_motion_required").status == Status.WARNING
    assert result.by_rule("boothroyd_fundamentally_different_material_required").status == Status.PASS


def test_widest_functional_tolerance_and_stack_are_measurement_backed():
    design = DesignInput(
        parts=(PartInput("p", tolerance=ToleranceInput("hole", plus=0.2, minus=0.2, capability=0.3, evidence_ref="cmm-1")),),
        tolerance_stacks=(ToleranceStackInput("fit", (0.1, 0.2), required_max=0.4, evidence_ref="stack-1"),),
    )
    result = evaluate(design)
    assert result.by_rule("functional_tolerance:p").status == Status.PASS
    assert result.by_rule("tolerance_stack:fit").status == Status.PASS
    assert result.by_rule("functional_tolerance:p").classification.value == "measurement_backed"

    declared = evaluate(DesignInput(parts=(PartInput("p", tolerance=ToleranceInput("hole", plus=0.2, minus=0.2, capability=0.3)),)))
    assert declared.by_rule("functional_tolerance:p").classification.value == "deterministic"
    assert declared.by_rule("functional_tolerance:p").status == Status.NOT_EVALUATED


def test_manual_efficiency_never_infers_times():
    base = PartInput("p", relative_motion_required=False, fundamentally_different_material_required=False, separate_for_assembly_or_service=False)
    no_times = evaluate(DesignInput(parts=(base,), operations=(OperationInput("insert"),)))
    assert no_times.manual_efficiency is None
    assert no_times.by_rule("manual_efficiency").status == Status.NOT_EVALUATED
    measured = evaluate(DesignInput(parts=(base,), operations=(OperationInput("insert", handling_time_s=2, insertion_time_s=3, time_evidence_ref="video-1"),)))
    assert measured.manual_efficiency == 0.6
    assert measured.by_rule("manual_efficiency").classification.value == "measurement_backed"
    assert measured.by_rule("manual_efficiency").status == Status.NOT_EVALUATED
    explicit_without_flag = evaluate(DesignInput(parts=(base,), operations=(OperationInput("insert", handling_time_s=2, insertion_time_s=3),)))
    assert explicit_without_flag.manual_efficiency is None
    with_ref = evaluate(DesignInput(parts=(base,), operations=(OperationInput("insert", handling_time_s=2, insertion_time_s=3, time_evidence_ref="video-1"),)))
    assert with_ref.manual_efficiency == 0.6
    threshold = evaluate(DesignInput(
        parts=(base,),
        operations=(OperationInput(
            "insert", handling_time_s=2, insertion_time_s=3, time_evidence_ref="video-1"
        ),),
        manual_efficiency_min=0.7,
    ))
    assert threshold.by_rule("manual_efficiency").status == Status.FAIL


def test_handling_and_automation_findings():
    p = PartInput("p", nests_or_tangles=True, sharp_edges=False, worker_safe=True, gripper_suitable=True, fixture_suitable=True, evidence_ref="handling-study-1")
    result = evaluate(DesignInput(parts=(p,)))
    assert result.by_rule("nests_or_tangles").status == Status.FAIL
    assert result.by_rule("automation_handling").status == Status.PASS


def test_standard_material_and_fastener_variety():
    design = DesignInput(parts=(
        PartInput("a", material_standard=True, fastener_type="M3", is_fastener=True, evidence_ref="catalog-1"),
        PartInput("b", material_standard=False, fastener_type="M4", is_fastener=True, evidence_ref="catalog-2"),
    ))
    result = evaluate(design)
    assert result.by_rule("standard_material:a").status == Status.PASS
    assert result.by_rule("standard_material:b").status == Status.WARNING
    assert result.by_rule("fastener_variety").status == Status.WARNING


def test_quantities_and_required_rule_coverage():
    p = PartInput("p", quantity=3, relative_motion_required=True,
                  fundamentally_different_material_required=False,
                  separate_for_assembly_or_service=False)
    result = evaluate(DesignInput(parts=(p,)))
    assert result.summary["part_count"] == 3
    assert result.theoretical_min_part_count == 3
    required = {
        "simultaneous_design_manufacturing", "material_geometry_tolerance_process",
        "standard_common_parts_hardware", "part_count", "boothroyd_relative_motion_required",
        "boothroyd_fundamentally_different_material_required", "boothroyd_separate_for_assembly_or_service",
        "functional_tolerance:p", "volume_cost_fit", "fastener_variety", "part_type_variety",
        "unnecessary_fasteners_adjustments", "multifunctional", "near_net_shape", "self_locating",
        "lead_in_chamfer", "access_visibility", "gravity_assisted", "single_axis_assembly",
        "mistake_proofed", "symmetric", "emphasized_asymmetry", "nests_or_tangles", "sharp_edges",
        "worker_safe", "flex_interconnects", "robust_connectors", "modular", "serviceable", "disassemblable", "repairable",
        "automation_handling",
    }
    assert required <= {f.rule_id for f in result.findings}


def test_pass_findings_always_expose_evidence():
    part = PartInput(
        "p",
        evidence_ref="state-generation-1",
        relative_motion_required=False,
        fundamentally_different_material_required=False,
        separate_for_assembly_or_service=False,
        material_standard=True,
        standard_part=True,
        is_fastener=False,
        multifunctional=True,
        near_net_shape=True,
        self_locating=True,
        lead_in_chamfer=True,
        access_visibility=True,
        gravity_assisted=True,
        single_axis_assembly=True,
        mistake_proofed=True,
        symmetric=True,
        emphasized_asymmetry=True,
        nests_or_tangles=False,
        sharp_edges=False,
        worker_safe=True,
        modular=True,
        serviceable=True,
        disassemblable=True,
        repairable=True,
        gripper_suitable=True,
        fixture_suitable=True,
        attributes={"unnecessary_fastener": False, "unnecessary_adjustment": False},
    )
    result = evaluate(DesignInput(parts=(part,)))
    assert all(finding.evidence for finding in result.findings if finding.status == Status.PASS)
