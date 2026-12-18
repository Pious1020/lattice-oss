from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.cad_reliability_contracts import score_structured_checks
from scripts.measure_cad_reliability import load_briefs, summarize


ROOT = Path(__file__).parents[3]
V1 = ROOT / "scripts" / "cad_reliability_archetypes.v1.json"
V2 = ROOT / "scripts" / "cad_reliability_archetypes.v2.json"


def _briefs_by_id() -> dict[str, dict]:
    return {brief["id"]: brief for brief in load_briefs(V2)}


def _isolated_brief(contract: dict) -> dict:
    return {"checks": [deepcopy(contract)]}


def _report_for(contract: dict) -> dict:
    expected = {
        **contract["expected"],
        **contract["tolerance"]["values"],
    }
    if contract["check_kind"] == "overall_envelope":
        actual = {"size_mm": deepcopy(contract["expected"]["size_mm"])}
        status = "pass"
    else:
        actual = {
            "assertions": {
                assertion_id: {"status": "verified_correct"}
                for assertion_id in contract["required_assertion_ids"]
            }
        }
        status = "verified_correct"
    return {
        "contract_version": "lattice.cad-verification/2",
        "status": "pass",
        "required_check_ids": [contract["check_kind"]],
        "measured_checks": [
            {
                "check_id": contract["check_kind"],
                "status": status,
                "expected": expected,
                "actual": actual,
            }
        ],
    }


def test_v2_preserves_human_documentation_and_adds_typed_contracts() -> None:
    legacy = {brief["id"]: brief for brief in load_briefs(V1)}
    versioned = _briefs_by_id()

    assert set(legacy) < set(versioned)
    for brief_id, legacy_brief in legacy.items():
        assert versioned[brief_id]["checkable"] == legacy_brief["checkable"]
    for brief in versioned.values():
        assert brief["checks"]
        assert all(check["expected"] for check in brief["checks"])
        assert all(check["units"].keys() == check["expected"].keys() for check in brief["checks"])
        assert all(check["required_assertion_ids"] for check in brief["checks"])


def test_v2_includes_hard_mechanical_archetype_tier() -> None:
    versioned = _briefs_by_id()
    hard_contracts = {
        "turbocharger-compressor-wheel": {
            "compressor-blade-population",
            "compressor-exducer-diameter",
            "compressor-tip-backsweep",
            "compressor-blade-spacing",
            "compressor-axial-bore",
        },
        "helical-planetary-gearset": {
            "planetary-member-tooth-counts",
            "planetary-derived-module",
            "planetary-pressure-angle",
            "planetary-helix-angle",
            "planetary-center-distance",
            "planetary-tooth-mesh-constraint",
        },
        "four-into-one-exhaust-manifold": {
            "manifold-runner-count",
            "manifold-primary-bore",
            "manifold-runner-length-equality",
            "manifold-collector-outlet",
            "manifold-runner-nonintersection",
        },
        "connecting-rod": {
            "connecting-rod-center-distance",
            "connecting-rod-bores",
            "connecting-rod-ibeam-section",
            "connecting-rod-web-thickness",
            "connecting-rod-section-symmetry",
        },
        "radial-pump-volute": {
            "volute-impeller-envelope",
            "volute-outlet-throat-area",
            "volute-monotonic-radius-growth",
            "volute-cutwater-clearance",
        },
        "inline-four-crankshaft": {
            "crankshaft-journal-counts",
            "crankshaft-main-diameter",
            "crankshaft-rod-diameter",
            "crankshaft-throw",
            "crankshaft-rod-phases",
            "crankshaft-counterweights",
        },
    }

    assert hard_contracts.keys() <= versioned.keys()
    for brief_id, expected_check_ids in hard_contracts.items():
        checks = versioned[brief_id]["checks"]
        assert {check["id"] for check in checks} == expected_check_ids
        assert all(check["scoreability"] == "scoreable" for check in checks)
        assert all(check["tolerance"]["source"] == "test_author" for check in checks)
        assert all(check["tolerance"]["kind"] != "unscoreable" for check in checks)


def test_hard_tier_labels_test_author_specification_decisions() -> None:
    versioned = _briefs_by_id()
    expected_parameters = {
        "turbocharger-compressor-wheel": {
            "tip_backsweep_reference",
            "blade_angular_spacing",
        },
        "helical-planetary-gearset": {
            "module_and_pressure_angle_system",
            "sun_planet_center_distance",
            "helix_handedness",
        },
        "four-into-one-exhaust-manifold": {
            "runner_and_collector_diameter_reference",
        },
        "connecting-rod": {"minimum_web_thickness"},
        "radial-pump-volute": {"outlet_throat_area", "cutwater_clearance"},
        "inline-four-crankshaft": {
            "main_journal_count",
            "rod_journal_phase_order",
            "crank_throw_reference",
        },
    }

    for brief_id, parameters in expected_parameters.items():
        decisions = versioned[brief_id]["specification_decisions"]
        assert {decision["parameter"] for decision in decisions} == parameters
        assert all(decision["value"] for decision in decisions)
        assert all(decision["rationale"] for decision in decisions)
        assert all(
            decision["source"] in {"test_author", "derived_from_owner_brief", "owner_check"}
            for decision in decisions
        )


