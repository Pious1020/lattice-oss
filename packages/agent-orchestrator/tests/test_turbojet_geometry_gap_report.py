from __future__ import annotations

import json

from design_planner._retired_engine_boms import turbojet_project_state

from agent_orchestrator.full_plan import turbojet_geometry_gap_report
from recipe_library.schema import (
    CompatibilitySignature,
    ExpectedOutput,
    LicenseDecision,
    ParameterSpec,
    Provenance,
    RecipeRecord,
    make_source,
)
from recipe_library.selection import discovered_recipe_records


TURBOJET_ENGINE = (
    "a single-spool turbojet: 8-stage axial compressor, annular combustor, "
    "2-stage turbine, 400 mm overall diameter, 1200 mm length, with shaft, "
    "bearings, and casing."
)


def _plan():
    """The 24-part turbojet plan, from the RETIRED hardcoded BOM.

    The production planner no longer synthesises a turbojet BOM: two regex-matched
    BOMs were removed on 2026-07-30 because they capped the product at two families
    AND masked model failures -- a failed graph call was silently replaced by the
    hardcoded list and the run looked successful.

    This report's job is to say which parts of a plan lack a generator, and that is
    still worth testing against a known 24-part plan. The plan now comes from the
    retired fixture rather than from production, so the report is exercised without a
    hardcoded BOM existing in the product.
    """

    return turbojet_project_state(TURBOJET_ENGINE)


def test_turbojet_report_preserves_real_plan_counts_and_zero_verified_geometry() -> None:
    report = turbojet_geometry_gap_report(_plan())

    assert report.planned_parts == 24
    assert report.planned_interfaces == 33
    assert report.planned_tasks == 51
    assert report.parts_attempted == 0
    assert report.parts_with_verified_solid == 0
    assert report.parts_blocked == 24
    assert report.raw_authoring_used is False
    assert len(report.parts) == 24
    assert all(not part.attempted for part in report.parts)
    assert all(not part.verified_solid for part in report.parts)
    # Not every part is blocked for the SAME reason any more, and that is a real
    # change rather than a regression: a rolling-element bearing recipe entered the
    # tracked catalogue on 2026-07-30, so `Bearing set` now has a compatible
    # generator and is blocked on unallocated part parameters instead of on a
    # missing generator. Nothing is attempted or verified either way.
    assert {part.blocker_code for part in report.parts} <= {
        "no_bounded_generator",
        "part_parameters_not_allocated",
    }
    covered = [part.part_name for part in report.parts if part.existing_generator_covers]
    assert all(
        part.blocker_code == "part_parameters_not_allocated"
        for part in report.parts
        if part.existing_generator_covers
    )
    assert all(
        part.blocker_code == "no_bounded_generator"
        for part in report.parts
        if not part.existing_generator_covers
    )
    # A covered part must never be reported as attempted or verified: having a
    # generator is not having geometry.
    assert covered and all(
        not part.attempted and not part.verified_solid for part in report.parts
    )


def test_turbojet_report_lists_all_24_parts_and_precise_generator_gaps() -> None:
    report = turbojet_geometry_gap_report(_plan())
    by_family: dict[str, list[str]] = {}
    for part in report.parts:
        by_family.setdefault(part.required_generator_family, []).append(part.part_name)
        assert part.generator_requirement
        # Coverage and matching recipe ids must agree with each other. A part
        # reported as covered with no matching recipe, or vice versa, would make the
        # report self-contradictory.
        assert bool(part.existing_generator_covers) == bool(part.matching_recipe_ids)

    assert by_family == {
        "annular_combustor": ["Annular combustor"],
        "axial_compressor_rotor": [f"Compressor rotor stage {index}" for index in range(1, 9)],
        "axial_compressor_stator": [f"Compressor stator stage {index}" for index in range(1, 9)],
        "axial_turbine_rotor": ["Turbine rotor stage 1", "Turbine rotor stage 2"],
        "axial_turbine_stator": ["Turbine stator stage 1", "Turbine stator stage 2"],
        "rolling_element_bearing_set": ["Bearing set"],
        "turbojet_casing": ["Casing"],
        "turbojet_spool_shaft": ["Shaft"],
    }


def test_current_recipe_inventory_is_dynamic_and_does_not_false_cover_aero_parts() -> None:
    report = turbojet_geometry_gap_report(_plan())
    current = discovered_recipe_records()

    assert {item.recipe_id for item in report.recipe_inventory} == {
        record.recipe_id for record in current
    }
    assert {item.source_sha256 for item in report.recipe_inventory} == {
        record.source.sha256 for record in current
    }
    assert {item.part_family for item in report.recipe_inventory} >= {
        "camshaft_lobe",
        "connecting_rod",
        "crankshaft_throw",
        "cylinder_liner",
        "piston",
        "spur_gear",
        "wrist_pin",
    }
    shaft = next(item for item in report.parts if item.part_name == "Shaft")
    casing = next(item for item in report.parts if item.part_name == "Casing")
    assert shaft.existing_generator_covers is False
    assert casing.existing_generator_covers is False


def test_new_recipe_family_is_seen_without_editing_a_family_allowlist(monkeypatch) -> None:
    source = "def build(params):\n    return params\n"
    new_record = RecipeRecord(
        recipe_id="rcp-test-axial-compressor-rotor-v1",
        display_name="Bounded axial compressor rotor",
        compatibility=CompatibilitySignature(
            part_family="axial_compressor_rotor",
            features=("blade_row", "rotor_disk"),
        ),
        parameters=(
            ParameterSpec(
                key="outer_diameter_mm",
                kind="number",
                unit="mm",
                minimum=20.0,
                maximum=500.0,
            ),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
        ),
        source=make_source(source),
        license=LicenseDecision(
            license_id="LicenseRef-Test",
            approval_status="approved",
            redistribution="allowed",
            decision_record="test-only",
            decided_by="test",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="test-only",
            author="test",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
    )
    current = discovered_recipe_records()
    monkeypatch.setattr(
        "recipe_library.selection.discovered_recipe_records",
        lambda _package: (*current, new_record),
    )

    report = turbojet_geometry_gap_report(_plan())
    compressor_rotors = [
        item for item in report.parts if item.required_generator_family == "axial_compressor_rotor"
    ]

    assert len(compressor_rotors) == 8
    assert all(item.existing_generator_covers for item in compressor_rotors)
    assert all(
        item.matching_recipe_ids == ("rcp-test-axial-compressor-rotor-v1",)
        for item in compressor_rotors
    )
    assert all(item.blocker_code == "part_parameters_not_allocated" for item in compressor_rotors)
    assert report.parts_attempted == 0
    assert report.parts_with_verified_solid == 0
    assert report.parts_blocked == 24


def test_report_mapping_contains_raw_counts_without_authoring_coverage() -> None:
    report = turbojet_geometry_gap_report(_plan())
    mapping = report.to_mapping()

    assert mapping["raw_counts"] == {
        "parts_attempted": 0,
        "parts_blocked": 24,
        "parts_with_verified_solid": 0,
    }
    assert mapping["raw_authoring_used"] is False
    assert mapping["turbojet_plan"] == {"interfaces": 33, "parts": 24, "tasks": 51}
    assert "raw_authoring" not in json.dumps(mapping["parts"], sort_keys=True)
