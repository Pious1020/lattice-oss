from __future__ import annotations

from assembly_composer import analyze_assembly


def _part(part_id: str, **overrides):
    values = {
        "id": part_id,
        "name": part_id,
        "relative_motion_required": False,
        "fundamentally_different_material_required": False,
        "separate_for_assembly_or_service": False,
        "self_locating": True,
        "lead_in_chamfer": True,
        "access_visibility": True,
        "gravity_assisted": True,
        "single_axis_assembly": True,
        "mistake_proofed": True,
        "symmetric": True,
        "emphasized_asymmetry": False,
        "nests_or_tangles": False,
        "sharp_edges": False,
        "worker_safe": True,
        "modular": True,
        "serviceable": True,
        "disassemblable": True,
        "gripper_suitable": True,
        "fixture_suitable": True,
        "attributes": {
            "unnecessary_fastener": False,
            "captured_fastener": True,
            "unnecessary_adjustment": False,
        },
    }
    values.update(overrides)
    return values


def test_strict_minimum_uses_only_three_separation_questions() -> None:
    design = {
        "parts": [
            _part("base"),
            _part("cover"),
            _part("shaft", relative_motion_required=True),
            _part("seal", fundamentally_different_material_required=True),
            _part("service-door", separate_for_assembly_or_service=True),
        ],
        "operations": [
            {"name": "insert", "axis": "+Z"},
            {"name": "fasten", "axis": "+Z"},
        ],
        "production_volume": 50000,
    }

    result = analyze_assembly(design)

    assert result.theoretical_minimum_part_count == 4
    assert result.combination_opportunities == [["base", "cover"]]
    assert result.suitability.manual.status == "pass"
    assert result.suitability.robotic.status == "pass"
    assert result.suitability.high_speed.status == "pass"
    assert result.suitability.high_speed.basis == "heuristic"
    assert "universal automation cutoff" in result.suitability.high_speed.message
    assert result.upstream_dfma is not None


def test_part_quantities_are_counted_without_inventing_separation() -> None:
    result = analyze_assembly(
        {
            "parts": [
                _part("base"),
                _part("clips", quantity=4),
                _part("springs", quantity=2, relative_motion_required=True),
            ]
        }
    )

    assert result.actual_part_count == 7
    assert result.theoretical_minimum_part_count == 3
    assert result.combination_opportunities == [["base", "clips"]]


def test_missing_physical_and_process_evidence_is_not_evaluated() -> None:
    result = analyze_assembly({"parts": [{"id": "mystery"}]})

    assert result.theoretical_minimum_part_count is None
    assert result.combination_opportunities == []
    assert result.by_criterion("theoretical_minimum_part_count").status == "not_evaluated"
    assert result.by_criterion("self_location").status == "not_evaluated"
    assert result.by_criterion("handling").status == "not_evaluated"
    assert result.by_criterion("modularity_service_disassembly").status == "not_evaluated"
    assert result.suitability.manual.status == "not_evaluated"
    assert result.suitability.robotic.status == "not_evaluated"
    assert result.suitability.high_speed.status == "not_evaluated"


def test_analyzer_does_not_emit_invented_time_cost_efficiency_or_supplier_facts() -> None:
    result = analyze_assembly({"parts": [_part("one")], "operations": [{"name": "place", "axis": "+Z"}]})
    payload = result.model_dump(mode="json")
    serialized = str(payload).casefold()

    assert "handling_time" not in serialized
    assert "labor" not in serialized
    assert "supplier" not in serialized
    assert result.upstream_dfma["manual_efficiency"] is None
    volume_cost = next(
        finding
        for finding in result.upstream_dfma["findings"]
        if finding["rule_id"] == "volume_cost_fit"
    )
    assert volume_cost["status"] == "not_evaluated"
    assert volume_cost["evidence"] == {}


def test_variety_fasteners_connectors_and_orientation_are_deterministic() -> None:
    design = {
        "parts": [
            _part("a", fastener_type="M3", connector_type="JST", flex_interconnect=False),
            _part(
                "b",
                fastener_type="M4",
                connector_type="FFC",
                flex_interconnect=True,
                symmetric=False,
                emphasized_asymmetry=False,
                attributes={
                    "unnecessary_fastener": True,
                    "unnecessary_adjustment": True,
                },
            ),
        ]
    }

    result = analyze_assembly(design)

    assert result.by_criterion("part_hardware_variety").status == "warning"
    assert result.by_criterion("fastener_elimination_capture").status == "warning"
    assert result.by_criterion("adjustment_elimination").status == "warning"
    assert result.by_criterion("connectors").status == "warning"
    assert result.by_criterion("symmetry_orientation").status == "warning"


def test_partial_fastener_adjustment_and_type_evidence_is_not_evaluated() -> None:
    complete = _part("complete", standard_hardware=True, fastener_type="M3")
    incomplete = _part("incomplete", standard_hardware=True)
    incomplete["attributes"] = {}

    result = analyze_assembly({"parts": [complete, incomplete]})

    assert result.by_criterion("part_hardware_variety").status == "not_evaluated"
    assert result.by_criterion("fastener_elimination_capture").status == "not_evaluated"
    assert result.by_criterion("adjustment_elimination").status == "not_evaluated"


def test_stable_part_id_is_not_treated_as_part_type_evidence() -> None:
    result = analyze_assembly({"parts": [_part("stable-id", name="")]})

    assert result.by_criterion("part_hardware_variety").status == "not_evaluated"
