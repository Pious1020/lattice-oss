from __future__ import annotations

import json

import pytest

from agent_orchestrator.full_plan import FullPlanAuthorer, extract_requested_features


PLATE_ACCEPTANCE_BRIEF = "Create a 120×90×5 mm rectangular mounting plate with four corner M4 holes"
BRACKET_ACCEPTANCE_BRIEF = (
    "Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall "
    "by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole "
    "center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm "
    "wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular "
    "gussets between shelf and back plate. Produce verified STEP and STL geometry."
)
CLAMSHELL_ACCEPTANCE_BRIEF = """Design a two-part clamshell enclosure for a Raspberry Pi 4
Model B with active cooling. Overall external footprint: 100mm × 75mm × 35mm, wall thickness
2.5mm, PC/ABS blend. Base and lid mate via 4 self-tapping screw bosses at the PCB mounting-hole
positions (Pi 4 standard: 3.5mm holes, 58mm × 49mm spacing), boss ID 2.2mm, OD 5mm, with a
0.15mm radial clearance pocket around each boss. Lid has a 40mm × 40mm fan cutout with 4 M3
clearance holes on 32mm bolt spacing, plus a hex ventilation pattern covering the remaining lid
area with minimum 30% open area. Base has 6 port cutouts for USB-C, micro-HDMI, USB-A, Ethernet,
and GPIO. Base and lid join via a 0.5mm-deep tongue-and-groove perimeter lip. Include 4 corner
standoffs on the base floor, 3mm tall. Run the interference check between lid, base, and a stand-in
PCB volume (85mm × 56mm × 1.6mm)."""


def _feature_by_id(request: str, feature_id: str):
    _, features = extract_requested_features(request)
    return next(feature for feature in features if feature.id == feature_id)


@pytest.mark.parametrize(
    ("count_text", "expected"),
    [
        ("1", 1),
        ("one", 1),
        ("two", 2),
        ("three", 3),
        ("four", 4),
        ("five", 5),
        ("six", 6),
        ("seven", 7),
        ("eight", 8),
        ("nine", 9),
        ("ten", 10),
        ("eleven", 11),
        ("twelve", 12),
        ("24", 24),
    ],
)
def test_extracts_digit_and_word_counts(count_text: str, expected: int):
    feature = _feature_by_id(f"Build a gear with {count_text} teeth", "gear-teeth")

    assert feature.minimum_count == expected


@pytest.mark.parametrize(
    ("brief", "object_type", "feature_id", "expected_count"),
    [
        ("Make a mounting plate with four corner holes", "plate", "plate-openings", 4),
        ("Make a vent panel with six ventilation slots", "panel", "panel-openings", 6),
        ("Make a pipe flange with three bolt openings", "flange", "flange-openings", 3),
    ],
)
def test_planar_part_nouns_and_opening_synonyms_are_completeness_requirements(
    brief: str,
    object_type: str,
    feature_id: str,
    expected_count: int,
):
    extracted_type, features = extract_requested_features(brief)
    by_id = {feature.id: feature for feature in features}

    assert extracted_type == object_type
    assert by_id[feature_id].minimum_count == expected_count
    assert f"{object_type}-body" in by_id


@pytest.mark.parametrize("opening", ["holes", "slots", "openings"])
def test_bracket_opening_synonyms_keep_the_mounting_hole_requirement(opening: str):
    feature = _feature_by_id(
        f"Design a wall-mount shelf bracket with two mounting {opening}",
        "bracket-mounting-holes",
    )

    assert feature.minimum_count == 2


@pytest.mark.parametrize("reinforcement", ["gussets", "ribs", "braces"])
def test_bracket_reinforcement_synonyms_preserve_explicit_counts(reinforcement: str):
    feature = _feature_by_id(
        f"Design a shelf bracket with two {reinforcement}",
        "bracket-reinforcement",
    )

    assert feature.minimum_count == 2


@pytest.mark.parametrize(
    ("brief", "expected_counts"),
    [
        (PLATE_ACCEPTANCE_BRIEF, {"plate-openings": 4}),
        (
            BRACKET_ACCEPTANCE_BRIEF,
            {"bracket-mounting-holes": 4, "bracket-reinforcement": 2},
        ),
        (
            CLAMSHELL_ACCEPTANCE_BRIEF,
            {
                "boss-pockets": 4,
                "m3-holes": 4,
                "port-cutouts": 6,
                "standoffs": 4,
            },
        ),
    ],
)
def test_finish_acceptance_briefs_preserve_modified_feature_counts(
    brief: str,
    expected_counts: dict[str, int],
):
    _, features = extract_requested_features(brief)
    counts = {feature.id: feature.minimum_count for feature in features}

    assert {feature_id: counts[feature_id] for feature_id in expected_counts} == expected_counts


