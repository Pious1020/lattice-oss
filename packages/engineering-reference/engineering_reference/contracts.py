"""Immutable, bounded contracts for the open engineering reference corpus.

Every fact here carries two provenance fields that must never collapse into
one:

- ``governing_standard`` names the standard that defines the value as an
  engineering convention (e.g. "Unified inch screw threads, UNC/UNF basic
  form"). A standard's *value* is an uncopyrightable fact (Feist
  Publications v. Rural Tel. Serv. Co., 499 U.S. 340 (1991)); this field
  names it, it never vendors the standard's own expressive text.
- ``citation`` hash-binds the value to the openable, public-domain document
  we actually read it from, vendored locally with its own PROVENANCE.json
  record and page-addressable via :mod:`research_tools`.

Facts always enter as ``status="candidate"``. Nothing in this package
auto-promotes a fact, and a key with disagreeing candidate values becomes a
:class:`FactConflict` rather than a silently chosen value.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from recipe_library.hashing import canonical_json_bytes, sha256_bytes
from research_tools.document_contracts import DocumentCitation

FactStatus = Literal["candidate"]
ConflictStatus = Literal["conflict_requires_clarification"]

_MAX_TEXT = 2_000


def _bounded_text(value: str, *, field_name: str, maximum: int = _MAX_TEXT) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be non-empty text")
    if len(value.encode("utf-8")) > maximum:
        raise ValueError(f"{field_name} exceeds its byte bound")
    if "\x00" in value:
        raise ValueError(f"{field_name} contains a forbidden NUL")


@dataclass(frozen=True, slots=True)
class SourceCitation:
    """Binds a fact to the exact page/excerpt of a vendored, hash-verified PDF."""

    governing_standard: str
    source_designation: str
    publisher: str
    license_basis: str
    license_note: str
    upstream_url: str
    retrieved_utc: str
    vendored_file: str
    document_citation: DocumentCitation

    def __post_init__(self) -> None:
        _bounded_text(self.governing_standard, field_name="governing_standard", maximum=300)
        _bounded_text(self.source_designation, field_name="source_designation", maximum=300)
        _bounded_text(self.publisher, field_name="publisher", maximum=200)
        _bounded_text(self.license_basis, field_name="license_basis", maximum=120)
        _bounded_text(self.license_note, field_name="license_note", maximum=500)
        _bounded_text(self.upstream_url, field_name="upstream_url", maximum=2_048)
        _bounded_text(self.retrieved_utc, field_name="retrieved_utc", maximum=40)
        _bounded_text(self.vendored_file, field_name="vendored_file", maximum=255)
        if not isinstance(self.document_citation, DocumentCitation):
            raise TypeError("document_citation must be a research_tools DocumentCitation")

    def to_dict(self) -> dict[str, Any]:
        return {
            "governing_standard": self.governing_standard,
            "source_designation": self.source_designation,
            "publisher": self.publisher,
            "license_basis": self.license_basis,
            "license_note": self.license_note,
            "upstream_url": self.upstream_url,
            "retrieved_utc": self.retrieved_utc,
            "vendored_file": self.vendored_file,
            "document_citation": self.document_citation.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class IndependentCheck:
    """The self-consistency check that admitted this value out of OCR text.

    OCR text over a 1957 scanned government handbook is not ground truth by
    itself; a single misread digit is indistinguishable from a real value
    without an independent check. Every accepted fact records the check that
    was actually run and passed, so a caller (or reviewer) can see why the
    value was trusted instead of just trusting the extraction.
    """

    method: str
    expected: float
    observed: float
    relative_tolerance: float
    passed: Literal[True] = True

    def __post_init__(self) -> None:
        _bounded_text(self.method, field_name="independent-check method", maximum=200)
        for name in ("expected", "observed", "relative_tolerance"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"independent-check {name} must be numeric")
        if self.relative_tolerance < 0:
            raise ValueError("independent-check relative_tolerance must be non-negative")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ReferenceFact:
    """One candidate engineering value, always shipped with its applicability."""

    fact_key: str
    category: str
    designation: str
    standard_system: Literal["unified_inch", "iso_metric"]
    quantity: str
    value: float
    units: str
    applicability: str
    citation: SourceCitation
    independent_check: IndependentCheck
    status: FactStatus = "candidate"
    fact_id: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        _bounded_text(self.fact_key, field_name="fact_key", maximum=200)
        _bounded_text(self.category, field_name="category", maximum=100)
        _bounded_text(self.designation, field_name="designation", maximum=100)
        if self.standard_system not in {"unified_inch", "iso_metric"}:
            raise ValueError("standard_system must be unified_inch or iso_metric")
        _bounded_text(self.quantity, field_name="quantity", maximum=100)
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise ValueError("fact value must be numeric")
        _bounded_text(self.units, field_name="units", maximum=20)
        _bounded_text(self.applicability, field_name="applicability", maximum=1_000)
        if not isinstance(self.citation, SourceCitation):
            raise TypeError("citation must be a SourceCitation")
        if not isinstance(self.independent_check, IndependentCheck):
            raise TypeError("independent_check must be an IndependentCheck")
        if self.status != "candidate":
            raise ValueError("facts must enter this corpus as status='candidate'")
        expected_id = f"fact-{self._content_hash()}"
        if self.fact_id and self.fact_id != expected_id:
            raise ValueError("fact_id does not match the fact's own content hash")
        object.__setattr__(self, "fact_id", expected_id)

    def _content_hash(self) -> str:
        payload = {
            "fact_key": self.fact_key,
            "category": self.category,
            "designation": self.designation,
            "standard_system": self.standard_system,
            "quantity": self.quantity,
            "value": self.value,
            "units": self.units,
            "applicability": self.applicability,
            "status": self.status,
            "citation": self.citation.to_dict(),
            "independent_check": self.independent_check.to_dict(),
        }
        return sha256_bytes(canonical_json_bytes(payload))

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
            "citation": self.citation.to_dict(),
            "independent_check": self.independent_check.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class FactConflict:
    """Two or more candidate facts share a key but disagree on value."""

    fact_key: str
    fact_ids: tuple[str, ...]
    values: tuple[float, ...]
    rationale: str
    status: ConflictStatus = "conflict_requires_clarification"

    def __post_init__(self) -> None:
        _bounded_text(self.fact_key, field_name="fact_key", maximum=200)
        if len(self.fact_ids) < 2 or len(self.fact_ids) != len(self.values):
            raise ValueError("a conflict requires two or more disagreeing candidate facts")
        _bounded_text(self.rationale, field_name="rationale", maximum=500)

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_key": self.fact_key,
            "fact_ids": list(self.fact_ids),
            "values": list(self.values),
            "rationale": self.rationale,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True)
class QuarantineRecord:
    """A source, table, or row that will not extract cleanly, with a reason."""

    source_id: str
    scope: str
    reason_code: str
    reason: str
    vendored_file: str | None = None

    def __post_init__(self) -> None:
        _bounded_text(self.source_id, field_name="source_id", maximum=200)
        _bounded_text(self.scope, field_name="scope", maximum=300)
        _bounded_text(self.reason_code, field_name="reason_code", maximum=100)
        _bounded_text(self.reason, field_name="reason", maximum=1_000)
        if self.vendored_file is not None:
            _bounded_text(self.vendored_file, field_name="vendored_file", maximum=255)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


__all__ = [
    "ConflictStatus",
    "FactConflict",
    "FactStatus",
    "IndependentCheck",
    "QuarantineRecord",
    "ReferenceFact",
    "SourceCitation",
]
