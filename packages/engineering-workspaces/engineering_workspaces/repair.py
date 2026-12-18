"""Governed diagnostic routing and preservation checks for source repairs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Mapping

from .authoring_protocol import PromptKind

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RESERVATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_CHECKPOINT_SCHEMA = "lattice.repair-state/v2"


def _hash(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a full SHA-256 digest")
    normalized = value.removeprefix("sha256:").casefold()
    if not _SHA256.fullmatch(normalized):
        raise ValueError(f"{label} must be a full SHA-256 digest")
    return normalized


def _text(
    value: object,
    label: str,
    *,
    limit: int = 4096,
    pattern: re.Pattern[str] | None = None,
) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or (pattern is not None and pattern.fullmatch(value) is None)
    ):
        raise ValueError(f"{label} is invalid")
    return value


def _integer(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} is invalid")
    return value


def _boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} is invalid")
    return value


def _string_array(
    value: object,
    label: str,
    *,
    unique: bool = False,
    sorted_values: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    parsed = tuple(_text(item, f"{label} item") for item in value)
    if unique and len(set(parsed)) != len(parsed):
        raise ValueError(f"{label} contains duplicates")
    if sorted_values and tuple(sorted(parsed)) != parsed:
        raise ValueError(f"{label} must be sorted")
    return parsed


class RepairPromptKind(StrEnum):
    INITIAL_IMPLEMENTATION = "initial_implementation"
    COMPILER_SOURCE_POLICY = "compiler_source_policy"
    CAD_KERNEL_TOPOLOGY = "cad_kernel_topology"
    DIMENSIONAL_VERIFICATION = "dimensional"
    VISUAL_VERIFICATION = "visual"
    ASSEMBLY_INTERFERENCE = "assembly_interference"
    MANUFACTURING_RULE = "manufacturing"

    @property
    def authoring_prompt_kind(self) -> PromptKind:
        return PromptKind(self.value)


class DiagnosticClass(StrEnum):
    OUTPUT_SCHEMA_VIOLATION = "output_schema_violation"
    PATCH_BASE_HASH_MISMATCH = "patch_base_hash_mismatch"
    SOURCE_POLICY_VIOLATION = "source_policy_violation"
    SYNTAX_ERROR = "syntax_error"
    IMPORT_ERROR = "import_error"
    TYPE_ERROR = "type_error"
    MISSING_DEPENDENCY = "missing_dependency"
    RUNTIME_EXCEPTION = "runtime_exception"
    TIMEOUT = "timeout"
    MEMORY_EXHAUSTION = "memory_exhaustion"
    EXCESSIVE_ARTIFACT_GENERATION = "excessive_artifact_generation"
    CAD_KERNEL_EXCEPTION = "cad_kernel_exception"
    EMPTY_GEOMETRY = "empty_geometry"
    INVALID_SOLID = "invalid_solid"
    NON_MANIFOLD_GEOMETRY = "non_manifold_geometry"
    SELF_INTERSECTION = "self_intersection"
    TOPOLOGY_IDENTITY_LOSS = "topology_identity_loss"
    MISSING_BODY = "missing_body"
    MISSING_FEATURE = "missing_feature"
    WRONG_BODY_COUNT = "wrong_body_count"
    WRONG_PART_COUNT = "wrong_part_count"
    DIMENSIONAL_FAILURE = "dimensional_failure"
    UNIT_FAILURE = "unit_failure"
    MASS_PROPERTY_FAILURE = "mass_property_failure"
    VISUAL_OMISSION = "visual_omission"
    VISUAL_TRANSFORM_ERROR = "visual_transform_error"
    RENDER_FAILURE = "render_failure"
    ASSEMBLY_MATE_FAILURE = "assembly_mate_failure"
    STATIC_COLLISION = "static_collision"
    MOTION_COLLISION = "motion_collision"
    CLEARANCE_FAILURE = "clearance_failure"
    MANUFACTURING_RULE_FAILURE = "manufacturing_rule_failure"
    SOLVER_SETUP_FAILURE = "solver_setup_failure"
    SOLVER_CONVERGENCE_FAILURE = "solver_convergence_failure"
    UNSUPPORTED_ANALYSIS = "unsupported_analysis"
    PLUGIN_POLICY_FAILURE = "plugin_policy_failure"
    PLUGIN_TEST_FAILURE = "plugin_test_failure"
    NONDETERMINISTIC_RESULT = "nondeterministic_result"
    ARTIFACT_HASH_MISMATCH = "artifact_hash_mismatch"
    REQUIREMENT_REGRESSION = "requirement_regression"
    EVIDENCE_MISSING = "evidence_missing"
    CAPABILITY_LIMIT_REACHED = "capability_limit_reached"


_COMPILER_DIAGNOSTICS = frozenset(
    {
        DiagnosticClass.OUTPUT_SCHEMA_VIOLATION,
        DiagnosticClass.PATCH_BASE_HASH_MISMATCH,
        DiagnosticClass.SOURCE_POLICY_VIOLATION,
        DiagnosticClass.SYNTAX_ERROR,
        DiagnosticClass.IMPORT_ERROR,
        DiagnosticClass.TYPE_ERROR,
        DiagnosticClass.MISSING_DEPENDENCY,
        DiagnosticClass.PLUGIN_POLICY_FAILURE,
        DiagnosticClass.PLUGIN_TEST_FAILURE,
    }
)
_KERNEL_DIAGNOSTICS = frozenset(
    {
        DiagnosticClass.RUNTIME_EXCEPTION,
        DiagnosticClass.TIMEOUT,
        DiagnosticClass.MEMORY_EXHAUSTION,
        DiagnosticClass.EXCESSIVE_ARTIFACT_GENERATION,
        DiagnosticClass.CAD_KERNEL_EXCEPTION,
        DiagnosticClass.EMPTY_GEOMETRY,
        DiagnosticClass.INVALID_SOLID,
        DiagnosticClass.NON_MANIFOLD_GEOMETRY,
        DiagnosticClass.SELF_INTERSECTION,
        DiagnosticClass.TOPOLOGY_IDENTITY_LOSS,
        DiagnosticClass.MISSING_BODY,
        DiagnosticClass.MISSING_FEATURE,
        DiagnosticClass.WRONG_BODY_COUNT,
        DiagnosticClass.WRONG_PART_COUNT,
        DiagnosticClass.NONDETERMINISTIC_RESULT,
        DiagnosticClass.ARTIFACT_HASH_MISMATCH,
    }
)
_DIMENSIONAL_DIAGNOSTICS = frozenset(
    {
        DiagnosticClass.DIMENSIONAL_FAILURE,
        DiagnosticClass.UNIT_FAILURE,
        DiagnosticClass.MASS_PROPERTY_FAILURE,
        DiagnosticClass.SOLVER_SETUP_FAILURE,
        DiagnosticClass.SOLVER_CONVERGENCE_FAILURE,
        DiagnosticClass.UNSUPPORTED_ANALYSIS,
        DiagnosticClass.EVIDENCE_MISSING,
    }
)
_VISUAL_DIAGNOSTICS = frozenset(
    {
        DiagnosticClass.VISUAL_OMISSION,
        DiagnosticClass.VISUAL_TRANSFORM_ERROR,
        DiagnosticClass.RENDER_FAILURE,
    }
)
_ASSEMBLY_DIAGNOSTICS = frozenset(
    {
        DiagnosticClass.ASSEMBLY_MATE_FAILURE,
        DiagnosticClass.STATIC_COLLISION,
        DiagnosticClass.MOTION_COLLISION,
        DiagnosticClass.CLEARANCE_FAILURE,
    }
)


def route_diagnostic(diagnostic: DiagnosticClass) -> RepairPromptKind | None:
    if diagnostic in _COMPILER_DIAGNOSTICS:
        return RepairPromptKind.COMPILER_SOURCE_POLICY
    if diagnostic in _KERNEL_DIAGNOSTICS:
        return RepairPromptKind.CAD_KERNEL_TOPOLOGY
    if diagnostic in _DIMENSIONAL_DIAGNOSTICS:
        return RepairPromptKind.DIMENSIONAL_VERIFICATION
    if diagnostic in _VISUAL_DIAGNOSTICS:
        return RepairPromptKind.VISUAL_VERIFICATION
    if diagnostic in _ASSEMBLY_DIAGNOSTICS:
        return RepairPromptKind.ASSEMBLY_INTERFERENCE
    if diagnostic is DiagnosticClass.MANUFACTURING_RULE_FAILURE:
        return RepairPromptKind.MANUFACTURING_RULE
    if diagnostic is DiagnosticClass.REQUIREMENT_REGRESSION:
        return RepairPromptKind.COMPILER_SOURCE_POLICY
    if diagnostic is DiagnosticClass.CAPABILITY_LIMIT_REACHED:
        return None
    return RepairPromptKind.INITIAL_IMPLEMENTATION


@dataclass(frozen=True, slots=True)
class Diagnostic:
    diagnostic_id: str
    classification: DiagnosticClass
    message: str
    responsible_paths: tuple[str, ...]
    requirement_ids: tuple[str, ...]

    @property
    def prompt_kind(self) -> RepairPromptKind | None:
        return route_diagnostic(self.classification)


@dataclass(slots=True)
class RepairBudget:
    max_model_calls: int
    max_tokens: int
    max_attempts: int
    per_prompt_attempts: dict[RepairPromptKind, int]
    model_calls_used: int = 0
    tokens_used: int = 0
    tokens_reserved: int = 0
    attempts_used: int = 0
    prompt_attempts_used: dict[RepairPromptKind, int] = field(default_factory=dict)

    def can_reserve(
        self,
        prompt_kind: RepairPromptKind,
        *,
        token_limit: int,
    ) -> bool:
        token_limit = _integer(token_limit, "token_limit")
        try:
            prompt_kind = RepairPromptKind(prompt_kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("repair prompt kind is invalid") from exc
        prompt_used = self.prompt_attempts_used.get(prompt_kind, 0)
        prompt_limit = self.per_prompt_attempts.get(prompt_kind, 0)
        return not (
            self.model_calls_used + 1 > self.max_model_calls
            or self.tokens_used + self.tokens_reserved + token_limit
            > self.max_tokens
            or self.attempts_used + 1 > self.max_attempts
            or prompt_used + 1 > prompt_limit
        )

    def reserve(
        self,
        prompt_kind: RepairPromptKind,
        *,
        token_limit: int,
    ) -> bool:
        if not self.can_reserve(prompt_kind, token_limit=token_limit):
            return False
        prompt_kind = RepairPromptKind(prompt_kind)
        prompt_used = self.prompt_attempts_used.get(prompt_kind, 0)
        self.model_calls_used += 1
        self.tokens_reserved += token_limit
        self.attempts_used += 1
        self.prompt_attempts_used[prompt_kind] = prompt_used + 1
        return True

    def reconcile(
        self,
        *,
        token_limit: int,
        tokens_used: int | None,
    ) -> bool:
        """Settle a reservation, charging its full bound when usage is unknown."""

        token_limit = _integer(token_limit, "token_limit")
        if token_limit > self.tokens_reserved:
            raise ValueError("repair token reservation is not outstanding")
        if tokens_used is not None:
            tokens_used = _integer(tokens_used, "tokens_used")
        self.tokens_reserved -= token_limit
        exact = tokens_used is not None and tokens_used <= token_limit
        self.tokens_used += tokens_used if exact else token_limit
        return exact

    def consume(self, prompt_kind: RepairPromptKind, *, tokens: int) -> bool:
        """Compatibility helper for an immediately known, single-phase usage."""

        tokens = _integer(tokens, "tokens")
        if not self.reserve(prompt_kind, token_limit=tokens):
            return False
        if not self.reconcile(token_limit=tokens, tokens_used=tokens):
            raise AssertionError("known repair usage did not reconcile")
        return True

    def to_mapping(self) -> dict[str, object]:
        return {
            "max_model_calls": self.max_model_calls,
            "max_tokens": self.max_tokens,
            "max_attempts": self.max_attempts,
            "per_prompt_attempts": {
                kind.value: value
                for kind, value in sorted(
                    self.per_prompt_attempts.items(),
                    key=lambda item: item[0].value,
                )
            },
            "model_calls_used": self.model_calls_used,
            "tokens_used": self.tokens_used,
            "tokens_reserved": self.tokens_reserved,
            "attempts_used": self.attempts_used,
            "prompt_attempts_used": {
                kind.value: value
                for kind, value in sorted(
                    self.prompt_attempts_used.items(),
                    key=lambda item: item[0].value,
                )
            },
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> RepairBudget:
        expected = {
            "max_model_calls",
            "max_tokens",
            "max_attempts",
            "per_prompt_attempts",
            "model_calls_used",
            "tokens_used",
            "tokens_reserved",
            "attempts_used",
            "prompt_attempts_used",
        }
        if set(value) != expected:
            raise ValueError("repair budget checkpoint shape is invalid")

        def counters(raw: object, label: str) -> dict[RepairPromptKind, int]:
            if not isinstance(raw, Mapping):
                raise ValueError(f"{label} must be an object")
            result: dict[RepairPromptKind, int] = {}
            for key, item in raw.items():
                try:
                    kind = RepairPromptKind(key)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{label} prompt kind is invalid") from exc
                if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                    raise ValueError(f"{label} counter is invalid")
                result[kind] = item
            return result

        integer_fields = (
            "max_model_calls",
            "max_tokens",
            "max_attempts",
            "model_calls_used",
            "tokens_used",
            "tokens_reserved",
            "attempts_used",
        )
        parsed: dict[str, int] = {}
        for field_name in integer_fields:
            item = value[field_name]
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                raise ValueError(f"{field_name} is invalid")
            parsed[field_name] = item
        budget = cls(
            max_model_calls=parsed["max_model_calls"],
            max_tokens=parsed["max_tokens"],
            max_attempts=parsed["max_attempts"],
            per_prompt_attempts=counters(
                value["per_prompt_attempts"],
                "per_prompt_attempts",
            ),
            model_calls_used=parsed["model_calls_used"],
            tokens_used=parsed["tokens_used"],
            tokens_reserved=parsed["tokens_reserved"],
            attempts_used=parsed["attempts_used"],
            prompt_attempts_used=counters(
                value["prompt_attempts_used"],
                "prompt_attempts_used",
            ),
        )
        if (
            budget.model_calls_used > budget.max_model_calls
            or budget.tokens_used + budget.tokens_reserved > budget.max_tokens
            or budget.attempts_used > budget.max_attempts
            or any(
                used > budget.per_prompt_attempts.get(kind, 0)
                for kind, used in budget.prompt_attempts_used.items()
            )
            or budget.model_calls_used != budget.attempts_used
            or sum(budget.prompt_attempts_used.values())
            != budget.attempts_used
        ):
            raise ValueError("repair budget checkpoint exceeds configured limits")
        return budget


@dataclass(frozen=True, slots=True)
class RepairAttemptReservation:
    """One stable, checkpointed provider-call reservation."""

    reservation_id: str
    prompt_kind: RepairPromptKind
    token_limit: int
    completed: bool = False
    tokens_used: int | None = None
    usage_tainted: bool = True
    candidate_id: str | None = None

    def __post_init__(self) -> None:
        _text(
            self.reservation_id,
            "repair reservation_id",
            limit=128,
            pattern=_RESERVATION_ID,
        )
        try:
            prompt_kind = RepairPromptKind(self.prompt_kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("repair reservation prompt kind is invalid") from exc
        object.__setattr__(self, "prompt_kind", prompt_kind)
        _integer(self.token_limit, "repair reservation token_limit")
        _boolean(self.completed, "repair reservation completed")
        _boolean(self.usage_tainted, "repair reservation usage_tainted")
        if self.tokens_used is not None:
            _integer(self.tokens_used, "repair reservation tokens_used")
        if self.candidate_id is not None:
            _text(self.candidate_id, "repair reservation candidate_id")
        if not self.completed:
            if (
                self.tokens_used is not None
                or not self.usage_tainted
                or self.candidate_id is not None
            ):
                raise ValueError("outstanding repair reservation state is invalid")
        elif self.usage_tainted:
            if self.tokens_used is not None or self.candidate_id is not None:
                raise ValueError("tainted repair reservation state is invalid")
        elif self.tokens_used is None or self.tokens_used > self.token_limit:
            raise ValueError("completed repair reservation usage is invalid")

    @property
    def outstanding(self) -> bool:
        return not self.completed

    def to_mapping(self) -> dict[str, object]:
        return {
            "reservation_id": self.reservation_id,
            "prompt_kind": self.prompt_kind.value,
            "token_limit": self.token_limit,
            "completed": self.completed,
            "tokens_used": self.tokens_used,
            "usage_tainted": self.usage_tainted,
            "candidate_id": self.candidate_id,
        }

    @classmethod
    def from_mapping(
        cls,
        value: Mapping[str, object],
    ) -> RepairAttemptReservation:
        expected = {
            "reservation_id",
            "prompt_kind",
            "token_limit",
            "completed",
            "tokens_used",
            "usage_tainted",
            "candidate_id",
        }
        if set(value) != expected:
            raise ValueError("repair reservation checkpoint shape is invalid")
        try:
            prompt_kind = RepairPromptKind(value["prompt_kind"])
        except (TypeError, ValueError) as exc:
            raise ValueError("repair reservation prompt kind is invalid") from exc
        tokens_raw = value["tokens_used"]
        candidate_raw = value["candidate_id"]
        return cls(
            reservation_id=_text(
                value["reservation_id"],
                "repair reservation_id",
                limit=128,
                pattern=_RESERVATION_ID,
            ),
            prompt_kind=prompt_kind,
            token_limit=_integer(
                value["token_limit"],
                "repair reservation token_limit",
            ),
            completed=_boolean(
                value["completed"],
                "repair reservation completed",
            ),
            tokens_used=(
                None
                if tokens_raw is None
                else _integer(tokens_raw, "repair reservation tokens_used")
            ),
            usage_tainted=_boolean(
                value["usage_tainted"],
                "repair reservation usage_tainted",
            ),
            candidate_id=(
                None
                if candidate_raw is None
                else _text(candidate_raw, "repair reservation candidate_id")
            ),
        )


@dataclass(frozen=True, slots=True)
class RepairCandidate:
    candidate_id: str
    base_revision_hash: str
    candidate_revision_hash: str
    changed_paths: tuple[str, ...]
    target_diagnostic_ids: tuple[str, ...]
    passed_requirement_ids: frozenset[str]
    failed_requirement_ids: frozenset[str]
    unverified_requirement_ids: frozenset[str]
    execution_passed: bool
    tokens_used: int
    failure_classification: DiagnosticClass | None = None

    def __post_init__(self) -> None:
        _text(self.candidate_id, "repair candidate_id")
        for label, values in (
            ("changed_paths", self.changed_paths),
            ("target_diagnostic_ids", self.target_diagnostic_ids),
        ):
            if not isinstance(values, tuple):
                raise ValueError(f"repair candidate {label} must be a tuple")
            if any(not isinstance(item, str) or not item for item in values):
                raise ValueError(f"repair candidate {label} is invalid")
            if len(set(values)) != len(values):
                raise ValueError(f"repair candidate {label} contains duplicates")
        for label, values in (
            ("passed_requirement_ids", self.passed_requirement_ids),
            ("failed_requirement_ids", self.failed_requirement_ids),
            ("unverified_requirement_ids", self.unverified_requirement_ids),
        ):
            if not isinstance(values, frozenset) or any(
                not isinstance(item, str) or not item for item in values
            ):
                raise ValueError(f"repair candidate {label} is invalid")
        _boolean(self.execution_passed, "repair candidate execution_passed")
        _integer(self.tokens_used, "repair candidate tokens_used")
        if self.failure_classification is not None:
            try:
                classification = DiagnosticClass(self.failure_classification)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "repair candidate failure classification is invalid"
                ) from exc
            object.__setattr__(self, "failure_classification", classification)
        object.__setattr__(
            self,
            "base_revision_hash",
            _hash(self.base_revision_hash, "base revision hash"),
        )
        object.__setattr__(
            self,
            "candidate_revision_hash",
            _hash(self.candidate_revision_hash, "candidate revision hash"),
        )
        overlap = (
            self.passed_requirement_ids & self.failed_requirement_ids
            or self.passed_requirement_ids & self.unverified_requirement_ids
            or self.failed_requirement_ids & self.unverified_requirement_ids
        )
        if overlap:
            raise ValueError("requirement result sets must be disjoint")
        for raw in self.changed_paths:
            path = PurePosixPath(raw)
            if (
                path.is_absolute()
                or ".." in path.parts
                or not path.parts
                or path.parts[0] != "source"
            ):
                raise ValueError("repair paths must stay beneath source/")


@dataclass(frozen=True, slots=True)
class RepairDisposition:
    accepted: bool
    candidate_id: str
    prompt_kind: RepairPromptKind | None
    reasons: tuple[str, ...]
    regressed_requirement_ids: tuple[str, ...]
    accepted_revision_hash: str
    reservation_id: str | None = None


@dataclass(frozen=True, slots=True)
class CapabilityLimitResult:
    requirements_passed: tuple[str, ...]
    requirements_failed: tuple[str, ...]
    requirements_unverified: tuple[str, ...]
    last_accepted_revision: str
    best_failed_candidate: str | None
    blocking_diagnostics: tuple[str, ...]
    suggested_human_action: str
    safe_partial_artifacts: bool


class RepairStateMachine:
    """Retain every candidate and accept only minimal, invariant-preserving work."""

    def __init__(
        self,
        *,
        accepted_revision_hash: str,
        passing_requirement_ids: frozenset[str],
        allowed_edit_scope: tuple[str, ...],
        budget: RepairBudget,
    ) -> None:
        if not isinstance(budget, RepairBudget):
            raise ValueError("repair budget is invalid")
        # Validate configured and pre-consumed counters before accepting them.
        RepairBudget.from_mapping(budget.to_mapping())
        self.accepted_revision_hash = _hash(
            accepted_revision_hash,
            "accepted revision hash",
        )
        if not isinstance(passing_requirement_ids, frozenset) or any(
            not isinstance(item, str) or not item
            for item in passing_requirement_ids
        ):
            raise ValueError("passing_requirement_ids is invalid")
        if not isinstance(allowed_edit_scope, tuple) or not allowed_edit_scope:
            raise ValueError("allowed_edit_scope must be a non-empty tuple")
        scopes: list[PurePosixPath] = []
        for raw in allowed_edit_scope:
            if not isinstance(raw, str):
                raise ValueError("allowed_edit_scope contains an invalid path")
            path = PurePosixPath(raw)
            if (
                path.is_absolute()
                or ".." in path.parts
                or not path.parts
                or path.parts[0] != "source"
                or path.as_posix() != raw
            ):
                raise ValueError("allowed_edit_scope must stay beneath source/")
            scopes.append(path)
        if len(set(scopes)) != len(scopes):
            raise ValueError("allowed_edit_scope contains duplicates")
        self.passing_requirement_ids = passing_requirement_ids
        self.allowed_edit_scope = tuple(scopes)
        self.budget = budget
        self._initial_accepted_revision_hash = self.accepted_revision_hash
        self._initial_passing_requirement_ids = self.passing_requirement_ids
        self._attempts: dict[str, RepairAttemptReservation] = {}
        self.candidates: list[tuple[RepairCandidate, RepairDisposition]] = []

    @property
    def attempt_reservations(
        self,
    ) -> tuple[RepairAttemptReservation, ...]:
        return tuple(
            self._attempts[key]
            for key in sorted(self._attempts)
        )

    @property
    def outstanding_reservations(
        self,
    ) -> tuple[RepairAttemptReservation, ...]:
        return tuple(
            reservation
            for reservation in self.attempt_reservations
            if reservation.outstanding
        )

    def accept_verified_baseline(
        self,
        *,
        revision_hash: str,
        passing_requirement_ids: frozenset[str],
    ) -> None:
        """Advance a first implementation after an independent publication gate.

        Initial authoring is not a repair of an accepted source head, so it has
        no target diagnostic to pass through :meth:`evaluate`.  This narrow
        transition lets the host bind the first independently verified source
        while retaining every provider reservation and its consumed budget.
        """

        normalized_hash = _hash(revision_hash, "verified baseline revision hash")
        if not isinstance(passing_requirement_ids, frozenset) or not (
            passing_requirement_ids
        ) or any(
            not isinstance(item, str) or not item
            for item in passing_requirement_ids
        ):
            raise ValueError("verified baseline requirements are invalid")
        if (
            self.accepted_revision_hash != self._initial_accepted_revision_hash
            or self.passing_requirement_ids != self._initial_passing_requirement_ids
            or self.candidates
        ):
            raise ValueError("repair state has already advanced beyond its baseline")
        candidate = RepairCandidate(
            candidate_id=f"candidate-baseline-{normalized_hash[:24]}",
            base_revision_hash=self.accepted_revision_hash,
            candidate_revision_hash=normalized_hash,
            changed_paths=("source",),
            target_diagnostic_ids=(),
            passed_requirement_ids=passing_requirement_ids,
            failed_requirement_ids=frozenset(),
            unverified_requirement_ids=frozenset(),
            execution_passed=True,
            tokens_used=0,
        )
        self.accepted_revision_hash = normalized_hash
        self.passing_requirement_ids = passing_requirement_ids
        self.candidates.append(
            (
                candidate,
                RepairDisposition(
                    accepted=True,
                    candidate_id=candidate.candidate_id,
                    prompt_kind=None,
                    reasons=(),
                    regressed_requirement_ids=(),
                    accepted_revision_hash=normalized_hash,
                ),
            )
        )

    def reserve_attempt(
        self,
        reservation_id: str,
        prompt_kind: RepairPromptKind | None = None,
        *,
        diagnostic: Diagnostic | None = None,
        token_limit: int | None = None,
        max_tokens: int | None = None,
    ) -> RepairAttemptReservation | None:
        """Charge and retain a stable reservation before invoking a provider.

        The caller must durably persist :meth:`to_checkpoint_payload` before
        crossing the provider-call boundary.
        """

        reservation_id = _text(
            reservation_id,
            "repair reservation_id",
            limit=128,
            pattern=_RESERVATION_ID,
        )
        if diagnostic is None and prompt_kind is None:
            raise ValueError(
                "reserve_attempt requires either diagnostic or prompt_kind"
            )
        if diagnostic is not None:
            if not isinstance(diagnostic, Diagnostic) or prompt_kind is not None:
                raise ValueError(
                    "reserve_attempt requires either diagnostic or prompt_kind"
                )
            prompt_kind = diagnostic.prompt_kind
        if prompt_kind is None:
            return None
        try:
            prompt_kind = RepairPromptKind(prompt_kind)
        except (TypeError, ValueError) as exc:
            raise ValueError("repair prompt kind is invalid") from exc
        if token_limit is not None and max_tokens is not None:
            raise ValueError("specify only one repair token limit")
        explicit_limit = token_limit if token_limit is not None else max_tokens

        existing = self._attempts.get(reservation_id)
        if existing is not None:
            if existing.prompt_kind is not prompt_kind:
                raise ValueError("repair reservation_id is already bound")
            if (
                explicit_limit is not None
                and _integer(explicit_limit, "token_limit")
                != existing.token_limit
            ):
                raise ValueError("repair reservation token limit changed")
            return existing

        if explicit_limit is None:
            explicit_limit = (
                self.budget.max_tokens
                - self.budget.tokens_used
                - self.budget.tokens_reserved
            )
        explicit_limit = _integer(explicit_limit, "token_limit")
        if not self.budget.reserve(
            prompt_kind,
            token_limit=explicit_limit,
        ):
            return None
        reservation = RepairAttemptReservation(
            reservation_id=reservation_id,
            prompt_kind=prompt_kind,
            token_limit=explicit_limit,
        )
        self._attempts[reservation_id] = reservation
        return reservation

    def reconcile_attempt(
        self,
        reservation_id: str,
        *,
        tokens_used: int | None,
        candidate_id: str | None = None,
    ) -> RepairAttemptReservation:
        """Complete a provider reservation with exact or indeterminate usage."""

        reservation_id = _text(
            reservation_id,
            "repair reservation_id",
            limit=128,
            pattern=_RESERVATION_ID,
        )
        reservation = self._attempts.get(reservation_id)
        if reservation is None:
            raise ValueError("repair reservation is not registered")
        if tokens_used is not None:
            tokens_used = _integer(tokens_used, "tokens_used")
        if candidate_id is not None:
            candidate_id = _text(candidate_id, "repair candidate_id")

        if reservation.completed:
            if reservation.usage_tainted:
                if tokens_used is not None or candidate_id is not None:
                    raise ValueError("tainted repair reservation cannot be reconciled")
                return reservation
            if tokens_used != reservation.tokens_used:
                raise ValueError("repair reservation usage changed")
            if (
                reservation.candidate_id is not None
                and candidate_id not in {None, reservation.candidate_id}
            ):
                raise ValueError("repair reservation candidate binding changed")
            if reservation.candidate_id is None and candidate_id is not None:
                reservation = replace(reservation, candidate_id=candidate_id)
                self._attempts[reservation_id] = reservation
            return reservation

        exact = self.budget.reconcile(
            token_limit=reservation.token_limit,
            tokens_used=tokens_used,
        )
        reservation = replace(
            reservation,
            completed=True,
            tokens_used=tokens_used if exact else None,
            usage_tainted=not exact,
            candidate_id=candidate_id if exact else None,
        )
        self._attempts[reservation_id] = reservation
        return reservation

    def complete_attempt(
        self,
        reservation_id: str,
        *,
        tokens_used: int,
        candidate_id: str | None = None,
    ) -> RepairAttemptReservation:
        """Reconcile a completed provider response with exact token usage."""

        return self.reconcile_attempt(
            reservation_id,
            tokens_used=tokens_used,
            candidate_id=candidate_id,
        )

    def evaluate(
        self,
        candidate: RepairCandidate,
        *,
        diagnostic: Diagnostic,
        reservation_id: str | None = None,
    ) -> RepairDisposition:
        if not isinstance(candidate, RepairCandidate):
            raise ValueError("repair candidate is invalid")
        if not isinstance(diagnostic, Diagnostic):
            raise ValueError("repair diagnostic is invalid")
        for retained_candidate, retained_disposition in self.candidates:
            if retained_candidate.candidate_id != candidate.candidate_id:
                continue
            if (
                retained_candidate == candidate
                and retained_disposition.reservation_id == reservation_id
            ):
                return retained_disposition
            raise ValueError("repair candidate_id is already bound")

        reasons: list[str] = []
        prompt_kind = diagnostic.prompt_kind
        if reservation_id is not None:
            reservation_id = _text(
                reservation_id,
                "repair reservation_id",
                limit=128,
                pattern=_RESERVATION_ID,
            )
        if prompt_kind is None:
            reasons.append("capability-limit-terminal")
            if reservation_id is not None:
                reasons.append("attempt-reservation-unexpected")
        elif reservation_id is None:
            if not self.budget.can_reserve(
                prompt_kind,
                token_limit=candidate.tokens_used,
            ):
                reasons.append("repair-budget-exhausted")
            else:
                reasons.append("attempt-reservation-missing")
        else:
            reservation = self._attempts.get(reservation_id)
            if reservation is None:
                reasons.append("attempt-reservation-missing")
            elif reservation.prompt_kind is not prompt_kind:
                reasons.append("attempt-reservation-prompt-mismatch")
            else:
                if not reservation.completed:
                    reservation = self.complete_attempt(
                        reservation_id,
                        tokens_used=candidate.tokens_used,
                    )
                if reservation.usage_tainted:
                    reasons.append("attempt-usage-tainted")
                elif reservation.tokens_used != candidate.tokens_used:
                    reasons.append("attempt-usage-mismatch")
                elif (
                    reservation.candidate_id is not None
                    and reservation.candidate_id != candidate.candidate_id
                ):
                    reasons.append("attempt-reservation-already-completed")
                else:
                    reservation = replace(
                        reservation,
                        candidate_id=candidate.candidate_id,
                    )
                    self._attempts[reservation_id] = reservation
        if candidate.base_revision_hash != self.accepted_revision_hash:
            reasons.append("stale-base-revision")
        if diagnostic.diagnostic_id not in candidate.target_diagnostic_ids:
            reasons.append("target-diagnostic-missing")
        for raw in candidate.changed_paths:
            path = PurePosixPath(raw)
            if not any(path == scope or scope in path.parents for scope in self.allowed_edit_scope):
                reasons.append(f"edit-outside-scope:{raw}")
        regressed = sorted(
            self.passing_requirement_ids - candidate.passed_requirement_ids
        )
        reasons.extend(f"requirement-regression:{item}" for item in regressed)
        if not candidate.execution_passed:
            reasons.append("candidate-execution-failed")
        if diagnostic.requirement_ids and not set(diagnostic.requirement_ids).issubset(
            candidate.passed_requirement_ids
        ):
            reasons.append("target-requirement-still-failing")
        if candidate.failure_classification is not None:
            reasons.append(
                f"candidate-diagnostic:{candidate.failure_classification.value}"
            )

        accepted = not reasons
        if accepted:
            self.accepted_revision_hash = candidate.candidate_revision_hash
            self.passing_requirement_ids = candidate.passed_requirement_ids
        disposition = RepairDisposition(
            accepted=accepted,
            candidate_id=candidate.candidate_id,
            prompt_kind=prompt_kind,
            reasons=tuple(sorted(set(reasons))),
            regressed_requirement_ids=tuple(regressed),
            accepted_revision_hash=self.accepted_revision_hash,
            reservation_id=reservation_id,
        )
        self.candidates.append((candidate, disposition))
        return disposition

    def to_checkpoint_payload(self) -> dict[str, object]:
        """Return strict JSON state suitable for a verified workspace checkpoint."""

        return {
            "schema": _CHECKPOINT_SCHEMA,
            "initial_accepted_revision_hash": (
                self._initial_accepted_revision_hash
            ),
            "initial_passing_requirement_ids": sorted(
                self._initial_passing_requirement_ids
            ),
            "accepted_revision_hash": self.accepted_revision_hash,
            "passing_requirement_ids": sorted(self.passing_requirement_ids),
            "allowed_edit_scope": [
                path.as_posix() for path in self.allowed_edit_scope
            ],
            "budget": self.budget.to_mapping(),
            "attempt_reservations": [
                reservation.to_mapping()
                for reservation in self.attempt_reservations
            ],
            "candidates": [
                {
                    "candidate": {
                        "candidate_id": candidate.candidate_id,
                        "base_revision_hash": candidate.base_revision_hash,
                        "candidate_revision_hash": candidate.candidate_revision_hash,
                        "changed_paths": list(candidate.changed_paths),
                        "target_diagnostic_ids": list(
                            candidate.target_diagnostic_ids
                        ),
                        "passed_requirement_ids": sorted(
                            candidate.passed_requirement_ids
                        ),
                        "failed_requirement_ids": sorted(
                            candidate.failed_requirement_ids
                        ),
                        "unverified_requirement_ids": sorted(
                            candidate.unverified_requirement_ids
                        ),
                        "execution_passed": candidate.execution_passed,
                        "tokens_used": candidate.tokens_used,
                        "failure_classification": (
                            None
                            if candidate.failure_classification is None
                            else candidate.failure_classification.value
                        ),
                    },
                    "disposition": {
                        "accepted": disposition.accepted,
                        "candidate_id": disposition.candidate_id,
                        "prompt_kind": (
                            None
                            if disposition.prompt_kind is None
                            else disposition.prompt_kind.value
                        ),
                        "reasons": list(disposition.reasons),
                        "regressed_requirement_ids": list(
                            disposition.regressed_requirement_ids
                        ),
                        "accepted_revision_hash": (
                            disposition.accepted_revision_hash
                        ),
                        "reservation_id": disposition.reservation_id,
                    },
                }
                for candidate, disposition in self.candidates
            ],
        }

    @classmethod
    def from_checkpoint_payload(
        cls,
        value: Mapping[str, Any],
    ) -> RepairStateMachine:
        expected = {
            "schema",
            "initial_accepted_revision_hash",
            "initial_passing_requirement_ids",
            "accepted_revision_hash",
            "passing_requirement_ids",
            "allowed_edit_scope",
            "budget",
            "attempt_reservations",
            "candidates",
        }
        if (
            not isinstance(value, Mapping)
            or set(value) != expected
            or value["schema"] != _CHECKPOINT_SCHEMA
        ):
            raise ValueError("repair state checkpoint shape is invalid")
        if not isinstance(value["budget"], Mapping):
            raise ValueError("repair state checkpoint budget is invalid")
        initial_passing = frozenset(
            _string_array(
                value["initial_passing_requirement_ids"],
                "initial_passing_requirement_ids",
                unique=True,
                sorted_values=True,
            )
        )
        passing = frozenset(
            _string_array(
                value["passing_requirement_ids"],
                "passing_requirement_ids",
                unique=True,
                sorted_values=True,
            )
        )
        allowed_scope = _string_array(
            value["allowed_edit_scope"],
            "allowed_edit_scope",
            unique=True,
        )
        budget = RepairBudget.from_mapping(value["budget"])
        machine = cls(
            accepted_revision_hash=_hash(
                value["initial_accepted_revision_hash"],
                "initial accepted revision hash",
            ),
            passing_requirement_ids=initial_passing,
            allowed_edit_scope=allowed_scope,
            budget=budget,
        )

        raw_attempts = value["attempt_reservations"]
        if not isinstance(raw_attempts, list):
            raise ValueError("repair attempt reservations must be an array")
        attempts: dict[str, RepairAttemptReservation] = {}
        attempt_order: list[str] = []
        for raw_attempt in raw_attempts:
            if not isinstance(raw_attempt, Mapping):
                raise ValueError("repair reservation checkpoint is invalid")
            reservation = RepairAttemptReservation.from_mapping(raw_attempt)
            if reservation.reservation_id in attempts:
                raise ValueError("repair reservation_id is duplicated")
            attempts[reservation.reservation_id] = reservation
            attempt_order.append(reservation.reservation_id)
        if attempt_order != sorted(attempt_order):
            raise ValueError("repair reservations must be sorted")
        prompt_counts = {
            kind: sum(
                reservation.prompt_kind is kind
                for reservation in attempts.values()
            )
            for kind in RepairPromptKind
        }
        prompt_counts = {
            kind: count
            for kind, count in prompt_counts.items()
            if count
        }
        pending_tokens = sum(
            reservation.token_limit
            for reservation in attempts.values()
            if reservation.outstanding
        )
        settled_tokens = sum(
            (
                reservation.tokens_used
                if not reservation.usage_tainted
                else reservation.token_limit
            )
            for reservation in attempts.values()
            if reservation.completed
        )
        if (
            len(attempts) != budget.model_calls_used
            or len(attempts) != budget.attempts_used
            or prompt_counts != budget.prompt_attempts_used
            or pending_tokens != budget.tokens_reserved
            or settled_tokens != budget.tokens_used
        ):
            raise ValueError("repair reservation budget binding is invalid")
        machine._attempts = attempts

        raw_candidates = value["candidates"]
        if not isinstance(raw_candidates, list):
            raise ValueError("repair state candidates must be an array")
        restored: list[tuple[RepairCandidate, RepairDisposition]] = []
        candidate_ids: set[str] = set()
        current_revision = machine._initial_accepted_revision_hash
        current_passing = machine._initial_passing_requirement_ids
        for raw in raw_candidates:
            if (
                not isinstance(raw, Mapping)
                or set(raw) != {"candidate", "disposition"}
                or not isinstance(raw["candidate"], Mapping)
                or not isinstance(raw["disposition"], Mapping)
            ):
                raise ValueError("repair state candidate record is invalid")
            candidate_raw = raw["candidate"]
            disposition_raw = raw["disposition"]
            candidate_expected = {
                "candidate_id",
                "base_revision_hash",
                "candidate_revision_hash",
                "changed_paths",
                "target_diagnostic_ids",
                "passed_requirement_ids",
                "failed_requirement_ids",
                "unverified_requirement_ids",
                "execution_passed",
                "tokens_used",
                "failure_classification",
            }
            disposition_expected = {
                "accepted",
                "candidate_id",
                "prompt_kind",
                "reasons",
                "regressed_requirement_ids",
                "accepted_revision_hash",
                "reservation_id",
            }
            if (
                set(candidate_raw) != candidate_expected
                or set(disposition_raw) != disposition_expected
            ):
                raise ValueError("repair state candidate record shape is invalid")
            failure_raw = candidate_raw["failure_classification"]
            try:
                failure_classification = (
                    None
                    if failure_raw is None
                    else DiagnosticClass(failure_raw)
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "repair candidate failure classification is invalid"
                ) from exc
            candidate = RepairCandidate(
                candidate_id=_text(
                    candidate_raw["candidate_id"],
                    "repair candidate_id",
                ),
                base_revision_hash=_hash(
                    candidate_raw["base_revision_hash"],
                    "base revision hash",
                ),
                candidate_revision_hash=_hash(
                    candidate_raw["candidate_revision_hash"],
                    "candidate revision hash",
                ),
                changed_paths=_string_array(
                    candidate_raw["changed_paths"],
                    "repair candidate changed_paths",
                    unique=True,
                ),
                target_diagnostic_ids=_string_array(
                    candidate_raw["target_diagnostic_ids"],
                    "repair candidate target_diagnostic_ids",
                    unique=True,
                ),
                passed_requirement_ids=frozenset(
                    _string_array(
                        candidate_raw["passed_requirement_ids"],
                        "repair candidate passed_requirement_ids",
                        unique=True,
                        sorted_values=True,
                    )
                ),
                failed_requirement_ids=frozenset(
                    _string_array(
                        candidate_raw["failed_requirement_ids"],
                        "repair candidate failed_requirement_ids",
                        unique=True,
                        sorted_values=True,
                    )
                ),
                unverified_requirement_ids=frozenset(
                    _string_array(
                        candidate_raw["unverified_requirement_ids"],
                        "repair candidate unverified_requirement_ids",
                        unique=True,
                        sorted_values=True,
                    )
                ),
                execution_passed=_boolean(
                    candidate_raw["execution_passed"],
                    "repair candidate execution_passed",
                ),
                tokens_used=_integer(
                    candidate_raw["tokens_used"],
                    "repair candidate tokens_used",
                ),
                failure_classification=failure_classification,
            )
            if candidate.candidate_id in candidate_ids:
                raise ValueError("repair candidate_id is duplicated")
            candidate_ids.add(candidate.candidate_id)
            prompt_raw = disposition_raw["prompt_kind"]
            try:
                disposition_prompt = (
                    None
                    if prompt_raw is None
                    else RepairPromptKind(prompt_raw)
                )
            except (TypeError, ValueError) as exc:
                raise ValueError("repair disposition prompt kind is invalid") from exc
            reservation_raw = disposition_raw["reservation_id"]
            reservation_id = (
                None
                if reservation_raw is None
                else _text(
                    reservation_raw,
                    "repair disposition reservation_id",
                    limit=128,
                    pattern=_RESERVATION_ID,
                )
            )
            disposition = RepairDisposition(
                accepted=_boolean(
                    disposition_raw["accepted"],
                    "repair disposition accepted",
                ),
                candidate_id=_text(
                    disposition_raw["candidate_id"],
                    "repair disposition candidate_id",
                ),
                prompt_kind=disposition_prompt,
                reasons=_string_array(
                    disposition_raw["reasons"],
                    "repair disposition reasons",
                    unique=True,
                    sorted_values=True,
                ),
                regressed_requirement_ids=_string_array(
                    disposition_raw["regressed_requirement_ids"],
                    "repair disposition regressed_requirement_ids",
                    unique=True,
                    sorted_values=True,
                ),
                accepted_revision_hash=_hash(
                    disposition_raw["accepted_revision_hash"],
                    "repair disposition accepted revision hash",
                ),
                reservation_id=reservation_id,
            )
            expected_regressed = tuple(
                sorted(current_passing - candidate.passed_requirement_ids)
            )
            if (
                disposition.candidate_id != candidate.candidate_id
                or disposition.accepted != (not disposition.reasons)
                or disposition.regressed_requirement_ids != expected_regressed
            ):
                raise ValueError("repair candidate checkpoint binding is invalid")
            if reservation_id is not None:
                reservation = attempts.get(reservation_id)
                reservation_failures = {
                    "attempt-reservation-missing",
                    "attempt-reservation-prompt-mismatch",
                    "attempt-reservation-unexpected",
                    "attempt-usage-tainted",
                    "attempt-usage-mismatch",
                    "attempt-reservation-already-completed",
                }.intersection(disposition.reasons)
                if len(reservation_failures) > 1:
                    raise ValueError(
                        "repair candidate reservation binding is invalid"
                    )
                reservation_failure = next(
                    iter(reservation_failures),
                    None,
                )
                if reservation_failure == "attempt-reservation-missing":
                    valid_reservation = reservation is None
                elif (
                    reservation_failure
                    == "attempt-reservation-prompt-mismatch"
                ):
                    valid_reservation = (
                        reservation is not None
                        and reservation.prompt_kind
                        is not disposition.prompt_kind
                    )
                elif reservation_failure == "attempt-reservation-unexpected":
                    valid_reservation = disposition.prompt_kind is None
                elif reservation_failure == "attempt-usage-tainted":
                    valid_reservation = (
                        reservation is not None
                        and reservation.completed
                        and reservation.usage_tainted
                    )
                elif reservation_failure == "attempt-usage-mismatch":
                    valid_reservation = (
                        reservation is not None
                        and reservation.completed
                        and not reservation.usage_tainted
                        and reservation.tokens_used != candidate.tokens_used
                    )
                elif (
                    reservation_failure
                    == "attempt-reservation-already-completed"
                ):
                    valid_reservation = (
                        reservation is not None
                        and reservation.completed
                        and not reservation.usage_tainted
                        and reservation.candidate_id is not None
                        and reservation.candidate_id
                        != candidate.candidate_id
                    )
                else:
                    valid_reservation = (
                        reservation is not None
                        and reservation.prompt_kind
                        is disposition.prompt_kind
                        and reservation.completed
                        and not reservation.usage_tainted
                        and reservation.tokens_used == candidate.tokens_used
                        and reservation.candidate_id
                        == candidate.candidate_id
                    )
                if not valid_reservation:
                    raise ValueError(
                        "repair candidate reservation binding is invalid"
                    )
            elif disposition.prompt_kind is not None and not {
                "attempt-reservation-missing",
                "repair-budget-exhausted",
            }.intersection(disposition.reasons):
                raise ValueError("repair candidate reservation is missing")

            if disposition.accepted:
                if (
                    candidate.base_revision_hash != current_revision
                    or disposition.accepted_revision_hash
                    != candidate.candidate_revision_hash
                ):
                    raise ValueError("accepted repair lineage is invalid")
                current_revision = candidate.candidate_revision_hash
                current_passing = candidate.passed_requirement_ids
            elif disposition.accepted_revision_hash != current_revision:
                raise ValueError("rejected repair changed accepted lineage")
            restored.append((candidate, disposition))

        final_revision = _hash(
            value["accepted_revision_hash"],
            "accepted revision hash",
        )
        if current_revision != final_revision or current_passing != passing:
            raise ValueError("repair state accepted lineage is invalid")
        bound_candidates = {
            reservation.candidate_id
            for reservation in attempts.values()
            if reservation.candidate_id is not None
        }
        if not bound_candidates.issubset(candidate_ids):
            raise ValueError("repair reservation references a missing candidate")
        machine.accepted_revision_hash = final_revision
        machine.passing_requirement_ids = passing
        machine.candidates = restored
        return machine

    def capability_limit(
        self,
        *,
        failed_requirement_ids: set[str],
        unverified_requirement_ids: set[str],
        blocking_diagnostic_ids: tuple[str, ...],
        safe_partial_artifacts: bool,
    ) -> CapabilityLimitResult:
        failed_candidates = [
            candidate
            for candidate, disposition in self.candidates
            if not disposition.accepted
        ]
        best = failed_candidates[-1].candidate_id if failed_candidates else None
        return CapabilityLimitResult(
            requirements_passed=tuple(sorted(self.passing_requirement_ids)),
            requirements_failed=tuple(sorted(failed_requirement_ids)),
            requirements_unverified=tuple(sorted(unverified_requirement_ids)),
            last_accepted_revision=self.accepted_revision_hash,
            best_failed_candidate=best,
            blocking_diagnostics=tuple(sorted(set(blocking_diagnostic_ids))),
            suggested_human_action=(
                "Review the retained failed candidate and blocking diagnostics; "
                "increase a scoped repair budget only after resolving capability limits."
            ),
            safe_partial_artifacts=safe_partial_artifacts,
        )
