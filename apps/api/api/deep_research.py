"""Additive, bounded HTTP transport for reliable research protocol v1.

The transport deliberately owns no provider, model, parser, or filesystem paths.
Production composition injects a backend implementing :class:`DeepResearchBackend`;
without one, capability discovery is truthful and every mutating operation fails
closed before any external work can begin.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import inspect
import json
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from api.assistant import public_text_contains_local_path
from api.config import no_store_headers


PROTOCOL_VERSION = "lattice.research/v1"
MAX_RESEARCH_REQUEST_BYTES = 24 * 1024 * 1024
MAX_ATTACHMENT_BYTES = 16 * 1024 * 1024
MAX_PUBLIC_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PUBLIC_EVENTS = 256
MAX_PUBLIC_DEPTH = 12
MAX_PUBLIC_NODES = 10_000
MAX_PUBLIC_REPORT_BYTES = 512 * 1024
MAX_PUBLIC_CITATIONS = 512
MAX_PUBLIC_DOCUMENTS = 64

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}\Z")
_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_FORBIDDEN_PUBLIC_KEYS = frozenset(
    {
        "api_key",
        "attachment_bytes",
        "attachment_content",
        "attachment_text",
        "chain_of_thought",
        "content_base64",
        "cookie",
        "credentials",
        "internal_event",
        "local_path",
        "parser_stderr",
        "private_message",
        "prompt",
        "prompt_body",
        "provider_body",
        "provider_response_body",
        "raw_bytes",
        "secret",
    }
)

_RUN_STATUSES = frozenset(
    {
        "created",
        "planning",
        "researching",
        "verifying",
        "synthesizing",
        "canceling",
        "interrupted",
        "completed",
        "partial",
        "canceled",
        "failed",
        "unavailable",
    }
)
_REPORT_STATUSES = frozenset(
    {"completed", "partial", "canceled", "failed", "unavailable"}
)
_WORKER_ROLES = frozenset(
    {
        "strategist",
        "source_scout",
        "document_analyst",
        "verifier",
        "synthesizer",
    }
)
_PUBLIC_EVENT_TYPES = frozenset(
    {
        "budget_exhausted",
        "budget_warning",
        "claim_check_completed",
        "claim_check_started",
        "claim_reviewed",
        "conflict_found",
        "document_parsed",
        "document_read",
        "document_read_completed",
        "document_read_failed",
        "document_read_started",
        "execution_claimed",
        "execution_released",
        "followup_requested",
        "gap_identified",
        "operation_indeterminate",
        "operation_invoked",
        "operation_released",
        "operation_reserved",
        "plan_created",
        "planning_started",
        "query_planned",
        "report_ready",
        "report_published",
        "run_canceled",
        "run_canceling",
        "run_completed",
        "run_created",
        "run_failed",
        "run_interrupted",
        "run_partial",
        "run_resumed",
        "run_started",
        "run_unavailable",
        "run_terminal",
        "search_completed",
        "search_failed",
        "search_started",
        "source_found",
        "source_selected",
        "status_changed",
        "synthesis_completed",
        "synthesis_started",
        "task_completed",
        "task_failed",
        "task_assigned",
        "task_started",
    }
)
_PUBLIC_EVENT_DATA_KEYS = frozenset(
    {
        "claim_id",
        "completed_count",
        "conflict_id",
        "count",
        "current",
        "citation_count",
        "claim_count",
        "depth",
        "document_id",
        "document_sha256",
        "epoch",
        "execution_id",
        "failure_code",
        "from_epoch",
        "gap_id",
        "input_message_count",
        "limit",
        "media_type",
        "message_count",
        "message_kinds",
        "mode",
        "operation_id",
        "page_count",
        "provider_id",
        "prompt_suite_sha256",
        "purpose",
        "query",
        "query_count",
        "query_id",
        "question_sha256",
        "reason_code",
        "report_sha256",
        "reservation",
        "reserved",
        "retryable",
        "role",
        "source_id",
        "source_count",
        "stage",
        "status",
        "task_id",
        "total_count",
        "used",
        "usage",
        "worker_role",
    }
)
_BUDGET_VECTOR_KEYS = frozenset(
    {
        "bytes",
        "document_reads",
        "evidence_records",
        "followups",
        "messages",
        "model_tokens",
        "pdf_documents",
        "pdf_pages",
        "search_attempts",
    }
)
_BUDGET_CEILING_KEYS = frozenset(
    {
        "max_attempts_per_query",
        "max_bytes",
        "max_concurrent_workers",
        "max_dependency_depth",
        "max_document_reads",
        "max_documents",
        "max_evidence_records",
        "max_extracted_characters",
        "max_followups",
        "max_ledger_records",
        "max_messages",
        "max_model_tokens",
        "max_pdf_documents",
        "max_pdf_pages",
        "max_pdfs",
        "max_remote_bytes",
        "max_search_attempts",
        "max_search_queries",
        "max_search_results",
        "max_task_depth",
        "max_tasks",
        "max_wall_seconds",
        "max_workers",
        "wall_seconds",
    }
)
_METRIC_KEYS = frozenset(
    {
        "claims",
        "conflicts",
        "documents",
        "evidence",
        "followups",
        "gaps",
        "model_tokens",
        "pdf_pages",
        "search_attempts",
        "search_queries",
        "sources",
        "tasks",
    }
)
_PUBLIC_ERROR_POLICIES: dict[str, tuple[str, int, bool]] = {
    "capacity_exhausted": (
        "research capacity is temporarily exhausted",
        503,
        True,
    ),
    "cancellation_failed": ("research cancellation failed safely", 500, False),
    "idempotency_conflict": (
        "idempotency key is already bound to a different request",
        409,
        False,
    ),
    "invalid_backend_projection": (
        "research state could not be published safely",
        500,
        False,
    ),
    "invalid_run_state": ("research run is not in a valid state", 409, False),
    "provider_unavailable": (
        "a required research provider is unavailable",
        503,
        True,
    ),
    "rate_limited": ("research requests are temporarily rate limited", 429, True),
    "report_unavailable": ("research report is not available", 409, False),
    "research_operation_failed": ("research operation failed safely", 500, False),
    "research_unavailable": ("reliable research is not configured", 503, True),
    "resume_unavailable": ("research run cannot be resumed", 409, False),
    "run_not_found": ("research run was not found", 404, False),
    "unauthorized": (
        "request could not be attributed to a trusted principal",
        401,
        False,
    ),
}


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)


class ResearchBudgets(_StrictModel):
    """Caller-lowerable protocol-v1 budgets, bounded by server ceilings."""

    max_workers: int | None = Field(default=None, ge=1, le=5)
    max_concurrent_workers: int | None = Field(default=None, ge=1, le=3)
    max_tasks: int | None = Field(default=None, ge=1, le=20)
    max_dependency_depth: int | None = Field(default=None, ge=1, le=2)
    max_followups: int | None = Field(default=None, ge=0, le=2)
    max_search_queries: int | None = Field(default=None, ge=0, le=12)
    max_attempts_per_query: int | None = Field(default=None, ge=0, le=3)
    max_search_results: int | None = Field(default=None, ge=0, le=50)
    max_documents: int | None = Field(default=None, ge=0, le=12)
    max_pdfs: int | None = Field(default=None, ge=0, le=6)
    max_remote_bytes: int | None = Field(default=None, ge=0, le=64 * 1024 * 1024)
    max_pdf_pages: int | None = Field(default=None, ge=0, le=300)
    max_extracted_characters: int | None = Field(default=None, ge=0, le=1_000_000)
    max_model_tokens: int | None = Field(default=None, ge=0, le=50_000)
    max_messages: int | None = Field(default=None, ge=1, le=512)
    max_ledger_records: int | None = Field(default=None, ge=1, le=512)
    max_wall_seconds: int | None = Field(default=None, ge=1, le=300)


class ResearchAttachment(_StrictModel):
    """Local attachment bytes; paths and implicit file access are not accepted."""

    filename: str = Field(min_length=1, max_length=255)
    declared_media_type: Literal["application/pdf"]
    content_base64: str = Field(
        min_length=4,
        max_length=((MAX_ATTACHMENT_BYTES + 2) // 3) * 4,
    )
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("filename")
    @classmethod
    def _validate_filename(cls, value: str) -> str:
        if (
            value != value.strip()
            or value in {".", ".."}
            or "/" in value
            or "\\" in value
            or any(ord(character) < 32 or ord(character) == 127 for character in value)
            or len(value.encode("utf-8")) > 255
        ):
            raise ValueError("filename must be one bounded display name")
        return value

    @field_validator("content_base64")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        try:
            encoded = value.encode("ascii")
            decoded = base64.b64decode(encoded, validate=True)
        except (UnicodeEncodeError, binascii.Error) as exc:
            raise ValueError("attachment content must be canonical base64") from exc
        if len(decoded) > MAX_ATTACHMENT_BYTES:
            raise ValueError("attachment exceeds the byte limit")
        if base64.b64encode(decoded) != encoded:
            raise ValueError("attachment content must be canonical base64")
        return value

    @model_validator(mode="after")
    def _verify_hash(self) -> ResearchAttachment:
        content = base64.b64decode(self.content_base64, validate=True)
        if not hashlib.sha256(content).hexdigest() == self.content_sha256:
            raise ValueError("attachment content hash does not match")
        return self


class ResearchRunRequest(_StrictModel):
    """The complete public request envelope for one durable research run."""

    protocol_version: Literal["lattice.research/v1"]
    idempotency_key: str = Field(min_length=8, max_length=128)
    workspace_id: str = Field(min_length=1, max_length=128)
    mode: Literal[
        "quick_search", "document_read", "deep_research", "local_attachment"
    ]
    question: str = Field(min_length=1, max_length=8_000)
    freshness: Literal["any", "current", "day", "week", "month", "year"]
    allow_web_search: StrictBool
    allow_external_model: StrictBool
    allow_attachment_content_to_external_model: StrictBool
    domain_filters: tuple[str, ...] = Field(default=(), max_length=10)
    known_url: str | None = Field(default=None, max_length=2_048)
    attachment: ResearchAttachment | None = None
    budgets: ResearchBudgets = Field(default_factory=ResearchBudgets)

    @field_validator("idempotency_key")
    @classmethod
    def _validate_idempotency_key(cls, value: str) -> str:
        if _IDEMPOTENCY_KEY.fullmatch(value) is None:
            raise ValueError("idempotency_key has an invalid shape")
        return value

    @field_validator("workspace_id")
    @classmethod
    def _validate_workspace_id(cls, value: str) -> str:
        if _IDENTIFIER.fullmatch(value) is None:
            raise ValueError("workspace_id has an invalid shape")
        return value

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        if (
            value != value.strip()
            or len(value.encode("utf-8")) > 16_000
            or any(ord(character) == 0 for character in value)
        ):
            raise ValueError("question must be bounded text without NUL bytes")
        return value

    @field_validator("domain_filters")
    @classmethod
    def _validate_domain_filters(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for value in values:
            candidate = value.lower()
            if (
                candidate != value
                or len(candidate.encode("ascii", errors="ignore")) != len(candidate)
                or len(candidate) > 253
                or candidate.startswith(".")
                or candidate.endswith(".")
                or ".." in candidate
                or any(
                    not label
                    or len(label) > 63
                    or not label[0].isalnum()
                    or not label[-1].isalnum()
                    or any(not (character.isalnum() or character == "-") for character in label)
                    for label in candidate.split(".")
                )
            ):
                raise ValueError("domain_filters must contain canonical DNS names")
            normalized.append(candidate)
        if len(set(normalized)) != len(normalized):
            raise ValueError("domain_filters must be unique")
        return tuple(normalized)

    @field_validator("known_url")
    @classmethod
    def _validate_known_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError as exc:
            raise ValueError("known_url must be an unambiguous HTTPS URL") from exc
        if (
            parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or port not in {None, 443}
            or parsed.fragment
            or "\\" in value
            or value != value.strip()
            or any(character.isspace() or ord(character) < 32 for character in value)
        ):
            raise ValueError("known_url must be an unambiguous HTTPS URL")
        return value

    @model_validator(mode="after")
    def _validate_mode_inputs(self) -> ResearchRunRequest:
        if self.allow_attachment_content_to_external_model and not self.allow_external_model:
            raise ValueError(
                "attachment model transmission requires external-model permission"
            )
        if self.mode == "document_read" and self.known_url is None:
            raise ValueError("document_read requires known_url")
        if self.mode != "document_read" and self.known_url is not None:
            raise ValueError("known_url is only valid for document_read")
        if self.mode == "local_attachment" and self.attachment is None:
            raise ValueError("local_attachment requires attachment")
        if self.mode != "local_attachment" and self.attachment is not None:
            raise ValueError("attachment is only valid for local_attachment")
        if self.mode == "local_attachment" and self.allow_web_search:
            raise ValueError("local_attachment structurally denies web access")
        if self.mode != "local_attachment" and not self.allow_web_search:
            raise ValueError("web research modes require explicit web permission")
        if (
            self.mode != "local_attachment"
            and self.allow_attachment_content_to_external_model
        ):
            raise ValueError(
                "attachment model transmission is only valid for local_attachment"
            )
        return self

    def canonical_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def request_sha256(self) -> str:
        canonical = json.dumps(
            self.canonical_payload(),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


class _PublicModel(BaseModel):
    """A strict allowlisted backend-to-HTTP projection."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _bounded_identifier(value: str, label: str) -> str:
    if _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{label} has an invalid shape")
    return value


