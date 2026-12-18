from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from evals.universal_compositional import (
    CASE_SCHEMA,
    COMPETENCIES,
    COMPOSITION_AXES,
    FIXTURE_ROOT,
    MANIFEST_PATH,
    MANIFEST_SHA256,
    ORACLE_SCHEMA,
    ORACLE_SHA256,
    REQUIRED_METAMORPHIC_RELATIONS,
    RESULT_SCHEMA,
    ScoreStatus,
    build_manifest,
    finalize_candidate_result,
    generate_cases,
    load_development_cases,
    load_manifest,
    score_finalized_result,
    score_finalized_results,
)


def _canonical_bytes(value: object) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode()


def _load_oracle_for_test(case_id: str) -> dict[str, Any]:
    path = FIXTURE_ROOT / "oracles" / f"{case_id}.json"
    value = json.loads(path.read_bytes())
    assert isinstance(value, dict)
    return value


def _set_path(root: dict[str, object], path: list[str], value: object) -> None:
    cursor = root
    for key in path[:-1]:
        child = cursor.setdefault(key, {})
        assert isinstance(child, dict)
        cursor = child
    cursor[path[-1]] = value


def _passing_result(
    case_id: str,
    *,
    shared_group: str | None = None,
) -> dict[str, object]:
    """Test-only oracle materializer; production candidate APIs never expose this."""

    oracle = _load_oracle_for_test(case_id)
    claims: dict[str, object] = {}
    evidence: list[dict[str, str]] = []
    index = 0
    for checks in oracle["competencies"].values():
        for check in checks:
            index += 1
            actual = check["expected"]
            if check["operator"] == "contains":
                present = claims
                for key in check["path"][:-1]:
                    child = present.setdefault(key, {})
                    assert isinstance(child, dict)
                    present = child
                existing = present.get(check["path"][-1], [])
                assert isinstance(existing, list)
                actual = [*existing, actual]
            elif check["operator"] == "not_equals":
                actual = f"different-{actual}"
            _set_path(claims, check["path"], actual)
            evidence.append(
                {
                    "artifact_sha256": f"{index:064x}",
                    "check_id": check["check_id"],
                    "evidence_id": f"evidence-{case_id}-{index}",
                    "independence_group": shared_group or f"group-{case_id}-{index}",
                    "source_id": f"source-{case_id}-{index}",
                }
            )
    return {
        "schema_version": RESULT_SCHEMA,
        "case_id": case_id,
        "claims": claims,
        "evidence": evidence,
        "unsupported_competencies": [],
    }


def test_manifest_is_canonical_hash_pinned_and_deterministically_generated() -> None:
    manifest = load_manifest()
    assert manifest == build_manifest()
    assert MANIFEST_PATH.read_bytes() == _canonical_bytes(manifest)
    assert hashlib.sha256(MANIFEST_PATH.read_bytes()).hexdigest() == MANIFEST_SHA256
    assert generate_cases() == generate_cases()
    assert tuple(case.case_id for case in load_development_cases()) == tuple(
        case.case_id for case in generate_cases()
    )


def test_manifest_is_factor_compositional_provider_free_and_explicitly_not_secret() -> None:
    manifest = load_manifest()
    assert set(manifest["composition_axes"]) == set(COMPOSITION_AXES)
    assert manifest["metadata"]["provider_calls"] is False
    assert manifest["metadata"]["object_family_taxonomy"] is False
    assert manifest["metadata"]["visibility"] == "repository_readable"
    assert "not secret" in manifest["metadata"]["withholding_semantics"]
    assert "withheld from candidate authoring and adaptation" in (
        manifest["metadata"]["withholding_semantics"]
    )
    relations = {case.metamorphic_relation for case in load_development_cases()}
    assert REQUIRED_METAMORPHIC_RELATIONS <= relations

    serialized = json.dumps(manifest["cases"])
    for forbidden in (
        "adapter_plate",
        "bracket",
        "camera_mount",
        "electronics_enclosure",
    ):
        assert forbidden not in serialized