def test_invalid_specification_decision_is_rejected(tmp_path: Path) -> None:
    document = json.loads(V2.read_text())
    hard_brief = next(brief for brief in document["briefs"] if brief["id"] == "radial-pump-volute")
    hard_brief["specification_decisions"][0]["rationale"] = ""
    path = tmp_path / "invalid-specification-decision.json"
    path.write_text(json.dumps(document))

    with pytest.raises(ValueError, match="invalid specification decisions"):
        load_briefs(path)


def test_scoreable_contract_requires_an_explicit_tolerance_decision(tmp_path: Path) -> None:
    document = json.loads(V2.read_text())
    contract = document["briefs"][0]["checks"][0]
    contract["tolerance"] = {
        "kind": "unscoreable",
        "source": "not_applicable",
        "values": {},
    }
    path = tmp_path / "invalid-v2.json"
    path.write_text(json.dumps(document))

    with pytest.raises(ValueError, match="scoreable check is marked unscoreable"):
        load_briefs(path)


@pytest.mark.parametrize(
    ("brief_id", "contract_id"),
    [
        ("plate-hole-pattern", "plate-overall-envelope"),
        ("tube-bolted-flange", "flange-bolt-pattern"),
        ("stepped-hollow-shaft", "shaft-stepped-profile"),
        ("radial-impeller-12-blade", "impeller-blade-count"),
    ],
)
def test_scoreable_product_assertion_kinds_require_bound_verified_evidence(
    brief_id: str,
    contract_id: str,
) -> None:
    contract = next(
        check for check in _briefs_by_id()[brief_id]["checks"] if check["id"] == contract_id
    )

    score = score_structured_checks(
        _isolated_brief(contract),
        _report_for(contract),
    )

    assert score["passed"] is True
    assert score["status"] == "pass"
    assert score["checks"][0]["status"] == "passed"
    assert score["checks"][0]["reason_code"] == "verified"


def test_measured_check_not_declared_required_is_not_covered() -> None:
    contract = next(
        check
        for check in _briefs_by_id()["radial-impeller-12-blade"]["checks"]
        if check["id"] == "impeller-blade-count"
    )
    report = _report_for(contract)
    report["required_check_ids"] = []

    score = score_structured_checks(_isolated_brief(contract), report)

    assert score["passed"] is False
    assert score["checks"][0]["reason_code"] == "check_not_required"


def test_missing_required_assertion_is_not_covered() -> None:
    contract = next(
        check
        for check in _briefs_by_id()["tube-bolted-flange"]["checks"]
        if check["id"] == "flange-bolt-pattern"
    )
    report = _report_for(contract)
    del report["measured_checks"][0]["actual"]["assertions"]["pattern_evenness"]

    score = score_structured_checks(_isolated_brief(contract), report)

    assert score["passed"] is False
    assert score["status"] == "not_covered"
    assert score["checks"][0]["reason_code"] == "missing_assertion"


def test_wrong_expected_binding_fails_even_when_assertion_claims_success() -> None:
    contract = next(
        check
        for check in _briefs_by_id()["radial-impeller-12-blade"]["checks"]
        if check["id"] == "impeller-blade-count"
    )
    report = _report_for(contract)
    report["measured_checks"][0]["expected"]["blade_count"] = 11

    score = score_structured_checks(_isolated_brief(contract), report)

    assert score["passed"] is False
    assert score["status"] == "fail"
    assert score["checks"][0]["reason_code"] == "expected_binding_mismatch"


def test_overall_envelope_is_compared_with_declared_test_tolerance() -> None:
    contract = next(
        check
        for check in _briefs_by_id()["plate-hole-pattern"]["checks"]
        if check["id"] == "plate-overall-envelope"
    )
    report = _report_for(contract)
    report["measured_checks"][0]["actual"]["size_mm"] = [120.05, 79.95, 6.05]
    assert score_structured_checks(_isolated_brief(contract), report)["passed"] is True

    report["measured_checks"][0]["actual"]["size_mm"] = [120.2, 80.0, 6.0]
    score = score_structured_checks(_isolated_brief(contract), report)
    assert score["passed"] is False
    assert score["checks"][0]["reason_code"] == "measured_value_mismatch"


