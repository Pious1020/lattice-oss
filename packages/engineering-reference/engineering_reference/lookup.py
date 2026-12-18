"""Exact, provenance-preserving retrieval over the packaged candidate corpus."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

_CORPUS_SCHEMA = "engineering-reference-corpus/v1"
_CANDIDATE_ONLY_POLICY = "candidate_only_no_auto_promotion"
_METRIC_DESIGNATION = re.compile(
    r"\AM(?P<nominal>(?:0|[1-9]\d*)(?:\.\d+)?)"
    r"(?:x(?P<pitch>(?:0|[1-9]\d*)(?:\.\d+)?))?\Z"
)
_UNIFIED_DESIGNATION = re.compile(
    r"\A(?P<nominal>(?:(?:0|[1-9]\d*)(?:\.\d+)?|[1-9]\d*/[1-9]\d*))"
    r"-(?P<tpi>(?:0|[1-9]\d*)(?:\.\d+)?)"
    r"(?: (?P<series>UNC|UNF))?\Z"
)


class EngineeringReferenceLookupError(Exception):
    """Base class for explicit corpus retrieval failures."""


class MalformedThreadDesignationError(
    EngineeringReferenceLookupError,
    ValueError,
):
    """The supplied designation is not accepted thread-designation syntax."""


class ThreadDesignationNotInCorpusError(
    EngineeringReferenceLookupError,
    LookupError,
):
    """A valid designation has no exact entry in the packaged corpus."""


class AmbiguousThreadDesignationError(
    EngineeringReferenceLookupError,
    LookupError,
):
    """An abbreviated designation maps to multiple exact corpus entries."""


class ReferenceDataNotInCorpusError(
    EngineeringReferenceLookupError,
    LookupError,
):
    """The designation exists, but the requested category or fit does not."""


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _required_text(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"corpus fact {key} must be non-empty text")
    return value


@dataclass(frozen=True, slots=True)
class RetrievedFact:
    """One immutable corpus fact with its candidate status and full provenance."""

    fact_id: str
    fact_key: str
    category: str
    designation: str
    standard_system: Literal["unified_inch", "iso_metric"]
    quantity: str
    value: float
    units: str
    applicability: str
    status: Literal["candidate"]
    citation: Mapping[str, Any]
    independent_check: Mapping[str, Any]

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> RetrievedFact:
        standard_system = payload.get("standard_system")
        if standard_system not in {"unified_inch", "iso_metric"}:
            raise ValueError("corpus fact has an unsupported standard_system")
        status = payload.get("status")
        if status != "candidate":
            raise ValueError("candidate-only corpus contains a non-candidate fact")
        value = payload.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("corpus fact value must be numeric")
        citation = payload.get("citation")
        independent_check = payload.get("independent_check")
        if not isinstance(citation, Mapping) or not isinstance(
            independent_check,
            Mapping,
        ):
            raise ValueError("corpus fact omits provenance or independent check")
        return cls(
            fact_id=_required_text(payload, "fact_id"),
            fact_key=_required_text(payload, "fact_key"),
            category=_required_text(payload, "category"),
            designation=_required_text(payload, "designation"),
            standard_system=standard_system,
            quantity=_required_text(payload, "quantity"),
            value=float(value),
            units=_required_text(payload, "units"),
            applicability=_required_text(payload, "applicability"),
            status=status,
            citation=_freeze(citation),
            independent_check=_freeze(independent_check),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "fact_key": self.fact_key,
            "category": self.category,
            "designation": self.designation,
            "standard_system": self.standard_system,
            "quantity": self.quantity,
            "value": self.value,
            "units": self.units,
            "applicability": self.applicability,
            "status": self.status,
            "citation": _thaw(self.citation),
            "independent_check": _thaw(self.independent_check),
        }


@dataclass(frozen=True, slots=True)
class CorpusCoverage:
    """Exact category coverage measured from the loaded CORPUS.json."""

    corpus_sha256: str
    fact_count: int
    category_counts: Mapping[str, int]
    thread_geometry_designations: tuple[str, ...]
    thread_limit_designations: tuple[str, ...]
    clearance_hole_designations: tuple[str, ...]
    tapped_hole_designations: tuple[str, ...]
    statuses: tuple[str, ...]
    status_policy: str

    @property
    def thread_designations(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                set(self.thread_geometry_designations)
                | set(self.thread_limit_designations)
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "corpus_sha256": self.corpus_sha256,
            "fact_count": self.fact_count,
            "category_counts": dict(self.category_counts),
            "thread_designations": list(self.thread_designations),
            "thread_geometry_designations": list(
                self.thread_geometry_designations
            ),
            "thread_limit_designations": list(self.thread_limit_designations),
            "clearance_hole_designations": list(
                self.clearance_hole_designations
            ),
            "tapped_hole_designations": list(self.tapped_hole_designations),
            "statuses": list(self.statuses),
            "status_policy": self.status_policy,
        }


@dataclass(frozen=True, slots=True)
class ThreadReference:
    """All exact thread facts available for one canonical designation."""

    requested_designation: str
    designation: str
    standard_system: Literal["unified_inch", "iso_metric"]
    basic_geometry: tuple[RetrievedFact, ...]
    limits: tuple[RetrievedFact, ...]
    status_policy: str

    @property
    def geometry_by_quantity(self) -> Mapping[str, RetrievedFact]:
        return MappingProxyType({fact.quantity: fact for fact in self.basic_geometry})

    @property
    def available_fit_classes(self) -> tuple[str, ...]:
        classes = {
            suffix
            for fact in self.limits
            for suffix in ("2A", "2B", "6g", "6H")
            if fact.quantity.endswith(f"_{suffix}")
        }
        return tuple(sorted(classes))

    @property
    def candidate_only(self) -> bool:
        return self.status_policy == _CANDIDATE_ONLY_POLICY and all(
            fact.status == "candidate" for fact in (*self.basic_geometry, *self.limits)
        )

    def limits_for(self, fit_class: str) -> tuple[RetrievedFact, ...]:
        if not isinstance(fit_class, str) or not fit_class.strip():
            raise ValueError("fit_class must be non-empty text")
        normalized = fit_class.strip()
        matched = tuple(
            fact for fact in self.limits if fact.quantity.endswith(f"_{normalized}")
        )
        if not matched:
            raise ReferenceDataNotInCorpusError(
                f"thread limits for {self.designation!r} fit class "
                f"{normalized!r} are not in corpus; available fit classes: "
                f"{', '.join(self.available_fit_classes) or 'none'}"
            )
        return matched


@dataclass(frozen=True, slots=True)
class HoleDiameterReference:
    """One exact clearance or tapped-hole candidate diameter."""

    requested_designation: str
    designation: str
    hole_kind: Literal["clearance", "tapped"]
    fit_class: str
    diameter: float
    units: str
    fact: RetrievedFact
    status_policy: str

    @property
    def candidate_only(self) -> bool:
        return (
            self.status_policy == _CANDIDATE_ONLY_POLICY
            and self.fact.status == "candidate"
        )


def _positive_decimal(value: str, *, label: str) -> Decimal:
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise MalformedThreadDesignationError(
            f"thread designation has an invalid {label}"
        ) from exc
    if not parsed.is_finite() or parsed <= 0:
        raise MalformedThreadDesignationError(
            f"thread designation {label} must be positive"
        )
    return parsed


def _positive_fraction(value: str, *, label: str) -> Fraction:
    try:
        parsed = Fraction(value)
    except (ValueError, ZeroDivisionError) as exc:
        raise MalformedThreadDesignationError(
            f"thread designation has an invalid {label}"
        ) from exc
    if parsed <= 0:
        raise MalformedThreadDesignationError(
            f"thread designation {label} must be positive"
        )
    return parsed


class EngineeringReferenceCorpus:
    """Indexed retrieval over one immutable corpus payload."""

    def __init__(self, *, payload: Mapping[str, Any], corpus_sha256: str) -> None:
        if payload.get("schema_version") != _CORPUS_SCHEMA:
            raise ValueError("engineering reference corpus schema is unsupported")
        if payload.get("status_policy") != _CANDIDATE_ONLY_POLICY:
            raise ValueError("engineering reference corpus status policy is unsupported")
        conflicts = payload.get("conflicts")
        if not isinstance(conflicts, list) or conflicts:
            raise ValueError("engineering reference corpus has unresolved conflicts")
        raw_facts = payload.get("facts")
        if not isinstance(raw_facts, list) or not raw_facts:
            raise ValueError("engineering reference corpus contains no facts")
        facts = tuple(
            RetrievedFact.from_payload(item)
            for item in raw_facts
            if isinstance(item, Mapping)
        )
        if len(facts) != len(raw_facts):
            raise ValueError("engineering reference corpus contains an invalid fact")
        fact_keys = [fact.fact_key for fact in facts]
        if len(set(fact_keys)) != len(fact_keys):
            raise ValueError("engineering reference corpus contains duplicate fact keys")

        by_designation: dict[str, list[RetrievedFact]] = defaultdict(list)
        for fact in facts:
            by_designation[fact.designation].append(fact)
        self._facts = facts
        self._by_designation = {
            designation: tuple(items)
            for designation, items in by_designation.items()
        }
        self._status_policy = _CANDIDATE_ONLY_POLICY
        categories = Counter(fact.category for fact in facts)

        def designations_for(category: str) -> tuple[str, ...]:
            return tuple(
                sorted(
                    {
                        fact.designation
                        for fact in facts
                        if fact.category == category
                    }
                )
            )

        self._coverage = CorpusCoverage(
            corpus_sha256=corpus_sha256,
            fact_count=len(facts),
            category_counts=MappingProxyType(dict(sorted(categories.items()))),
            thread_geometry_designations=designations_for(
                "thread_geometry_basic"
            ),
            thread_limit_designations=designations_for("thread_limits"),
            clearance_hole_designations=designations_for("clearance_hole"),
            tapped_hole_designations=designations_for("tapped_hole"),
            statuses=tuple(sorted({fact.status for fact in facts})),
            status_policy=self._status_policy,
        )

    @classmethod
    def load(cls, path: Path | None = None) -> EngineeringReferenceCorpus:
        corpus_bytes = (
            path.read_bytes()
            if path is not None
            else files("engineering_reference").joinpath("data/CORPUS.json").read_bytes()
        )
        try:
            payload = json.loads(corpus_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("engineering reference corpus is not valid JSON") from exc
        if not isinstance(payload, Mapping):
            raise ValueError("engineering reference corpus root must be an object")
        return cls(
            payload=payload,
            corpus_sha256=hashlib.sha256(corpus_bytes).hexdigest(),
        )

    def coverage(self) -> CorpusCoverage:
        return self._coverage

    def resolve_thread_designation(self, designation: str) -> str:
        system, nominal, pitch_or_tpi, series = self._parse_designation(designation)
        matches: list[str] = []
        for candidate in self._coverage.thread_designations:
            parsed = self._parse_canonical_designation(candidate)
            if parsed[0] != system or parsed[1] != nominal:
                continue
            if pitch_or_tpi is not None and parsed[2] != pitch_or_tpi:
                continue
            if series is not None and parsed[3] != series:
                continue
            matches.append(candidate)
        if not matches:
            raise ThreadDesignationNotInCorpusError(
                f"thread designation {designation!r} is not in corpus"
            )
        if len(matches) > 1:
            raise AmbiguousThreadDesignationError(
                f"thread designation {designation!r} is ambiguous in corpus; "
                f"exact matches: {', '.join(sorted(matches))}"
            )
        return matches[0]

    def lookup_thread(self, designation: str) -> ThreadReference:
        canonical = self.resolve_thread_designation(designation)
        facts = self._by_designation[canonical]
        geometry = tuple(
            fact for fact in facts if fact.category == "thread_geometry_basic"
        )
        limits = tuple(fact for fact in facts if fact.category == "thread_limits")
        return ThreadReference(
            requested_designation=designation,
            designation=canonical,
            standard_system=facts[0].standard_system,
            basic_geometry=geometry,
            limits=limits,
            status_policy=self._status_policy,
        )

    def lookup_clearance_hole(
        self,
        designation: str,
        *,
        fit_class: str,
    ) -> HoleDiameterReference:
        return self._lookup_hole(
            designation,
            category="clearance_hole",
            hole_kind="clearance",
            fit_class=fit_class,
            supported_fit="medium",
        )

    def lookup_tapped_hole(
        self,
        designation: str,
        *,
        fit_class: str,
    ) -> HoleDiameterReference:
        return self._lookup_hole(
            designation,
            category="tapped_hole",
            hole_kind="tapped",
            fit_class=fit_class,
            supported_fit="nominal",
        )

    def _lookup_hole(
        self,
        designation: str,
        *,
        category: str,
        hole_kind: Literal["clearance", "tapped"],
        fit_class: str,
        supported_fit: str,
    ) -> HoleDiameterReference:
        if not isinstance(fit_class, str) or not fit_class.strip():
            raise ValueError("fit_class must be non-empty text")
        normalized_fit = fit_class.strip().casefold()
        canonical = self.resolve_thread_designation(designation)
        if normalized_fit != supported_fit:
            raise ReferenceDataNotInCorpusError(
                f"{hole_kind}-hole fit class {fit_class!r} is not in corpus; "
                f"available fit class: {supported_fit}"
            )
        matches = tuple(
            fact
            for fact in self._by_designation[canonical]
            if fact.category == category
        )
        if not matches:
            raise ReferenceDataNotInCorpusError(
                f"{hole_kind}-hole diameter for {canonical!r} fit class "
                f"{supported_fit!r} is not in corpus"
            )
        if len(matches) != 1:
            raise ValueError(
                f"engineering reference corpus has duplicate {hole_kind}-hole facts"
            )
        fact = matches[0]
        return HoleDiameterReference(
            requested_designation=designation,
            designation=canonical,
            hole_kind=hole_kind,
            fit_class=supported_fit,
            diameter=fact.value,
            units=fact.units,
            fact=fact,
            status_policy=self._status_policy,
        )

    @staticmethod
    def _parse_designation(
        designation: str,
    ) -> tuple[str, Decimal | Fraction, Decimal | Fraction | None, str | None]:
        if not isinstance(designation, str) or not designation:
            raise MalformedThreadDesignationError(
                "thread designation must be non-empty text"
            )
        if designation != designation.strip():
            raise MalformedThreadDesignationError(
                "thread designation must not contain surrounding whitespace"
            )
        metric = _METRIC_DESIGNATION.fullmatch(designation)
        if metric is not None:
            nominal = _positive_decimal(metric.group("nominal"), label="nominal")
            pitch_text = metric.group("pitch")
            pitch = (
                _positive_decimal(pitch_text, label="pitch")
                if pitch_text is not None
                else None
            )
            return "iso_metric", nominal, pitch, None
        unified = _UNIFIED_DESIGNATION.fullmatch(designation)
        if unified is not None:
            return (
                "unified_inch",
                _positive_fraction(unified.group("nominal"), label="nominal"),
                _positive_fraction(unified.group("tpi"), label="threads per inch"),
                unified.group("series"),
            )
        raise MalformedThreadDesignationError(
            f"thread designation {designation!r} is malformed; expected M4, "
            "M4x0.7, 1/4-20, or a canonical corpus designation"
        )

    @staticmethod
    def _parse_canonical_designation(
        designation: str,
    ) -> tuple[str, Decimal | Fraction, Decimal | Fraction, str | None]:
        parsed = EngineeringReferenceCorpus._parse_designation(designation)
        if parsed[2] is None:
            raise ValueError("corpus contains a metric designation without pitch")
        return parsed[0], parsed[1], parsed[2], parsed[3]


@lru_cache(maxsize=1)
def default_corpus() -> EngineeringReferenceCorpus:
    return EngineeringReferenceCorpus.load()


def corpus_coverage() -> CorpusCoverage:
    return default_corpus().coverage()


def resolve_thread_designation(designation: str) -> str:
    return default_corpus().resolve_thread_designation(designation)


def lookup_thread(designation: str) -> ThreadReference:
    return default_corpus().lookup_thread(designation)


def lookup_clearance_hole(
    designation: str,
    *,
    fit_class: str,
) -> HoleDiameterReference:
    return default_corpus().lookup_clearance_hole(
        designation,
        fit_class=fit_class,
    )


def lookup_tapped_hole(
    designation: str,
    *,
    fit_class: str,
) -> HoleDiameterReference:
    return default_corpus().lookup_tapped_hole(
        designation,
        fit_class=fit_class,
    )


__all__ = [
    "AmbiguousThreadDesignationError",
    "CorpusCoverage",
    "EngineeringReferenceCorpus",
    "EngineeringReferenceLookupError",
    "HoleDiameterReference",
    "MalformedThreadDesignationError",
    "ReferenceDataNotInCorpusError",
    "RetrievedFact",
    "ThreadDesignationNotInCorpusError",
    "ThreadReference",
    "corpus_coverage",
    "default_corpus",
    "lookup_clearance_hole",
    "lookup_tapped_hole",
    "lookup_thread",
    "resolve_thread_designation",
]