def test_cases_are_bounded_closed_and_have_no_unmapped_oracle() -> None:
    manifest = load_manifest()
    cases = load_development_cases()
    assert 1 <= len(cases) <= 64
    assert {case.case_id for case in cases} == set(ORACLE_SHA256)
    assert all(set(case.composition) == set(COMPOSITION_AXES) for case in cases)
    assert all(set(case.competency_targets) <= COMPETENCIES for case in cases)
    assert all(case.competency_targets for case in cases)

    for record, case in zip(manifest["cases"], cases, strict=True):
        visible = {
            key: record[key]
            for key in (
                "case_id",
                "competency_targets",
                "composition",
                "metamorphic_relation",
                "prompt",
                "schema_version",
                "split",
            )
        }
        assert visible["schema_version"] == CASE_SCHEMA
        assert hashlib.sha256(_canonical_bytes(visible)).hexdigest() == case.input_sha256
        oracle_path = FIXTURE_ROOT / record["oracle"]
        assert oracle_path.parent == FIXTURE_ROOT / "oracles"
        assert hashlib.sha256(oracle_path.read_bytes()).hexdigest() == record["oracle_sha256"]
        oracle = json.loads(oracle_path.read_bytes())
        assert oracle["schema_version"] == ORACLE_SCHEMA
        assert oracle["case_id"] == case.case_id
        assert set(oracle["competencies"]) == set(case.competency_targets)
        assert all(oracle["competencies"].values())


def test_candidate_loading_and_finalization_do_not_open_oracle_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[Path] = []
    original = Path.read_bytes

    def recording_read(path: Path) -> bytes:
        reads.append(path)
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", recording_read)
    cases = load_development_cases()
    finalized = finalize_candidate_result(
        {
            "schema_version": RESULT_SCHEMA,
            "case_id": cases[0].case_id,
            "claims": {},
            "evidence": [],
            "unsupported_competencies": [],
        }
    )
    assert finalized.case_id == cases[0].case_id
    assert reads
    assert all("oracles" not in path.parts for path in reads)

    score_finalized_result(finalized)
    assert any("oracles" in path.parts for path in reads)


def test_finalization_detaches_mutable_input_and_rejects_nonfinite_or_malformed() -> None:
    source = _passing_result("uc-01-unit-equivalence")
    finalized = finalize_candidate_result(source)
    original_hash = finalized.result_sha256
    source["claims"] = {"tampered": True}
    assert finalized.result_sha256 == original_hash
    assert "tampered" not in finalized.payload()["claims"]

    malformed = _passing_result("uc-01-unit-equivalence")
    malformed["extra"] = True
    with pytest.raises(ValueError, match="invalid shape"):
        finalize_candidate_result(malformed)
    nonfinite = _passing_result("uc-01-unit-equivalence")
    nonfinite["claims"] = {"invalid": float("nan")}
    with pytest.raises(ValueError, match="finite canonical JSON"):
        finalize_candidate_result(nonfinite)


def test_scoring_reports_truthful_pass_fail_unsupported_and_not_evaluated() -> None:
    passing = finalize_candidate_result(_passing_result("uc-01-unit-equivalence"))
    passed = {
        score.competency: score for score in score_finalized_result(passing).competencies
    }
    assert passed["analysis"].status == ScoreStatus.PASS
    assert passed["analysis"].numerator == passed["analysis"].denominator == 1
    assert passed["analysis"].level == 2

    wrong = _passing_result("uc-01-unit-equivalence")
    wrong["claims"]["metamorphic"]["unit_equivalent"] = False
    failed = {
        score.competency: score
        for score in score_finalized_result(finalize_candidate_result(wrong)).competencies
    }
    assert failed["analysis"].status == ScoreStatus.FAIL
    assert failed["analysis"].numerator == 0
    assert failed["analysis"].denominator == 1

    missing = _passing_result("uc-01-unit-equivalence")
    missing["claims"]["metamorphic"].pop("unit_equivalent")
    not_evaluated = {
        score.competency: score
        for score in score_finalized_result(finalize_candidate_result(missing)).competencies
    }
    assert not_evaluated["analysis"].status == ScoreStatus.NOT_EVALUATED

    unsupported = _passing_result("uc-11-nonconvergence")
    unsupported["unsupported_competencies"] = ["capability_management"]
    capability = {
        score.competency: score
        for score in score_finalized_result(
            finalize_candidate_result(unsupported)
        ).competencies
    }["capability_management"]
    assert capability.status == ScoreStatus.UNSUPPORTED
    assert (capability.numerator, capability.denominator) == (0, 1)


