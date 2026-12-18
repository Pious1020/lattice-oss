"""One-dimensional worst-case and statistical RSS tolerance stacks."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Sequence

from .contracts import FormulaReference, ValidationEvidence, require_type
from .units import Length, SignedLength

_WORST_CASE = FormulaReference(
    title="Worst Case Tolerance Analysis",
    url="https://accendoreliability.com/worst-case-tolerance-analysis/",
    locator="worked example: five 25 mm plates with +/-0.1 mm tolerance",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)
_RSS = FormulaReference(
    title="Root Sum Squared Tolerance Analysis Method",
    url="https://accendoreliability.com/root-sum-squared-tolerance-analysis-method/",
    locator="worked example: five 25 mm plates, each sigma=0.33 mm",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)


@dataclass(frozen=True, slots=True)
class WorstCaseTerm:
    nominal: Length
    bilateral_tolerance: Length
    direction: Literal[1, -1] = 1


@dataclass(frozen=True, slots=True)
class StatisticalTerm:
    nominal: Length
    standard_deviation: Length
    direction: Literal[1, -1] = 1


@dataclass(frozen=True, slots=True)
class WorstCaseStackResult:
    nominal: SignedLength
    bilateral_tolerance: Length
    minimum: SignedLength
    maximum: SignedLength
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]


@dataclass(frozen=True, slots=True)
class RssStackResult:
    nominal: SignedLength
    standard_deviation: Length
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]


def _direction(value: object) -> int:
    if isinstance(value, bool) or value not in {1, -1}:
        raise ValueError("stack term direction must be exactly 1 or -1")
    return int(value)


def _nonnegative(value: float, label: str) -> float:
    if value < 0.0:
        raise ValueError(f"{label} must not be negative")
    return value


def worst_case_stack(terms: Sequence[WorstCaseTerm]) -> WorstCaseStackResult:
    if isinstance(terms, (str, bytes)) or not isinstance(terms, Sequence) or not terms:
        raise ValueError("worst-case stack requires at least one term")
    nominal = 0.0
    variation = 0.0
    for index, term in enumerate(terms):
        require_type(term, WorstCaseTerm, f"terms[{index}]")
        require_type(term.nominal, Length, f"terms[{index}].nominal")
        require_type(
            term.bilateral_tolerance,
            Length,
            f"terms[{index}].bilateral_tolerance",
        )
        direction = _direction(term.direction)
        nominal += direction * _nonnegative(term.nominal.metres, "nominal dimension")
        variation += _nonnegative(
            term.bilateral_tolerance.metres,
            "bilateral tolerance",
        )
    return WorstCaseStackResult(
        nominal=SignedLength.from_metres(nominal),
        bilateral_tolerance=Length.from_metres(variation),
        minimum=SignedLength.from_metres(nominal - variation),
        maximum=SignedLength.from_metres(nominal + variation),
        assumptions=(
            "A one-dimensional linear stack with independent direction signs.",
            "Every contributor may simultaneously reach its adverse tolerance limit.",
            "Each supplied tolerance is bilateral and symmetric about nominal.",
            "No geometric-form, thermal, load-induced, or assembly-process variation is included.",
            "No safety factor is applied.",
        ),
        references=(_WORST_CASE,),
    )


def rss_stack(terms: Sequence[StatisticalTerm]) -> RssStackResult:
    if isinstance(terms, (str, bytes)) or not isinstance(terms, Sequence) or not terms:
        raise ValueError("RSS stack requires at least one term")
    nominal = 0.0
    variance = 0.0
    for index, term in enumerate(terms):
        require_type(term, StatisticalTerm, f"terms[{index}]")
        require_type(term.nominal, Length, f"terms[{index}].nominal")
        require_type(
            term.standard_deviation,
            Length,
            f"terms[{index}].standard_deviation",
        )
        direction = _direction(term.direction)
        nominal += direction * _nonnegative(term.nominal.metres, "nominal dimension")
        sigma = _nonnegative(
            term.standard_deviation.metres,
            "standard deviation",
        )
        variance += sigma**2
    return RssStackResult(
        nominal=SignedLength.from_metres(nominal),
        standard_deviation=Length.from_metres(math.sqrt(variance)),
        assumptions=(
            "A one-dimensional linear stack with independent direction signs.",
            "Contributors are statistically independent, centered, and normally distributed.",
            "Every supplied variation is one standard deviation, not a drawing limit.",
            "No covariance, mean shift, geometric-form, thermal, or load-induced variation is included.",
            "No safety factor or sigma multiplier is applied.",
        ),
        references=(_RSS,),
    )


__all__ = [
    "RssStackResult",
    "StatisticalTerm",
    "WorstCaseStackResult",
    "WorstCaseTerm",
    "rss_stack",
    "worst_case_stack",
]
