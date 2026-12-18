"""Model-backed release benchmarks and model-free mechanical evaluations."""

from .contracts import LIFECYCLE_SEMANTICS, EvaluationMode, LifecycleStage, Outcome
from .lifecycle import CaseEvaluation, StageResult, aggregate_evaluations
from .mechanical_evaluator import (
    ExecutedMechanicalEvaluation,
    MeasurementObservation,
    execute_mechanical_evaluation,
)
from .mechanical_cases import MECHANICAL_CASES, mechanical_case
from .taxonomy import FAILURE_TAXONOMY_VERSION, FailureCode
from .universal_compositional import (
    COMPETENCIES,
    REQUIRED_METAMORPHIC_RELATIONS,
    CompositionalScorecard,
    DevelopmentCase,
    FinalizedCandidateResult,
    ScoreStatus,
    build_manifest,
    finalize_candidate_result,
    generate_cases,
    load_development_cases,
    load_manifest,
    score_finalized_result,
    score_finalized_results,
)

__all__ = [
    "FAILURE_TAXONOMY_VERSION",
    "LIFECYCLE_SEMANTICS",
    "MECHANICAL_CASES",
    "CaseEvaluation",
    "COMPETENCIES",
    "CompositionalScorecard",
    "DevelopmentCase",
    "EvaluationMode",
    "ExecutedMechanicalEvaluation",
    "FinalizedCandidateResult",
    "FailureCode",
    "LifecycleStage",
    "Outcome",
    "StageResult",
    "MeasurementObservation",
    "REQUIRED_METAMORPHIC_RELATIONS",
    "ScoreStatus",
    "aggregate_evaluations",
    "build_manifest",
    "execute_mechanical_evaluation",
    "finalize_candidate_result",
    "generate_cases",
    "load_development_cases",
    "load_manifest",
    "mechanical_case",
    "score_finalized_result",
    "score_finalized_results",
]
