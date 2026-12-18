"""Evidence-bound publication decisions for generated engineering workspaces.

Generation and publication are intentionally separate.  This module has no
model-facing escape hatch: a candidate is evaluated only from recorded checks,
immutable artifact hashes, and evidence produced by declared engineering tools.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping

_ID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _digest(value: str, label: str) -> str:
    normalized = value.removeprefix("sha256:").casefold()
    if not _SHA256.fullmatch(normalized):
        raise ValueError(f"{label} must be a full SHA-256 digest")
    return normalized


def _canonical_hash(value: object) -> str:
    payload = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class PublicationStatus(StrEnum):
    DRAFT = "draft"
    CONCEPTUAL = "conceptual"
    PRELIMINARY = "preliminary"
    ANALYSIS_PENDING = "analysis_pending"
    MANUFACTURING_REVIEW_REQUIRED = "manufacturing_review_required"
    VERIFIED_FOR_STATED_REQUIREMENTS = "verified_for_stated_requirements"
    RELEASED = "released"


class CheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_REQUIRED = "not_required"
    HUMAN_REVIEW = "human_review"
    UNSUPPORTED = "unsupported"
    NOT_EVALUATED = "not_evaluated"


class EvidenceResult(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    UNSUPPORTED = "unsupported"
    EXECUTION_ERROR = "execution_error"


class EvidenceProducerKind(StrEnum):
    ENGINEERING_TOOL = "engineering_tool"
    HUMAN = "human"
    LANGUAGE_MODEL = "language_model"


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    evidence_id: str
    evidence_type: str
    producer: str
    producer_kind: EvidenceProducerKind
    tool_id: str
    tool_version: str
    input_hashes: tuple[str, ...]
    output_hashes: tuple[str, ...]
    units: str | None
    method: str
    timestamp: str
    requirement_ids: tuple[str, ...]
    result: EvidenceResult
    revision_id: str
    configuration_ids: tuple[str, ...] = ()
    criterion_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    human_review_status: str = "not_required"

    def __post_init__(self) -> None:
        try:
            producer_kind = (
                self.producer_kind
                if isinstance(self.producer_kind, EvidenceProducerKind)
                else EvidenceProducerKind(self.producer_kind)
            )
            result = (
                self.result
                if isinstance(self.result, EvidenceResult)
                else EvidenceResult(self.result)
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("evidence producer kind or result is invalid") from exc
        object.__setattr__(self, "producer_kind", producer_kind)
        object.__setattr__(self, "result", result)
        if not _ID.fullmatch(self.evidence_id):
            raise ValueError("evidence_id must be a stable dash identifier")
        for label, values in (
            ("input hash", self.input_hashes),
            ("output hash", self.output_hashes),
        ):
            normalized = tuple(_digest(value, label) for value in values)
            object.__setattr__(
                self,
                "input_hashes" if label == "input hash" else "output_hashes",
                normalized,
            )
        if result is EvidenceResult.PASS and not self.output_hashes:
            raise ValueError("passing evidence requires a hash-bound output")
        if not self.producer.strip() or not self.tool_id.strip() or not self.method.strip():
            raise ValueError("evidence producer, tool, and method must be declared")
        if not self.requirement_ids:
            raise ValueError("evidence must be linked to at least one requirement")
        if any(not _ID.fullmatch(item) for item in self.requirement_ids):
            raise ValueError("evidence requirement IDs must be stable dash identifiers")
        if any(not _ID.fullmatch(item) for item in self.configuration_ids):
            raise ValueError("evidence configuration IDs must be stable dash identifiers")
        if any(not _ID.fullmatch(item) for item in self.criterion_ids):
            raise ValueError("evidence criterion IDs must be stable dash identifiers")
        if len(set(self.requirement_ids)) != len(self.requirement_ids):
            raise ValueError("evidence contains duplicate requirement IDs")
        if len(set(self.configuration_ids)) != len(self.configuration_ids):
            raise ValueError("evidence contains duplicate configuration IDs")
        if len(set(self.criterion_ids)) != len(self.criterion_ids):
            raise ValueError("evidence contains duplicate criterion IDs")
        if self.human_review_status not in {
            "not_required",
            "pending",
            "approved",
            "rejected",
        }:
            raise ValueError("human_review_status is invalid")

    @property
    def can_satisfy_requirement(self) -> bool:
        return (
            self.result is EvidenceResult.PASS
            and self.producer_kind is not EvidenceProducerKind.LANGUAGE_MODEL
            and bool(self.output_hashes)
        )

    def as_mapping(self) -> dict[str, Any]:
        return {
            "configuration_ids": list(self.configuration_ids),
            "criterion_ids": list(self.criterion_ids),
            "evidence_id": self.evidence_id,
            "evidence_type": self.evidence_type,
            "human_review_status": self.human_review_status,
            "input_hashes": list(self.input_hashes),
            "limitations": list(self.limitations),
            "method": self.method,
            "output_hashes": list(self.output_hashes),
            "producer": self.producer,
            "producer_kind": self.producer_kind.value,
            "requirement_ids": list(self.requirement_ids),
            "result": self.result.value,
            "revision_id": self.revision_id,
            "timestamp": self.timestamp,
            "tool_id": self.tool_id,
            "tool_version": self.tool_version,
            "units": self.units,
        }


@dataclass(frozen=True, slots=True)
class RequirementEvidenceRule:
    requirement_id: str
    accepted_evidence_types: tuple[str, ...]
    mandatory: bool = True
    required_configuration_ids: tuple[str, ...] = ()
    accepted_methods: tuple[str, ...] = ()
    required_input_hashes: tuple[str, ...] = ()
    required_criterion_ids: tuple[str, ...] = ()
    allow_human_review: bool = False

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.requirement_id):
            raise ValueError("requirement_id must be a stable dash identifier")
        if not self.accepted_evidence_types:
            raise ValueError("a requirement must declare accepted evidence types")
        if len(set(self.accepted_evidence_types)) != len(
            self.accepted_evidence_types
        ):
            raise ValueError("requirement contains duplicate evidence types")
        if any(not item.strip() for item in self.accepted_evidence_types):
            raise ValueError("requirement evidence types must be nonempty")
        if any(not _ID.fullmatch(item) for item in self.required_configuration_ids):
            raise ValueError(
                "required configuration IDs must be stable dash identifiers"
            )
        if any(not item.strip() for item in self.accepted_methods):
            raise ValueError("accepted verification methods must be nonempty")
        normalized_hashes = tuple(
            _digest(item, "required input hash")
            for item in self.required_input_hashes
        )
        object.__setattr__(self, "required_input_hashes", normalized_hashes)
        if any(not _ID.fullmatch(item) for item in self.required_criterion_ids):
            raise ValueError(
                "required criterion IDs must be stable dash identifiers"
            )
        if len(set(self.required_configuration_ids)) != len(
            self.required_configuration_ids
        ):
            raise ValueError("requirement contains duplicate configuration IDs")
        if len(set(self.accepted_methods)) != len(self.accepted_methods):
            raise ValueError("requirement contains duplicate verification methods")
        if len(set(self.required_input_hashes)) != len(
            self.required_input_hashes
        ):
            raise ValueError("requirement contains duplicate required input hashes")
        if len(set(self.required_criterion_ids)) != len(
            self.required_criterion_ids
        ):
            raise ValueError("requirement contains duplicate criterion IDs")
        if not isinstance(self.mandatory, bool) or not isinstance(
            self.allow_human_review,
            bool,
        ):
            raise ValueError("requirement rule booleans are invalid")


_MANDATORY_CHECKS = (
    "source_policy",
    "compilation",
    "geometry",
    "topology",
    "identity",
    "measurements",
    "calculations",
    "analyses",
    "manufacturing",
    "assembly",
    "visual",
    "preservation",
    "reproducibility",
)


@dataclass(frozen=True, slots=True)
class PublicationCandidate:
    candidate_id: str
    revision_id: str
    checks: Mapping[str, CheckStatus]
    requirements: tuple[RequirementEvidenceRule, ...]
    evidence: tuple[EvidenceRecord, ...]
    artifact_hashes: Mapping[str, str]
    configuration_ids: tuple[str, ...] = ()
    blocking_diagnostics: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _ID.fullmatch(self.candidate_id):
            raise ValueError("candidate_id must be a stable dash identifier")
        if not _ID.fullmatch(self.revision_id):
            raise ValueError("revision_id must be a stable dash identifier")
        unknown = set(self.checks) - set(_MANDATORY_CHECKS)
        if unknown:
            raise ValueError(f"unknown publication checks: {sorted(unknown)}")
        normalized_checks: dict[str, CheckStatus] = {}
        for name, raw in self.checks.items():
            normalized_checks[name] = (
                raw if isinstance(raw, CheckStatus) else CheckStatus(raw)
            )
        normalized_hashes = {
            logical_id: _digest(digest, f"artifact {logical_id!r} hash")
            for logical_id, digest in self.artifact_hashes.items()
        }
        if len({item.requirement_id for item in self.requirements}) != len(
            self.requirements
        ):
            raise ValueError("candidate contains duplicate requirement rules")
        if not self.requirements:
            raise ValueError("candidate must declare at least one requirement rule")
        if len({item.evidence_id for item in self.evidence}) != len(self.evidence):
            raise ValueError("candidate contains duplicate evidence IDs")
        if any(not _ID.fullmatch(item) for item in self.configuration_ids):
            raise ValueError("candidate configuration IDs are invalid")
        if len(set(self.configuration_ids)) != len(self.configuration_ids):
            raise ValueError("candidate contains duplicate configuration IDs")
        object.__setattr__(self, "checks", MappingProxyType(normalized_checks))
        object.__setattr__(
            self,
            "artifact_hashes",
            MappingProxyType(dict(sorted(normalized_hashes.items()))),
        )


@dataclass(frozen=True, slots=True)
class PublicationDecision:
    allowed: bool
    candidate_id: str
    revision_id: str
    requested_status: PublicationStatus
    blocking_reasons: tuple[str, ...]
    advisory_reasons: tuple[str, ...]
    unverified_requirement_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    manifest_hash: str


class PublicationGate:
    """Evaluate a candidate without executing generation or trusting prose."""

    _VERIFIED_STATUSES = frozenset(
        {
            PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS,
            PublicationStatus.RELEASED,
        }
    )
    _REQUIRED_CHECKS: Mapping[PublicationStatus, frozenset[str]] = (
        MappingProxyType(
            {
                PublicationStatus.DRAFT: frozenset(),
                PublicationStatus.CONCEPTUAL: frozenset({"source_policy"}),
                PublicationStatus.PRELIMINARY: frozenset(
                    {
                        "source_policy",
                        "compilation",
                        "geometry",
                        "topology",
                        "identity",
                    }
                ),
                PublicationStatus.ANALYSIS_PENDING: frozenset(
                    {
                        "source_policy",
                        "compilation",
                        "geometry",
                        "topology",
                        "identity",
                        "measurements",
                        "calculations",
                    }
                ),
                PublicationStatus.MANUFACTURING_REVIEW_REQUIRED: frozenset(
                    _MANDATORY_CHECKS
                ),
                PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS: frozenset(
                    _MANDATORY_CHECKS
                ),
                PublicationStatus.RELEASED: frozenset(_MANDATORY_CHECKS),
            }
        )
    )

    def evaluate(
        self,
        candidate: PublicationCandidate,
        *,
        requested_status: PublicationStatus,
    ) -> PublicationDecision:
        reasons: list[str] = []
        advisories: list[str] = []
        selected_evidence: list[str] = []
        strict_bindings = requested_status in self._VERIFIED_STATUSES

        required_checks = self._REQUIRED_CHECKS[requested_status]
        missing_checks = required_checks - set(candidate.checks)
        reasons.extend(f"missing-check:{name}" for name in sorted(missing_checks))
        for name in _MANDATORY_CHECKS:
            status = candidate.checks.get(name)
            if status is None:
                if name not in required_checks:
                    advisories.append(f"missing-check:{name}")
                continue
            if status is CheckStatus.PASS:
                continue
            if status is CheckStatus.NOT_REQUIRED and name in {
                "analyses",
                "manufacturing",
                "assembly",
                "visual",
            }:
                continue
            if (
                status is CheckStatus.HUMAN_REVIEW
                and name == "manufacturing"
                and requested_status
                is PublicationStatus.MANUFACTURING_REVIEW_REQUIRED
            ):
                continue
            message = f"check-{name}:{status.value}"
            if name in required_checks:
                reasons.append(message)
            else:
                advisories.append(message)

        if not candidate.artifact_hashes:
            reasons.append("artifact-hashes:missing")
        if candidate.blocking_diagnostics:
            reasons.extend(
                f"diagnostic:{diagnostic}"
                for diagnostic in sorted(set(candidate.blocking_diagnostics))
            )

        evidence_by_requirement: dict[str, list[EvidenceRecord]] = {}
        for evidence in candidate.evidence:
            if evidence.revision_id != candidate.revision_id:
                continue
            for requirement_id in evidence.requirement_ids:
                evidence_by_requirement.setdefault(requirement_id, []).append(evidence)

        unverified: list[str] = []
        for rule in candidate.requirements:
            missing_bindings: list[str] = []
            if strict_bindings:
                if not rule.accepted_methods:
                    missing_bindings.append("accepted-methods")
                if not rule.required_input_hashes:
                    missing_bindings.append("input-hashes")
                if not rule.required_criterion_ids:
                    missing_bindings.append("criterion-ids")
            reasons.extend(
                (
                    "requirement-binding-incomplete:"
                    f"{rule.requirement_id}:{binding}"
                )
                for binding in missing_bindings
            )
            candidates = [
                item
                for item in evidence_by_requirement.get(rule.requirement_id, ())
                if not missing_bindings
                if item.evidence_type in rule.accepted_evidence_types
                and item.can_satisfy_requirement
                and (
                    not strict_bindings
                    and not rule.accepted_methods
                    or item.method in rule.accepted_methods
                )
                and set(rule.required_input_hashes).issubset(
                    item.input_hashes
                )
                and set(rule.required_criterion_ids).issubset(
                    item.criterion_ids
                )
            ]
            valid: list[EvidenceRecord] = []
            required_configs = set(rule.required_configuration_ids)
            for item in candidates:
                if item.producer_kind is EvidenceProducerKind.HUMAN and (
                    not rule.allow_human_review
                    or item.human_review_status != "approved"
                ):
                    continue
                covered = set(item.configuration_ids)
                if required_configs and not required_configs.issubset(covered):
                    continue
                valid.append(item)
            if valid:
                selected_evidence.extend(item.evidence_id for item in valid)
                continue
            if rule.mandatory:
                unverified.append(rule.requirement_id)

        # NO DEAD BINDINGS. EVIDENCE NOBODY READS FAILS THE RUN.
        #
        # The loop above walks the RULES and pulls the evidence each one names, so a
        # record whose `requirement_id` no rule declares is never visited: neither
        # selected nor rejected, simply not read. A record from another revision is
        # dropped by the `continue` above, just as silently. Both then ride along inside
        # a passing candidate proving nothing.
        #
        # That is this repository's named second bug class -- a measurement runs and
        # nobody reads the result -- arriving at the one place that decides whether a
        # claim ships. A survey of the live path on 2026-08-05 found six structures
        # produced and never consumed; this is the one the gate can decide by itself.
        #
        # The direction is strictly tightening. An unread record can only ever have
        # ADDED confidence it did not earn, so refusing it cannot raise the publication
        # rate, and every reason names the exact evidence ID so a reader can find it.
        selected_ids = set(selected_evidence)
        reasons.extend(
            f"evidence-unread:{item.evidence_id}"
            for item in candidate.evidence
            if item.evidence_id not in selected_ids
        )
        if requested_status in self._VERIFIED_STATUSES:
            reasons.extend(f"requirement-unverified:{item}" for item in unverified)
        if requested_status is PublicationStatus.RELEASED and any(
            item.human_review_status not in {"not_required", "approved"}
            for item in candidate.evidence
        ):
            reasons.append("human-review:incomplete")

        manifest = {
            "artifact_hashes": dict(candidate.artifact_hashes),
            "candidate_id": candidate.candidate_id,
            "checks": {
                key: value.value for key, value in sorted(candidate.checks.items())
            },
            "configuration_ids": sorted(candidate.configuration_ids),
            "evidence_ids": sorted(set(selected_evidence)),
            "requested_status": requested_status.value,
            "requirements": [
                {
                    "accepted_evidence_types": list(
                        rule.accepted_evidence_types
                    ),
                    "allow_human_review": rule.allow_human_review,
                    "mandatory": rule.mandatory,
                    "required_configuration_ids": list(
                        rule.required_configuration_ids
                    ),
                    "requirement_id": rule.requirement_id,
                    **(
                        {"accepted_methods": list(rule.accepted_methods)}
                        if rule.accepted_methods
                        else {}
                    ),
                    **(
                        {
                            "required_criterion_ids": list(
                                rule.required_criterion_ids
                            )
                        }
                        if rule.required_criterion_ids
                        else {}
                    ),
                    **(
                        {
                            "required_input_hashes": list(
                                rule.required_input_hashes
                            )
                        }
                        if rule.required_input_hashes
                        else {}
                    ),
                }
                for rule in sorted(
                    candidate.requirements,
                    key=lambda item: item.requirement_id,
                )
            ],
            "revision_id": candidate.revision_id,
            "unverified_requirement_ids": sorted(unverified),
        }
        return PublicationDecision(
            allowed=not reasons,
            candidate_id=candidate.candidate_id,
            revision_id=candidate.revision_id,
            requested_status=requested_status,
            blocking_reasons=tuple(sorted(set(reasons))),
            advisory_reasons=tuple(sorted(set(advisories))),
            unverified_requirement_ids=tuple(sorted(unverified)),
            evidence_ids=tuple(sorted(set(selected_evidence))),
            manifest_hash=_canonical_hash(manifest),
        )