def test_four_stroke_completeness_floor_keeps_every_named_component() -> None:
    brief = (
        "a single-cylinder four-stroke engine: 86 mm bore, 86 mm stroke, piston, "
        "connecting rod, crankshaft, two poppet valves, camshaft, cylinder head, "
        "crankcase, bearings, and flywheel."
    )

    object_type, features = extract_requested_features(brief)
    by_id = {feature.id: feature for feature in features}

    assert object_type == "four_stroke_engine"
    assert set(by_id) == {
        "engine-cylinder",
        "engine-piston",
        "engine-connecting-rod",
        "engine-crankshaft",
        "engine-poppet-valves",
        "engine-camshaft",
        "engine-cylinder-head",
        "engine-crankcase",
        "engine-bearings",
        "engine-flywheel",
    }
    assert sum(feature.minimum_count for feature in features) == 11
    assert by_id["engine-poppet-valves"].minimum_count == 2


def test_turbojet_completeness_floor_keeps_stage_counts_and_support_parts() -> None:
    brief = (
        "a single-spool turbojet: 8-stage axial compressor, annular combustor, "
        "2-stage turbine, 400 mm overall diameter, 1200 mm length, with shaft, "
        "bearings, and casing."
    )

    object_type, features = extract_requested_features(brief)
    by_id = {feature.id: feature for feature in features}

    assert object_type == "turbojet_engine"
    assert by_id["turbojet-compressor-stages"].minimum_count == 16
    assert by_id["turbojet-turbine-stages"].minimum_count == 4
    assert {
        "turbojet-combustor",
        "turbojet-shaft",
        "turbojet-bearings",
        "turbojet-casing",
    } <= set(by_id)


class _OneNodeRouter:
    def call(self, task: str, prompt: str, *, attempt: int, max_tokens: int) -> str:
        assert task == "cad_authoring"
        return json.dumps(
            {
                "id": "build-plan-one-node-bracket",
                "object_type": "bracket",
                "nodes": [
                    {
                        "id": "bracket-body-node",
                        "kind": "solid.extrude",
                        "operation": "new",
                        "parameters": {
                            "distance_mm": 5,
                            "profile": {
                                "height_mm": 40,
                                "type": "rectangle",
                                "width_mm": 80,
                            },
                        },
                        "provenance": {
                            "requirement_ids": ["bracket-body"],
                            "source": "focused-regression-fixture",
                        },
                    }
                ],
                "unmet_requirements": [],
                "referenced_objects": [],
                "metadata": {},
            }
        )


class _CrankshaftOnlyEngineRouter:
    def call(self, task: str, prompt: str, *, attempt: int, max_tokens: int) -> str:
        assert task == "cad_authoring"
        return json.dumps(
            {
                "id": "build-plan-crankshaft-only-engine",
                "object_type": "four_stroke_engine",
                "nodes": [
                    {
                        "id": "crankshaft-node",
                        "kind": "crankshaft",
                        "operation": "new",
                        "parameters": {},
                        "provenance": {
                            "requirement_ids": ["engine-crankshaft"],
                            "source": "focused-regression-fixture",
                        },
                    }
                ],
                "unmet_requirements": [],
                "referenced_objects": [],
                "metadata": {},
            }
        )


def test_crankshaft_only_plan_surfaces_every_dropped_engine_component() -> None:
    brief = (
        "a single-cylinder four-stroke engine: 86 mm bore, 86 mm stroke, piston, "
        "connecting rod, crankshaft, two poppet valves, camshaft, cylinder head, "
        "crankcase, bearings, and flywheel."
    )

    plan = FullPlanAuthorer(_CrankshaftOnlyEngineRouter()).author(brief)
    unmet_by_id = {item.requirement_id: item for item in plan.unmet_requirements}

    assert {
        "engine-cylinder",
        "engine-piston",
        "engine-connecting-rod",
        "engine-crankshaft",
        "engine-poppet-valves",
        "engine-camshaft",
        "engine-cylinder-head",
        "engine-crankcase",
        "engine-bearings",
        "engine-flywheel",
    } <= set(unmet_by_id)
    assert unmet_by_id["engine-crankshaft"].code == "unsupported_feature"


def test_one_node_bracket_plan_cannot_drop_two_mounting_holes():
    plan = FullPlanAuthorer(_OneNodeRouter()).author(
        "Design a wall-mount shelf bracket with two mounting holes"
    )

    mounting_holes = next(
        feature for feature in plan.requested_features if feature.id == "bracket-mounting-holes"
    )
    unmet = next(
        item for item in plan.unmet_requirements if item.requirement_id == "bracket-mounting-holes"
    )

    assert mounting_holes.minimum_count == 2
    assert unmet.code == "missing_feature_node"
    assert "Requested 2 feature instance(s); the authored plan represents 0." in unmet.message
