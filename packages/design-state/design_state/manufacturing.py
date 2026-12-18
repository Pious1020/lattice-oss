"""Canonical manufacturing vocabulary, baselines, and declared evidence contracts."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, Mapping

ManufacturingProcess = Literal[
    "FDM",
    "SLA",
    "CNC",
    "sheet",
    "injection_molded",
    "none",
    "unknown",
]
VerificationVerdict = Literal[
    "verified_correct",
    "verified_wrong",
    "not_verifiable",
    "not_attempted",
]

DECLARED_MATERIAL_PROCESS_SCOPE = "declared_material_process"
PROCESS_MANUFACTURABILITY_SCOPE = "process_manufacturability"
DECLARED_FROM_BRIEF_METHOD = "declared_from_brief"

PROCESS_MIN_WALL_MM = MappingProxyType(
    {
        "FDM": 1.6,
        "SLA": 1.0,
        "CNC": 1.0,
        "sheet": 0.5,
        "none": 0.0,
    }
)

_EVIDENCE_SCOPES = frozenset({DECLARED_MATERIAL_PROCESS_SCOPE, PROCESS_MANUFACTURABILITY_SCOPE})
_VERDICT_PRECEDENCE: tuple[VerificationVerdict, ...] = (
    "verified_wrong",
    "not_attempted",
    "not_verifiable",
    "verified_correct",
)


@dataclass(frozen=True, slots=True)
class DeclarationProvenance:
    """Who made a declaration and the exact brief text that contains it."""

    declared_by: str
    source_text: str
    matched_text: tuple[str, ...]
    source_kind: Literal["brief"] = "brief"
    source_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        if not self.declared_by.strip():
            raise ValueError("declaration provenance requires a declarer")
        if not self.source_text.strip() or "\x00" in self.source_text:
            raise ValueError("declaration provenance requires valid source brief text")
        if not self.matched_text or any(not item.strip() for item in self.matched_text):
            raise ValueError("declaration provenance requires exact matched brief text")
        digest = hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()
        object.__setattr__(self, "source_sha256", digest)


@dataclass(frozen=True, slots=True)
class ManufacturingDeclaration:
    """Material and process values stated by a person, never inferred from geometry."""

    material_family: str | None = None
    alloy: str | None = None
    temper: str | None = None
    source_form: str | None = None
    process: ManufacturingProcess = "unknown"

    def __post_init__(self) -> None:
        values = (self.material_family, self.alloy, self.temper, self.source_form)
        if self.process == "unknown" and not any(values):
            raise ValueError("manufacturing declaration must contain a declared value")
        if any(value is not None and not value.strip() for value in values):
            raise ValueError("manufacturing declaration values must not be blank")


@dataclass(frozen=True, slots=True)
class ManufacturingEvidenceAssertion:
    """One four-way verdict whose evidence method and scope cannot be hidden."""

    assertion_id: str
    status: VerificationVerdict
    evidence_scope: str
    method_class: str
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.assertion_id or not self.evidence_scope or not self.method_class:
            raise ValueError("manufacturing evidence assertion identity must not be empty")
        if self.status not in _VERDICT_PRECEDENCE:
            raise ValueError(f"unsupported manufacturing evidence verdict {self.status!r}")
        if self.evidence_scope not in _EVIDENCE_SCOPES:
            raise ValueError(f"unsupported manufacturing evidence scope {self.evidence_scope!r}")
        if not self.message:
            raise ValueError("manufacturing evidence assertion requires a message")
        if (
            self.evidence_scope == DECLARED_MATERIAL_PROCESS_SCOPE
            and "measur" in self.method_class.casefold()
        ):
            raise ValueError("declared manufacturing evidence cannot use a measured method")
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))


@dataclass(frozen=True, slots=True)
class ManufacturingEvidenceReport:
    """Scope-separated declaration and process-check evidence."""

    declaration: ManufacturingDeclaration | None
    provenance: DeclarationProvenance | None
    assertions: tuple[ManufacturingEvidenceAssertion, ...]

    def __post_init__(self) -> None:
        if not self.assertions:
            raise ValueError("manufacturing evidence report requires assertions")
        ids = [item.assertion_id for item in self.assertions]
        if len(ids) != len(set(ids)):
            raise ValueError("manufacturing evidence assertion IDs must be unique")
        declared = any(
            item.evidence_scope == DECLARED_MATERIAL_PROCESS_SCOPE
            and item.status == "verified_correct"
            for item in self.assertions
        )
        if declared and (self.declaration is None or self.provenance is None):
            raise ValueError("verified declaration evidence requires declaration provenance")

    @property
    def status_by_scope(self) -> Mapping[str, VerificationVerdict]:
        grouped: dict[str, list[VerificationVerdict]] = {}
        for item in self.assertions:
            grouped.setdefault(item.evidence_scope, []).append(item.status)
        return MappingProxyType(
            {
                scope: next(status for status in _VERDICT_PRECEDENCE if status in statuses)
                for scope, statuses in sorted(grouped.items())
            }
        )

    @property
    def counts_by_scope(self) -> Mapping[str, Mapping[str, int]]:
        grouped: dict[str, dict[str, int]] = {}
        for item in self.assertions:
            counts = grouped.setdefault(
                item.evidence_scope,
                {status: 0 for status in _VERDICT_PRECEDENCE},
            )
            counts[item.status] += 1
        return MappingProxyType(
            {scope: MappingProxyType(dict(counts)) for scope, counts in sorted(grouped.items())}
        )

    def to_dict(self) -> dict[str, Any]:
        declaration = None
        if self.declaration is not None:
            declaration = {
                "alloy": self.declaration.alloy,
                "material_family": self.declaration.material_family,
                "process": self.declaration.process,
                "source_form": self.declaration.source_form,
                "temper": self.declaration.temper,
            }
        provenance = None
        if self.provenance is not None:
            provenance = {
                "declared_by": self.provenance.declared_by,
                "matched_text": list(self.provenance.matched_text),
                "source_kind": self.provenance.source_kind,
                "source_sha256": self.provenance.source_sha256,
                "source_text": self.provenance.source_text,
            }
        return {
            "assertions": [
                {
                    "assertion_id": item.assertion_id,
                    "details": dict(item.details),
                    "evidence_scope": item.evidence_scope,
                    "message": item.message,
                    "method_class": item.method_class,
                    "status": item.status,
                }
                for item in self.assertions
            ],
            "counts_by_scope": {
                scope: dict(counts) for scope, counts in self.counts_by_scope.items()
            },
            "declaration": declaration,
            "provenance": provenance,
            "status_by_scope": dict(self.status_by_scope),
        }


__all__ = [
    "DECLARED_FROM_BRIEF_METHOD",
    "DECLARED_MATERIAL_PROCESS_SCOPE",
    "DeclarationProvenance",
    "ManufacturingDeclaration",
    "ManufacturingEvidenceAssertion",
    "ManufacturingEvidenceReport",
    "ManufacturingProcess",
    "PROCESS_MANUFACTURABILITY_SCOPE",
    "PROCESS_MIN_WALL_MM",
    "VerificationVerdict",
]