def _bounded_digest(value: str, label: str) -> str:
    if _SHA256.fullmatch(value) is None:
        raise ValueError(f"{label} has an invalid shape")
    return value


def _bounded_string_list(
    values: list[str],
    *,
    label: str,
    maximum: int,
    identifiers: bool = True,
) -> list[str]:
    if len(values) > maximum or len(values) != len(set(values)):
        raise ValueError(f"{label} is invalid")
    for value in values:
        if identifiers:
            _bounded_identifier(value, label)
        elif not value or len(value.encode("utf-8")) > 512:
            raise ValueError(f"{label} is invalid")
    return values


def _bounded_counter_map(
    values: dict[str, int], *, allowed: frozenset[str], label: str
) -> dict[str, int]:
    if len(values) > len(allowed) or not set(values).issubset(allowed):
        raise ValueError(f"{label} contains an unsupported counter")
    if any(isinstance(value, bool) or value < 0 for value in values.values()):
        raise ValueError(f"{label} contains an invalid counter")
    return values


class _PublicFeatureSet(_PublicModel):
    quick_search: StrictBool | None = None
    attested_https_read: StrictBool | None = None
    html_text_extraction: StrictBool | None = None
    pdf_parsing: StrictBool | None = None
    ocr: StrictBool | None = None
    local_attachment_parsing: StrictBool | None = None
    external_model: StrictBool | None = None
    durable_runs: StrictBool | None = None
    durable_replay: StrictBool | None = None
    cancellation: StrictBool | None = None
    resume: StrictBool | None = None


