from __future__ import annotations

from dataclasses import replace

import pytest

from evals.contracts import EvaluationMode, LifecycleStage, Outcome
from evals.lifecycle import (
    CaseEvaluation,
    StageResult,
    aggregate_evaluations,
    detected_mutation_evaluation,
    execution_error_evaluation,
    passing_baseline_evaluation,
    stage_results,
)
from evals.mechanical_cases import MECHANICAL_CASES
from evals.taxonomy import FailureCode


def test_missing_results_stay_in_fixed_baseline_and_mutation_denominators():
    aggregate = aggregate_evaluations([])

    baseline = aggregate["modes"]["baseline"]
    assert baseline["population"] == {
        "declared": 10,
        "enabled": 10,
        "disabled": 0,
        "reported": 0,
        "missing": 10,
    }
    assert baseline["outcomes"] == {
        "not_evaluated": 10,
        "pass": 0,
        "fail": 0,
        "error": 0,
    }
    assert baseline["pass_rate"] == {"numerator": 0, "denominator": 10, "rate": 0.0}

    mutation = aggregate["modes"]["mutation"]
    assert mutation["population"]["declared"] == 10
    assert mutation["population"]["missing"] == 10
    assert mutation["pass_rate"]["denominator"] == 10

    break_mode = aggregate["modes"]["break"]
    assert break_mode["denominator_basis"] == "reported"
    assert break_mode["pass_rate"] == {"numerator": 0, "denominator": 0, "rate": None}


def test_all_baselines_pass_without_promoting_physical_or_release():
    aggregate = aggregate_evaluations(
        [passing_baseline_evaluation(case) for case in MECHANICAL_CASES]
    )
    baseline = aggregate["modes"]["baseline"]
    assert baseline["pass_rate"] == {"numerator": 10, "denominator": 10, "rate": 1.0}
    assert baseline["lifecycle"]["assembly"]["applicable"] == 2
    assert baseline["lifecycle"]["assembly"]["not_applicable"] == 8
    assert baseline["lifecycle"]["assembly"]["pass_rate"] == {
        "numerator": 2,
        "denominator": 2,
        "rate": 1.0,
    }
    for stage in ("physical", "released"):
        assert baseline["lifecycle"][stage]["outcomes"]["not_evaluated"] == 10
        assert baseline["lifecycle"][stage]["pass_rate"] == {
            "numerator": 0,
            "denominator": 10,
            "rate": 0.0,
        }


def test_errors_and_not_evaluated_rows_cannot_shrink_the_denominator():
    aggregate = aggregate_evaluations([execution_error_evaluation(MECHANICAL_CASES[0])])
    baseline = aggregate["modes"]["baseline"]
    assert baseline["population"]["reported"] == 1
    assert baseline["population"]["missing"] == 9
    assert baseline["outcomes"]["error"] == 1
    assert baseline["outcomes"]["not_evaluated"] == 9
    assert baseline["pass_rate"]["denominator"] == 10
    assert baseline["lifecycle"]["executable"]["outcomes"]["error"] == 1


def test_mutation_detection_is_separate_from_baseline_success():
    mutation_records = [
        detected_mutation_evaluation(case, case.mutations[0].id)
        for case in MECHANICAL_CASES
    ]
    aggregate = aggregate_evaluations(mutation_records)
    assert aggregate["modes"]["baseline"]["outcomes"]["not_evaluated"] == 10
    mutation = aggregate["modes"]["mutation"]
    assert mutation["pass_rate"] == {"numerator": 10, "denominator": 10, "rate": 1.0}
    assert mutation["lifecycle"]["mechanical"]["outcomes"]["fail"] == 8
    assert mutation["lifecycle"]["assembly"]["outcomes"]["fail"] == 2
    assert all(row["failure_codes"] for row in mutation["cases"])


