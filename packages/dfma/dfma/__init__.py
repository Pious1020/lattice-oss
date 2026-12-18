"""Structured, deterministic DFM/DFA evaluation.

The package deliberately uses plain dataclasses and dictionaries so it can be
called from CAD pipelines without a model-runtime dependency.
"""

from .evaluator import DFMAEvaluator, evaluate, evaluate_dfma
from .models import (
    DesignInput,
    Finding,
    FindingClassification,
    MaterialInput,
    OperationInput,
    PartInput,
    ProcessInput,
    ToleranceInput,
    ToleranceStackInput,
    EvaluationResult,
    Status,
)
from .sources import SOURCE_METADATA, SOURCE_REFERENCES, source_metadata

__all__ = [
    "DFMAEvaluator", "evaluate", "evaluate_dfma", "DesignInput", "Finding",
    "FindingClassification", "MaterialInput", "OperationInput", "PartInput",
    "ProcessInput", "ToleranceInput", "ToleranceStackInput", "EvaluationResult",
    "Status", "SOURCE_REFERENCES", "SOURCE_METADATA", "source_metadata",
]