def test_legacy_volute_contract_scores_truthfully_named_containment_assertion() -> None:
    contract = next(
        check
        for check in _briefs_by_id()["radial-pump-volute"]["checks"]
        if check["id"] == "volute-impeller-envelope"
    )
    report = _report_for(contract)
    assertions = report["measured_checks"][0]["actual"]["assertions"]
    assertions["casing_accommodates_impeller_envelope"] = assertions.pop(
        "impeller_envelope_diameter"
    )

    score = score_structured_checks(_isolated_brief(contract), report)

    assert score["passed"] is True
    assert score["checks"][0]["reason_code"] == "verified"


def test_acknowledged_requirement_gaps_expand_hard_denominator_to_37() -> None:
    gap_assertions = {
        "turbocharger-compressor-wheel": {"contoured_hub_profile"},
        "helical-planetary-gearset": {
            "physical_mesh_contact",
            "equal_planet_angular_spacing",
        },
        "four-into-one-exhaust-manifold": {"smooth_manifold_merge"},
        "connecting-rod": {"one_piece_construction"},
        "radial-pump-volute": {"continuous_volute_flow_passage"},
        "inline-four-crankshaft": {"counterweight_adjacency"},
    }
    hard_briefs = _briefs_by_id()
    total = 0

    for brief_id, assertion_ids in gap_assertions.items():
        expected = {assertion_id: True for assertion_id in assertion_ids}
        one_piece = assertion_ids == {"one_piece_construction"}
        assertions = {
            assertion_id: {
                "status": "verified_correct" if one_piece else "not_verifiable",
                "reason": (
                    "measured from one imported solid"
                    if one_piece
                    else "explicitly acknowledged missing metrology"
                ),
            }
            for assertion_id in assertion_ids
        }
        report = {
            "contract_version": "lattice.cad-verification/2",
            "required_check_ids": [],
            "measured_checks": [
                {
                    "actual": {"assertions": assertions},
                    "check_id": "acknowledged_requirement_gaps",
                    "expected": expected,
                    "status": "verified_correct" if one_piece else "not_verifiable",
                }
            ],
        }

        score = score_structured_checks(hard_briefs[brief_id], report)
        total += score["summary"]["total"]
        gap_result = score["checks"][-1]
        assert gap_result["status"] == ("passed" if one_piece else "failed")
        assert gap_result["reason_code"] == ("verified" if one_piece else "assertion_not_verified")

    assert total == 37


def test_unscoreable_claim_is_not_covered_even_if_report_passes() -> None:
    # Any contract the product cannot yet measure will do; impeller blade
    # spacing used to serve here and became scoreable once that metrology
    # landed. Repoint at a remaining gap rather than dropping the case.
    brief = _briefs_by_id()["tube-bolted-flange"]
    contract = next(check for check in brief["checks"] if check["id"] == "tube-profile")

    score = score_structured_checks(
        _isolated_brief(contract),
        {
            "contract_version": "lattice.cad-verification/2",
            "status": "pass",
            "measured_checks": [],
        },
    )

    assert score["passed"] is False
    assert score["status"] == "not_covered"
    assert score["checks"][0]["reason_code"] == "unscoreable_contract"


def test_missing_report_is_not_covered_for_every_contract() -> None:
    brief = _briefs_by_id()["stepped-hollow-shaft"]

    score = score_structured_checks(brief, None)

    assert score["passed"] is False
    assert score["summary"] == {
        "total": len(brief["checks"]),
        "passed": 0,
        "failed": 0,
        "not_covered": len(brief["checks"]),
    }
    assert {check["reason_code"] for check in score["checks"]} == {"missing_verification_report"}


def test_one_verified_check_cannot_hide_uncovered_archetype_claims() -> None:
    brief = _briefs_by_id()["radial-impeller-12-blade"]
    blade_count = next(check for check in brief["checks"] if check["id"] == "impeller-blade-count")

    score = score_structured_checks(brief, _report_for(blade_count))

    assert score["passed"] is False
    assert score["summary"] == {
        "total": 5,
        "passed": 1,
        "failed": 0,
        "not_covered": 4,
    }


def test_aggregate_reports_structured_coverage_without_hiding_trial_failure() -> None:
    summary = summarize(
        [
            {
                "archetype": "patterned_radial_part",
                "passed": False,
                "wall_time_seconds": 4.0,
                "cost_usd": 0.0,
                "provider_rate_limit_telemetry_complete": True,
                "structured_score": {
                    "summary": {
                        "total": 5,
                        "passed": 1,
                        "failed": 0,
                        "not_covered": 4,
                    }
                },
            }
        ]
    )

    assert summary["overall"]["pass_rate"] == 0.0
    assert summary["overall"]["structured_checks"] == {
        "total": 5,
        "passed": 1,
        "failed": 0,
        "not_covered": 4,
    }
