"""Portable, hash-bound persistence for generated engineering workspaces.

The workspace is deliberately implemented with the Python standard library.  It
does not import product code and stores no host paths, so a verified directory can
be copied to another machine and opened there.  ``workspace.json`` describes the
logical state, while ``lock.json`` enumerates every governed directory and byte.
Both control files, and the derived export manifest, are verified on every open.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import stat
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, ClassVar

WORKSPACE_SCHEMA = "lattice.generated-engineering-workspace/v1"
LOCK_SCHEMA = "lattice.generated-engineering-workspace-lock/v1"
TREE_SCHEMA = "lattice.generated-engineering-workspace-tree/v1"
EXPORT_SCHEMA = "lattice.generated-engineering-workspace-export/v1"
SOURCE_REVISION_SCHEMA = "lattice.generated-source-revision/v1"
LINEAGE_SCHEMA = "lattice.generated-source-lineage/v1"
EVIDENCE_SCHEMA = "lattice.generated-engineering-evidence/v1"
EVIDENCE_INDEX_SCHEMA = "lattice.generated-engineering-evidence-index/v1"
CHECKPOINT_SCHEMA = "lattice.generated-engineering-checkpoint/v1"
CHECKPOINT_INDEX_SCHEMA = "lattice.generated-engineering-checkpoint-index/v1"
ARTIFACT_SCHEMA = "lattice.generated-engineering-artifact/v1"
ARTIFACT_INDEX_SCHEMA = "lattice.generated-engineering-artifact-index/v1"
_LEGACY_PUBLICATION_SCHEMA = "lattice.generated-engineering-publication/v1"
PUBLICATION_SCHEMA = "lattice.generated-engineering-publication/v2"
PENDING_COMMIT_SCHEMA = "lattice.generated-engineering-workspace-pending-commit/v1"
OPERATION_INTENT_SCHEMA = "lattice.generated-engineering-workspace-operation-intent/v1"
SCHEMA_VERSION = 1

MAX_INDEX_ENTRIES = 20_000
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_WORKSPACE_BYTES = 512 * 1024 * 1024
MAX_SOURCE_FILES = 2_000
MAX_SOURCE_BYTES = 64 * 1024 * 1024

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PORTABLE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"
)
_PUBLICATION_REQUIREMENT_ID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")
_WINDOWS_RESERVED = {
    "aux",
    "clock$",
    "con",
    "nul",
    "prn",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}
_SOURCE_MODULES = {
    "workspace",
    "parts",
    "assemblies",
    "analyses",
    "calculations",
    "manufacturing",
    "inspections",
    "plugins",
    "tests",
}
_PENDING_COMMIT_PATH = "pending-commit.json"
_OPERATION_DIRECTORY = ".operation-transaction"
_OPERATION_INTENT_PATH = f"{_OPERATION_DIRECTORY}/intent.json"
_OPERATION_SNAPSHOT_PATH = f"{_OPERATION_DIRECTORY}/snapshot"
_CONTROL_PATHS = {
    "workspace.json",
    "lock.json",
    "exports/manifest.json",
    _PENDING_COMMIT_PATH,
    _OPERATION_DIRECTORY,
}
_STABLE_STAT_FIELDS = (
    "st_dev",
    "st_ino",
    "st_mode",
    "st_nlink",
    "st_uid",
    "st_gid",
    "st_rdev",
    "st_size",
    "st_mtime",
    "st_mtime_ns",
    "st_ctime",
    "st_ctime_ns",
    "st_flags",
    "st_gen",
    "st_file_attributes",
    "st_reparse_tag",
)


class WorkspaceError(RuntimeError):
    """A workspace is unsafe, corrupt, unsupported, or used inconsistently."""


class ValidationOutcome(str, Enum):
    """Outcome of a governed candidate stage."""

    NOT_RUN = "not_run"
    PASS = "pass"
    FAIL = "fail"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    NOT_APPLICABLE = "not_applicable"


class CandidateDisposition(str, Enum):
    """Persisted source-candidate lifecycle state."""

    PROPOSED = "proposed"
    FAILED = "failed"
    ACCEPTED = "accepted"
    SUPERSEDED = "superseded"


class EvidenceStatus(str, Enum):
    """Truthful evidence result."""

    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"
    UNAVAILABLE = "unavailable"


def _normalize_json(value: object, *, field_name: str = "value") -> object:
    """Return an I-JSON-compatible copy and reject non-JSON or ambiguous values."""

    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int):
        if not -(2**53 - 1) <= value <= 2**53 - 1:
            raise WorkspaceError(f"{field_name} contains an integer outside the portable range")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WorkspaceError(f"{field_name} contains a non-finite number")
        return 0.0 if value == 0.0 else value
    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise WorkspaceError(f"{field_name} contains a non-string object key")
            if key in normalized:
                raise WorkspaceError(f"{field_name} contains a duplicate object key")
            normalized[key] = _normalize_json(item, field_name=f"{field_name}.{key}")
        return normalized
    if isinstance(value, list):
        return [
            _normalize_json(item, field_name=f"{field_name}[{index}]")
            for index, item in enumerate(value)
        ]
    raise WorkspaceError(f"{field_name} is not strict JSON data")


def canonical_json_bytes(value: object) -> bytes:
    """Encode strict JSON deterministically, without a trailing newline."""

    normalized = _normalize_json(value)
    return json.dumps(
        normalized,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _json_file_bytes(value: object) -> bytes:
    return canonical_json_bytes(value) + b"\n"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_json(value: object) -> str:
    return _sha256(canonical_json_bytes(value))


def _stable_stat_identity(value: os.stat_result) -> tuple[tuple[str, object], ...]:
    return tuple(
        (field_name, getattr(value, field_name))
        for field_name in _STABLE_STAT_FIELDS
        if hasattr(value, field_name)
    )


def _strict_json(data: bytes, *, label: str) -> object:
    def object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise WorkspaceError(f"{label} contains a duplicate JSON key")
            result[key] = value
        return result

    try:
        decoded = json.loads(data, object_pairs_hook=object_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f"{label} is not valid UTF-8 JSON") from exc
    normalized = _normalize_json(decoded, field_name=label)
    if _json_file_bytes(normalized) != data:
        raise WorkspaceError(f"{label} is not canonical JSON")
    return normalized


def _exact_keys(value: object, expected: set[str], *, label: str) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != expected:
        raise WorkspaceError(f"{label} has an invalid shape")
    return value


def _identifier(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise WorkspaceError(f"{field_name} is invalid")
    return value


def _optional_identifier(value: object, *, field_name: str) -> str | None:
    if value is None:
        return None
    return _identifier(value, field_name=field_name)


def _text(value: object, *, field_name: str, limit: int = 1_024) -> str:
    if not isinstance(value, str) or not value or len(value) > limit or "\x00" in value:
        raise WorkspaceError(f"{field_name} is invalid")
    return value


def _sha(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise WorkspaceError(f"{field_name} is not a SHA-256 digest")
    return value


def _timestamp_value(value: object, *, field_name: str) -> str:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise WorkspaceError(f"{field_name} is not a canonical UTC timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise WorkspaceError(f"{field_name} is not a valid UTC timestamp") from exc
    if parsed.tzinfo != timezone.utc:
        raise WorkspaceError(f"{field_name} must be UTC")
    return value


def _timestamp_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _string_sequence(
    value: object,
    *,
    field_name: str,
    require_nonempty: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise WorkspaceError(f"{field_name} must be a sequence")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        item_value = _text(item, field_name=f"{field_name}[{index}]")
        if item_value in seen:
            raise WorkspaceError(f"{field_name} contains a duplicate value")
        seen.add(item_value)
        result.append(item_value)
    if require_nonempty and not result:
        raise WorkspaceError(f"{field_name} must not be empty")
    return tuple(result)


@dataclass(frozen=True, slots=True)
class _DesignRequirementEvidence:
    requirement_id: str
    supported: bool
    mandatory: bool = True
    reason: str | None = None


def _design_requirement_rules(
    raw_requirements: object,
    *,
    rule_type: type[Any],
    field_name: str,
) -> tuple[list[Any], tuple[_DesignRequirementEvidence, ...]]:
    """Separate credit-bearing rules from explicit unsupported requirements."""

    if not isinstance(raw_requirements, list) or not raw_requirements:
        raise WorkspaceError(f"{field_name} omits publication requirement rules")
    required_rule_fields = {
        "accepted_evidence_types",
        "allow_human_review",
        "mandatory",
        "required_configuration_ids",
    }
    optional_rule_fields = {
        "accepted_methods",
        "required_criterion_ids",
        "required_input_hashes",
    }
    rules: list[Any] = []
    evidence_records: list[_DesignRequirementEvidence] = []
    seen_ids: set[str] = set()
    for index, raw_requirement in enumerate(raw_requirements):
        label = f"{field_name}[{index}]"
        if not isinstance(raw_requirement, Mapping):
            raise WorkspaceError(f"{label} is invalid")
        requirement_id = _text(
            raw_requirement.get("id"),
            field_name=f"{label}.id",
        )
        if (
            not _PUBLICATION_REQUIREMENT_ID.fullmatch(requirement_id)
            or requirement_id in seen_ids
        ):
            raise WorkspaceError(f"{label}.id is invalid or duplicated")
        seen_ids.add(requirement_id)
        raw_rule = raw_requirement.get("evidence_rule")
        if (
            not isinstance(raw_rule, Mapping)
            or not required_rule_fields <= set(raw_rule)
            or set(raw_rule) - required_rule_fields - optional_rule_fields
        ):
            raise WorkspaceError(f"{label} evidence rule is invalid")
        mandatory = raw_rule["mandatory"]
        allow_human_review = raw_rule["allow_human_review"]
        if not isinstance(mandatory, bool) or not isinstance(
            allow_human_review,
            bool,
        ):
            raise WorkspaceError(f"{label} evidence rule booleans are invalid")
        accepted_evidence_types = _string_sequence(
            raw_rule["accepted_evidence_types"],
            field_name=f"{label}.accepted_evidence_types",
        )
        accepted_methods = _string_sequence(
            raw_rule.get("accepted_methods", ()),
            field_name=f"{label}.accepted_methods",
        )
        required_configuration_ids = _string_sequence(
            raw_rule["required_configuration_ids"],
            field_name=f"{label}.required_configuration_ids",
        )
        required_criterion_ids = _string_sequence(
            raw_rule.get("required_criterion_ids", ()),
            field_name=f"{label}.required_criterion_ids",
        )
        required_input_hashes = tuple(
            _sha(digest, field_name=f"{label}.required_input_hashes")
            for digest in _string_sequence(
                raw_rule.get("required_input_hashes", ()),
                field_name=f"{label}.required_input_hashes",
            )
        )
        if any(
            not _PUBLICATION_REQUIREMENT_ID.fullmatch(item)
            for item in (*required_configuration_ids, *required_criterion_ids)
        ):
            raise WorkspaceError(f"{label} evidence bindings are invalid")
        if not accepted_evidence_types:
            verification = raw_requirement.get("verification")
            if (
                accepted_methods
                or not isinstance(verification, Mapping)
                or verification.get("supported") is not False
                or verification.get("evidence_type") is not None
            ):
                raise WorkspaceError(
                    f"{label} has no evidence types without an explicit "
                    "unsupported verification verdict"
                )
            limitation = _text(
                verification.get("limitation"),
                field_name=f"{label}.verification.limitation",
            )
            evidence_records.append(
                _DesignRequirementEvidence(
                    requirement_id=requirement_id,
                    supported=False,
                    mandatory=mandatory,
                    reason=f"no evidence method exists: {limitation}",
                )
            )
            continue
        if not mandatory:
            # An optional requirement earns no credit-bearing rule, because publication
            # cannot require evidence for something no gate enforces.
            #
            # `mandatory` is the field that means "obligation", and the candidate side
            # already reads it that way: publication verifications are built from
            # `canonical_state.spec.requirements` filtered by `if record.mandatory`
            # (generated_cad.py:9858), so a non-mandatory requirement can never earn a
            # candidate rule. Projecting one here made the same fact -- does this
            # requirement earn a credit-bearing rule? -- disagree between the two sides,
            # and `tuple(candidate.requirements) != tuple(expected_rules)` below refused
            # the part.
            #
            # Measured on `bench-62-20260802-143611` after `8c5ea40c` made an ASSUMED
            # allocated feature non-mandatory: desk published 0 of 6 and bookshelf 0 of
            # 6, every refusal reading "publication requirements differ from persisted
            # design state", with the tuples differing by exactly the assumed entries.
            # Re-measured on `bench-63-20260802-160734` with this rule withheld: desk
            # published 6 of 6, and all 15 interference pairs were measured.
            #
            # The requirement is still recorded, and still validated by everything
            # above. Only the obligation is withheld -- the assertion in
            # `_decision_with_requirement_evidence` stays, carrying `mandatory` so the
            # report can distinguish an unproven obligation from an unproven option
            # without recomputing that fact.
            evidence_records.append(
                _DesignRequirementEvidence(
                    requirement_id=requirement_id,
                    supported=True,
                    mandatory=False,
                )
            )
            continue
        try:
            rules.append(
                rule_type(
                    requirement_id=requirement_id,
                    accepted_evidence_types=accepted_evidence_types,
                    mandatory=mandatory,
                    required_configuration_ids=required_configuration_ids,
                    accepted_methods=accepted_methods,
                    required_input_hashes=required_input_hashes,
                    required_criterion_ids=required_criterion_ids,
                    allow_human_review=allow_human_review,
                )
            )
        except (TypeError, ValueError) as exc:
            raise WorkspaceError(f"{label} evidence rule is invalid") from exc
        evidence_records.append(
            _DesignRequirementEvidence(
                requirement_id=requirement_id,
                supported=True,
                mandatory=mandatory,
            )
        )
    if not rules:
        raise WorkspaceError(f"{field_name} has no credit-bearing requirement rules")
    return rules, tuple(evidence_records)


def _reject_credit_for_unsupported_requirements(
    candidate: Any,
    requirements: Sequence[_DesignRequirementEvidence],
) -> None:
    unsupported = {
        item.requirement_id: item.reason
        for item in requirements
        if not item.supported
    }
    attempted = sorted(
        rule.requirement_id
        for rule in candidate.requirements
        if rule.requirement_id in unsupported
    )
    if attempted:
        details = "; ".join(
            f"{requirement_id} ({unsupported[requirement_id]})"
            for requirement_id in attempted
        )
        raise WorkspaceError(
            "publication candidate attempts to credit not-verifiable "
            f"requirements: {details}"
        )


def _decision_with_requirement_evidence(
    decision: Any,
    *,
    candidate: Any,
    requirements: Sequence[_DesignRequirementEvidence],
) -> tuple[Any, dict[str, object]]:
    """Annotate a gate decision without crediting unsupported requirements."""

    supported_ids = {
        item.requirement_id for item in requirements if item.supported
    }
    selected_evidence_ids = set(decision.evidence_ids)
    satisfied_ids = {
        requirement_id
        for evidence in candidate.evidence
        if evidence.evidence_id in selected_evidence_ids
        for requirement_id in evidence.requirement_ids
        if requirement_id in supported_ids
    }
    assertions: list[dict[str, object]] = []
    counts = {
        "verified_correct": 0,
        "verified_wrong": 0,
        "not_verifiable": 0,
        "not_attempted": 0,
    }
    unsupported_ids: list[str] = []
    obligation_statuses: list[str] = []
    for requirement in requirements:
        if not requirement.supported:
            status = "not_verifiable"
            credited = False
            reason = requirement.reason
            unsupported_ids.append(requirement.requirement_id)
        elif requirement.requirement_id in satisfied_ids:
            status = "verified_correct"
            credited = True
            reason = "accepted evidence satisfies the publication rule"
        else:
            status = "not_attempted"
            credited = False
            reason = "no accepted evidence satisfies the publication rule"
        counts[status] += 1
        if requirement.mandatory:
            obligation_statuses.append(status)
        assertions.append(
            {
                "credited": credited,
                "reason": reason,
                "requirement_id": requirement.requirement_id,
                "status": status,
            }
        )
    # Satisfaction is measured over OBLIGATIONS. An optional requirement earns no
    # credit-bearing rule (`_design_requirement_rules`), so nothing can ever credit it,
    # and counting it here would report every part carrying one as short of fully
    # satisfied for a reason that is not a shortfall. It still appears in `assertions`
    # and `counts`, so the report says what became of it.
    #
    # `mandatory` is deliberately NOT added to the assertion mapping. `_verify_publication`
    # compares a persisted decision to a freshly recomputed one field by field, and this
    # report is inside that comparison (see the `expected_decision` build). Measured
    # 2026-08-02 across the retained runs: 117 persisted publications, 539 assertions,
    # every one carrying exactly `credited`, `reason`, `requirement_id` and `status`. An
    # extra key would make all 117 fail to recompute. All of them carry only mandatory
    # rules, so scoping the verdict alone leaves them byte-identical.
    report: dict[str, object] = {
        "assertions": assertions,
        "counts": counts,
        "credited_requirement_ids": sorted(satisfied_ids),
        "fully_satisfied": bool(obligation_statuses)
        and all(status == "verified_correct" for status in obligation_statuses),
        "not_verifiable_requirement_ids": sorted(unsupported_ids),
    }
    advisories = {
        *decision.advisory_reasons,
        *(
            f"requirement-not-verifiable:{requirement_id}:no-evidence-method-exists"
            for requirement_id in unsupported_ids
        ),
    }
    annotated = replace(
        decision,
        advisory_reasons=tuple(sorted(advisories)),
        unverified_requirement_ids=tuple(
            sorted({*decision.unverified_requirement_ids, *unsupported_ids})
        ),
        manifest_hash=_hash_json(
            {
                "publication_gate_manifest_hash": decision.manifest_hash,
                "requirement_evidence": report,
            }
        ),
    )
    return annotated, report


def _hash_mapping(value: object, *, field_name: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise WorkspaceError(f"{field_name} must be an object")
    result: dict[str, str] = {}
    for key, item in value.items():
        key_value = _identifier(key, field_name=f"{field_name} key")
        result[key_value] = _sha(item, field_name=f"{field_name}.{key_value}")
    return dict(sorted(result.items()))


def _portable_segment(value: str, *, field_name: str) -> str:
    if not _PORTABLE_SEGMENT.fullmatch(value) or value.endswith("."):
        raise WorkspaceError(f"{field_name} contains an unsafe path segment")
    if value.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
        raise WorkspaceError(f"{field_name} contains a reserved path segment")
    return value


def _portable_relative_path(
    value: object,
    *,
    field_name: str,
    allow_source_prefix: bool = False,
) -> str:
    if not isinstance(value, str) or not value or len(value) > 512 or "\x00" in value:
        raise WorkspaceError(f"{field_name} is invalid")
    if "\\" in value:
        raise WorkspaceError(f"{field_name} must use portable forward slashes")
    candidate = PurePosixPath(value)
    if candidate.is_absolute() or value.startswith("/") or any(
        part in {"", ".", ".."} for part in value.split("/")
    ):
        raise WorkspaceError(f"{field_name} contains traversal or is not relative")
    parts = list(candidate.parts)
    if allow_source_prefix and parts and parts[0] == "source":
        parts.pop(0)
    if not parts:
        raise WorkspaceError(f"{field_name} does not name a file")
    for part in parts:
        _portable_segment(part, field_name=field_name)
    return "/".join(parts)


def _source_path(value: object, *, field_name: str) -> str:
    relative = _portable_relative_path(
        value,
        field_name=field_name,
        allow_source_prefix=True,
    )
    first = relative.split("/", 1)[0]
    if first not in _SOURCE_MODULES:
        raise WorkspaceError(
            f"{field_name} must be inside one of the governed source module directories"
        )
    return f"source/{relative}"


def _enum_member(enum_type: type[Enum], value: object, *, field_name: str) -> Any:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise WorkspaceError(f"{field_name} has an unsupported value") from exc


@dataclass(frozen=True, slots=True)
class WorkspaceManifest(Mapping[str, object]):
    """Strict public view of ``workspace.json``."""

    schema: str
    schema_version: int
    workspace_id: str
    project_id: str
    created_at: str
    last_modified_at: str
    parent_workspace_id: str | None
    design_state: Mapping[str, object]
    design_state_sha256: str
    toolchain: Mapping[str, object]
    toolchain_sha256: str
    prompt_versions: Mapping[str, object]
    prompt_versions_sha256: str
    model_routes: Mapping[str, object]
    model_routes_sha256: str
    accepted_source_revision: str | None
    source_revision_count: int
    evidence_count: int
    checkpoint_count: int
    reproducibility_status: str
    publication_status: str
    root_content_hash: str

    _FIELDS: ClassVar[tuple[str, ...]] = (
        "schema",
        "schema_version",
        "workspace_id",
        "project_id",
        "created_at",
        "last_modified_at",
        "parent_workspace_id",
        "design_state",
        "design_state_sha256",
        "toolchain",
        "toolchain_sha256",
        "prompt_versions",
        "prompt_versions_sha256",
        "model_routes",
        "model_routes_sha256",
        "accepted_source_revision",
        "source_revision_count",
        "evidence_count",
        "checkpoint_count",
        "reproducibility_status",
        "publication_status",
        "root_content_hash",
    )

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "workspace_id": self.workspace_id,
            "project_id": self.project_id,
            "created_at": self.created_at,
            "last_modified_at": self.last_modified_at,
            "parent_workspace_id": self.parent_workspace_id,
            "design_state": _normalize_json(self.design_state),
            "design_state_sha256": self.design_state_sha256,
            "toolchain": _normalize_json(self.toolchain),
            "toolchain_sha256": self.toolchain_sha256,
            "prompt_versions": _normalize_json(self.prompt_versions),
            "prompt_versions_sha256": self.prompt_versions_sha256,
            "model_routes": _normalize_json(self.model_routes),
            "model_routes_sha256": self.model_routes_sha256,
            "accepted_source_revision": self.accepted_source_revision,
            "source_revision_count": self.source_revision_count,
            "evidence_count": self.evidence_count,
            "checkpoint_count": self.checkpoint_count,
            "reproducibility_status": self.reproducibility_status,
            "publication_status": self.publication_status,
            "root_content_hash": self.root_content_hash,
        }

    def __getitem__(self, key: str) -> object:
        if key not in self._FIELDS:
            raise KeyError(key)
        return self.to_mapping()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._FIELDS)

    def __len__(self) -> int:
        return len(self._FIELDS)


def _manifest_from_mapping(value: object) -> WorkspaceManifest:
    body = _exact_keys(value, set(WorkspaceManifest._FIELDS), label="workspace manifest")
    if body["schema"] != WORKSPACE_SCHEMA or body["schema_version"] != SCHEMA_VERSION:
        raise WorkspaceError("workspace schema is unsupported")
    workspace_id = _identifier(body["workspace_id"], field_name="workspace_id")
    project_id = _identifier(body["project_id"], field_name="project_id")
    created_at = _timestamp_value(body["created_at"], field_name="created_at")
    last_modified_at = _timestamp_value(body["last_modified_at"], field_name="last_modified_at")
    if _timestamp_datetime(last_modified_at) < _timestamp_datetime(created_at):
        raise WorkspaceError("last_modified_at must not precede created_at")
    parent_workspace_id = _optional_identifier(
        body["parent_workspace_id"],
        field_name="parent_workspace_id",
    )
    mappings: dict[str, dict[str, object]] = {}
    for field_name in ("design_state", "toolchain", "prompt_versions", "model_routes"):
        item = _normalize_json(body[field_name], field_name=field_name)
        if not isinstance(item, dict):
            raise WorkspaceError(f"{field_name} must be a JSON object")
        mappings[field_name] = item
        expected_hash = _sha(body[f"{field_name}_sha256"], field_name=f"{field_name}_sha256")
        if _hash_json(item) != expected_hash:
            raise WorkspaceError(f"{field_name} hash does not match its content")
    accepted = _optional_identifier(
        body["accepted_source_revision"],
        field_name="accepted_source_revision",
    )

    counts: dict[str, int] = {}
    for field_name in ("source_revision_count", "evidence_count", "checkpoint_count"):
        item = body[field_name]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise WorkspaceError(f"{field_name} is invalid")
        counts[field_name] = item
    reproducibility = body["reproducibility_status"]
    if reproducibility not in {"unverified", "reproducible", "nondeterministic", "blocked"}:
        raise WorkspaceError("reproducibility_status is unsupported")
    publication = body["publication_status"]
    if publication not in {
        "draft",
        "conceptual",
        "preliminary",
        "analysis_pending",
        "manufacturing_review_required",
        "verified_for_stated_requirements",
        "released",
    }:
        raise WorkspaceError("publication_status is unsupported")
    root_hash = _sha(body["root_content_hash"], field_name="root_content_hash")
    return WorkspaceManifest(
        schema=WORKSPACE_SCHEMA,
        schema_version=SCHEMA_VERSION,
        workspace_id=workspace_id,
        project_id=project_id,
        created_at=created_at,
        last_modified_at=last_modified_at,
        parent_workspace_id=parent_workspace_id,
        design_state=mappings["design_state"],
        design_state_sha256=_hash_json(mappings["design_state"]),
        toolchain=mappings["toolchain"],
        toolchain_sha256=_hash_json(mappings["toolchain"]),
        prompt_versions=mappings["prompt_versions"],
        prompt_versions_sha256=_hash_json(mappings["prompt_versions"]),
        model_routes=mappings["model_routes"],
        model_routes_sha256=_hash_json(mappings["model_routes"]),
        accepted_source_revision=accepted,
        source_revision_count=counts["source_revision_count"],
        evidence_count=counts["evidence_count"],
        checkpoint_count=counts["checkpoint_count"],
        reproducibility_status=reproducibility,
        publication_status=publication,
        root_content_hash=root_hash,
    )


@dataclass(frozen=True, slots=True)
class SourceCandidateMetadata:
    """Governed inputs and outcomes attached to a generated source candidate."""

    prompt_identity: str
    prompt_version: str
    model_identity: str
    purpose: str
    source_policy: ValidationOutcome
    compile: ValidationOutcome
    execution: ValidationOutcome
    tests: ValidationOutcome
    artifacts: ValidationOutcome
    evidence: ValidationOutcome
    diagnostics: tuple[str, ...] = ()
    requirements_expected_to_change: tuple[str, ...] = ()
    preserve_requirements: tuple[str, ...] = ()
    artifact_hashes: Mapping[str, str] = field(default_factory=dict)
    failure_classification: str | None = None
    cancelled: bool = False
    parent_revision_id: str | None = None
    base_accepted_revision: str | None = None
    timestamp: str | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "prompt_identity",
            "prompt_version",
            "model_identity",
            "purpose",
        ):
            _text(getattr(self, field_name), field_name=field_name)
        for field_name in (
            "source_policy",
            "compile",
            "execution",
            "tests",
            "artifacts",
            "evidence",
        ):
            object.__setattr__(
                self,
                field_name,
                _enum_member(
                    ValidationOutcome,
                    getattr(self, field_name),
                    field_name=field_name,
                ),
            )
        for field_name in (
            "diagnostics",
            "requirements_expected_to_change",
            "preserve_requirements",
        ):
            object.__setattr__(
                self,
                field_name,
                _string_sequence(getattr(self, field_name), field_name=field_name),
            )
        object.__setattr__(
            self,
            "artifact_hashes",
            _hash_mapping(self.artifact_hashes, field_name="artifact_hashes"),
        )
        if self.failure_classification is not None:
            _text(self.failure_classification, field_name="failure_classification")
        if not isinstance(self.cancelled, bool):
            raise WorkspaceError("cancelled must be a boolean")
        _optional_identifier(self.parent_revision_id, field_name="parent_revision_id")
        _optional_identifier(
            self.base_accepted_revision,
            field_name="base_accepted_revision",
        )
        if self.timestamp is not None:
            _timestamp_value(self.timestamp, field_name="timestamp")

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> SourceCandidateMetadata:
        allowed = {
            "prompt_identity",
            "prompt_version",
            "model_identity",
            "purpose",
            "source_policy",
            "compile",
            "execution",
            "tests",
            "artifacts",
            "evidence",
            "diagnostics",
            "requirements_expected_to_change",
            "preserve_requirements",
            "artifact_hashes",
            "failure_classification",
            "cancelled",
            "parent_revision_id",
            "base_accepted_revision",
            "timestamp",
        }
        required = {
            "prompt_identity",
            "prompt_version",
            "model_identity",
            "purpose",
            "source_policy",
            "compile",
            "execution",
            "tests",
            "artifacts",
            "evidence",
        }
        if set(value) - allowed or not required <= set(value):
            raise WorkspaceError("source candidate metadata has an invalid shape")
        return cls(
            prompt_identity=value["prompt_identity"],  # type: ignore[arg-type]
            prompt_version=value["prompt_version"],  # type: ignore[arg-type]
            model_identity=value["model_identity"],  # type: ignore[arg-type]
            purpose=value["purpose"],  # type: ignore[arg-type]
            source_policy=value["source_policy"],  # type: ignore[arg-type]
            compile=value["compile"],  # type: ignore[arg-type]
            execution=value["execution"],  # type: ignore[arg-type]
            tests=value["tests"],  # type: ignore[arg-type]
            artifacts=value["artifacts"],  # type: ignore[arg-type]
            evidence=value["evidence"],  # type: ignore[arg-type]
            diagnostics=value.get("diagnostics", ()),  # type: ignore[arg-type]
            requirements_expected_to_change=value.get(
                "requirements_expected_to_change", ()
            ),  # type: ignore[arg-type]
            preserve_requirements=value.get("preserve_requirements", ()),  # type: ignore[arg-type]
            artifact_hashes=value.get("artifact_hashes", {}),  # type: ignore[arg-type]
            failure_classification=value.get("failure_classification"),  # type: ignore[arg-type]
            cancelled=value.get("cancelled", False),  # type: ignore[arg-type]
            parent_revision_id=value.get("parent_revision_id"),  # type: ignore[arg-type]
            base_accepted_revision=value.get("base_accepted_revision"),  # type: ignore[arg-type]
            timestamp=value.get("timestamp"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True)
class SourceRevision:
    """Persisted source snapshot and complete generation lineage record."""

    revision_id: str
    parent_revision_id: str | None
    base_accepted_revision: str | None
    source_content_hash: str
    changed_file_hashes: Mapping[str, str | None]
    full_file_hashes: Mapping[str, str]
    prompt_identity: str
    prompt_version: str
    model_identity: str
    purpose: str
    diagnostics: tuple[str, ...]
    requirements_expected_to_change: tuple[str, ...]
    preserve_requirements: tuple[str, ...]
    outcomes: Mapping[str, str]
    artifact_hashes: Mapping[str, str]
    failure_classification: str | None
    timestamp: str
    cancelled: bool
    disposition: CandidateDisposition
    accepted_at: str | None = None
    acceptance_ordinal: int | None = None
    accepted_evidence_ids: tuple[str, ...] = ()
    schema: str = SOURCE_REVISION_SCHEMA

    _FIELDS: ClassVar[tuple[str, ...]] = (
        "schema",
        "revision_id",
        "parent_revision_id",
        "base_accepted_revision",
        "source_content_hash",
        "changed_file_hashes",
        "full_file_hashes",
        "prompt_identity",
        "prompt_version",
        "model_identity",
        "purpose",
        "diagnostics",
        "requirements_expected_to_change",
        "preserve_requirements",
        "outcomes",
        "artifact_hashes",
        "failure_classification",
        "timestamp",
        "cancelled",
        "disposition",
        "accepted_at",
        "acceptance_ordinal",
        "accepted_evidence_ids",
    )

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "revision_id": self.revision_id,
            "parent_revision_id": self.parent_revision_id,
            "base_accepted_revision": self.base_accepted_revision,
            "source_content_hash": self.source_content_hash,
            "changed_file_hashes": dict(sorted(self.changed_file_hashes.items())),
            "full_file_hashes": dict(sorted(self.full_file_hashes.items())),
            "prompt_identity": self.prompt_identity,
            "prompt_version": self.prompt_version,
            "model_identity": self.model_identity,
            "purpose": self.purpose,
            "diagnostics": list(self.diagnostics),
            "requirements_expected_to_change": list(self.requirements_expected_to_change),
            "preserve_requirements": list(self.preserve_requirements),
            "outcomes": dict(sorted(self.outcomes.items())),
            "artifact_hashes": dict(sorted(self.artifact_hashes.items())),
            "failure_classification": self.failure_classification,
            "timestamp": self.timestamp,
            "cancelled": self.cancelled,
            "disposition": self.disposition.value,
            "accepted_at": self.accepted_at,
            "acceptance_ordinal": self.acceptance_ordinal,
            "accepted_evidence_ids": list(self.accepted_evidence_ids),
        }


def _source_revision_seed(revision: SourceRevision) -> dict[str, object]:
    return {
        "schema": SOURCE_REVISION_SCHEMA,
        "parent_revision_id": revision.parent_revision_id,
        "base_accepted_revision": revision.base_accepted_revision,
        "source_content_hash": revision.source_content_hash,
        "changed_file_hashes": dict(sorted(revision.changed_file_hashes.items())),
        "prompt_identity": revision.prompt_identity,
        "prompt_version": revision.prompt_version,
        "model_identity": revision.model_identity,
        "purpose": revision.purpose,
        "diagnostics": list(revision.diagnostics),
        "requirements_expected_to_change": list(revision.requirements_expected_to_change),
        "preserve_requirements": list(revision.preserve_requirements),
        "outcomes": dict(sorted(revision.outcomes.items())),
        "artifact_hashes": dict(sorted(revision.artifact_hashes.items())),
        "failure_classification": revision.failure_classification,
        "timestamp": revision.timestamp,
        "cancelled": revision.cancelled,
    }


def _revision_from_mapping(value: object) -> SourceRevision:
    body = _exact_keys(value, set(SourceRevision._FIELDS), label="source revision")
    if body["schema"] != SOURCE_REVISION_SCHEMA:
        raise WorkspaceError("source revision schema is unsupported")
    revision_id = _identifier(body["revision_id"], field_name="revision_id")
    parent = _optional_identifier(body["parent_revision_id"], field_name="parent_revision_id")
    base = _optional_identifier(
        body["base_accepted_revision"],
        field_name="base_accepted_revision",
    )
    changed_value = body["changed_file_hashes"]
    if not isinstance(changed_value, dict):
        raise WorkspaceError("changed_file_hashes must be an object")
    changed: dict[str, str | None] = {}
    folded_paths: set[str] = set()
    for path, digest in changed_value.items():
        logical_path = _source_path(path, field_name="changed_file_hashes path")
        if logical_path != path or logical_path.casefold() in folded_paths:
            raise WorkspaceError("changed_file_hashes contains a duplicate or noncanonical path")
        folded_paths.add(logical_path.casefold())
        changed[logical_path] = (
            None
            if digest is None
            else _sha(digest, field_name=f"changed_file_hashes.{logical_path}")
        )
    full_value = body["full_file_hashes"]
    if not isinstance(full_value, dict):
        raise WorkspaceError("full_file_hashes must be an object")
    full: dict[str, str] = {}
    folded_paths.clear()
    for path, digest in full_value.items():
        logical_path = _source_path(path, field_name="full_file_hashes path")
        if logical_path != path or logical_path.casefold() in folded_paths:
            raise WorkspaceError("full_file_hashes contains a duplicate or noncanonical path")
        folded_paths.add(logical_path.casefold())
        full[logical_path] = _sha(digest, field_name=f"full_file_hashes.{logical_path}")
    source_hash = _sha(body["source_content_hash"], field_name="source_content_hash")
    if _hash_json(dict(sorted(full.items()))) != source_hash:
        raise WorkspaceError("source content hash does not match the full file index")
    outcomes_value = body["outcomes"]
    expected_outcomes = {
        "source_policy",
        "compile",
        "execution",
        "tests",
        "artifacts",
        "evidence",
    }
    outcomes_body = _exact_keys(outcomes_value, expected_outcomes, label="candidate outcomes")
    outcomes = {
        key: _enum_member(
            ValidationOutcome,
            outcomes_body[key],
            field_name=f"outcomes.{key}",
        ).value
        for key in sorted(expected_outcomes)
    }
    failure = body["failure_classification"]
    if failure is not None:
        failure = _text(failure, field_name="failure_classification")
    cancelled = body["cancelled"]
    if not isinstance(cancelled, bool):
        raise WorkspaceError("candidate cancellation state is invalid")
    disposition = _enum_member(
        CandidateDisposition,
        body["disposition"],
        field_name="candidate disposition",
    )
    accepted_at = body["accepted_at"]
    if accepted_at is not None:
        accepted_at = _timestamp_value(accepted_at, field_name="accepted_at")
    ordinal = body["acceptance_ordinal"]
    if ordinal is not None and (
        isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1
    ):
        raise WorkspaceError("acceptance_ordinal is invalid")
    accepted_evidence = _string_sequence(
        body["accepted_evidence_ids"],
        field_name="accepted_evidence_ids",
    )
    revision = SourceRevision(
        revision_id=revision_id,
        parent_revision_id=parent,
        base_accepted_revision=base,
        source_content_hash=source_hash,
        changed_file_hashes=dict(sorted(changed.items())),
        full_file_hashes=dict(sorted(full.items())),
        prompt_identity=_text(body["prompt_identity"], field_name="prompt_identity"),
        prompt_version=_text(body["prompt_version"], field_name="prompt_version"),
        model_identity=_text(body["model_identity"], field_name="model_identity"),
        purpose=_text(body["purpose"], field_name="purpose"),
        diagnostics=_string_sequence(body["diagnostics"], field_name="diagnostics"),
        requirements_expected_to_change=_string_sequence(
            body["requirements_expected_to_change"],
            field_name="requirements_expected_to_change",
        ),
        preserve_requirements=_string_sequence(
            body["preserve_requirements"],
            field_name="preserve_requirements",
        ),
        outcomes=outcomes,
        artifact_hashes=_hash_mapping(body["artifact_hashes"], field_name="artifact_hashes"),
        failure_classification=failure,
        timestamp=_timestamp_value(body["timestamp"], field_name="candidate timestamp"),
        cancelled=cancelled,
        disposition=disposition,
        accepted_at=accepted_at,
        acceptance_ordinal=ordinal,
        accepted_evidence_ids=accepted_evidence,
    )
    expected_id = f"revision-{_hash_json(_source_revision_seed(revision))[:24]}"
    if expected_id != revision.revision_id:
        raise WorkspaceError("source revision identifier is not bound to its immutable record")
    if (accepted_at is None) != (ordinal is None):
        raise WorkspaceError("source revision acceptance metadata is incomplete")
    if accepted_at is None and accepted_evidence:
        raise WorkspaceError("unaccepted source revision cannot bind acceptance evidence")
    if disposition in {CandidateDisposition.ACCEPTED, CandidateDisposition.SUPERSEDED}:
        if accepted_at is None:
            raise WorkspaceError("accepted source history is missing acceptance metadata")
        if not accepted_evidence:
            raise WorkspaceError("accepted source history is missing acceptance evidence")
        if _timestamp_datetime(accepted_at) < _timestamp_datetime(revision.timestamp):
            raise WorkspaceError("source acceptance predates its candidate")
    elif accepted_at is not None:
        raise WorkspaceError("unaccepted source disposition has acceptance metadata")
    return revision


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    """Immutable evidence bound to requirements and one source revision."""

    evidence_type: str
    producer: str
    tool: str
    tool_version: str
    method: str
    requirement_ids: tuple[str, ...]
    revision_id: str
    status: EvidenceStatus
    input_hashes: Mapping[str, str] = field(default_factory=dict)
    output_hashes: Mapping[str, str] = field(default_factory=dict)
    units: str | None = None
    limitations: tuple[str, ...] = ()
    human_reviewed: bool = False
    payload: Mapping[str, object] = field(default_factory=dict)
    timestamp: str | None = None
    evidence_id: str | None = None
    schema: str = EVIDENCE_SCHEMA

    _FIELDS: ClassVar[tuple[str, ...]] = (
        "schema",
        "evidence_id",
        "evidence_type",
        "producer",
        "tool",
        "tool_version",
        "input_hashes",
        "output_hashes",
        "units",
        "method",
        "timestamp",
        "requirement_ids",
        "revision_id",
        "status",
        "limitations",
        "human_reviewed",
        "payload",
    )

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "evidence_id": self.evidence_id,
            "evidence_type": self.evidence_type,
            "producer": self.producer,
            "tool": self.tool,
            "tool_version": self.tool_version,
            "input_hashes": dict(sorted(self.input_hashes.items())),
            "output_hashes": dict(sorted(self.output_hashes.items())),
            "units": self.units,
            "method": self.method,
            "timestamp": self.timestamp,
            "requirement_ids": list(self.requirement_ids),
            "revision_id": self.revision_id,
            "status": self.status.value,
            "limitations": list(self.limitations),
            "human_reviewed": self.human_reviewed,
            "payload": _normalize_json(self.payload),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> EvidenceRecord:
        allowed = set(cls._FIELDS)
        required = {
            "evidence_type",
            "producer",
            "tool",
            "tool_version",
            "method",
            "requirement_ids",
            "revision_id",
            "status",
        }
        if set(value) - allowed or not required <= set(value):
            raise WorkspaceError("evidence record has an invalid shape")
        return cls(
            evidence_type=value["evidence_type"],  # type: ignore[arg-type]
            producer=value["producer"],  # type: ignore[arg-type]
            tool=value["tool"],  # type: ignore[arg-type]
            tool_version=value["tool_version"],  # type: ignore[arg-type]
            method=value["method"],  # type: ignore[arg-type]
            requirement_ids=value["requirement_ids"],  # type: ignore[arg-type]
            revision_id=value["revision_id"],  # type: ignore[arg-type]
            status=value["status"],  # type: ignore[arg-type]
            input_hashes=value.get("input_hashes", {}),  # type: ignore[arg-type]
            output_hashes=value.get("output_hashes", {}),  # type: ignore[arg-type]
            units=value.get("units"),  # type: ignore[arg-type]
            limitations=value.get("limitations", ()),  # type: ignore[arg-type]
            human_reviewed=value.get("human_reviewed", False),  # type: ignore[arg-type]
            payload=value.get("payload", {}),  # type: ignore[arg-type]
            timestamp=value.get("timestamp"),  # type: ignore[arg-type]
            evidence_id=value.get("evidence_id"),  # type: ignore[arg-type]
            schema=value.get("schema", EVIDENCE_SCHEMA),  # type: ignore[arg-type]
        )


def _normalize_evidence(record: EvidenceRecord, *, timestamp: str | None = None) -> EvidenceRecord:
    if record.schema != EVIDENCE_SCHEMA:
        raise WorkspaceError("evidence schema is unsupported")
    for field_name in ("evidence_type", "producer", "tool", "tool_version", "method"):
        _text(getattr(record, field_name), field_name=field_name)
    requirements = _string_sequence(
        record.requirement_ids,
        field_name="requirement_ids",
        require_nonempty=True,
    )
    revision_id = _identifier(record.revision_id, field_name="evidence revision_id")
    status = _enum_member(EvidenceStatus, record.status, field_name="evidence status")
    input_hashes = _hash_mapping(record.input_hashes, field_name="input_hashes")
    output_hashes = _hash_mapping(record.output_hashes, field_name="output_hashes")
    if status is EvidenceStatus.PASS and not output_hashes:
        raise WorkspaceError("passing evidence must bind at least one output hash")
    if record.units is not None:
        _text(record.units, field_name="units")
    limitations = _string_sequence(record.limitations, field_name="limitations")
    if not isinstance(record.human_reviewed, bool):
        raise WorkspaceError("human_reviewed must be a boolean")
    payload = _normalize_json(record.payload, field_name="evidence payload")
    if not isinstance(payload, dict):
        raise WorkspaceError("evidence payload must be an object")
    time_value = _timestamp_value(
        timestamp or record.timestamp or _now(),
        field_name="evidence timestamp",
    )
    normalized = EvidenceRecord(
        evidence_type=record.evidence_type,
        producer=record.producer,
        tool=record.tool,
        tool_version=record.tool_version,
        method=record.method,
        requirement_ids=requirements,
        revision_id=revision_id,
        status=status,
        input_hashes=input_hashes,
        output_hashes=output_hashes,
        units=record.units,
        limitations=limitations,
        human_reviewed=record.human_reviewed,
        payload=payload,
        timestamp=time_value,
        evidence_id=None,
    )
    seed = normalized.to_mapping()
    seed.pop("evidence_id")
    evidence_id = f"evidence-{_hash_json(seed)[:24]}"
    if record.evidence_id is not None and record.evidence_id != evidence_id:
        raise WorkspaceError("evidence identifier is not bound to its immutable content")
    return replace(normalized, evidence_id=evidence_id)


def _evidence_from_stored_mapping(value: object) -> EvidenceRecord:
    body = _exact_keys(value, set(EvidenceRecord._FIELDS), label="stored evidence")
    record = EvidenceRecord.from_mapping(body)
    if record.evidence_id is None or record.timestamp is None:
        raise WorkspaceError("stored evidence is missing identity or timestamp")
    return _normalize_evidence(record, timestamp=record.timestamp)


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    """Portable metadata for one governed artifact whose bytes live in the workspace."""

    artifact_id: str
    artifact_type: str
    media_type: str
    sha256: str
    size_bytes: int
    content_path: str
    metadata: Mapping[str, object] = field(default_factory=dict)
    schema: str = ARTIFACT_SCHEMA

    _FIELDS: ClassVar[tuple[str, ...]] = (
        "schema",
        "artifact_id",
        "artifact_type",
        "media_type",
        "sha256",
        "size_bytes",
        "content_path",
        "metadata",
    )

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "artifact_id": self.artifact_id,
            "artifact_type": self.artifact_type,
            "media_type": self.media_type,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "content_path": self.content_path,
            "metadata": _normalize_json(self.metadata),
        }


def _artifact_from_mapping(value: object) -> ArtifactRecord:
    body = _exact_keys(value, set(ArtifactRecord._FIELDS), label="artifact record")
    if body["schema"] != ARTIFACT_SCHEMA:
        raise WorkspaceError("artifact schema is unsupported")
    artifact_id = _identifier(body["artifact_id"], field_name="artifact_id")
    artifact_type = _identifier(body["artifact_type"], field_name="artifact_type")
    media_type = _text(body["media_type"], field_name="media_type", limit=255)
    if "/" not in media_type or any(character.isspace() for character in media_type):
        raise WorkspaceError("media_type is invalid")
    digest = _sha(body["sha256"], field_name="artifact sha256")
    size = body["size_bytes"]
    if (
        isinstance(size, bool)
        or not isinstance(size, int)
        or not 0 <= size <= MAX_FILE_BYTES
    ):
        raise WorkspaceError("artifact size is invalid")
    content_path = _portable_relative_path(
        body["content_path"],
        field_name="artifact content_path",
    )
    expected_content_path = f"artifacts/content/{digest}.bin"
    if content_path != expected_content_path:
        raise WorkspaceError("artifact content path is not content-addressed")
    metadata = _normalize_json(body["metadata"], field_name="artifact metadata")
    if not isinstance(metadata, dict):
        raise WorkspaceError("artifact metadata must be an object")
    return ArtifactRecord(
        artifact_id=artifact_id,
        artifact_type=artifact_type,
        media_type=media_type,
        sha256=digest,
        size_bytes=size,
        content_path=content_path,
        metadata=metadata,
    )


@dataclass(frozen=True, slots=True)
class CheckpointRecord:
    """Resumable execution state bound to the workspace head and source revision."""

    completed_nodes: tuple[str, ...] = ()
    source_revision_id: str | None = None
    artifact_hashes: Mapping[str, str] = field(default_factory=dict)
    cache_state: Mapping[str, object] = field(default_factory=dict)
    pending_nodes: tuple[str, ...] = ()
    blocked_nodes: tuple[str, ...] = ()
    open_diagnostics: tuple[str, ...] = ()
    remaining_budgets: Mapping[str, int] = field(default_factory=dict)
    requirement_status: Mapping[str, str] = field(default_factory=dict)
    plugin_registrations: tuple[Mapping[str, object], ...] = ()
    cancelled: bool = False
    accepted_source_revision: str | None = None
    timestamp: str | None = None
    checkpoint_id: str | None = None
    schema: str = CHECKPOINT_SCHEMA

    _FIELDS: ClassVar[tuple[str, ...]] = (
        "schema",
        "checkpoint_id",
        "timestamp",
        "accepted_source_revision",
        "source_revision_id",
        "completed_nodes",
        "artifact_hashes",
        "cache_state",
        "pending_nodes",
        "blocked_nodes",
        "open_diagnostics",
        "remaining_budgets",
        "requirement_status",
        "plugin_registrations",
        "cancelled",
    )

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "checkpoint_id": self.checkpoint_id,
            "timestamp": self.timestamp,
            "accepted_source_revision": self.accepted_source_revision,
            "source_revision_id": self.source_revision_id,
            "completed_nodes": list(self.completed_nodes),
            "artifact_hashes": dict(sorted(self.artifact_hashes.items())),
            "cache_state": _normalize_json(self.cache_state),
            "pending_nodes": list(self.pending_nodes),
            "blocked_nodes": list(self.blocked_nodes),
            "open_diagnostics": list(self.open_diagnostics),
            "remaining_budgets": dict(sorted(self.remaining_budgets.items())),
            "requirement_status": dict(sorted(self.requirement_status.items())),
            "plugin_registrations": [
                _normalize_json(registration) for registration in self.plugin_registrations
            ],
            "cancelled": self.cancelled,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> CheckpointRecord:
        if not isinstance(value, Mapping):
            raise WorkspaceError("checkpoint record must be an object")
        if set(value) - set(cls._FIELDS):
            raise WorkspaceError("checkpoint record has an invalid shape")
        return cls(
            completed_nodes=value.get("completed_nodes", ()),  # type: ignore[arg-type]
            source_revision_id=value.get("source_revision_id"),  # type: ignore[arg-type]
            artifact_hashes=value.get("artifact_hashes", {}),  # type: ignore[arg-type]
            cache_state=value.get("cache_state", {}),  # type: ignore[arg-type]
            pending_nodes=value.get("pending_nodes", ()),  # type: ignore[arg-type]
            blocked_nodes=value.get("blocked_nodes", ()),  # type: ignore[arg-type]
            open_diagnostics=value.get("open_diagnostics", ()),  # type: ignore[arg-type]
            remaining_budgets=value.get("remaining_budgets", {}),  # type: ignore[arg-type]
            requirement_status=value.get("requirement_status", {}),  # type: ignore[arg-type]
            plugin_registrations=value.get("plugin_registrations", ()),  # type: ignore[arg-type]
            cancelled=value.get("cancelled", False),  # type: ignore[arg-type]
            accepted_source_revision=value.get("accepted_source_revision"),  # type: ignore[arg-type]
            timestamp=value.get("timestamp"),  # type: ignore[arg-type]
            checkpoint_id=value.get("checkpoint_id"),  # type: ignore[arg-type]
            schema=value.get("schema", CHECKPOINT_SCHEMA),  # type: ignore[arg-type]
        )


def _normalize_checkpoint(
    record: CheckpointRecord,
    *,
    accepted_source_revision: str | None,
    timestamp: str | None = None,
) -> CheckpointRecord:
    if record.schema != CHECKPOINT_SCHEMA:
        raise WorkspaceError("checkpoint schema is unsupported")
    completed = _string_sequence(record.completed_nodes, field_name="completed_nodes")
    pending = _string_sequence(record.pending_nodes, field_name="pending_nodes")
    blocked = _string_sequence(record.blocked_nodes, field_name="blocked_nodes")
    if set(completed) & (set(pending) | set(blocked)) or set(pending) & set(blocked):
        raise WorkspaceError("checkpoint node states overlap")
    diagnostics = _string_sequence(record.open_diagnostics, field_name="open_diagnostics")
    source_revision = _optional_identifier(
        record.source_revision_id,
        field_name="checkpoint source_revision_id",
    )
    if (
        record.accepted_source_revision is not None
        and record.accepted_source_revision != accepted_source_revision
    ):
        raise WorkspaceError("checkpoint accepted source head is stale")
    artifacts = _hash_mapping(record.artifact_hashes, field_name="checkpoint artifact_hashes")
    cache_state = _normalize_json(record.cache_state, field_name="checkpoint cache_state")
    if not isinstance(cache_state, dict):
        raise WorkspaceError("checkpoint cache_state must be an object")
    if not isinstance(record.remaining_budgets, Mapping):
        raise WorkspaceError("remaining_budgets must be an object")
    budgets: dict[str, int] = {}
    for key, value in record.remaining_budgets.items():
        key_value = _identifier(key, field_name="remaining budget key")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise WorkspaceError("remaining budget values must be non-negative integers")
        budgets[key_value] = value
    if not isinstance(record.requirement_status, Mapping):
        raise WorkspaceError("requirement_status must be an object")
    requirement_status: dict[str, str] = {}
    for key, value in record.requirement_status.items():
        key_value = _identifier(key, field_name="requirement status key")
        requirement_status[key_value] = _text(
            value,
            field_name=f"requirement_status.{key_value}",
        )
    if not isinstance(record.plugin_registrations, (list, tuple)):
        raise WorkspaceError("plugin_registrations must be a sequence")
    registrations: list[Mapping[str, object]] = []
    registration_ids: set[str] = set()
    for index, registration in enumerate(record.plugin_registrations):
        normalized = _normalize_json(
            registration,
            field_name=f"plugin_registrations[{index}]",
        )
        if not isinstance(normalized, dict):
            raise WorkspaceError("plugin registrations must be objects")
        required_registration_fields = {
            "plugin_id",
            "content_hash",
            "scope",
        }
        allowed_registration_fields = required_registration_fields | {
            "version",
            "sdk_version",
            "revoked",
        }
        if (
            not required_registration_fields <= set(normalized)
            or set(normalized) - allowed_registration_fields
        ):
            raise WorkspaceError("plugin registration has an invalid shape")
        plugin_id = _identifier(
            normalized["plugin_id"],
            field_name=f"plugin_registrations[{index}].plugin_id",
        )
        if plugin_id in registration_ids:
            raise WorkspaceError("plugin registrations contain a duplicate plugin")
        registration_ids.add(plugin_id)
        content_hash = _sha(
            normalized["content_hash"],
            field_name=f"plugin_registrations[{index}].content_hash",
        )
        scope = normalized["scope"]
        if scope not in {"workspace", "project"}:
            raise WorkspaceError("plugin registration scope is unsupported")
        normalized_registration: dict[str, object] = {
            "plugin_id": plugin_id,
            "content_hash": content_hash,
            "scope": scope,
        }
        for field_name in ("version", "sdk_version"):
            if field_name in normalized:
                normalized_registration[field_name] = _text(
                    normalized[field_name],
                    field_name=f"plugin_registrations[{index}].{field_name}",
                    limit=128,
                )
        if "revoked" in normalized:
            revoked = normalized["revoked"]
            if not isinstance(revoked, bool):
                raise WorkspaceError("plugin registration revoked must be a boolean")
            normalized_registration["revoked"] = revoked
        registrations.append(normalized_registration)
    if not isinstance(record.cancelled, bool):
        raise WorkspaceError("checkpoint cancelled must be a boolean")
    time_value = _timestamp_value(
        timestamp or record.timestamp or _now(),
        field_name="checkpoint timestamp",
    )
    normalized_record = CheckpointRecord(
        completed_nodes=completed,
        source_revision_id=source_revision,
        artifact_hashes=artifacts,
        cache_state=cache_state,
        pending_nodes=pending,
        blocked_nodes=blocked,
        open_diagnostics=diagnostics,
        remaining_budgets=dict(sorted(budgets.items())),
        requirement_status=dict(sorted(requirement_status.items())),
        plugin_registrations=tuple(registrations),
        cancelled=record.cancelled,
        accepted_source_revision=accepted_source_revision,
        timestamp=time_value,
        checkpoint_id=None,
    )
    seed = normalized_record.to_mapping()
    seed.pop("checkpoint_id")
    checkpoint_id = f"checkpoint-{_hash_json(seed)[:24]}"
    if record.checkpoint_id is not None and record.checkpoint_id != checkpoint_id:
        raise WorkspaceError("checkpoint identifier is not bound to its immutable content")
    return replace(normalized_record, checkpoint_id=checkpoint_id)


def _checkpoint_from_stored_mapping(value: object) -> CheckpointRecord:
    body = _exact_keys(value, set(CheckpointRecord._FIELDS), label="stored checkpoint")
    record = CheckpointRecord.from_mapping(body)
    if record.checkpoint_id is None or record.timestamp is None:
        raise WorkspaceError("stored checkpoint is missing identity or timestamp")
    return _normalize_checkpoint(
        record,
        accepted_source_revision=record.accepted_source_revision,
        timestamp=record.timestamp,
    )


_DIRECTORIES = (
    "requirements",
    "design",
    "parameters",
    "source",
    "source/workspace",
    "source/parts",
    "source/assemblies",
    "source/analyses",
    "source/calculations",
    "source/manufacturing",
    "source/inspections",
    "source/plugins",
    "source/tests",
    "references",
    "references/step",
    "references/stl",
    "references/dxf",
    "references/meshes",
    "references/drawings",
    "references/material-data",
    "references/supplier-data",
    "builds",
    "candidates",
    "candidates/proposed",
    "candidates/accepted",
    "candidates/failed",
    "candidates/superseded",
    "artifacts",
    "artifacts/content",
    "artifacts/records",
    "artifacts/geometry",
    "artifacts/meshes",
    "artifacts/step",
    "artifacts/stl",
    "artifacts/dxf",
    "artifacts/bom",
    "artifacts/reports",
    "artifacts/renders",
    "artifacts/measurements",
    "artifacts/analyses",
    "evidence",
    "evidence/records",
    "logs",
    "logs/source-policy",
    "logs/compiler",
    "logs/cad-kernel",
    "logs/execution",
    "logs/solver",
    "logs/vision",
    "logs/repair",
    "prompts",
    "prompts/initial-implementation",
    "prompts/compiler-repair",
    "prompts/kernel-repair",
    "prompts/dimensional-repair",
    "prompts/visual-repair",
    "prompts/assembly-repair",
    "prompts/manufacturing-repair",
    "revisions",
    "checkpoints",
    "exports",
    "provenance",
)


def _initial_files(
    design_state: Mapping[str, object],
    prompt_versions: Mapping[str, object],
) -> dict[str, bytes]:
    empty_records = {"records": []}
    requirements = design_state.get("requirements", [])
    if not isinstance(requirements, list):
        requirements = []
    design_graph = design_state.get("design_graph")
    if not isinstance(design_graph, Mapping):
        design_graph = {
            "schema": "lattice.workspace-design-graph/v1",
            "nodes": [],
            "edges": [],
        }
    parameters = design_state.get("parameters", [])
    if not isinstance(parameters, list):
        parameters = []
    configurations = design_state.get("configurations", [])
    if not isinstance(configurations, list):
        configurations = []
    values: dict[str, object] = {
        "requirements/requirements.json": {
            "schema": "lattice.workspace-requirements/v1",
            "requirements": requirements,
        },
        "requirements/coverage.json": {
            "schema": "lattice.workspace-requirement-coverage/v1",
            "coverage": [],
        },
        "requirements/assumptions.json": {
            "schema": "lattice.workspace-assumptions/v1",
            **empty_records,
        },
        "requirements/risks.json": {
            "schema": "lattice.workspace-risks/v1",
            **empty_records,
        },
        "design/design-state.json": design_state,
        "design/design-graph.json": design_graph,
        "design/interfaces.json": {
            "schema": "lattice.workspace-interfaces/v1",
            "interfaces": [],
        },
        "design/configurations.json": {
            "schema": "lattice.workspace-configurations/v1",
            "configurations": configurations,
        },
        "design/verification-plan.json": {
            "schema": "lattice.workspace-verification-plan/v1",
            "methods": [],
        },
        "parameters/schema.json": {
            "schema": "lattice.workspace-parameter-schema/v1",
            "parameters": parameters,
        },
        "parameters/values.json": {
            "schema": "lattice.workspace-parameter-values/v1",
            "values": {},
        },
        "parameters/derived.json": {
            "schema": "lattice.workspace-derived-parameters/v1",
            "values": {},
        },
        "parameters/units.json": {
            "schema": "lattice.workspace-units/v1",
            "canonical_units": {},
        },
        "references/manifest.json": {
            "schema": "lattice.workspace-reference-manifest/v1",
            "references": [],
        },
        "builds/build-manifest.json": {
            "schema": "lattice.workspace-build-manifest/v1",
            "builds": [],
        },
        "builds/dependency-graph.json": {
            "schema": "lattice.workspace-dependency-graph/v1",
            "nodes": [],
            "edges": [],
        },
        "builds/cache-index.json": {
            "schema": "lattice.workspace-cache-index/v1",
            "entries": [],
        },
        "artifacts/artifact-index.json": {
            "schema": ARTIFACT_INDEX_SCHEMA,
            "records": [],
        },
        "evidence/measurements.json": {
            "schema": "lattice.workspace-measurement-evidence/v1",
            **empty_records,
        },
        "evidence/topology.json": {
            "schema": "lattice.workspace-topology-evidence/v1",
            **empty_records,
        },
        "evidence/visual-inspection.json": {
            "schema": "lattice.workspace-visual-evidence/v1",
            **empty_records,
        },
        "evidence/interference.json": {
            "schema": "lattice.workspace-interference-evidence/v1",
            **empty_records,
        },
        "evidence/manufacturing.json": {
            "schema": "lattice.workspace-manufacturing-evidence/v1",
            **empty_records,
        },
        "evidence/solver-results.json": {
            "schema": "lattice.workspace-solver-evidence/v1",
            **empty_records,
        },
        "evidence/requirement-evidence.json": {
            "schema": EVIDENCE_INDEX_SCHEMA,
            "records": [],
        },
        "prompts/registry.json": {
            "schema": "lattice.workspace-prompt-registry/v1",
            "registry": prompt_versions,
        },
        "revisions/lineage.json": {
            "schema": LINEAGE_SCHEMA,
            "accepted_source_revision": None,
            "revisions": [],
            "acceptance_history": [],
        },
        "checkpoints/checkpoint-index.json": {
            "schema": CHECKPOINT_INDEX_SCHEMA,
            "records": [],
        },
        "provenance/imports.json": {
            "schema": "lattice.workspace-import-provenance/v1",
            "imports": [],
        },
        "provenance/tools.json": {
            "schema": "lattice.workspace-tool-provenance/v1",
            "tools": [],
        },
        "provenance/materials.json": {
            "schema": "lattice.workspace-material-provenance/v1",
            "materials": [],
        },
        "provenance/standards.json": {
            "schema": "lattice.workspace-standard-provenance/v1",
            "standards": [],
        },
    }
    files = {path: _json_file_bytes(value) for path, value in values.items()}
    files["revisions/revisions.jsonl"] = b""
    return files


class GeneratedEngineeringWorkspace:
    """A real, portable generated-engineering project workspace."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._manifest: WorkspaceManifest | None = None
        self._lock: dict[str, object] | None = None
        self._operation_active = False

    @classmethod
    def create(
        cls,
        root: str | os.PathLike[str],
        *,
        workspace_id: str,
        project_id: str,
        design_state: Mapping[str, object],
        toolchain: Mapping[str, object],
        prompt_versions: Mapping[str, object],
        model_routes: Mapping[str, object],
        parent_workspace_id: str | None = None,
        created_at: str | None = None,
    ) -> GeneratedEngineeringWorkspace:
        """Create a new empty workspace at an absolute, non-symlink root."""

        root_path = cls._root_path(root, for_create=True)
        workspace_id_value = _identifier(workspace_id, field_name="workspace_id")
        project_id_value = _identifier(project_id, field_name="project_id")
        parent_value = _optional_identifier(
            parent_workspace_id,
            field_name="parent_workspace_id",
        )
        normalized_mappings: dict[str, dict[str, object]] = {}
        for field_name, value in (
            ("design_state", design_state),
            ("toolchain", toolchain),
            ("prompt_versions", prompt_versions),
            ("model_routes", model_routes),
        ):
            normalized = _normalize_json(value, field_name=field_name)
            if not isinstance(normalized, dict):
                raise WorkspaceError(f"{field_name} must be a strict JSON object")
            normalized_mappings[field_name] = normalized
        time_value = _timestamp_value(
            created_at or _now(),
            field_name="created_at",
        )

        try:
            if os.path.lexists(root_path):
                root_stat = os.lstat(root_path)
                if stat.S_ISLNK(root_stat.st_mode):
                    raise WorkspaceError("workspace root must not be a symbolic link")
                if not stat.S_ISDIR(root_stat.st_mode):
                    raise WorkspaceError("workspace root must be a real directory")
                with os.scandir(root_path) as entries:
                    if next(entries, None) is not None:
                        raise WorkspaceError("workspace root must be empty when created")
            else:
                root_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                cls._fsync_directory(root_path.parent)
        except WorkspaceError:
            raise
        except OSError as exc:
            raise WorkspaceError("workspace root could not be created") from exc

        staging_root = root_path.parent / (
            f".{root_path.name}.create-{uuid.uuid4().hex}"
        )
        try:
            staging_root.mkdir(mode=0o700)
            cls._fsync_directory(staging_root)
            cls._fsync_directory(staging_root.parent)
        except OSError as exc:
            raise WorkspaceError("workspace staging root could not be created") from exc
        workspace = cls(staging_root)
        workspace._verify_root()
        try:
            for relative in sorted(_DIRECTORIES, key=lambda item: (item.count("/"), item)):
                workspace._mkdir_durable(staging_root / relative)
            for relative, content in _initial_files(
                normalized_mappings["design_state"],
                normalized_mappings["prompt_versions"],
            ).items():
                workspace._write_atomic(staging_root / relative, content)
        except (OSError, WorkspaceError) as exc:
            try:
                workspace._remove_path_durable(staging_root)
            except WorkspaceError:
                pass
            raise WorkspaceError("workspace layout could not be materialized") from exc

        manifest = WorkspaceManifest(
            schema=WORKSPACE_SCHEMA,
            schema_version=SCHEMA_VERSION,
            workspace_id=workspace_id_value,
            project_id=project_id_value,
            created_at=time_value,
            last_modified_at=time_value,
            parent_workspace_id=parent_value,
            design_state=normalized_mappings["design_state"],
            design_state_sha256=_hash_json(normalized_mappings["design_state"]),
            toolchain=normalized_mappings["toolchain"],
            toolchain_sha256=_hash_json(normalized_mappings["toolchain"]),
            prompt_versions=normalized_mappings["prompt_versions"],
            prompt_versions_sha256=_hash_json(normalized_mappings["prompt_versions"]),
            model_routes=normalized_mappings["model_routes"],
            model_routes_sha256=_hash_json(normalized_mappings["model_routes"]),
            accepted_source_revision=None,
            source_revision_count=0,
            evidence_count=0,
            checkpoint_count=0,
            reproducibility_status="unverified",
            publication_status="draft",
            root_content_hash="0" * 64,
        )
        try:
            workspace._commit(manifest)
            workspace._replace_durable(staging_root, root_path)
            workspace.root = root_path
            workspace.verify()
        except (OSError, WorkspaceError):
            if os.path.lexists(staging_root):
                try:
                    workspace._remove_path_durable(staging_root)
                except WorkspaceError:
                    pass
            raise
        return workspace

    @classmethod
    def open(
        cls,
        root: str | os.PathLike[str],
        *,
        verify: bool = True,
    ) -> GeneratedEngineeringWorkspace:
        """Open a workspace, verifying all governed bytes by default."""

        root_path = cls._root_path(root, for_create=False)
        workspace = cls(root_path)
        workspace._load_control_files()
        if verify:
            workspace.verify()
        return workspace

    @staticmethod
    def _root_path(
        root: str | os.PathLike[str],
        *,
        for_create: bool,
    ) -> Path:
        try:
            raw = os.fspath(root)
        except TypeError as exc:
            raise WorkspaceError("workspace root is invalid") from exc
        if isinstance(raw, bytes):
            raise WorkspaceError("workspace root must be a text path")
        if not raw or "\x00" in raw or "\\" in raw:
            raise WorkspaceError("workspace root is invalid")
        if any(part in {".", ".."} for part in raw.split("/")):
            raise WorkspaceError("workspace root contains traversal")
        path = Path(raw)
        if not path.is_absolute():
            raise WorkspaceError("workspace root must be absolute")
        if os.path.lexists(path):
            try:
                path_stat = os.lstat(path)
            except OSError as exc:
                raise WorkspaceError("workspace root is unavailable") from exc
            if stat.S_ISLNK(path_stat.st_mode):
                raise WorkspaceError("workspace root must not be a symbolic link")
        try:
            resolved = path.resolve(strict=not for_create)
        except OSError as exc:
            raise WorkspaceError("workspace root is unavailable") from exc
        return resolved

    @property
    def manifest(self) -> WorkspaceManifest:
        if self._manifest is None:
            raise WorkspaceError("workspace control files have not been loaded")
        return _manifest_from_mapping(self._manifest.to_mapping())

    @property
    def accepted_source_revision(self) -> str | None:
        return self.manifest.accepted_source_revision

    @property
    def accepted_source_record(self) -> SourceRevision | None:
        accepted = self.accepted_source_revision
        if accepted is None:
            return None
        records = {record.revision_id: record for record in self._read_revisions()}
        try:
            return records[accepted]
        except KeyError as exc:
            raise WorkspaceError("accepted source revision is missing") from exc

    @property
    def source_revisions(self) -> tuple[SourceRevision, ...]:
        """Return the verified immutable source lineage in ledger order."""

        self.verify()
        return tuple(
            _revision_from_mapping(record.to_mapping())
            for record in self._read_revisions()
        )

    def source_files(
        self,
        revision_id: str | None = None,
    ) -> Mapping[str, bytes]:
        """Return an exact verified source snapshot for repair or reproduction."""

        self.verify()
        selected = revision_id or self.accepted_source_revision
        if selected is None:
            return MappingProxyType({})
        selected_value = _identifier(selected, field_name="revision_id")
        record = next(
            (
                item
                for item in self._read_revisions()
                if item.revision_id == selected_value
            ),
            None,
        )
        if record is None:
            raise WorkspaceError("source revision does not exist")
        return MappingProxyType(dict(self._candidate_contents(record)))

    @property
    def artifacts(self) -> tuple[ArtifactRecord, ...]:
        """Return verified records for every governed artifact in stable ID order."""

        self.verify()
        return tuple(
            _artifact_from_mapping(record.to_mapping())
            for record in self._read_artifacts()
        )

    @property
    def checkpoints(self) -> tuple[CheckpointRecord, ...]:
        """Return every verified immutable checkpoint in stable ID order."""

        self.verify()
        return tuple(
            _checkpoint_from_stored_mapping(record.to_mapping())
            for record in self._read_checkpoints()
        )

    def artifact_record(self, artifact_id: str) -> ArtifactRecord:
        """Load one governed artifact record after verifying the complete workspace."""

        artifact_id_value = _identifier(artifact_id, field_name="artifact_id")
        for record in self.artifacts:
            if record.artifact_id == artifact_id_value:
                return record
        raise WorkspaceError("artifact does not exist")

    def artifact_bytes(self, artifact_id: str) -> bytes:
        """Return verified, portable bytes for one governed artifact."""

        record = self.artifact_record(artifact_id)
        data = self._read_regular(
            self.root / record.content_path,
            label=f"artifact content {record.artifact_id}",
        )
        if len(data) != record.size_bytes or _sha256(data) != record.sha256:
            raise WorkspaceError("artifact bytes do not match their record")
        return data

    def record_artifact(
        self,
        artifact_id: str,
        data: bytes | str,
        *,
        artifact_type: str = "generic",
        media_type: str = "application/octet-stream",
        metadata: Mapping[str, object] | None = None,
        recorded_at: str | None = None,
    ) -> ArtifactRecord:
        """Persist artifact bytes and a content-bound portable record."""

        self.verify()
        artifact_id_value = _identifier(artifact_id, field_name="artifact_id")
        artifact_type_value = _identifier(artifact_type, field_name="artifact_type")
        media_type_value = _text(media_type, field_name="media_type", limit=255)
        if "/" not in media_type_value or any(
            character.isspace() for character in media_type_value
        ):
            raise WorkspaceError("media_type is invalid")
        if isinstance(data, str):
            content = data.encode("utf-8")
        elif isinstance(data, bytes):
            content = data
        else:
            raise WorkspaceError("artifact content must be text or bytes")
        if len(content) > MAX_FILE_BYTES:
            raise WorkspaceError("artifact exceeded its byte bound")
        normalized_metadata = _normalize_json(
            {} if metadata is None else metadata,
            field_name="artifact metadata",
        )
        if not isinstance(normalized_metadata, dict):
            raise WorkspaceError("artifact metadata must be an object")
        digest = _sha256(content)
        record = ArtifactRecord(
            artifact_id=artifact_id_value,
            artifact_type=artifact_type_value,
            media_type=media_type_value,
            sha256=digest,
            size_bytes=len(content),
            content_path=f"artifacts/content/{digest}.bin",
            metadata=normalized_metadata,
        )
        records = self._read_artifacts()
        by_id = {item.artifact_id: item for item in records}
        existing = by_id.get(artifact_id_value)
        if existing is not None:
            if existing.to_mapping() != record.to_mapping():
                raise WorkspaceError("artifact identifier already binds different content")
            if self.artifact_bytes(artifact_id_value) != content:
                raise WorkspaceError("artifact content does not match its existing record")
            return existing
        time_value = self._monotonic_timestamp(
            recorded_at or _now(),
            field_name="artifact recorded_at",
        )
        self._begin_operation("record-artifact")
        content_path = self.root / record.content_path
        if os.path.lexists(content_path):
            existing_content = self._read_regular(
                content_path,
                label=f"artifact content {digest}",
            )
            if existing_content != content:
                raise WorkspaceError("artifact content digest collision")
        else:
            self._write_atomic(content_path, content)
        record_path = self.root / self._artifact_record_path(artifact_id_value)
        self._write_atomic(record_path, _json_file_bytes(record.to_mapping()))
        updated = sorted([*records, record], key=lambda item: item.artifact_id)
        self._write_artifact_index(updated)
        assert self._manifest is not None
        self._commit(
            replace(
                self._manifest,
                last_modified_at=time_value,
            )
        )
        return _artifact_from_mapping(record.to_mapping())

    def _monotonic_timestamp(self, value: str, *, field_name: str) -> str:
        """Validate a mutation time against both workspace time boundaries."""

        normalized = _timestamp_value(value, field_name=field_name)
        manifest = self.manifest
        parsed = _timestamp_datetime(normalized)
        if parsed < _timestamp_datetime(manifest.created_at):
            raise WorkspaceError(f"{field_name} must not precede workspace creation")
        if parsed < _timestamp_datetime(manifest.last_modified_at):
            raise WorkspaceError(f"{field_name} must not precede last_modified_at")
        return normalized

    def verify(self) -> str:
        """Verify control files, every indexed byte, and semantic indexes."""

        return self._verify(allow_legacy_publication_migration=False)

    def _verify(
        self,
        *,
        allow_legacy_publication_migration: bool,
    ) -> str:
        self._verify_root()
        manifest_bytes, lock_bytes = self._load_control_files()
        assert self._manifest is not None
        assert self._lock is not None

        lock = self._lock
        if lock["workspace_id"] != self._manifest.workspace_id:
            raise WorkspaceError("workspace lock identity does not match the manifest")
        if lock["workspace_schema"] != WORKSPACE_SCHEMA:
            raise WorkspaceError("workspace lock targets an unsupported schema")
        if lock["manifest_sha256"] != _sha256(manifest_bytes):
            raise WorkspaceError("workspace manifest digest does not match the lock")
        if lock["root_content_hash"] != self._manifest.root_content_hash:
            raise WorkspaceError("workspace root hashes disagree")

        locked_entries = self._parse_lock_entries(lock["entries"])
        actual_entries = self._scan_entries()
        if actual_entries != locked_entries:
            locked_paths = {entry["path"] for entry in locked_entries}
            actual_paths = {entry["path"] for entry in actual_entries}
            missing = sorted(locked_paths - actual_paths)
            unexpected = sorted(actual_paths - locked_paths)
            if missing:
                raise WorkspaceError(f"workspace indexed path is missing: {missing[0]}")
            if unexpected:
                raise WorkspaceError(f"workspace contains an unindexed path: {unexpected[0]}")
            raise WorkspaceError("workspace indexed bytes were modified")
        expected_root = self._tree_hash(actual_entries, self._manifest)
        if expected_root != self._manifest.root_content_hash:
            raise WorkspaceError("workspace root content hash is invalid")

        self._verify_semantics(
            manifest_bytes=manifest_bytes,
            lock_bytes=lock_bytes,
            allow_legacy_publication_migration=(
                allow_legacy_publication_migration
            ),
        )
        if self._scan_entries() != actual_entries:
            raise WorkspaceError("workspace tree changed during verification")
        return expected_root

    def migrate_legacy_publication_to_draft(
        self,
        *,
        migrated_at: str | None = None,
    ) -> str:
        """Downgrade an untrusted v1 publication before re-verification."""

        self._verify(allow_legacy_publication_migration=True)
        assert self._manifest is not None
        publication_path = self.root / "exports" / "publication.json"
        publication = _strict_json(
            self._read_regular(
                publication_path,
                label="legacy publication record",
            ),
            label="legacy publication record",
        )
        if (
            not isinstance(publication, Mapping)
            or publication.get("schema") != _LEGACY_PUBLICATION_SCHEMA
        ):
            raise WorkspaceError(
                "workspace does not contain a legacy publication to migrate"
            )
        time_value = self._monotonic_timestamp(
            migrated_at or _now(),
            field_name="publication migration time",
        )
        self._begin_operation(
            "migrate-legacy-publication",
            allow_legacy_publication_migration=True,
        )
        self._unlink_durable(publication_path)
        self._commit(
            replace(
                self._manifest,
                publication_status="draft",
                reproducibility_status="unverified",
                last_modified_at=time_value,
            )
        )
        return self.verify()

    def record_source_candidate(
        self,
        files: Mapping[str, str | bytes | None],
        metadata: SourceCandidateMetadata | Mapping[str, object],
    ) -> SourceRevision:
        """Persist a complete candidate snapshot without changing the source head."""

        self.verify()
        if not isinstance(files, Mapping) or not files:
            raise WorkspaceError("source candidate must contain at least one changed file")
        if len(files) > MAX_SOURCE_FILES:
            raise WorkspaceError("source candidate exceeded its file bound")
        candidate_metadata = (
            metadata
            if isinstance(metadata, SourceCandidateMetadata)
            else SourceCandidateMetadata.from_mapping(metadata)
        )
        self._verify_artifact_hashes(
            candidate_metadata.artifact_hashes,
            field_name="source candidate artifact_hashes",
        )
        changes: dict[str, bytes | None] = {}
        folded: set[str] = set()
        total_bytes = 0
        for supplied_path, supplied_content in files.items():
            logical_path = _source_path(supplied_path, field_name="source candidate path")
            folded_path = logical_path.casefold()
            if folded_path in folded:
                raise WorkspaceError("source candidate contains duplicate portable paths")
            folded.add(folded_path)
            if supplied_content is None:
                content = None
            elif isinstance(supplied_content, str):
                content = supplied_content.encode("utf-8")
            elif isinstance(supplied_content, bytes):
                content = supplied_content
            else:
                raise WorkspaceError("source candidate content must be text, bytes, or null")
            if content is not None:
                if len(content) > MAX_FILE_BYTES:
                    raise WorkspaceError("source candidate file exceeded its byte bound")
                total_bytes += len(content)
            changes[logical_path] = content
        if total_bytes > MAX_SOURCE_BYTES:
            raise WorkspaceError("source candidate exceeded its total byte bound")

        records = self._read_revisions()
        records_by_id = {record.revision_id: record for record in records}
        current_accepted = self.accepted_source_revision
        if (
            candidate_metadata.base_accepted_revision is not None
            and candidate_metadata.base_accepted_revision != current_accepted
        ):
            raise WorkspaceError("source candidate base accepted revision is stale")
        base_accepted = current_accepted
        parent_id = candidate_metadata.parent_revision_id or current_accepted
        parent: SourceRevision | None = None
        if parent_id is not None:
            try:
                parent = records_by_id[parent_id]
            except KeyError as exc:
                raise WorkspaceError("source candidate parent revision does not exist") from exc
            if parent_id != current_accepted and parent.base_accepted_revision != current_accepted:
                raise WorkspaceError("source candidate parent is based on a stale accepted revision")
        full_contents = self._candidate_contents(parent) if parent is not None else {}
        for logical_path, content in sorted(changes.items()):
            if content is None:
                if logical_path not in full_contents:
                    raise WorkspaceError("source candidate cannot delete a nonexistent file")
                del full_contents[logical_path]
            else:
                full_contents[logical_path] = content
        if len(full_contents) > MAX_SOURCE_FILES:
            raise WorkspaceError("source snapshot exceeded its file bound")
        full_total = sum(len(content) for content in full_contents.values())
        if full_total > MAX_SOURCE_BYTES:
            raise WorkspaceError("source snapshot exceeded its byte bound")

        changed_hashes = {
            path: None if content is None else _sha256(content)
            for path, content in sorted(changes.items())
        }
        full_hashes = {
            path: _sha256(content) for path, content in sorted(full_contents.items())
        }
        outcomes = {
            field_name: getattr(candidate_metadata, field_name).value
            for field_name in (
                "source_policy",
                "compile",
                "execution",
                "tests",
                "artifacts",
                "evidence",
            )
        }
        failed = (
            candidate_metadata.cancelled
            or candidate_metadata.failure_classification is not None
            or any(
                outcome
                in {
                    ValidationOutcome.FAIL.value,
                    ValidationOutcome.BLOCKED.value,
                    ValidationOutcome.CANCELLED.value,
                }
                for outcome in outcomes.values()
            )
        )
        disposition = (
            CandidateDisposition.FAILED if failed else CandidateDisposition.PROPOSED
        )
        timestamp = self._monotonic_timestamp(
            candidate_metadata.timestamp or _now(),
            field_name="candidate timestamp",
        )
        provisional = SourceRevision(
            revision_id="revision-placeholder",
            parent_revision_id=parent_id,
            base_accepted_revision=base_accepted,
            source_content_hash=_hash_json(full_hashes),
            changed_file_hashes=changed_hashes,
            full_file_hashes=full_hashes,
            prompt_identity=candidate_metadata.prompt_identity,
            prompt_version=candidate_metadata.prompt_version,
            model_identity=candidate_metadata.model_identity,
            purpose=candidate_metadata.purpose,
            diagnostics=candidate_metadata.diagnostics,
            requirements_expected_to_change=(
                candidate_metadata.requirements_expected_to_change
            ),
            preserve_requirements=candidate_metadata.preserve_requirements,
            outcomes=outcomes,
            artifact_hashes=candidate_metadata.artifact_hashes,
            failure_classification=candidate_metadata.failure_classification,
            timestamp=timestamp,
            cancelled=candidate_metadata.cancelled,
            disposition=disposition,
        )
        revision = replace(
            provisional,
            revision_id=f"revision-{_hash_json(_source_revision_seed(provisional))[:24]}",
        )
        existing = records_by_id.get(revision.revision_id)
        if existing is not None:
            if existing.to_mapping() != revision.to_mapping():
                raise WorkspaceError("source revision identifier collision")
            return existing

        self._begin_operation("record-source-candidate")
        candidate_root = self._candidate_root(revision)
        try:
            self._mkdir_durable(candidate_root)
            self._mkdir_durable(candidate_root / "files")
            for logical_path, content in full_contents.items():
                relative = logical_path.removeprefix("source/")
                target = candidate_root / "files" / relative
                self._mkdir_durable(target.parent)
                self._write_atomic(target, content)
            self._write_atomic(
                candidate_root / "candidate.json",
                _json_file_bytes(revision.to_mapping()),
            )
            self._write_revisions([*records, revision])
        except OSError as exc:
            raise WorkspaceError("source candidate could not be persisted") from exc
        assert self._manifest is not None
        self._commit(
            replace(
                self._manifest,
                source_revision_count=len(records) + 1,
                last_modified_at=timestamp,
            )
        )
        return _revision_from_mapping(revision.to_mapping())

    def accept_source_candidate(
        self,
        revision_id: str,
        *,
        evidence_ids: Sequence[str] = (),
        accepted_at: str | None = None,
    ) -> SourceRevision:
        """Explicitly promote one fully passing candidate to the live source head."""

        self.verify()
        revision_id_value = _identifier(revision_id, field_name="revision_id")
        evidence_values = _string_sequence(
            evidence_ids,
            field_name="evidence_ids",
            require_nonempty=True,
        )
        records = self._read_revisions()
        by_id = {record.revision_id: record for record in records}
        try:
            candidate = by_id[revision_id_value]
        except KeyError as exc:
            raise WorkspaceError("source candidate does not exist") from exc
        if candidate.disposition is not CandidateDisposition.PROPOSED:
            raise WorkspaceError("only a proposed source candidate can be accepted")
        if candidate.base_accepted_revision != self.accepted_source_revision:
            raise WorkspaceError("source candidate is based on a stale accepted revision")
        if candidate.cancelled or candidate.failure_classification is not None:
            raise WorkspaceError("failed or cancelled source candidate cannot be accepted")
        if any(value != ValidationOutcome.PASS.value for value in candidate.outcomes.values()):
            raise WorkspaceError("source candidate has incomplete or failing governed outcomes")

        evidence_by_id = {
            record.evidence_id: record for record in self._read_evidence_records()
        }
        for evidence_id in evidence_values:
            evidence = evidence_by_id.get(evidence_id)
            if evidence is None:
                raise WorkspaceError("acceptance evidence does not exist")
            if evidence.revision_id != candidate.revision_id:
                raise WorkspaceError("acceptance evidence is bound to a different revision")
            if evidence.status is not EvidenceStatus.PASS:
                raise WorkspaceError("only passing evidence can support source acceptance")
            if not evidence.output_hashes:
                raise WorkspaceError("acceptance evidence must bind output hashes")

        accepted_at_value = self._monotonic_timestamp(
            accepted_at or _now(),
            field_name="accepted_at",
        )
        if _timestamp_datetime(accepted_at_value) < _timestamp_datetime(candidate.timestamp):
            raise WorkspaceError("accepted_at must not precede the source candidate")
        next_ordinal = (
            max(
                (
                    record.acceptance_ordinal or 0
                    for record in records
                ),
                default=0,
            )
            + 1
        )
        prior_id = self.accepted_source_revision
        updated: list[SourceRevision] = []
        for record in records:
            if record.revision_id == candidate.revision_id:
                updated.append(
                    replace(
                        record,
                        disposition=CandidateDisposition.ACCEPTED,
                        accepted_at=accepted_at_value,
                        acceptance_ordinal=next_ordinal,
                        accepted_evidence_ids=evidence_values,
                    )
                )
            elif record.revision_id == prior_id:
                updated.append(replace(record, disposition=CandidateDisposition.SUPERSEDED))
            else:
                updated.append(record)
        updated_by_id = {record.revision_id: record for record in updated}
        accepted_record = updated_by_id[candidate.revision_id]

        self._begin_operation("accept-source-candidate")
        try:
            if prior_id is not None:
                prior = by_id[prior_id]
                old_root = self._candidate_root(prior)
                new_root = (
                    self.root
                    / "candidates"
                    / CandidateDisposition.SUPERSEDED.value
                    / prior.revision_id
                )
                self._replace_durable(old_root, new_root)
                self._write_atomic(
                    new_root / "candidate.json",
                    _json_file_bytes(updated_by_id[prior_id].to_mapping()),
                )
            old_candidate_root = self._candidate_root(candidate)
            accepted_root = (
                self.root
                / "candidates"
                / CandidateDisposition.ACCEPTED.value
                / candidate.revision_id
            )
            self._replace_durable(old_candidate_root, accepted_root)
            self._write_atomic(
                accepted_root / "candidate.json",
                _json_file_bytes(accepted_record.to_mapping()),
            )
            self._materialize_source(accepted_record)
            self._write_revisions(updated)
            publication_path = self.root / "exports" / "publication.json"
            if os.path.lexists(publication_path):
                publication_stat = os.lstat(publication_path)
                if stat.S_ISLNK(publication_stat.st_mode) or not stat.S_ISREG(
                    publication_stat.st_mode
                ):
                    raise WorkspaceError(
                        "prior publication record is not a regular file"
                    )
                self._unlink_durable(publication_path)
        except OSError as exc:
            raise WorkspaceError("source candidate promotion could not be persisted") from exc
        assert self._manifest is not None
        self._commit(
            replace(
                self._manifest,
                accepted_source_revision=candidate.revision_id,
                last_modified_at=accepted_at_value,
                publication_status="draft",
                reproducibility_status="unverified",
            )
        )
        return _revision_from_mapping(accepted_record.to_mapping())

    def record_evidence(
        self,
        record: EvidenceRecord | Mapping[str, object],
    ) -> EvidenceRecord:
        """Persist immutable requirement- and revision-bound engineering evidence."""

        self.verify()
        supplied = (
            record if isinstance(record, EvidenceRecord) else EvidenceRecord.from_mapping(record)
        )
        normalized = _normalize_evidence(supplied)
        assert normalized.timestamp is not None
        self._monotonic_timestamp(
            normalized.timestamp,
            field_name="evidence timestamp",
        )
        revision_ids = {revision.revision_id for revision in self._read_revisions()}
        if normalized.revision_id not in revision_ids:
            raise WorkspaceError("evidence is bound to an unknown source revision")
        self._verify_artifact_hashes(
            normalized.output_hashes,
            field_name="evidence output_hashes",
        )
        existing_records = self._read_evidence_records()
        for existing in existing_records:
            if existing.evidence_id == normalized.evidence_id:
                if existing.to_mapping() != normalized.to_mapping():
                    raise WorkspaceError("evidence identifier collision")
                return existing
        assert normalized.evidence_id is not None
        self._begin_operation("record-evidence")
        path = self.root / "evidence" / "records" / f"{normalized.evidence_id}.json"
        self._write_atomic(path, _json_file_bytes(normalized.to_mapping()))
        records = sorted(
            [*existing_records, normalized],
            key=lambda item: item.evidence_id or "",
        )
        self._write_evidence_index(records)
        assert self._manifest is not None
        self._commit(
            replace(
                self._manifest,
                evidence_count=len(records),
                last_modified_at=normalized.timestamp,
            )
        )
        return _evidence_from_stored_mapping(normalized.to_mapping())

    def write_checkpoint(
        self,
        record: CheckpointRecord | Mapping[str, object],
    ) -> CheckpointRecord:
        """Write an immutable, content-addressed resumable checkpoint."""

        self.verify()
        supplied = (
            record
            if isinstance(record, CheckpointRecord)
            else CheckpointRecord.from_mapping(record)
        )
        normalized = _normalize_checkpoint(
            supplied,
            accepted_source_revision=self.accepted_source_revision,
        )
        assert normalized.timestamp is not None
        self._monotonic_timestamp(
            normalized.timestamp,
            field_name="checkpoint timestamp",
        )
        revision_ids = {revision.revision_id for revision in self._read_revisions()}
        if (
            normalized.source_revision_id is not None
            and normalized.source_revision_id not in revision_ids
        ):
            raise WorkspaceError("checkpoint is bound to an unknown source revision")
        self._verify_artifact_hashes(
            normalized.artifact_hashes,
            field_name="checkpoint artifact_hashes",
        )
        checkpoint_artifacts = self._read_artifacts()
        for registration in normalized.plugin_registrations:
            self._validate_plugin_registration(
                registration,
                artifacts=checkpoint_artifacts,
            )
        existing = self._read_checkpoints()
        for checkpoint in existing:
            if checkpoint.checkpoint_id == normalized.checkpoint_id:
                if checkpoint.to_mapping() != normalized.to_mapping():
                    raise WorkspaceError("checkpoint identifier collision")
                return checkpoint
        assert normalized.checkpoint_id is not None
        self._begin_operation("write-checkpoint")
        path = self.root / "checkpoints" / f"{normalized.checkpoint_id}.json"
        self._write_atomic(path, _json_file_bytes(normalized.to_mapping()))
        records = sorted(
            [*existing, normalized],
            key=lambda item: item.checkpoint_id or "",
        )
        self._write_checkpoint_index(records)
        assert self._manifest is not None
        self._commit(
            replace(
                self._manifest,
                checkpoint_count=len(records),
                last_modified_at=normalized.timestamp,
            )
        )
        return _checkpoint_from_stored_mapping(normalized.to_mapping())

    def load_checkpoint(
        self,
        checkpoint_id: str,
        *,
        allow_stale: bool = False,
    ) -> CheckpointRecord:
        """Load a checkpoint, rejecting a stale accepted-source head by default."""

        self.verify()
        if not isinstance(allow_stale, bool):
            raise WorkspaceError("allow_stale must be a boolean")
        checkpoint_id_value = _identifier(checkpoint_id, field_name="checkpoint_id")
        for record in self._read_checkpoints():
            if record.checkpoint_id == checkpoint_id_value:
                if (
                    not allow_stale
                    and record.accepted_source_revision
                    != self.accepted_source_revision
                ):
                    raise WorkspaceError("checkpoint accepted source head is stale")
                return _checkpoint_from_stored_mapping(record.to_mapping())
        raise WorkspaceError("checkpoint does not exist")

    def export_manifest(self) -> dict[str, object]:
        """Return the deterministic, persisted export manifest."""

        self.verify()
        data = self._read_regular(
            self.root / "exports" / "manifest.json",
            label="export manifest",
        )
        value = _strict_json(data, label="export manifest")
        expected = self._expected_export_manifest()
        if value != expected:
            raise WorkspaceError("export manifest is stale or corrupt")
        result = _normalize_json(expected)
        assert isinstance(result, dict)
        return result

    def publish_candidate(
        self,
        candidate: object,
        *,
        requested_status: object,
        published_at: str | None = None,
    ) -> object:
        """Recompute and persist an evidence-bound publication decision.

        The candidate's check matrix must be present in immutable accepted
        evidence. This prevents a caller from self-constructing an allowed
        ``PublicationDecision`` and using it as authority.
        """

        from .publication import (
            CheckStatus,
            EvidenceProducerKind,
            EvidenceResult,
            PublicationCandidate,
            PublicationGate,
            PublicationStatus,
            RequirementEvidenceRule,
        )

        self.verify()
        if not isinstance(candidate, PublicationCandidate):
            raise WorkspaceError("publication candidate contract is invalid")
        try:
            status = PublicationStatus(requested_status)
        except (TypeError, ValueError) as exc:
            raise WorkspaceError("publication status is unsupported") from exc
        if status is PublicationStatus.DRAFT:
            raise WorkspaceError("draft status does not create a publication")
        accepted = self.accepted_source_record
        if accepted is None or candidate.revision_id != accepted.revision_id:
            raise WorkspaceError("publication candidate is not the accepted source head")
        if candidate.candidate_id != (
            "candidate-" + accepted.revision_id.removeprefix("revision-")
        ):
            raise WorkspaceError(
                "publication candidate identity is not bound to its revision"
            )
        if dict(candidate.artifact_hashes) != dict(accepted.artifact_hashes):
            raise WorkspaceError("publication artifact hashes differ from accepted source")
        expected_rules, design_requirement_evidence = _design_requirement_rules(
            self.manifest.design_state.get("requirements"),
            rule_type=RequirementEvidenceRule,
            field_name="design-state requirements",
        )
        _reject_credit_for_unsupported_requirements(
            candidate,
            design_requirement_evidence,
        )
        if tuple(candidate.requirements) != tuple(expected_rules):
            raise WorkspaceError(
                "publication requirements differ from persisted design state"
            )
        raw_configurations = self.manifest.design_state.get("configurations", [])
        if not isinstance(raw_configurations, list):
            raise WorkspaceError("design-state configurations are invalid")
        expected_configuration_ids: list[str] = []
        for raw_configuration in raw_configurations:
            if isinstance(raw_configuration, str):
                configuration_id = raw_configuration
            elif isinstance(raw_configuration, Mapping):
                configuration_id = raw_configuration.get("id")  # type: ignore[assignment]
            else:
                configuration_id = None
            if not isinstance(configuration_id, str):
                raise WorkspaceError("design-state configuration is invalid")
            expected_configuration_ids.append(configuration_id)
        if tuple(candidate.configuration_ids) != tuple(expected_configuration_ids):
            raise WorkspaceError(
                "publication configurations differ from persisted design state"
            )
        workspace_evidence = {
            record.evidence_id: record for record in self._read_evidence_records()
        }
        candidate_evidence_ids = {record.evidence_id for record in candidate.evidence}
        if (
            not candidate_evidence_ids
            or candidate_evidence_ids != set(accepted.accepted_evidence_ids)
        ):
            raise WorkspaceError("publication evidence differs from source acceptance")
        check_matrices: list[dict[str, str]] = []
        for evidence in candidate.evidence:
            stored = workspace_evidence.get(evidence.evidence_id)
            if stored is None:
                raise WorkspaceError("publication evidence is not persisted")
            raw_evidence_configurations = stored.payload.get(
                "configuration_ids",
                [],
            )
            raw_evidence_criteria = stored.payload.get(
                "criterion_ids",
                [],
            )
            try:
                evidence_configurations = _string_sequence(
                    raw_evidence_configurations,
                    field_name="evidence configuration_ids",
                )
                evidence_criteria = _string_sequence(
                    raw_evidence_criteria,
                    field_name="evidence criterion_ids",
                )
            except WorkspaceError:
                raise
            expected_producer_kind = (
                EvidenceProducerKind.HUMAN
                if stored.human_reviewed
                else EvidenceProducerKind.ENGINEERING_TOOL
            )
            expected_human_status = (
                "approved" if stored.human_reviewed else "not_required"
            )
            if (
                stored.evidence_id != evidence.evidence_id
                or stored.evidence_type != evidence.evidence_type
                or stored.revision_id != evidence.revision_id
                or stored.status is not EvidenceStatus.PASS
                or evidence.result is not EvidenceResult.PASS
                or evidence.producer_kind is not expected_producer_kind
                or stored.producer != evidence.producer
                or stored.tool != evidence.tool_id
                or stored.tool_version != evidence.tool_version
                or stored.method != evidence.method
                or stored.timestamp != evidence.timestamp
                or stored.units != evidence.units
                or stored.limitations != evidence.limitations
                or stored.requirement_ids != evidence.requirement_ids
                or tuple(
                    stored.input_hashes[key]
                    for key in sorted(stored.input_hashes)
                )
                != evidence.input_hashes
                or tuple(
                    stored.output_hashes[key]
                    for key in sorted(stored.output_hashes)
                )
                != evidence.output_hashes
                or evidence_configurations != evidence.configuration_ids
                or evidence_criteria != evidence.criterion_ids
                or evidence.human_review_status != expected_human_status
            ):
                raise WorkspaceError("publication evidence binding is invalid")
            raw_checks = stored.payload.get("publication_checks")
            if not isinstance(raw_checks, Mapping):
                raise WorkspaceError("publication evidence omits its governed check matrix")
            try:
                normalized_checks = {
                    str(name): CheckStatus(value).value
                    for name, value in raw_checks.items()
                }
            except (TypeError, ValueError) as exc:
                raise WorkspaceError("publication evidence check matrix is invalid") from exc
            check_matrices.append(normalized_checks)
        expected_checks = {
            name: value.value for name, value in candidate.checks.items()
        }
        if any(checks != expected_checks for checks in check_matrices):
            raise WorkspaceError("publication checks differ from immutable evidence")

        decision = PublicationGate().evaluate(
            candidate,
            requested_status=status,
        )
        decision, requirement_evidence_report = _decision_with_requirement_evidence(
            decision,
            candidate=candidate,
            requirements=design_requirement_evidence,
        )
        if not decision.allowed:
            raise WorkspaceError(
                "publication gate blocked candidate: "
                + ",".join(decision.blocking_reasons)
            )
        time_value = self._monotonic_timestamp(
            published_at or _now(),
            field_name="published_at",
        )
        candidate_mapping = {
            "candidate_id": candidate.candidate_id,
            "revision_id": candidate.revision_id,
            "checks": {
                name: check.value for name, check in sorted(candidate.checks.items())
            },
            "requirements": [
                {
                    "requirement_id": rule.requirement_id,
                    "accepted_evidence_types": list(rule.accepted_evidence_types),
                    "accepted_methods": list(rule.accepted_methods),
                    "mandatory": rule.mandatory,
                    "required_configuration_ids": list(
                        rule.required_configuration_ids
                    ),
                    "required_criterion_ids": list(
                        rule.required_criterion_ids
                    ),
                    "required_input_hashes": list(
                        rule.required_input_hashes
                    ),
                    "allow_human_review": rule.allow_human_review,
                }
                for rule in candidate.requirements
            ],
            "evidence": [item.as_mapping() for item in candidate.evidence],
            "artifact_hashes": dict(sorted(candidate.artifact_hashes.items())),
            "configuration_ids": list(candidate.configuration_ids),
            "blocking_diagnostics": list(candidate.blocking_diagnostics),
        }
        decision_mapping = {
            "allowed": decision.allowed,
            "candidate_id": decision.candidate_id,
            "revision_id": decision.revision_id,
            "requested_status": decision.requested_status.value,
            "blocking_reasons": list(decision.blocking_reasons),
            "advisory_reasons": list(decision.advisory_reasons),
            "unverified_requirement_ids": list(decision.unverified_requirement_ids),
            "evidence_ids": list(decision.evidence_ids),
            "manifest_hash": decision.manifest_hash,
            "requirement_evidence": requirement_evidence_report,
        }
        publication_body = {
            "schema": PUBLICATION_SCHEMA,
            "candidate": candidate_mapping,
            "requested_status": status.value,
            "decision": decision_mapping,
            "published_at": time_value,
        }
        record = {
            **publication_body,
            "publication_sha256": _hash_json(publication_body),
        }
        self._begin_operation("publish-candidate")
        self._write_atomic(
            self.root / "exports" / "publication.json",
            _json_file_bytes(record),
        )
        assert self._manifest is not None
        self._commit(
            replace(
                self._manifest,
                publication_status=status.value,
                reproducibility_status=(
                    "reproducible"
                    if candidate.checks.get("reproducibility")
                    is CheckStatus.PASS
                    else self._manifest.reproducibility_status
                ),
                last_modified_at=time_value,
            )
        )
        return decision

    def _verify_root(self) -> None:
        try:
            root_stat = os.lstat(self.root)
        except OSError as exc:
            raise WorkspaceError("workspace root is unavailable") from exc
        if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
            raise WorkspaceError("workspace root must be a real, non-symlink directory")

    def _load_control_files(self) -> tuple[bytes, bytes]:
        if not self._operation_active:
            self._recover_operation_transaction()
        self._recover_pending_commit()
        manifest_bytes = self._read_regular(
            self.root / "workspace.json",
            label="workspace manifest",
        )
        manifest_value = _strict_json(manifest_bytes, label="workspace manifest")
        manifest = _manifest_from_mapping(manifest_value)
        lock_bytes = self._read_regular(self.root / "lock.json", label="workspace lock")
        lock_value = _strict_json(lock_bytes, label="workspace lock")
        lock = self._lock_from_mapping(lock_value)
        self._manifest = manifest
        self._lock = lock
        return manifest_bytes, lock_bytes

    def _begin_operation(
        self,
        operation: str,
        *,
        allow_legacy_publication_migration: bool = False,
    ) -> None:
        """Durably snapshot the old generation before its first governed mutation."""

        if self._operation_active:
            raise WorkspaceError("a workspace operation is already active")
        operation_value = _text(operation, field_name="operation", limit=128)
        transaction_root = self.root / _OPERATION_DIRECTORY
        if os.path.lexists(transaction_root):
            self._recover_operation_transaction()
        snapshot_root = self.root / _OPERATION_SNAPSHOT_PATH
        self._mkdir_durable(transaction_root)
        self._mkdir_durable(snapshot_root)
        self._copy_workspace_tree(self.root, snapshot_root)
        snapshot = GeneratedEngineeringWorkspace.open(
            snapshot_root,
            verify=False,
        )
        snapshot_hash = snapshot._verify(
            allow_legacy_publication_migration=(
                allow_legacy_publication_migration
            )
        )
        assert self._manifest is not None
        manifest_bytes = _json_file_bytes(self._manifest.to_mapping())
        if snapshot_hash != self._manifest.root_content_hash:
            raise WorkspaceError("operation rollback snapshot does not match current workspace")
        intent = {
            "schema": OPERATION_INTENT_SCHEMA,
            "operation": operation_value,
            "workspace_id": self._manifest.workspace_id,
            "prior_root_content_hash": snapshot_hash,
            "prior_manifest_sha256": _sha256(manifest_bytes),
            "snapshot_path": _OPERATION_SNAPSHOT_PATH,
        }
        self._write_atomic(
            self.root / _OPERATION_INTENT_PATH,
            _json_file_bytes(intent),
        )
        self._fsync_directory(transaction_root)
        self._fsync_directory(self.root)
        self._operation_active = True

    def _recover_operation_transaction(self) -> None:
        """Restore the old verified generation after any interrupted mutation."""

        transaction_root = self.root / _OPERATION_DIRECTORY
        if not os.path.lexists(transaction_root):
            return
        try:
            transaction_stat = os.lstat(transaction_root)
        except OSError as exc:
            raise WorkspaceError("operation transaction is unavailable") from exc
        if stat.S_ISLNK(transaction_stat.st_mode) or not stat.S_ISDIR(
            transaction_stat.st_mode
        ):
            raise WorkspaceError("operation transaction is not a safe directory")
        intent_path = self.root / _OPERATION_INTENT_PATH
        if not os.path.lexists(intent_path):
            self._remove_path_durable(transaction_root)
            return
        intent_value = _strict_json(
            self._read_regular(intent_path, label="workspace operation intent"),
            label="workspace operation intent",
        )
        intent = _exact_keys(
            intent_value,
            {
                "schema",
                "operation",
                "workspace_id",
                "prior_root_content_hash",
                "prior_manifest_sha256",
                "snapshot_path",
            },
            label="workspace operation intent",
        )
        if intent["schema"] != OPERATION_INTENT_SCHEMA:
            raise WorkspaceError("workspace operation intent schema is unsupported")
        operation = _text(
            intent["operation"],
            field_name="operation",
            limit=128,
        )
        workspace_id = _identifier(intent["workspace_id"], field_name="workspace_id")
        root_hash = _sha(
            intent["prior_root_content_hash"],
            field_name="prior_root_content_hash",
        )
        manifest_hash = _sha(
            intent["prior_manifest_sha256"],
            field_name="prior_manifest_sha256",
        )
        if intent["snapshot_path"] != _OPERATION_SNAPSHOT_PATH:
            raise WorkspaceError("workspace operation snapshot path is invalid")
        snapshot_root = self.root / _OPERATION_SNAPSHOT_PATH
        migration_recovery = operation == "migrate-legacy-publication"
        snapshot = GeneratedEngineeringWorkspace.open(
            snapshot_root,
            verify=False,
        )
        snapshot_hash = snapshot._verify(
            allow_legacy_publication_migration=migration_recovery,
        )
        if (
            snapshot.manifest.workspace_id != workspace_id
            or snapshot.manifest.root_content_hash != root_hash
            or snapshot_hash != root_hash
            or _sha256(
                _json_file_bytes(snapshot.manifest.to_mapping())
            )
            != manifest_hash
        ):
            raise WorkspaceError("workspace operation rollback snapshot is invalid")

        current_manifest_path = self.root / "workspace.json"
        if os.path.lexists(current_manifest_path):
            try:
                current_manifest = _manifest_from_mapping(
                    _strict_json(
                        self._read_regular(
                            current_manifest_path,
                            label="current workspace manifest during rollback",
                        ),
                        label="current workspace manifest during rollback",
                    )
                )
            except WorkspaceError:
                current_manifest = None
            if current_manifest is not None and (
                current_manifest.workspace_id != snapshot.manifest.workspace_id
                or current_manifest.project_id != snapshot.manifest.project_id
                or current_manifest.created_at != snapshot.manifest.created_at
            ):
                raise WorkspaceError("operation rollback targets a different workspace")

        self._operation_active = True
        self._clear_workspace_except_operation()
        self._copy_workspace_tree(snapshot_root, self.root)
        restored = GeneratedEngineeringWorkspace(self.root)
        restored._operation_active = True
        if (
            restored._verify(
                allow_legacy_publication_migration=migration_recovery,
            )
            != root_hash
        ):
            raise WorkspaceError("operation rollback did not restore the prior workspace")
        self._finish_operation()
        self._manifest = None
        self._lock = None

    def _copy_workspace_tree(self, source_root: Path, target_root: Path) -> None:
        """Durably copy a verified-style tree without following links."""

        total_bytes = 0
        entry_count = 0

        def copy_directory(source: Path, target: Path, *, skip_operation: bool) -> None:
            nonlocal entry_count, total_bytes
            try:
                with os.scandir(source) as iterator:
                    children = sorted(iterator, key=lambda item: item.name)
            except OSError as exc:
                raise WorkspaceError("workspace snapshot could not be enumerated") from exc
            for child in children:
                if skip_operation and child.name == _OPERATION_DIRECTORY:
                    continue
                try:
                    child_stat = child.stat(follow_symlinks=False)
                except OSError as exc:
                    raise WorkspaceError("workspace snapshot path is unavailable") from exc
                if stat.S_ISLNK(child_stat.st_mode):
                    raise WorkspaceError("workspace snapshot contains a symbolic link")
                source_path = Path(child.path)
                target_path = target / child.name
                entry_count += 1
                if entry_count > MAX_INDEX_ENTRIES + len(_CONTROL_PATHS):
                    raise WorkspaceError("workspace snapshot exceeded its entry bound")
                if stat.S_ISDIR(child_stat.st_mode):
                    self._mkdir_durable(target_path)
                    copy_directory(source_path, target_path, skip_operation=False)
                elif stat.S_ISREG(child_stat.st_mode):
                    data = self._read_regular(
                        source_path,
                        label="workspace snapshot file",
                    )
                    total_bytes += len(data)
                    if total_bytes > MAX_WORKSPACE_BYTES + 4 * MAX_FILE_BYTES:
                        raise WorkspaceError("workspace snapshot exceeded its byte bound")
                    self._write_atomic(
                        target_path,
                        data,
                    )
                else:
                    raise WorkspaceError("workspace snapshot contains an unsupported path")

        copy_directory(
            source_root,
            target_root,
            skip_operation=source_root == self.root,
        )
        self._fsync_directory(target_root)

    def _clear_workspace_except_operation(self) -> None:
        try:
            with os.scandir(self.root) as iterator:
                children = sorted(iterator, key=lambda item: item.name)
        except OSError as exc:
            raise WorkspaceError("workspace could not be enumerated for rollback") from exc
        for child in children:
            if child.name == _OPERATION_DIRECTORY:
                continue
            self._remove_path_durable(Path(child.path))

    def _finish_operation(self) -> None:
        transaction_root = self.root / _OPERATION_DIRECTORY
        intent_path = self.root / _OPERATION_INTENT_PATH
        if os.path.lexists(intent_path):
            self._unlink_durable(intent_path)
        if os.path.lexists(transaction_root):
            self._remove_path_durable(transaction_root)
        self._operation_active = False

    def _lock_from_mapping(self, value: object) -> dict[str, object]:
        lock = _exact_keys(
            value,
            {
                "schema",
                "workspace_schema",
                "workspace_id",
                "manifest_sha256",
                "root_content_hash",
                "entries",
            },
            label="workspace lock",
        )
        if lock["schema"] != LOCK_SCHEMA:
            raise WorkspaceError("workspace lock schema is unsupported")
        _identifier(lock["workspace_id"], field_name="lock workspace_id")
        _sha(lock["manifest_sha256"], field_name="lock manifest_sha256")
        _sha(lock["root_content_hash"], field_name="lock root_content_hash")
        self._parse_lock_entries(lock["entries"])
        return lock

    def _recover_pending_commit(self) -> None:
        """Finish a validated control-file generation left by an interrupted commit."""

        pending_path = self.root / _PENDING_COMMIT_PATH
        if not os.path.lexists(pending_path):
            return
        pending_value = _strict_json(
            self._read_regular(pending_path, label="pending workspace commit"),
            label="pending workspace commit",
        )
        pending = _exact_keys(
            pending_value,
            {"schema", "manifest", "lock", "export"},
            label="pending workspace commit",
        )
        if pending["schema"] != PENDING_COMMIT_SCHEMA:
            raise WorkspaceError("pending workspace commit schema is unsupported")
        manifest = _manifest_from_mapping(pending["manifest"])
        lock = self._lock_from_mapping(pending["lock"])
        if lock["workspace_schema"] != WORKSPACE_SCHEMA:
            raise WorkspaceError("pending workspace lock targets an unsupported schema")
        if lock["workspace_id"] != manifest.workspace_id:
            raise WorkspaceError("pending workspace identities do not match")
        manifest_bytes = _json_file_bytes(manifest.to_mapping())
        if lock["manifest_sha256"] != _sha256(manifest_bytes):
            raise WorkspaceError("pending workspace manifest digest is invalid")
        if lock["root_content_hash"] != manifest.root_content_hash:
            raise WorkspaceError("pending workspace root hashes disagree")

        current_manifest_path = self.root / "workspace.json"
        if os.path.lexists(current_manifest_path):
            current_manifest = _manifest_from_mapping(
                _strict_json(
                    self._read_regular(
                        current_manifest_path,
                        label="current workspace manifest during recovery",
                    ),
                    label="current workspace manifest during recovery",
                )
            )
            immutable_fields = (
                "workspace_id",
                "project_id",
                "created_at",
                "parent_workspace_id",
                "design_state_sha256",
                "toolchain_sha256",
                "prompt_versions_sha256",
                "model_routes_sha256",
            )
            if any(
                getattr(current_manifest, field_name) != getattr(manifest, field_name)
                for field_name in immutable_fields
            ):
                raise WorkspaceError("pending commit targets a different workspace identity")

        entries = self._parse_lock_entries(lock["entries"])
        actual_entries = self._scan_entries()
        if entries != actual_entries:
            raise WorkspaceError("pending workspace commit does not bind the current tree")
        if self._tree_hash(actual_entries, manifest) != manifest.root_content_hash:
            raise WorkspaceError("pending workspace commit has an invalid root hash")
        accepted = self._accepted_record_for_manifest(manifest)
        expected_export = self._build_export_manifest(
            manifest=manifest,
            lock=lock,
            accepted=accepted,
        )
        if pending["export"] != expected_export:
            raise WorkspaceError("pending workspace export is inconsistent")

        self._write_atomic(self.root / "workspace.json", manifest_bytes)
        self._write_atomic(self.root / "lock.json", _json_file_bytes(lock))
        self._write_atomic(
            self.root / "exports" / "manifest.json",
            _json_file_bytes(expected_export),
        )
        self._manifest = manifest
        self._lock = lock
        self._remove_pending_commit()

    def _parse_lock_entries(self, value: object) -> list[dict[str, object]]:
        if not isinstance(value, list) or len(value) > MAX_INDEX_ENTRIES:
            raise WorkspaceError("workspace lock entry index is invalid")
        entries: list[dict[str, object]] = []
        seen: set[str] = set()
        folded: set[str] = set()
        previous = ""
        for index, raw_entry in enumerate(value):
            if not isinstance(raw_entry, dict):
                raise WorkspaceError("workspace lock entry is invalid")
            kind = raw_entry.get("kind")
            expected = {"kind", "path"} if kind == "directory" else {
                "kind",
                "path",
                "sha256",
                "size_bytes",
            }
            entry = _exact_keys(
                raw_entry,
                expected,
                label=f"workspace lock entry {index}",
            )
            path = _portable_relative_path(
                entry["path"],
                field_name=f"workspace lock entry {index} path",
            )
            if path in _CONTROL_PATHS:
                raise WorkspaceError("workspace lock must not index a control file")
            if path in seen or path.casefold() in folded:
                raise WorkspaceError("workspace lock contains a duplicate path")
            if previous and path <= previous:
                raise WorkspaceError("workspace lock entries are not in canonical order")
            previous = path
            seen.add(path)
            folded.add(path.casefold())
            if kind == "directory":
                entries.append({"kind": "directory", "path": path})
                continue
            if kind != "file":
                raise WorkspaceError("workspace lock entry kind is unsupported")
            digest = _sha(entry["sha256"], field_name=f"lock entry {path} sha256")
            size = entry["size_bytes"]
            if (
                isinstance(size, bool)
                or not isinstance(size, int)
                or not 0 <= size <= MAX_FILE_BYTES
            ):
                raise WorkspaceError("workspace lock file size is invalid")
            entries.append(
                {
                    "kind": "file",
                    "path": path,
                    "sha256": digest,
                    "size_bytes": size,
                }
            )
        return entries

    def _scan_entries(self) -> list[dict[str, object]]:
        self._verify_root()
        entries: list[dict[str, object]] = []
        folded: set[str] = set()
        total_bytes = 0

        def visit(directory: Path, prefix: str) -> None:
            nonlocal total_bytes
            try:
                with os.scandir(directory) as iterator:
                    children = sorted(iterator, key=lambda item: item.name)
            except OSError as exc:
                raise WorkspaceError("workspace tree could not be enumerated") from exc
            for child in children:
                if not prefix and child.name == _OPERATION_DIRECTORY:
                    continue
                _portable_segment(child.name, field_name="workspace path")
                relative = f"{prefix}/{child.name}" if prefix else child.name
                if relative in _CONTROL_PATHS:
                    continue
                if relative.casefold() in folded:
                    raise WorkspaceError("workspace contains case-colliding paths")
                folded.add(relative.casefold())
                try:
                    child_stat = child.stat(follow_symlinks=False)
                except OSError as exc:
                    raise WorkspaceError("workspace path could not be inspected") from exc
                if stat.S_ISLNK(child_stat.st_mode):
                    raise WorkspaceError(f"workspace contains a symbolic link: {relative}")
                if stat.S_ISDIR(child_stat.st_mode):
                    entries.append({"kind": "directory", "path": relative})
                    visit(Path(child.path), relative)
                elif stat.S_ISREG(child_stat.st_mode):
                    if child_stat.st_nlink != 1:
                        raise WorkspaceError(f"workspace file has unsafe hard links: {relative}")
                    data = self._read_regular(Path(child.path), label=f"workspace file {relative}")
                    total_bytes += len(data)
                    if total_bytes > MAX_WORKSPACE_BYTES:
                        raise WorkspaceError("workspace exceeded its total byte bound")
                    entries.append(
                        {
                            "kind": "file",
                            "path": relative,
                            "sha256": _sha256(data),
                            "size_bytes": len(data),
                        }
                    )
                else:
                    raise WorkspaceError(f"workspace contains an unsupported path: {relative}")
                if len(entries) > MAX_INDEX_ENTRIES:
                    raise WorkspaceError("workspace exceeded its entry bound")

        visit(self.root, "")
        return sorted(entries, key=lambda item: item["path"])

    @staticmethod
    def _tree_hash(
        entries: list[dict[str, object]],
        manifest: WorkspaceManifest,
    ) -> str:
        manifest_identity = manifest.to_mapping()
        manifest_identity["root_content_hash"] = None
        return _hash_json(
            {
                "schema": TREE_SCHEMA,
                "manifest": manifest_identity,
                "entries": entries,
            }
        )

    def _read_regular(self, path: Path, *, label: str) -> bytes:
        nofollow = getattr(os, "O_NOFOLLOW", None)
        if nofollow is None:
            raise WorkspaceError("platform lacks non-following file opens")
        flags = os.O_RDONLY | nofollow
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise WorkspaceError(f"{label} is unavailable") from exc
        try:
            before = os.fstat(descriptor)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_nlink != 1
                or before.st_size > MAX_FILE_BYTES
            ):
                raise WorkspaceError(f"{label} is not a safe bounded regular file")
            remaining = MAX_FILE_BYTES + 1
            chunks: list[bytes] = []
            while remaining:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            after = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        data = b"".join(chunks)
        if len(data) > MAX_FILE_BYTES:
            raise WorkspaceError(f"{label} exceeded its byte bound")
        if _stable_stat_identity(before) != _stable_stat_identity(after):
            raise WorkspaceError(f"{label} changed while it was being verified")
        if len(data) != before.st_size:
            raise WorkspaceError(f"{label} size changed while it was being verified")
        return data

    def _write_atomic(self, path: Path, data: bytes) -> None:
        if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
            raise WorkspaceError("workspace write exceeded its file byte bound")
        self._mkdir_durable(path.parent)
        temporary = path.parent / f".temporary-{uuid.uuid4().hex}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        descriptor: int | None = None
        try:
            descriptor = os.open(temporary, flags, 0o600)
            view = memoryview(data)
            offset = 0
            while offset < len(view):
                offset += os.write(descriptor, view[offset:])
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            os.replace(temporary, path)
            self._fsync_directory(path.parent)
        except OSError as exc:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise WorkspaceError("workspace file could not be written durably") from exc

    def _mkdir_durable(self, path: Path) -> None:
        """Create missing directories and durably publish each directory entry."""

        missing: list[Path] = []
        cursor = path
        while not os.path.lexists(cursor):
            missing.append(cursor)
            if cursor == cursor.parent:
                break
            cursor = cursor.parent
        if os.path.lexists(cursor):
            cursor_stat = os.lstat(cursor)
            if stat.S_ISLNK(cursor_stat.st_mode) or not stat.S_ISDIR(cursor_stat.st_mode):
                raise WorkspaceError("workspace directory path is unsafe")
        for directory in reversed(missing):
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                directory_stat = os.lstat(directory)
                if stat.S_ISLNK(directory_stat.st_mode) or not stat.S_ISDIR(
                    directory_stat.st_mode
                ):
                    raise WorkspaceError("workspace directory path is unsafe") from None
            self._fsync_directory(directory)
            self._fsync_directory(directory.parent)

    def _replace_durable(self, source: Path, target: Path) -> None:
        source_parent = source.parent
        target_parent = target.parent
        self._mkdir_durable(target_parent)
        try:
            os.replace(source, target)
            self._fsync_directory(source_parent)
            if target_parent != source_parent:
                self._fsync_directory(target_parent)
        except OSError as exc:
            raise WorkspaceError("workspace path could not be renamed durably") from exc

    def _unlink_durable(self, path: Path, *, missing_ok: bool = False) -> None:
        try:
            path.unlink(missing_ok=missing_ok)
            self._fsync_directory(path.parent)
        except OSError as exc:
            raise WorkspaceError("workspace path could not be unlinked durably") from exc

    def _remove_path_durable(self, path: Path) -> None:
        """Remove a bounded tree without following links, syncing every parent."""

        try:
            path_stat = os.lstat(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise WorkspaceError("workspace path could not be inspected for removal") from exc
        if stat.S_ISDIR(path_stat.st_mode) and not stat.S_ISLNK(path_stat.st_mode):
            try:
                with os.scandir(path) as iterator:
                    children = sorted(iterator, key=lambda item: item.name)
            except OSError as exc:
                raise WorkspaceError("workspace directory could not be removed") from exc
            for child in children:
                self._remove_path_durable(Path(child.path))
            try:
                path.rmdir()
                self._fsync_directory(path.parent)
            except OSError as exc:
                raise WorkspaceError("workspace directory could not be removed durably") from exc
            return
        self._unlink_durable(path)

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        try:
            descriptor = os.open(path, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError as exc:
            if exc.errno not in {
                errno.EACCES,
                errno.EBADF,
                errno.EINVAL,
                getattr(errno, "ENOTSUP", errno.EINVAL),
            }:
                raise

    def _commit(self, manifest: WorkspaceManifest) -> None:
        entries = self._scan_entries()
        root_hash = self._tree_hash(entries, manifest)
        committed_manifest = replace(manifest, root_content_hash=root_hash)
        manifest_bytes = _json_file_bytes(committed_manifest.to_mapping())
        lock = {
            "schema": LOCK_SCHEMA,
            "workspace_schema": WORKSPACE_SCHEMA,
            "workspace_id": committed_manifest.workspace_id,
            "manifest_sha256": _sha256(manifest_bytes),
            "root_content_hash": root_hash,
            "entries": entries,
        }
        accepted = self._accepted_record_for_manifest(committed_manifest)
        export = self._build_export_manifest(
            manifest=committed_manifest,
            lock=lock,
            accepted=accepted,
        )
        pending_commit = {
            "schema": PENDING_COMMIT_SCHEMA,
            "manifest": committed_manifest.to_mapping(),
            "lock": lock,
            "export": export,
        }
        self._write_atomic(
            self.root / _PENDING_COMMIT_PATH,
            _json_file_bytes(pending_commit),
        )
        self._write_atomic(self.root / "workspace.json", manifest_bytes)
        self._write_atomic(self.root / "lock.json", _json_file_bytes(lock))
        self._write_atomic(
            self.root / "exports" / "manifest.json",
            _json_file_bytes(export),
        )
        self._manifest = committed_manifest
        self._lock = lock
        self._remove_pending_commit()
        self.verify()
        if self._operation_active:
            self._finish_operation()

    def _remove_pending_commit(self) -> None:
        try:
            self._unlink_durable(
                self.root / _PENDING_COMMIT_PATH,
                missing_ok=True,
            )
        except WorkspaceError as exc:
            raise WorkspaceError("pending workspace commit could not be finalized") from exc

    def _expected_export_manifest(self) -> dict[str, object]:
        if self._manifest is None or self._lock is None:
            raise WorkspaceError("workspace control files are not loaded")
        accepted = self._accepted_record_for_manifest(self._manifest)
        return self._build_export_manifest(
            manifest=self._manifest,
            lock=self._lock,
            accepted=accepted,
        )

    @staticmethod
    def _build_export_manifest(
        *,
        manifest: WorkspaceManifest,
        lock: Mapping[str, object],
        accepted: SourceRevision | None,
    ) -> dict[str, object]:
        manifest_bytes = _json_file_bytes(manifest.to_mapping())
        lock_bytes = _json_file_bytes(lock)
        body = {
            "schema": EXPORT_SCHEMA,
            "workspace_schema": WORKSPACE_SCHEMA,
            "workspace_id": manifest.workspace_id,
            "project_id": manifest.project_id,
            "root_content_hash": manifest.root_content_hash,
            "workspace_manifest_sha256": _sha256(manifest_bytes),
            "lock_sha256": _sha256(lock_bytes),
            "design_state_sha256": manifest.design_state_sha256,
            "toolchain_sha256": manifest.toolchain_sha256,
            "prompt_versions_sha256": manifest.prompt_versions_sha256,
            "model_routes_sha256": manifest.model_routes_sha256,
            "accepted_source_revision": manifest.accepted_source_revision,
            "accepted_source_content_hash": (
                None if accepted is None else accepted.source_content_hash
            ),
            "accepted_evidence_ids": (
                [] if accepted is None else list(accepted.accepted_evidence_ids)
            ),
            "publication_status": manifest.publication_status,
            "entries": lock["entries"],
        }
        return {**body, "export_sha256": _hash_json(body)}

    def _accepted_record_for_manifest(
        self,
        manifest: WorkspaceManifest,
    ) -> SourceRevision | None:
        accepted_id = manifest.accepted_source_revision
        if accepted_id is None:
            return None
        for record in self._read_revisions():
            if record.revision_id == accepted_id:
                if record.disposition is not CandidateDisposition.ACCEPTED:
                    raise WorkspaceError("accepted source revision has an invalid disposition")
                return record
        raise WorkspaceError("accepted source revision is missing")

    @staticmethod
    def _artifact_record_path(artifact_id: str) -> str:
        record_name = _sha256(artifact_id.encode("utf-8"))
        return f"artifacts/records/{record_name}.json"

    def _read_artifacts(self) -> list[ArtifactRecord]:
        data = self._read_regular(
            self.root / "artifacts" / "artifact-index.json",
            label="artifact index",
        )
        index_value = _strict_json(data, label="artifact index")
        index = _exact_keys(
            index_value,
            {"schema", "records"},
            label="artifact index",
        )
        if index["schema"] != ARTIFACT_INDEX_SCHEMA:
            raise WorkspaceError("artifact index schema is unsupported")
        raw_records = index["records"]
        if not isinstance(raw_records, list) or len(raw_records) > MAX_INDEX_ENTRIES:
            raise WorkspaceError("artifact index records are invalid")
        records: list[ArtifactRecord] = []
        previous = ""
        content_by_digest: dict[str, bytes] = {}
        for raw_entry in raw_records:
            entry = _exact_keys(
                raw_entry,
                {
                    "artifact_id",
                    "record_path",
                    "record_sha256",
                    "content_path",
                    "content_sha256",
                    "size_bytes",
                },
                label="artifact index entry",
            )
            artifact_id = _identifier(entry["artifact_id"], field_name="artifact_id")
            if artifact_id <= previous:
                raise WorkspaceError("artifact index order is invalid")
            previous = artifact_id
            expected_record_path = self._artifact_record_path(artifact_id)
            record_path = _portable_relative_path(
                entry["record_path"],
                field_name="artifact record path",
            )
            if record_path != expected_record_path:
                raise WorkspaceError("artifact index record path is invalid")
            record_data = self._read_regular(
                self.root / record_path,
                label=f"artifact record {artifact_id}",
            )
            if _sha256(record_data) != _sha(
                entry["record_sha256"],
                field_name="artifact record hash",
            ):
                raise WorkspaceError("artifact record hash does not match its bytes")
            record = _artifact_from_mapping(
                _strict_json(record_data, label=f"artifact record {artifact_id}")
            )
            content_path = _portable_relative_path(
                entry["content_path"],
                field_name="artifact content path",
            )
            content_sha = _sha(
                entry["content_sha256"],
                field_name="artifact content hash",
            )
            size = entry["size_bytes"]
            if (
                isinstance(size, bool)
                or not isinstance(size, int)
                or not 0 <= size <= MAX_FILE_BYTES
            ):
                raise WorkspaceError("artifact index size is invalid")
            if (
                record.artifact_id != artifact_id
                or record.content_path != content_path
                or record.sha256 != content_sha
                or record.size_bytes != size
            ):
                raise WorkspaceError("artifact index binding is invalid")
            content = content_by_digest.get(content_sha)
            if content is None:
                content = self._read_regular(
                    self.root / content_path,
                    label=f"artifact content {artifact_id}",
                )
                content_by_digest[content_sha] = content
            if len(content) != record.size_bytes or _sha256(content) != record.sha256:
                raise WorkspaceError("artifact content does not match its record")
            records.append(record)
        def flat_regular_files(directory: Path, *, label: str) -> set[str]:
            try:
                with os.scandir(directory) as iterator:
                    children = list(iterator)
            except OSError as exc:
                raise WorkspaceError(f"{label} could not be enumerated") from exc
            paths: set[str] = set()
            for child in children:
                child_stat = child.stat(follow_symlinks=False)
                if (
                    stat.S_ISLNK(child_stat.st_mode)
                    or not stat.S_ISREG(child_stat.st_mode)
                    or child_stat.st_nlink != 1
                ):
                    raise WorkspaceError(f"{label} contains an unsafe path")
                paths.add(Path(child.path).relative_to(self.root).as_posix())
            return paths

        expected_content_paths = {record.content_path for record in records}
        actual_content_paths = flat_regular_files(
            self.root / "artifacts" / "content",
            label="artifact content store",
        )
        if actual_content_paths != expected_content_paths:
            raise WorkspaceError("artifact content store contains unindexed bytes")
        expected_record_paths = {
            self._artifact_record_path(record.artifact_id) for record in records
        }
        actual_record_paths = flat_regular_files(
            self.root / "artifacts" / "records",
            label="artifact record store",
        )
        if actual_record_paths != expected_record_paths:
            raise WorkspaceError("artifact record store contains unindexed records")
        return records

    def _write_artifact_index(self, records: Sequence[ArtifactRecord]) -> None:
        entries: list[dict[str, object]] = []
        for record in records:
            record_path = self._artifact_record_path(record.artifact_id)
            record_bytes = _json_file_bytes(record.to_mapping())
            entries.append(
                {
                    "artifact_id": record.artifact_id,
                    "record_path": record_path,
                    "record_sha256": _sha256(record_bytes),
                    "content_path": record.content_path,
                    "content_sha256": record.sha256,
                    "size_bytes": record.size_bytes,
                }
            )
        self._write_atomic(
            self.root / "artifacts" / "artifact-index.json",
            _json_file_bytes(
                {
                    "schema": ARTIFACT_INDEX_SCHEMA,
                    "records": entries,
                }
            ),
        )

    def _verify_artifact_hashes(
        self,
        hashes: Mapping[str, str],
        *,
        field_name: str,
    ) -> None:
        artifact_hashes = {
            record.artifact_id: record.sha256 for record in self._read_artifacts()
        }
        for artifact_id, digest in hashes.items():
            if artifact_hashes.get(artifact_id) != digest:
                raise WorkspaceError(
                    f"{field_name} references missing or mismatched artifact bytes"
                )

    def _validate_plugin_registration(
        self,
        registration: Mapping[str, object],
        *,
        artifacts: Sequence[ArtifactRecord] | None = None,
    ) -> None:
        """Revalidate a checkpoint plugin against its persisted manifest bytes."""

        available = list(self._read_artifacts() if artifacts is None else artifacts)
        content_hash = registration["content_hash"]
        manifests = [
            artifact
            for artifact in available
            if artifact.sha256 == content_hash
            and artifact.artifact_type.endswith("plugin-manifest")
        ]
        if not manifests:
            raise WorkspaceError(
                "checkpoint plugin registration content is not persisted as a plugin manifest"
            )
        valid_manifest = False
        for artifact in manifests:
            data = self._read_regular(
                self.root / artifact.content_path,
                label=f"plugin manifest artifact {artifact.artifact_id}",
            )
            try:
                decoded = json.loads(data)
                normalized = _normalize_json(
                    decoded,
                    field_name="plugin manifest artifact",
                )
            except (UnicodeDecodeError, json.JSONDecodeError, WorkspaceError):
                continue
            if canonical_json_bytes(normalized) != data or not isinstance(normalized, dict):
                continue
            manifest = normalized.get("payload", normalized)
            if not isinstance(manifest, dict):
                continue
            if manifest.get("plugin_id") != registration["plugin_id"]:
                continue
            if any(
                field_name in registration
                and manifest.get(field_name) != registration[field_name]
                for field_name in ("version", "sdk_version")
            ):
                continue
            valid_manifest = True
            break
        if not valid_manifest:
            raise WorkspaceError(
                "checkpoint plugin registration does not match persisted manifest bytes"
            )

    def _read_revisions(self) -> list[SourceRevision]:
        data = self._read_regular(
            self.root / "revisions" / "revisions.jsonl",
            label="source revision ledger",
        )
        if not data:
            return []
        if not data.endswith(b"\n"):
            raise WorkspaceError("source revision ledger is not canonical JSON Lines")
        records: list[SourceRevision] = []
        for index, line in enumerate(data.splitlines(keepends=True)):
            value = _strict_json(line, label=f"source revision ledger line {index + 1}")
            records.append(_revision_from_mapping(value))
        return records

    def _write_revisions(self, records: Sequence[SourceRevision]) -> None:
        data = b"".join(_json_file_bytes(record.to_mapping()) for record in records)
        self._write_atomic(self.root / "revisions" / "revisions.jsonl", data)
        lineage = {
            "schema": LINEAGE_SCHEMA,
            "accepted_source_revision": next(
                (
                    record.revision_id
                    for record in records
                    if record.disposition is CandidateDisposition.ACCEPTED
                ),
                None,
            ),
            "revisions": [
                {
                    "revision_id": record.revision_id,
                    "parent_revision_id": record.parent_revision_id,
                    "base_accepted_revision": record.base_accepted_revision,
                    "disposition": record.disposition.value,
                }
                for record in records
            ],
            "acceptance_history": [
                {
                    "revision_id": record.revision_id,
                    "accepted_at": record.accepted_at,
                    "acceptance_ordinal": record.acceptance_ordinal,
                    "evidence_ids": list(record.accepted_evidence_ids),
                }
                for record in sorted(
                    (item for item in records if item.acceptance_ordinal is not None),
                    key=lambda item: item.acceptance_ordinal or 0,
                )
            ],
        }
        self._write_atomic(
            self.root / "revisions" / "lineage.json",
            _json_file_bytes(lineage),
        )

    def _candidate_root(self, revision: SourceRevision) -> Path:
        return (
            self.root
            / "candidates"
            / revision.disposition.value
            / revision.revision_id
        )

    def _candidate_contents(self, revision: SourceRevision) -> dict[str, bytes]:
        result: dict[str, bytes] = {}
        root = self._candidate_root(revision) / "files"
        actual_paths: set[str] = set()
        stack = [root]
        while stack:
            directory = stack.pop()
            try:
                with os.scandir(directory) as iterator:
                    children = sorted(iterator, key=lambda item: item.name)
            except OSError as exc:
                raise WorkspaceError("candidate source snapshot is unavailable") from exc
            for child in children:
                child_stat = child.stat(follow_symlinks=False)
                if stat.S_ISLNK(child_stat.st_mode):
                    raise WorkspaceError("candidate source snapshot contains a symbolic link")
                child_path = Path(child.path)
                if stat.S_ISDIR(child_stat.st_mode):
                    stack.append(child_path)
                elif stat.S_ISREG(child_stat.st_mode):
                    relative = child_path.relative_to(root).as_posix()
                    logical_path = _source_path(
                        relative,
                        field_name="candidate source snapshot path",
                    )
                    actual_paths.add(logical_path)
                else:
                    raise WorkspaceError("candidate source snapshot contains an unsafe path")
        if actual_paths != set(revision.full_file_hashes):
            raise WorkspaceError("candidate source snapshot has missing or unexpected files")
        for logical_path, expected_hash in revision.full_file_hashes.items():
            relative = logical_path.removeprefix("source/")
            data = self._read_regular(
                root / relative,
                label=f"candidate source {logical_path}",
            )
            if _sha256(data) != expected_hash:
                raise WorkspaceError("candidate source hash does not match its revision")
            result[logical_path] = data
        return result

    def _materialize_source(self, revision: SourceRevision) -> None:
        source_root = self.root / "source"
        for module in sorted(_SOURCE_MODULES):
            self._clear_directory(source_root / module)
        for logical_path, content in self._candidate_contents(revision).items():
            target = self.root / logical_path
            self._mkdir_durable(target.parent)
            self._write_atomic(target, content)

    def _clear_directory(self, root: Path) -> None:
        try:
            with os.scandir(root) as iterator:
                children = list(iterator)
        except OSError as exc:
            raise WorkspaceError("live source directory could not be enumerated") from exc
        for child in children:
            child_stat = child.stat(follow_symlinks=False)
            if stat.S_ISLNK(child_stat.st_mode):
                raise WorkspaceError("live source directory contains a symbolic link")
            path = Path(child.path)
            if stat.S_ISDIR(child_stat.st_mode):
                self._clear_directory(path)
                try:
                    path.rmdir()
                    self._fsync_directory(path.parent)
                except OSError as exc:
                    raise WorkspaceError(
                        "live source directory could not be removed durably"
                    ) from exc
            elif stat.S_ISREG(child_stat.st_mode) and child_stat.st_nlink == 1:
                self._unlink_durable(path)
            else:
                raise WorkspaceError("live source directory contains an unsafe path")

    def _read_evidence_records(self) -> list[EvidenceRecord]:
        index_data = self._read_regular(
            self.root / "evidence" / "requirement-evidence.json",
            label="evidence index",
        )
        index_value = _strict_json(index_data, label="evidence index")
        index = _exact_keys(index_value, {"schema", "records"}, label="evidence index")
        if index["schema"] != EVIDENCE_INDEX_SCHEMA:
            raise WorkspaceError("evidence index schema is unsupported")
        if not isinstance(index["records"], list):
            raise WorkspaceError("evidence index records are invalid")
        result: list[EvidenceRecord] = []
        previous = ""
        for item in index["records"]:
            entry = _exact_keys(
                item,
                {
                    "evidence_id",
                    "path",
                    "sha256",
                    "requirement_ids",
                    "revision_id",
                    "status",
                },
                label="evidence index entry",
            )
            evidence_id = _identifier(entry["evidence_id"], field_name="evidence_id")
            expected_path = f"evidence/records/{evidence_id}.json"
            path = _portable_relative_path(entry["path"], field_name="evidence index path")
            if path != expected_path or evidence_id <= previous:
                raise WorkspaceError("evidence index order or path is invalid")
            previous = evidence_id
            data = self._read_regular(self.root / path, label=f"evidence {evidence_id}")
            if _sha256(data) != _sha(entry["sha256"], field_name="evidence index hash"):
                raise WorkspaceError("evidence index hash does not match its record")
            record = _evidence_from_stored_mapping(
                _strict_json(data, label=f"evidence {evidence_id}")
            )
            if (
                record.evidence_id != evidence_id
                or list(record.requirement_ids) != entry["requirement_ids"]
                or record.revision_id != entry["revision_id"]
                or record.status.value != entry["status"]
            ):
                raise WorkspaceError("evidence index binding is invalid")
            result.append(record)
        return result

    def _write_evidence_index(self, records: Sequence[EvidenceRecord]) -> None:
        entries = []
        for record in records:
            assert record.evidence_id is not None
            path = f"evidence/records/{record.evidence_id}.json"
            data = _json_file_bytes(record.to_mapping())
            entries.append(
                {
                    "evidence_id": record.evidence_id,
                    "path": path,
                    "sha256": _sha256(data),
                    "requirement_ids": list(record.requirement_ids),
                    "revision_id": record.revision_id,
                    "status": record.status.value,
                }
            )
        self._write_atomic(
            self.root / "evidence" / "requirement-evidence.json",
            _json_file_bytes(
                {
                    "schema": EVIDENCE_INDEX_SCHEMA,
                    "records": entries,
                }
            ),
        )

    def _read_checkpoints(self) -> list[CheckpointRecord]:
        data = self._read_regular(
            self.root / "checkpoints" / "checkpoint-index.json",
            label="checkpoint index",
        )
        index_value = _strict_json(data, label="checkpoint index")
        index = _exact_keys(
            index_value,
            {"schema", "records"},
            label="checkpoint index",
        )
        if index["schema"] != CHECKPOINT_INDEX_SCHEMA:
            raise WorkspaceError("checkpoint index schema is unsupported")
        if not isinstance(index["records"], list):
            raise WorkspaceError("checkpoint index records are invalid")
        result: list[CheckpointRecord] = []
        previous = ""
        for item in index["records"]:
            entry = _exact_keys(
                item,
                {
                    "checkpoint_id",
                    "path",
                    "sha256",
                    "accepted_source_revision",
                    "source_revision_id",
                    "cancelled",
                },
                label="checkpoint index entry",
            )
            checkpoint_id = _identifier(entry["checkpoint_id"], field_name="checkpoint_id")
            expected_path = f"checkpoints/{checkpoint_id}.json"
            path = _portable_relative_path(entry["path"], field_name="checkpoint index path")
            if path != expected_path or checkpoint_id <= previous:
                raise WorkspaceError("checkpoint index order or path is invalid")
            previous = checkpoint_id
            checkpoint_data = self._read_regular(
                self.root / path,
                label=f"checkpoint {checkpoint_id}",
            )
            if _sha256(checkpoint_data) != _sha(
                entry["sha256"],
                field_name="checkpoint index hash",
            ):
                raise WorkspaceError("checkpoint index hash does not match its record")
            checkpoint = _checkpoint_from_stored_mapping(
                _strict_json(checkpoint_data, label=f"checkpoint {checkpoint_id}")
            )
            if (
                checkpoint.checkpoint_id != checkpoint_id
                or checkpoint.accepted_source_revision != entry["accepted_source_revision"]
                or checkpoint.source_revision_id != entry["source_revision_id"]
                or checkpoint.cancelled != entry["cancelled"]
            ):
                raise WorkspaceError("checkpoint index binding is invalid")
            result.append(checkpoint)
        return result

    def _write_checkpoint_index(self, records: Sequence[CheckpointRecord]) -> None:
        entries = []
        for record in records:
            assert record.checkpoint_id is not None
            path = f"checkpoints/{record.checkpoint_id}.json"
            data = _json_file_bytes(record.to_mapping())
            entries.append(
                {
                    "checkpoint_id": record.checkpoint_id,
                    "path": path,
                    "sha256": _sha256(data),
                    "accepted_source_revision": record.accepted_source_revision,
                    "source_revision_id": record.source_revision_id,
                    "cancelled": record.cancelled,
                }
            )
        self._write_atomic(
            self.root / "checkpoints" / "checkpoint-index.json",
            _json_file_bytes(
                {
                    "schema": CHECKPOINT_INDEX_SCHEMA,
                    "records": entries,
                }
            ),
        )

    def _verify_publication(
        self,
        *,
        revisions: Mapping[str, SourceRevision],
        evidence_records: Sequence[EvidenceRecord],
        created_at: datetime,
        last_modified_at: datetime,
        allow_legacy_publication_migration: bool,
    ) -> None:
        """Recompute a persisted publication from governed workspace state."""

        from .publication import (
            CheckStatus,
            EvidenceProducerKind,
            EvidenceRecord as PublicationEvidenceRecord,
            EvidenceResult,
            PublicationCandidate,
            PublicationGate,
            PublicationStatus,
            RequirementEvidenceRule,
        )

        assert self._manifest is not None
        publication_path = self.root / "exports" / "publication.json"
        publication_exists = os.path.lexists(publication_path)
        should_exist = self._manifest.publication_status != PublicationStatus.DRAFT.value
        if publication_exists != should_exist:
            raise WorkspaceError(
                "publication record presence does not match publication status"
            )
        if not should_exist:
            return
        publication_value = _strict_json(
            self._read_regular(publication_path, label="publication record"),
            label="publication record",
        )
        publication = _exact_keys(
            publication_value,
            {
                "schema",
                "candidate",
                "requested_status",
                "decision",
                "published_at",
                "publication_sha256",
            },
            label="publication record",
        )
        if publication["schema"] not in {
            _LEGACY_PUBLICATION_SCHEMA,
            PUBLICATION_SCHEMA,
        }:
            raise WorkspaceError("publication schema is unsupported")
        legacy_publication = (
            publication["schema"] == _LEGACY_PUBLICATION_SCHEMA
        )
        publication_body = dict(publication)
        persisted_publication_hash = _sha(
            publication_body.pop("publication_sha256"),
            field_name="publication_sha256",
        )
        if _hash_json(publication_body) != persisted_publication_hash:
            raise WorkspaceError("publication record hash is invalid")
        try:
            requested_status = PublicationStatus(publication["requested_status"])
        except (TypeError, ValueError) as exc:
            raise WorkspaceError("persisted publication status is unsupported") from exc
        if (
            requested_status is PublicationStatus.DRAFT
            or requested_status.value != self._manifest.publication_status
        ):
            raise WorkspaceError("persisted publication status differs from workspace status")
        published_at = _timestamp_value(
            publication["published_at"],
            field_name="published_at",
        )
        published_time = _timestamp_datetime(published_at)
        if published_time < created_at or published_time > last_modified_at:
            raise WorkspaceError("publication timestamp is outside workspace history")

        candidate_value = _exact_keys(
            publication["candidate"],
            {
                "candidate_id",
                "revision_id",
                "checks",
                "requirements",
                "evidence",
                "artifact_hashes",
                "configuration_ids",
                "blocking_diagnostics",
            },
            label="persisted publication candidate",
        )
        raw_checks = candidate_value["checks"]
        if not isinstance(raw_checks, dict):
            raise WorkspaceError("persisted publication checks must be an object")
        try:
            checks = {
                _text(name, field_name="publication check name"): CheckStatus(value)
                for name, value in raw_checks.items()
            }
        except (TypeError, ValueError) as exc:
            raise WorkspaceError("persisted publication check is invalid") from exc
        raw_requirements = candidate_value["requirements"]
        if not isinstance(raw_requirements, list):
            raise WorkspaceError("persisted publication requirements must be a list")
        requirements: list[RequirementEvidenceRule] = []
        for index, raw_rule in enumerate(raw_requirements):
            if not isinstance(raw_rule, Mapping):
                raise WorkspaceError(
                    f"persisted publication requirement {index} must be an object"
                )
            required_rule_fields = {
                "requirement_id",
                "accepted_evidence_types",
                "mandatory",
                "required_configuration_ids",
                "allow_human_review",
            }
            binding_rule_fields = {
                "accepted_methods",
                "required_criterion_ids",
                "required_input_hashes",
            }
            if not legacy_publication:
                required_rule_fields |= binding_rule_fields
            if (
                not required_rule_fields <= set(raw_rule)
                or set(raw_rule)
                - required_rule_fields
                - binding_rule_fields
            ):
                raise WorkspaceError(
                    f"persisted publication requirement {index} has invalid fields"
                )
            rule = raw_rule
            mandatory = rule["mandatory"]
            allow_human_review = rule["allow_human_review"]
            if not isinstance(mandatory, bool) or not isinstance(
                allow_human_review,
                bool,
            ):
                raise WorkspaceError("persisted publication rule booleans are invalid")
            try:
                requirements.append(
                    RequirementEvidenceRule(
                        requirement_id=_text(
                            rule["requirement_id"],
                            field_name=f"requirements[{index}].requirement_id",
                        ),
                        accepted_evidence_types=_string_sequence(
                            rule["accepted_evidence_types"],
                            field_name=(
                                f"requirements[{index}].accepted_evidence_types"
                            ),
                            require_nonempty=True,
                        ),
                        mandatory=mandatory,
                        required_configuration_ids=_string_sequence(
                            rule["required_configuration_ids"],
                            field_name=(
                                f"requirements[{index}].required_configuration_ids"
                            ),
                        ),
                        accepted_methods=_string_sequence(
                            rule.get("accepted_methods", ()),
                            field_name=(
                                f"requirements[{index}].accepted_methods"
                            ),
                        ),
                        required_input_hashes=tuple(
                            _sha(
                                digest,
                                field_name=(
                                    f"requirements[{index}].required_input_hashes"
                                ),
                            )
                            for digest in _string_sequence(
                                rule.get("required_input_hashes", ()),
                                field_name=(
                                    f"requirements[{index}].required_input_hashes"
                                ),
                            )
                        ),
                        required_criterion_ids=_string_sequence(
                            rule.get("required_criterion_ids", ()),
                            field_name=(
                                f"requirements[{index}].required_criterion_ids"
                            ),
                        ),
                        allow_human_review=allow_human_review,
                    )
                )
            except ValueError as exc:
                raise WorkspaceError("persisted publication requirement is invalid") from exc

        raw_evidence = candidate_value["evidence"]
        if not isinstance(raw_evidence, list):
            raise WorkspaceError("persisted publication evidence must be a list")
        publication_evidence: list[PublicationEvidenceRecord] = []
        publication_evidence_fields = {
            "configuration_ids",
            "criterion_ids",
            "evidence_id",
            "evidence_type",
            "human_review_status",
            "input_hashes",
            "limitations",
            "method",
            "output_hashes",
            "producer",
            "producer_kind",
            "requirement_ids",
            "result",
            "revision_id",
            "timestamp",
            "tool_id",
            "tool_version",
            "units",
        }
        for index, raw_record in enumerate(raw_evidence):
            if not isinstance(raw_record, Mapping):
                raise WorkspaceError(
                    f"persisted publication evidence {index} must be an object"
                )
            required_evidence_fields = set(publication_evidence_fields)
            if legacy_publication:
                required_evidence_fields -= {"criterion_ids"}
            if (
                not required_evidence_fields <= set(raw_record)
                or set(raw_record) - publication_evidence_fields
            ):
                raise WorkspaceError(
                    f"persisted publication evidence {index} has invalid fields"
                )
            record = raw_record
            units = record["units"]
            if units is not None:
                units = _text(units, field_name=f"evidence[{index}].units")
            try:
                publication_evidence.append(
                    PublicationEvidenceRecord(
                        evidence_id=_text(
                            record["evidence_id"],
                            field_name=f"evidence[{index}].evidence_id",
                        ),
                        evidence_type=_text(
                            record["evidence_type"],
                            field_name=f"evidence[{index}].evidence_type",
                        ),
                        producer=_text(
                            record["producer"],
                            field_name=f"evidence[{index}].producer",
                        ),
                        producer_kind=EvidenceProducerKind(record["producer_kind"]),
                        tool_id=_text(
                            record["tool_id"],
                            field_name=f"evidence[{index}].tool_id",
                        ),
                        tool_version=_text(
                            record["tool_version"],
                            field_name=f"evidence[{index}].tool_version",
                        ),
                        input_hashes=tuple(
                            _sha(
                                digest,
                                field_name=f"evidence[{index}].input_hashes",
                            )
                            for digest in _string_sequence(
                                record["input_hashes"],
                                field_name=f"evidence[{index}].input_hashes",
                            )
                        ),
                        output_hashes=tuple(
                            _sha(
                                digest,
                                field_name=f"evidence[{index}].output_hashes",
                            )
                            for digest in _string_sequence(
                                record["output_hashes"],
                                field_name=f"evidence[{index}].output_hashes",
                            )
                        ),
                        units=units,
                        method=_text(
                            record["method"],
                            field_name=f"evidence[{index}].method",
                        ),
                        timestamp=_timestamp_value(
                            record["timestamp"],
                            field_name=f"evidence[{index}].timestamp",
                        ),
                        requirement_ids=_string_sequence(
                            record["requirement_ids"],
                            field_name=f"evidence[{index}].requirement_ids",
                            require_nonempty=True,
                        ),
                        result=EvidenceResult(record["result"]),
                        revision_id=_text(
                            record["revision_id"],
                            field_name=f"evidence[{index}].revision_id",
                        ),
                        configuration_ids=_string_sequence(
                            record["configuration_ids"],
                            field_name=f"evidence[{index}].configuration_ids",
                        ),
                        criterion_ids=_string_sequence(
                            record.get("criterion_ids", ()),
                            field_name=f"evidence[{index}].criterion_ids",
                        ),
                        limitations=_string_sequence(
                            record["limitations"],
                            field_name=f"evidence[{index}].limitations",
                        ),
                        human_review_status=_text(
                            record["human_review_status"],
                            field_name=f"evidence[{index}].human_review_status",
                        ),
                    )
                )
            except (TypeError, ValueError) as exc:
                raise WorkspaceError("persisted publication evidence is invalid") from exc
        try:
            candidate = PublicationCandidate(
                candidate_id=_text(
                    candidate_value["candidate_id"],
                    field_name="publication candidate_id",
                ),
                revision_id=_text(
                    candidate_value["revision_id"],
                    field_name="publication revision_id",
                ),
                checks=checks,
                requirements=tuple(requirements),
                evidence=tuple(publication_evidence),
                artifact_hashes=_hash_mapping(
                    candidate_value["artifact_hashes"],
                    field_name="publication artifact_hashes",
                ),
                configuration_ids=_string_sequence(
                    candidate_value["configuration_ids"],
                    field_name="publication configuration_ids",
                ),
                blocking_diagnostics=_string_sequence(
                    candidate_value["blocking_diagnostics"],
                    field_name="publication blocking_diagnostics",
                ),
            )
        except (TypeError, ValueError) as exc:
            raise WorkspaceError("persisted publication candidate is invalid") from exc

        accepted_id = self._manifest.accepted_source_revision
        accepted = None if accepted_id is None else revisions.get(accepted_id)
        if (
            accepted is None
            or candidate.revision_id != accepted.revision_id
            or candidate.candidate_id
            != "candidate-" + accepted.revision_id.removeprefix("revision-")
            or dict(candidate.artifact_hashes) != dict(accepted.artifact_hashes)
        ):
            raise WorkspaceError("persisted publication is not bound to accepted source")
        self._verify_artifact_hashes(
            candidate.artifact_hashes,
            field_name="publication artifact_hashes",
        )

        expected_rules, design_requirement_evidence = _design_requirement_rules(
            self._manifest.design_state.get("requirements"),
            rule_type=RequirementEvidenceRule,
            field_name="design-state requirements",
        )
        if tuple(expected_rules) != candidate.requirements:
            raise WorkspaceError("persisted publication requirements differ from design state")

        raw_configurations = self._manifest.design_state.get("configurations", [])
        if not isinstance(raw_configurations, list):
            raise WorkspaceError("design-state configurations are invalid")
        expected_configurations: list[str] = []
        for raw_configuration in raw_configurations:
            if isinstance(raw_configuration, str):
                configuration_id = raw_configuration
            elif isinstance(raw_configuration, Mapping):
                configuration_id = raw_configuration.get("id")
            else:
                configuration_id = None
            expected_configurations.append(
                _text(configuration_id, field_name="configuration id")
            )
        if tuple(expected_configurations) != candidate.configuration_ids:
            raise WorkspaceError(
                "persisted publication configurations differ from design state"
            )

        stored_evidence = {
            record.evidence_id: record for record in evidence_records
        }
        candidate_evidence_ids = {
            record.evidence_id for record in candidate.evidence
        }
        if (
            candidate_evidence_ids != set(accepted.accepted_evidence_ids)
            or not candidate_evidence_ids
        ):
            raise WorkspaceError("persisted publication evidence differs from acceptance")
        expected_checks = {
            name: status.value for name, status in candidate.checks.items()
        }
        for publication_record in candidate.evidence:
            stored = stored_evidence.get(publication_record.evidence_id)
            if stored is None:
                raise WorkspaceError("persisted publication evidence is missing")
            configurations = _string_sequence(
                stored.payload.get("configuration_ids", []),
                field_name="evidence configuration_ids",
            )
            criteria = _string_sequence(
                stored.payload.get("criterion_ids", []),
                field_name="evidence criterion_ids",
            )
            expected_producer_kind = (
                EvidenceProducerKind.HUMAN
                if stored.human_reviewed
                else EvidenceProducerKind.ENGINEERING_TOOL
            )
            if (
                stored.evidence_type != publication_record.evidence_type
                or stored.revision_id != publication_record.revision_id
                or stored.status is not EvidenceStatus.PASS
                or publication_record.result is not EvidenceResult.PASS
                or publication_record.producer_kind is not expected_producer_kind
                or stored.producer != publication_record.producer
                or stored.tool != publication_record.tool_id
                or stored.tool_version != publication_record.tool_version
                or stored.method != publication_record.method
                or stored.timestamp != publication_record.timestamp
                or stored.units != publication_record.units
                or stored.limitations != publication_record.limitations
                or stored.requirement_ids != publication_record.requirement_ids
                or tuple(
                    stored.input_hashes[key] for key in sorted(stored.input_hashes)
                )
                != publication_record.input_hashes
                or tuple(
                    stored.output_hashes[key] for key in sorted(stored.output_hashes)
                )
                != publication_record.output_hashes
                or configurations != publication_record.configuration_ids
                or criteria != publication_record.criterion_ids
                or publication_record.human_review_status
                != ("approved" if stored.human_reviewed else "not_required")
            ):
                raise WorkspaceError("persisted publication evidence binding is invalid")
            raw_stored_checks = stored.payload.get("publication_checks")
            if not isinstance(raw_stored_checks, Mapping):
                raise WorkspaceError("publication evidence omits its governed check matrix")
            try:
                stored_checks = {
                    str(name): CheckStatus(value).value
                    for name, value in raw_stored_checks.items()
                }
            except (TypeError, ValueError) as exc:
                raise WorkspaceError(
                    "publication evidence check matrix is invalid"
                ) from exc
            if stored_checks != expected_checks:
                raise WorkspaceError(
                    "persisted publication checks differ from immutable evidence"
                )

        if legacy_publication:
            if allow_legacy_publication_migration:
                return
            raise WorkspaceError(
                "legacy publication requires migration to draft and "
                "re-verification"
            )
        recomputed = PublicationGate().evaluate(
            candidate,
            requested_status=requested_status,
        )
        recomputed, requirement_evidence_report = _decision_with_requirement_evidence(
            recomputed,
            candidate=candidate,
            requirements=design_requirement_evidence,
        )
        expected_decision = {
            "allowed": recomputed.allowed,
            "candidate_id": recomputed.candidate_id,
            "revision_id": recomputed.revision_id,
            "requested_status": recomputed.requested_status.value,
            "blocking_reasons": list(recomputed.blocking_reasons),
            "advisory_reasons": list(recomputed.advisory_reasons),
            "unverified_requirement_ids": list(
                recomputed.unverified_requirement_ids
            ),
            "evidence_ids": list(recomputed.evidence_ids),
            "manifest_hash": recomputed.manifest_hash,
            "requirement_evidence": requirement_evidence_report,
        }
        if not recomputed.allowed or publication["decision"] != expected_decision:
            raise WorkspaceError("persisted publication decision does not recompute")

    def _verify_semantics(
        self,
        *,
        manifest_bytes: bytes,
        lock_bytes: bytes,
        allow_legacy_publication_migration: bool,
    ) -> None:
        assert self._manifest is not None
        design_data = self._read_regular(
            self.root / "design" / "design-state.json",
            label="persisted design state",
        )
        design_value = _strict_json(design_data, label="persisted design state")
        if design_value != self._manifest.design_state:
            raise WorkspaceError("persisted design state differs from the manifest")

        artifacts = self._read_artifacts()
        artifact_hashes = {
            record.artifact_id: record.sha256 for record in artifacts
        }

        revisions = self._read_revisions()
        if len(revisions) != self._manifest.source_revision_count:
            raise WorkspaceError("source revision count does not match the manifest")
        by_id: dict[str, SourceRevision] = {}
        accepted_records: list[SourceRevision] = []
        acceptance_ordinals: set[int] = set()
        created_at = _timestamp_datetime(self._manifest.created_at)
        last_modified_at = _timestamp_datetime(self._manifest.last_modified_at)
        prior_revision_time: datetime | None = None
        accepted_history: list[SourceRevision] = []
        for revision in revisions:
            revision_time = _timestamp_datetime(revision.timestamp)
            if revision_time < created_at or revision_time > last_modified_at:
                raise WorkspaceError("source revision timestamp is outside workspace history")
            if prior_revision_time is not None and revision_time < prior_revision_time:
                raise WorkspaceError("source revision timestamps are not monotonic")
            prior_revision_time = revision_time
            if revision.revision_id in by_id:
                raise WorkspaceError("source revision ledger contains a duplicate identifier")
            if (
                revision.parent_revision_id is not None
                and revision.parent_revision_id not in by_id
            ):
                raise WorkspaceError("source revision parent must precede its child")
            if (
                revision.base_accepted_revision is not None
                and revision.base_accepted_revision not in by_id
            ):
                raise WorkspaceError("source revision accepted base must precede its child")
            if (
                revision.base_accepted_revision is not None
                and by_id[revision.base_accepted_revision].accepted_at is None
            ):
                raise WorkspaceError("source revision base was never an accepted source head")
            if revision.acceptance_ordinal is not None:
                if revision.acceptance_ordinal in acceptance_ordinals:
                    raise WorkspaceError("source acceptance ordinal is duplicated")
                acceptance_ordinals.add(revision.acceptance_ordinal)
                assert revision.accepted_at is not None
                accepted_time = _timestamp_datetime(revision.accepted_at)
                if accepted_time < revision_time or accepted_time > last_modified_at:
                    raise WorkspaceError("source acceptance timestamp is outside workspace history")
                accepted_history.append(revision)
            failed_outcome = (
                revision.cancelled
                or revision.failure_classification is not None
                or any(
                    value
                    in {
                        ValidationOutcome.FAIL.value,
                        ValidationOutcome.BLOCKED.value,
                        ValidationOutcome.CANCELLED.value,
                    }
                    for value in revision.outcomes.values()
                )
            )
            if failed_outcome and revision.disposition is not CandidateDisposition.FAILED:
                raise WorkspaceError("failed source outcome has an invalid disposition")
            if (
                revision.disposition
                in {CandidateDisposition.ACCEPTED, CandidateDisposition.SUPERSEDED}
                and (
                    failed_outcome
                    or any(
                        value != ValidationOutcome.PASS.value
                        for value in revision.outcomes.values()
                    )
                )
            ):
                raise WorkspaceError("accepted source history contains a non-passing candidate")
            if revision.disposition is CandidateDisposition.ACCEPTED:
                accepted_records.append(revision)
            for artifact_id, digest in revision.artifact_hashes.items():
                if artifact_hashes.get(artifact_id) != digest:
                    raise WorkspaceError(
                        "source revision references missing or mismatched artifact bytes"
                    )
            base_record = (
                by_id.get(revision.parent_revision_id)
                if revision.parent_revision_id is not None
                else by_id.get(revision.base_accepted_revision)
            )
            reconstructed = (
                {} if base_record is None else dict(base_record.full_file_hashes)
            )
            for path, digest in revision.changed_file_hashes.items():
                if digest is None:
                    if path not in reconstructed:
                        raise WorkspaceError("source revision deletes a nonexistent lineage path")
                    del reconstructed[path]
                else:
                    reconstructed[path] = digest
            if dict(sorted(reconstructed.items())) != dict(revision.full_file_hashes):
                raise WorkspaceError("source revision full snapshot is inconsistent with lineage")

            candidate_root = self._candidate_root(revision)
            candidate_data = self._read_regular(
                candidate_root / "candidate.json",
                label=f"candidate record {revision.revision_id}",
            )
            candidate_value = _strict_json(
                candidate_data,
                label=f"candidate record {revision.revision_id}",
            )
            if candidate_value != revision.to_mapping():
                raise WorkspaceError("candidate record differs from source revision ledger")
            candidate_contents = self._candidate_contents(revision)
            actual_hashes = {
                path: _sha256(content) for path, content in sorted(candidate_contents.items())
            }
            if actual_hashes != dict(revision.full_file_hashes):
                raise WorkspaceError("candidate source snapshot is incomplete")
            by_id[revision.revision_id] = revision
        if len(accepted_records) > 1:
            raise WorkspaceError("workspace has more than one accepted source head")
        accepted_id = accepted_records[0].revision_id if accepted_records else None
        if accepted_id != self._manifest.accepted_source_revision:
            raise WorkspaceError("accepted source head does not match the manifest")
        if acceptance_ordinals and acceptance_ordinals != set(
            range(1, max(acceptance_ordinals) + 1)
        ):
            raise WorkspaceError("source acceptance history has a gap")
        prior_acceptance_time: datetime | None = None
        for revision in sorted(
            accepted_history,
            key=lambda item: item.acceptance_ordinal or 0,
        ):
            assert revision.accepted_at is not None
            acceptance_time = _timestamp_datetime(revision.accepted_at)
            if (
                prior_acceptance_time is not None
                and acceptance_time < prior_acceptance_time
            ):
                raise WorkspaceError("source acceptance timestamps are not monotonic")
            prior_acceptance_time = acceptance_time

        lineage_data = self._read_regular(
            self.root / "revisions" / "lineage.json",
            label="source lineage",
        )
        lineage_value = _strict_json(lineage_data, label="source lineage")
        expected_lineage_data = {
            "schema": LINEAGE_SCHEMA,
            "accepted_source_revision": accepted_id,
            "revisions": [
                {
                    "revision_id": record.revision_id,
                    "parent_revision_id": record.parent_revision_id,
                    "base_accepted_revision": record.base_accepted_revision,
                    "disposition": record.disposition.value,
                }
                for record in revisions
            ],
            "acceptance_history": [
                {
                    "revision_id": record.revision_id,
                    "accepted_at": record.accepted_at,
                    "acceptance_ordinal": record.acceptance_ordinal,
                    "evidence_ids": list(record.accepted_evidence_ids),
                }
                for record in sorted(
                    (item for item in revisions if item.acceptance_ordinal is not None),
                    key=lambda item: item.acceptance_ordinal or 0,
                )
            ],
        }
        if lineage_value != expected_lineage_data:
            raise WorkspaceError("source lineage index is inconsistent")

        live_hashes = self._live_source_hashes()
        expected_live = (
            {}
            if accepted_id is None
            else dict(by_id[accepted_id].full_file_hashes)
        )
        if live_hashes != expected_live:
            raise WorkspaceError("live source tree does not match the accepted revision")

        evidence = self._read_evidence_records()
        if len(evidence) != self._manifest.evidence_count:
            raise WorkspaceError("evidence count does not match the manifest")
        evidence_ids = {record.evidence_id for record in evidence}
        for record in evidence:
            if record.revision_id not in by_id:
                raise WorkspaceError("evidence references an unknown source revision")
            assert record.timestamp is not None
            evidence_time = _timestamp_datetime(record.timestamp)
            if evidence_time < created_at or evidence_time > last_modified_at:
                raise WorkspaceError("evidence timestamp is outside workspace history")
            for artifact_id, digest in record.output_hashes.items():
                if artifact_hashes.get(artifact_id) != digest:
                    raise WorkspaceError(
                        "evidence references missing or mismatched output artifact bytes"
                    )
        for revision in revisions:
            if not set(revision.accepted_evidence_ids) <= evidence_ids:
                raise WorkspaceError("accepted source revision references missing evidence")
            for evidence_id in revision.accepted_evidence_ids:
                evidence_record = next(
                    item for item in evidence if item.evidence_id == evidence_id
                )
                if (
                    evidence_record.revision_id != revision.revision_id
                    or evidence_record.status is not EvidenceStatus.PASS
                    or not evidence_record.output_hashes
                ):
                    raise WorkspaceError("source acceptance evidence binding is invalid")
                assert revision.accepted_at is not None
                assert evidence_record.timestamp is not None
                if _timestamp_datetime(evidence_record.timestamp) > _timestamp_datetime(
                    revision.accepted_at
                ):
                    raise WorkspaceError("source acceptance predates its evidence")

        checkpoints = self._read_checkpoints()
        if len(checkpoints) != self._manifest.checkpoint_count:
            raise WorkspaceError("checkpoint count does not match the manifest")
        for checkpoint in checkpoints:
            assert checkpoint.timestamp is not None
            checkpoint_time = _timestamp_datetime(checkpoint.timestamp)
            if checkpoint_time < created_at or checkpoint_time > last_modified_at:
                raise WorkspaceError("checkpoint timestamp is outside workspace history")
            if (
                checkpoint.source_revision_id is not None
                and checkpoint.source_revision_id not in by_id
            ):
                raise WorkspaceError("checkpoint references an unknown source revision")
            accepted_at_checkpoint = checkpoint.accepted_source_revision
            if accepted_at_checkpoint is not None:
                accepted_record = by_id.get(accepted_at_checkpoint)
                if (
                    accepted_record is None
                    or accepted_record.accepted_at is None
                    or _timestamp_datetime(accepted_record.accepted_at)
                    > checkpoint_time
                ):
                    raise WorkspaceError(
                        "checkpoint accepted source is not valid in workspace history"
                    )
                assert accepted_record.acceptance_ordinal is not None
                if any(
                    later.acceptance_ordinal is not None
                    and later.acceptance_ordinal
                    > accepted_record.acceptance_ordinal
                    and later.accepted_at is not None
                    and _timestamp_datetime(later.accepted_at) < checkpoint_time
                    for later in revisions
                ):
                    raise WorkspaceError(
                        "checkpoint accepted source was not the current historical head"
                    )
            elif any(
                record.accepted_at is not None
                and _timestamp_datetime(record.accepted_at) <= checkpoint_time
                for record in revisions
            ):
                raise WorkspaceError(
                    "checkpoint omits the accepted source valid at its timestamp"
                )
            if checkpoint.source_revision_id is not None:
                source_record = by_id[checkpoint.source_revision_id]
                if accepted_at_checkpoint is None:
                    valid_source_binding = (
                        source_record.base_accepted_revision is None
                        and source_record.acceptance_ordinal is None
                    )
                else:
                    valid_source_binding = (
                        source_record.revision_id == accepted_at_checkpoint
                        or source_record.base_accepted_revision == accepted_at_checkpoint
                    )
                if not valid_source_binding:
                    raise WorkspaceError(
                        "checkpoint source revision is not based on its accepted source"
                    )
            for artifact_id, digest in checkpoint.artifact_hashes.items():
                if artifact_hashes.get(artifact_id) != digest:
                    raise WorkspaceError(
                        "checkpoint references missing or mismatched artifact bytes"
                    )
            for registration in checkpoint.plugin_registrations:
                self._validate_plugin_registration(
                    registration,
                    artifacts=artifacts,
                )

        self._verify_publication(
            revisions=by_id,
            evidence_records=evidence,
            created_at=created_at,
            last_modified_at=last_modified_at,
            allow_legacy_publication_migration=(
                allow_legacy_publication_migration
            ),
        )

        export_data = self._read_regular(
            self.root / "exports" / "manifest.json",
            label="export manifest",
        )
        export_value = _strict_json(export_data, label="export manifest")
        if export_value != self._expected_export_manifest():
            raise WorkspaceError("export manifest is stale or corrupt")
        if (
            self._read_regular(
                self.root / "workspace.json",
                label="workspace manifest",
            )
            != manifest_bytes
        ):
            raise WorkspaceError("workspace manifest changed during verification")
        if (
            self._read_regular(
                self.root / "lock.json",
                label="workspace lock",
            )
            != lock_bytes
        ):
            raise WorkspaceError("workspace lock changed during verification")

    def _live_source_hashes(self) -> dict[str, str]:
        result: dict[str, str] = {}
        source_root = self.root / "source"
        for module in sorted(_SOURCE_MODULES):
            module_root = source_root / module
            stack = [module_root]
            while stack:
                directory = stack.pop()
                try:
                    with os.scandir(directory) as iterator:
                        children = sorted(iterator, key=lambda item: item.name)
                except OSError as exc:
                    raise WorkspaceError("live source could not be enumerated") from exc
                for child in children:
                    child_stat = child.stat(follow_symlinks=False)
                    if stat.S_ISLNK(child_stat.st_mode):
                        raise WorkspaceError("live source contains a symbolic link")
                    path = Path(child.path)
                    if stat.S_ISDIR(child_stat.st_mode):
                        stack.append(path)
                    elif stat.S_ISREG(child_stat.st_mode):
                        relative = path.relative_to(self.root).as_posix()
                        data = self._read_regular(path, label=f"live source {relative}")
                        result[relative] = _sha256(data)
                    else:
                        raise WorkspaceError("live source contains an unsupported path")
        return dict(sorted(result.items()))


__all__ = [
    "ArtifactRecord",
    "CandidateDisposition",
    "CheckpointRecord",
    "EvidenceRecord",
    "EvidenceStatus",
    "GeneratedEngineeringWorkspace",
    "SourceCandidateMetadata",
    "SourceRevision",
    "ValidationOutcome",
    "WorkspaceError",
    "WorkspaceManifest",
    "canonical_json_bytes",
]