def test_break_mode_is_reported_in_its_own_population():
    baseline = passing_baseline_evaluation(MECHANICAL_CASES[0])
    break_record = CaseEvaluation(
        case_id=baseline.case_id,
        mode=EvaluationMode.BREAK,
        variant_id="repair-probe",
        outcome=Outcome.PASS,
        stages=baseline.stages,
    )
    aggregate = aggregate_evaluations([break_record])
    assert aggregate["modes"]["break"]["pass_rate"] == {
        "numerator": 1,
        "denominator": 1,
        "rate": 1.0,
    }
    assert aggregate["modes"]["baseline"]["population"]["reported"] == 0


def test_disabled_case_is_retained_and_zero_enabled_denominator_is_null():
    disabled = replace(
        MECHANICAL_CASES[0],
        enabled=False,
        disabled_reason="fixture intentionally unavailable",
    )
    aggregate = aggregate_evaluations([], cases=(disabled,))
    baseline = aggregate["modes"]["baseline"]
    assert baseline["population"]["declared"] == 1
    assert baseline["population"]["disabled"] == 1
    assert baseline["cases"][0]["disabled_reason"] == "fixture intentionally unavailable"
    assert baseline["pass_rate"]["denominator"] == 1
    assert baseline["enabled_pass_rate"] == {
        "numerator": 0,
        "denominator": 0,
        "rate": None,
    }


def test_completely_empty_registry_has_null_rates():
    aggregate = aggregate_evaluations([], cases=())
    for mode in ("baseline", "mutation", "break"):
        assert aggregate["modes"][mode]["pass_rate"]["rate"] is None


def test_duplicate_results_and_invalid_stage_claims_are_rejected():
    record = passing_baseline_evaluation(MECHANICAL_CASES[0])
    with pytest.raises(ValueError, match="duplicate mechanical result"):
        aggregate_evaluations([record, record])
    with pytest.raises(ValueError, match="non-applicable"):
        StageResult(LifecycleStage.ASSEMBLY, False, Outcome.PASS)
    with pytest.raises(ValueError, match="requires a failure code"):
        StageResult(LifecycleStage.MECHANICAL, True, Outcome.ERROR)
    with pytest.raises(ValueError, match="passing"):
        StageResult(
            LifecycleStage.MECHANICAL,
            True,
            Outcome.PASS,
            FailureCode.MEASUREMENT_ERROR,
        )


def test_baseline_outcome_must_match_required_lifecycle():
    case = MECHANICAL_CASES[0]
    bad = CaseEvaluation(
        case_id=case.id,
        mode=EvaluationMode.BASELINE,
        outcome=Outcome.PASS,
        stages=stage_results(
            case,
            {
                LifecycleStage.EXECUTABLE: Outcome.PASS,
                LifecycleStage.MEASURED: Outcome.PASS,
                LifecycleStage.PACKAGED: Outcome.PASS,
            },
        ),
    )
    with pytest.raises(ValueError, match="does not match required lifecycle"):
        aggregate_evaluations([bad])


def test_registry_applicability_cannot_be_overridden_by_result():
    baseline = passing_baseline_evaluation(MECHANICAL_CASES[0])
    stages = list(baseline.stages)
    stages[3] = StageResult(LifecycleStage.ASSEMBLY, True, Outcome.PASS)
    bad = replace(baseline, stages=tuple(stages))
    with pytest.raises(ValueError, match="does not match registry"):
        aggregate_evaluations([bad])


def test_passing_mutation_must_detect_its_declared_taxonomy_code():
    case = MECHANICAL_CASES[0]
    wrong_code = FailureCode.MEASUREMENT_ERROR
    bad = CaseEvaluation(
        case_id=case.id,
        mode=EvaluationMode.MUTATION,
        variant_id=case.mutations[0].id,
        outcome=Outcome.PASS,
        stages=stage_results(
            case,
            {
                LifecycleStage.EXECUTABLE: Outcome.PASS,
                LifecycleStage.MEASURED: Outcome.PASS,
                LifecycleStage.MECHANICAL: Outcome.FAIL,
            },
            {LifecycleStage.MECHANICAL: wrong_code},
        ),
        failure_codes=(wrong_code,),
    )
    with pytest.raises(ValueError, match="passing mutation result must detect"):
        aggregate_evaluations([bad])
