from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from recipe_library.hashing import model_sha256
from recipe_library.selection import (
    BoundSelection,
    SelectionBundle,
    build_selection_task,
    canonical_selection_bytes,
    discover_recipes,
    route_brief_selection,
    selection_output_schema,
    verify_bound_selection,
)


PISTON_BRIEF = (
    "a piston for an internal combustion engine: 86 mm bore, 3 ring grooves, "
    "a 22 mm wrist pin bore through the skirt, domed crown, overall "
    "86 x 86 x 70 mm"
)
BEARING_CAP_BRIEF = (
    "a split main bearing cap: 52 mm semicircular bearing bore, two 12 mm bolt "
    "holes on 86 mm centers, 18 mm cap thickness, filleted outer corners, "
    "overall 110 x 70 x 18 mm"
)
SPUR_GEAR_BRIEF = (
    "a spur gear: 32 teeth, module 2 mm, 20 degree pressure angle, 20 mm face "
    "width, 20 mm keyed bore, overall 68 x 68 x 20 mm"
)
BRACKET_BRIEF = (
    "a right-angle bracket with a 60 x 40 mm base and a 40 mm tall flange, "
    "5 mm thick throughout, four 6 mm mounting holes, overall 60 x 40 x 40 mm, "
    "milled from mild steel"
)


def _proposal(
    *,
    recipe_id: str,
    family_evidence: str,
    parameters: tuple[tuple[str, float | int, str], ...],
    requested_features: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any]:
    return {
        "schema_version": "lattice.recipe-selection-proposal.v1",
        "action": "select_recipe",
        "recipe_id": recipe_id,
        "family_evidence": family_evidence,
        "parameters": [
            {"key": key, "value": value, "evidence": evidence}
            for key, value, evidence in parameters
        ],
        "requested_features": [
            {"feature": feature, "evidence": evidence} for feature, evidence in requested_features
        ],
    }


def _piston_proposal() -> dict[str, Any]:
    return _proposal(
        recipe_id="rcp-lattice-piston-trunk-v1",
        family_evidence="piston",
        parameters=(
            ("outer_diameter_mm", 86.0, "86 mm bore"),
            ("overall_height_mm", 70.0, "overall 86 x 86 x 70 mm"),
            ("ring_groove_count", 3, "3 ring grooves"),
            ("wrist_pin_bore_diameter_mm", 22.0, "22 mm wrist pin bore"),
        ),
        requested_features=(
            ("domed_crown", "domed crown"),
            ("ring_grooves", "ring grooves"),
            ("wrist_pin_bore", "wrist pin bore"),
        ),
    )


def test_dynamic_catalog_exposes_only_high_level_piston_dimensions() -> None:
    task = build_selection_task(PISTON_BRIEF)
    piston = next(item for item in task.catalog if item.part_family == "piston")

    assert piston.selectable is True
    assert {item.key for item in piston.high_level_parameters} == {
        "outer_diameter_mm",
        "overall_height_mm",
        "ring_groove_count",
        "wrist_pin_bore_diameter_mm",
    }
    assert set(piston.host_derived_parameters) == {
        "crown_thickness_mm",
        "dome_height_mm",
        "ring_groove_depth_mm",
        "ring_groove_spacing_mm",
        "ring_groove_width_mm",
        "skirt_wall_thickness_mm",
        "wrist_pin_axis_height_mm",
    }
    assert task.brief_sha256 == hashlib.sha256(PISTON_BRIEF.encode()).hexdigest()


def test_bearing_cap_catalog_derives_only_unstated_profile_parameters() -> None:
    task = build_selection_task(BEARING_CAP_BRIEF)
    bearing_cap = next(item for item in task.catalog if item.part_family == "bearing_cap")

    assert bearing_cap.selectable is True
    assert {item.key for item in bearing_cap.high_level_parameters} == {
        "bearing_bore_diameter_mm",
        "bolt_center_distance_mm",
        "bolt_hole_diameter_mm",
        "cap_length_mm",
        "cap_thickness_mm",
        "cap_width_mm",
    }
    assert set(bearing_cap.host_derived_parameters) == {
        "bolt_row_offset_mm",
        "minimum_wall_mm",
        "outer_corner_radius_mm",
    }


