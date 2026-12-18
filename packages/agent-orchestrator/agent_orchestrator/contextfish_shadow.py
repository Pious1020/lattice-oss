"""Bounded, advisory-only ContextFish shadow observation.

The coordinator owns the baseline plan.  This module can describe that turn to
an explicitly configured ContextFish process and normalize its answer, but it
cannot mutate the plan, execute a tool, or publish private process output.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, Protocol


CEI_PROTOCOL = "contextfish.cei.v1"
SHADOW_REQUEST_SCHEMA = "contextfish-shadow-request.v1"
SHADOW_AUDIT_SCHEMA = "contextfish-shadow.v1"

MAX_SNAPSHOT_BYTES = 256 * 1024
MAX_CEI_LINE_BYTES = 256 * 1024
MAX_CEI_OUTPUT_BYTES = 1024 * 1024
MAX_COLLECTION_ITEMS = 128
MAX_JSON_DEPTH = 8
MAX_TEXT_BYTES = 2_048

DEFAULT_NODE_LIMIT = 4_096
DEFAULT_ACTION_LIMIT = 64
DEFAULT_SOFT_TIME_MS = 250
DEFAULT_HARD_TIME_MS = 1_000
DEFAULT_CANCEL_GRACE_MS = 100

ShadowState = Literal[
    "completed",
    "unavailable",
    "unsupported",
    "timed_out",
    "canceled",
    "invalid",
]
Agreement = Literal["exact", "partial", "none", "not_compared"]

_HASH = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,255}$")
_DIAGNOSTIC = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ASCII_TEXT = re.compile(r"^[\x21-\x7e]{1,128}$")
_PRIVATE_KEY = re.compile(
    r"(?:api.?key|authorization|cookie|credential|password|private.?key|secret|token)",
    re.IGNORECASE,
)
_SECRET_TEXT = re.compile(
    r"(?:\bBearer\s+[A-Za-z0-9._~+/=-]{8,}|\b(?:gh[opsu]_|sk-)[A-Za-z0-9_-]{8,})",
    re.IGNORECASE,
)
_PERSONAL_PATH = re.compile(
    r"(?:/(?:Users|home)/[^\s\"']+|[A-Za-z]:\\\\Users\\\\[^\s\"']+)",
    re.IGNORECASE,
)
_BUDGET_KEYS = frozenset(
    {
        "action_limit",
        "actions_remaining",
        "actions",
        "cancellation_poll_node_bound",
        "cancellation_polls",
        "completed_depth",
        "completed_iteration",
        "hard_time_ms",
        "node_limit",
        "nodes",
        "soft_time_ms",
        "spend_micros_remaining",
        "tokens_remaining",
    }
)
_SCORE_KEYS = frozenset(
    {
        "authority",
        "contradiction",
        "corroboration",
        "cost",
        "directness",
        "exact_binding",
        "forcing_coverage",
        "freshness",
        "hypothesis_opposition",
        "hypothesis_support",
        "information_gain",
        "maturity",
        "novelty",
        "redundancy",
        "relevance",
        "repetition",
        "risk",
        "safety_exposure",
        "source_test_dependency_coverage",
        "stability",
        "total",
        "untrusted",
    }
)
_TT_KEYS = frozenset(
    {"collisions", "hits", "misses", "probes", "rejected_moves", "stores"}
)
_SAFE_CHILD_ENV = frozenset(
    {"LANG", "LC_ALL", "PATH", "PATHEXT", "SYSTEMROOT", "TMPDIR", "WINDIR"}
)


class ContextFishShadowError(RuntimeError):
    """A bounded adapter failure with a public diagnostic code."""

    def __init__(self, state: ShadowState, diagnostic_code: str) -> None:
        super().__init__(diagnostic_code)
        self.state = state
        self.diagnostic_code = diagnostic_code


def _strict_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, child in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = child
    return value


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContextFishShadowError("invalid", "noncanonical_json") from exc


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _full_hash(value: Any, diagnostic_code: str = "invalid_hash") -> str:
    if not isinstance(value, str):
        raise ContextFishShadowError("invalid", diagnostic_code)
    normalized = value.removeprefix("sha256:").casefold()
    if not _HASH.fullmatch(normalized):
        raise ContextFishShadowError("invalid", diagnostic_code)
    return normalized


def _bounded_identifier(value: Any, diagnostic_code: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ContextFishShadowError("invalid", diagnostic_code)
    if Path(value).is_absolute() or PureWindowsPath(value).is_absolute():
        raise ContextFishShadowError("invalid", diagnostic_code)
    if any(part in {".", ".."} for part in re.split(r"[/\\\\]", value)):
        raise ContextFishShadowError("invalid", diagnostic_code)
    return value


def _bounded_threat_identifier(value: Any) -> str:
    identifier = _bounded_identifier(value, "threat_invalid")
    if _SECRET_TEXT.search(identifier):
        raise ContextFishShadowError("invalid", "threat_invalid")
    return identifier


def _redacted_text(value: str) -> str:
    redacted = _SECRET_TEXT.sub("[redacted-secret]", value)
    redacted = _PERSONAL_PATH.sub("[redacted-path]", redacted)
    if Path(redacted).is_absolute() or PureWindowsPath(redacted).is_absolute():
        redacted = "[redacted-path]"
    if len(redacted.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ContextFishShadowError("invalid", "snapshot_text_too_large")
    return redacted


def _bounded_json(value: Any, *, depth: int = 0) -> Any:
    if depth > MAX_JSON_DEPTH:
        raise ContextFishShadowError("invalid", "snapshot_too_deep")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ContextFishShadowError("invalid", "snapshot_nonfinite")
        return value
    if isinstance(value, str):
        return _redacted_text(value)
    if isinstance(value, Mapping):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise ContextFishShadowError("invalid", "snapshot_object_too_large")
        normalized: dict[str, Any] = {}
        for raw_key, child in sorted(value.items(), key=lambda item: str(item[0])):
            if not isinstance(raw_key, str) or not raw_key or len(raw_key) > 128:
                raise ContextFishShadowError("invalid", "snapshot_key_invalid")
            normalized[raw_key] = (
                "[redacted-secret]"
                if _PRIVATE_KEY.search(raw_key)
                else _bounded_json(child, depth=depth + 1)
            )
        return normalized
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        if len(value) > MAX_COLLECTION_ITEMS:
            raise ContextFishShadowError("invalid", "snapshot_array_too_large")
        return [_bounded_json(child, depth=depth + 1) for child in value]
    raise ContextFishShadowError("invalid", "snapshot_type_invalid")


def _closed_records(
    values: Sequence[Mapping[str, Any]],
    *,
    fields: frozenset[str],
    label: str,
) -> list[dict[str, Any]]:
    if len(values) > MAX_COLLECTION_ITEMS:
        raise ContextFishShadowError("invalid", f"{label}_too_many")
    records: list[dict[str, Any]] = []
    for value in values:
        if not isinstance(value, Mapping) or set(value) != fields:
            raise ContextFishShadowError("invalid", f"{label}_schema_invalid")
        records.append(dict(value))
    return records


@dataclass(frozen=True, slots=True)
class ContextFishShadowSnapshot:
    """One immutable canonical snapshot; parsing always returns a detached copy."""

    canonical_json: bytes
    request_sha256: str
    world_sha256: str
    policy_sha256: str

    def to_mapping(self) -> dict[str, Any]:
        value = json.loads(self.canonical_json)
        if not isinstance(value, dict):  # constructor closes this path
            raise AssertionError("shadow snapshot is not an object")
        return value

    @property
    def action_ids(self) -> tuple[str, ...]:
        return tuple(item["action_id"] for item in self.to_mapping()["descriptors"])


def build_shadow_snapshot(
    *,
    request_sha256: str,
    facts: Sequence[Mapping[str, Any]],
    requirements: Sequence[Mapping[str, Any]],
    attachment_hashes: Sequence[Mapping[str, Any]],
    descriptors: Sequence[Mapping[str, Any]],
    registry_fingerprint: str,
    policy_version: str,
) -> ContextFishShadowSnapshot:
    """Validate, redact, bound, and freeze the coordinator-to-engine snapshot."""

    request_digest = _full_hash(request_sha256, "request_hash_invalid")
    registry_digest = _full_hash(registry_fingerprint, "registry_hash_invalid")
    _bounded_identifier(policy_version, "policy_version_invalid")
    normalized_facts = _closed_records(
        facts,
        fields=frozenset({"fact_sha256", "item_count", "value_kind"}),
        label="fact",
    )
    for record in normalized_facts:
        record["fact_sha256"] = _full_hash(record["fact_sha256"], "fact_hash_invalid")
        if record["value_kind"] not in {
            "array",
            "boolean",
            "integer",
            "null",
            "number",
            "object",
            "string",
        }:
            raise ContextFishShadowError("invalid", "fact_kind_invalid")
        count = record["item_count"]
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 10**6:
            raise ContextFishShadowError("invalid", "fact_count_invalid")
    fact_hashes = [record["fact_sha256"] for record in normalized_facts]
    if len(fact_hashes) != len(set(fact_hashes)):
        raise ContextFishShadowError("invalid", "fact_hash_duplicate")
    normalized_facts.sort(key=lambda record: record["fact_sha256"])
    normalized_requirements = _closed_records(
        requirements,
        fields=frozenset(
            {
                "kind",
                "requirement_id",
                "source_sha256",
                "status",
                "text_sha256",
            }
        ),
        label="requirement",
    )
    for record in normalized_requirements:
        _bounded_identifier(record["requirement_id"], "requirement_id_invalid")
        _bounded_identifier(record["kind"], "requirement_kind_invalid")
        _bounded_identifier(record["status"], "requirement_status_invalid")
        record["source_sha256"] = _full_hash(
            record["source_sha256"], "requirement_source_hash_invalid"
        )
        record["text_sha256"] = _full_hash(
            record["text_sha256"], "requirement_text_hash_invalid"
        )
    requirement_ids = [record["requirement_id"] for record in normalized_requirements]
    if len(requirement_ids) != len(set(requirement_ids)):
        raise ContextFishShadowError("invalid", "requirement_id_duplicate")
    normalized_requirements.sort(key=lambda record: record["requirement_id"])
    normalized_attachments = _closed_records(
        attachment_hashes,
        fields=frozenset({"media_type", "sha256", "size_bytes"}),
        label="attachment",
    )
    for record in normalized_attachments:
        record["sha256"] = _full_hash(record["sha256"], "attachment_hash_invalid")
        if (
            not isinstance(record["media_type"], str)
            or not _ASCII_TEXT.fullmatch(record["media_type"])
            or "/" not in record["media_type"]
            or "\\" in record["media_type"]
            or any(part in {".", ".."} for part in record["media_type"].split("/"))
        ):
            raise ContextFishShadowError("invalid", "attachment_media_type_invalid")
        size = record["size_bytes"]
        if isinstance(size, bool) or not isinstance(size, int) or not 0 <= size <= 2**40:
            raise ContextFishShadowError("invalid", "attachment_size_invalid")
    attachment_digests = [record["sha256"] for record in normalized_attachments]
    if len(attachment_digests) != len(set(attachment_digests)):
        raise ContextFishShadowError("invalid", "attachment_hash_duplicate")
    normalized_attachments.sort(
        key=lambda record: (
            record["sha256"],
            record["media_type"],
            record["size_bytes"],
        )
    )
    descriptor_fields = frozenset(
        {
            "action_id",
            "approval_required",
            "category",
            "produced_artifact_types",
            "provider_id",
            "required_capabilities",
            "required_containment",
            "required_evidence",
            "risk_class",
            "timeout_milliseconds",
            "tool_id",
            "tool_version",
        }
    )
    normalized_descriptors = _closed_records(
        descriptors,
        fields=descriptor_fields,
        label="descriptor",
    )
    action_ids: list[str] = []
    for record in normalized_descriptors:
        for field in (
            "action_id",
            "category",
            "provider_id",
            "required_containment",
            "risk_class",
            "tool_id",
            "tool_version",
        ):
            _bounded_identifier(record[field], "descriptor_id_invalid")
        if record["action_id"] != record["tool_id"]:
            raise ContextFishShadowError("invalid", "action_namespace_invalid")
        action_ids.append(record["action_id"])
        if not isinstance(record["approval_required"], bool):
            raise ContextFishShadowError("invalid", "descriptor_approval_invalid")
        timeout = record["timeout_milliseconds"]
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, int)
            or not 1 <= timeout <= 600_000
        ):
            raise ContextFishShadowError("invalid", "descriptor_timeout_invalid")
        for field in (
            "produced_artifact_types",
            "required_capabilities",
            "required_evidence",
        ):
            values = record[field]
            if not isinstance(values, list) or len(values) > MAX_COLLECTION_ITEMS:
                raise ContextFishShadowError("invalid", "descriptor_list_invalid")
            for value in values:
                _bounded_identifier(value, "descriptor_list_id_invalid")
            if len(values) != len(set(values)):
                raise ContextFishShadowError("invalid", "descriptor_list_duplicate")
            record[field] = sorted(values)
    if len(action_ids) != len(set(action_ids)):
        raise ContextFishShadowError("invalid", "descriptor_action_duplicate")
    normalized_descriptors.sort(key=lambda record: record["action_id"])
    payload = _bounded_json(
        {
            "attachment_hashes": normalized_attachments,
            "descriptors": normalized_descriptors,
            "facts": normalized_facts,
            "policy_version": policy_version,
            "registry_fingerprint": registry_digest,
            "request_sha256": request_digest,
            "requirements": normalized_requirements,
            "schema_version": SHADOW_REQUEST_SCHEMA,
        }
    )
    encoded = _canonical(payload)
    if len(encoded) > MAX_SNAPSHOT_BYTES:
        raise ContextFishShadowError("invalid", "snapshot_too_large")
    return ContextFishShadowSnapshot(
        canonical_json=encoded,
        request_sha256=request_digest,
        world_sha256=hashlib.sha256(encoded).hexdigest(),
        policy_sha256=_sha256({"policy_version": policy_version}),
    )


@dataclass(frozen=True, slots=True)
class ContextFishShadowResult:
    state: ShadowState
    world_sha256: str
    policy_sha256: str
    result_sha256: str
    position_sha256: str | None = None
    recommended_action_ids: tuple[str, ...] = ()
    threat_ids: tuple[str, ...] = ()
    budget: tuple[tuple[str, int], ...] = ()
    diagnostic_code: str | None = None

    def __post_init__(self) -> None:
        if self.state not in {
            "completed",
            "unavailable",
            "unsupported",
            "timed_out",
            "canceled",
            "invalid",
        }:
            raise ContextFishShadowError("invalid", "result_state_invalid")
        for value in (self.world_sha256, self.policy_sha256, self.result_sha256):
            _full_hash(value, "result_hash_invalid")
        if self.position_sha256 is not None:
            _full_hash(self.position_sha256, "position_hash_invalid")
        if len(self.recommended_action_ids) > MAX_COLLECTION_ITEMS:
            raise ContextFishShadowError("invalid", "recommended_action_too_many")
        for value in self.recommended_action_ids:
            _bounded_identifier(value, "recommended_action_invalid")
        if len(self.threat_ids) > MAX_COLLECTION_ITEMS:
            raise ContextFishShadowError("invalid", "threat_too_many")
        for value in self.threat_ids:
            _bounded_threat_identifier(value)
        seen: set[str] = set()
        for key, value in self.budget:
            if key not in _BUDGET_KEYS or key in seen:
                raise ContextFishShadowError("invalid", "budget_invalid")
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= 2**64 - 1
            ):
                raise ContextFishShadowError("invalid", "budget_invalid")
            seen.add(key)
        if self.diagnostic_code is not None and not _DIAGNOSTIC.fullmatch(
            self.diagnostic_code
        ):
            raise ContextFishShadowError("invalid", "diagnostic_code_invalid")
        if self.state == "completed" and self.diagnostic_code is not None:
            raise ContextFishShadowError("invalid", "completed_diagnostic_invalid")
        if self.state == "completed" and self.position_sha256 is None:
            raise ContextFishShadowError("invalid", "completed_position_missing")
        if self.state != "completed" and self.recommended_action_ids:
            raise ContextFishShadowError("invalid", "failed_result_has_actions")

    def budget_mapping(self) -> dict[str, int]:
        return dict(self.budget)


class CancellationSignal(Protocol):
    """Read-only cancellation surface exposed to advisory observers."""

    def is_set(self) -> bool:
        """Return whether the owning turn was canceled."""

    def wait(self, timeout: float | None = None) -> bool:
        """Wait up to ``timeout`` seconds for cancellation."""


class ContextFishShadowObserver(Protocol):
    def observe(
        self,
        snapshot: ContextFishShadowSnapshot,
        *,
        baseline_action_ids: tuple[str, ...],
        cancelled: CancellationSignal,
    ) -> ContextFishShadowResult:
        """Return advisory analysis without changing the baseline."""


def failure_result(
    snapshot: ContextFishShadowSnapshot,
    state: Literal["unavailable", "unsupported", "timed_out", "canceled", "invalid"],
    diagnostic_code: str,
) -> ContextFishShadowResult:
    if not _DIAGNOSTIC.fullmatch(diagnostic_code):
        diagnostic_code = "observer_failure"
    material = {
        "diagnostic_code": diagnostic_code,
        "policy_sha256": snapshot.policy_sha256,
        "request_sha256": snapshot.request_sha256,
        "state": state,
        "world_sha256": snapshot.world_sha256,
    }
    return ContextFishShadowResult(
        state=state,
        world_sha256=snapshot.world_sha256,
        policy_sha256=snapshot.policy_sha256,
        result_sha256=_sha256(material),
        diagnostic_code=diagnostic_code,
    )


def normalize_observer_result(
    value: object,
    *,
    snapshot: ContextFishShadowSnapshot,
) -> ContextFishShadowResult:
    if not isinstance(value, ContextFishShadowResult):
        return failure_result(snapshot, "invalid", "observer_result_invalid")
    if value.state != "completed":
        return failure_result(
            snapshot,
            value.state,
            value.diagnostic_code or "observer_failure",
        )
    if (
        value.world_sha256 != snapshot.world_sha256
        or value.policy_sha256 != snapshot.policy_sha256
    ):
        return failure_result(snapshot, "invalid", "snapshot_hash_mismatch")
    if len(value.recommended_action_ids) != len(set(value.recommended_action_ids)):
        return failure_result(snapshot, "invalid", "duplicate_action_id")
    if len(value.threat_ids) != len(set(value.threat_ids)):
        return failure_result(snapshot, "invalid", "duplicate_threat_id")
    try:
        for threat_id in value.threat_ids:
            _bounded_threat_identifier(threat_id)
    except ContextFishShadowError as exc:
        return failure_result(snapshot, "invalid", exc.diagnostic_code)
    if not set(value.recommended_action_ids).issubset(snapshot.action_ids):
        return failure_result(snapshot, "invalid", "unknown_action_id")
    normalized_material = {
        "budget": value.budget_mapping(),
        "policy_sha256": value.policy_sha256,
        "position_sha256": value.position_sha256,
        "recommended_action_ids": list(value.recommended_action_ids),
        "threat_ids": list(value.threat_ids),
        "world_sha256": value.world_sha256,
    }
    return ContextFishShadowResult(
        state="completed",
        world_sha256=value.world_sha256,
        policy_sha256=value.policy_sha256,
        result_sha256=_sha256(normalized_material),
        position_sha256=value.position_sha256,
        recommended_action_ids=value.recommended_action_ids,
        threat_ids=value.threat_ids,
        budget=value.budget,
    )


def shadow_audit_payload(
    *,
    snapshot: ContextFishShadowSnapshot,
    baseline_action_ids: Sequence[str],
    result: ContextFishShadowResult,
) -> dict[str, Any]:
    baseline = tuple(
        dict.fromkeys(
            _bounded_identifier(value, "baseline_action_invalid")
            for value in baseline_action_ids
        )
    )
    for threat_id in result.threat_ids:
        _bounded_threat_identifier(threat_id)
    if result.state != "completed":
        agreement: Agreement = "not_compared"
    elif tuple(result.recommended_action_ids) == baseline:
        agreement = "exact"
    elif set(result.recommended_action_ids) & set(baseline):
        agreement = "partial"
    else:
        agreement = "none"
    payload = {
        "agreement": agreement,
        "baseline_action_ids": list(baseline),
        "budget": result.budget_mapping(),
        "diagnostic_code": result.diagnostic_code,
        "policy_sha256": result.policy_sha256,
        "recommended_action_ids": list(result.recommended_action_ids),
        "request_sha256": snapshot.request_sha256,
        "result_sha256": result.result_sha256,
        "schema_version": SHADOW_AUDIT_SCHEMA,
        "state": result.state,
        "threat_ids": list(result.threat_ids),
        "world_sha256": result.world_sha256,
    }
    if set(payload) != {
        "agreement",
        "baseline_action_ids",
        "budget",
        "diagnostic_code",
        "policy_sha256",
        "recommended_action_ids",
        "request_sha256",
        "result_sha256",
        "schema_version",
        "state",
        "threat_ids",
        "world_sha256",
    }:
        raise AssertionError("shadow audit schema drift")
    _canonical(payload)
    return payload


def _child_environment() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key in _SAFE_CHILD_ENV}


class ContextFishSubprocessObserver:
    """One-shot, lazily spawned CEI observer with bounded process I/O."""

    def __init__(
        self,
        binary: str | Path,
        *,
        working_directory: str | Path,
        hard_timeout_ms: int = DEFAULT_HARD_TIME_MS,
        soft_timeout_ms: int = DEFAULT_SOFT_TIME_MS,
        node_limit: int = DEFAULT_NODE_LIMIT,
        action_limit: int = DEFAULT_ACTION_LIMIT,
        max_line_bytes: int = MAX_CEI_LINE_BYTES,
        max_output_bytes: int = MAX_CEI_OUTPUT_BYTES,
        cancel_grace_ms: int = DEFAULT_CANCEL_GRACE_MS,
    ) -> None:
        self.binary = Path(binary)
        self.working_directory = Path(working_directory)
        if not self.binary.is_absolute():
            raise ValueError("ContextFish binary must be absolute")
        if not self.working_directory.is_absolute():
            raise ValueError("ContextFish working directory must be absolute")
        for label, value, lower, upper in (
            ("hard_timeout_ms", hard_timeout_ms, 50, 30_000),
            ("soft_timeout_ms", soft_timeout_ms, 1, 30_000),
            ("node_limit", node_limit, 1, 10**7),
            ("action_limit", action_limit, 1, 10_000),
            ("max_line_bytes", max_line_bytes, 1_024, 4 * 1024 * 1024),
            ("max_output_bytes", max_output_bytes, 1_024, 16 * 1024 * 1024),
            ("cancel_grace_ms", cancel_grace_ms, 1, 5_000),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not lower <= value <= upper:
                raise ValueError(f"{label} is outside its bounded range")
        if soft_timeout_ms > hard_timeout_ms:
            raise ValueError("soft timeout must not exceed hard timeout")
        if max_output_bytes < max_line_bytes:
            raise ValueError("total output bound must cover one maximum line")
        self.hard_timeout_ms = hard_timeout_ms
        self.soft_timeout_ms = soft_timeout_ms
        self.node_limit = node_limit
        self.action_limit = action_limit
        self.max_line_bytes = max_line_bytes
        self.max_output_bytes = max_output_bytes
        self.cancel_grace_ms = cancel_grace_ms

    def observe(
        self,
        snapshot: ContextFishShadowSnapshot,
        *,
        baseline_action_ids: tuple[str, ...],
        cancelled: CancellationSignal,
    ) -> ContextFishShadowResult:
        del baseline_action_ids  # comparison belongs to the coordinator, not the engine
        if cancelled.is_set():
            return failure_result(snapshot, "canceled", "turn_canceled")
        if os.name == "nt":
            return failure_result(snapshot, "unsupported", "platform_pipe_io")
        try:
            self.working_directory.mkdir(parents=True, mode=0o700, exist_ok=True)
            process = subprocess.Popen(
                [str(self.binary), "cei"],
                cwd=self.working_directory,
                env=_child_environment(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=(os.name == "posix"),
            )
        except (OSError, ValueError):
            return failure_result(snapshot, "unavailable", "spawn_failed")

        request_prefix = snapshot.request_sha256[:16]
        request_ids = {
            "hello": f"shadow-{request_prefix}-hello",
            "position": f"shadow-{request_prefix}-position",
            "go": f"shadow-{request_prefix}-go",
            "stop": f"shadow-{request_prefix}-stop",
        }
        budget = {
            "action_limit": self.action_limit,
            "hard_time_ms": self.hard_timeout_ms,
            "node_limit": self.node_limit,
            "soft_time_ms": self.soft_timeout_ms,
        }
        phase = "hello"
        last_info: dict[str, Any] = {}
        stdout_buffer = bytearray()
        total_output = 0
        deadline = time.monotonic() + self.hard_timeout_ms / 1000.0
        selector: selectors.BaseSelector | None = None
        try:
            selector = selectors.DefaultSelector()
            assert (
                process.stdin is not None
                and process.stdout is not None
                and process.stderr is not None
            )
            os.set_blocking(process.stdin.fileno(), False)
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            self._send(
                process,
                {
                    "command": "hello",
                    "protocol": CEI_PROTOCOL,
                    "request_id": request_ids["hello"],
                },
                deadline=deadline,
                cancelled=cancelled,
            )
            while True:
                if cancelled.is_set():
                    self._send_stop(process, request_ids)
                    return failure_result(snapshot, "canceled", "turn_canceled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._send_stop(process, request_ids)
                    return failure_result(snapshot, "timed_out", "hard_timeout")
                selected = selector.select(timeout=min(0.02, remaining))
                if not selected and process.poll() is not None:
                    return failure_result(snapshot, "unavailable", "unexpected_eof")
                for key, _mask in selected:
                    try:
                        chunk = os.read(key.fileobj.fileno(), 4_096)
                    except OSError:
                        chunk = b""
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    total_output += len(chunk)
                    if total_output > self.max_output_bytes:
                        return failure_result(snapshot, "invalid", "output_too_large")
                    if key.data == "stderr":
                        continue  # drained but never retained or emitted
                    stdout_buffer.extend(chunk)
                    if b"\n" not in stdout_buffer and len(stdout_buffer) > self.max_line_bytes:
                        return failure_result(snapshot, "invalid", "line_too_large")
                    while b"\n" in stdout_buffer:
                        raw_line, _, remainder = stdout_buffer.partition(b"\n")
                        stdout_buffer = bytearray(remainder)
                        if len(raw_line) > self.max_line_bytes:
                            return failure_result(snapshot, "invalid", "line_too_large")
                        if not raw_line:
                            return failure_result(snapshot, "invalid", "empty_line")
                        response = self._response(raw_line)
                        outcome = self._advance(
                            process,
                            response,
                            phase=phase,
                            request_ids=request_ids,
                            snapshot=snapshot,
                            budget=budget,
                            last_info=last_info,
                            deadline=deadline,
                            cancelled=cancelled,
                        )
                        phase = outcome[0]
                        if outcome[1] is not None:
                            return outcome[1]
        except ContextFishShadowError as exc:
            return failure_result(snapshot, exc.state, exc.diagnostic_code)
        except (BrokenPipeError, KeyError, OSError, ValueError):
            return failure_result(snapshot, "unavailable", "process_io_failed")
        finally:
            if selector is not None:
                try:
                    selector.close()
                except Exception:
                    pass
            self._reap(process)

    @staticmethod
    def _send(
        process: subprocess.Popen[bytes],
        payload: Mapping[str, Any],
        *,
        deadline: float,
        cancelled: CancellationSignal,
    ) -> None:
        if process.stdin is None:
            raise ContextFishShadowError("unavailable", "stdin_unavailable")
        pending = _canonical(dict(payload)) + b"\n"
        offset = 0
        write_selector = selectors.DefaultSelector()
        try:
            write_selector.register(process.stdin, selectors.EVENT_WRITE)
            while offset < len(pending):
                if cancelled.is_set():
                    raise ContextFishShadowError("canceled", "turn_canceled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ContextFishShadowError("timed_out", "hard_timeout")
                if process.poll() is not None:
                    raise ContextFishShadowError("unavailable", "unexpected_eof")
                if not write_selector.select(timeout=min(0.02, remaining)):
                    continue
                try:
                    written = os.write(
                        process.stdin.fileno(), memoryview(pending)[offset:]
                    )
                except BlockingIOError:
                    continue
                if written <= 0:
                    raise ContextFishShadowError("unavailable", "process_io_failed")
                offset += written
        finally:
            write_selector.close()

    def _send_stop(
        self, process: subprocess.Popen[bytes], request_ids: Mapping[str, str]
    ) -> None:
        if process.stdin is None or process.poll() is not None:
            return
        try:
            payload = _canonical(
                {
                    "command": "stop",
                    "protocol": CEI_PROTOCOL,
                    "request_id": request_ids["stop"],
                    "target_request_id": request_ids["go"],
                }
            ) + b"\n"
            os.write(process.stdin.fileno(), payload)
        except (BlockingIOError, BrokenPipeError, OSError):
            pass

    @staticmethod
    def _response(raw_line: bytes) -> dict[str, Any]:
        try:
            value = json.loads(
                raw_line,
                object_pairs_hook=_strict_json_object,
                parse_constant=_reject_json_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ContextFishShadowError("invalid", "malformed_json") from exc
        if not isinstance(value, dict):
            raise ContextFishShadowError("invalid", "response_not_object")
        if value.get("protocol") != CEI_PROTOCOL:
            raise ContextFishShadowError("unsupported", "protocol_mismatch")
        if not isinstance(value.get("request_id"), str):
            raise ContextFishShadowError("invalid", "request_id_missing")
        if value.get("response") not in {
            "ready",
            "info",
            "bestmove",
            "bench",
            "display",
            "stopped",
            "error",
        }:
            raise ContextFishShadowError("invalid", "response_kind_invalid")
        return value

    def _advance(
        self,
        process: subprocess.Popen[bytes],
        response: Mapping[str, Any],
        *,
        phase: str,
        request_ids: Mapping[str, str],
        snapshot: ContextFishShadowSnapshot,
        budget: Mapping[str, int],
        last_info: dict[str, Any],
        deadline: float,
        cancelled: CancellationSignal,
    ) -> tuple[str, ContextFishShadowResult | None]:
        kind = response["response"]
        if kind == "error":
            code = response.get("code")
            unsupported = code in {
                "incompatible_version",
                "unsupported_command",
                "unsupported_protocol",
            }
            raise ContextFishShadowError(
                "unsupported" if unsupported else "invalid",
                "cei_unsupported" if unsupported else "cei_error",
            )
        if phase == "hello":
            if kind != "ready" or response["request_id"] != request_ids["hello"]:
                raise ContextFishShadowError("invalid", "hello_response_invalid")
            self._ready_response(response, ready_for="hello")
            advertised = response.get("max_line_bytes", self.max_line_bytes)
            if (
                isinstance(advertised, bool)
                or not isinstance(advertised, int)
                or advertised < len(snapshot.canonical_json)
            ):
                raise ContextFishShadowError("unsupported", "line_limit_incompatible")
            self._send(
                process,
                {
                    "command": "position",
                    "protocol": CEI_PROTOCOL,
                    "request_id": request_ids["position"],
                    "shadow_snapshot": snapshot.to_mapping(),
                },
                deadline=deadline,
                cancelled=cancelled,
            )
            return "position", None
        if phase == "position":
            if kind != "ready" or response["request_id"] != request_ids["position"]:
                raise ContextFishShadowError("invalid", "position_response_invalid")
            self._ready_response(response, ready_for="position")
            self._send(
                process,
                {
                    "command": "go",
                    "limits": dict(budget),
                    "mode": "acquisition",
                    "protocol": CEI_PROTOCOL,
                    "request_id": request_ids["go"],
                    "searchmoves": list(snapshot.action_ids),
                },
                deadline=deadline,
                cancelled=cancelled,
            )
            return "go", None
        if phase != "go" or response["request_id"] != request_ids["go"]:
            raise ContextFishShadowError("invalid", "go_response_invalid")
        if kind == "info":
            expected_info = {
                "cancellation_poll_node_bound",
                "cancellation_polls",
                "completed_iteration",
                "depth",
                "mode",
                "nodes",
                "policy_sha256",
                "position_sha256",
                "protocol",
                "pvs",
                "request_id",
                "response",
                "score",
                "threat_ids",
                "tt",
                "world_sha256",
            }
            if set(response) != expected_info or response.get("mode") != "acquisition":
                raise ContextFishShadowError("invalid", "info_schema_invalid")
            self._validate_analysis_response(response, snapshot=snapshot, info=True)
            last_info.clear()
            last_info.update(response)
            return "go", None
        if kind != "bestmove":
            raise ContextFishShadowError("invalid", "bestmove_missing")
        required_bestmove = {
            "budget",
            "cancellation_poll_node_bound",
            "cancellation_polls",
            "completed_depth",
            "completed_iteration",
            "evidence_epoch",
            "nodes",
            "outcome",
            "policy_sha256",
            "position_sha256",
            "protocol",
            "pvs",
            "request_id",
            "response",
            "result_sha256",
            "score",
            "threat_ids",
            "tt",
            "world_sha256",
        }
        response_fields = set(response)
        if response_fields != required_bestmove and response_fields != (
            required_bestmove | {"pack_sha256"}
        ):
            raise ContextFishShadowError("invalid", "bestmove_schema_invalid")
        self._validate_analysis_response(response, snapshot=snapshot, info=False)
        outcome = response.get("outcome")
        if not isinstance(outcome, Mapping) or outcome.get("kind") not in {
            "actions",
            "stop",
        }:
            raise ContextFishShadowError("invalid", "bestmove_outcome_invalid")
        if outcome["kind"] == "actions":
            if set(outcome) != {"kind", "ranked_action_ids"}:
                raise ContextFishShadowError("invalid", "bestmove_outcome_invalid")
            recommended = outcome["ranked_action_ids"]
        else:
            if set(outcome) != {"kind", "reason"} or outcome.get("reason") not in {
                "supported",
                "unknown",
                "exhausted",
                "canceled",
                "unsafe",
            }:
                raise ContextFishShadowError("invalid", "bestmove_outcome_invalid")
            recommended = []
        threats = response.get("threat_ids")
        if not isinstance(recommended, list) or not isinstance(threats, list):
            raise ContextFishShadowError("invalid", "bestmove_actions_invalid")
        if len(recommended) != len(set(recommended)) or not set(recommended).issubset(
            snapshot.action_ids
        ):
            raise ContextFishShadowError("invalid", "bestmove_actions_invalid")
        result_budget: dict[str, int] = dict(budget)
        raw_budget = response.get("budget")
        if not isinstance(raw_budget, Mapping) or set(raw_budget) != {
            "actions_remaining",
            "spend_micros_remaining",
            "tokens_remaining",
        }:
            raise ContextFishShadowError("invalid", "budget_invalid")
        for key, value in raw_budget.items():
            if key not in _BUDGET_KEYS or not self._unsigned_integer(value):
                raise ContextFishShadowError("invalid", "budget_invalid")
            result_budget[str(key)] = value
        for key in (
            "cancellation_poll_node_bound",
            "cancellation_polls",
            "completed_depth",
            "completed_iteration",
            "nodes",
        ):
            result_budget[key] = response[key]
        world = response.get("world_sha256")
        policy = response.get("policy_sha256")
        position = _full_hash(
            response.get("position_sha256"), "position_hash_invalid"
        )
        _full_hash(response.get("result_sha256"), "result_hash_invalid")
        world = _full_hash(world, "world_hash_invalid")
        policy = _full_hash(policy, "policy_hash_invalid")
        if world != snapshot.world_sha256 or policy != snapshot.policy_sha256:
            raise ContextFishShadowError("invalid", "snapshot_hash_mismatch")
        if last_info and position != last_info.get("position_sha256"):
            raise ContextFishShadowError("invalid", "position_hash_mismatch")
        normalized_result = {
            "budget": dict(sorted(result_budget.items())),
            "policy_sha256": policy,
            "position_sha256": position,
            "recommended_action_ids": list(recommended),
            "threat_ids": list(threats),
            "world_sha256": world,
        }
        return (
            "done",
            ContextFishShadowResult(
                state="completed",
                world_sha256=world,
                policy_sha256=policy,
                result_sha256=_sha256(normalized_result),
                position_sha256=position,
                recommended_action_ids=tuple(recommended),
                threat_ids=tuple(threats),
                budget=tuple(sorted(result_budget.items())),
            ),
        )

    @staticmethod
    def _unsigned_integer(value: Any) -> bool:
        return (
            not isinstance(value, bool)
            and isinstance(value, int)
            and 0 <= value <= 2**64 - 1
        )

    @classmethod
    def _validate_analysis_response(
        cls,
        response: Mapping[str, Any],
        *,
        snapshot: ContextFishShadowSnapshot,
        info: bool,
    ) -> None:
        numeric_fields = {
            "cancellation_poll_node_bound",
            "cancellation_polls",
            "completed_iteration",
            "nodes",
        }
        numeric_fields.add("depth" if info else "completed_depth")
        if not all(cls._unsigned_integer(response.get(key)) for key in numeric_fields):
            raise ContextFishShadowError("invalid", "analysis_counter_invalid")
        if not info and not cls._unsigned_integer(response.get("evidence_epoch")):
            raise ContextFishShadowError("invalid", "evidence_epoch_invalid")

        score = response.get("score")
        if not isinstance(score, Mapping) or set(score) != _SCORE_KEYS:
            raise ContextFishShadowError("invalid", "score_schema_invalid")
        if any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or not -(2**63) <= value <= 2**63 - 1
            for value in score.values()
        ):
            raise ContextFishShadowError("invalid", "score_value_invalid")

        tt = response.get("tt")
        if (
            not isinstance(tt, Mapping)
            or set(tt) != _TT_KEYS
            or not all(cls._unsigned_integer(value) for value in tt.values())
        ):
            raise ContextFishShadowError("invalid", "tt_schema_invalid")

        threats = response.get("threat_ids")
        if not isinstance(threats, list) or len(threats) > MAX_COLLECTION_ITEMS:
            raise ContextFishShadowError("invalid", "threats_invalid")
        for threat_id in threats:
            _bounded_threat_identifier(threat_id)
        if len(threats) != len(set(threats)):
            raise ContextFishShadowError("invalid", "threat_duplicate")

        pvs = response.get("pvs")
        if not isinstance(pvs, list) or len(pvs) > MAX_COLLECTION_ITEMS:
            raise ContextFishShadowError("invalid", "pvs_invalid")
        ranks: list[int] = []
        for pv in pvs:
            if not isinstance(pv, Mapping) or set(pv) != {"rank", "score", "steps"}:
                raise ContextFishShadowError("invalid", "pv_schema_invalid")
            rank = pv["rank"]
            pv_score = pv["score"]
            if not cls._unsigned_integer(rank) or rank < 1:
                raise ContextFishShadowError("invalid", "pv_rank_invalid")
            if (
                isinstance(pv_score, bool)
                or not isinstance(pv_score, int)
                or not -(2**63) <= pv_score <= 2**63 - 1
            ):
                raise ContextFishShadowError("invalid", "pv_score_invalid")
            ranks.append(rank)
            steps = pv["steps"]
            if not isinstance(steps, list) or len(steps) > MAX_COLLECTION_ITEMS:
                raise ContextFishShadowError("invalid", "pv_steps_invalid")
            for step in steps:
                if not isinstance(step, Mapping) or set(step) != {
                    "action_id",
                    "conditional_on",
                }:
                    raise ContextFishShadowError("invalid", "pv_step_schema_invalid")
                _bounded_identifier(step["action_id"], "pv_action_invalid")
                if step["action_id"] not in snapshot.action_ids:
                    raise ContextFishShadowError("invalid", "pv_action_invalid")
                conditional = step["conditional_on"]
                if conditional is not None:
                    _bounded_identifier(conditional, "pv_condition_invalid")
        if len(ranks) != len(set(ranks)):
            raise ContextFishShadowError("invalid", "pv_rank_duplicate")

        _full_hash(response.get("position_sha256"), "position_hash_invalid")
        world = _full_hash(response.get("world_sha256"), "world_hash_invalid")
        policy = _full_hash(response.get("policy_sha256"), "policy_hash_invalid")
        if (
            world != snapshot.world_sha256
            or policy != snapshot.policy_sha256
        ):
            raise ContextFishShadowError("invalid", "snapshot_hash_mismatch")
        if "pack_sha256" in response:
            _full_hash(response["pack_sha256"], "pack_hash_invalid")

    @staticmethod
    def _ready_response(response: Mapping[str, Any], *, ready_for: str) -> None:
        required = {
            "engine_version",
            "max_line_bytes",
            "protocol",
            "ready_for",
            "request_id",
            "response",
        }
        optional = {
            "pack_sha256",
            "policy_sha256",
            "position_sha256",
            "world_sha256",
        }
        if not required <= set(response) or set(response) - required - optional:
            raise ContextFishShadowError("invalid", "ready_schema_invalid")
        if response.get("ready_for") != ready_for:
            raise ContextFishShadowError("invalid", "ready_target_invalid")
        engine_version = response.get("engine_version")
        if not isinstance(engine_version, str) or not _ASCII_TEXT.fullmatch(engine_version):
            raise ContextFishShadowError("invalid", "engine_version_invalid")
        max_line_bytes = response.get("max_line_bytes")
        if (
            isinstance(max_line_bytes, bool)
            or not isinstance(max_line_bytes, int)
            or not 1_024 <= max_line_bytes <= 4 * 1024 * 1024
        ):
            raise ContextFishShadowError("invalid", "ready_line_limit_invalid")
        for field in optional:
            if field in response:
                _full_hash(response[field], "ready_hash_invalid")

    def _reap(self, process: subprocess.Popen[bytes]) -> None:
        if process.stdin is not None:
            try:
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        try:
            process.wait(timeout=self.cancel_grace_ms / 1000.0)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
            except (OSError, ProcessLookupError):
                pass
            try:
                process.wait(timeout=self.cancel_grace_ms / 1000.0)
            except subprocess.TimeoutExpired:
                try:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except (OSError, ProcessLookupError):
                    pass
                while process.returncode is None:
                    try:
                        process.wait()
                    except InterruptedError:
                        continue
                    except ChildProcessError:
                        process.poll()
        finally:
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass


__all__ = [
    "CEI_PROTOCOL",
    "CancellationSignal",
    "ContextFishShadowError",
    "ContextFishShadowObserver",
    "ContextFishShadowResult",
    "ContextFishShadowSnapshot",
    "ContextFishSubprocessObserver",
    "SHADOW_AUDIT_SCHEMA",
    "SHADOW_REQUEST_SCHEMA",
    "build_shadow_snapshot",
    "failure_result",
    "normalize_observer_result",
    "shadow_audit_payload",
]
