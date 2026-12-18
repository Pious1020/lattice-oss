"""Lifecycle records and denominator-safe Goal 5 aggregation."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Mapping

from .contracts import EvaluationMode, LIFECYCLE_STAGE_ORDER, LifecycleStage, Outcome
from .mechanical_cases import MECHANICAL_CASES, MECHANICAL_SUITE_ID, MechanicalCase
from .taxonomy import FAILURE_TAXONOMY_VERSION, FailureCode, failure_code

EVALUATION_SCHEMA_VERSION = "mechanical-evaluation.v1"


@dataclass(frozen=True)
class StageResult:
    """One explicit lifecycle claim for one fixture result."""

    stage: LifecycleStage
    applicable: bool
    outcome: Outcome
    failure_code: FailureCode | None = None
    detail: str | None = None
    evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.applicable and self.outcome is not Outcome.NOT_EVALUATED:
            raise ValueError(f"non-applicable {self.stage} must be not_evaluated")
        if self.outcome is Outcome.PASS and self.failure_code is not None:
            raise ValueError(f"passing {self.stage} cannot carry a failure code")
        if self.outcome in (Outcome.FAIL, Outcome.ERROR) and self.failure_code is None:
            raise ValueError(f"{self.outcome} {self.stage} requires a failure code")
        if self.outcome is Outcome.NOT_EVALUATED and self.failure_code is not None:
            raise ValueError(f"not_evaluated {self.stage} cannot carry a failure code")

    def to_dict(self) -> dict[str, object]:
        return {
            "stage": self.stage.value,
            "applicable": self.applicable,
            "outcome": self.outcome.value,
            "failure_code": self.failure_code.value if self.failure_code else None,
            "detail": self.detail,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True)
class CaseEvaluation:
    """Model-free result for one declared baseline, mutation, or break case."""

    case_id: str
    mode: EvaluationMode
    outcome: Outcome
    stages: tuple[StageResult, ...]
    variant_id: str | None = None
    failure_codes: tuple[FailureCode, ...] = ()
    elapsed_s: float | None = None

    def __post_init__(self) -> None:
        if tuple(stage.stage for stage in self.stages) != LIFECYCLE_STAGE_ORDER:
            raise ValueError("case evaluation must contain every lifecycle stage in order")
        if self.mode is EvaluationMode.BASELINE and self.variant_id is not None:
            raise ValueError("baseline evaluation cannot have variant_id")
        if self.mode is EvaluationMode.MUTATION and not self.variant_id:
            raise ValueError("mutation evaluation requires variant_id")
        if self.elapsed_s is not None and self.elapsed_s < 0:
            raise ValueError("elapsed_s cannot be negative")
        if self.outcome in (Outcome.FAIL, Outcome.ERROR) and not self.failure_codes:
            raise ValueError(f"{self.outcome} evaluation requires a failure code")
        if self.outcome is Outcome.NOT_EVALUATED and self.failure_codes:
            raise ValueError("not_evaluated evaluation cannot carry failure codes")
        stage_codes = tuple(
            stage.failure_code for stage in self.stages if stage.failure_code is not None
        )
        undeclared = set(stage_codes).difference(self.failure_codes)
        if undeclared:
            raise ValueError(f"stage failure codes missing from evaluation: {sorted(undeclared)}")

    @property
    def result_id(self) -> str:
        suffix = f":{self.variant_id}" if self.variant_id else ""
        return f"{self.case_id}[{self.mode.value}{suffix}]"

    def stage(self, lifecycle_stage: LifecycleStage) -> StageResult:
        return next(item for item in self.stages if item.stage is lifecycle_stage)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": EVALUATION_SCHEMA_VERSION,
            "taxonomy_version": FAILURE_TAXONOMY_VERSION,
            "result_id": self.result_id,
            "case_id": self.case_id,
            "mode": self.mode.value,
            "variant_id": self.variant_id,
            "outcome": self.outcome.value,
            "failure_codes": [code.value for code in self.failure_codes],
            "elapsed_s": self.elapsed_s,
            "lifecycle": [stage.to_dict() for stage in self.stages],
        }


def stage_results(
    case: MechanicalCase,
    outcomes: Mapping[LifecycleStage, Outcome] | None = None,
    failures: Mapping[LifecycleStage, str | FailureCode] | None = None,
) -> tuple[StageResult, ...]:
    """Build a complete ordered lifecycle vector for ``case``.

    Unspecified applicable stages are ``not_evaluated``.  Non-applicable
    stages are always ``not_evaluated`` regardless of caller input.
    """

    outcomes = outcomes or {}
    failures = failures or {}
    rows: list[StageResult] = []
    for stage in LIFECYCLE_STAGE_ORDER:
        applicable = case.is_applicable(stage)
        outcome = outcomes.get(stage, Outcome.NOT_EVALUATED)
        if not applicable:
            outcome = Outcome.NOT_EVALUATED
        code = failure_code(failures[stage]) if stage in failures else None
        rows.append(StageResult(stage, applicable, outcome, code))
    return tuple(rows)


def not_evaluated_evaluation(
    case: MechanicalCase,
    *,
    mode: EvaluationMode = EvaluationMode.BASELINE,
    variant_id: str | None = None,
) -> CaseEvaluation:
    return CaseEvaluation(
        case_id=case.id,
        mode=mode,
        variant_id=variant_id,
        outcome=Outcome.NOT_EVALUATED,
        stages=stage_results(case),
    )


def passing_baseline_evaluation(case: MechanicalCase) -> CaseEvaluation:
    """Compatibility constructor for an already-proven successful case.

    This does not execute or measure a fixture.  New proof-producing callers
    must use :func:`evals.mechanical_evaluator.execute_mechanical_evaluation`.
    Physical validation and release still require imported external evidence
    and an explicit decision, so neither is promoted by this adapter.
    """

    outcomes = {
        LifecycleStage.EXECUTABLE: Outcome.PASS,
        LifecycleStage.MEASURED: Outcome.PASS,
        LifecycleStage.MECHANICAL: Outcome.PASS,
        LifecycleStage.ASSEMBLY: Outcome.PASS,
        LifecycleStage.PACKAGED: Outcome.PASS,
    }
    return CaseEvaluation(
        case_id=case.id,
        mode=EvaluationMode.BASELINE,
        outcome=Outcome.PASS,
        stages=stage_results(case, outcomes),
    )


def execution_error_evaluation(
    case: MechanicalCase,
    code: FailureCode = FailureCode.EXECUTION_ERROR,
) -> CaseEvaluation:
    return CaseEvaluation(
        case_id=case.id,
        mode=EvaluationMode.BASELINE,
        outcome=Outcome.ERROR,
        stages=stage_results(
            case,
            {LifecycleStage.EXECUTABLE: Outcome.ERROR},
            {LifecycleStage.EXECUTABLE: code},
        ),
        failure_codes=(code,),
    )


def detected_mutation_evaluation(case: MechanicalCase, mutation_id: str) -> CaseEvaluation:
    """Compatibility constructor for an already-proven mutation detection."""

    try:
        mutation = next(item for item in case.mutations if item.id == mutation_id)
    except StopIteration as exc:
        raise KeyError(f"{case.id}: unknown mutation {mutation_id!r}") from exc
    code = mutation.expected_failure
    condition_stage = (
        LifecycleStage.ASSEMBLY
        if code
        in {
            FailureCode.ASSEMBLY_INTERFERENCE,
            FailureCode.ASSEMBLY_PAIR_COVERAGE_INCOMPLETE,
            FailureCode.ASSEMBLY_SUBSET_UNRESOLVED,
            FailureCode.ASSEMBLY_TRANSFORM_INVALID,
            FailureCode.TOPOLOGY_DUPLICATE_SOLID,
        }
        else LifecycleStage.MECHANICAL
    )
    return CaseEvaluation(
        case_id=case.id,
        mode=EvaluationMode.MUTATION,
        variant_id=mutation.id,
        outcome=Outcome.PASS,
        stages=stage_results(
            case,
            {
                LifecycleStage.EXECUTABLE: Outcome.PASS,
                LifecycleStage.MEASURED: Outcome.PASS,
                condition_stage: Outcome.FAIL,
            },
            {condition_stage: code},
        ),
        failure_codes=(code,),
    )


def _rate(numerator: int, denominator: int) -> dict[str, int | float | None]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


def _baseline_outcome(record: CaseEvaluation, case: MechanicalCase) -> Outcome:
    required_stages = [
        LifecycleStage.EXECUTABLE,
        LifecycleStage.MEASURED,
        LifecycleStage.MECHANICAL,
        LifecycleStage.PACKAGED,
    ]
    if case.is_applicable(LifecycleStage.ASSEMBLY):
        required_stages.append(LifecycleStage.ASSEMBLY)
    outcomes = [record.stage(stage).outcome for stage in required_stages]
    if Outcome.ERROR in outcomes:
        return Outcome.ERROR
    if Outcome.FAIL in outcomes:
        return Outcome.FAIL
    if Outcome.NOT_EVALUATED in outcomes:
        return Outcome.NOT_EVALUATED
    return Outcome.PASS


def _stage_summary(rows: list[tuple[CaseEvaluation, MechanicalCase]]) -> dict[str, object]:
    summary: dict[str, object] = {}
    for stage in LIFECYCLE_STAGE_ORDER:
        applicable_results = [record.stage(stage) for record, _case in rows if record.stage(stage).applicable]
        counts = Counter(item.outcome.value for item in applicable_results)
        for outcome in Outcome:
            counts.setdefault(outcome.value, 0)
        applicable_count = len(applicable_results)
        summary[stage.value] = {
            "applicable": applicable_count,
            "not_applicable": len(rows) - applicable_count,
            "outcomes": dict(counts),
            "pass_rate": _rate(counts[Outcome.PASS.value], applicable_count),
        }
    return summary


def aggregate_evaluations(
    records: Iterable[CaseEvaluation],
    *,
    cases: tuple[MechanicalCase, ...] = MECHANICAL_CASES,
) -> dict[str, object]:
    """Aggregate immutable populations without dropping missing or error rows.

    Baseline and mutation denominators come from the registry, not result files.
    Break mode has no canonical registry population, so its denominator is
    explicitly labelled ``reported`` and is never mixed into baseline metrics.
    """

    case_by_id = {case.id: case for case in cases}
    if len(case_by_id) != len(cases):
        raise ValueError("mechanical case ids must be unique")

    record_by_key: dict[tuple[EvaluationMode, str, str | None], CaseEvaluation] = {}
    for record in records:
        if record.case_id not in case_by_id:
            raise ValueError(f"result references undeclared case {record.case_id!r}")
        case = case_by_id[record.case_id]
        for stage in LIFECYCLE_STAGE_ORDER:
            actual = record.stage(stage).applicable
            expected = case.is_applicable(stage)
            if actual != expected:
                raise ValueError(
                    f"{record.result_id}: {stage.value} applicability {actual} "
                    f"does not match registry {expected}"
                )
        key = (record.mode, record.case_id, record.variant_id)
        if key in record_by_key:
            raise ValueError(f"duplicate mechanical result {record.result_id}")
        if record.mode is EvaluationMode.MUTATION:
            mutations = {item.id: item for item in case.mutations}
            mutation_ids = set(mutations)
            if record.variant_id not in mutation_ids:
                raise ValueError(f"result references undeclared mutation {record.result_id}")
            mutation = mutations[record.variant_id]
            if record.outcome is Outcome.PASS and (
                mutation.expected_failure not in record.failure_codes
                or not any(
                    record.stage(stage).outcome is Outcome.FAIL
                    for stage in (LifecycleStage.MECHANICAL, LifecycleStage.ASSEMBLY)
                    if record.stage(stage).applicable
                )
            ):
                raise ValueError(
                    f"{record.result_id}: passing mutation result must detect "
                    f"{mutation.expected_failure.value}"
                )
        elif record.mode is EvaluationMode.BASELINE:
            derived = _baseline_outcome(record, case)
            if record.outcome is not derived:
                raise ValueError(
                    f"{record.result_id}: outcome {record.outcome.value} does not match "
                    f"required lifecycle outcome {derived.value}"
                )
        record_by_key[key] = record

    declarations: dict[EvaluationMode, list[tuple[MechanicalCase, str | None]]] = {
        EvaluationMode.BASELINE: [(case, None) for case in cases],
        EvaluationMode.MUTATION: [
            (case, mutation.id) for case in cases for mutation in case.mutations
        ],
        EvaluationMode.BREAK: [],
    }

    modes: dict[str, object] = {}
    for mode in EvaluationMode:
        declared = declarations[mode]
        rows: list[tuple[CaseEvaluation, MechanicalCase]] = []
        reported = 0
        if declared:
            for case, variant_id in declared:
                key = (mode, case.id, variant_id)
                record = record_by_key.get(key)
                if record is None:
                    record = not_evaluated_evaluation(
                        case,
                        mode=mode,
                        variant_id=variant_id,
                    )
                else:
                    reported += 1
                rows.append((record, case))
            denominator_basis = "declared"
        else:
            break_records = sorted(
                (record for key, record in record_by_key.items() if key[0] is mode),
                key=lambda item: item.result_id,
            )
            rows = [(record, case_by_id[record.case_id]) for record in break_records]
            reported = len(rows)
            denominator_basis = "reported"

        outcome_counts = Counter(record.outcome.value for record, _case in rows)
        for outcome in Outcome:
            outcome_counts.setdefault(outcome.value, 0)
        declared_count = len(declared) if declared else len(rows)
        enabled_count = sum(1 for _record, case in rows if case.enabled)
        disabled_count = len(rows) - enabled_count
        mode_rows: list[dict[str, object]] = []
        for record, case in rows:
            row = record.to_dict()
            row.update(
                {
                    "enabled": case.enabled,
                    "disabled_reason": case.disabled_reason,
                    "reported": (record.mode, record.case_id, record.variant_id)
                    in record_by_key,
                }
            )
            mode_rows.append(row)

        modes[mode.value] = {
            "denominator_basis": denominator_basis,
            "population": {
                "declared": declared_count,
                "enabled": enabled_count,
                "disabled": disabled_count,
                "reported": reported,
                "missing": declared_count - reported if denominator_basis == "declared" else 0,
            },
            "outcomes": dict(outcome_counts),
            "pass_rate": _rate(outcome_counts[Outcome.PASS.value], declared_count),
            "enabled_pass_rate": _rate(
                sum(1 for record, case in rows if case.enabled and record.outcome is Outcome.PASS),
                enabled_count,
            ),
            "lifecycle": _stage_summary(rows),
            "cases": mode_rows,
        }

    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "suite_id": MECHANICAL_SUITE_ID,
        "taxonomy_version": FAILURE_TAXONOMY_VERSION,
        "modes": modes,
    }