class _PublicWorkerCapabilities(_PublicModel):
    search_configured: StrictBool
    search_operational: StrictBool
    remote_document_fetch: StrictBool
    local_document_parse: StrictBool
    pdf_parse: StrictBool
    ocr: StrictBool
    external_model_configured: StrictBool
    planner: StrictBool
    verifier: StrictBool
    synthesizer: StrictBool
    cancellation: Literal[
        "cooperative_with_deadline", "host_enforced", "unsupported"
    ]
    provider_ids: list[str] = Field(max_length=16)

    @field_validator("provider_ids")
    @classmethod
    def _validate_provider_ids(cls, values: list[str]) -> list[str]:
        return _bounded_string_list(
            values, label="provider_ids", maximum=16
        )

    @model_validator(mode="after")
    def _validate_operational_state(self) -> _PublicWorkerCapabilities:
        if self.search_operational and not self.search_configured:
            raise ValueError("operational search must be configured")
        return self


class _PublicPromptSuite(_PublicModel):
    suite_id: str
    version: str = Field(min_length=1, max_length=64)
    content_sha256: str
    role_sha256: dict[str, str]

    @field_validator("suite_id")
    @classmethod
    def _validate_suite_id(cls, value: str) -> str:
        return _bounded_identifier(value, "prompt suite id")

    @field_validator("content_sha256")
    @classmethod
    def _validate_content_hash(cls, value: str) -> str:
        return _bounded_digest(value, "prompt suite hash")

    @field_validator("role_sha256")
    @classmethod
    def _validate_role_hashes(cls, values: dict[str, str]) -> dict[str, str]:
        expected = {"lead", *_WORKER_ROLES}
        if set(values) != expected:
            raise ValueError("prompt suite role hashes are incomplete")
        for value in values.values():
            _bounded_digest(value, "role prompt hash")
        return values


class _CapabilitiesResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"]
    configured: StrictBool
    operational: StrictBool
    features: _PublicFeatureSet
    limitations: list[str] = Field(max_length=32)
    worker: _PublicWorkerCapabilities | None = None
    prompt_suite: _PublicPromptSuite | None = None
    modes: dict[str, bool] | None = None
    budget_ceilings: dict[str, int] | None = None
    durable_replay: StrictBool | None = None
    resume: Literal["interrupted_only", "unsupported"] | None = None

    @field_validator("limitations")
    @classmethod
    def _validate_limitations(cls, values: list[str]) -> list[str]:
        return _bounded_string_list(
            values,
            label="capability limitations",
            maximum=32,
            identifiers=False,
        )

    @field_validator("modes")
    @classmethod
    def _validate_modes(cls, values: dict[str, bool] | None) -> dict[str, bool] | None:
        if values is not None and set(values) != {
            "quick_search",
            "document_read",
            "deep_research",
            "local_attachment",
        }:
            raise ValueError("capability modes are incomplete")
        return values

    @field_validator("budget_ceilings")
    @classmethod
    def _validate_budget_ceilings(
        cls, values: dict[str, int] | None
    ) -> dict[str, int] | None:
        if values is None:
            return None
        return _bounded_counter_map(
            values, allowed=_BUDGET_CEILING_KEYS, label="budget ceilings"
        )

    @model_validator(mode="after")
    def _validate_operational_state(self) -> _CapabilitiesResponse:
        if self.operational and not self.configured:
            raise ValueError("operational research must be configured")
        return self


class _StartResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"]
    run_id: str
    status: str
    request_sha256: str
    epoch: int | None = Field(default=None, ge=0)
    repeated: StrictBool | None = None

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _bounded_identifier(value, "run_id")

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        if value not in _RUN_STATUSES:
            raise ValueError("run status is invalid")
        return value

    @field_validator("request_sha256")
    @classmethod
    def _validate_request_hash(cls, value: str) -> str:
        return _bounded_digest(value, "request hash")


