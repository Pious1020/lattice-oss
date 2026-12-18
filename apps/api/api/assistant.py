"""Bounded, durable HTTP/SSE transport for the Lattice assistant.

This module intentionally owns transport, admission, and persistence only.  It
does not import the model router, CAD tools, the assistant implementation, or a
research implementation.  Product code supplies those capabilities through
the small protocols below; deterministic fakes can supply them in tests.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import ipaddress
import json
import os
import re
import stat
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, field_validator

ASSISTANT_PROTOCOL_VERSION = 1

MAX_TURN_REQUEST_BYTES = 128 * 1024
MAX_CLARIFICATION_REQUEST_BYTES = 16 * 1024
MAX_RESEARCH_REQUEST_BYTES = 16 * 1024
MAX_MESSAGE_BYTES = 64 * 1024
MAX_ENGINEERING_SETTINGS_BYTES = 16 * 1024
MAX_ATTACHMENTS_PER_TURN = 12
MAX_TURN_ATTACHMENT_BYTES = 32 * 1024 * 1024
MAX_ATTACHMENT_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_ASSISTANT_ARTIFACT_BYTES = 64 * 1024 * 1024
MAX_ATTACHMENT_TEXT_BYTES = 256 * 1024
MAX_ATTACHMENT_RECORDS = 512
MAX_TURNS = 2_048
MAX_EVENTS_PER_TURN = 1_024
MAX_EVENT_DATA_BYTES = 64 * 1024
MAX_INDEX_BYTES = 32 * 1024 * 1024
MAX_RESEARCH_RESULTS = 10
MAX_RESEARCH_RESPONSE_BYTES = 512 * 1024
MAX_RESEARCH_CONTENT_BYTES = 256 * 1024
MAX_COORDINATOR_CONTROL_SECONDS = 10.0

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{7,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_MEDIA_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
_LOCAL_PATH_RE = re.compile(
    r"(?:^|[\s\"'])(?:file://|~/|[A-Za-z]:[\\/])"
)
_ABSOLUTE_POSIX_PATH_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9._~%+/\-])/(?!/)(?=[^\s/\\])"
)
_HTTPS_URL_TOKEN_RE = re.compile(r"https://[^\s<>\"']+", re.IGNORECASE)
_HTML_DOCUMENT_RE = re.compile(
    r"(?:<!doctype\s+html|<html\b|<head\b|<body\b|<script\b|<iframe\b)",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(
    r"<(?:!doctype\b[^>]*|!--.*?--|/?[a-z][a-z0-9:-]*(?:\s[^<>]*|/?)>)",
    re.IGNORECASE | re.DOTALL,
)
_FORBIDDEN_PUBLIC_KEYS = frozenset(
    {
        "file_path",
        "filesystem_path",
        "local_path",
        "raw_html",
        "secret",
        "token",
    }
)


class AssistantEventType(StrEnum):
    """The complete protocol-v1 event vocabulary."""

    ACCEPTED = "accepted"
    CLARIFICATION_REQUIRED = "clarification_required"
    CLARIFICATION_SUBMITTED = "clarification_submitted"
    PLANNING = "planning"
    TOOL_STARTED = "tool_started"
    TOOL_PROGRESS = "tool_progress"
    TOOL_FINISHED = "tool_finished"
    SEARCH_STARTED = "search_started"
    SEARCH_PROGRESS = "search_progress"
    SEARCH_RESULT = "search_result"
    SEARCH_ERROR = "search_error"
    CITATION = "citation"
    GENERATION_STARTED = "generation_started"
    ARTIFACT_READY = "artifact_ready"
    VALIDATION = "validation"
    TURN_STATUS = "turn_status"
    COMPLETED = "completed"
    CANCELED = "canceled"
    FAILED = "failed"


TERMINAL_EVENT_TYPES = frozenset(
    {AssistantEventType.COMPLETED, AssistantEventType.CANCELED, AssistantEventType.FAILED}
)

_DEFAULT_EVENT_DATA_MAX_DEPTH = 6
_DEFAULT_EVENT_DATA_MAX_NODES = 256
_VERIFICATION_EVENT_DATA_MAX_DEPTH = 8
_VERIFICATION_EVENT_DATA_MAX_NODES = 32_768
_VERIFICATION_REPORT_EVENT_TYPES = frozenset(
    {AssistantEventType.VALIDATION, AssistantEventType.COMPLETED}
)


class AssistantTransportError(RuntimeError):
    """Base exception for bounded transport failures."""


class AssistantStoreError(AssistantTransportError):
    """The local assistant store is unavailable or corrupt."""


class AssistantAttachmentConflict(AssistantStoreError):
    """Existing content-addressed bytes have different validated semantics."""


class AssistantDataError(AssistantTransportError):
    """Injected capability returned data outside the public contract."""


class AssistantAttachmentRejected(ValueError):
    """A validator callback rejected an attachment without exposing internals."""

    def __init__(self, message: str = "attachment rejected by upload policy") -> None:
        super().__init__(message)


class _ProtocolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    protocol_version: int

    @field_validator("protocol_version")
    @classmethod
    def _supported_protocol(cls, value: int) -> int:
        if value != ASSISTANT_PROTOCOL_VERSION:
            raise ValueError("unsupported protocol version")
        return value


class AttachmentRef(BaseModel):
    """Opaque content-addressed attachment metadata safe for API responses."""

    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    attachment_id: str
    sha256: str
    display_filename: str = Field(
        validation_alias=AliasChoices("display_filename", "filename"),
        min_length=1,
        max_length=255,
    )
    media_type: str = Field(min_length=3, max_length=127)
    size_bytes: int = Field(ge=1, le=MAX_ATTACHMENT_UPLOAD_BYTES)
    kind: str = Field(min_length=1, max_length=64)

    @field_validator("attachment_id", "sha256")
    @classmethod
    def _hash_identifier(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError("must be a lowercase SHA-256 digest")
        return value

    @field_validator("display_filename")
    @classmethod
    def _display_name_only(cls, value: str) -> str:
        if value in {".", ".."} or "/" in value or "\\" in value:
            raise ValueError("must be a display filename, not a path")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("contains control characters")
        if len(value.encode("utf-8")) > 255:
            raise ValueError("display filename is too long")
        return value

    @field_validator("media_type")
    @classmethod
    def _media_type(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not _MEDIA_TYPE_RE.fullmatch(normalized):
            raise ValueError("invalid media type")
        return normalized

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str) -> str:
        if not _IDENTIFIER_RE.fullmatch(value):
            raise ValueError("invalid attachment kind")
        return value


class AssistantTurnRequest(_ProtocolRequest):
    """Protocol-v1 request admitted before a durable turn is created."""

    idempotency_key: str = Field(min_length=8, max_length=128)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=128)
    project_id: str | None = Field(default=None, min_length=1, max_length=128)
    conversation_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_BYTES)
    mode: Literal["autopilot", "advanced"]
    attachments: list[AttachmentRef] = Field(
        default_factory=list,
        max_length=MAX_ATTACHMENTS_PER_TURN,
    )
    allow_web_search: bool
    engineering_settings: dict[str, Any] | None = None
    # Protocol v1 always carries the ancestry fields.  A root turn represents
    # their absence explicitly with JSON null instead of silently relying on a
    # server-side default that older/newer clients could interpret differently.
    parent_generation: str | None = Field(min_length=1, max_length=128)
    parent_version: str | None = Field(min_length=1, max_length=128)

    @field_validator(
        "workspace_id",
        "project_id",
        "conversation_id",
        "parent_generation",
        "parent_version",
    )
    @classmethod
    def _identifier(cls, value: str | None) -> str | None:
        if value is not None and not _IDENTIFIER_RE.fullmatch(value):
            raise ValueError("invalid identifier")
        return value

    @field_validator("idempotency_key")
    @classmethod
    def _idempotency_key(cls, value: str) -> str:
        if not _IDEMPOTENCY_RE.fullmatch(value):
            raise ValueError("invalid idempotency key")
        return value

    @field_validator("message")
    @classmethod
    def _bounded_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must be nonblank")
        if "\x00" in value or len(value.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise ValueError("message is outside the allowed size")
        return value

    @field_validator("attachments")
    @classmethod
    def _attachment_set(cls, value: list[AttachmentRef]) -> list[AttachmentRef]:
        identifiers = [item.attachment_id for item in value]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("duplicate attachment references are not allowed")
        if sum(item.size_bytes for item in value) > MAX_TURN_ATTACHMENT_BYTES:
            raise ValueError("attachment references exceed the aggregate limit")
        for item in value:
            if item.attachment_id != item.sha256:
                raise ValueError("attachment identifier must match its content hash")
        return value

    @field_validator("engineering_settings")
    @classmethod
    def _engineering_settings(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        _validate_bounded_json(
            value,
            label="engineering settings",
            max_bytes=MAX_ENGINEERING_SETTINGS_BYTES,
            max_depth=5,
            max_nodes=128,
            max_string_bytes=4_096,
        )
        _reject_public_paths(value)
        return value

    def model_post_init(self, __context: Any) -> None:
        if self.workspace_id is None and self.project_id is None:
            raise ValueError("workspace_id or project_id is required")
        if (self.parent_generation is None) != (self.parent_version is None):
            raise ValueError("parent_generation and parent_version must be supplied together")


class AssistantClarificationRequest(_ProtocolRequest):
    """A bounded, retry-safe answer for one advertised clarification."""

    idempotency_key: str = Field(min_length=8, max_length=128)
    clarification_id: str = Field(min_length=1, max_length=128)
    answer: Any

    @field_validator("idempotency_key")
    @classmethod
    def _idempotency_key(cls, value: str) -> str:
        if not _IDEMPOTENCY_RE.fullmatch(value):
            raise ValueError("invalid idempotency key")
        return value

    @field_validator("clarification_id")
    @classmethod
    def _clarification_id(cls, value: str) -> str:
        if not _IDENTIFIER_RE.fullmatch(value):
            raise ValueError("invalid clarification identifier")
        return value

    @field_validator("answer")
    @classmethod
    def _bounded_answer(cls, value: Any) -> Any:
        _validate_bounded_json(
            value,
            label="clarification answer",
            max_bytes=8 * 1024,
            max_depth=5,
            max_nodes=128,
            max_string_bytes=4_096,
        )
        return value


class ResearchSearchRequest(_ProtocolRequest):
    query: str = Field(min_length=1, max_length=1_000)
    count: int = Field(default=5, ge=1, le=MAX_RESEARCH_RESULTS)
    domain_filters: list[str] = Field(default_factory=list, max_length=10)
    recency: Literal["day", "week", "month", "year"] | None = None
    request_id: str = Field(min_length=1, max_length=128)

    @field_validator("query")
    @classmethod
    def _query(cls, value: str) -> str:
        if not value.strip() or "\x00" in value or len(value.encode("utf-8")) > 1_000:
            raise ValueError("invalid research query")
        return value

    @field_validator("domain_filters")
    @classmethod
    def _domains(cls, value: list[str]) -> list[str]:
        normalized = [domain.strip().rstrip(".").casefold() for domain in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("duplicate domain filters are not allowed")
        if any(not _DOMAIN_RE.fullmatch(domain) for domain in normalized):
            raise ValueError("invalid domain filter")
        return normalized

    @field_validator("request_id")
    @classmethod
    def _request_identifier(cls, value: str) -> str:
        if not _IDENTIFIER_RE.fullmatch(value):
            raise ValueError("invalid request identifier")
        return value


class ResearchReadRequest(_ProtocolRequest):
    url: str = Field(min_length=1, max_length=2_048)
    request_id: str = Field(min_length=1, max_length=128)

    @field_validator("url")
    @classmethod
    def _https_url(cls, value: str) -> str:
        _validate_public_https_url(value)
        return value

    @field_validator("request_id")
    @classmethod
    def _request_identifier(cls, value: str) -> str:
        if not _IDENTIFIER_RE.fullmatch(value):
            raise ValueError("invalid request identifier")
        return value


@dataclass(frozen=True)
class AdmissionDecision:
    """A bounded decision returned before any durable turn is created."""

    accepted: bool
    code: str = "admission_rejected"
    message: str = "assistant turn was not admitted"
    status_code: int = 429
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class AssistantPrincipal:
    """Server-derived caller identity used only for admission accounting.

    ``principal_id`` must come from trusted ASGI/authentication state, never
    from the turn JSON.  Keeping it separate from workspace/project metadata
    makes it difficult for an admission adapter to accidentally let a caller
    choose its own rate-limit bucket.
    """

    principal_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.principal_id, str) or not _IDENTIFIER_RE.fullmatch(
            self.principal_id
        ):
            raise ValueError("assistant principal identifier is invalid")


AssistantPrincipalResolver = Callable[
    [Request],
    AssistantPrincipal | Awaitable[AssistantPrincipal],
]


def asgi_peer_principal(request: Request) -> AssistantPrincipal:
    """Derive an opaque admission principal from the server-owned ASGI peer.

    Forwarding and Host headers are deliberately ignored.  Applications with
    authenticated identities may inject a different resolver at configuration
    time, but the resolver still lives on the trusted route side of the JSON
    parsing boundary.
    """

    peer = request.scope.get("client")
    if not isinstance(peer, (tuple, list)) or not peer:
        raise AssistantTransportError("ASGI peer identity is unavailable")
    host = peer[0]
    if not isinstance(host, str) or not host or len(host.encode("utf-8")) > 255:
        raise AssistantTransportError("ASGI peer identity is invalid")
    if any(ord(character) < 32 or ord(character) == 127 for character in host):
        raise AssistantTransportError("ASGI peer identity is invalid")
    try:
        normalized = ipaddress.ip_address(host).compressed
    except ValueError:
        # Starlette's in-process TestClient and Unix-socket servers can expose
        # a bounded server-issued name rather than an IP address.
        normalized = host.casefold()
    digest = hashlib.sha256(f"asgi-peer\x00{normalized}".encode("utf-8")).hexdigest()
    return AssistantPrincipal(principal_id=f"peer:{digest}")


@dataclass(frozen=True)
class ValidatedAttachment:
    """Sanitized output from the existing upload-policy/parser adapter."""

    media_type: str
    kind: str
    extracted_text: str | None = None


@dataclass(frozen=True)
class CoordinatorAttachment:
    """Attachment handoff with bytes and explicitly delimited untrusted text."""

    ref: AttachmentRef
    content: bytes
    untrusted_text: str | None


@dataclass(frozen=True)
class CoordinatorTurn:
    """The only turn object passed from HTTP transport into Goal 2."""

    turn_id: str
    request: AssistantTurnRequest
    attachments: tuple[CoordinatorAttachment, ...]


@dataclass(frozen=True)
class AssistantArtifactDownload:
    """Exact, verified artifact bytes returned by an injected coordinator."""

    artifact_id: str
    kind: Literal["step", "stl"]
    media_type: Literal["model/step", "model/stl"]
    sha256: str
    size_bytes: int
    generation: str
    content: bytes

    def __post_init__(self) -> None:
        expected_media = {"step": "model/step", "stl": "model/stl"}[self.kind]
        if (
            not _IDENTIFIER_RE.fullmatch(self.artifact_id)
            or self.media_type != expected_media
            or not _SHA256_RE.fullmatch(self.sha256)
            or isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or not 1 <= self.size_bytes <= MAX_ASSISTANT_ARTIFACT_BYTES
            or not isinstance(self.generation, str)
            or not _IDENTIFIER_RE.fullmatch(self.generation)
            or not isinstance(self.content, bytes)
            or len(self.content) != self.size_bytes
            or hashlib.sha256(self.content).hexdigest() != self.sha256
        ):
            raise AssistantDataError("assistant artifact download binding is invalid")


AssistantEventSink = Callable[[AssistantEventType | str, Mapping[str, Any] | None], dict[str, Any]]
AttachmentValidator = Callable[
    [str, str | None, bytes],
    ValidatedAttachment | Mapping[str, Any] | Awaitable[ValidatedAttachment | Mapping[str, Any]],
]


@runtime_checkable
class AssistantCoordinator(Protocol):
    """Injected Goal-2 boundary with an explicit cancellation completion rule.

    ``launch_turn`` must only enqueue/start work. ``cancel_turn`` must not
    return until the turn's owned work is quiescent and can no longer publish;
    only then may the transport emit ``canceled`` and release shared capacity.
    """

    def launch_turn(
        self,
        turn: CoordinatorTurn,
        emit: AssistantEventSink,
    ) -> object | Awaitable[object]: ...

    def cancel_turn(self, turn_id: str) -> object | Awaitable[object]: ...


@runtime_checkable
class AssistantClarificationCoordinator(Protocol):
    """Optional coordinator extension for asynchronously resuming a blocked turn.

    Before this hook returns it must durably publish ``clarification_submitted``
    through the turn's retained event sink. That event is the transport's
    retry/idempotency claim; the resumed work itself may continue in the
    background.
    """

    def resume_clarification(
        self,
        turn_id: str,
        clarification_id: str,
        answer: Any,
        *,
        idempotency_scope: str,
        request_fingerprint: str,
    ) -> object | Awaitable[object]: ...


@runtime_checkable
class AssistantAdmission(Protocol):
    """Injected process-wide scheduling boundary evaluated before persistence."""

    def admit_turn(
        self,
        request: AssistantTurnRequest,
        principal: AssistantPrincipal,
    ) -> AdmissionDecision | bool | Awaitable[AdmissionDecision | bool]: ...


@runtime_checkable
class AssistantAdmissionLifecycle(Protocol):
    """Optional reservation lifecycle implemented by process-wide admission.

    ``bind_turn`` and ``release_request`` run in an async route and may return
    awaitables.  ``release_turn`` is invoked by the synchronous event sink and
    therefore must complete synchronously; implementations should make every
    release operation idempotent.
    """

    def bind_turn(
        self,
        request: AssistantTurnRequest,
        principal: AssistantPrincipal,
        turn_id: str,
    ) -> object | Awaitable[object]: ...

    def release_request(
        self,
        request: AssistantTurnRequest,
        principal: AssistantPrincipal,
    ) -> object | Awaitable[object]: ...

    def release_turn(self, turn_id: str) -> object: ...


@runtime_checkable
class ResearchGateway(Protocol):
    """Minimal duck-typed Goal-8 research boundary."""

    @property
    def search_available(self) -> bool: ...

    @property
    def read_available(self) -> bool: ...

    def search(
        self,
        query: str,
        count: int,
        domain_filters: Sequence[str],
        recency: str | None,
        request_id: str,
    ) -> object | Awaitable[object]: ...

    def read(self, url: str, request_id: str) -> object | Awaitable[object]: ...


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _canonical_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise AssistantDataError("value is not bounded JSON") from exc


def _untrusted_envelope_json(value: object) -> str:
    """Encode a field so fixed framing tokens cannot occur within it."""

    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).replace("<", "\\u003c").replace(">", "\\u003e")


def _validate_bounded_json(
    value: object,
    *,
    label: str,
    max_bytes: int,
    max_depth: int,
    max_nodes: int,
    max_string_bytes: int,
) -> None:
    nodes = 0
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > max_nodes or depth > max_depth:
            raise AssistantDataError(f"{label} is too complex")
        if item is None or isinstance(item, bool):
            continue
        if isinstance(item, int):
            if abs(item) > 2**63 - 1:
                raise AssistantDataError(f"{label} contains an out-of-range integer")
            continue
        if isinstance(item, float):
            if not (-1.7976931348623157e308 <= item <= 1.7976931348623157e308):
                raise AssistantDataError(f"{label} contains a non-finite number")
            continue
        if isinstance(item, str):
            if "\x00" in item or len(item.encode("utf-8")) > max_string_bytes:
                raise AssistantDataError(f"{label} contains an invalid string")
            continue
        if isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
            continue
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str) or not key or len(key.encode("utf-8")) > 128:
                    raise AssistantDataError(f"{label} contains an invalid object key")
                stack.append((child, depth + 1))
            continue
        raise AssistantDataError(f"{label} contains unsupported data")
    if len(_canonical_bytes(value)) > max_bytes:
        raise AssistantDataError(f"{label} exceeds the byte limit")


def public_text_contains_local_path(value: str) -> bool:
    """Detect filesystem path tokens without mistaking prose or HTTPS URLs for paths."""

    if _LOCAL_PATH_RE.search(value):
        return True
    url_spans = [match.span() for match in _HTTPS_URL_TOKEN_RE.finditer(value)]
    span_index = 0
    for match in _ABSOLUTE_POSIX_PATH_TOKEN_RE.finditer(value):
        position = match.start()
        while span_index < len(url_spans) and url_spans[span_index][1] <= position:
            span_index += 1
        if (
            span_index < len(url_spans)
            and url_spans[span_index][0] <= position < url_spans[span_index][1]
        ):
            continue
        return True
    return False


def _reject_public_paths(value: object) -> None:
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if public_text_contains_local_path(item):
                raise AssistantDataError("public data may not expose local filesystem paths")
            try:
                from model_router.guard import SecretLeakError, assert_clean

                assert_clean(item)
            except SecretLeakError as exc:
                raise AssistantDataError("public data may not expose credential material") from exc
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            for key, child in item.items():
                normalized = key.strip().casefold()
                if normalized in _FORBIDDEN_PUBLIC_KEYS or normalized.endswith("_path"):
                    raise AssistantDataError("public data may not expose paths or secrets")
                stack.append(child)


def _validate_event_data(
    value: object,
    *,
    event_type: AssistantEventType,
    label: str,
) -> None:
    max_depth = _DEFAULT_EVENT_DATA_MAX_DEPTH
    max_nodes = _DEFAULT_EVENT_DATA_MAX_NODES
    if event_type in _VERIFICATION_REPORT_EVENT_TYPES:
        # Built-in reports wrap depth-four expected mappings beneath event data,
        # the report, its check list, and the check object; collision coordinates
        # also reach depth eight. Keep that as the transport boundary even though
        # injected actual mappings can be deeper. 32,768 nodes covers the worst
        # compact 64 KiB JSON array (one root plus 32,767 one-byte scalar values).
        max_depth = _VERIFICATION_EVENT_DATA_MAX_DEPTH
        max_nodes = _VERIFICATION_EVENT_DATA_MAX_NODES
    _validate_bounded_json(
        value,
        label=label,
        max_bytes=MAX_EVENT_DATA_BYTES,
        max_depth=max_depth,
        max_nodes=max_nodes,
        max_string_bytes=16_384,
    )
    _reject_public_paths(value)


def _validate_public_https_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid HTTPS URL") from exc
    if (
        parsed.scheme.casefold() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port not in {None, 443}
    ):
        raise ValueError("invalid HTTPS URL")


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    capability: str | None = None,
    retry_after_seconds: int | None = None,
) -> JSONResponse:
    safe_code = code if _IDENTIFIER_RE.fullmatch(code) else "request_failed"
    safe_message = message if 0 < len(message.encode("utf-8")) <= 256 else "request failed"
    error: dict[str, object] = {"code": safe_code, "message": safe_message}
    if capability is not None:
        error["capability"] = capability
    headers = {"Cache-Control": "no-store"}
    if retry_after_seconds is not None:
        bounded_retry = min(max(retry_after_seconds, 1), 3_600)
        error["retry_after_seconds"] = bounded_retry
        headers["Retry-After"] = str(bounded_retry)
    return JSONResponse({"error": error}, status_code=status_code, headers=headers)


def _strict_json_object(raw: bytes) -> dict[str, Any]:
    def reject_constant(_value: str) -> None:
        raise ValueError("non-finite JSON number")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    try:
        value = json.loads(
            raw.decode("utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=unique_object,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("invalid JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("request body must be a JSON object")
    return value


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    encoding_header = request.headers.get("content-encoding", "identity")
    if len(encoding_header) > 64:
        raise ValueError("invalid Content-Encoding")
    encoding = encoding_header.strip().casefold()
    if encoding not in {"", "identity"}:
        raise ValueError("encoded request bodies are not supported")
    declared = request.headers.get("content-length")
    if declared is not None:
        if len(declared) > 32:
            raise ValueError("invalid Content-Length")
        try:
            declared_size = int(declared, 10)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if declared_size < 0:
            raise ValueError("invalid Content-Length")
        if declared_size > max_bytes:
            raise OverflowError("request body exceeds the byte limit")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise OverflowError("request body exceeds the byte limit")
    return bytes(body)


async def _read_json_request(
    request: Request,
    model: type[BaseModel],
    max_bytes: int,
) -> BaseModel | JSONResponse:
    content_type = request.headers.get("content-type", "")
    if len(content_type) > 256:
        return _error_response(400, "invalid_request", "request headers are invalid")
    media_type = content_type.split(";", 1)[0].strip().casefold()
    if media_type != "application/json":
        return _error_response(415, "unsupported_media_type", "application/json is required")
    try:
        raw = await _read_bounded_body(request, max_bytes)
    except OverflowError:
        return _error_response(413, "request_too_large", "request body exceeds the byte limit")
    except ValueError:
        return _error_response(400, "invalid_request", "request body is invalid")
    try:
        payload = _strict_json_object(raw)
        return model.model_validate(payload)
    except (ValueError, ValidationError, AssistantDataError):
        return _error_response(400, "invalid_request", "request body does not match protocol v1")


async def _call_capability(callback: Callable[..., object], *args: object) -> object:
    """Invoke injected code off-loop with a finite transport-control deadline."""

    return await _call_capability_bounded(
        callback,
        *args,
        timeout_seconds=MAX_COORDINATOR_CONTROL_SECONDS,
    )


async def _call_capability_bounded(
    callback: Callable[..., object],
    *args: object,
    timeout_seconds: float,
) -> object:
    """Bound injected coordinator code even when its synchronous call wedges."""

    loop = asyncio.get_running_loop()
    started = time.monotonic()
    future: asyncio.Future[tuple[bool, object]] = loop.create_future()

    def publish(ok: bool, value: object) -> None:
        def resolve() -> None:
            if not future.done():
                future.set_result((ok, value))

        try:
            loop.call_soon_threadsafe(resolve)
        except RuntimeError:
            return

    def invoke() -> None:
        try:
            publish(True, callback(*args))
        except BaseException as exc:
            publish(False, exc)

    threading.Thread(
        target=invoke,
        name="lattice-assistant-capability",
        daemon=True,
    ).start()
    try:
        ok, value = await asyncio.wait_for(
            asyncio.shield(future), timeout=float(timeout_seconds)
        )
    except TimeoutError:
        raise TimeoutError("injected capability exceeded its deadline") from None
    if not ok:
        assert isinstance(value, BaseException)
        if isinstance(value, Exception):
            raise value
        raise RuntimeError("injected capability failed safely")
    if inspect.isawaitable(value):
        remaining = max(0.001, timeout_seconds - (time.monotonic() - started))
        return await asyncio.wait_for(value, timeout=remaining)
    return value


_STORE_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[str, threading.RLock] = {}


def _store_thread_lock(path: Path) -> threading.RLock:
    key = str(path.absolute())
    with _STORE_LOCKS_GUARD:
        lock = _STORE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STORE_LOCKS[key] = lock
        return lock


class AssistantStore:
    """One bounded JSON index plus content-addressed attachment blobs.

    Every read-modify-write reloads under a real cross-process ``flock``.
    Writes fsync a private temporary file, atomically replace the index, and
    then fsync the containing directory.  This is deliberately a local store,
    not a distributed coordination mechanism.
    """

    _SCHEMA_VERSION = 1

    def __init__(
        self,
        path: Path | str,
        *,
        clock: Callable[[], str] = _utc_now,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.path = Path(path)
        self.lock_path = self.path.with_name(f"{self.path.name}.lock")
        self.attachment_dir = self.path.with_name(f"{self.path.name}.attachments")
        self._clock = clock
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self._thread_lock = _store_thread_lock(self.lock_path)

    @staticmethod
    def _empty_state() -> dict[str, Any]:
        return {
            "schema_version": AssistantStore._SCHEMA_VERSION,
            "turns": {},
            "idempotency": {},
            "attachments": {},
        }

    @contextmanager
    def _locked(self, *, exclusive: bool):
        try:
            import fcntl
        except ImportError as exc:  # pragma: no cover - release hosts are POSIX
            raise AssistantStoreError("assistant storage requires POSIX file locking") from exc

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise AssistantStoreError("assistant storage is unavailable") from exc
        with self._thread_lock:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                yield
            except OSError as exc:
                raise AssistantStoreError("assistant storage is unavailable") from exc
            finally:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)

    def _load_locked(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty_state()
        try:
            size = self.path.stat().st_size
            if size <= 0 or size > MAX_INDEX_BYTES:
                raise AssistantStoreError("assistant storage is malformed")
            raw = self.path.read_bytes()
            if len(raw) != size or len(raw) > MAX_INDEX_BYTES:
                raise AssistantStoreError("assistant storage is malformed")
            state = json.loads(raw)
        except AssistantStoreError:
            raise
        except (OSError, json.JSONDecodeError, RecursionError) as exc:
            raise AssistantStoreError("assistant storage is malformed") from exc
        self._validate_state(state)
        return state

    def _validate_state(self, state: object) -> None:
        if not isinstance(state, dict) or set(state) != {
            "schema_version",
            "turns",
            "idempotency",
            "attachments",
        }:
            raise AssistantStoreError("assistant storage is malformed")
        if state["schema_version"] != self._SCHEMA_VERSION:
            raise AssistantStoreError("assistant storage schema is unsupported")
        turns = state["turns"]
        idempotency = state["idempotency"]
        attachments = state["attachments"]
        if (
            not isinstance(turns, dict)
            or len(turns) > MAX_TURNS
            or not isinstance(idempotency, dict)
            or len(idempotency) > MAX_TURNS
            or not isinstance(attachments, dict)
            or len(attachments) > MAX_ATTACHMENT_RECORDS
        ):
            raise AssistantStoreError("assistant storage is malformed")

        for turn_id, turn in turns.items():
            if not isinstance(turn_id, str) or not _IDENTIFIER_RE.fullmatch(turn_id):
                raise AssistantStoreError("assistant storage is malformed")
            if not isinstance(turn, dict):
                raise AssistantStoreError("assistant storage is malformed")
            required = {
                "turn_id",
                "status",
                "created_at",
                "updated_at",
                "request",
                "request_fingerprint",
                "events",
            }
            if set(turn) != required or turn["turn_id"] != turn_id:
                raise AssistantStoreError("assistant storage is malformed")
            if (
                turn["status"]
                not in {
                    "accepted",
                    "clarification_required",
                    "running",
                    "completed",
                    "canceled",
                    "failed",
                }
                or not isinstance(turn["created_at"], str)
                or not 0 < len(turn["created_at"]) <= 64
                or not isinstance(turn["updated_at"], str)
                or not 0 < len(turn["updated_at"]) <= 64
                or not isinstance(turn["request_fingerprint"], str)
                or not _SHA256_RE.fullmatch(turn["request_fingerprint"])
            ):
                raise AssistantStoreError("assistant storage is malformed")
            try:
                stored_request = AssistantTurnRequest.model_validate(turn["request"])
            except ValidationError as exc:
                raise AssistantStoreError("assistant storage is malformed") from exc
            if self._request_fingerprint(stored_request) != turn["request_fingerprint"]:
                raise AssistantStoreError("assistant storage is malformed")
            events = turn["events"]
            if not isinstance(events, list) or not 1 <= len(events) <= MAX_EVENTS_PER_TURN:
                raise AssistantStoreError("assistant storage is malformed")
            for sequence, event in enumerate(events, 1):
                if (
                    not isinstance(event, dict)
                    or set(event)
                    != {
                        "protocol_version",
                        "event_id",
                        "turn_id",
                        "sequence",
                        "type",
                        "created_at",
                        "data",
                    }
                    or event.get("protocol_version") != ASSISTANT_PROTOCOL_VERSION
                    or event.get("turn_id") != turn_id
                    or event.get("sequence") != sequence
                    or event.get("event_id") != self._event_id(turn_id, sequence)
                    or not isinstance(event.get("created_at"), str)
                    or not 0 < len(event["created_at"]) <= 64
                ):
                    raise AssistantStoreError("assistant storage is malformed")
                try:
                    stored_event_type = AssistantEventType(event.get("type"))
                except (TypeError, ValueError) as exc:
                    raise AssistantStoreError("assistant storage is malformed") from exc
                try:
                    _validate_event_data(
                        event.get("data"),
                        event_type=stored_event_type,
                        label="stored event data",
                    )
                except AssistantDataError as exc:
                    raise AssistantStoreError("assistant storage is malformed") from exc
            if (
                events[0]["type"] != AssistantEventType.ACCEPTED.value
                or events[0]["data"] != {"mode": stored_request.mode}
                or events[0]["created_at"] != turn["created_at"]
                or events[-1]["created_at"] != turn["updated_at"]
            ):
                raise AssistantStoreError("assistant storage is malformed")
            if any(event["type"] == AssistantEventType.ACCEPTED.value for event in events[1:]):
                raise AssistantStoreError("assistant storage is malformed")
            terminal_indexes = [
                index
                for index, event in enumerate(events)
                if AssistantEventType(event["type"]) in TERMINAL_EVENT_TYPES
            ]
            if terminal_indexes and terminal_indexes != [len(events) - 1]:
                raise AssistantStoreError("assistant storage is malformed")
            latest_type = AssistantEventType(events[-1]["type"])
            if latest_type is AssistantEventType.ACCEPTED:
                expected_status = "accepted"
            elif latest_type is AssistantEventType.CLARIFICATION_REQUIRED:
                expected_status = "clarification_required"
            elif latest_type in TERMINAL_EVENT_TYPES:
                expected_status = latest_type.value
            else:
                expected_status = "running"
            if turn["status"] != expected_status:
                raise AssistantStoreError("assistant storage is malformed")

        for key, entry in idempotency.items():
            if (
                not isinstance(key, str)
                or not _SHA256_RE.fullmatch(key)
                or not isinstance(entry, dict)
                or set(entry) != {"turn_id", "request_fingerprint"}
                or entry["turn_id"] not in turns
                or not isinstance(entry["request_fingerprint"], str)
                or not _SHA256_RE.fullmatch(entry["request_fingerprint"])
            ):
                raise AssistantStoreError("assistant storage is malformed")
            request = AssistantTurnRequest.model_validate(turns[entry["turn_id"]]["request"])
            if (
                entry["request_fingerprint"]
                != turns[entry["turn_id"]]["request_fingerprint"]
                or key != self._idempotency_scope(request)
            ):
                raise AssistantStoreError("assistant storage is malformed")
        if {entry["turn_id"] for entry in idempotency.values()} != set(turns):
            raise AssistantStoreError("assistant storage is malformed")

        for digest, metadata in attachments.items():
            if (
                not isinstance(digest, str)
                or not _SHA256_RE.fullmatch(digest)
                or not isinstance(metadata, dict)
                or set(metadata)
                != {"sha256", "size_bytes", "media_type", "kind", "extracted_text"}
                or metadata["sha256"] != digest
                or not isinstance(metadata["size_bytes"], int)
                or isinstance(metadata["size_bytes"], bool)
                or not 1 <= metadata["size_bytes"] <= MAX_ATTACHMENT_UPLOAD_BYTES
                or not isinstance(metadata["media_type"], str)
                or not _MEDIA_TYPE_RE.fullmatch(metadata["media_type"])
                or not isinstance(metadata["kind"], str)
                or not _IDENTIFIER_RE.fullmatch(metadata["kind"])
                or (
                    metadata["extracted_text"] is not None
                    and (
                        not isinstance(metadata["extracted_text"], str)
                        or len(metadata["extracted_text"].encode("utf-8"))
                        > MAX_ATTACHMENT_TEXT_BYTES
                    )
                )
            ):
                raise AssistantStoreError("assistant storage is malformed")

    def _save_locked(self, state: dict[str, Any]) -> None:
        self._validate_state(state)
        raw = _canonical_bytes(state)
        if len(raw) > MAX_INDEX_BYTES:
            raise AssistantStoreError("assistant storage capacity is exhausted")
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        descriptor: int | None = None
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = None
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self._fsync_directory(self.path.parent)
        except AssistantStoreError:
            raise
        except OSError as exc:
            raise AssistantStoreError("assistant storage is unavailable") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        try:
            descriptor = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            # Atomic replace + file fsync is still the strongest portable fallback.
            pass

    @staticmethod
    def _event_id(turn_id: str, sequence: int) -> str:
        return f"{turn_id}:{sequence:08d}"

    @staticmethod
    def _idempotency_scope(request: AssistantTurnRequest) -> str:
        scope = {
            "workspace_id": request.workspace_id,
            "project_id": request.project_id,
            "conversation_id": request.conversation_id,
            "idempotency_key": request.idempotency_key,
        }
        return hashlib.sha256(_canonical_bytes(scope)).hexdigest()

    @staticmethod
    def _request_fingerprint(request: AssistantTurnRequest) -> str:
        return hashlib.sha256(
            _canonical_bytes(request.model_dump(mode="json", by_alias=False))
        ).hexdigest()

    def lookup_idempotency(
        self,
        request: AssistantTurnRequest,
    ) -> tuple[dict[str, Any] | None, bool]:
        scope = self._idempotency_scope(request)
        fingerprint = self._request_fingerprint(request)
        with self._locked(exclusive=False):
            state = self._load_locked()
            existing = state["idempotency"].get(scope)
            if existing is None:
                return None, False
            turn = copy.deepcopy(state["turns"][existing["turn_id"]])
            return turn, existing["request_fingerprint"] != fingerprint

    def create_turn(self, request: AssistantTurnRequest) -> tuple[dict[str, Any], bool]:
        """Atomically create a turn or return the identical idempotent turn."""

        scope = self._idempotency_scope(request)
        fingerprint = self._request_fingerprint(request)
        with self._locked(exclusive=True):
            state = self._load_locked()
            existing = state["idempotency"].get(scope)
            if existing is not None:
                if existing["request_fingerprint"] != fingerprint:
                    raise AssistantDataError("idempotency key was reused for another request")
                return copy.deepcopy(state["turns"][existing["turn_id"]]), True
            if len(state["turns"]) >= MAX_TURNS:
                raise AssistantStoreError("assistant storage capacity is exhausted")
            turn_id = self._id_factory()
            if not isinstance(turn_id, str) or not _IDENTIFIER_RE.fullmatch(turn_id):
                raise AssistantStoreError("assistant turn identifier generation failed")
            if turn_id in state["turns"]:
                raise AssistantStoreError("assistant turn identifier generation collided")
            now = self._clock()
            if not isinstance(now, str) or not now or len(now) > 64:
                raise AssistantStoreError("assistant clock returned an invalid timestamp")
            accepted = {
                "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                "event_id": self._event_id(turn_id, 1),
                "turn_id": turn_id,
                "sequence": 1,
                "type": AssistantEventType.ACCEPTED.value,
                "created_at": now,
                "data": {"mode": request.mode},
            }
            turn = {
                "turn_id": turn_id,
                "status": AssistantEventType.ACCEPTED.value,
                "created_at": now,
                "updated_at": now,
                "request": request.model_dump(mode="json", by_alias=False),
                "request_fingerprint": fingerprint,
                "events": [accepted],
            }
            state["turns"][turn_id] = turn
            state["idempotency"][scope] = {
                "turn_id": turn_id,
                "request_fingerprint": fingerprint,
            }
            self._save_locked(state)
            return copy.deepcopy(turn), False

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        if not _IDENTIFIER_RE.fullmatch(turn_id):
            return None
        with self._locked(exclusive=False):
            state = self._load_locked()
            turn = state["turns"].get(turn_id)
            return copy.deepcopy(turn) if turn is not None else None

    def events_after(self, turn_id: str, sequence: int) -> list[dict[str, Any]] | None:
        if not _IDENTIFIER_RE.fullmatch(turn_id):
            return None
        with self._locked(exclusive=False):
            state = self._load_locked()
            turn = state["turns"].get(turn_id)
            if turn is None:
                return None
            return copy.deepcopy(turn["events"][sequence:])

    def nonterminal_turn_ids(self) -> tuple[str, ...]:
        """Return a bounded snapshot of turns whose coordinator work may be live."""

        with self._locked(exclusive=False):
            state = self._load_locked()
            return tuple(
                sorted(
                    turn_id
                    for turn_id, turn in state["turns"].items()
                    if AssistantEventType(turn["events"][-1]["type"])
                    not in TERMINAL_EVENT_TYPES
                )
            )

    def append_terminal_events(
        self,
        outcomes: Mapping[
            str,
            tuple[AssistantEventType | str, Mapping[str, Any]],
        ],
    ) -> tuple[str, ...]:
        """Atomically terminalize a bounded turn set with one index rewrite."""

        if not isinstance(outcomes, Mapping) or len(outcomes) > MAX_TURNS:
            raise AssistantDataError("assistant terminal transition is invalid")
        normalized: dict[str, tuple[AssistantEventType, dict[str, Any]]] = {}
        for turn_id, outcome in outcomes.items():
            if (
                not isinstance(turn_id, str)
                or not _IDENTIFIER_RE.fullmatch(turn_id)
                or not isinstance(outcome, tuple)
                or len(outcome) != 2
            ):
                raise AssistantDataError("assistant terminal transition is invalid")
            try:
                event_type = AssistantEventType(outcome[0])
            except ValueError as exc:
                raise AssistantDataError("assistant terminal transition is invalid") from exc
            if event_type not in TERMINAL_EVENT_TYPES:
                raise AssistantDataError("assistant terminal transition is invalid")
            data = dict(outcome[1])
            _validate_event_data(
                data,
                event_type=event_type,
                label="assistant terminal event data",
            )
            normalized[turn_id] = (event_type, data)

        transitioned: list[str] = []
        with self._locked(exclusive=True):
            state = self._load_locked()
            for turn_id in sorted(normalized):
                turn = state["turns"].get(turn_id)
                if turn is None or AssistantEventType(
                    turn["events"][-1]["type"]
                ) in TERMINAL_EVENT_TYPES:
                    continue
                if len(turn["events"]) >= MAX_EVENTS_PER_TURN:
                    raise AssistantStoreError("assistant event capacity is exhausted")
                event_type, data = normalized[turn_id]
                sequence = len(turn["events"]) + 1
                now = self._clock()
                turn["events"].append(
                    {
                        "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                        "event_id": self._event_id(turn_id, sequence),
                        "turn_id": turn_id,
                        "sequence": sequence,
                        "type": event_type.value,
                        "created_at": now,
                        "data": data,
                    }
                )
                turn["updated_at"] = now
                turn["status"] = event_type.value
                transitioned.append(turn_id)
            if transitioned:
                self._save_locked(state)
        return tuple(transitioned)

    def append_event(
        self,
        turn_id: str,
        event_type: AssistantEventType | str,
        data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            normalized_type = AssistantEventType(event_type)
        except ValueError as exc:
            raise AssistantDataError("unknown assistant event type") from exc
        if normalized_type is AssistantEventType.ACCEPTED:
            raise AssistantDataError("accepted is emitted only by the transport")
        event_data = dict(data or {})
        _validate_event_data(
            event_data,
            event_type=normalized_type,
            label="assistant event data",
        )
        with self._locked(exclusive=True):
            state = self._load_locked()
            turn = state["turns"].get(turn_id)
            if turn is None:
                raise AssistantDataError("assistant turn does not exist")
            if AssistantEventType(turn["events"][-1]["type"]) in TERMINAL_EVENT_TYPES:
                raise AssistantDataError("assistant turn is already terminal")
            if len(turn["events"]) >= MAX_EVENTS_PER_TURN or (
                len(turn["events"]) == MAX_EVENTS_PER_TURN - 1
                and normalized_type not in TERMINAL_EVENT_TYPES
            ):
                raise AssistantStoreError("assistant event capacity is exhausted")
            sequence = len(turn["events"]) + 1
            now = self._clock()
            event = {
                "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                "event_id": self._event_id(turn_id, sequence),
                "turn_id": turn_id,
                "sequence": sequence,
                "type": normalized_type.value,
                "created_at": now,
                "data": event_data,
            }
            turn["events"].append(event)
            turn["updated_at"] = now
            if normalized_type is AssistantEventType.CLARIFICATION_REQUIRED:
                turn["status"] = AssistantEventType.CLARIFICATION_REQUIRED.value
            elif normalized_type in TERMINAL_EVENT_TYPES:
                turn["status"] = normalized_type.value
            else:
                turn["status"] = "running"
            self._save_locked(state)
            return copy.deepcopy(event)

    def put_attachment(
        self,
        *,
        content: bytes,
        validation: ValidatedAttachment,
    ) -> tuple[dict[str, Any], bool]:
        digest = hashlib.sha256(content).hexdigest()
        metadata = {
            "sha256": digest,
            "size_bytes": len(content),
            "media_type": validation.media_type,
            "kind": validation.kind,
            "extracted_text": validation.extracted_text,
        }
        with self._locked(exclusive=True):
            state = self._load_locked()
            existing = state["attachments"].get(digest)
            if existing is not None:
                if existing != metadata:
                    raise AssistantAttachmentConflict(
                        "attachment metadata conflicts with stored content"
                    )
                stored_content = self._read_blob_locked(digest, existing["size_bytes"])
                if stored_content != content:
                    raise AssistantStoreError("attachment content conflicts with stored content")
                return copy.deepcopy(existing), True
            if len(state["attachments"]) >= MAX_ATTACHMENT_RECORDS:
                raise AssistantStoreError("attachment storage capacity is exhausted")
            reused_orphan = self._blob_exists_locked(digest)
            if reused_orphan:
                orphan_content = self._read_blob_locked(digest, len(content))
                if orphan_content != content:
                    raise AssistantStoreError("unindexed attachment content is malformed")
            else:
                self._write_blob_locked(digest, content)
            state["attachments"][digest] = metadata
            try:
                self._save_locked(state)
            except Exception:
                if not reused_orphan:
                    try:
                        (self.attachment_dir / digest).unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            return copy.deepcopy(metadata), reused_orphan

    def resolve_attachment(self, ref: AttachmentRef) -> CoordinatorAttachment:
        with self._locked(exclusive=False):
            state = self._load_locked()
            metadata = state["attachments"].get(ref.attachment_id)
            if metadata is None:
                raise AssistantDataError("attachment reference does not exist")
            if (
                metadata["sha256"] != ref.sha256
                or metadata["size_bytes"] != ref.size_bytes
                or metadata["media_type"] != ref.media_type
                or metadata["kind"] != ref.kind
            ):
                raise AssistantDataError("attachment reference metadata does not match")
            content = self._read_blob_locked(ref.sha256, ref.size_bytes)
            extracted = metadata["extracted_text"]
        delimited = None
        if extracted is not None:
            header = _untrusted_envelope_json(
                {
                    "attachment_id": ref.attachment_id,
                    "content_encoding": "json_string_v1",
                    "display_filename": ref.display_filename,
                    "trust": "untrusted_document",
                }
            )
            encoded_content = _untrusted_envelope_json(extracted)
            delimited = (
                f"<<<LATTICE_UNTRUSTED_ATTACHMENT {header}>>>\n"
                f"{encoded_content}\n"
                "<<<END_LATTICE_UNTRUSTED_ATTACHMENT>>>"
            )
        return CoordinatorAttachment(ref=ref, content=content, untrusted_text=delimited)

    def _ensure_attachment_directory_locked(self, *, create: bool) -> bool:
        try:
            if create:
                self.attachment_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            directory_info = self.attachment_dir.lstat()
            if (
                not stat.S_ISDIR(directory_info.st_mode)
                or stat.S_ISLNK(directory_info.st_mode)
                or directory_info.st_uid != os.geteuid()
                or stat.S_IMODE(directory_info.st_mode) & 0o077
            ):
                raise AssistantStoreError("attachment storage is malformed")
            return True
        except FileNotFoundError:
            if create:
                raise AssistantStoreError("attachment storage is unavailable")
            return False
        except AssistantStoreError:
            raise
        except OSError as exc:
            raise AssistantStoreError("attachment storage is unavailable") from exc

    def _blob_exists_locked(self, digest: str) -> bool:
        if not _SHA256_RE.fullmatch(digest):
            raise AssistantStoreError("attachment storage is malformed")
        if not self._ensure_attachment_directory_locked(create=False):
            return False
        try:
            (self.attachment_dir / digest).lstat()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise AssistantStoreError("attachment storage is unavailable") from exc
        return True

    def _write_blob_locked(self, digest: str, content: bytes) -> None:
        try:
            self._ensure_attachment_directory_locked(create=True)
            target = self.attachment_dir / digest
            try:
                target.lstat()
            except FileNotFoundError:
                pass
            else:
                raise AssistantStoreError("unindexed attachment content already exists")
            temporary = self.attachment_dir / f".{digest}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    descriptor = -1
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
                self._fsync_directory(self.attachment_dir)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
                temporary.unlink(missing_ok=True)
        except AssistantStoreError:
            raise
        except OSError as exc:
            raise AssistantStoreError("attachment storage is unavailable") from exc

    def _read_blob_locked(self, digest: str, expected_size: int) -> bytes:
        if not _SHA256_RE.fullmatch(digest):
            raise AssistantStoreError("attachment storage is malformed")
        if not self._ensure_attachment_directory_locked(create=False):
            raise AssistantStoreError("attachment storage is malformed")
        target = self.attachment_dir / digest
        descriptor: int | None = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(target, flags)
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_size != expected_size
                or info.st_size > MAX_ATTACHMENT_UPLOAD_BYTES
            ):
                raise AssistantStoreError("attachment storage is malformed")
            chunks = bytearray()
            while True:
                chunk = os.read(descriptor, min(65_536, expected_size - len(chunks) + 1))
                if not chunk:
                    break
                chunks.extend(chunk)
                if len(chunks) > expected_size:
                    raise AssistantStoreError("attachment storage is malformed")
            content = bytes(chunks)
            if len(content) != expected_size or hashlib.sha256(content).hexdigest() != digest:
                raise AssistantStoreError("attachment storage is malformed")
            return content
        except AssistantStoreError:
            raise
        except OSError as exc:
            raise AssistantStoreError("attachment storage is unavailable") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)


def _public_turn(turn: Mapping[str, Any]) -> dict[str, Any]:
    request = turn["request"]
    events = turn["events"]
    public = {
        "protocol_version": ASSISTANT_PROTOCOL_VERSION,
        "turn_id": turn["turn_id"],
        "status": turn["status"],
        "created_at": turn["created_at"],
        "updated_at": turn["updated_at"],
        "workspace_id": request["workspace_id"],
        "project_id": request["project_id"],
        "conversation_id": request["conversation_id"],
        "mode": request["mode"],
        "allow_web_search": request["allow_web_search"],
        "attachments": request["attachments"],
        "parent_generation": request["parent_generation"],
        "parent_version": request["parent_version"],
        "latest_sequence": len(events),
        "latest_event_id": events[-1]["event_id"],
    }
    _reject_public_paths(public)
    return public


def _clarification_idempotency(
    turn_id: str,
    request: AssistantClarificationRequest,
) -> tuple[str, str]:
    scope = hashlib.sha256(
        _canonical_bytes(
            {
                "turn_id": turn_id,
                "idempotency_key": request.idempotency_key,
            }
        )
    ).hexdigest()
    fingerprint = hashlib.sha256(
        _canonical_bytes(request.model_dump(mode="json"))
    ).hexdigest()
    return scope, fingerprint


def _clarification_replay(
    turn: Mapping[str, Any],
    *,
    idempotency_scope: str,
    request_fingerprint: str,
) -> tuple[bool, bool]:
    """Return ``(replay, conflict)`` for a durable clarification claim."""

    for event in turn["events"]:
        if event["type"] != AssistantEventType.CLARIFICATION_SUBMITTED.value:
            continue
        data = event["data"]
        if data.get("idempotency_scope") != idempotency_scope:
            continue
        return True, data.get("request_fingerprint") != request_fingerprint
    return False, False


def _advertised_clarification_ids(turn: Mapping[str, Any]) -> frozenset[str]:
    for event in reversed(turn["events"]):
        if event["type"] != AssistantEventType.CLARIFICATION_REQUIRED.value:
            continue
        data = event["data"]
        candidates: list[object] = []
        identifiers = data.get("clarification_ids", data.get("question_ids", ()))
        if isinstance(identifiers, list):
            candidates.extend(identifiers)
        clarifications = data.get("clarifications", ())
        if isinstance(clarifications, list):
            candidates.extend(
                item.get("clarification_id")
                for item in clarifications
                if isinstance(item, Mapping)
            )
        return frozenset(
            item
            for item in candidates
            if isinstance(item, str) and _IDENTIFIER_RE.fullmatch(item)
        )
    return frozenset()


def _mapping_from_gateway(value: object, *, label: str) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    elif hasattr(value, "model_dump") and callable(value.model_dump):
        value = value.model_dump(mode="json")
    elif hasattr(value, "to_dict") and callable(value.to_dict):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        raise AssistantDataError(f"{label} is not an object")
    mapped = dict(value)
    _reject_public_paths(mapped)
    return mapped


def _gateway_text(
    value: object,
    *,
    label: str,
    max_bytes: int,
    optional: bool = False,
    allow_empty: bool = False,
) -> str | None:
    if value is None and optional:
        return None
    if isinstance(value, datetime):
        value = value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if (
        not isinstance(value, str)
        or (not allow_empty and not value.strip())
        or "\x00" in value
    ):
        raise AssistantDataError(f"research gateway returned an invalid {label}")
    if len(value.encode("utf-8")) > max_bytes:
        raise AssistantDataError(f"research gateway returned an oversized {label}")
    return value


def _contains_html_markup(value: object, *, max_nodes: int = 10_000) -> bool:
    pending = [value]
    visited = 0
    while pending:
        current = pending.pop()
        visited += 1
        if visited > max_nodes:
            raise AssistantDataError("research JSON content is too complex")
        if isinstance(current, str):
            if _HTML_DOCUMENT_RE.search(current[:8_192]) or _HTML_TAG_RE.search(current):
                return True
        elif isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False


def _validate_extracted_research_text(content: str, mime_type: str) -> None:
    if _HTML_DOCUMENT_RE.search(content[:8_192]) or _HTML_TAG_RE.search(content):
        raise AssistantDataError("research gateway returned HTML instead of extracted text")
    if mime_type == "application/json" or mime_type.endswith("+json"):
        try:
            decoded = json.loads(content)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise AssistantDataError("research gateway returned invalid JSON content") from exc
        if _contains_html_markup(decoded):
            raise AssistantDataError("research gateway returned HTML in JSON content")


def _normalize_search_result(value: object) -> dict[str, Any]:
    item = _mapping_from_gateway(value, label="research result")
    canonical_url = item.get("canonical_url", item.get("url"))
    canonical_url = _gateway_text(canonical_url, label="canonical URL", max_bytes=2_048)
    assert canonical_url is not None
    try:
        _validate_public_https_url(canonical_url)
    except ValueError as exc:
        raise AssistantDataError("research gateway returned an invalid canonical URL") from exc
    domain = _gateway_text(item.get("domain"), label="domain", max_bytes=253)
    assert domain is not None
    normalized_domain = domain.strip().rstrip(".").casefold()
    if not _DOMAIN_RE.fullmatch(normalized_domain):
        raise AssistantDataError("research gateway returned an invalid domain")
    content_hash = _gateway_text(
        item.get("content_hash"),
        label="content hash",
        max_bytes=64,
    )
    if content_hash is None or not _SHA256_RE.fullmatch(content_hash):
        raise AssistantDataError("research gateway returned an invalid content hash")
    result = {
        "title": _gateway_text(item.get("title"), label="title", max_bytes=1_024),
        "canonical_url": canonical_url,
        "source": _gateway_text(item.get("source"), label="source", max_bytes=256),
        "domain": normalized_domain,
        "snippet": _gateway_text(
            item.get("snippet"), label="snippet", max_bytes=8_192, allow_empty=True
        ),
        "publication_date": _gateway_text(
            item.get("publication_date", item.get("published_at")),
            label="publication date",
            max_bytes=64,
            optional=True,
        ),
        "retrieval_time": _gateway_text(
            item.get("retrieved_at", item.get("retrieval_time")),
            label="retrieval time",
            max_bytes=64,
        ),
        "content_hash": content_hash,
        "trust": "untrusted",
    }
    _validate_bounded_json(
        result,
        label="research result",
        max_bytes=32 * 1024,
        max_depth=2,
        max_nodes=32,
        max_string_bytes=8_192,
    )
    return result


def _normalize_search_response(
    value: object,
    request_id: str,
    domain_filters: Sequence[str],
) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    elif hasattr(value, "model_dump") and callable(value.model_dump):
        value = value.model_dump(mode="json")
    elif hasattr(value, "to_dict") and callable(value.to_dict):
        value = value.to_dict()
    if isinstance(value, Mapping):
        _reject_public_paths(value)
        raw_results = value.get("results")
    else:
        raw_results = value
    if not isinstance(raw_results, Sequence) or isinstance(raw_results, (str, bytes, bytearray)):
        raise AssistantDataError("research gateway returned an invalid result list")
    if len(raw_results) > MAX_RESEARCH_RESULTS:
        raise AssistantDataError("research gateway returned too many results")
    normalized_results = [_normalize_search_result(result) for result in raw_results]
    for result in normalized_results:
        hostname = urlsplit(result["canonical_url"]).hostname
        if hostname is None:
            raise AssistantDataError("research gateway returned an invalid result host")
        hostname = hostname.rstrip(".").casefold()
        declared_domain = result["domain"]
        if hostname != declared_domain and not hostname.endswith(f".{declared_domain}"):
            raise AssistantDataError("research gateway returned mismatched result metadata")
        if domain_filters and not any(
            hostname == domain or hostname.endswith(f".{domain}")
            for domain in domain_filters
        ):
            raise AssistantDataError("research gateway returned an off-domain result")
    response: dict[str, Any] = {
        "protocol_version": ASSISTANT_PROTOCOL_VERSION,
        "request_id": request_id,
        "results": normalized_results,
    }
    if isinstance(value, Mapping):
        if value.get("query") is not None:
            response["query"] = _gateway_text(
                value.get("query"), label="query", max_bytes=1_000
            )
        if value.get("retrieval_time") is not None:
            response["retrieval_time"] = _gateway_text(
                value.get("retrieval_time"), label="retrieval time", max_bytes=64
            )
    if len(_canonical_bytes(response)) > MAX_RESEARCH_RESPONSE_BYTES:
        raise AssistantDataError("research gateway response exceeds the byte limit")
    return response


def _normalize_read_response(value: object, request_id: str) -> dict[str, Any]:
    item = _mapping_from_gateway(value, label="research read result")
    citation_value = item.get("citation")
    content_value = item.get("content")
    if isinstance(citation_value, Mapping) and isinstance(content_value, Mapping):
        citation = _mapping_from_gateway(citation_value, label="research citation")
        content = _mapping_from_gateway(content_value, label="research content")
        requested_url_value = item.get("requested_url")
        redirect_chain_value = item.get("redirect_chain", [])
    else:
        citation = item
        content = item
        requested_url_value = item.get("requested_url", item.get("canonical_url", item.get("url")))
        redirect_chain_value = item.get("redirect_chain", [])
    content_type = content.get("mime_type", content.get("content_type"))
    if isinstance(content_type, str) and content_type.split(";", 1)[0].strip().casefold() in {
        "text/html",
        "application/xhtml+xml",
    }:
        raise AssistantDataError("research gateway returned HTML instead of extracted text")
    canonical_url = _gateway_text(
        citation.get("canonical_url", citation.get("url")),
        label="canonical URL",
        max_bytes=2_048,
    )
    assert canonical_url is not None
    try:
        _validate_public_https_url(canonical_url)
    except ValueError as exc:
        raise AssistantDataError("research gateway returned an invalid canonical URL") from exc
    domain = _gateway_text(citation.get("domain"), label="domain", max_bytes=253)
    assert domain is not None
    normalized_domain = domain.strip().rstrip(".").casefold()
    if not _DOMAIN_RE.fullmatch(normalized_domain):
        raise AssistantDataError("research gateway returned an invalid domain")
    content_hash = _gateway_text(
        citation.get("content_hash"),
        label="content hash",
        max_bytes=64,
    )
    if content_hash is None or not _SHA256_RE.fullmatch(content_hash):
        raise AssistantDataError("research gateway returned an invalid content hash")
    if not isinstance(redirect_chain_value, Sequence) or isinstance(
        redirect_chain_value, (str, bytes, bytearray)
    ):
        raise AssistantDataError("research gateway returned an invalid redirect chain")
    if len(redirect_chain_value) > 10:
        raise AssistantDataError("research gateway returned too many redirects")
    redirect_chain: list[str] = []
    for redirect in redirect_chain_value:
        redirect_url = _gateway_text(redirect, label="redirect URL", max_bytes=2_048)
        assert redirect_url is not None
        try:
            _validate_public_https_url(redirect_url)
        except ValueError as exc:
            raise AssistantDataError("research gateway returned an invalid redirect URL") from exc
        redirect_chain.append(redirect_url)
    requested_url = _gateway_text(
        requested_url_value,
        label="requested URL",
        max_bytes=2_048,
    )
    assert requested_url is not None
    try:
        _validate_public_https_url(requested_url)
    except ValueError as exc:
        raise AssistantDataError("research gateway returned an invalid requested URL") from exc
    mime_type = _gateway_text(
        content_type or "text/plain",
        label="MIME type",
        max_bytes=127,
    )
    assert mime_type is not None
    normalized_mime = mime_type.split(";", 1)[0].strip().casefold()
    if not _MEDIA_TYPE_RE.fullmatch(normalized_mime):
        raise AssistantDataError("research gateway returned an invalid MIME type")
    content_text = _gateway_text(
        content.get("content_text", content.get("text", content.get("content"))),
        label="content text",
        max_bytes=MAX_RESEARCH_CONTENT_BYTES,
    )
    assert content_text is not None
    _validate_extracted_research_text(content_text, normalized_mime)
    response = {
        "protocol_version": ASSISTANT_PROTOCOL_VERSION,
        "request_id": request_id,
        "requested_url": requested_url,
        "redirect_chain": redirect_chain,
        "citation": {
            "title": _gateway_text(
                citation.get("title"), label="title", max_bytes=1_024, optional=True
            ),
            "canonical_url": canonical_url,
            "source": _gateway_text(citation.get("source"), label="source", max_bytes=256),
            "domain": normalized_domain,
            "snippet": _gateway_text(
                citation.get("snippet", ""),
                label="snippet",
                max_bytes=8_192,
                allow_empty=True,
            )
            or "",
            "publication_date": _gateway_text(
                citation.get("publication_date", citation.get("published_at")),
                label="publication date",
                max_bytes=64,
                optional=True,
            ),
            "retrieval_time": _gateway_text(
                citation.get("retrieved_at", citation.get("retrieval_time")),
                label="retrieval time",
                max_bytes=64,
            ),
            "content_hash": content_hash,
            "trust": "untrusted",
        },
        "content": {
            "text": content_text,
            "mime_type": normalized_mime,
            "trust": "untrusted",
            "prompt_injection_risk": True,
        },
    }
    _reject_public_paths(response)
    if len(_canonical_bytes(response)) > MAX_RESEARCH_RESPONSE_BYTES:
        raise AssistantDataError("research gateway response exceeds the byte limit")
    return response


def _research_error_response(exc: Exception) -> JSONResponse:
    status_code = getattr(exc, "status_code", None)
    error = getattr(exc, "error", None)
    code = getattr(error, "code", getattr(exc, "code", None))
    message = getattr(error, "message", None)
    retryable = getattr(error, "retryable", False)
    if (
        isinstance(status_code, int)
        and not isinstance(status_code, bool)
        and status_code in {400, 429, 502, 503, 504}
        and isinstance(code, str)
        and _IDENTIFIER_RE.fullmatch(code)
        and isinstance(message, str)
        and 0 < len(message.encode("utf-8")) <= 256
    ):
        capability = "research" if code == "research_capability_unavailable" else None
        retry_after = 1 if retryable or status_code == 503 else None
        return _error_response(
            status_code,
            code,
            message,
            capability=capability,
            retry_after_seconds=retry_after,
        )
    return _error_response(502, "research_failed", "research request failed safely")


def _normalize_attachment_validation(value: object) -> ValidatedAttachment:
    if isinstance(value, ValidatedAttachment):
        normalized = value
    elif isinstance(value, Mapping):
        if set(value) - {"media_type", "kind", "extracted_text"}:
            raise AssistantDataError("attachment validator returned unsupported metadata")
        try:
            normalized = ValidatedAttachment(
                media_type=value["media_type"],
                kind=value["kind"],
                extracted_text=value.get("extracted_text"),
            )
        except (KeyError, TypeError) as exc:
            raise AssistantDataError("attachment validator returned invalid metadata") from exc
    else:
        raise AssistantDataError("attachment validator returned invalid metadata")
    media_type = normalized.media_type.strip().casefold() if isinstance(normalized.media_type, str) else ""
    if not _MEDIA_TYPE_RE.fullmatch(media_type):
        raise AssistantDataError("attachment validator returned an invalid media type")
    if not isinstance(normalized.kind, str) or not _IDENTIFIER_RE.fullmatch(normalized.kind):
        raise AssistantDataError("attachment validator returned an invalid kind")
    text = normalized.extracted_text
    if text is not None:
        if not isinstance(text, str) or "\x00" in text:
            raise AssistantDataError("attachment validator returned invalid extracted text")
        if len(text.encode("utf-8")) > MAX_ATTACHMENT_TEXT_BYTES:
            raise AssistantDataError("attachment validator returned oversized extracted text")
    return ValidatedAttachment(media_type=media_type, kind=normalized.kind, extracted_text=text)


def _validate_display_filename(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise ValueError("invalid display filename")
    if value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError("invalid display filename")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("invalid display filename")
    if len(value.encode("utf-8")) > 255:
        raise ValueError("invalid display filename")
    return value


class AssistantTransport:
    """Installable assistant router with explicitly injected capabilities."""

    def __init__(
        self,
        store_path: Path | str,
        *,
        coordinator: AssistantCoordinator | None = None,
        admission: AssistantAdmission | None = None,
        principal_resolver: AssistantPrincipalResolver | None = None,
        research_gateway: ResearchGateway | None = None,
        attachment_validator: AttachmentValidator | None = None,
        clock: Callable[[], str] = _utc_now,
        id_factory: Callable[[], str] | None = None,
        attachment_upload_bytes: int = MAX_ATTACHMENT_UPLOAD_BYTES,
    ) -> None:
        if (
            isinstance(attachment_upload_bytes, bool)
            or not isinstance(attachment_upload_bytes, int)
            or not 1 <= attachment_upload_bytes <= MAX_ATTACHMENT_UPLOAD_BYTES
        ):
            raise ValueError("attachment_upload_bytes is outside the supported range")
        self.store = AssistantStore(store_path, clock=clock, id_factory=id_factory)
        self.coordinator = coordinator
        self.admission = admission
        self.principal_resolver = (
            asgi_peer_principal if principal_resolver is None else principal_resolver
        )
        if not callable(self.principal_resolver):
            raise TypeError("principal_resolver must be callable")
        self.research_gateway = research_gateway
        self.attachment_validator = attachment_validator
        self.attachment_upload_bytes = attachment_upload_bytes
        self._submission_lock = asyncio.Lock()
        self.router = APIRouter(prefix="/assistant", tags=["assistant"])
        self._install_routes()

    def set_coordinator(self, coordinator: AssistantCoordinator | None) -> None:
        self.coordinator = coordinator

    def set_admission(self, admission: AssistantAdmission | None) -> None:
        self.admission = admission

    def set_principal_resolver(
        self,
        resolver: AssistantPrincipalResolver | None,
    ) -> None:
        """Configure the trusted route-side identity source used by admission."""

        resolved = asgi_peer_principal if resolver is None else resolver
        if not callable(resolved):
            raise TypeError("principal_resolver must be callable")
        self.principal_resolver = resolved

    def set_research_gateway(self, research_gateway: ResearchGateway | None) -> None:
        self.research_gateway = research_gateway

    def set_attachment_validator(self, validator: AttachmentValidator | None) -> None:
        self.attachment_validator = validator

    def emit_event(
        self,
        turn_id: str,
        event_type: AssistantEventType | str,
        data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Thread-safe event sink that coordinators may retain after launch."""

        event = self.store.append_event(turn_id, event_type, data)
        normalized_type = AssistantEventType(event["type"])
        if (
            normalized_type in TERMINAL_EVENT_TYPES
            or normalized_type is AssistantEventType.CLARIFICATION_REQUIRED
        ):
            self._release_turn(turn_id)
        return event

    def reconcile_interrupted_turns(self) -> tuple[str, ...]:
        """Project turns orphaned by a prior API process into truthful failure."""

        turn_ids = self.store.nonterminal_turn_ids()
        reconciled = self.store.append_terminal_events(
            {
                turn_id: (
                    AssistantEventType.FAILED,
                    {
                        "code": "runtime_restarted",
                        "message": "assistant execution was interrupted by API restart",
                    },
                )
                for turn_id in turn_ids
            }
        )
        for turn_id in reconciled:
            self._release_turn(turn_id)
        return reconciled

    async def shutdown_active_turns(self, *, deadline_seconds: float) -> tuple[str, ...]:
        """Bound cancellation and prove every active turn durably terminal.

        Returning means stale coordinator publication is fenced by terminal
        store state and admission reservations were released.  Any inability
        to enumerate, project, verify, or release fails closed so the runtime
        can retain its process lock instead of mistaking uncertainty for
        quiescence.
        """

        if (
            isinstance(deadline_seconds, bool)
            or not isinstance(deadline_seconds, (int, float))
            or not 0 < deadline_seconds <= 300
        ):
            raise ValueError("assistant shutdown deadline is outside the bound")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + float(deadline_seconds)
        try:
            turn_ids_value = await _call_capability_bounded(
                self.store.nonterminal_turn_ids,
                timeout_seconds=max(
                    0.001,
                    min(float(deadline_seconds) / 4, 0.5),
                ),
            )
        except Exception as exc:
            raise AssistantTransportError(
                "assistant shutdown could not complete safely"
            ) from exc
        if not isinstance(turn_ids_value, tuple) or not all(
            isinstance(turn_id, str) for turn_id in turn_ids_value
        ):
            raise AssistantTransportError("assistant shutdown could not complete safely")
        turn_ids = turn_ids_value
        if not turn_ids:
            return ()
        projection_reserve = min(
            max(0.001, float(deadline_seconds) * 0.4),
            max(0.001, deadline - loop.time()),
        )
        cancellation_deadline = deadline - projection_reserve
        outcomes: dict[
            str,
            tuple[AssistantEventType, Mapping[str, Any]],
        ] = {}
        for turn_id in turn_ids:
            remaining = cancellation_deadline - loop.time()
            coordinator = self.coordinator
            quiescent = False
            if coordinator is not None and remaining > 0:
                try:
                    await _call_capability_bounded(
                        coordinator.cancel_turn,
                        turn_id,
                        timeout_seconds=max(0.001, remaining),
                    )
                    quiescent = True
                except Exception:
                    pass
            if quiescent:
                outcomes[turn_id] = (
                    AssistantEventType.CANCELED,
                    {"reason": "runtime_shutdown"},
                )
            else:
                outcomes[turn_id] = (
                    AssistantEventType.FAILED,
                    {
                        "code": "shutdown_deadline_exceeded",
                        "message": "assistant execution could not quiesce before shutdown",
                    },
                )
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise AssistantTransportError("assistant shutdown could not complete safely")
        try:
            transitioned_value = await _call_capability_bounded(
                self.store.append_terminal_events,
                outcomes,
                timeout_seconds=max(0.001, remaining * 0.45),
            )
        except Exception as exc:
            raise AssistantTransportError(
                "assistant shutdown could not complete safely"
            ) from exc
        if not isinstance(transitioned_value, tuple) or not all(
            isinstance(turn_id, str) for turn_id in transitioned_value
        ):
            raise AssistantTransportError("assistant shutdown could not complete safely")
        transitioned = transitioned_value
        if len(set(transitioned)) != len(transitioned) or not set(transitioned).issubset(
            turn_ids
        ):
            raise AssistantTransportError("assistant shutdown could not complete safely")

        # A coordinator may have published its own terminal event while its
        # cancel hook completed, so append_terminal_events can truthfully omit
        # it from ``transitioned``.  Re-read the durable state instead of
        # requiring every ID to have been transitioned by this exact call.
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise AssistantTransportError("assistant shutdown could not complete safely")
        try:
            survivors_value = await _call_capability_bounded(
                self.store.nonterminal_turn_ids,
                timeout_seconds=max(0.001, remaining * 0.75),
            )
        except Exception as exc:
            raise AssistantTransportError(
                "assistant shutdown could not complete safely"
            ) from exc
        if not isinstance(survivors_value, tuple) or not all(
            isinstance(turn_id, str) for turn_id in survivors_value
        ):
            raise AssistantTransportError("assistant shutdown could not complete safely")
        if set(turn_ids).intersection(survivors_value):
            raise AssistantTransportError("assistant shutdown could not complete safely")

        release_failed = False
        for index, turn_id in enumerate(turn_ids):
            remaining = deadline - loop.time()
            if remaining <= 0:
                release_failed = True
                break
            try:
                await _call_capability_bounded(
                    self._release_turn,
                    turn_id,
                    timeout_seconds=max(
                        0.001,
                        remaining / (len(turn_ids) - index),
                    ),
                )
            except Exception:
                release_failed = True
        if release_failed:
            raise AssistantTransportError("assistant shutdown could not complete safely")
        return transitioned

    async def _resolve_principal(self, request: Request) -> AssistantPrincipal:
        try:
            principal = await _call_capability(self.principal_resolver, request)
        except Exception as exc:
            raise AssistantTransportError("assistant caller identity is unavailable") from exc
        if not isinstance(principal, AssistantPrincipal):
            raise AssistantTransportError("assistant principal resolver returned invalid data")
        return principal

    async def _bind_turn(
        self,
        request: AssistantTurnRequest,
        principal: AssistantPrincipal,
        turn_id: str,
    ) -> None:
        admission = self.admission
        hook = getattr(admission, "bind_turn", None) if admission is not None else None
        if hook is None:
            return
        if not callable(hook):
            raise AssistantTransportError("assistant admission bind hook is invalid")
        try:
            await _call_capability(hook, request, principal, turn_id)
        except Exception as exc:
            raise AssistantTransportError("assistant admission could not bind the turn") from exc

    async def _release_request(
        self,
        request: AssistantTurnRequest,
        principal: AssistantPrincipal,
    ) -> None:
        admission = self.admission
        hook = getattr(admission, "release_request", None) if admission is not None else None
        if hook is None:
            return
        if not callable(hook):
            raise AssistantTransportError("assistant admission release hook is invalid")
        try:
            await _call_capability(hook, request, principal)
        except Exception as exc:
            raise AssistantTransportError("assistant admission could not release the request") from exc

    def _release_turn(self, turn_id: str) -> None:
        admission = self.admission
        hook = getattr(admission, "release_turn", None) if admission is not None else None
        if hook is None:
            return
        if not callable(hook):
            raise AssistantTransportError("assistant admission release hook is invalid")
        try:
            result = hook(turn_id)
        except Exception as exc:
            raise AssistantTransportError("assistant admission could not release the turn") from exc
        if inspect.isawaitable(result):
            close = getattr(result, "close", None)
            if callable(close):
                close()
            raise AssistantTransportError(
                "assistant admission release_turn must be synchronous"
            )

    async def _admit(
        self,
        request: AssistantTurnRequest,
        principal: AssistantPrincipal,
    ) -> AdmissionDecision:
        if self.admission is None:
            return AdmissionDecision(accepted=True)
        try:
            raw = await _call_capability(self.admission.admit_turn, request, principal)
        except Exception as exc:
            raise AssistantTransportError("assistant admission is unavailable") from exc
        if isinstance(raw, bool):
            return AdmissionDecision(
                accepted=raw,
                retry_after_seconds=None if raw else 1,
            )
        if not isinstance(raw, AdmissionDecision):
            raise AssistantTransportError("assistant admission returned an invalid decision")
        if (
            not isinstance(raw.accepted, bool)
            or not isinstance(raw.status_code, int)
            or isinstance(raw.status_code, bool)
            or raw.status_code not in {429, 503}
            or not _IDENTIFIER_RE.fullmatch(raw.code)
            or not isinstance(raw.message, str)
            or not 0 < len(raw.message.encode("utf-8")) <= 256
            or (
                raw.retry_after_seconds is not None
                and (
                    isinstance(raw.retry_after_seconds, bool)
                    or not isinstance(raw.retry_after_seconds, int)
                    or not 1 <= raw.retry_after_seconds <= 3_600
                )
            )
        ):
            raise AssistantTransportError("assistant admission returned an invalid decision")
        return raw

    def _resolve_attachments(
        self,
        request: AssistantTurnRequest,
    ) -> tuple[CoordinatorAttachment, ...]:
        return tuple(self.store.resolve_attachment(ref) for ref in request.attachments)

    def _fail_turn(self, turn_id: str, code: str) -> None:
        current = self.store.get_turn(turn_id)
        if current is None:
            raise AssistantStoreError("assistant turn disappeared during launch")
        if AssistantEventType(current["events"][-1]["type"]) not in TERMINAL_EVENT_TYPES:
            self.emit_event(
                turn_id,
                AssistantEventType.FAILED,
                {"code": code, "message": "assistant turn could not be launched"},
            )

    def _research_available(self, capability: Literal["search", "read"]) -> bool:
        gateway = self.research_gateway
        if gateway is None:
            return False
        specific = getattr(gateway, f"{capability}_available", None)
        if specific is not None:
            return specific is True
        return getattr(gateway, "available", True) is not False

    def _assistant_search_events_available(self) -> bool:
        """Report only an explicit coordinator-native search-event contract.

        Research search is a separate gateway capability and must never imply
        that assistant turns can publish search events.
        """
        coordinator = self.coordinator
        if coordinator is None:
            return False
        support = getattr(coordinator, "search_events", None)
        return callable(support) or support is True

    def _generated_cad_capability(self) -> dict[str, Any]:
        unavailable = {
            "available": False,
            "configured": False,
            "containment_available": False,
            "experimental": False,
            "opt_in_prefix": None,
            "reason_code": "assistant_not_configured",
            "scope": "project_local_generated_engineering_code",
            "standard_fallback": True,
        }
        coordinator = self.coordinator
        hook = getattr(coordinator, "generated_cad_capability", None)
        if coordinator is None or not callable(hook):
            return unavailable
        try:
            raw = hook()
        except Exception:
            return {**unavailable, "reason_code": "generated_cad_capability_unavailable"}
        if not isinstance(raw, Mapping):
            return {**unavailable, "reason_code": "generated_cad_capability_invalid"}
        booleans = {
            key: raw.get(key)
            for key in (
                "available",
                "configured",
                "containment_available",
                "experimental",
            )
        }
        prefix = raw.get("opt_in_prefix")
        reason = raw.get("reason_code")
        scope = raw.get("scope")
        standard_fallback = raw.get(
            "standard_fallback",
            booleans["experimental"] is False,
        )
        if (
            any(not isinstance(value, bool) for value in booleans.values())
            or not isinstance(standard_fallback, bool)
            or (
                prefix is not None
                and (
                    not isinstance(prefix, str)
                    or not prefix
                    or len(prefix.encode("utf-8")) > 128
                )
            )
            or (reason is not None and (not isinstance(reason, str) or len(reason) > 128))
            or not isinstance(scope, str)
            or not scope
            or len(scope) > 128
        ):
            return {**unavailable, "reason_code": "generated_cad_capability_invalid"}
        available = bool(booleans["available"])
        if available and not (
            booleans["configured"]
            and booleans["containment_available"]
            and reason is None
        ):
            return {**unavailable, "reason_code": "generated_cad_capability_invalid"}
        if standard_fallback and (booleans["experimental"] or prefix is not None):
            return {**unavailable, "reason_code": "generated_cad_capability_invalid"}
        return {
            **booleans,
            "opt_in_prefix": prefix,
            "reason_code": reason,
            "scope": scope,
            "standard_fallback": standard_fallback,
        }

    def _capabilities(self) -> dict[str, Any]:
        coordinator = self.coordinator
        available = coordinator is not None
        return {
            "protocol_version": ASSISTANT_PROTOCOL_VERSION,
            "assistant": {
                "available": available,
                "reason_code": None if available else "assistant_not_configured",
                "display_name": "Engineering assistant",
                "admission_configured": self.admission is not None,
                "modes": ["autopilot", "advanced"],
                "event_types": [event.value for event in AssistantEventType],
                "search_events": self._assistant_search_events_available(),
                "replayable_events": True,
                "cancellation": callable(getattr(coordinator, "cancel_turn", None)),
                "artifact_downloads": callable(
                    getattr(coordinator, "read_artifact", None)
                ),
                "clarification_resume": callable(
                    getattr(coordinator, "resume_clarification", None)
                ),
                # Goal 2's durable assistant-turn ID is not the same object as
                # the product /runs history projection. Never imply that an
                # engineering chat result is Git-recorded without an explicit
                # adapter that provides that binding.
                "history_run_binding": bool(
                    getattr(coordinator, "history_run_binding", False) is True
                ),
                "generated_cad": self._generated_cad_capability(),
            },
            "research": {
                "search": self._research_available("search"),
                "read": self._research_available("read"),
            },
            "attachments": {
                "upload": self.attachment_validator is not None,
                "content_addressed": True,
                "max_count_per_turn": MAX_ATTACHMENTS_PER_TURN,
                "max_upload_bytes": self.attachment_upload_bytes,
            },
            "limits": {
                "message_bytes": MAX_MESSAGE_BYTES,
                "events_per_turn": MAX_EVENTS_PER_TURN,
                "research_results": MAX_RESEARCH_RESULTS,
            },
        }

    def _install_routes(self) -> None:
        @self.router.get("/capabilities")
        async def capabilities() -> JSONResponse:
            return JSONResponse(self._capabilities(), headers={"Cache-Control": "no-store"})

        @self.router.post("/turns")
        async def create_turn(request: Request):
            parsed = await _read_json_request(
                request,
                AssistantTurnRequest,
                MAX_TURN_REQUEST_BYTES,
            )
            if isinstance(parsed, JSONResponse):
                return parsed
            assert isinstance(parsed, AssistantTurnRequest)
            try:
                principal = await self._resolve_principal(request)
            except AssistantTransportError:
                return _error_response(
                    503,
                    "principal_unavailable",
                    "assistant caller identity is unavailable",
                    retry_after_seconds=1,
                )
            async with self._submission_lock:
                try:
                    existing, conflict = await asyncio.to_thread(
                        self.store.lookup_idempotency, parsed
                    )
                except AssistantStoreError:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                if conflict:
                    return _error_response(
                        409,
                        "idempotency_conflict",
                        "idempotency key was reused for another request",
                    )
                if existing is not None:
                    response = _public_turn(existing)
                    response["idempotent_replay"] = True
                    return JSONResponse(
                        response,
                        status_code=202,
                        headers={"Cache-Control": "no-store"},
                    )
                coordinator = self.coordinator
                if coordinator is None:
                    return _error_response(
                        503,
                        "capability_unavailable",
                        "assistant coordinator is unavailable",
                        capability="assistant_turns",
                        retry_after_seconds=1,
                    )
                try:
                    attachments = await asyncio.to_thread(
                        self._resolve_attachments, parsed
                    )
                except AssistantDataError:
                    return _error_response(
                        400,
                        "invalid_attachment_ref",
                        "one or more attachment references are invalid",
                    )
                except AssistantStoreError:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                try:
                    decision = await self._admit(parsed, principal)
                except AssistantTransportError:
                    return _error_response(
                        503,
                        "admission_unavailable",
                        "assistant admission is unavailable",
                        retry_after_seconds=1,
                    )
                if not decision.accepted:
                    return _error_response(
                        decision.status_code,
                        decision.code,
                        decision.message,
                        retry_after_seconds=decision.retry_after_seconds,
                    )
                try:
                    turn, replay = await asyncio.to_thread(
                        self.store.create_turn, parsed
                    )
                except AssistantDataError:
                    try:
                        await self._release_request(parsed, principal)
                    except AssistantTransportError:
                        return _error_response(
                            503,
                            "admission_unavailable",
                            "assistant admission could not release the request",
                            retry_after_seconds=1,
                        )
                    return _error_response(
                        409,
                        "idempotency_conflict",
                        "idempotency key was reused for another request",
                    )
                except AssistantStoreError:
                    try:
                        await self._release_request(parsed, principal)
                    except AssistantTransportError:
                        return _error_response(
                            503,
                            "admission_unavailable",
                            "assistant admission could not release the request",
                            retry_after_seconds=1,
                        )
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                if replay:
                    try:
                        await self._release_request(parsed, principal)
                    except AssistantTransportError:
                        return _error_response(
                            503,
                            "admission_unavailable",
                            "assistant admission could not release the request",
                            retry_after_seconds=1,
                        )
                else:
                    turn_id = turn["turn_id"]

                    bind_failed = False
                    try:
                        await self._bind_turn(parsed, principal, turn_id)
                    except AssistantTransportError:
                        bind_failed = True
                        release_failed = False
                        try:
                            await self._release_request(parsed, principal)
                        except AssistantTransportError:
                            release_failed = True
                        try:
                            self._fail_turn(turn_id, "admission_bind_failed")
                        except (AssistantDataError, AssistantStoreError):
                            return _error_response(
                                503,
                                "assistant_storage_unavailable",
                                "assistant storage is unavailable",
                                retry_after_seconds=1,
                            )
                        except AssistantTransportError:
                            return _error_response(
                                503,
                                "admission_unavailable",
                                "assistant admission could not release the turn",
                                retry_after_seconds=1,
                            )
                        if release_failed:
                            return _error_response(
                                503,
                                "admission_unavailable",
                                "assistant admission could not release the request",
                                retry_after_seconds=1,
                            )

                    def emit(
                        event_type: AssistantEventType | str,
                        data: Mapping[str, Any] | None = None,
                    ) -> dict[str, Any]:
                        return self.emit_event(turn_id, event_type, data)

                    if not bind_failed:
                        coordinator_turn = CoordinatorTurn(
                            turn_id=turn_id,
                            request=parsed,
                            attachments=attachments,
                        )
                        try:
                            await _call_capability_bounded(
                                coordinator.launch_turn,
                                coordinator_turn,
                                emit,
                                timeout_seconds=MAX_COORDINATOR_CONTROL_SECONDS,
                            )
                        except AssistantDataError:
                            try:
                                self._fail_turn(turn_id, "launch_failed")
                            except (AssistantDataError, AssistantStoreError):
                                return _error_response(
                                    503,
                                    "assistant_storage_unavailable",
                                    "assistant storage is unavailable",
                                    retry_after_seconds=1,
                                )
                            except AssistantTransportError:
                                return _error_response(
                                    503,
                                    "admission_unavailable",
                                    "assistant admission could not release the turn",
                                    retry_after_seconds=1,
                                )
                        except AssistantStoreError:
                            return _error_response(
                                503,
                                "assistant_storage_unavailable",
                                "assistant storage is unavailable",
                                retry_after_seconds=1,
                            )
                        except AssistantTransportError:
                            return _error_response(
                                503,
                                "admission_unavailable",
                                "assistant admission could not release the turn",
                                retry_after_seconds=1,
                            )
                        except Exception:
                            try:
                                self._fail_turn(turn_id, "launch_failed")
                            except (AssistantDataError, AssistantStoreError):
                                return _error_response(
                                    503,
                                    "assistant_storage_unavailable",
                                    "assistant storage is unavailable",
                                    retry_after_seconds=1,
                                )
                            except AssistantTransportError:
                                return _error_response(
                                    503,
                                    "admission_unavailable",
                                    "assistant admission could not release the turn",
                                    retry_after_seconds=1,
                                )
                try:
                    current = await asyncio.to_thread(
                        self.store.get_turn, turn["turn_id"]
                    )
                except AssistantStoreError:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                if current is None:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                response = _public_turn(current)
                response["idempotent_replay"] = replay
                return JSONResponse(
                    response,
                    status_code=202,
                    headers={"Cache-Control": "no-store"},
                )

        @self.router.get("/turns/{turn_id}")
        async def get_turn(turn_id: str):
            try:
                turn = await asyncio.to_thread(self.store.get_turn, turn_id)
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            if turn is None:
                return _error_response(404, "turn_not_found", "assistant turn was not found")
            return JSONResponse(_public_turn(turn), headers={"Cache-Control": "no-store"})

        @self.router.post("/turns/{turn_id}/clarifications")
        async def resume_clarification(turn_id: str, request: Request):
            parsed = await _read_json_request(
                request,
                AssistantClarificationRequest,
                MAX_CLARIFICATION_REQUEST_BYTES,
            )
            if isinstance(parsed, JSONResponse):
                return parsed
            assert isinstance(parsed, AssistantClarificationRequest)
            try:
                principal = await self._resolve_principal(request)
            except AssistantTransportError:
                return _error_response(
                    503,
                    "principal_unavailable",
                    "assistant caller identity is unavailable",
                    retry_after_seconds=1,
                )

            async with self._submission_lock:
                try:
                    turn = await asyncio.to_thread(self.store.get_turn, turn_id)
                except AssistantStoreError:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                if turn is None:
                    return _error_response(
                        404,
                        "turn_not_found",
                        "assistant turn was not found",
                    )

                idempotency_scope, request_fingerprint = _clarification_idempotency(
                    turn_id,
                    parsed,
                )
                replay, conflict = _clarification_replay(
                    turn,
                    idempotency_scope=idempotency_scope,
                    request_fingerprint=request_fingerprint,
                )
                if conflict:
                    return _error_response(
                        409,
                        "idempotency_conflict",
                        "idempotency key was reused for another clarification answer",
                    )
                if replay:
                    response = _public_turn(turn)
                    response["idempotent_replay"] = True
                    return JSONResponse(
                        response,
                        status_code=202,
                        headers={"Cache-Control": "no-store"},
                    )
                if turn["status"] != AssistantEventType.CLARIFICATION_REQUIRED.value:
                    return _error_response(
                        409,
                        "turn_not_awaiting_clarification",
                        "assistant turn is not awaiting clarification",
                    )
                if parsed.clarification_id not in _advertised_clarification_ids(turn):
                    return _error_response(
                        409,
                        "clarification_not_available",
                        "clarification is not available for this turn",
                    )
                coordinator = self.coordinator
                resume = getattr(coordinator, "resume_clarification", None)
                if not callable(resume):
                    return _error_response(
                        503,
                        "capability_unavailable",
                        "assistant clarification resume is unavailable",
                        capability="assistant_clarification",
                        retry_after_seconds=1,
                    )
                try:
                    original_request = AssistantTurnRequest.model_validate(turn["request"])
                except ValidationError:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                try:
                    decision = await self._admit(original_request, principal)
                except AssistantTransportError:
                    return _error_response(
                        503,
                        "admission_unavailable",
                        "assistant admission is unavailable",
                        retry_after_seconds=1,
                    )
                if not decision.accepted:
                    return _error_response(
                        decision.status_code,
                        decision.code,
                        decision.message,
                        retry_after_seconds=decision.retry_after_seconds,
                    )
                try:
                    await self._bind_turn(original_request, principal, turn_id)
                except AssistantTransportError:
                    try:
                        await self._release_request(original_request, principal)
                    except AssistantTransportError:
                        pass
                    return _error_response(
                        503,
                        "admission_unavailable",
                        "assistant admission could not bind the turn",
                        retry_after_seconds=1,
                    )

                def invoke_resume() -> object:
                    return resume(
                        turn_id,
                        parsed.clarification_id,
                        parsed.answer,
                        idempotency_scope=idempotency_scope,
                        request_fingerprint=request_fingerprint,
                    )

                try:
                    await _call_capability_bounded(
                        invoke_resume,
                        timeout_seconds=MAX_COORDINATOR_CONTROL_SECONDS,
                    )
                except Exception:
                    try:
                        self._release_turn(turn_id)
                    except AssistantTransportError:
                        return _error_response(
                            503,
                            "admission_unavailable",
                            "assistant admission could not release the turn",
                            retry_after_seconds=1,
                        )
                    return _error_response(
                        503,
                        "clarification_resume_unavailable",
                        "assistant clarification could not be resumed",
                        retry_after_seconds=1,
                    )
                try:
                    current = await asyncio.to_thread(self.store.get_turn, turn_id)
                except AssistantStoreError:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                if current is None:
                    return _error_response(
                        503,
                        "assistant_storage_unavailable",
                        "assistant storage is unavailable",
                        retry_after_seconds=1,
                    )
                claimed, claim_conflict = _clarification_replay(
                    current,
                    idempotency_scope=idempotency_scope,
                    request_fingerprint=request_fingerprint,
                )
                if not claimed or claim_conflict:
                    try:
                        self._release_turn(turn_id)
                    except AssistantTransportError:
                        pass
                    return _error_response(
                        503,
                        "clarification_resume_unavailable",
                        "assistant clarification could not be resumed",
                        retry_after_seconds=1,
                    )
                response = _public_turn(current)
                response["idempotent_replay"] = False
                return JSONResponse(
                    response,
                    status_code=202,
                    headers={"Cache-Control": "no-store"},
                )

        @self.router.get(
            "/turns/{turn_id}/artifacts/{artifact_id}/sha256/{content_hash}"
        )
        async def get_turn_artifact(
            turn_id: str,
            artifact_id: str,
            content_hash: str,
        ):
            if (
                not _IDENTIFIER_RE.fullmatch(turn_id)
                or not _IDENTIFIER_RE.fullmatch(artifact_id)
                or not _SHA256_RE.fullmatch(content_hash)
            ):
                return _error_response(
                    404,
                    "artifact_not_found",
                    "assistant artifact was not found",
                )
            try:
                turn = await asyncio.to_thread(self.store.get_turn, turn_id)
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            if turn is None:
                return _error_response(
                    404,
                    "artifact_not_found",
                    "assistant artifact was not found",
                )
            reader = getattr(self.coordinator, "read_artifact", None)
            if not callable(reader):
                return _error_response(
                    503,
                    "capability_unavailable",
                    "assistant artifact downloads are unavailable",
                    capability="assistant_artifact_downloads",
                    retry_after_seconds=1,
                )
            try:
                value = await _call_capability_bounded(
                    reader,
                    turn_id,
                    artifact_id,
                    content_hash,
                    timeout_seconds=MAX_COORDINATOR_CONTROL_SECONDS,
                )
            except (KeyError, LookupError, ValueError):
                return _error_response(
                    404,
                    "artifact_not_found",
                    "assistant artifact was not found",
                )
            except TimeoutError:
                return _error_response(
                    503,
                    "artifact_unavailable",
                    "assistant artifact download is temporarily unavailable",
                    retry_after_seconds=1,
                )
            except Exception:
                return _error_response(
                    409,
                    "artifact_integrity_failed",
                    "assistant artifact failed integrity verification",
                )
            if (
                not isinstance(value, AssistantArtifactDownload)
                or value.artifact_id != artifact_id
                or value.sha256 != content_hash
            ):
                return _error_response(
                    409,
                    "artifact_integrity_failed",
                    "assistant artifact failed integrity verification",
                )
            filename = f"{artifact_id}.{value.kind}"
            return Response(
                content=value.content,
                media_type=value.media_type,
                headers={
                    "Cache-Control": "private, max-age=31536000, immutable",
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    "ETag": f'"sha256-{value.sha256}"',
                    "X-Content-Type-Options": "nosniff",
                    "X-Lattice-Artifact-Generation": value.generation,
                },
            )

        @self.router.get("/turns/{turn_id}/events")
        async def get_events(turn_id: str, request: Request):
            after_text = request.query_params.get("after")
            if len(request.query_params.getlist("after")) > 1:
                return _error_response(400, "invalid_replay_cursor", "replay cursor is invalid")
            after = 0
            if after_text is not None:
                if not after_text.isascii() or not after_text.isdecimal() or len(after_text) > 8:
                    return _error_response(
                        400,
                        "invalid_replay_cursor",
                        "replay cursor is invalid",
                    )
                after = int(after_text)
                if after > MAX_EVENTS_PER_TURN:
                    return _error_response(
                        400,
                        "invalid_replay_cursor",
                        "replay cursor is invalid",
                    )
            last_event_ids = request.headers.getlist("last-event-id")
            if len(last_event_ids) > 1:
                return _error_response(
                    400,
                    "invalid_replay_cursor",
                    "Last-Event-ID is invalid for this turn",
                )
            last_event_id = last_event_ids[0] if last_event_ids else None
            if last_event_id:
                if len(last_event_id) > 256:
                    return _error_response(
                        400,
                        "invalid_replay_cursor",
                        "Last-Event-ID is invalid for this turn",
                    )
                if last_event_id.isascii() and last_event_id.isdecimal():
                    if len(last_event_id) > 8:
                        return _error_response(
                            400,
                            "invalid_replay_cursor",
                            "Last-Event-ID is invalid for this turn",
                        )
                    header_after = int(last_event_id)
                else:
                    prefix = f"{turn_id}:"
                    suffix = last_event_id.removeprefix(prefix)
                    if (
                        not last_event_id.startswith(prefix)
                        or len(suffix) != 8
                        or not suffix.isdecimal()
                    ):
                        return _error_response(
                            400,
                            "invalid_replay_cursor",
                            "Last-Event-ID is invalid for this turn",
                        )
                    header_after = int(suffix)
                if header_after > MAX_EVENTS_PER_TURN:
                    return _error_response(
                        400,
                        "invalid_replay_cursor",
                        "Last-Event-ID is invalid for this turn",
                    )
                if after_text is not None and header_after != after:
                    return _error_response(
                        400,
                        "invalid_replay_cursor",
                        "replay cursors disagree",
                    )
                after = header_after
            try:
                initial_turn = await asyncio.to_thread(self.store.get_turn, turn_id)
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            if initial_turn is None:
                return _error_response(404, "turn_not_found", "assistant turn was not found")

            async def replay_events():
                cursor = after
                while True:
                    try:
                        turn = await asyncio.to_thread(self.store.get_turn, turn_id)
                    except AssistantStoreError:
                        # Headers may already be committed. Close safely; reconnecting
                        # will receive the stable bounded storage envelope.
                        return
                    if turn is None:
                        return
                    pending = turn["events"][cursor:]
                    for event in pending:
                        data = _canonical_bytes(event).decode("utf-8")
                        yield (
                            f"id: {event['event_id']}\n"
                            f"event: {event['type']}\n"
                            f"data: {data}\n\n"
                        )
                        cursor = event["sequence"]
                    latest_type = AssistantEventType(turn["events"][-1]["type"])
                    if latest_type in TERMINAL_EVENT_TYPES and cursor >= len(turn["events"]):
                        return
                    await asyncio.sleep(0.05)

            return StreamingResponse(
                replay_events(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-store",
                    "X-Accel-Buffering": "no",
                },
            )

        @self.router.post("/turns/{turn_id}/cancel")
        async def cancel_turn(turn_id: str):
            try:
                turn = await asyncio.to_thread(self.store.get_turn, turn_id)
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            if turn is None:
                return _error_response(404, "turn_not_found", "assistant turn was not found")
            if AssistantEventType(turn["events"][-1]["type"]) in TERMINAL_EVENT_TYPES:
                return JSONResponse(_public_turn(turn), headers={"Cache-Control": "no-store"})
            coordinator = self.coordinator
            if coordinator is None:
                return _error_response(
                    503,
                    "capability_unavailable",
                    "assistant coordinator is unavailable",
                    capability="assistant_cancellation",
                    retry_after_seconds=1,
                )
            try:
                await _call_capability_bounded(
                    coordinator.cancel_turn,
                    turn_id,
                    timeout_seconds=MAX_COORDINATOR_CONTROL_SECONDS,
                )
            except AssistantDataError:
                return _error_response(
                    503,
                    "cancellation_unavailable",
                    "assistant cancellation is unavailable",
                    retry_after_seconds=1,
                )
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            except AssistantTransportError:
                return _error_response(
                    503,
                    "admission_unavailable",
                    "assistant admission could not release the turn",
                    retry_after_seconds=1,
                )
            except Exception:
                return _error_response(
                    503,
                    "cancellation_unavailable",
                    "assistant cancellation is unavailable",
                    retry_after_seconds=1,
                )
            try:
                current = await asyncio.to_thread(self.store.get_turn, turn_id)
                if current is None:
                    raise AssistantStoreError("assistant turn disappeared during cancellation")
                if AssistantEventType(current["events"][-1]["type"]) not in TERMINAL_EVENT_TYPES:
                    await asyncio.to_thread(
                        self.emit_event,
                        turn_id,
                        AssistantEventType.CANCELED,
                        {"reason": "client_request"},
                    )
                current = await asyncio.to_thread(self.store.get_turn, turn_id)
            except AssistantDataError:
                current = await asyncio.to_thread(self.store.get_turn, turn_id)
            except AssistantTransportError:
                return _error_response(
                    503,
                    "admission_unavailable",
                    "assistant admission could not release the turn",
                    retry_after_seconds=1,
                )
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            if current is None:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            return JSONResponse(_public_turn(current), headers={"Cache-Control": "no-store"})

        @self.router.post("/search")
        async def search(request: Request):
            parsed = await _read_json_request(
                request,
                ResearchSearchRequest,
                MAX_RESEARCH_REQUEST_BYTES,
            )
            if isinstance(parsed, JSONResponse):
                return parsed
            assert isinstance(parsed, ResearchSearchRequest)
            gateway = self.research_gateway
            if not self._research_available("search"):
                return _error_response(
                    503,
                    "capability_unavailable",
                    "research search is unavailable",
                    capability="research_search",
                    retry_after_seconds=1,
                )
            try:
                raw = await _call_capability(
                    gateway.search,
                    parsed.query,
                    parsed.count,
                    tuple(parsed.domain_filters),
                    parsed.recency,
                    parsed.request_id,
                )
                response = _normalize_search_response(
                    raw,
                    parsed.request_id,
                    tuple(parsed.domain_filters),
                )
            except Exception as exc:
                return _research_error_response(exc)
            return JSONResponse(response, headers={"Cache-Control": "no-store"})

        @self.router.post("/read")
        async def read(request: Request):
            parsed = await _read_json_request(
                request,
                ResearchReadRequest,
                MAX_RESEARCH_REQUEST_BYTES,
            )
            if isinstance(parsed, JSONResponse):
                return parsed
            assert isinstance(parsed, ResearchReadRequest)
            gateway = self.research_gateway
            if not self._research_available("read"):
                return _error_response(
                    503,
                    "capability_unavailable",
                    "research reader is unavailable",
                    capability="research_read",
                    retry_after_seconds=1,
                )
            try:
                raw = await _call_capability(
                    gateway.read, parsed.url, parsed.request_id
                )
                response = _normalize_read_response(raw, parsed.request_id)
            except Exception as exc:
                return _research_error_response(exc)
            return JSONResponse(response, headers={"Cache-Control": "no-store"})

        @self.router.post("/attachments")
        async def upload_attachment(request: Request):
            filenames = request.query_params.getlist("filename")
            if len(filenames) != 1:
                return _error_response(
                    400,
                    "invalid_request",
                    "exactly one display filename is required",
                )
            try:
                filename = _validate_display_filename(filenames[0])
            except ValueError:
                return _error_response(
                    400,
                    "invalid_request",
                    "display filename is invalid",
                )
            validator = self.attachment_validator
            if validator is None:
                return _error_response(
                    503,
                    "capability_unavailable",
                    "attachment upload is unavailable",
                    capability="attachment_upload",
                    retry_after_seconds=1,
                )
            content_type_header = request.headers.get("content-type")
            content_type = None
            if content_type_header is not None:
                if len(content_type_header) > 256:
                    return _error_response(400, "invalid_request", "attachment headers are invalid")
                content_type = content_type_header.split(";", 1)[0].strip().casefold() or None
            try:
                content = await _read_bounded_body(request, self.attachment_upload_bytes)
            except OverflowError:
                return _error_response(
                    413,
                    "attachment_too_large",
                    "attachment exceeds the upload byte limit",
                )
            except ValueError:
                return _error_response(400, "invalid_request", "attachment body is invalid")
            if not content:
                return _error_response(400, "invalid_request", "attachment body must be nonempty")
            try:
                validated = _normalize_attachment_validation(
                    await _call_capability(
                        validator,
                        filename,
                        content_type,
                        content,
                    )
                )
            except AssistantAttachmentRejected:
                return _error_response(
                    400,
                    "attachment_rejected",
                    "attachment rejected by upload policy",
                )
            except Exception:
                return _error_response(
                    400,
                    "attachment_rejected",
                    "attachment rejected by upload policy",
                )
            try:
                metadata, deduplicated = await asyncio.to_thread(
                    self.store.put_attachment,
                    content=content,
                    validation=validated,
                )
            except AssistantAttachmentConflict:
                return _error_response(
                    409,
                    "attachment_metadata_conflict",
                    "attachment bytes already have different validated metadata",
                )
            except AssistantStoreError:
                return _error_response(
                    503,
                    "assistant_storage_unavailable",
                    "assistant storage is unavailable",
                    retry_after_seconds=1,
                )
            ref = AttachmentRef(
                attachment_id=metadata["sha256"],
                sha256=metadata["sha256"],
                display_filename=filename,
                media_type=metadata["media_type"],
                size_bytes=metadata["size_bytes"],
                kind=metadata["kind"],
            )
            return JSONResponse(
                {
                    "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                    **ref.model_dump(mode="json"),
                    "deduplicated": deduplicated,
                },
                status_code=201,
                headers={"Cache-Control": "no-store"},
            )


def create_assistant_router(
    store_path: Path | str,
    **kwargs: Any,
) -> APIRouter:
    """Convenience factory for applications that only need an ``APIRouter``."""

    return AssistantTransport(store_path, **kwargs).router
