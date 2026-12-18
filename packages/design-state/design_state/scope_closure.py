"""Evidence-reconstructed scope-closure ledger contracts.

The ledger is deliberately stricter than a checklist.  A clause can describe a
capability at one of the seven owner-defined evidence states, but a completed
decision is reconstructed only from exact references and a content-bound
receipt.  No caller-supplied ``complete`` or ``supported`` Boolean is accepted.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from enum import StrEnum
from pathlib import Path
from typing import Iterable, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCOPE_CLOSURE_CONTRACT_ID = "lattice.scope-closure-ledger"
SCOPE_CLOSURE_CONTRACT_VERSION = "1.0.0"
SCOPE_CLOSURE_SCHEMA_VERSION = "1.0.0"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_OBJECT_ID = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_CLAUSE_ID = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*$")


def closure_fingerprint(value: object) -> str:
    """Return a deterministic SHA-256 fingerprint for ledger material."""

    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude_none=False)
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_sha256(value: str, label: str) -> str:
    normalized = value.removeprefix("sha256:")
    if not _SHA256.fullmatch(normalized):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return normalized


def _validate_non_blank(values: Iterable[str], label: str) -> tuple[str, ...]:
    normalized = tuple(values)
    if any(not value.strip() for value in normalized):
        raise ValueError(f"{label} cannot contain blank values")
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{label} cannot contain duplicates")
    return normalized


class ClosureEvidenceState(StrEnum):
    """Ordered capability/evidence states required by the owner contract."""

    REPRESENTED = "represented"
    IMPLEMENTED = "implemented"
    INTEGRATED = "integrated"
    INDEPENDENTLY_VERIFIED = "independently_verified"
    LIVE_DEMONSTRATED = "live_demonstrated"
    PHYSICALLY_VALIDATED = "physically_validated"
    AUTHORITY_ACCEPTED = "authority_accepted"


_STATE_RANK = {
    state: index for index, state in enumerate(ClosureEvidenceState)
}


class ScopeSourceKind(StrEnum):
    """Syntactic source kind used to reproduce the owner brief exactly."""

    SECTION = "section"
    PARAGRAPH = "paragraph"
    LIST_ITEM = "list_item"


class ExternalBlockerCategory(StrEnum):
    """Dependencies that software cannot honestly perform by itself."""

    CREDENTIAL = "credential"
    COMMERCIAL = "commercial"
    HARDWARE = "hardware"
    LICENSE = "license"
    SUPPLIER_OR_LAB = "supplier_or_lab"
    SPECIALIST = "specialist"
    REGULATORY = "regulatory"
    HUMAN_AUTHORITY = "human_authority"


class ClosureEvidenceArtifact(BaseModel):
    """Content-addressed retained evidence referenced by ledger clauses."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str
    supports_state: ClosureEvidenceState
    description: str
    producer_actor_id: str
    created_at: str
    artifact_sha256: str
    repository_path: str | None = None
    external_uri: str | None = None
    source_commit: str | None = None
    command: str | None = None
    result_summary: str

    @field_validator("evidence_id")
    @classmethod
    def _evidence_id(cls, value: str) -> str:
        if not _CLAUSE_ID.fullmatch(value):
            raise ValueError("evidence IDs require stable lowercase tokens")
        return value

    @field_validator(
        "description",
        "producer_actor_id",
        "created_at",
        "result_summary",
    )
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("evidence artifact text fields must be non-blank")
        return value

    @field_validator("artifact_sha256")
    @classmethod
    def _artifact_hash(cls, value: str) -> str:
        return _validate_sha256(value, "evidence artifact hash")

    @field_validator("source_commit")
    @classmethod
    def _source_commit(cls, value: str | None) -> str | None:
        if value is not None and not _GIT_OBJECT_ID.fullmatch(value):
            raise ValueError("evidence source commit must be an exact Git object ID")
        return value

    @field_validator("repository_path")
    @classmethod
    def _repository_path(cls, value: str | None) -> str | None:
        if value is not None:
            _validate_repository_path(value, "evidence repository path")
        return value

    @field_validator("external_uri")
    @classmethod
    def _external_uri(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if (
            not value.startswith("https://")
            or any(character.isspace() for character in value)
            or "@" in value.removeprefix("https://").split("/", 1)[0]
        ):
            raise ValueError("evidence external URI must be a credential-free HTTPS URL")
        return value

    @field_validator("command")
    @classmethod
    def _command(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("evidence command cannot be blank")
        return value

    @model_validator(mode="after")
    def _locator_and_provenance(self) -> Self:
        if (self.repository_path is None) == (self.external_uri is None):
            raise ValueError(
                "evidence artifact requires exactly one repository path or external URI"
            )
        if (
            _STATE_RANK[self.supports_state]
            >= _STATE_RANK[ClosureEvidenceState.IMPLEMENTED]
            and self.source_commit is None
        ):
            raise ValueError(
                "implementation-or-higher evidence requires an exact source commit"
            )
        return self


class ClosurePathReferences(BaseModel):
    """Repository-relative proof references grouped by consumer surface."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: tuple[str, ...] = ()
    schemas: tuple[str, ...] = ()
    ui: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    documentation: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _safe_repository_references(self) -> Self:
        for label, values in self:
            _validate_non_blank(values, f"{label} references")
            for value in values:
                _validate_repository_path(value, f"{label} reference")
        return self

    def all_paths(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                (
                    *self.code,
                    *self.schemas,
                    *self.ui,
                    *self.tests,
                    *self.artifacts,
                    *self.documentation,
                )
            )
        )


class ExternalClosureBlocker(BaseModel):
    """Exact external dependency retained for a currently incomplete clause."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: ExternalBlockerCategory
    exact_dependency: str
    responsible_external_actor: str
    evidence_ids: tuple[str, ...] = ()
    first_observed_at: str
    resumable_action: str

    @field_validator(
        "exact_dependency",
        "responsible_external_actor",
        "first_observed_at",
        "resumable_action",
    )
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("external blocker text must be non-blank")
        return value

    @field_validator("evidence_ids")
    @classmethod
    def _evidence_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_non_blank(value, "external blocker evidence IDs")


class ClauseCompletionReceipt(BaseModel):
    """Exact immutable evidence binding for one satisfied source clause."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    receipt_id: str
    clause_id: str
    source_clause_sha256: str
    achieved_state: ClosureEvidenceState
    repository_remote: str
    repository_commit: str
    repository_tree_sha256: str
    program_hashes: tuple[str, ...] = Field(min_length=1)
    configuration_hashes: tuple[str, ...] = Field(min_length=1)
    toolchain_hashes: tuple[str, ...] = Field(min_length=1)
    evidence_hashes: tuple[str, ...] = Field(min_length=1)
    evidence_ids: tuple[str, ...] = Field(min_length=1)
    independent_actor_ids: tuple[str, ...] = Field(min_length=1)
    issued_at: str
    receipt_hash: str = ""

    @field_validator("receipt_id", "clause_id")
    @classmethod
    def _identifier(cls, value: str) -> str:
        if not _CLAUSE_ID.fullmatch(value):
            raise ValueError("receipt and clause IDs require stable lowercase tokens")
        return value

    @field_validator("source_clause_sha256", "repository_tree_sha256")
    @classmethod
    def _single_hashes(cls, value: str) -> str:
        return _validate_sha256(value, "receipt hash binding")

    @field_validator(
        "program_hashes",
        "configuration_hashes",
        "toolchain_hashes",
        "evidence_hashes",
    )
    @classmethod
    def _hash_collections(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(
            _validate_sha256(item, "receipt content hash") for item in value
        )
        return _validate_non_blank(normalized, "receipt content hashes")

    @field_validator("evidence_ids", "independent_actor_ids")
    @classmethod
    def _identity_collections(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_non_blank(value, "receipt identities")

    @field_validator("repository_commit")
    @classmethod
    def _repository_commit(cls, value: str) -> str:
        if not _GIT_OBJECT_ID.fullmatch(value):
            raise ValueError("repository commit must be an exact SHA-1 or SHA-256 ID")
        return value

    @field_validator("repository_remote", "issued_at")
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("receipt repository and time fields are required")
        return value

    @model_validator(mode="after")
    def _bind_receipt(self) -> Self:
        if len(self.evidence_ids) != len(self.evidence_hashes):
            raise ValueError(
                "completion receipt evidence IDs and hashes must map one-to-one"
            )
        expected = closure_fingerprint(
            self.model_dump(mode="json", exclude={"receipt_hash"})
        )
        if self.receipt_hash and self.receipt_hash != expected:
            raise ValueError("clause completion receipt hash is stale")
        object.__setattr__(self, "receipt_hash", expected)
        return self


class ScopeClosureClause(BaseModel):
    """One exact owner requirement and its current evidence state."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    clause_id: str
    source_section: str
    source_ordinal: int = Field(ge=1)
    source_start_line: int = Field(ge=1)
    source_end_line: int = Field(ge=1)
    source_kind: ScopeSourceKind
    source_clause: str
    source_clause_sha256: str = ""
    owner: str
    dependency_clause_ids: tuple[str, ...] = ()
    required_state: ClosureEvidenceState
    current_state: ClosureEvidenceState = ClosureEvidenceState.REPRESENTED
    production_entry_points: tuple[str, ...] = ()
    references: ClosurePathReferences = Field(default_factory=ClosurePathReferences)
    implementation_evidence_ids: tuple[str, ...] = ()
    integration_evidence_ids: tuple[str, ...] = ()
    independent_evidence_ids: tuple[str, ...] = ()
    independent_oracle_ids: tuple[str, ...] = ()
    independent_reviewer_ids: tuple[str, ...] = ()
    live_evidence_ids: tuple[str, ...] = ()
    physical_evidence_ids: tuple[str, ...] = ()
    authority_evidence_ids: tuple[str, ...] = ()
    known_counterexamples: tuple[str, ...] = ()
    blocker: ExternalClosureBlocker | None = None
    next_action: str
    completion_receipt: ClauseCompletionReceipt | None = None

    @field_validator("clause_id")
    @classmethod
    def _clause_id(cls, value: str) -> str:
        if not _CLAUSE_ID.fullmatch(value):
            raise ValueError("clause IDs require stable lowercase tokens")
        return value

    @field_validator("source_section", "source_clause", "owner", "next_action")
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("scope clause text fields must be non-blank")
        return value

    @field_validator(
        "dependency_clause_ids",
        "production_entry_points",
        "implementation_evidence_ids",
        "integration_evidence_ids",
        "independent_evidence_ids",
        "independent_oracle_ids",
        "independent_reviewer_ids",
        "live_evidence_ids",
        "physical_evidence_ids",
        "authority_evidence_ids",
        "known_counterexamples",
    )
    @classmethod
    def _unique_values(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_non_blank(value, "scope clause collections")

    @model_validator(mode="after")
    def _truthful_progression(self) -> Self:
        if self.source_end_line < self.source_start_line:
            raise ValueError(f"{self.clause_id} source line range is reversed")
        expected_source_hash = closure_fingerprint(self.source_clause)
        if self.source_clause_sha256 and self.source_clause_sha256 != expected_source_hash:
            raise ValueError(f"{self.clause_id} source clause hash is stale")
        object.__setattr__(self, "source_clause_sha256", expected_source_hash)

        rank = _STATE_RANK[self.current_state]
        if rank >= _STATE_RANK[ClosureEvidenceState.IMPLEMENTED]:
            if not self.production_entry_points:
                raise ValueError(
                    f"{self.clause_id} implemented state needs a production entry point"
                )
            if not self.references.code or not self.references.tests:
                raise ValueError(
                    f"{self.clause_id} implemented state needs code and test references"
                )
            if not self.implementation_evidence_ids:
                raise ValueError(
                    f"{self.clause_id} implemented state needs execution evidence"
                )
        if rank >= _STATE_RANK[ClosureEvidenceState.INTEGRATED]:
            if not self.integration_evidence_ids:
                raise ValueError(
                    f"{self.clause_id} integrated state needs native/API workflow evidence"
                )
        if rank >= _STATE_RANK[ClosureEvidenceState.INDEPENDENTLY_VERIFIED]:
            if not self.independent_evidence_ids:
                raise ValueError(
                    f"{self.clause_id} independent state needs independent evidence"
                )
            if not (self.independent_oracle_ids or self.independent_reviewer_ids):
                raise ValueError(
                    f"{self.clause_id} independent state needs an oracle or reviewer"
                )
        if rank >= _STATE_RANK[ClosureEvidenceState.LIVE_DEMONSTRATED]:
            if not self.live_evidence_ids:
                raise ValueError(
                    f"{self.clause_id} live state needs production-bound live evidence"
                )
        if rank >= _STATE_RANK[ClosureEvidenceState.PHYSICALLY_VALIDATED]:
            if not self.physical_evidence_ids:
                raise ValueError(
                    f"{self.clause_id} physical state needs authenticated physical evidence"
                )
        if rank >= _STATE_RANK[ClosureEvidenceState.AUTHORITY_ACCEPTED]:
            if not self.authority_evidence_ids:
                raise ValueError(
                    f"{self.clause_id} authority state needs external authority evidence"
                )

        receipt = self.completion_receipt
        if receipt is not None:
            if receipt.clause_id != self.clause_id:
                raise ValueError(f"{self.clause_id} completion receipt targets another clause")
            if receipt.source_clause_sha256 != expected_source_hash:
                raise ValueError(f"{self.clause_id} completion receipt uses stale source text")
            if receipt.achieved_state != self.current_state:
                raise ValueError(f"{self.clause_id} completion receipt uses another state")
        return self

    @property
    def satisfied(self) -> bool:
        """Reconstruct local evidence satisfaction without dependency context."""

        return (
            _STATE_RANK[self.current_state] >= _STATE_RANK[self.required_state]
            and self.completion_receipt is not None
            and self.blocker is None
        )


class IntegrationBaseline(BaseModel):
    """Exact stacked input retained by the mission ledger."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pull_request: int = Field(ge=1)
    base_ref: str
    base_sha: str
    head_ref: str
    head_sha: str
    commit_count: int = Field(ge=1)
    reviewed: bool
    required_checks_green: bool
    integration_disposition: str

    @field_validator("base_sha", "head_sha")
    @classmethod
    def _git_ids(cls, value: str) -> str:
        if not _GIT_OBJECT_ID.fullmatch(value):
            raise ValueError("integration baseline requires exact Git object IDs")
        return value

    @field_validator("base_ref", "head_ref", "integration_disposition")
    @classmethod
    def _baseline_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("integration baseline fields must be non-blank")
        return value


class ScopeClosureDecision(BaseModel):
    """Derived decision reconstructed from one validated ledger snapshot."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ledger_id: str
    ledger_hash: str
    completed_clause_ids: tuple[str, ...]
    incomplete_clause_ids: tuple[str, ...]
    externally_blocked_clause_ids: tuple[str, ...]
    state_counts: dict[ClosureEvidenceState, int]
    decision_hash: str = ""

    @field_validator("ledger_hash")
    @classmethod
    def _ledger_hash(cls, value: str) -> str:
        return _validate_sha256(value, "scope closure decision ledger hash")

    @model_validator(mode="after")
    def _bind_decision(self) -> Self:
        expected = closure_fingerprint(
            self.model_dump(mode="json", exclude={"decision_hash"})
        )
        if self.decision_hash and self.decision_hash != expected:
            raise ValueError("scope closure decision hash is stale")
        object.__setattr__(self, "decision_hash", expected)
        return self

    @property
    def complete(self) -> bool:
        """True only when reconstruction found no incomplete source clause."""

        return not self.incomplete_clause_ids


class ScopeClosureLedger(BaseModel):
    """Complete exact-clause ledger for a production-closure mission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = SCOPE_CLOSURE_SCHEMA_VERSION
    contract_id: str = SCOPE_CLOSURE_CONTRACT_ID
    contract_version: str = SCOPE_CLOSURE_CONTRACT_VERSION
    ledger_id: str
    mission_id: str
    source_document_id: str
    source_document_sha256: str
    source_scope_sha256: str
    source_scope_start_line: int = Field(ge=1)
    source_scope_end_line: int = Field(ge=1)
    source_scope_ends_with_newline: bool
    repository_remote: str
    created_at: str
    updated_at: str
    integration_baselines: tuple[IntegrationBaseline, ...] = Field(min_length=1)
    evidence_artifacts: tuple[ClosureEvidenceArtifact, ...] = ()
    clauses: tuple[ScopeClosureClause, ...] = Field(min_length=1)
    ledger_hash: str = ""

    @field_validator("ledger_id", "mission_id", "source_document_id")
    @classmethod
    def _stable_ids(cls, value: str) -> str:
        if not _CLAUSE_ID.fullmatch(value):
            raise ValueError("ledger identifiers require stable lowercase tokens")
        return value

    @field_validator("source_document_sha256", "source_scope_sha256")
    @classmethod
    def _source_hash(cls, value: str) -> str:
        return _validate_sha256(value, "scope source document hash")

    @field_validator("repository_remote", "created_at", "updated_at")
    @classmethod
    def _required_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("ledger repository and timestamp fields are required")
        return value

    @model_validator(mode="after")
    def _ledger_integrity(self) -> Self:
        if self.contract_id != SCOPE_CLOSURE_CONTRACT_ID:
            raise ValueError("unsupported scope closure contract ID")
        if (
            self.contract_version.split(".", 1)[0]
            != SCOPE_CLOSURE_CONTRACT_VERSION.split(".", 1)[0]
        ):
            raise ValueError("unsupported scope closure contract major version")
        if self.source_scope_end_line < self.source_scope_start_line:
            raise ValueError("scope source line range is reversed")
        evidence_by_id = {
            evidence.evidence_id: evidence for evidence in self.evidence_artifacts
        }
        if len(evidence_by_id) != len(self.evidence_artifacts):
            raise ValueError("scope closure evidence IDs must be unique")
        clause_ids = [clause.clause_id for clause in self.clauses]
        if len(clause_ids) != len(set(clause_ids)):
            raise ValueError("scope closure clause IDs must be unique")
        source_bindings = [
            (clause.source_section, clause.source_ordinal, clause.source_clause_sha256)
            for clause in self.clauses
        ]
        if len(source_bindings) != len(set(source_bindings)):
            raise ValueError("scope closure source-clause bindings must be unique")
        expected_order = sorted(
            self.clauses,
            key=lambda clause: (clause.source_start_line, clause.source_end_line),
        )
        if list(self.clauses) != expected_order:
            raise ValueError("scope closure clauses must remain in exact source order")
        source_lines: dict[int, str] = {}
        section_ordinals: dict[str, list[int]] = defaultdict(list)
        known = set(clause_ids)
        for clause in self.clauses:
            if not (
                self.source_scope_start_line
                <= clause.source_start_line
                <= clause.source_end_line
                <= self.source_scope_end_line
            ):
                raise ValueError(
                    f"{clause.clause_id} is outside the declared source scope"
                )
            clause_lines = clause.source_clause.split("\n")
            expected_line_count = clause.source_end_line - clause.source_start_line + 1
            if len(clause_lines) != expected_line_count:
                raise ValueError(
                    f"{clause.clause_id} text does not match its source line range"
                )
            for offset, line in enumerate(clause_lines):
                line_number = clause.source_start_line + offset
                if line_number in source_lines:
                    raise ValueError(
                        f"{clause.clause_id} overlaps source line {line_number}"
                    )
                source_lines[line_number] = line
            section_ordinals[clause.source_section].append(clause.source_ordinal)
            unknown = set(clause.dependency_clause_ids) - known
            if unknown:
                raise ValueError(
                    f"{clause.clause_id} has unknown dependencies: {sorted(unknown)}"
                )
            if clause.clause_id in clause.dependency_clause_ids:
                raise ValueError(f"{clause.clause_id} cannot depend on itself")
            receipt = clause.completion_receipt
            referenced_evidence = {
                *clause.implementation_evidence_ids,
                *clause.integration_evidence_ids,
                *clause.independent_evidence_ids,
                *clause.live_evidence_ids,
                *clause.physical_evidence_ids,
                *clause.authority_evidence_ids,
                *(clause.blocker.evidence_ids if clause.blocker is not None else ()),
                *(receipt.evidence_ids if receipt is not None else ()),
            }
            unknown_evidence = referenced_evidence - evidence_by_id.keys()
            if unknown_evidence:
                raise ValueError(
                    f"{clause.clause_id} references unknown evidence artifacts: "
                    f"{sorted(unknown_evidence)}"
                )
            _validate_evidence_state(
                clause,
                evidence_by_id,
                "implementation_evidence_ids",
                ClosureEvidenceState.IMPLEMENTED,
            )
            _validate_evidence_state(
                clause,
                evidence_by_id,
                "integration_evidence_ids",
                ClosureEvidenceState.INTEGRATED,
            )
            _validate_evidence_state(
                clause,
                evidence_by_id,
                "independent_evidence_ids",
                ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
            )
            _validate_evidence_state(
                clause,
                evidence_by_id,
                "live_evidence_ids",
                ClosureEvidenceState.LIVE_DEMONSTRATED,
            )
            _validate_evidence_state(
                clause,
                evidence_by_id,
                "physical_evidence_ids",
                ClosureEvidenceState.PHYSICALLY_VALIDATED,
            )
            _validate_evidence_state(
                clause,
                evidence_by_id,
                "authority_evidence_ids",
                ClosureEvidenceState.AUTHORITY_ACCEPTED,
            )
            if receipt is not None:
                if receipt.repository_remote != self.repository_remote:
                    raise ValueError(
                        f"{clause.clause_id} receipt targets another repository"
                    )
                required_evidence = _clause_evidence_ids(clause)
                if not set(required_evidence).issubset(receipt.evidence_ids):
                    raise ValueError(
                        f"{clause.clause_id} receipt omits clause evidence IDs"
                    )
                expected_evidence_hashes = tuple(
                    evidence_by_id[evidence_id].artifact_sha256
                    for evidence_id in receipt.evidence_ids
                )
                if receipt.evidence_hashes != expected_evidence_hashes:
                    raise ValueError(
                        f"{clause.clause_id} receipt evidence hashes do not match artifacts"
                    )
                independent_actors = {
                    *clause.independent_oracle_ids,
                    *clause.independent_reviewer_ids,
                }
                if (
                    independent_actors
                    and not independent_actors.intersection(
                        receipt.independent_actor_ids
                    )
                ):
                    raise ValueError(
                        f"{clause.clause_id} receipt omits its independent actor"
                    )
        for section, ordinals in section_ordinals.items():
            expected_ordinals = list(range(1, len(ordinals) + 1))
            if ordinals != expected_ordinals:
                raise ValueError(
                    f"{section} source ordinals must be contiguous and ordered"
                )
        reconstructed_lines = [
            source_lines.get(line_number, "")
            for line_number in range(
                self.source_scope_start_line,
                self.source_scope_end_line + 1,
            )
        ]
        reconstructed_source = "\n".join(reconstructed_lines)
        if self.source_scope_ends_with_newline:
            reconstructed_source += "\n"
        reconstructed_hash = hashlib.sha256(
            reconstructed_source.encode("utf-8")
        ).hexdigest()
        if reconstructed_hash != self.source_scope_sha256:
            raise ValueError(
                "scope clauses do not reconstruct the declared source scope hash"
            )
        _assert_acyclic(
            (
                (dependency, clause.clause_id)
                for clause in self.clauses
                for dependency in clause.dependency_clause_ids
            )
        )
        expected = closure_fingerprint(
            self.model_dump(mode="json", exclude={"ledger_hash"})
        )
        if self.ledger_hash and self.ledger_hash != expected:
            raise ValueError("scope closure ledger hash is stale")
        object.__setattr__(self, "ledger_hash", expected)
        return self

    def reconstruct_completion(self) -> ScopeClosureDecision:
        """Rebuild the mission decision from clauses and exact receipt bindings."""

        completed_set: set[str] = set()
        pending = list(self.clauses)
        while pending:
            next_pending: list[ScopeClosureClause] = []
            progressed = False
            for clause in pending:
                if (
                    clause.satisfied
                    and set(clause.dependency_clause_ids).issubset(completed_set)
                ):
                    completed_set.add(clause.clause_id)
                    progressed = True
                else:
                    next_pending.append(clause)
            pending = next_pending
            if not progressed:
                break
        completed = tuple(
            clause.clause_id
            for clause in self.clauses
            if clause.clause_id in completed_set
        )
        incomplete = tuple(
            clause.clause_id
            for clause in self.clauses
            if clause.clause_id not in completed_set
        )
        externally_blocked = tuple(
            clause.clause_id
            for clause in self.clauses
            if not clause.satisfied and clause.blocker is not None
        )
        counts = {
            state: sum(clause.current_state == state for clause in self.clauses)
            for state in ClosureEvidenceState
        }
        return ScopeClosureDecision(
            ledger_id=self.ledger_id,
            ledger_hash=self.ledger_hash,
            completed_clause_ids=completed,
            incomplete_clause_ids=incomplete,
            externally_blocked_clause_ids=externally_blocked,
            state_counts=counts,
        )


def load_scope_closure_ledger(path: Path) -> ScopeClosureLedger:
    """Load and fully validate an exact ledger JSON document."""

    return ScopeClosureLedger.model_validate_json(path.read_text(encoding="utf-8"))


def _clause_evidence_ids(clause: ScopeClosureClause) -> tuple[str, ...]:
    rank = _STATE_RANK[clause.current_state]
    evidence_ids: list[str] = []
    if rank >= _STATE_RANK[ClosureEvidenceState.IMPLEMENTED]:
        evidence_ids.extend(clause.implementation_evidence_ids)
    if rank >= _STATE_RANK[ClosureEvidenceState.INTEGRATED]:
        evidence_ids.extend(clause.integration_evidence_ids)
    if rank >= _STATE_RANK[ClosureEvidenceState.INDEPENDENTLY_VERIFIED]:
        evidence_ids.extend(clause.independent_evidence_ids)
    if rank >= _STATE_RANK[ClosureEvidenceState.LIVE_DEMONSTRATED]:
        evidence_ids.extend(clause.live_evidence_ids)
    if rank >= _STATE_RANK[ClosureEvidenceState.PHYSICALLY_VALIDATED]:
        evidence_ids.extend(clause.physical_evidence_ids)
    if rank >= _STATE_RANK[ClosureEvidenceState.AUTHORITY_ACCEPTED]:
        evidence_ids.extend(clause.authority_evidence_ids)
    return tuple(dict.fromkeys(evidence_ids))


def _validate_evidence_state(
    clause: ScopeClosureClause,
    evidence_by_id: dict[str, ClosureEvidenceArtifact],
    field_name: str,
    minimum_state: ClosureEvidenceState,
) -> None:
    for evidence_id in getattr(clause, field_name):
        evidence = evidence_by_id[evidence_id]
        if _STATE_RANK[evidence.supports_state] < _STATE_RANK[minimum_state]:
            raise ValueError(
                f"{clause.clause_id} evidence {evidence_id} does not support "
                f"{minimum_state.value}"
            )


def _validate_repository_path(value: str, label: str) -> str:
    if value.startswith(("/", "~")) or "/Users/" in value:
        raise ValueError(f"{label} must not contain personal or absolute paths")
    if ".." in Path(value).parts:
        raise ValueError(f"{label} must not escape the repository")
    if not value.strip():
        raise ValueError(f"{label} must be non-blank")
    return value


def _assert_acyclic(edges: Iterable[tuple[str, str]]) -> None:
    edge_list = tuple(edges)
    nodes = {item for edge in edge_list for item in edge}
    downstream: dict[str, set[str]] = defaultdict(set)
    indegree = {node: 0 for node in nodes}
    for source, target in edge_list:
        if target in downstream[source]:
            continue
        downstream[source].add(target)
        indegree[target] += 1
    queue = deque(sorted(node for node, degree in indegree.items() if degree == 0))
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for target in sorted(downstream[node]):
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if visited != len(nodes):
        raise ValueError("scope closure dependencies must be acyclic")