class _ProjectionResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"]
    run_id: str
    status: str
    mode: Literal[
        "quick_search", "document_read", "deep_research", "local_attachment"
    ] | None = None
    epoch: int | None = Field(default=None, ge=0)
    question_sha256: str | None = None
    prompt_suite: _PublicPromptSuite | None = None
    capabilities: _PublicWorkerCapabilities | None = None
    budget: dict[str, int] | None = None
    used: dict[str, int] | None = None
    reserved: dict[str, int] | None = None
    latest_sequence: int | None = Field(default=None, ge=0)
    latest_event_id: str | None = None
    worker_roles: list[str] | None = Field(default=None, max_length=5)
    source_count: int | None = Field(default=None, ge=0)
    document_count: int | None = Field(default=None, ge=0)
    evidence_count: int | None = Field(default=None, ge=0)
    supported_claim_count: int | None = Field(default=None, ge=0)
    conflict_count: int | None = Field(default=None, ge=0)
    gap_count: int | None = Field(default=None, ge=0)
    report_sha256: str | None = None
    reason_code: str | None = None
    metrics: dict[str, int] | None = None

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _bounded_identifier(value, "run_id")

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        if value not in _RUN_STATUSES:
            raise ValueError("run status is invalid")
        return value

    @field_validator("question_sha256", "report_sha256")
    @classmethod
    def _validate_optional_hash(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_digest(value, "projection hash")
        return value

    @field_validator("latest_event_id", "reason_code")
    @classmethod
    def _validate_optional_identifier(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_identifier(value, "projection identifier")
        return value

    @field_validator("worker_roles")
    @classmethod
    def _validate_worker_roles(cls, values: list[str] | None) -> list[str] | None:
        if values is not None and (
            len(values) != len(set(values)) or not set(values).issubset(_WORKER_ROLES)
        ):
            raise ValueError("projection worker roles are invalid")
        return values

    @field_validator("budget")
    @classmethod
    def _validate_budget(cls, values: dict[str, int] | None) -> dict[str, int] | None:
        if values is None:
            return None
        return _bounded_counter_map(
            values, allowed=_BUDGET_CEILING_KEYS, label="projection budget"
        )

    @field_validator("used", "reserved")
    @classmethod
    def _validate_usage(cls, values: dict[str, int] | None) -> dict[str, int] | None:
        if values is None:
            return None
        return _bounded_counter_map(
            values, allowed=_BUDGET_VECTOR_KEYS, label="projection usage"
        )

    @field_validator("metrics")
    @classmethod
    def _validate_metrics(cls, values: dict[str, int] | None) -> dict[str, int] | None:
        if values is None:
            return None
        return _bounded_counter_map(
            values, allowed=_METRIC_KEYS, label="projection metrics"
        )

    @model_validator(mode="after")
    def _validate_report_state(self) -> _ProjectionResponse:
        if self.report_sha256 is not None and self.status not in _REPORT_STATUSES:
            raise ValueError("only a report-bearing terminal run may publish a report hash")
        return self


class _PublicEvent(_PublicModel):
    protocol_id: Literal["lattice.research/v1"] | None = None
    event_id: str | None = None
    sequence: int = Field(ge=1)
    run_id: str | None = None
    epoch: int | None = Field(default=None, ge=0)
    type: str
    created_at: str | None = Field(default=None, min_length=1, max_length=64)
    data: dict[str, Any]

    @field_validator("event_id", "run_id")
    @classmethod
    def _validate_optional_id(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_identifier(value, "event identifier")
        return value

    @field_validator("type")
    @classmethod
    def _validate_type(cls, value: str) -> str:
        if value not in _PUBLIC_EVENT_TYPES:
            raise ValueError("public event type is unsupported")
        return value

    @field_validator("data")
    @classmethod
    def _validate_data(cls, values: dict[str, Any]) -> dict[str, Any]:
        if len(values) > 20 or not set(values).issubset(_PUBLIC_EVENT_DATA_KEYS):
            raise ValueError("public event data has an invalid schema")
        for key, value in values.items():
            if key in {"reservation", "usage"}:
                if not isinstance(value, dict):
                    raise ValueError("public event budget is invalid")
                _bounded_counter_map(
                    value,
                    allowed=_BUDGET_VECTOR_KEYS,
                    label="public event budget",
                )
                continue
            if key == "message_kinds":
                if not isinstance(value, list):
                    raise ValueError("public event message kinds are invalid")
                _bounded_string_list(
                    value,
                    label="public event message kinds",
                    maximum=32,
                )
                continue
            if value is None or isinstance(value, (bool, str)):
                if isinstance(value, str) and len(value.encode("utf-8")) > 2_048:
                    raise ValueError("public event data contains oversized text")
                continue
            if (
                isinstance(value, int)
                and not isinstance(value, bool)
                and 0 <= value <= (2**63 - 1)
            ):
                continue
            raise ValueError("public event data contains an invalid value")
        for key in (
            "document_sha256",
            "prompt_suite_sha256",
            "question_sha256",
            "report_sha256",
        ):
            value = values.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise ValueError("public event digest is invalid")
                _bounded_digest(value, "public event digest")
        status = values.get("status")
        if status is not None and status not in _RUN_STATUSES:
            raise ValueError("public event status is invalid")
        role = values.get("worker_role")
        if role is not None and role not in _WORKER_ROLES:
            raise ValueError("public event worker role is invalid")
        core_role = values.get("role")
        if core_role is not None and core_role not in _WORKER_ROLES:
            raise ValueError("public event worker role is invalid")
        mode = values.get("mode")
        if mode is not None and mode not in {
            "quick_search",
            "document_read",
            "deep_research",
            "local_attachment",
        }:
            raise ValueError("public event mode is invalid")
        return values


class _EventsResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"] | None = None
    run_id: str
    after: int = Field(ge=0)
    next_cursor: int = Field(ge=0)
    events: list[_PublicEvent] = Field(max_length=MAX_PUBLIC_EVENTS)
    has_more: StrictBool | None = None

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _bounded_identifier(value, "run_id")

    @model_validator(mode="after")
    def _validate_cursor(self) -> _EventsResponse:
        sequences = [event.sequence for event in self.events]
        if sequences != sorted(set(sequences)) or any(
            sequence <= self.after for sequence in sequences
        ):
            raise ValueError("public event sequences are invalid")
        expected_cursor = sequences[-1] if sequences else self.after
        if self.next_cursor != expected_cursor:
            raise ValueError("public event cursor is invalid")
        if any(
            event.run_id is not None and event.run_id != self.run_id
            for event in self.events
        ):
            raise ValueError("public event run binding is invalid")
        event_ids = [event.event_id for event in self.events if event.event_id is not None]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("public event IDs are not unique")
        return self


class _ControlResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"] | None = None
    run_id: str
    status: str
    epoch: int | None = Field(default=None, ge=0)
    resume_epoch: int | None = Field(default=None, ge=1)
    reason_code: str | None = None

    @field_validator("run_id", "reason_code")
    @classmethod
    def _validate_optional_identifier(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_identifier(value, "control identifier")
        return value

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        if value not in _RUN_STATUSES:
            raise ValueError("control status is invalid")
        return value


class _Citation(_PublicModel):
    citation_id: str
    document_sha256: str
    page: int | None = Field(default=None, ge=1)
    excerpt_sha256: str
    evidence_id: str | None = None
    document_id: str | None = None
    evidence_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )
    document_ids: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )
    extraction_sha256: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    page_text_sha256: str | None = None
    chunk_id: str | None = None
    chunk_sha256: str | None = None
    start_offset: int | None = Field(default=None, ge=0)
    end_offset: int | None = Field(default=None, ge=1)

    @field_validator("citation_id", "evidence_id", "document_id", "chunk_id")
    @classmethod
    def _validate_optional_identifier(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_identifier(value, "citation identifier")
        return value

    @field_validator("evidence_ids", "document_ids")
    @classmethod
    def _validate_acquisition_ids(cls, values: list[str] | None) -> list[str] | None:
        if values is not None:
            _bounded_string_list(
                values,
                label="citation acquisition bindings",
                maximum=64,
            )
        return values

    @field_validator(
        "document_sha256",
        "excerpt_sha256",
        "extraction_sha256",
        "page_text_sha256",
        "chunk_sha256",
    )
    @classmethod
    def _validate_optional_digest(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_digest(value, "citation digest")
        return value

    @model_validator(mode="after")
    def _validate_locator(self) -> _Citation:
        if self.page is None and self.page_number is None:
            raise ValueError("citation page is missing")
        if (
            self.page is not None
            and self.page_number is not None
            and self.page != self.page_number
        ):
            raise ValueError("citation page aliases disagree")
        if (self.evidence_id is None) != (self.document_id is None):
            raise ValueError("singular citation acquisition binding is incomplete")
        if (self.evidence_ids is None) != (self.document_ids is None):
            raise ValueError("plural citation acquisition binding is incomplete")
        if (
            self.evidence_id is not None
            and self.evidence_ids is not None
            and self.evidence_id not in self.evidence_ids
        ):
            raise ValueError("citation evidence bindings disagree")
        if (
            self.document_id is not None
            and self.document_ids is not None
            and self.document_id not in self.document_ids
        ):
            raise ValueError("citation document bindings disagree")
        has_acquisition_binding = (
            self.evidence_id is not None or self.evidence_ids is not None
        )
        locator = (
            self.extraction_sha256,
            self.page_text_sha256,
            self.chunk_id,
            self.chunk_sha256,
            self.start_offset,
            self.end_offset,
        )
        if (has_acquisition_binding or any(value is not None for value in locator)) and (
            not has_acquisition_binding or not all(value is not None for value in locator)
        ):
            raise ValueError("citation locator is incomplete")
        if (
            self.start_offset is not None
            and self.end_offset is not None
            and self.end_offset <= self.start_offset
        ):
            raise ValueError("citation offsets are invalid")
        return self


class _CitationsResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"] | None = None
    run_id: str
    citations: list[_Citation] = Field(max_length=MAX_PUBLIC_CITATIONS)

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _bounded_identifier(value, "run_id")

    @model_validator(mode="after")
    def _validate_unique_citations(self) -> _CitationsResponse:
        identifiers = [citation.citation_id for citation in self.citations]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("citation IDs are not unique")
        return self


class _DocumentMetadata(_PublicModel):
    document_sha256: str
    trust: Literal["untrusted"]
    page_count: int = Field(ge=0, le=1_000)
    document_id: str | None = None
    source_id: str | None = None
    attachment_id: str | None = None
    canonical_url: str | None = Field(default=None, max_length=2_048)
    extraction_sha256: str | None = None
    media_type: str | None = Field(default=None, min_length=1, max_length=128)
    parser_id: str | None = None
    parser_version: str | None = Field(default=None, min_length=1, max_length=64)
    parser_policy_version: str | None = Field(default=None, min_length=1, max_length=128)
    retrieved_at: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("document_id", "source_id", "attachment_id", "parser_id")
    @classmethod
    def _validate_optional_identifier(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_identifier(value, "document identifier")
        return value

    @field_validator("document_sha256", "extraction_sha256")
    @classmethod
    def _validate_optional_digest(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_digest(value, "document digest")
        return value

    @field_validator("canonical_url")
    @classmethod
    def _validate_canonical_url(cls, value: str | None) -> str | None:
        return ResearchRunRequest._validate_known_url(value)

    @model_validator(mode="after")
    def _validate_source_binding(self) -> _DocumentMetadata:
        rich_metadata = (
            self.document_id,
            self.extraction_sha256,
            self.media_type,
            self.parser_id,
            self.parser_version,
            self.parser_policy_version,
        )
        has_rich_metadata = any(value is not None for value in rich_metadata) or any(
            value is not None for value in (self.source_id, self.attachment_id)
        )
        if has_rich_metadata and not all(value is not None for value in rich_metadata):
            raise ValueError("document parser metadata is incomplete")
        if has_rich_metadata:
            if self.attachment_id is not None:
                if self.source_id is not None or self.canonical_url is not None:
                    raise ValueError("document attachment binding is invalid")
            elif self.canonical_url is None:
                raise ValueError("remote document canonical URL is required")
        return self


class _DocumentsResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"] | None = None
    run_id: str
    documents: list[_DocumentMetadata] = Field(max_length=MAX_PUBLIC_DOCUMENTS)

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _bounded_identifier(value, "run_id")

    @model_validator(mode="after")
    def _validate_unique_documents(self) -> _DocumentsResponse:
        identifiers = [
            document.document_id
            for document in self.documents
            if document.document_id is not None
        ]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("document IDs are not unique")
        return self


class _ReportResponse(_PublicModel):
    protocol_version: Literal["lattice.research/v1"] | None = None
    run_id: str | None = None
    status: str | None = None
    epoch: int | None = Field(default=None, ge=0)
    prompt_suite: _PublicPromptSuite | None = None
    markdown: str
    report_sha256: str | None = None
    markdown_sha256: str | None = None
    claim_ids: list[str] | None = Field(default=None, max_length=512)
    citation_ids: list[str] | None = Field(default=None, max_length=512)
    source_ids: list[str] | None = Field(default=None, max_length=512)
    conflict_ids: list[str] | None = Field(default=None, max_length=512)
    gap_ids: list[str] | None = Field(default=None, max_length=512)
    limitation_codes: list[str] | None = Field(default=None, max_length=512)

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_identifier(value, "report run_id")
        return value

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str | None) -> str | None:
        if value is not None and value not in _REPORT_STATUSES:
            raise ValueError("report status is not terminal")
        return value

    @field_validator("markdown")
    @classmethod
    def _validate_markdown(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_PUBLIC_REPORT_BYTES:
            raise ValueError("report markdown exceeds its byte limit")
        return value

    @field_validator("report_sha256", "markdown_sha256")
    @classmethod
    def _validate_optional_hash(cls, value: str | None) -> str | None:
        if value is not None:
            _bounded_digest(value, "report hash")
        return value

    @field_validator(
        "claim_ids",
        "citation_ids",
        "source_ids",
        "conflict_ids",
        "gap_ids",
        "limitation_codes",
    )
    @classmethod
    def _validate_identifier_list(cls, values: list[str] | None) -> list[str] | None:
        if values is not None:
            _bounded_string_list(values, label="report identifiers", maximum=512)
        return values

    @model_validator(mode="after")
    def _validate_report_hash(self) -> _ReportResponse:
        hashes = {
            value
            for value in (self.report_sha256, self.markdown_sha256)
            if value is not None
        }
        calculated = hashlib.sha256(self.markdown.encode("utf-8")).hexdigest()
        if len(hashes) != 1 or calculated not in hashes:
            raise ValueError("report hash does not bind its markdown")
        return self

    @property
    def public_hash(self) -> str:
        return self.report_sha256 or self.markdown_sha256 or ""


class _PublicErrorDiagnostics(_PublicModel):
    protocol_version: Literal["lattice.research/v1"] | None = None
    configured: StrictBool | None = None
    operational: StrictBool | None = None
    retry_after_seconds: int | None = Field(default=None, ge=1, le=300)


@dataclass(frozen=True, slots=True)
class DeepResearchAPIError(RuntimeError):
    """Typed backend failure; transport policy owns every public error field."""

    code: str
    message: str
    status_code: int
    retryable: bool = False
    run_id: str | None = None
    diagnostics: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        RuntimeError.__init__(self, self.message)


class DeepResearchBackend(Protocol):
    """Durable orchestration seam consumed by the HTTP transport."""

    def capabilities(self) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def start(
        self,
        request: Mapping[str, Any],
        *,
        principal_id: str,
        request_sha256: str,
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def projection(
        self, run_id: str, *, principal_id: str
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def public_events(
        self, run_id: str, *, principal_id: str, after: int, limit: int
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def cancel(
        self, run_id: str, *, principal_id: str
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def resume(
        self, run_id: str, *, principal_id: str
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def report(
        self, run_id: str, *, principal_id: str
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def citations(
        self, run_id: str, *, principal_id: str
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...

    def documents(
        self, run_id: str, *, principal_id: str
    ) -> Mapping[str, Any] | Awaitable[Mapping[str, Any]]: ...


PrincipalResolver = Callable[[Request], str]
T = TypeVar("T")


async def _resolve(value: T | Awaitable[T]) -> T:
    if inspect.isawaitable(value):
        return await value
    return value


def _default_principal(request: Request) -> str:
    host = request.client.host if request.client is not None else "unknown-peer"
    if not isinstance(host, str) or not host or len(host.encode("utf-8")) > 200:
        host = "unknown-peer"
    return f"peer:{host}"


def _safe_run_id(run_id: str) -> str:
    if _IDENTIFIER.fullmatch(run_id) is None:
        raise DeepResearchAPIError(
            code="run_not_found",
            message="research run was not found",
            status_code=404,
            run_id=None,
        )
    return run_id


def _validate_public_value(value: Any) -> Any:
    """Fail closed if a backend attempts to publish private or unbounded data."""

    nodes = 0

    def visit(item: Any, depth: int) -> Any:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_PUBLIC_NODES or depth > MAX_PUBLIC_DEPTH:
            raise ValueError("public response exceeds structural limits")
        if item is None or isinstance(item, bool):
            return item
        if isinstance(item, int):
            if not -(2**63) <= item <= (2**63 - 1):
                raise ValueError("public response contains an out-of-range integer")
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("public response contains a non-finite number")
            return item
        if isinstance(item, str):
            if len(item.encode("utf-8")) > MAX_PUBLIC_RESPONSE_BYTES:
                raise ValueError("public response contains oversized text")
            if public_text_contains_local_path(item):
                raise ValueError("public response contains a local path")
            return item
        if isinstance(item, Mapping):
            result: dict[str, Any] = {}
            for key, child in item.items():
                if not isinstance(key, str) or len(key.encode("utf-8")) > 128:
                    raise ValueError("public response contains an invalid key")
                if key.lower() in _FORBIDDEN_PUBLIC_KEYS:
                    raise ValueError("public response contains private data")
                result[key] = visit(child, depth + 1)
            return result
        if isinstance(item, Sequence) and not isinstance(
            item, (bytes, bytearray, memoryview)
        ):
            return [visit(child, depth + 1) for child in item]
        raise ValueError("public response contains a non-JSON value")

    public = visit(value, 0)
    encoded = json.dumps(
        public,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    if len(encoded) > MAX_PUBLIC_RESPONSE_BYTES:
        raise ValueError("public response exceeds the byte limit")
    return public


PublicModelT = TypeVar("PublicModelT", bound=_PublicModel)


def _validated_model_payload(
    model: type[PublicModelT], value: Any
) -> tuple[PublicModelT, dict[str, Any]]:
    public = _validate_public_value(value)
    if not isinstance(public, Mapping):
        raise ValueError("public endpoint response must be an object")
    try:
        parsed = model.model_validate(public)
    except ValidationError as exc:
        raise ValueError("public endpoint response has an invalid schema") from exc
    payload = parsed.model_dump(
        mode="json",
        exclude_none=True,
        exclude_unset=True,
    )
    bounded = _validate_public_value(payload)
    if not isinstance(bounded, dict):
        raise ValueError("public endpoint response must be an object")
    return parsed, bounded


def _validate_capabilities(value: Any) -> dict[str, Any]:
    _, payload = _validated_model_payload(_CapabilitiesResponse, value)
    return payload


def _validate_start(value: Any, *, request_sha256: str) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_StartResponse, value)
    if parsed.request_sha256 != request_sha256:
        raise ValueError("start response is not bound to its request")
    return payload


def _validate_projection(value: Any, *, run_id: str) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_ProjectionResponse, value)
    if parsed.run_id != run_id:
        raise ValueError("projection is not bound to its run")
    return payload


def _validate_events(
    value: Any,
    *,
    run_id: str,
    after: int,
    limit: int,
) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_EventsResponse, value)
    if (
        parsed.run_id != run_id
        or parsed.after != after
        or len(parsed.events) > limit
    ):
        raise ValueError("event page is not bound to its request")
    return payload


def _validate_control(
    value: Any,
    *,
    run_id: str,
    operation: Literal["cancel", "resume"],
) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_ControlResponse, value)
    if parsed.run_id != run_id:
        raise ValueError("control response is not bound to its run")
    if operation == "cancel" and parsed.status not in {
        "canceling",
        "canceled",
        "completed",
        "partial",
        "failed",
        "unavailable",
    }:
        raise ValueError("cancel response has an invalid state")
    if operation == "resume" and parsed.status == "interrupted":
        raise ValueError("resume response has an invalid state")
    if operation == "resume" and parsed.epoch is None and parsed.resume_epoch is None:
        raise ValueError("resume response is missing its epoch")
    return payload


def _validate_citations(value: Any, *, run_id: str) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_CitationsResponse, value)
    if parsed.run_id != run_id:
        raise ValueError("citations are not bound to their run")
    return payload


def _validate_documents(value: Any, *, run_id: str) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_DocumentsResponse, value)
    if parsed.run_id != run_id:
        raise ValueError("documents are not bound to their run")
    return payload


def _validate_report(
    value: Any,
    *,
    run_id: str,
    projection: _ProjectionResponse,
) -> dict[str, Any]:
    parsed, payload = _validated_model_payload(_ReportResponse, value)
    if parsed.run_id is not None and parsed.run_id != run_id:
        raise ValueError("report is not bound to its run")
    if parsed.status is not None and parsed.status != projection.status:
        raise ValueError("report status is not bound to its terminal projection")
    if (
        parsed.epoch is not None
        and projection.epoch is not None
        and parsed.epoch != projection.epoch
    ):
        raise ValueError("report epoch is not bound to its terminal projection")
    if (
        parsed.prompt_suite is not None
        and projection.prompt_suite is not None
        and parsed.prompt_suite != projection.prompt_suite
    ):
        raise ValueError("report prompt suite is not bound to its projection")
    if (
        projection.report_sha256 is not None
        and projection.report_sha256 != parsed.public_hash
    ):
        raise ValueError("report hash is not bound to its terminal projection")
    return payload


def _error_response(error: DeepResearchAPIError) -> JSONResponse:
    code = (
        error.code
        if isinstance(error.code, str) and error.code in _PUBLIC_ERROR_POLICIES
        else "research_operation_failed"
    )
    message, status_code, may_retry = _PUBLIC_ERROR_POLICIES[code]
    retryable = may_retry and error.retryable is True
    diagnostics = None
    if error.diagnostics is not None:
        try:
            _, diagnostics = _validated_model_payload(
                _PublicErrorDiagnostics, error.diagnostics
            )
        except (TypeError, ValueError):
            diagnostics = None
    body: dict[str, Any] = {
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
        }
    }
    if diagnostics is not None:
        body["error"]["diagnostics"] = diagnostics
    headers = no_store_headers()
    if status_code in {429, 503} and retryable:
        headers = {"Retry-After": "1", **headers}
    return JSONResponse(body, status_code=status_code, headers=headers)


def _validation_error_response(exc: RequestValidationError) -> JSONResponse:
    details: list[dict[str, Any]] = []
    for error in exc.errors()[:64]:
        location = error.get("loc", ())
        if not isinstance(location, (list, tuple)):
            location = ()
        safe_location = [
            item
            for item in location[:16]
            if isinstance(item, int)
            or (
                isinstance(item, str)
                and 0 < len(item.encode("utf-8")) <= 128
            )
        ]
        error_type = error.get("type")
        if not isinstance(error_type, str) or not error_type.isascii():
            error_type = "value_error"
        details.append(
            {
                "type": error_type[:128],
                "loc": safe_location,
                "msg": "request validation failed",
            }
        )
    return JSONResponse(
        {"detail": details or [{"type": "value_error", "loc": []}]},
        status_code=422,
        headers=no_store_headers(),
    )


async def _buffer_bounded_body(request: Request, limit: int) -> bool:
    declared = request.headers.get("content-length")
    if declared is not None and (
        not declared.isascii()
        or not declared.isdecimal()
        or len(declared) > 12
        or int(declared) > limit
    ):
        return False
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            return False
    request._body = bytes(body)
    return True


class _BoundedDeepResearchRoute(APIRoute):
    """Keep request limits and redacted validation local to this router."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        original = super().get_route_handler()

        async def bounded_handler(request: Request) -> Response:
            if (
                request.method == "POST"
                and request.url.path == "/research/v1/runs"
                and not await _buffer_bounded_body(
                    request, MAX_RESEARCH_REQUEST_BYTES
                )
            ):
                return JSONResponse(
                    {
                        "error": {
                            "code": "request_too_large",
                            "message": "request body exceeds the byte limit",
                        }
                    },
                    status_code=413,
                    headers=no_store_headers(),
                )
            try:
                return await original(request)
            except RequestValidationError as exc:
                return _validation_error_response(exc)

        return bounded_handler


class DeepResearchTransport:
    """State-light router whose durable behavior is supplied by a backend."""

    def __init__(
        self,
        *,
        backend: DeepResearchBackend | None = None,
        principal_resolver: PrincipalResolver | None = None,
    ) -> None:
        self._backend = backend
        self._principal_resolver = principal_resolver or _default_principal
        self.router = APIRouter(
            prefix="/research/v1",
            tags=["deep-research"],
            route_class=_BoundedDeepResearchRoute,
        )
        self._install_routes()

    def set_backend(self, backend: DeepResearchBackend | None) -> None:
        self._backend = backend

    def set_principal_resolver(self, resolver: PrincipalResolver | None) -> None:
        self._principal_resolver = resolver or _default_principal

    async def startup(self) -> None:
        """Recover an injected durable backend without requiring one to exist."""

        backend = self._backend
        operation = getattr(backend, "startup", None) if backend is not None else None
        if callable(operation):
            await _resolve(operation())

    async def shutdown(self, *, deadline_seconds: float) -> None:
        """Require an injected backend to stop all run-owned work by a deadline."""

        if (
            isinstance(deadline_seconds, bool)
            or not isinstance(deadline_seconds, (int, float))
            or deadline_seconds <= 0
        ):
            raise ValueError("research shutdown deadline must be positive")
        backend = self._backend
        operation = getattr(backend, "shutdown", None) if backend is not None else None
        if callable(operation):
            await _resolve(operation(deadline_seconds=float(deadline_seconds)))

    def _principal(self, request: Request) -> str:
        principal = self._principal_resolver(request)
        if not isinstance(principal, str) or _IDENTIFIER.fullmatch(principal) is None:
            raise DeepResearchAPIError(
                code="unauthorized",
                message="request could not be attributed to a trusted principal",
                status_code=401,
            )
        return principal

    def _require_backend(self) -> DeepResearchBackend:
        if self._backend is None:
            raise DeepResearchAPIError(
                code="research_unavailable",
                message="reliable research is not configured",
                status_code=503,
                retryable=False,
                diagnostics={
                    "protocol_version": PROTOCOL_VERSION,
                    "configured": False,
                    "operational": False,
                },
            )
        return self._backend

    @staticmethod
    async def _public_call(
        call: Callable[[], Any],
        validator: Callable[[Any], dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            result = await _resolve(call())
            return validator(result)
        except DeepResearchAPIError:
            raise
        except (ValueError, TypeError):
            raise DeepResearchAPIError(
                code="invalid_backend_projection",
                message="research state could not be published safely",
                status_code=500,
            ) from None
        except Exception:
            raise DeepResearchAPIError(
                code="research_operation_failed",
                message="research operation failed safely",
                status_code=500,
            ) from None

    def _install_routes(self) -> None:
        @self.router.get("/capabilities")
        async def capabilities() -> Response:
            try:
                if self._backend is None:
                    body = _validate_capabilities(
                        {
                            "protocol_version": PROTOCOL_VERSION,
                            "configured": False,
                            "operational": False,
                            "features": {
                                "quick_search": False,
                                "attested_https_read": False,
                                "pdf_parsing": False,
                                "ocr": False,
                                "local_attachment_parsing": False,
                                "external_model": False,
                                "durable_runs": False,
                            },
                            "limitations": ["research backend is not configured"],
                        }
                    )
                else:
                    body = await self._public_call(
                        self._backend.capabilities,
                        _validate_capabilities,
                    )
            except (TypeError, ValueError):
                return _error_response(
                    DeepResearchAPIError(
                        code="invalid_backend_projection",
                        message="",
                        status_code=500,
                    )
                )
            except DeepResearchAPIError as exc:
                return _error_response(exc)
            return JSONResponse(body, headers=no_store_headers())

        @self.router.post("/runs", status_code=202)
        async def start_run(payload: ResearchRunRequest, request: Request) -> Response:
            try:
                backend = self._require_backend()
                principal = self._principal(request)
                request_sha256 = payload.request_sha256()
                body = await self._public_call(
                    lambda: backend.start(
                        payload.canonical_payload(),
                        principal_id=principal,
                        request_sha256=request_sha256,
                    ),
                    lambda value: _validate_start(
                        value, request_sha256=request_sha256
                    ),
                )
                run_id = body["run_id"]
            except DeepResearchAPIError as exc:
                return _error_response(exc)
            return JSONResponse(
                body,
                status_code=202,
                headers={
                    "Location": f"/research/v1/runs/{run_id}",
                    **no_store_headers(),
                },
            )

        @self.router.get("/runs/{run_id}")
        async def get_run(run_id: str, request: Request) -> Response:
            return await self._mapping_response(
                request,
                run_id,
                lambda backend, safe_id, principal: backend.projection(
                    safe_id, principal_id=principal
                ),
                lambda value, safe_id: _validate_projection(value, run_id=safe_id),
            )

        @self.router.get("/runs/{run_id}/events")
        async def get_events(
            run_id: str,
            request: Request,
            after: int = Query(default=0, ge=0),
            limit: int = Query(default=100, ge=1, le=MAX_PUBLIC_EVENTS),
        ) -> Response:
            return await self._mapping_response(
                request,
                run_id,
                lambda backend, safe_id, principal: backend.public_events(
                    safe_id,
                    principal_id=principal,
                    after=after,
                    limit=limit,
                ),
                lambda value, safe_id: _validate_events(
                    value,
                    run_id=safe_id,
                    after=after,
                    limit=limit,
                ),
            )

        @self.router.post("/runs/{run_id}/cancel")
        async def cancel_run(run_id: str, request: Request) -> Response:
            return await self._mapping_response(
                request,
                run_id,
                lambda backend, safe_id, principal: backend.cancel(
                    safe_id, principal_id=principal
                ),
                lambda value, safe_id: _validate_control(
                    value, run_id=safe_id, operation="cancel"
                ),
            )

        @self.router.post("/runs/{run_id}/resume")
        async def resume_run(run_id: str, request: Request) -> Response:
            return await self._mapping_response(
                request,
                run_id,
                lambda backend, safe_id, principal: backend.resume(
                    safe_id, principal_id=principal
                ),
                lambda value, safe_id: _validate_control(
                    value, run_id=safe_id, operation="resume"
                ),
                status_code=202,
            )

        @self.router.get("/runs/{run_id}/report")
        async def get_report(run_id: str, request: Request) -> Response:
            try:
                backend = self._require_backend()
                safe_id = _safe_run_id(run_id)
                principal = self._principal(request)
                projection_body = await self._public_call(
                    lambda: backend.projection(safe_id, principal_id=principal),
                    lambda value: _validate_projection(value, run_id=safe_id),
                )
                projection, _ = _validated_model_payload(
                    _ProjectionResponse, projection_body
                )
                if projection.status not in _REPORT_STATUSES:
                    raise DeepResearchAPIError(
                        code="report_unavailable",
                        message="",
                        status_code=409,
                        run_id=safe_id,
                    )
                body = await self._public_call(
                    lambda: backend.report(safe_id, principal_id=principal),
                    lambda value: _validate_report(
                        value,
                        run_id=safe_id,
                        projection=projection,
                    ),
                )
                markdown = body["markdown"]
                report_sha256 = body.get("report_sha256") or body["markdown_sha256"]
            except DeepResearchAPIError as exc:
                return _error_response(exc)
            return Response(
                markdown,
                media_type="text/markdown",
                headers={
                    "ETag": f'"sha256-{report_sha256}"',
                    **no_store_headers(),
                },
            )

        @self.router.get("/runs/{run_id}/citations")
        async def get_citations(run_id: str, request: Request) -> Response:
            return await self._mapping_response(
                request,
                run_id,
                lambda backend, safe_id, principal: backend.citations(
                    safe_id, principal_id=principal
                ),
                lambda value, safe_id: _validate_citations(value, run_id=safe_id),
            )

        @self.router.get("/runs/{run_id}/documents")
        async def get_documents(run_id: str, request: Request) -> Response:
            return await self._mapping_response(
                request,
                run_id,
                lambda backend, safe_id, principal: backend.documents(
                    safe_id, principal_id=principal
                ),
                lambda value, safe_id: _validate_documents(value, run_id=safe_id),
            )

    async def _mapping_response(
        self,
        request: Request,
        run_id: str,
        operation: Callable[[DeepResearchBackend, str, str], Any],
        validator: Callable[[Any, str], dict[str, Any]],
        *,
        status_code: int = 200,
    ) -> Response:
        try:
            backend = self._require_backend()
            safe_id = _safe_run_id(run_id)
            principal = self._principal(request)
            body = await self._public_call(
                lambda: operation(backend, safe_id, principal),
                lambda value: validator(value, safe_id),
            )
        except DeepResearchAPIError as exc:
            return _error_response(exc)
        return JSONResponse(body, status_code=status_code, headers=no_store_headers())


def create_deep_research_router(
    *,
    backend: DeepResearchBackend | None = None,
    principal_resolver: PrincipalResolver | None = None,
) -> APIRouter:
    """Create a standalone router for embedded or focused test applications."""

    return DeepResearchTransport(
        backend=backend,
        principal_resolver=principal_resolver,
    ).router
