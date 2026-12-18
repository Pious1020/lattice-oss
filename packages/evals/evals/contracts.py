"""Shared value types for deterministic mechanical evaluation contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class EvaluationMode(StrEnum):
    """Populations that must never share a KPI denominator."""

    BASELINE = "baseline"
    MUTATION = "mutation"
    BREAK = "break"


class Outcome(StrEnum):
    """Terminal outcome for an applicable check or evaluation."""

    PASS = "pass"
    FAIL = "fail"
    NOT_EVALUATED = "not_evaluated"
    ERROR = "error"


class LifecycleStage(StrEnum):
    """Independent lifecycle claims; later stages do not imply earlier ones."""

    EXECUTABLE = "executable"
    MEASURED = "measured"
    MECHANICAL = "mechanical"
    ASSEMBLY = "assembly"
    PACKAGED = "packaged"
    PHYSICAL = "physical"
    RELEASED = "released"


LIFECYCLE_STAGE_ORDER = tuple(LifecycleStage)


@dataclass(frozen=True)
class StageSemantics:
    stage: LifecycleStage
    pass_definition: str
    not_evaluated_definition: str


LIFECYCLE_SEMANTICS: tuple[StageSemantics, ...] = (
    StageSemantics(
        LifecycleStage.EXECUTABLE,
        "contained deterministic execution completed and output artifact identity was registered",
        "execution was not attempted",
    ),
    StageSemantics(
        LifecycleStage.MEASURED,
        "every required applicable measurement completed with method, units, coverage, topology, and artifact binding",
        "one or more required applicable measurements were not performed",
    ),
    StageSemantics(
        LifecycleStage.MECHANICAL,
        "every applicable part-level measured condition satisfied its tolerance",
        "part-level conformance could not be decided from complete measurements",
    ),
    StageSemantics(
        LifecycleStage.ASSEMBLY,
        "the intended body subset and complete pair policy were evaluated and passed",
        "assembly evidence was absent or incomplete",
    ),
    StageSemantics(
        LifecycleStage.PACKAGED,
        "canonical package verification and a final package-SHA receipt passed",
        "no verified package receipt was available",
    ),
    StageSemantics(
        LifecycleStage.PHYSICAL,
        "validated imported inspection evidence satisfied the declared physical conditions",
        "physical inspection evidence was absent",
    ),
    StageSemantics(
        LifecycleStage.RELEASED,
        "an explicit release decision referenced the exact package receipt and evidence generation",
        "no explicit release decision was recorded",
    ),
)
