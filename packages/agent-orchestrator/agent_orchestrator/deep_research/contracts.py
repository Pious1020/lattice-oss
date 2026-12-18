"""Strict, transport-neutral contracts for ``lattice.research/v1``.

The deep-research runtime deliberately keeps provider implementations outside
this package.  Workers exchange bounded JSON records; only the coordinator may
stamp run, task, worker, sequence, and epoch identity onto those records.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, Mapping, Protocol


PROTOCOL_ID = "lattice.research/v1"
PROTOCOL_VERSION = 1
PROMPT_SUITE_ID = "lattice.deep-research"
PROMPT_SUITE_VERSION = "1.0.0"
DOCUMENT_NORMALIZATION_VERSION = "lattice.document-normalization/nfc-lines-v1"
DOCUMENT_CHUNK_POLICY_VERSION = "lattice.document-chunks/page-window-v1"

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DOMAIN = re.compile(
    r"^(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_TERMINAL = {
    "completed",
    "partial",
    "canceled",
    "failed",
    "unavailable",
}


class ContractError(ValueError):
    """A research value violated the versioned public contract."""


def canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise ContractError("research value must be strict JSON") from exc


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _mapping(value: Any) -> dict[str, Any]:
    return json.loads(canonical_json(value))


def _identifier(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ContractError(f"{label} is invalid")
    return value


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ContractError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _text(value: Any, label: str, *, max_bytes: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
        or len(value.encode("utf-8")) > max_bytes
    ):
        raise ContractError(f"{label} must be bounded non-empty text")
    return value


def _optional_text(value: Any, label: str, *, max_bytes: int) -> str | None:
    if value is None:
        return None
    return _text(value, label, max_bytes=max_bytes)


def _string_tuple(value: Any, label: str, *, maximum: int = 512) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ContractError(f"{label} must be a bounded sequence")
    if len(value) > maximum:
        raise ContractError(f"{label} exceeds its bound")
    result = tuple(_identifier(item, f"{label} item") for item in value)
    if len(result) != len(set(result)):
        raise ContractError(f"{label} contains duplicates")
    return result


def _strict_payload(value: Any, *, label: str, max_bytes: int = 32 * 1024) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(f"{label} must be an object")
    result = dict(value)
    if len(canonical_json(result).encode("utf-8")) > max_bytes:
        raise ContractError(f"{label} exceeds its byte bound")
    return _mapping(result)


class ResearchMode(StrEnum):
    QUICK_SEARCH = "quick_search"
    DOCUMENT_READ = "document_read"
    DEEP_RESEARCH = "deep_research"
    LOCAL_ATTACHMENT = "local_attachment"


class RunStatus(StrEnum):
    CREATED = "created"
    PLANNING = "planning"
    RESEARCHING = "researching"
    VERIFYING = "verifying"
    SYNTHESIZING = "synthesizing"
    CANCELING = "canceling"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    PARTIAL = "partial"
    CANCELED = "canceled"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"

    @property
    def terminal(self) -> bool:
        return self.value in _TERMINAL


class WorkerRole(StrEnum):
    STRATEGIST = "strategist"
    SOURCE_SCOUT = "source_scout"
    DOCUMENT_ANALYST = "document_analyst"
    VERIFIER = "verifier"
    SYNTHESIZER = "synthesizer"


class MessageKind(StrEnum):
    TASK_ASSIGNED = "task_assigned"
    QUERY_PROPOSED = "query_proposed"
    SOURCE_FOUND = "source_found"
    DOCUMENT_READ = "document_read"
    CLAIM_PROPOSED = "claim_proposed"
    CLAIM_REVIEWED = "claim_reviewed"
    CLAIM_CHALLENGED = "claim_challenged"
    CONFLICT_FOUND = "conflict_found"
    GAP_IDENTIFIED = "gap_identified"
    FOLLOWUP_REQUESTED = "followup_requested"
    TASK_COMPLETED = "task_completed"
    TASK_FAILED = "task_failed"
    BUDGET_WARNING = "budget_warning"
    REPORT_PROPOSED = "report_proposed"


class ClaimStatus(StrEnum):
    PROPOSED = "proposed"
    SUPPORTED = "supported"
    CHALLENGED = "challenged"
    CONFLICTED = "conflicted"
    REJECTED = "rejected"


class OperationState(StrEnum):
    RESERVED = "reserved"
    INVOKED = "invoked"
    SETTLED = "settled"
    RELEASED = "released"
    INDETERMINATE = "indeterminate"


@dataclass(frozen=True, slots=True)
class ResearchPermissions:
    allow_web_search: bool = False
    allow_external_model: bool = False
    allow_attachment_content_to_external_model: bool = False

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, bool)
            for value in (
                self.allow_web_search,
                self.allow_external_model,
                self.allow_attachment_content_to_external_model,
            )
        ):
            raise ContractError("research permissions must be boolean")
        if self.allow_attachment_content_to_external_model and not self.allow_external_model:
            raise ContractError("attachment model permission requires external model permission")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class BudgetVector:
    model_tokens: int = 0
    search_attempts: int = 0
    document_reads: int = 0
    pdf_documents: int = 0
    pdf_pages: int = 0
    bytes: int = 0
    messages: int = 0
    evidence_records: int = 0
    followups: int = 0

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ContractError(f"budget vector {name} must be non-negative integer")

    def __add__(self, other: "BudgetVector") -> "BudgetVector":
        return BudgetVector(
            **{
                name: getattr(self, name) + getattr(other, name)
                for name in asdict(self)
            }
        )

    def __sub__(self, other: "BudgetVector") -> "BudgetVector":
        values = {
            name: getattr(self, name) - getattr(other, name)
            for name in asdict(self)
        }
        if any(value < 0 for value in values.values()):
            raise ContractError("budget vector subtraction would be negative")
        return BudgetVector(**values)

    def within(self, other: "BudgetVector") -> bool:
        return all(getattr(self, name) <= getattr(other, name) for name in asdict(self))

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "BudgetVector":
        return cls(**dict(value or {}))


@dataclass(frozen=True, slots=True)
class ResearchBudget:
    max_workers: int = 5
    max_concurrent_workers: int = 3
    max_tasks: int = 20
    max_task_depth: int = 2
    max_followups: int = 1
    max_model_tokens: int = 50_000
    max_search_queries: int = 12
    max_attempts_per_query: int = 3
    max_search_results: int = 50
    max_search_attempts: int = 12
    max_document_reads: int = 12
    max_pdf_documents: int = 6
    max_pdf_pages: int = 300
    max_bytes: int = 64 * 1024 * 1024
    max_messages: int = 512
    max_evidence_records: int = 512
    max_extracted_characters: int = 1_000_000
    wall_seconds: int = 300

    _CEILINGS: ClassVar[dict[str, int]] = {
        "max_workers": 5,
        "max_concurrent_workers": 3,
        "max_tasks": 20,
        "max_task_depth": 2,
        "max_followups": 2,
        "max_model_tokens": 50_000,
        "max_search_queries": 12,
        "max_attempts_per_query": 3,
        "max_search_results": 50,
        "max_search_attempts": 12,
        "max_document_reads": 12,
        "max_pdf_documents": 6,
        "max_pdf_pages": 300,
        "max_bytes": 64 * 1024 * 1024,
        "max_messages": 512,
        "max_evidence_records": 512,
        "max_extracted_characters": 1_000_000,
        "wall_seconds": 300,
    }

    def __post_init__(self) -> None:
        zero_allowed = {
            "max_followups",
            "max_model_tokens",
            "max_search_queries",
            "max_attempts_per_query",
            "max_search_results",
            "max_search_attempts",
            "max_document_reads",
            "max_pdf_documents",
            "max_pdf_pages",
            "max_bytes",
            "max_extracted_characters",
        }
        for name, ceiling in self._CEILINGS.items():
            value = getattr(self, name)
            minimum = 0 if name in zero_allowed else 1
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not minimum <= value <= ceiling
            ):
                raise ContractError(f"research budget {name} is outside {minimum}..{ceiling}")
        if self.max_concurrent_workers > self.max_workers:
            raise ContractError("concurrent worker bound exceeds worker bound")

    @property
    def limits(self) -> BudgetVector:
        return BudgetVector(
            model_tokens=self.max_model_tokens,
            search_attempts=self.max_search_attempts,
            document_reads=self.max_document_reads,
            pdf_documents=self.max_pdf_documents,
            pdf_pages=self.max_pdf_pages,
            bytes=self.max_bytes,
            messages=self.max_messages,
            evidence_records=self.max_evidence_records,
            followups=self.max_followups,
        )

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "ResearchBudget":
        return cls(**dict(value or {}))


@dataclass(frozen=True, slots=True)
class LocalAttachmentRef:
    """Opaque ownership-bound attachment metadata; never a filesystem path."""

    attachment_id: str
    sha256: str
    display_name: str
    media_type: str
    size_bytes: int

    def __post_init__(self) -> None:
        _identifier(self.attachment_id, "attachment_id")
        _digest(self.sha256, "attachment sha256")
        if (
            not isinstance(self.display_name, str)
            or not self.display_name
            or self.display_name in {".", ".."}
            or "/" in self.display_name
            or "\\" in self.display_name
            or len(self.display_name.encode("utf-8")) > 255
        ):
            raise ContractError("attachment display_name is invalid")
        _text(self.media_type, "attachment media_type", max_bytes=128)
        if (
            isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or not 1 <= self.size_bytes <= 16 * 1024 * 1024
        ):
            raise ContractError("attachment size is outside the bound")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class ResearchRequest:
    mode: ResearchMode | str
    idempotency_key: str
    workspace_id: str
    question: str
    permissions: ResearchPermissions = field(default_factory=ResearchPermissions)
    budget: ResearchBudget = field(default_factory=ResearchBudget)
    urls: tuple[str, ...] = ()
    attachments: tuple[LocalAttachmentRef, ...] = ()
    freshness: str | None = None
    domain_filters: tuple[str, ...] = ()
    protocol_id: str = PROTOCOL_ID

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", ResearchMode(self.mode))
        _identifier(self.idempotency_key, "idempotency_key")
        _identifier(self.workspace_id, "workspace_id")
        _text(self.question, "research question", max_bytes=64 * 1024)
        if self.protocol_id != PROTOCOL_ID:
            raise ContractError("unsupported research protocol")
        if not isinstance(self.permissions, ResearchPermissions):
            raise ContractError("permissions must be ResearchPermissions")
        if not isinstance(self.budget, ResearchBudget):
            raise ContractError("budget must be ResearchBudget")
        object.__setattr__(self, "urls", tuple(self.urls))
        object.__setattr__(self, "attachments", tuple(self.attachments))
        if len(self.urls) > 16 or any(
            not isinstance(url, str)
            or not url.startswith("https://")
            or len(url.encode("utf-8")) > 2_048
            or "\x00" in url
            for url in self.urls
        ):
            raise ContractError("research URLs must be bounded public-HTTPS candidates")
        if len(set(self.urls)) != len(self.urls):
            raise ContractError("research URLs contain duplicates")
        if len(self.attachments) > 12 or any(
            not isinstance(item, LocalAttachmentRef) for item in self.attachments
        ):
            raise ContractError("research attachments are invalid")
        if self.mode == ResearchMode.LOCAL_ATTACHMENT and not self.attachments:
            raise ContractError("local attachment mode requires an attachment")
        if self.mode == ResearchMode.DOCUMENT_READ and not (self.urls or self.attachments):
            raise ContractError("document read mode requires a source")
        if self.freshness is not None and self.freshness not in {
            "any",
            "current",
            "day",
            "week",
            "month",
            "year",
        }:
            raise ContractError("research freshness is invalid")
        normalized_domains = tuple(domain.rstrip(".").casefold() for domain in self.domain_filters)
        if (
            len(normalized_domains) > 10
            or len(normalized_domains) != len(set(normalized_domains))
            or any(not _DOMAIN.fullmatch(domain) for domain in normalized_domains)
        ):
            raise ContractError("research domain filters are invalid")
        object.__setattr__(self, "domain_filters", normalized_domains)

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "mode": self.mode.value,
            "idempotency_key": self.idempotency_key,
            "workspace_id": self.workspace_id,
            "question": self.question,
            "permissions": self.permissions.to_dict(),
            "budget": self.budget.to_dict(),
            "urls": list(self.urls),
            "attachments": [item.to_dict() for item in self.attachments],
            "freshness": self.freshness,
            "domain_filters": list(self.domain_filters),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ResearchRequest":
        raw = dict(value)
        required = {
            "protocol_id",
            "mode",
            "idempotency_key",
            "workspace_id",
            "question",
            "permissions",
            "budget",
            "urls",
            "attachments",
            "freshness",
            "domain_filters",
        }
        if set(raw) != required:
            raise ContractError("research request has an invalid schema")
        return cls(
            protocol_id=raw["protocol_id"],
            mode=raw["mode"],
            idempotency_key=raw["idempotency_key"],
            workspace_id=raw["workspace_id"],
            question=raw["question"],
            permissions=ResearchPermissions(**dict(raw["permissions"])),
            budget=ResearchBudget.from_mapping(raw["budget"]),
            urls=tuple(raw["urls"]),
            attachments=tuple(LocalAttachmentRef(**item) for item in raw["attachments"]),
            freshness=raw["freshness"],
            domain_filters=tuple(raw["domain_filters"]),
        )


@dataclass(frozen=True, slots=True)
class ResearchCapabilities:
    search_configured: bool = False
    search_operational: bool = False
    remote_document_fetch: bool = False
    local_document_parse: bool = False
    pdf_parse: bool = False
    ocr: bool = False
    external_model_configured: bool = False
    planner: bool = False
    verifier: bool = False
    synthesizer: bool = False
    cancellation: str = "cooperative_with_deadline"
    provider_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        boolean_fields = (
            "search_configured",
            "search_operational",
            "remote_document_fetch",
            "local_document_parse",
            "pdf_parse",
            "ocr",
            "external_model_configured",
            "planner",
            "verifier",
            "synthesizer",
        )
        if any(not isinstance(getattr(self, name), bool) for name in boolean_fields):
            raise ContractError("research capabilities must be boolean")
        if self.search_operational and not self.search_configured:
            raise ContractError("operational search must be configured")
        if self.cancellation not in {
            "cooperative_with_deadline",
            "host_enforced",
            "unsupported",
        }:
            raise ContractError("unsupported cancellation capability")
        object.__setattr__(
            self,
            "provider_ids",
            _string_tuple(self.provider_ids, "provider_ids", maximum=16),
        )

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class PromptSuiteRef:
    suite_id: str
    version: str
    content_sha256: str
    role_sha256: dict[str, str]

    def __post_init__(self) -> None:
        _identifier(self.suite_id, "prompt suite id")
        _text(self.version, "prompt suite version", max_bytes=64)
        _digest(self.content_sha256, "prompt suite sha256")
        expected = {"lead", *(role.value for role in WorkerRole)}
        if set(self.role_sha256) != expected:
            raise ContractError("prompt suite role hashes are incomplete")
        for value in self.role_sha256.values():
            _digest(value, "role prompt sha256")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class MessageDraft:
    kind: MessageKind | str
    payload: dict[str, Any]
    recipient_role: WorkerRole | str | None = None
    input_message_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", MessageKind(self.kind))
        if self.recipient_role is not None:
            object.__setattr__(self, "recipient_role", WorkerRole(self.recipient_role))
        object.__setattr__(self, "payload", _strict_payload(self.payload, label="message payload"))
        object.__setattr__(
            self,
            "input_message_ids",
            _string_tuple(self.input_message_ids, "message inputs", maximum=128),
        )


@dataclass(frozen=True, slots=True)
class ResearchMessage:
    schema_version: int
    message_id: str
    run_id: str
    epoch: int
    task_id: str
    sender_worker_id: str
    sender_role: WorkerRole | str
    recipient_role: WorkerRole | str | None
    kind: MessageKind | str
    created_at: str
    input_message_ids: tuple[str, ...]
    payload: dict[str, Any]
    payload_sha256: str

    def __post_init__(self) -> None:
        if self.schema_version != PROTOCOL_VERSION:
            raise ContractError("unsupported message schema")
        for label, value in (
            ("message_id", self.message_id),
            ("run_id", self.run_id),
            ("task_id", self.task_id),
            ("sender_worker_id", self.sender_worker_id),
        ):
            _identifier(value, label)
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 0:
            raise ContractError("message epoch is invalid")
        object.__setattr__(self, "sender_role", WorkerRole(self.sender_role))
        if self.recipient_role is not None:
            object.__setattr__(self, "recipient_role", WorkerRole(self.recipient_role))
        object.__setattr__(self, "kind", MessageKind(self.kind))
        _text(self.created_at, "message time", max_bytes=64)
        object.__setattr__(
            self,
            "input_message_ids",
            _string_tuple(self.input_message_ids, "message inputs", maximum=128),
        )
        object.__setattr__(self, "payload", _strict_payload(self.payload, label="message payload"))
        _digest(self.payload_sha256, "message payload sha256")
        if sha256_json(self.payload) != self.payload_sha256:
            raise ContractError("message payload hash mismatch")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "message_id": self.message_id,
            "run_id": self.run_id,
            "epoch": self.epoch,
            "task_id": self.task_id,
            "sender_worker_id": self.sender_worker_id,
            "sender_role": self.sender_role.value,
            "recipient_role": self.recipient_role.value if self.recipient_role else None,
            "kind": self.kind.value,
            "created_at": self.created_at,
            "input_message_ids": list(self.input_message_ids),
            "payload": self.payload,
            "payload_sha256": self.payload_sha256,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ResearchMessage":
        return cls(**dict(value))


@dataclass(frozen=True, slots=True)
class ResearchTask:
    task_id: str
    run_id: str
    epoch: int
    stage: str
    role: WorkerRole | str
    worker_id: str
    objective: str
    depth: int
    input_message_ids: tuple[str, ...]
    reservation: BudgetVector
    prompt_suite: PromptSuiteRef

    def __post_init__(self) -> None:
        for label, value in (
            ("task_id", self.task_id),
            ("run_id", self.run_id),
            ("worker_id", self.worker_id),
            ("stage", self.stage),
        ):
            _identifier(value, label)
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 0:
            raise ContractError("task epoch is invalid")
        object.__setattr__(self, "role", WorkerRole(self.role))
        _text(self.objective, "task objective", max_bytes=4_096)
        if isinstance(self.depth, bool) or not isinstance(self.depth, int) or not 0 <= self.depth <= 2:
            raise ContractError("task depth is outside the bound")
        object.__setattr__(
            self,
            "input_message_ids",
            _string_tuple(self.input_message_ids, "task inputs", maximum=128),
        )
        if not isinstance(self.reservation, BudgetVector):
            raise ContractError("task reservation is invalid")

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "run_id": self.run_id,
            "epoch": self.epoch,
            "stage": self.stage,
            "role": self.role.value,
            "worker_id": self.worker_id,
            "objective": self.objective,
            "depth": self.depth,
            "input_message_ids": list(self.input_message_ids),
            "reservation": self.reservation.to_dict(),
            "prompt_suite": self.prompt_suite.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class WorkerResult:
    consumed_message_ids: tuple[str, ...]
    messages: tuple[MessageDraft, ...]
    usage: BudgetVector = field(default_factory=BudgetVector)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "consumed_message_ids",
            _string_tuple(self.consumed_message_ids, "worker consumed inputs", maximum=128),
        )
        object.__setattr__(self, "messages", tuple(self.messages))
        if len(self.messages) > 64 or any(
            not isinstance(item, MessageDraft) for item in self.messages
        ):
            raise ContractError("worker messages exceed their bound")
        if not isinstance(self.usage, BudgetVector):
            raise ContractError("worker usage is invalid")


class WorkerExecutor(Protocol):
    def capabilities(self) -> ResearchCapabilities:
        """Return local configuration/capability truth without a provider call."""

    def execute(
        self,
        task: ResearchTask,
        *,
        request: ResearchRequest,
        messages: tuple[ResearchMessage, ...],
        cancel: Any,
        deadline: float,
    ) -> WorkerResult:
        """Run one bounded role operation and return concise structured output."""


@dataclass(frozen=True, slots=True)
class PageRecord:
    page_number: int
    text: str
    text_sha256: str
    text_source: str = "embedded"
    ocr_status: str = "not_requested"

    def __post_init__(self) -> None:
        if isinstance(self.page_number, bool) or not isinstance(self.page_number, int) or self.page_number < 1:
            raise ContractError("document page number must be 1-based")
        if not isinstance(self.text, str) or len(self.text.encode("utf-8")) > 512 * 1024:
            raise ContractError("document page text exceeds its bound")
        _digest(self.text_sha256, "page text sha256")
        if sha256_text(self.text) != self.text_sha256:
            raise ContractError("page text hash mismatch")
        if self.text_source not in {"embedded", "ocr", "none"}:
            raise ContractError("unsupported page text source")
        _text(self.ocr_status, "OCR status", max_bytes=64)

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class ChunkRecord:
    chunk_id: str
    chunk_sha256: str
    document_sha256: str
    page: int
    char_start: int
    char_end: int
    text: str
    text_sha256: str
    policy_version: str

    def __post_init__(self) -> None:
        _identifier(self.chunk_id, "chunk_id")
        _digest(self.chunk_sha256, "chunk sha256")
        _digest(self.document_sha256, "chunk document sha256")
        if (
            isinstance(self.page, bool)
            or not isinstance(self.page, int)
            or self.page < 1
            or isinstance(self.char_start, bool)
            or not isinstance(self.char_start, int)
            or isinstance(self.char_end, bool)
            or not isinstance(self.char_end, int)
            or self.char_start < 0
            or self.char_end <= self.char_start
        ):
            raise ContractError("chunk locator is invalid")
        if not isinstance(self.text, str) or len(self.text.encode("utf-8")) > 128 * 1024:
            raise ContractError("chunk text exceeds its bound")
        _digest(self.text_sha256, "chunk text sha256")
        if sha256_text(self.text) != self.text_sha256:
            raise ContractError("chunk text hash mismatch")
        _text(self.policy_version, "chunk policy version", max_bytes=128)
        if self.char_end - self.char_start != len(self.text):
            raise ContractError("chunk offsets do not span its exact text")
        if self.policy_version != DOCUMENT_CHUNK_POLICY_VERSION:
            raise ContractError("chunk policy version is unsupported")
        expected = sha256_json(
            {
                "document_sha256": self.document_sha256,
                "page": self.page,
                "char_start": self.char_start,
                "char_end": self.char_end,
                "text_sha256": self.text_sha256,
                "policy_version": self.policy_version,
            }
        )
        if self.chunk_sha256 != expected:
            raise ContractError("chunk canonical hash mismatch")
        if self.chunk_id != f"chunk-{expected[:24]}":
            raise ContractError("chunk identity does not match its canonical hash")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class SourceRecord:
    source_id: str
    search_result_id: str
    candidate_url: str
    title: str
    provider_id: str
    metadata_sha256: str
    snippet_sha256: str
    dedupe_key: str
    query_ids: tuple[str, ...]
    attempt_ids: tuple[str, ...]
    query_message_ids: tuple[str, ...]
    retrieval_time: str
    provider_canonical_url: str | None = None
    landing_url: str | None = None
    alias_urls: tuple[str, ...] = ()
    publication_time_state: str = "unknown"
    publication_time_reasons: tuple[str, ...] = ()
    media_hint: str = "unknown"
    media_hint_reasons: tuple[str, ...] = ()
    trust: str = "untrusted"

    def __post_init__(self) -> None:
        _identifier(self.source_id, "source_id")
        _identifier(self.search_result_id, "search_result_id")
        if self.source_id != self.search_result_id:
            raise ContractError("source identity must preserve the search result identity")
        if not self.candidate_url.startswith("https://") or len(self.candidate_url) > 2_048:
            raise ContractError("source candidate URL must be bounded HTTPS")
        _text(self.title, "source title", max_bytes=2_048)
        _identifier(self.provider_id, "source provider")
        _digest(self.metadata_sha256, "source metadata sha256")
        _digest(self.snippet_sha256, "source snippet sha256")
        _text(self.dedupe_key, "source dedupe key", max_bytes=2_048)
        object.__setattr__(
            self,
            "query_ids",
            _string_tuple(self.query_ids, "source query IDs", maximum=32),
        )
        object.__setattr__(
            self,
            "attempt_ids",
            _string_tuple(self.attempt_ids, "source attempt IDs", maximum=64),
        )
        if not self.query_ids or not self.attempt_ids:
            raise ContractError("source must preserve search query and attempt provenance")
        object.__setattr__(
            self,
            "query_message_ids",
            _string_tuple(self.query_message_ids, "source query messages", maximum=32),
        )
        _text(self.retrieval_time, "source retrieval time", max_bytes=64)
        for value in (self.provider_canonical_url, self.landing_url):
            if value is not None and (
                not isinstance(value, str)
                or not value.startswith("https://")
                or len(value) > 2_048
            ):
                raise ContractError("source provider alias URL is invalid")
        if len(self.alias_urls) > 16 or any(
            not isinstance(item, str) or not item.startswith("https://") or len(item) > 2_048
            for item in self.alias_urls
        ):
            raise ContractError("source aliases are invalid")
        object.__setattr__(self, "alias_urls", tuple(self.alias_urls))
        if self.publication_time_state not in {"reported", "unknown"}:
            raise ContractError("source publication-time state is invalid")
        if (
            len(self.publication_time_reasons) > 16
            or any(not isinstance(item, str) or not item for item in self.publication_time_reasons)
        ):
            raise ContractError("source publication-time reasons are invalid")
        object.__setattr__(
            self, "publication_time_reasons", tuple(self.publication_time_reasons)
        )
        if self.media_hint not in {"pdf", "html", "unknown"}:
            raise ContractError("source media hint is invalid")
        if (
            len(self.media_hint_reasons) > 16
            or any(not isinstance(item, str) or not item for item in self.media_hint_reasons)
        ):
            raise ContractError("source media hint reasons are invalid")
        object.__setattr__(self, "media_hint_reasons", tuple(self.media_hint_reasons))
        if self.trust != "untrusted":
            raise ContractError("remote source trust must remain untrusted")

    def to_dict(self) -> dict[str, Any]:
        return {
            **_mapping(asdict(self)),
            "query_message_ids": list(self.query_message_ids),
            "query_ids": list(self.query_ids),
            "attempt_ids": list(self.attempt_ids),
            "alias_urls": list(self.alias_urls),
            "media_hint_reasons": list(self.media_hint_reasons),
        }


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    document_id: str
    artifact_id: str
    source_id: str | None
    attachment_id: str | None
    requested_url: str | None
    final_url: str | None
    discovery_result_id: str | None
    document_sha256: str
    extraction_sha256: str
    normalization_version: str
    media_type: str
    parser_id: str
    parser_version: str
    parser_policy_version: str
    pages: tuple[PageRecord, ...]
    chunks: tuple[ChunkRecord, ...]
    retrieved_at: str | None = None
    trust: str = "untrusted"

    def __post_init__(self) -> None:
        _identifier(self.document_id, "document_id")
        _identifier(self.artifact_id, "document artifact_id")
        if self.source_id is not None:
            _identifier(self.source_id, "document source_id")
        if self.attachment_id is not None:
            _identifier(self.attachment_id, "document attachment_id")
        if self.discovery_result_id is not None:
            _identifier(self.discovery_result_id, "document discovery_result_id")
        remote = self.requested_url is not None or self.final_url is not None
        if remote:
            if (
                self.attachment_id is not None
                or self.requested_url is None
                or self.final_url is None
                or not self.requested_url.startswith("https://")
                or not self.final_url.startswith("https://")
                or len(self.requested_url) > 2_048
                or len(self.final_url) > 2_048
            ):
                raise ContractError("remote document acquisition identity is incomplete")
            if (self.source_id is None) != (self.discovery_result_id is None):
                raise ContractError("remote discovery identity is incomplete")
        elif (
            self.attachment_id is None
            or self.source_id is not None
            or self.discovery_result_id is not None
        ):
            raise ContractError("local document acquisition identity is incomplete")
        _digest(self.document_sha256, "document sha256")
        if self.artifact_id != f"artifact-{self.document_sha256[:24]}":
            raise ContractError("document artifact identity does not match its bytes")
        _digest(self.extraction_sha256, "extraction sha256")
        _text(self.normalization_version, "normalization version", max_bytes=128)
        if self.normalization_version != DOCUMENT_NORMALIZATION_VERSION:
            raise ContractError("document normalization version is unsupported")
        for label, value, size in (
            ("media_type", self.media_type, 128),
            ("parser_id", self.parser_id, 128),
            ("parser_version", self.parser_version, 64),
            ("parser_policy_version", self.parser_policy_version, 128),
        ):
            _text(value, label, max_bytes=size)
        object.__setattr__(self, "pages", tuple(self.pages))
        object.__setattr__(self, "chunks", tuple(self.chunks))
        if not 1 <= len(self.pages) <= 1_000 or any(
            not isinstance(page, PageRecord) for page in self.pages
        ):
            raise ContractError("document pages are invalid")
        if tuple(page.page_number for page in self.pages) != tuple(range(1, len(self.pages) + 1)):
            raise ContractError("document pages must be contiguous and 1-based")
        expected_extraction_sha256 = sha256_json(
            {
                "normalization_version": self.normalization_version,
                "pages": [
                    {
                        "page_number": page.page_number,
                        "text_sha256": page.text_sha256,
                        "text_source": page.text_source,
                    }
                    for page in self.pages
                ],
            }
        )
        if self.extraction_sha256 != expected_extraction_sha256:
            raise ContractError("extraction sha256 does not match canonical pages")
        if len(self.chunks) > 4_096 or any(not isinstance(chunk, ChunkRecord) for chunk in self.chunks):
            raise ContractError("document chunks are invalid")
        chunk_ids = [chunk.chunk_id for chunk in self.chunks]
        if len(chunk_ids) != len(set(chunk_ids)):
            raise ContractError("document chunks contain duplicate IDs")
        if any(
            chunk.page > len(self.pages)
            or chunk.document_sha256 != self.document_sha256
            or chunk.char_end > len(self.pages[chunk.page - 1].text)
            or self.pages[chunk.page - 1].text[
                chunk.char_start : chunk.char_end
            ]
            != chunk.text
            for chunk in self.chunks
        ):
            raise ContractError("document chunk binding is invalid")
        _optional_text(self.retrieved_at, "retrieval time", max_bytes=64)
        if self.trust != "untrusted":
            raise ContractError("document content must remain untrusted")

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "artifact_id": self.artifact_id,
            "source_id": self.source_id,
            "attachment_id": self.attachment_id,
            "requested_url": self.requested_url,
            "final_url": self.final_url,
            "discovery_result_id": self.discovery_result_id,
            "document_sha256": self.document_sha256,
            "extraction_sha256": self.extraction_sha256,
            "normalization_version": self.normalization_version,
            "media_type": self.media_type,
            "parser_id": self.parser_id,
            "parser_version": self.parser_version,
            "parser_policy_version": self.parser_policy_version,
            "pages": [page.to_dict() for page in self.pages],
            "chunks": [chunk.to_dict() for chunk in self.chunks],
            "retrieved_at": self.retrieved_at,
            "trust": self.trust,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "DocumentRecord":
        raw = dict(value)
        raw["pages"] = tuple(PageRecord(**page) for page in raw.get("pages", ()))
        chunks = []
        for item in raw.get("chunks", ()):
            chunk = dict(item)
            if "page" not in chunk and {"page_start", "page_end"} <= set(chunk):
                if chunk["page_start"] != chunk["page_end"]:
                    raise ContractError("document chunk must address exactly one page")
                chunk["page"] = chunk.pop("page_start")
                chunk.pop("page_end")
            chunks.append(ChunkRecord(**chunk))
        raw["chunks"] = tuple(chunks)
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    evidence_id: str
    citation_id: str
    document_id: str
    document_sha256: str
    extraction_sha256: str
    page_number: int
    page_text_sha256: str
    chunk_id: str
    chunk_sha256: str
    start_offset: int
    end_offset: int
    excerpt: str
    excerpt_sha256: str
    trust: str = "untrusted"

    def __post_init__(self) -> None:
        _identifier(self.evidence_id, "evidence_id")
        _identifier(self.citation_id, "evidence citation_id")
        _identifier(self.document_id, "evidence document_id")
        _digest(self.document_sha256, "evidence document sha256")
        _digest(self.extraction_sha256, "evidence extraction sha256")
        _digest(self.page_text_sha256, "evidence page text sha256")
        _identifier(self.chunk_id, "evidence chunk_id")
        _digest(self.chunk_sha256, "evidence chunk sha256")
        if isinstance(self.page_number, bool) or not isinstance(self.page_number, int) or self.page_number < 1:
            raise ContractError("evidence page number must be 1-based")
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in (self.start_offset, self.end_offset)
        ) or self.end_offset <= self.start_offset:
            raise ContractError("evidence offsets are invalid")
        _text(self.excerpt, "evidence excerpt", max_bytes=8_192)
        _digest(self.excerpt_sha256, "evidence excerpt sha256")
        if sha256_text(self.excerpt) != self.excerpt_sha256:
            raise ContractError("evidence excerpt hash mismatch")
        if self.end_offset - self.start_offset != len(self.excerpt):
            raise ContractError("evidence offsets do not span its exact excerpt")
        citation_sha256 = sha256_json(
            {
                "document_sha256": self.document_sha256,
                "extraction_sha256": self.extraction_sha256,
                "page": self.page_number,
                "page_text_sha256": self.page_text_sha256,
                "chunk_sha256": self.chunk_sha256,
                "excerpt_start": self.start_offset,
                "excerpt_end": self.end_offset,
                "excerpt_sha256": self.excerpt_sha256,
            }
        )
        if self.citation_id != f"cite-{citation_sha256[:24]}":
            raise ContractError("evidence citation identity is invalid")
        if self.trust != "untrusted":
            raise ContractError("evidence trust must remain untrusted")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class ClaimRecord:
    claim_id: str
    statement: str
    evidence_ids: tuple[str, ...]
    status: ClaimStatus | str = ClaimStatus.PROPOSED
    kind: str = "fact"

    def __post_init__(self) -> None:
        _identifier(self.claim_id, "claim_id")
        _text(self.statement, "claim statement", max_bytes=8_192)
        object.__setattr__(
            self,
            "evidence_ids",
            _string_tuple(self.evidence_ids, "claim evidence", maximum=32),
        )
        object.__setattr__(self, "status", ClaimStatus(self.status))
        if self.kind not in {"fact", "inference", "assumption"}:
            raise ContractError("claim kind is unsupported")

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "statement": self.statement,
            "evidence_ids": list(self.evidence_ids),
            "status": self.status.value,
            "kind": self.kind,
        }


@dataclass(frozen=True, slots=True)
class CitationRecord:
    citation_id: str
    evidence_ids: tuple[str, ...]
    document_ids: tuple[str, ...]
    document_sha256: str
    extraction_sha256: str
    page_number: int
    page_text_sha256: str
    chunk_id: str
    chunk_sha256: str
    start_offset: int
    end_offset: int
    excerpt_sha256: str

    def __post_init__(self) -> None:
        for label, value in (
            ("citation_id", self.citation_id),
            ("chunk_id", self.chunk_id),
        ):
            _identifier(value, label)
        object.__setattr__(
            self,
            "evidence_ids",
            _string_tuple(self.evidence_ids, "citation evidence IDs", maximum=64),
        )
        object.__setattr__(
            self,
            "document_ids",
            _string_tuple(self.document_ids, "citation document IDs", maximum=64),
        )
        if not self.evidence_ids or not self.document_ids:
            raise ContractError("citation acquisition bindings are empty")
        for label, value in (
            ("document_sha256", self.document_sha256),
            ("extraction_sha256", self.extraction_sha256),
            ("page_text_sha256", self.page_text_sha256),
            ("chunk_sha256", self.chunk_sha256),
            ("excerpt_sha256", self.excerpt_sha256),
        ):
            _digest(value, label)
        if self.page_number < 1 or self.start_offset < 0 or self.end_offset <= self.start_offset:
            raise ContractError("citation locator is invalid")
        citation_sha256 = sha256_json(
            {
                "document_sha256": self.document_sha256,
                "extraction_sha256": self.extraction_sha256,
                "page": self.page_number,
                "page_text_sha256": self.page_text_sha256,
                "chunk_sha256": self.chunk_sha256,
                "excerpt_start": self.start_offset,
                "excerpt_end": self.end_offset,
                "excerpt_sha256": self.excerpt_sha256,
            }
        )
        if self.citation_id != f"cite-{citation_sha256[:24]}":
            raise ContractError("citation identity is invalid")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class ConflictRecord:
    conflict_id: str
    claim_ids: tuple[str, ...]
    description: str
    material: bool = True

    def __post_init__(self) -> None:
        _identifier(self.conflict_id, "conflict_id")
        object.__setattr__(
            self,
            "claim_ids",
            _string_tuple(self.claim_ids, "conflict claims", maximum=16),
        )
        if len(self.claim_ids) < 2:
            raise ContractError("conflict must bind at least two claims")
        _text(self.description, "conflict description", max_bytes=4_096)
        if not isinstance(self.material, bool):
            raise ContractError("conflict material flag must be boolean")

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "claim_ids": list(self.claim_ids),
            "description": self.description,
            "material": self.material,
        }


@dataclass(frozen=True, slots=True)
class GapRecord:
    gap_id: str
    description: str
    blocking: bool = False

    def __post_init__(self) -> None:
        _identifier(self.gap_id, "gap_id")
        _text(self.description, "gap description", max_bytes=4_096)
        if not isinstance(self.blocking, bool):
            raise ContractError("gap blocking flag must be boolean")

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class ReportClaim:
    claim_id: str
    text: str
    citation_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _identifier(self.claim_id, "report claim_id")
        _text(self.text, "report claim text", max_bytes=8_192)
        object.__setattr__(
            self,
            "citation_ids",
            _string_tuple(self.citation_ids, "report citations", maximum=32),
        )
        if not self.citation_ids:
            raise ContractError("report claim must have a citation")

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "text": self.text,
            "citation_ids": list(self.citation_ids),
        }


@dataclass(frozen=True, slots=True)
class ReportDraft:
    title: str
    claims: tuple[ReportClaim, ...]
    source_ids: tuple[str, ...] = ()
    conflict_ids: tuple[str, ...] = ()
    gap_ids: tuple[str, ...] = ()
    limitation_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _text(self.title, "report title", max_bytes=512)
        object.__setattr__(self, "claims", tuple(self.claims))
        if len(self.claims) > 128 or any(not isinstance(item, ReportClaim) for item in self.claims):
            raise ContractError("report claims are invalid")
        claim_ids = [item.claim_id for item in self.claims]
        if len(claim_ids) != len(set(claim_ids)):
            raise ContractError("report repeats a claim")
        for name in ("source_ids", "conflict_ids", "gap_ids", "limitation_codes"):
            object.__setattr__(
                self,
                name,
                _string_tuple(getattr(self, name), f"report {name}", maximum=128),
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "claims": [item.to_dict() for item in self.claims],
            "source_ids": list(self.source_ids),
            "conflict_ids": list(self.conflict_ids),
            "gap_ids": list(self.gap_ids),
            "limitation_codes": list(self.limitation_codes),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ReportDraft":
        raw = dict(value)
        required = {
            "title",
            "claims",
            "source_ids",
            "conflict_ids",
            "gap_ids",
            "limitation_codes",
        }
        if set(raw) != required:
            raise ContractError("report draft has an invalid schema")
        return cls(
            title=raw["title"],
            claims=tuple(ReportClaim(**item) for item in raw["claims"]),
            source_ids=tuple(raw["source_ids"]),
            conflict_ids=tuple(raw["conflict_ids"]),
            gap_ids=tuple(raw["gap_ids"]),
            limitation_codes=tuple(raw["limitation_codes"]),
        )


@dataclass(frozen=True, slots=True)
class ResearchReport:
    run_id: str
    prompt_suite: PromptSuiteRef
    markdown: str
    markdown_sha256: str
    claim_ids: tuple[str, ...]
    citation_ids: tuple[str, ...]
    source_ids: tuple[str, ...]
    citations: tuple[CitationRecord, ...]
    sources: tuple[SourceRecord, ...]
    conflict_ids: tuple[str, ...]
    gap_ids: tuple[str, ...]
    limitation_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        _identifier(self.run_id, "report run_id")
        if not isinstance(self.markdown, str) or len(self.markdown.encode("utf-8")) > 512 * 1024:
            raise ContractError("report markdown exceeds its bound")
        _digest(self.markdown_sha256, "report markdown sha256")
        if sha256_text(self.markdown) != self.markdown_sha256:
            raise ContractError("report markdown hash mismatch")
        object.__setattr__(self, "citations", tuple(self.citations))
        object.__setattr__(self, "sources", tuple(self.sources))
        for name in (
            "claim_ids",
            "citation_ids",
            "source_ids",
            "conflict_ids",
            "gap_ids",
            "limitation_codes",
        ):
            object.__setattr__(
                self,
                name,
                _string_tuple(getattr(self, name), f"report {name}", maximum=512),
            )
        if any(not isinstance(item, CitationRecord) for item in self.citations):
            raise ContractError("report citations are invalid")
        if any(not isinstance(item, SourceRecord) for item in self.sources):
            raise ContractError("report sources are invalid")
        if tuple(sorted(item.citation_id for item in self.citations)) != tuple(
            sorted(self.citation_ids)
        ):
            raise ContractError("report citation records do not match citation IDs")
        if tuple(sorted(item.source_id for item in self.sources)) != tuple(
            sorted(self.source_ids)
        ):
            raise ContractError("report source records do not match source IDs")

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "prompt_suite": self.prompt_suite.to_dict(),
            "markdown": self.markdown,
            "markdown_sha256": self.markdown_sha256,
            "claim_ids": list(self.claim_ids),
            "citation_ids": list(self.citation_ids),
            "source_ids": list(self.source_ids),
            "citations": [item.to_dict() for item in self.citations],
            "sources": [item.to_dict() for item in self.sources],
            "conflict_ids": list(self.conflict_ids),
            "gap_ids": list(self.gap_ids),
            "limitation_codes": list(self.limitation_codes),
        }


@dataclass(frozen=True, slots=True)
class ResearchEvent:
    schema_version: int
    event_id: str
    sequence: int
    run_id: str
    epoch: int
    kind: str
    recorded_at: str
    data: dict[str, Any]
    data_sha256: str
    previous_hash: str
    event_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != PROTOCOL_VERSION:
            raise ContractError("unsupported event schema")
        _identifier(self.event_id, "event_id")
        _identifier(self.run_id, "event run_id")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1:
            raise ContractError("event sequence is invalid")
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 0:
            raise ContractError("event epoch is invalid")
        _identifier(self.kind, "event kind")
        _text(self.recorded_at, "event time", max_bytes=64)
        object.__setattr__(self, "data", _strict_payload(self.data, label="event data", max_bytes=1024 * 1024))
        for label, value in (
            ("data_sha256", self.data_sha256),
            ("previous_hash", self.previous_hash),
            ("event_hash", self.event_hash),
        ):
            _digest(value, label)

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class PublicResearchEvent:
    protocol_id: str
    event_id: str
    sequence: int
    run_id: str
    epoch: int
    type: str
    created_at: str
    data: dict[str, Any]

    def __post_init__(self) -> None:
        if self.protocol_id != PROTOCOL_ID:
            raise ContractError("unsupported public event protocol")
        _identifier(self.event_id, "public event_id")
        _identifier(self.run_id, "public event run_id")
        _identifier(self.type, "public event type")
        object.__setattr__(self, "data", _strict_payload(self.data, label="public event data"))

    def to_dict(self) -> dict[str, Any]:
        return _mapping(asdict(self))


@dataclass(frozen=True, slots=True)
class ResearchRunProjection:
    protocol_id: str
    run_id: str
    mode: ResearchMode | str
    status: RunStatus | str
    epoch: int
    question_sha256: str
    prompt_suite: PromptSuiteRef
    capabilities: ResearchCapabilities
    budget: ResearchBudget
    used: BudgetVector
    reserved: BudgetVector
    latest_sequence: int
    latest_event_id: str
    worker_roles: tuple[WorkerRole | str, ...]
    source_count: int
    document_count: int
    evidence_count: int
    supported_claim_count: int
    conflict_count: int
    gap_count: int
    report_sha256: str | None = None
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if self.protocol_id != PROTOCOL_ID:
            raise ContractError("unsupported run projection protocol")
        _identifier(self.run_id, "projection run_id")
        object.__setattr__(self, "mode", ResearchMode(self.mode))
        object.__setattr__(self, "status", RunStatus(self.status))
        _digest(self.question_sha256, "question sha256")
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 0:
            raise ContractError("projection epoch is invalid")
        if self.latest_sequence < 1:
            raise ContractError("projection event cursor is invalid")
        _identifier(self.latest_event_id, "projection event_id")
        roles = tuple(WorkerRole(role) for role in self.worker_roles)
        if len(roles) != len(set(roles)):
            raise ContractError("projection worker roles contain duplicates")
        object.__setattr__(self, "worker_roles", roles)
        for name in (
            "source_count",
            "document_count",
            "evidence_count",
            "supported_claim_count",
            "conflict_count",
            "gap_count",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ContractError(f"projection {name} is invalid")
        if self.report_sha256 is not None:
            _digest(self.report_sha256, "projection report sha256")
        if self.reason_code is not None:
            _identifier(self.reason_code, "projection reason code")

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "run_id": self.run_id,
            "mode": self.mode.value,
            "status": self.status.value,
            "epoch": self.epoch,
            "question_sha256": self.question_sha256,
            "prompt_suite": self.prompt_suite.to_dict(),
            "capabilities": self.capabilities.to_dict(),
            "budget": self.budget.to_dict(),
            "used": self.used.to_dict(),
            "reserved": self.reserved.to_dict(),
            "latest_sequence": self.latest_sequence,
            "latest_event_id": self.latest_event_id,
            "worker_roles": [role.value for role in self.worker_roles],
            "source_count": self.source_count,
            "document_count": self.document_count,
            "evidence_count": self.evidence_count,
            "supported_claim_count": self.supported_claim_count,
            "conflict_count": self.conflict_count,
            "gap_count": self.gap_count,
            "report_sha256": self.report_sha256,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True, slots=True)
class ResearchServiceCapabilities:
    protocol_id: str
    worker: ResearchCapabilities
    prompt_suite: PromptSuiteRef
    modes: dict[str, bool]
    budget_ceilings: dict[str, int]
    durable_replay: bool = True
    resume: str = "interrupted_only"

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_id": self.protocol_id,
            "worker": self.worker.to_dict(),
            "prompt_suite": self.prompt_suite.to_dict(),
            "modes": dict(self.modes),
            "budget_ceilings": dict(self.budget_ceilings),
            "durable_replay": self.durable_replay,
            "resume": self.resume,
        }


def validate_finite_deadline(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError("worker deadline must be finite")
    return float(value)


__all__ = [
    "BudgetVector",
    "CitationRecord",
    "ChunkRecord",
    "ClaimRecord",
    "ClaimStatus",
    "ConflictRecord",
    "ContractError",
    "DocumentRecord",
    "DOCUMENT_CHUNK_POLICY_VERSION",
    "DOCUMENT_NORMALIZATION_VERSION",
    "EvidenceRecord",
    "GapRecord",
    "LocalAttachmentRef",
    "MessageDraft",
    "MessageKind",
    "OperationState",
    "PROTOCOL_ID",
    "PROTOCOL_VERSION",
    "PROMPT_SUITE_ID",
    "PROMPT_SUITE_VERSION",
    "PageRecord",
    "PromptSuiteRef",
    "PublicResearchEvent",
    "ReportClaim",
    "ReportDraft",
    "ResearchBudget",
    "ResearchCapabilities",
    "ResearchEvent",
    "ResearchMessage",
    "ResearchMode",
    "ResearchPermissions",
    "ResearchReport",
    "ResearchRequest",
    "ResearchRunProjection",
    "ResearchServiceCapabilities",
    "ResearchTask",
    "RunStatus",
    "SourceRecord",
    "WorkerExecutor",
    "WorkerResult",
    "WorkerRole",
    "canonical_json",
    "sha256_json",
    "sha256_text",
    "validate_finite_deadline",
]