def test_bearing_cap_selection_uses_every_explicit_brief_dimension() -> None:
    result = route_brief_selection(
        BEARING_CAP_BRIEF,
        _proposal(
            recipe_id="rcp-lattice-bearing-cap-split-v1",
            family_evidence="bearing cap",
            parameters=(
                ("bearing_bore_diameter_mm", 52.0, "52 mm semicircular bearing bore"),
                ("bolt_center_distance_mm", 86.0, "86 mm centers"),
                ("bolt_hole_diameter_mm", 12.0, "12 mm bolt holes"),
                ("cap_length_mm", 110.0, "overall 110 x 70 x 18 mm"),
                ("cap_thickness_mm", 18.0, "18 mm cap thickness"),
                ("cap_width_mm", 70.0, "overall 110 x 70 x 18 mm"),
            ),
            requested_features=(
                ("filleted_outer_corners", "filleted outer corners"),
                ("semicircular_bearing_bore", "semicircular bearing bore"),
                ("two_bolt_holes", "two 12 mm bolt holes"),
            ),
        ),
    )

    assert result.disposition == "selected_recipe", result.reason_code
    assert result.selection is not None
    parameters = result.selection.bundle.runner_parameters()
    assert parameters["bolt_row_offset_mm"] == 35.0
    assert parameters["minimum_wall_mm"] == 4.0
    assert parameters["outer_corner_radius_mm"] == 8.0
    verify_bound_selection(result.selection, BEARING_CAP_BRIEF)


def test_degree_word_is_valid_evidence_for_degree_parameter() -> None:
    result = route_brief_selection(
        SPUR_GEAR_BRIEF,
        _proposal(
            recipe_id="rcp-lattice-spur-gear-involute-v1",
            family_evidence="spur gear",
            parameters=(
                ("bore_diameter_mm", 20.0, "20 mm keyed bore"),
                ("face_width_mm", 20.0, "20 mm face width"),
                ("module_mm", 2.0, "module 2 mm"),
                ("pressure_angle_deg", 20.0, "20 degree pressure angle"),
                ("tooth_count", 32, "32 teeth"),
            ),
            requested_features=(
                ("involute_teeth", "spur gear"),
                ("keyway", "keyed bore"),
                ("root_circle", "spur gear"),
            ),
        ),
    )

    assert result.disposition == "selected_recipe", result.reason_code
    assert result.selection is not None
    verify_bound_selection(result.selection, SPUR_GEAR_BRIEF)


def test_selection_task_requires_complete_fixed_feature_evidence() -> None:
    task = build_selection_task(PISTON_BRIEF)

    assert any(
        "every catalog fixed_features entry exactly once" in instruction
        for instruction in task.instructions
    )
    assert any(
        "cite the complete exact overall span" in instruction
        for instruction in task.instructions
    )


