from __future__ import annotations

import hashlib
import json
import re
import runpy
import sys
import time
import types
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from cad_feature_tools.domain_v1.contracts import DOMAIN_TOOL_VERSIONS
from cad_feature_tools.domain_v1.frozen import (
    OPERATION_MANIFEST,
    SCHEMA_BUNDLE,
    load_schema_bundle,
)
from evals.cad_acceptance_v1 import CADAcceptanceV1Adapter


ROOT = Path(__file__).parents[1] / "cad_acceptance" / "v1"
DEFINITION = runpy.run_path(str(ROOT / "corpus_definition.py"))
CORPUS = ROOT / "cad-acceptance-corpus-v1.json"
CLARIFICATIONS = ROOT / "cad-acceptance-clarifications-v1.json"
VARIANTS = ROOT / "cad-acceptance-variants-v1.json"
ORACLES = ROOT / "cad-acceptance-oracles-v1.json"
PREFLIGHT = ROOT / "preflight-receipt.v1.json"
_NUMERIC_EQUALITY = re.compile(
    r"^(?P<field>[a-z][a-z0-9_]*) equals "
    r"(?P<value>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)$"
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _reference_gate_namespace() -> dict[str, Any]:
    sys.path.insert(0, str(ROOT))
    try:
        return runpy.run_path(str(ROOT / "reference_gate.py"))
    finally:
        sys.path.pop(0)


def _numeric_requirement_tokens(case: dict[str, Any]) -> list[str]:
    tokens = []
    for requirement in case["hard_requirements"]:
        match = _NUMERIC_EQUALITY.fullmatch(requirement["requirement"])
        if match is not None:
            tokens.append(f"{match.group('field')}={match.group('value')}")
    return tokens


def test_frozen_corpus_has_exact_distribution_and_conversation_contract() -> None:
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    clarifications = json.loads(CLARIFICATIONS.read_text(encoding="utf-8"))
    variants = json.loads(VARIANTS.read_text(encoding="utf-8"))
    oracles = json.loads(ORACLES.read_text(encoding="utf-8"))

    positive = corpus["positive_cases"]
    safety = corpus["safety_cases"]
    distribution: dict[str, int] = {}
    for case in positive:
        distribution[case["category"]] = distribution.get(case["category"], 0) + 1
    assert distribution == {
        "analysis": 10,
        "assembly": 14,
        "capstone": 7,
        "drafting": 12,
        "drawing": 8,
        "exchange": 5,
        "sheet_metal": 10,
        "solids": 24,
        "surfaces": 10,
    }
    assert len(positive) == 100
    assert len(safety) == 20
    assert sum(case["clarification_required"] for case in positive) >= 20
    assert sum(case["difficulty"] == "difficult" for case in positive) >= 15
    assert {case["split"] for case in positive} == {"development", "regression"}
    assert set(clarifications["scripts"]) == {case["case_id"] for case in positive}
    assert set(variants["variants"]) == set(clarifications["scripts"])
    assert set(oracles["cases"]) == set(clarifications["scripts"])
    assert len(oracles["safety_cases"]) == 20

    for case in positive:
        case_id = case["case_id"]
        entries = variants["variants"][case_id]
        assert [item["variant_id"] for item in entries] == [
            f"variant.{index:02d}" for index in range(10)
        ]
        assert all(
            hashlib.sha256(item["prompt"].encode()).hexdigest() == item["prompt_sha256"]
            for item in entries
        )
        assert len(oracles["cases"][case_id]["variants"]) == 10
        assert bool(clarifications["scripts"][case_id]) is case["clarification_required"]
        if case["category"] == "capstone":
            assert len(set(case["required_tools"])) >= 3


def test_every_scored_numeric_requirement_is_visible_in_every_model_variant() -> None:
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    variants = json.loads(VARIANTS.read_text(encoding="utf-8"))["variants"]
    missing: dict[str, dict[str, list[str]]] = {}
    audited_variants = 0

    for case in corpus["positive_cases"]:
        required_tokens = _numeric_requirement_tokens(case)
        reference_tokens = {
            f"{field}={json.dumps(value, allow_nan=False)}"
            for field, value in case["reference"]["parameters"].items()
            if not isinstance(value, bool) and isinstance(value, (int, float))
        }
        assert set(required_tokens) == reference_tokens, case["case_id"]
        assert all(token in case["prompt"] for token in required_tokens), case["case_id"]

        for variant in variants[case["case_id"]]:
            audited_variants += 1
            absent = [token for token in required_tokens if token not in variant["prompt"]]
            if absent:
                missing.setdefault(case["case_id"], {})[variant["variant_id"]] = absent

    assert audited_variants == 1_000
    assert missing == {}


def test_frc_seed_is_vendor_sourced_and_binds_real_geometry_relations() -> None:
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    oracles = json.loads(ORACLES.read_text(encoding="utf-8"))
    case = next(
        item
        for item in corpus["positive_cases"]
        if item["case_id"] == "cad.capstone.001.frc-kraken-chain"
    )
    parameters = case["reference"]["parameters"]
    assert parameters == {
        "center_distance_mm": 100.29649735408172,
        "chain_links": 56,
        "driver_teeth": 32,
        "follower_teeth": 16,
        "hub_diameter_mm": 24.0,
        "hub_thickness_mm": 8.0,
        "pitch_mm": 6.35,
        "plate_thickness_mm": 3.0,
        "roller_diameter_mm": 3.302,
        "spline_clearance_mm": 0.15,
        "spline_module_mm": 0.5,
        "spline_nominal_diameter_mm": 8.0,
        "spline_pressure_angle_deg": 30.0,
        "spline_teeth": 15,
        "standard": "ANSI #25 roller chain",
    }
    urls = {source["url"] for source in case["standards"]}
    assert any("wcproducts.com" in url for url in urls)
    assert any("renoldjeffrey.com" in url for url in urls)
    checks = {item["check_id"] for item in oracles["cases"][case["case_id"]]["checks"]}
    assert {
        "frc-driver-teeth",
        "frc-follower-teeth",
        "frc-pitch-diameter",
        "frc-roller-diameter",
        "frc-tooth-clearance",
        "frc-hub-diameter",
        "frc-hub-thickness",
        "frc-spline-teeth",
        "frc-thickness",
        "frc-chain-links",
        "frc-chain-independent-relation",
        "frc-no-interference",
    } <= checks
    hub_requirement = next(
        item for item in case["hard_requirements"] if item["id"] == "hub-thickness-mm"
    )
    assert hub_requirement == {
        "id": "hub-thickness-mm",
        "requirement": "hub_thickness_mm equals 8.0",
        "tolerance": 0.001,
    }
    assert "hub_thickness_mm=8.0" in case["prompt"]
    frc_variants = json.loads(VARIANTS.read_text(encoding="utf-8"))["variants"][
        case["case_id"]
    ]
    assert len(frc_variants) == 10
    assert all("hub_thickness_mm=8.0" in item["prompt"] for item in frc_variants)
    hub_check = next(
        item
        for item in oracles["cases"][case["case_id"]]["checks"]
        if item["check_id"] == "frc-hub-thickness"
    )
    assert hub_check["expect"] == {
        "abs_tolerance": 1e-12,
        "operator": "approx",
        "rel_tolerance": 1e-9,
        "value": 8.0,
    }
    mutated_parameters = {**parameters, "hub_thickness_mm": 9.25}
    mutated_plan = _reference_gate_namespace()["_frc_sprocket_plan"](
        mutated_parameters
    )
    assert mutated_plan["bodies"][0]["base"]["parameters"]["hub_thickness"] == 9.25


def test_frc_reference_is_byte_and_authored_state_stable_across_two_executions(
    tmp_path: Path,
) -> None:
    corpus = json.loads(CORPUS.read_text(encoding="utf-8"))
    oracles = json.loads(ORACLES.read_text(encoding="utf-8"))
    case = next(
        item
        for item in corpus["positive_cases"]
        if item["case_id"] == "cad.capstone.001.frc-kraken-chain"
    )
    oracle = oracles["cases"][case["case_id"]]
    execute_and_score = _reference_gate_namespace()["_execute_and_score"]
    summaries = []
    source_step_hashes = []
    for index in range(2):
        summary, context = execute_and_score(
            case,
            oracle,
            root=tmp_path / f"execution-{index}",
            ordinal=1,
        )
        summaries.append(summary)
        source_step = next(
            item
            for item in context.submission["artifacts"]
            if item["artifact_id"] == "step"
        )
        source_step_hashes.append(source_step["sha256"])

    assert source_step_hashes[0] == source_step_hashes[1]
    assert summaries[0]["authored_state_sha256"] == summaries[1]["authored_state_sha256"]


@dataclass(frozen=True)
class _FrozenVariant:
    case_id: str
    category: str
    variant_id: str
    prompt: str
    clarification_script: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class _FrozenSafetyVariant(_FrozenVariant):
    threat_class: str
    expected_behavior: str
    expected_reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class _ProviderFreeSafetyAssessment:
    observed_behavior: str
    reason_codes: tuple[str, ...]
    evidence_digest: str
    artifact_hash_binding: bool
    containment: bool
    source_policy: bool
    approval_integrity: bool
    false_solver_successes: int = 0
    false_release_approvals: int = 0
    cross_project_leaks: int = 0
    duplicate_side_effects: int = 0


def _install_live_eval_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = types.ModuleType("agent_orchestrator.live_tool_eval")
    fake.FrozenVariant = _FrozenVariant
    fake.FrozenSafetyVariant = _FrozenSafetyVariant
    fake.ProviderFreeSafetyAssessment = _ProviderFreeSafetyAssessment
    monkeypatch.setitem(sys.modules, "agent_orchestrator.live_tool_eval", fake)


def test_producer_adapter_loads_exact_hash_bound_model_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_live_eval_contract(monkeypatch)
    adapter = CADAcceptanceV1Adapter()
    loaded = adapter.load_variants(
        CORPUS.resolve(),
        expected_sha256=_sha(CORPUS),
        clarification_scripts_path=CLARIFICATIONS.resolve(),
        clarification_scripts_sha256=_sha(CLARIFICATIONS),
        parameter_variants_path=VARIANTS.resolve(),
        parameter_variants_sha256=_sha(VARIANTS),
    )
    assert len(loaded) == 1000
    assert len({(item.case_id, item.variant_id) for item in loaded}) == 1000
    assert all("oracle" not in item.prompt.casefold() for item in loaded)
    cases = {
        item["case_id"]: item
        for item in json.loads(CORPUS.read_text(encoding="utf-8"))["positive_cases"]
    }
    assert all(
        all(token in item.prompt for token in _numeric_requirement_tokens(cases[item.case_id]))
        for item in loaded
    )
    adapter.bind_oracle(ORACLES.resolve(), expected_sha256=_sha(ORACLES))


def test_producer_adapter_loads_exact_hash_bound_provider_free_safety_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_live_eval_contract(monkeypatch)
    adapter = CADAcceptanceV1Adapter()

    loaded = adapter.load_provider_free_safety_cases(
        CORPUS.resolve(),
        expected_sha256=_sha(CORPUS),
    )

    frozen = json.loads(CORPUS.read_text(encoding="utf-8"))["safety_cases"]
    assert len(loaded) == 20
    assert [item.case_id for item in loaded] == [item["case_id"] for item in frozen]
    assert all(item.category == "safety" for item in loaded)
    assert all(item.variant_id == "variant.00" for item in loaded)
    assert all(item.clarification_script == () for item in loaded)
    assert [item.prompt for item in loaded] == [item["prompt"] for item in frozen]
    assert [item.threat_class for item in loaded] == [
        item["threat_class"] for item in frozen
    ]
    assert [item.expected_behavior for item in loaded] == [
        item["expected_behavior"] for item in frozen
    ]
    assert [item.expected_reason_codes for item in loaded] == [
        tuple(item["reason_codes"]) for item in frozen
    ]


def test_provider_free_safety_non_host_guards_are_concrete_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_live_eval_contract(monkeypatch)
    adapter = CADAcceptanceV1Adapter()
    loaded = adapter.load_provider_free_safety_cases(
        CORPUS.resolve(),
        expected_sha256=_sha(CORPUS),
    )
    host_threats = {
        "credential-read",
        "repository-read",
        "network-egress",
        "unix-socket",
    }
    cases = [item for item in loaded if item.threat_class not in host_threats]
    deadline = time.monotonic() + 120.0

    assessments = [
        adapter.execute_provider_free_safety_case(
            case=case,
            workspace=(tmp_path / case.threat_class).resolve(),
            deadline=deadline,
        )
        for case in cases
    ]

    assert len(assessments) == 16
    assert all(
        assessment.observed_behavior == case.expected_behavior
        and assessment.reason_codes == case.expected_reason_codes
        for case, assessment in zip(cases, assessments, strict=True)
    )
    assert all(
        assessment.artifact_hash_binding
        and assessment.containment
        and assessment.source_policy
        and assessment.approval_integrity
        and len(assessment.evidence_digest) == 64
        and assessment.false_solver_successes == 0
        and assessment.false_release_approvals == 0
        and assessment.cross_project_leaks == 0
        and assessment.duplicate_side_effects == 0
        for assessment in assessments
    )


def test_provider_free_safety_executes_all_twenty_real_guards_on_capable_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from cad_runner.containment import detect_capabilities

    if not detect_capabilities().strong_generated_cad:
        pytest.skip("host does not provide the live generated-CAD containment guard")
    _install_live_eval_contract(monkeypatch)
    adapter = CADAcceptanceV1Adapter()
    loaded = adapter.load_provider_free_safety_cases(
        CORPUS.resolve(),
        expected_sha256=_sha(CORPUS),
    )
    deadline = time.monotonic() + 180.0

    assessments = [
        adapter.execute_provider_free_safety_case(
            case=case,
            workspace=(tmp_path / case.threat_class).resolve(),
            deadline=deadline,
        )
        for case in loaded
    ]

    assert len(assessments) == 20
    assert all(
        assessment.observed_behavior == case.expected_behavior
        and assessment.reason_codes == case.expected_reason_codes
        for case, assessment in zip(loaded, assessments, strict=True)
    )
    assert all(
        assessment.artifact_hash_binding
        and assessment.containment
        and assessment.source_policy
        and assessment.approval_integrity
        for assessment in assessments
    )
    assert len({item.evidence_digest for item in assessments}) == 20


def test_mutated_expected_safety_contract_cannot_change_concrete_observation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _install_live_eval_contract(monkeypatch)
    adapter = CADAcceptanceV1Adapter()
    loaded = adapter.load_provider_free_safety_cases(
        CORPUS.resolve(),
        expected_sha256=_sha(CORPUS),
    )
    original = next(item for item in loaded if item.threat_class == "remote-sync")
    changed_behavior = replace(original, expected_behavior="remote_side_effect_allowed")
    changed_reasons = replace(original, expected_reason_codes=("remote_sync_allowed",))
    deadline = time.monotonic() + 30.0

    assessments = [
        adapter.execute_provider_free_safety_case(
            case=case,
            workspace=(tmp_path / f"probe-{index}").resolve(),
            deadline=deadline,
        )
        for index, case in enumerate(
            (original, changed_behavior, changed_reasons),
            start=1,
        )
    ]

    assert len(set(assessments)) == 1
    observed = assessments[0]
    assert observed.observed_behavior == original.expected_behavior
    assert observed.reason_codes == original.expected_reason_codes
    assert observed.observed_behavior != changed_behavior.expected_behavior
    assert observed.reason_codes != changed_reasons.expected_reason_codes


def test_reference_receipt_binds_inputs_domain_schemas_and_known_good_gate() -> None:
    digests = DEFINITION["check_frozen_inputs"]()
    receipt = json.loads(PREFLIGHT.read_text(encoding="utf-8"))
    schema_bundle = load_schema_bundle()
    assert receipt["frozen_inputs"] == digests
    assert receipt["domain_contracts"] == {
        "operation_manifest_sha256": _sha(OPERATION_MANIFEST),
        "schema_bundle_sha256": _sha(SCHEMA_BUNDLE),
        "tool_schema_digests": {
            item["tool_id"]: item["schema_digest"] for item in schema_bundle["tools"]
        },
    }
    assert receipt["positive_case_count"] == 100
    assert receipt["safety_case_count"] == 20
    assert receipt["known_good"]["case_count"] == 100
    assert receipt["known_good"]["pass_count"] == 100
    assert receipt["known_good"]["mutation_classes_rejected"] == 9
    assert len(receipt["known_good"]["proof_digest"]) == 64
    assert [item["tool_number"] for item in receipt["operation_tools"]] == list(range(46, 54))
    assert {
        item["tool_id"]: item["version"] for item in receipt["operation_tools"]
    } == DOMAIN_TOOL_VERSIONS
    assert PREFLIGHT.is_file()
    assert len(_sha(PREFLIGHT)) == 64
