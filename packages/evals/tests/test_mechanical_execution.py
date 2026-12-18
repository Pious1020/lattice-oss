from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from evals.contracts import LifecycleStage, Outcome
from evals.lifecycle import aggregate_evaluations
from evals.mechanical_cases import MECHANICAL_CASES
from evals.mechanical_evaluator import (
    ExecutedMechanicalEvaluation,
    execute_mechanical_evaluation,
)


@pytest.fixture(scope="module")
def executed_suite(tmp_path_factory: pytest.TempPathFactory):
    root = tmp_path_factory.mktemp("executed-mechanical-suite")
    baselines: dict[str, ExecutedMechanicalEvaluation] = {}
    mutations: dict[str, ExecutedMechanicalEvaluation] = {}
    for case in MECHANICAL_CASES:
        baselines[case.id] = execute_mechanical_evaluation(
            case.id, root / case.id / "baseline"
        )
        mutation = case.mutations[0]
        mutations[case.id] = execute_mechanical_evaluation(
            case.id,
            root / case.id / mutation.id,
            mutation_id=mutation.id,
        )
    return baselines, mutations


@pytest.mark.parametrize("case", MECHANICAL_CASES, ids=lambda case: case.id)
def test_baseline_result_is_driven_by_actual_step_measurements(case, executed_suite):
    baselines, _mutations = executed_suite
    run = baselines[case.id]

    assert run.evaluation.outcome is Outcome.PASS
    assert tuple(item.measurement_id for item in run.observations) == tuple(
        item.id for item in case.measurements
    )
    assert all(item.outcome is Outcome.PASS for item in run.observations)
    assert all(item.artifact_sha256 for item in run.observations)
    assert run.package_path is not None and run.package_path.is_file()
    assert run.package_sha256 == hashlib.sha256(run.package_path.read_bytes()).hexdigest()
    assert run.evaluation.stage(LifecycleStage.PACKAGED).outcome is Outcome.PASS
    assert run.evaluation.stage(LifecycleStage.PHYSICAL).outcome is Outcome.NOT_EVALUATED
    assert run.evaluation.stage(LifecycleStage.RELEASED).outcome is Outcome.NOT_EVALUATED


@pytest.mark.parametrize("case", MECHANICAL_CASES, ids=lambda case: case.id)
def test_real_negative_geometry_detects_declared_failure(case, executed_suite):
    _baselines, mutations = executed_suite
    run = mutations[case.id]
    mutation = case.mutations[0]

    assert run.evaluation.outcome is Outcome.PASS
    assert mutation.expected_failure in run.evaluation.failure_codes
    assert any(item.outcome is Outcome.FAIL for item in run.observations)
    assert run.package_path is None
    assert run.evaluation.stage(LifecycleStage.PACKAGED).outcome is Outcome.NOT_EVALUATED


def test_actual_suite_metrics_keep_all_baselines_and_mutations_in_denominator(
    executed_suite,
):
    baselines, mutations = executed_suite
    aggregate = aggregate_evaluations(
        [
            *(run.evaluation for run in baselines.values()),
            *(run.evaluation for run in mutations.values()),
        ]
    )

    assert aggregate["modes"]["baseline"]["pass_rate"] == {
        "numerator": 10,
        "denominator": 10,
        "rate": 1.0,
    }
    assert aggregate["modes"]["mutation"]["pass_rate"] == {
        "numerator": 10,
        "denominator": 10,
        "rate": 1.0,
    }
    assert aggregate["modes"]["baseline"]["lifecycle"]["physical"]["outcomes"][
        "not_evaluated"
    ] == 10


def test_evaluation_refuses_to_overwrite_existing_fixture_directory(tmp_path: Path):
    output = tmp_path / "clamp"
    execute_mechanical_evaluation("clamp", output)

    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        execute_mechanical_evaluation("clamp", output)