def test_discovery_finds_a_new_module_without_a_family_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "dynamic_recipes"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "new_family.py").write_text(
        """from recipe_library.schema import (
    CompatibilitySignature, ExpectedOutput, LicenseDecision, ParameterSpec,
    Provenance, RecipeRecord, make_source,
)

SOURCE = "def build(params):\\n    return params\\n"

def new_family_recipe_record():
    return RecipeRecord(
        recipe_id="rcp-test-new-family-v1",
        display_name="Dynamically discovered family",
        compatibility=CompatibilitySignature(part_family="new_family"),
        parameters=(ParameterSpec(key="size_mm", kind="number", unit="mm", minimum=1.0, maximum=2.0),),
        expected_outputs=(ExpectedOutput(kind="geometry_facts"), ExpectedOutput(kind="step")),
        source=make_source(SOURCE),
        license=LicenseDecision(license_id="LicenseRef-Test", approval_status="approved", redistribution="allowed", decision_record="test", decided_by="test"),
        provenance=Provenance(origin="local_hand_authored", source_ref="test", author="test", created_at_utc="2026-07-29T00:00:00Z"),
    )

class Parameterized:
    def __init__(self, values):
        self._values = values
    def runner_parameters(self):
        return dict(self._values)

def parameterize_new_family(values):
    return Parameterized(new_family_recipe_record().validate_parameters(dict(values)))
""",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("dynamic_recipes", None)
    sys.modules.pop("dynamic_recipes.new_family", None)

    found = discover_recipes("dynamic_recipes")

    assert [item.record.recipe_id for item in found] == ["rcp-test-new-family-v1"]
    assert found[0].module_name == "dynamic_recipes.new_family"


def test_selection_schema_is_separate_and_forbids_extra_fields() -> None:
    schema = selection_output_schema()
    definitions = schema["$defs"]

    assert all(
        definitions[name].get("additionalProperties") is False
        for name in (
            "SelectRecipeProposal",
            "NotAttemptedProposal",
            "RawAuthoringProposal",
        )
    )
    assert "PatchBundle" not in json.dumps(schema, sort_keys=True)
    select_schema = definitions["SelectRecipeProposal"]
    assert "requested_features" in select_schema["required"]
    assert select_schema["properties"]["requested_features"]["minItems"] == 1


def test_piston_selection_is_complete_canonical_and_hash_bound() -> None:
    result = route_brief_selection(PISTON_BRIEF, _piston_proposal())

    assert result.disposition == "selected_recipe"
    assert result.selection is not None
    selection = result.selection
    bundle = selection.bundle
    parameters = bundle.runner_parameters()
    record = next(
        item.record for item in discover_recipes() if item.record.recipe_id == bundle.recipe_id
    )

    assert bundle.recipe_source_sha256 == record.source.sha256
    assert bundle.brief_sha256 == hashlib.sha256(PISTON_BRIEF.encode()).hexdigest()
    assert bundle.validator_version == "lattice.recipe-selection-validator.v1"
    assert tuple(item.key for item in bundle.canonical_parameters) == tuple(sorted(parameters))
    assert set(parameters) == {item.key for item in record.parameters}
    assert parameters["outer_diameter_mm"] == 86.0
    assert parameters["overall_height_mm"] == 70.0
    assert parameters["ring_groove_count"] == 3
    assert parameters["wrist_pin_bore_diameter_mm"] == 22.0
    assert bundle.requirement_set_sha256 == model_sha256(selection.requirement_set)
    assert len(bundle.selection_sha256) == 64
    verify_bound_selection(selection, PISTON_BRIEF)


def test_canonical_selection_round_trips_without_mutable_parameter_maps() -> None:
    result = route_brief_selection(PISTON_BRIEF, _piston_proposal())
    assert result.selection is not None

    payload = canonical_selection_bytes(result.selection)
    restored = BoundSelection.model_validate_json(payload)

    assert restored == result.selection
    assert canonical_selection_bytes(restored) == payload
    with pytest.raises(ValidationError):
        restored.bundle.canonical_parameters[0].value = 999.0  # type: ignore[misc]


def test_selection_hash_rejects_any_bound_field_tamper() -> None:
    result = route_brief_selection(PISTON_BRIEF, _piston_proposal())
    assert result.selection is not None
    raw = result.selection.bundle.model_dump(mode="json")
    raw["recipe_source_sha256"] = "0" * 64

    with pytest.raises(ValidationError, match="selection_sha256"):
        SelectionBundle.model_validate_json(json.dumps(raw))
    with pytest.raises(ValueError, match="brief hash"):
        verify_bound_selection(result.selection, PISTON_BRIEF + " changed")


@pytest.mark.parametrize(
    ("brief", "proposal", "reason"),
    (
        (
            PISTON_BRIEF,
            {
                **_piston_proposal(),
                "parameters": _piston_proposal()["parameters"][:-1],
            },
            "missing_parameter",
        ),
        (
            PISTON_BRIEF,
            {
                **_piston_proposal(),
                "parameters": [
                    *_piston_proposal()["parameters"],
                    {
                        "key": "crown_thickness_mm",
                        "value": 3.0,
                        "evidence": "3 ring grooves",
                    },
                ],
            },
            "ambiguous_parameter",
        ),
        (
            PISTON_BRIEF.replace("86 mm bore", "200 mm bore"),
            {
                **_piston_proposal(),
                "parameters": [
                    {
                        **_piston_proposal()["parameters"][0],
                        "value": 200.0,
                        "evidence": "200 mm bore",
                    },
                    *_piston_proposal()["parameters"][1:],
                ],
            },
            "out_of_domain_parameter",
        ),
        (
            PISTON_BRIEF,
            {
                **_piston_proposal(),
                "parameters": [
                    {
                        **_piston_proposal()["parameters"][0],
                        "evidence": "22 mm wrist pin bore",
                    },
                    *_piston_proposal()["parameters"][1:],
                ],
            },
            "ambiguous_parameter",
        ),
        (
            PISTON_BRIEF,
            {**_piston_proposal(), "unexpected": True},
            "invalid_selection_output",
        ),
    ),
)
def test_missing_unknown_out_of_domain_and_ambiguous_inputs_fail_closed(
    brief: str, proposal: dict[str, Any], reason: str
) -> None:
    result = route_brief_selection(brief, proposal)

    assert result.disposition == "not_attempted"
    assert result.reason_code == reason
    assert result.selection is None


def test_missing_fixed_feature_evidence_is_not_silently_accepted() -> None:
    proposal = _piston_proposal()
    proposal["requested_features"] = proposal["requested_features"][:-1]

    result = route_brief_selection(PISTON_BRIEF, proposal)

    assert result.disposition == "not_attempted"
    assert result.reason_code == "missing_parameter"


def test_duplicate_json_keys_are_invalid_selection_output() -> None:
    result = route_brief_selection(
        PISTON_BRIEF,
        '{"schema_version":"lattice.recipe-selection-proposal.v1",'
        '"action":"raw_authoring","action":"not_attempted",'
        '"reason_code":"no_covered_recipe"}',
    )

    assert result.disposition == "not_attempted"
    assert result.reason_code == "invalid_selection_output"


def test_raw_authoring_falls_through_only_for_an_uncovered_family() -> None:
    raw = {
        "schema_version": "lattice.recipe-selection-proposal.v1",
        "action": "raw_authoring",
        "reason_code": "no_covered_recipe",
    }

    uncovered = route_brief_selection(
        "a cast centrifugal pump volute with a continuous flow passage", raw
    )
    covered = route_brief_selection(PISTON_BRIEF, raw)

    assert uncovered.disposition == "raw_authoring"
    assert uncovered.reason_code == "no_covered_recipe"
    assert covered.disposition == "not_attempted"
    assert covered.reason_code == "covered_recipe_not_selected"


def test_model_can_explicitly_decline_without_raw_authoring() -> None:
    result = route_brief_selection(
        "a piston with an unspecified bore",
        {
            "schema_version": "lattice.recipe-selection-proposal.v1",
            "action": "not_attempted",
            "recipe_id": "rcp-lattice-piston-trunk-v1",
            "reason_code": "missing_parameter",
        },
    )

    assert result.disposition == "not_attempted"
    assert result.reason_code == "missing_parameter"


def test_bracket_missing_parameters_are_not_reported_as_malformed_output() -> None:
    task = build_selection_task(BRACKET_BRIEF)
    bracket = next(entry for entry in task.catalog if entry.part_family == "bracket")

    result = route_brief_selection(
        BRACKET_BRIEF,
        {
            "schema_version": "lattice.recipe-selection-proposal.v1",
            "action": "not_attempted",
            "reason_code": "missing_parameter",
        },
    )

    assert result.disposition == "not_attempted"
    assert result.reason_code == "missing_parameter"
    assert result.recipe_id == bracket.recipe_id
    assert set(result.missing_keys) == {
        *(parameter.key for parameter in bracket.high_level_parameters),
        *bracket.fixed_features,
    }

    unsupported_omission = route_brief_selection(
        BRACKET_BRIEF,
        {
            "schema_version": "lattice.recipe-selection-proposal.v1",
            "action": "not_attempted",
            "reason_code": "ambiguous_parameter",
        },
    )
    assert unsupported_omission.reason_code == "invalid_selection_output"


@pytest.mark.parametrize(
    ("brief", "proposal"),
    (
        (
            "I-beam connecting rod, 48 mm big end bore, 150 mm centre distance, "
            "24 mm end thickness, 22 mm small end bore",
            _proposal(
                recipe_id="rcp-lattice-connecting-rod-ibeam-v1",
                family_evidence="connecting rod",
                parameters=(
                    ("big_end_bore_diameter_mm", 48.0, "48 mm big end bore"),
                    ("centre_to_centre_mm", 150.0, "150 mm centre distance"),
                    ("end_thickness_mm", 24.0, "24 mm end thickness"),
                    ("small_end_bore_diameter_mm", 22.0, "22 mm small end bore"),
                ),
                requested_features=(
                    ("big_end_bore", "big end bore"),
                    ("i_beam_shank", "I-beam connecting rod"),
                    ("small_end_bore", "small end bore"),
                ),
            ),
        ),
        (
            "twin-web counterweight crankshaft throw with 50 mm main journal diameter, "
            "20 mm main journal length, 40 mm offset rod journal diameter, 28 mm rod "
            "journal length, and 20 mm throw offset",
            _proposal(
                recipe_id="rcp-lattice-crankshaft-throw-v1",
                family_evidence="crankshaft throw",
                parameters=(
                    ("main_journal_diameter_mm", 50.0, "50 mm main journal diameter"),
                    ("main_journal_length_mm", 20.0, "20 mm main journal length"),
                    (
                        "rod_journal_diameter_mm",
                        40.0,
                        "40 mm offset rod journal diameter",
                    ),
                    ("rod_journal_length_mm", 28.0, "28 mm rod journal length"),
                    ("throw_offset_mm", 20.0, "20 mm throw offset"),
                ),
                requested_features=(
                    ("counterweight", "counterweight"),
                    ("main_journals", "main journal"),
                    ("offset_rod_journal", "offset rod journal"),
                    ("twin_webs", "twin-web"),
                ),
            ),
        ),
        (
            "flanged cylinder liner with 86 mm through bore, 160 mm length, and annular deck face",
            _proposal(
                recipe_id="rcp-lattice-cylinder-liner-flanged-v1",
                family_evidence="cylinder liner",
                parameters=(
                    ("bore_diameter_mm", 86.0, "86 mm through bore"),
                    ("length_mm", 160.0, "160 mm length"),
                ),
                requested_features=(
                    ("annular_deck_face", "annular deck face"),
                    ("flanged_liner", "flanged cylinder liner"),
                    ("through_bore", "through bore"),
                ),
            ),
        ),
        (
            "hollow through wrist pin with 22 mm outer diameter and 60 mm length",
            _proposal(
                recipe_id="rcp-lattice-wrist-pin-hollow-v1",
                family_evidence="wrist pin",
                parameters=(
                    ("length_mm", 60.0, "60 mm length"),
                    ("outer_diameter_mm", 22.0, "22 mm outer diameter"),
                ),
                requested_features=(
                    ("hollow_bore", "hollow through wrist pin"),
                    ("through_pin", "through wrist pin"),
                ),
            ),
        ),
        (
            "asymmetric camshaft lobe with 40 mm base circle diameter, 70 deg closing "
            "flank angle, 18 mm lobe width, 20 deg nose dwell angle, 60 deg opening "
            "flank angle, 16 mm shaft bore diameter, and 8 mm valve lift",
            _proposal(
                recipe_id="rcp-lattice-camshaft-lobe-v1",
                family_evidence="camshaft lobe",
                parameters=(
                    ("base_circle_diameter_mm", 40.0, "40 mm base circle diameter"),
                    ("closing_flank_angle_deg", 70.0, "70 deg closing flank angle"),
                    ("lobe_width_mm", 18.0, "18 mm lobe width"),
                    ("nose_dwell_angle_deg", 20.0, "20 deg nose dwell angle"),
                    ("opening_flank_angle_deg", 60.0, "60 deg opening flank angle"),
                    ("shaft_bore_diameter_mm", 16.0, "16 mm shaft bore diameter"),
                    ("valve_lift_mm", 8.0, "8 mm valve lift"),
                ),
                requested_features=(
                    ("asymmetric_flanks", "asymmetric camshaft lobe"),
                    ("base_circle", "base circle"),
                    ("nose_dwell", "nose dwell"),
                ),
            ),
        ),
        (
            "involute spur gear with keyway and root circle, 20 mm bore diameter, "
            "20 mm face width, 2 mm module, 20 deg pressure angle, and 24 teeth",
            _proposal(
                recipe_id="rcp-lattice-spur-gear-involute-v1",
                family_evidence="spur gear",
                parameters=(
                    ("bore_diameter_mm", 20.0, "20 mm bore diameter"),
                    ("face_width_mm", 20.0, "20 mm face width"),
                    ("module_mm", 2.0, "2 mm module"),
                    ("pressure_angle_deg", 20.0, "20 deg pressure angle"),
                    ("tooth_count", 24, "24 teeth"),
                ),
                requested_features=(
                    ("involute_teeth", "involute spur gear"),
                    ("keyway", "keyway"),
                    ("root_circle", "root circle"),
                ),
            ),
        ),
    ),
)
def test_current_discovered_generator_contracts_derive_complete_valid_parameters(
    brief: str, proposal: dict[str, Any]
) -> None:
    result = route_brief_selection(brief, proposal)

    assert result.disposition == "selected_recipe", result.reason_code
    assert result.selection is not None
    verify_bound_selection(result.selection, brief)


def test_selection_requirement_contract_preserves_runtime_fail_closed_machinery() -> None:
    result = route_brief_selection(PISTON_BRIEF, _piston_proposal())
    assert result.selection is not None
    requirements = result.selection.requirement_set
    serialized = requirements.model_dump(mode="json")

    assert requirements.runtime_verification_stages == (
        "contained_execution",
        "hash_bound_step",
        "canonical_stl_rederived_from_step",
        "brief_derived_brep_checks",
        "brief_derived_dimensional_checks",
        "brief_derived_visual_checks",
        "artifact_integrity_checks",
    )
    assert requirements.runtime_verdicts == (
        "verified_correct",
        "verified_wrong",
        "not_verifiable",
        "not_attempted",
    )
    assert requirements.fail_closed_precedence is True
    assert requirements.recipe_selection_is_not_verification is True
    assert "recipe_pass" not in json.dumps(serialized, sort_keys=True)
    assert "verified_correct" not in result.selection.bundle.model_dump_json()
