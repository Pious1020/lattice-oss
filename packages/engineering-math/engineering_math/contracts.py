"""Shared immutable result metadata for engineering calculations."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ValidationEvidence(StrEnum):
    SOURCE_PUBLISHED_VALUE = "SOURCE_PUBLISHED_VALUE"
    WORKED_FROM_PUBLISHED_FORMULA = "WORKED_FROM_PUBLISHED_FORMULA"


@dataclass(frozen=True, slots=True)
class FormulaReference:
    title: str
    url: str
    locator: str
    validation_evidence: ValidationEvidence

    def __post_init__(self) -> None:
        if not self.title or not self.url.startswith("https://") or not self.locator:
            raise ValueError("formula references require title, HTTPS URL, and locator")
        if not isinstance(self.validation_evidence, ValidationEvidence):
            raise TypeError("formula references require a ValidationEvidence label")


WEAK_VALIDATION_ASSUMPTION = (
    "Validation evidence is WORKED_FROM_PUBLISHED_FORMULA: the formula is published, "
    "but no independent published numeric answer was located for this case."
)


def require_type(value: object, expected: type, label: str) -> None:
    if not isinstance(value, expected):
        raise TypeError(f"{label} must be {expected.__name__}, not a unit-implied bare value")


def require_positive(value: float, label: str) -> float:
    if value <= 0.0:
        raise ValueError(f"{label} must be greater than zero")
    return value


__all__ = [
    "FormulaReference",
    "ValidationEvidence",
    "WEAK_VALIDATION_ASSUMPTION",
    "require_positive",
    "require_type",
]
