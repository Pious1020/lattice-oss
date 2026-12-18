"""Assembly-level verdict ledger with the product-wide evidence vocabulary."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from .provenance import EvidenceScope


class VerdictStatus(StrEnum):
    VERIFIED_CORRECT = "verified_correct"
    VERIFIED_WRONG = "verified_wrong"
    NOT_ATTEMPTED = "not_attempted"
    NOT_VERIFIABLE = "not_verifiable"


_PRECEDENCE = (
    VerdictStatus.VERIFIED_WRONG,
    VerdictStatus.NOT_ATTEMPTED,
    VerdictStatus.NOT_VERIFIABLE,
    VerdictStatus.VERIFIED_CORRECT,
)


@dataclass(frozen=True, slots=True)
class AssemblyVerdict:
    """One witnessed assembly claim.

    Fill is evidence presence, not outcome. A correct or wrong claim therefore
    must be witnessed, while an unattempted or unverifiable claim must remain
    hollow. This prevents the invalid hollow-green state by construction.
    """

    check_id: str
    category: str
    status: VerdictStatus | str
    reason: str
    pair: tuple[str, str] | None = None
    location_mm: tuple[float, float, float] | None = None
    observed: Mapping[str, Any] = field(default_factory=dict)
    method_class: str = "measured_from_solid"
    evidence_scope: EvidenceScope | str = EvidenceScope.UNCLASSIFIED
    witnessed: bool | None = None

    def __post_init__(self) -> None:
        status = VerdictStatus(self.status)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "evidence_scope", EvidenceScope(self.evidence_scope))
        expected_fill = status in {
            VerdictStatus.VERIFIED_CORRECT,
            VerdictStatus.VERIFIED_WRONG,
        }
        if self.witnessed is None:
            object.__setattr__(self, "witnessed", expected_fill)
        elif self.witnessed is not expected_fill:
            raise ValueError(f"{self.check_id}: {status.value} requires witnessed={expected_fill}")
        if not self.check_id or not self.category or not self.reason:
            raise ValueError("assembly verdict id, category, and reason must not be empty")
        if self.pair is not None and (len(self.pair) != 2 or self.pair[0] == self.pair[1]):
            raise ValueError("assembly verdict pair must name two different components")

    @property
    def fill(self) -> str:
        return "solid" if self.witnessed else "hollow"

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "category": self.category,
            "status": VerdictStatus(self.status).value,
            "reason": self.reason,
            "pair": list(self.pair) if self.pair is not None else None,
            "location_mm": list(self.location_mm) if self.location_mm is not None else None,
            "observed": dict(self.observed),
            "method_class": self.method_class,
            "evidence_scope": self.evidence_scope.value,
            "witnessed": self.witnessed,
            "fill": self.fill,
        }


def aggregate_status(statuses: Iterable[VerdictStatus | str]) -> VerdictStatus:
    values = {VerdictStatus(value) for value in statuses}
    for status in _PRECEDENCE:
        if status in values:
            return status
    return VerdictStatus.NOT_ATTEMPTED


@dataclass(frozen=True, slots=True)
class AssemblyLedger:
    assembly_id: str
    verdicts: tuple[AssemblyVerdict, ...]

    def __post_init__(self) -> None:
        if not self.assembly_id:
            raise ValueError("assembly ledger id must not be empty")
        ids = [item.check_id for item in self.verdicts]
        if len(ids) != len(set(ids)):
            raise ValueError("assembly ledger check ids must be unique")

    @property
    def status(self) -> VerdictStatus:
        return aggregate_status(item.status for item in self.verdicts)

    @property
    def counts(self) -> Mapping[str, int]:
        counts = Counter(VerdictStatus(item.status).value for item in self.verdicts)
        return {status.value: counts[status.value] for status in VerdictStatus}

    @property
    def counts_by_scope(self) -> Mapping[str, Mapping[str, int]]:
        result: dict[str, Mapping[str, int]] = {}
        for scope in sorted(
            {item.evidence_scope for item in self.verdicts},
            key=lambda value: value.value,
        ):
            counts = Counter(
                item.status.value
                for item in self.verdicts
                if item.evidence_scope is scope
            )
            result[scope.value] = {
                status.value: counts[status.value] for status in VerdictStatus
            }
        return result

    @property
    def status_by_scope(self) -> Mapping[str, str]:
        return {
            scope: aggregate_status(
                item.status
                for item in self.verdicts
                if item.evidence_scope.value == scope
            ).value
            for scope in self.counts_by_scope
        }

    @property
    def witnessed_count(self) -> int:
        return sum(bool(item.witnessed) for item in self.verdicts)

    @property
    def witnessed_count_by_scope(self) -> Mapping[str, int]:
        return {
            scope: sum(
                bool(item.witnessed)
                for item in self.verdicts
                if item.evidence_scope.value == scope
            )
            for scope in self.counts_by_scope
        }

    def by_category(self, category: str) -> tuple[AssemblyVerdict, ...]:
        return tuple(item for item in self.verdicts if item.category == category)

    def to_dict(self) -> dict[str, Any]:
        return {
            "assembly_id": self.assembly_id,
            "status": VerdictStatus(self.status).value,
            "counts": dict(self.counts),
            "counts_by_scope": {
                scope: dict(counts) for scope, counts in self.counts_by_scope.items()
            },
            "status_by_scope": dict(self.status_by_scope),
            "witnessed_count": self.witnessed_count,
            "witnessed_count_by_scope": dict(self.witnessed_count_by_scope),
            "verdicts": [item.to_dict() for item in self.verdicts],
        }


__all__ = [
    "AssemblyLedger",
    "AssemblyVerdict",
    "VerdictStatus",
    "aggregate_status",
]