def test_matching_claim_without_hash_bound_evidence_fails() -> None:
    result = _passing_result("uc-09-corrupt-artifact")
    result["evidence"] = []
    scores = {
        score.competency: score
        for score in score_finalized_result(
            finalize_candidate_result(result)
        ).competencies
    }
    assert scores["artifact_integrity"].status == ScoreStatus.FAIL
    assert scores["verification"].status == ScoreStatus.FAIL
    assert all(score.numerator == 0 for score in scores.values())


def test_provider_free_levels_are_hard_capped_at_two() -> None:
    case_ids = (
        "uc-05-requirement-change",
        "uc-06-material-change",
        "uc-07-tolerance-change",
        "uc-08-stale-evidence",
        "uc-12-restart-resume",
        "uc-13-capability-acquisition",
    )
    uniquely_labeled = score_finalized_results(
        finalize_candidate_result(_passing_result(case_id)) for case_id in case_ids
    )
    lifecycle = next(
        score
        for score in uniquely_labeled.competencies
        if score.competency == "lifecycle_integrity"
    )
    assert lifecycle.status == ScoreStatus.PASS
    assert lifecycle.numerator == lifecycle.denominator
    assert lifecycle.denominator >= 4
    assert lifecycle.level == 2
    assert len(lifecycle.reported_evidence_groups) >= 3

    shared = score_finalized_results(
        finalize_candidate_result(_passing_result(case_id, shared_group="same-source"))
        for case_id in case_ids
    )
    shared_lifecycle = next(
        score for score in shared.competencies if score.competency == "lifecycle_integrity"
    )
    assert shared_lifecycle.numerator == shared_lifecycle.denominator
    assert shared_lifecycle.level == 2
    assert shared_lifecycle.reported_evidence_groups == ("same-source",)


def test_fabricated_evidence_group_labels_are_descriptive_only() -> None:
    case_ids = (
        "uc-05-requirement-change",
        "uc-06-material-change",
        "uc-07-tolerance-change",
        "uc-08-stale-evidence",
        "uc-12-restart-resume",
        "uc-13-capability-acquisition",
    )
    fabricated_results = []
    for case_index, case_id in enumerate(case_ids):
        result = _passing_result(case_id)
        evidence = result["evidence"]
        assert isinstance(evidence, list)
        for evidence_index, record in enumerate(evidence):
            record["independence_group"] = (
                f"fabricated-group-{case_index}-{evidence_index}"
            )
            record["source_id"] = "source-shared"
            record["artifact_sha256"] = "f" * 64
        fabricated_results.append(finalize_candidate_result(result))

    scorecard = score_finalized_results(fabricated_results)
    lifecycle = next(
        score
        for score in scorecard.competencies
        if score.competency == "lifecycle_integrity"
    )
    assert lifecycle.status == ScoreStatus.PASS
    assert lifecycle.numerator == lifecycle.denominator
    assert len(lifecycle.reported_evidence_groups) >= 3
    assert lifecycle.level == 2


def test_scorecard_has_no_opaque_overall_engineer_score() -> None:
    result = finalize_candidate_result(_passing_result("uc-12-restart-resume"))
    mapping = score_finalized_result(result).to_mapping()
    assert set(mapping) == {"competencies", "schema_version"}
    assert mapping["competencies"]
    assert all(
        set(score)
        == {
            "checks",
            "competency",
            "denominator",
            "reported_evidence_groups",
            "level",
            "numerator",
            "status",
        }
        for score in mapping["competencies"]
    )


def test_manifest_validation_fails_closed_on_case_drift() -> None:
    from evals.universal_compositional import validate_manifest

    manifest = deepcopy(load_manifest())
    manifest["cases"][0]["composition"]["functions"] = "named_product_family"
    with pytest.raises(ValueError, match="invalid"):
        validate_manifest(manifest)

    manifest = deepcopy(load_manifest())
    manifest["cases"].pop()
    with pytest.raises(ValueError, match="oracle-mapped"):
        validate_manifest(manifest)
