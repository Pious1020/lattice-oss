"""Versioned, bounded contracts for local and remote research documents.

The contracts deliberately keep byte identity, extracted-text identity, and
page/chunk/excerpt identity separate.  Retrieved or attached content is always
untrusted evidence; none of these records grants it instruction authority.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any, Literal


DOCUMENT_PARSE_POLICY_VERSION = "lattice.document-parse/v1"
DOCUMENT_NORMALIZATION_VERSION = "lattice.document-normalization/nfc-lines-v1"
DOCUMENT_CHUNK_POLICY_VERSION = "lattice.document-chunks/page-window-v1"

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,159}\Z")


class DocumentOutcomeStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    CANCELED = "canceled"


class DocumentSourceKind(StrEnum):
    REMOTE = "remote"
    LOCAL_ATTACHMENT = "local_attachment"


class NetworkPermission(StrEnum):
    DENIED = "denied"
    EXPLICIT_PUBLIC_HTTPS = "explicit_public_https"


class ExternalTransmissionPermission(StrEnum):
    DENIED = "denied"


class RemoteOCRPermission(StrEnum):
    DENIED = "denied"


class OCRMode(StrEnum):
    NEVER = "never"
    IF_AVAILABLE = "if_available"
    REQUIRED = "required"


class OCRStatus(StrEnum):
    NOT_REQUESTED = "not_requested"
    NOT_NEEDED = "not_needed"
    UNAVAILABLE = "unavailable"
    USED = "used"
    FAILED = "failed"


class PageTextSource(StrEnum):
    EMBEDDED = "embedded"
    OCR = "ocr"
    NONE = "none"


class DocumentStage(StrEnum):
    ADMISSION = "admission"
    DNS = "dns"
    CONNECT = "connect"
    REDIRECT = "redirect"
    DOWNLOAD = "download"
    MIME = "mime"
    PARSE = "parse"
    OCR = "ocr"
    CHUNK = "chunk"


class DocumentIssueCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    PERMISSION_DENIED = "permission_denied"
    ATTACHMENT_HASH_MISMATCH = "attachment_hash_mismatch"
    UNSAFE_URL = "unsafe_url"
    DNS_FAILURE = "dns_failure"
    DNS_REBINDING = "dns_rebinding"
    TLS_FAILURE = "tls_failure"
    CONNECT_TIMEOUT = "connect_timeout"
    READ_TIMEOUT = "read_timeout"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    REDIRECT_LIMIT = "redirect_limit"
    REDIRECT_LOOP = "redirect_loop"
    INVALID_REDIRECT = "invalid_redirect"
    HTTP_STATUS = "http_status"
    TOO_LARGE = "too_large"
    UNSUPPORTED_CONTENT_ENCODING = "unsupported_content_encoding"
    MIME_MISMATCH = "mime_mismatch"
    HTML_LANDING_PAGE = "html_landing_page"
    NOT_PDF = "not_pdf"
    TEMPORARY_STORAGE_FAILURE = "temporary_storage_failure"
    PARSER_UNAVAILABLE = "parser_unavailable"
    PASSWORD_PROTECTED = "password_protected"
    MALFORMED = "malformed"
    TRUNCATED = "truncated"
    PAGE_LIMIT = "page_limit"
    OBJECT_LIMIT = "object_limit"
    OUTPUT_LIMIT = "output_limit"
    RESOURCE_LIMIT = "resource_limit"
    PARSER_TIMEOUT = "parser_timeout"
    PARSER_FAILED = "parser_failed"
    PAGE_PARSE_FAILED = "page_parse_failed"
    NO_TEXT = "no_text"
    OCR_UNAVAILABLE = "ocr_unavailable"
    OCR_FAILED = "ocr_failed"
    CANCELED = "canceled"


def _require_identifier(value: str, *, field_name: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field_name} is invalid")


def _require_sha256(value: str, *, field_name: str) -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 digest")


def _require_bounded_text(
    value: str | None,
    *,
    field_name: str,
    maximum: int,
    allow_none: bool = False,
) -> None:
    if value is None and allow_none:
        return
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > maximum:
        raise ValueError(f"{field_name} is invalid or too large")
    if "\x00" in value:
        raise ValueError(f"{field_name} contains a forbidden NUL")


@dataclass(frozen=True, slots=True)
class DocumentLimits:
    """Operational defaults constrained by non-configurable hard ceilings."""

    max_download_bytes: int = 16 * 1024 * 1024
    max_redirects: int = 5
    max_dns_addresses: int = 8
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 10.0
    total_timeout_seconds: float = 30.0
    max_pages: int = 128
    max_objects: int = 100_000
    max_page_chars: int = 100_000
    max_total_chars: int = 1_000_000
    max_chunks: int = 1_024
    chunk_chars: int = 1_600
    chunk_overlap_chars: int = 160
    parser_wall_seconds: float = 20.0
    parser_cpu_seconds: int = 10
    parser_memory_bytes: int = 512 * 1024 * 1024
    parser_output_bytes: int = 8 * 1024 * 1024
    parser_open_files: int = 32
    parser_process_count: int = 1

    def __post_init__(self) -> None:
        integer_ceilings = {
            "max_download_bytes": 32 * 1024 * 1024,
            "max_redirects": 10,
            "max_dns_addresses": 16,
            "max_pages": 500,
            "max_objects": 250_000,
            "max_page_chars": 250_000,
            "max_total_chars": 4_000_000,
            "max_chunks": 4_096,
            "chunk_chars": 4_000,
            "chunk_overlap_chars": 1_000,
            "parser_cpu_seconds": 30,
            "parser_memory_bytes": 1024 * 1024 * 1024,
            "parser_output_bytes": 16 * 1024 * 1024,
            "parser_open_files": 64,
            "parser_process_count": 4,
        }
        for name, ceiling in integer_ceilings.items():
            value = getattr(self, name)
            minimum = 0 if name in {"max_redirects", "chunk_overlap_chars"} else 1
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < minimum
                or value > ceiling
            ):
                raise ValueError(f"{name} is outside its hard bound")
        float_ceilings = {
            "connect_timeout_seconds": 10.0,
            "read_timeout_seconds": 20.0,
            "total_timeout_seconds": 60.0,
            "parser_wall_seconds": 60.0,
        }
        for name, ceiling in float_ceilings.items():
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 < float(value) <= ceiling
            ):
                raise ValueError(f"{name} is outside its hard bound")
        if self.chunk_chars < 256:
            raise ValueError("chunk_chars is below its useful minimum")
        if self.chunk_overlap_chars >= self.chunk_chars:
            raise ValueError("chunk_overlap_chars must be smaller than chunk_chars")
        if self.max_page_chars > self.max_total_chars:
            raise ValueError("max_page_chars cannot exceed max_total_chars")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class DocumentPermissions:
    """Permissions consumed by this service; external transmission is unsupported."""

    network: NetworkPermission = NetworkPermission.DENIED
    external_transmission: ExternalTransmissionPermission = ExternalTransmissionPermission.DENIED
    remote_ocr: RemoteOCRPermission = RemoteOCRPermission.DENIED

    def __post_init__(self) -> None:
        if not isinstance(self.network, NetworkPermission):
            raise TypeError("network permission must be explicitly typed")
        if not isinstance(self.external_transmission, ExternalTransmissionPermission):
            raise TypeError("external transmission permission must be explicitly typed")
        if not isinstance(self.remote_ocr, RemoteOCRPermission):
            raise TypeError("remote OCR permission must be explicitly typed")


@dataclass(frozen=True, slots=True)
class RemoteDocumentSource:
    url: str
    discovery_result_id: str | None = None
    landing_url: str | None = None
    title_hint: str | None = None

    def __post_init__(self) -> None:
        _require_bounded_text(self.url, field_name="remote URL", maximum=2_048)
        if self.discovery_result_id is not None:
            _require_identifier(self.discovery_result_id, field_name="discovery_result_id")
        _require_bounded_text(
            self.landing_url,
            field_name="landing_url",
            maximum=2_048,
            allow_none=True,
        )
        _require_bounded_text(
            self.title_hint,
            field_name="title_hint",
            maximum=500,
            allow_none=True,
        )


@dataclass(frozen=True, slots=True)
class LocalAttachmentSource:
    """Owned attachment bytes; paths are intentionally absent from the contract."""

    attachment_id: str
    owner_token: str = field(repr=False)
    display_name: str
    expected_sha256: str
    content: bytes = field(repr=False)
    media_type: str = "application/pdf"

    def __post_init__(self) -> None:
        _require_identifier(self.attachment_id, field_name="attachment_id")
        _require_bounded_text(self.owner_token, field_name="owner_token", maximum=512)
        _require_bounded_text(self.display_name, field_name="display_name", maximum=255)
        if (
            self.display_name in {".", ".."}
            or "/" in self.display_name
            or "\\" in self.display_name
            or any(ord(character) < 32 or ord(character) == 127 for character in self.display_name)
        ):
            raise ValueError("display_name must be a control-free leaf name")
        _require_sha256(self.expected_sha256, field_name="expected_sha256")
        if not isinstance(self.content, bytes):
            raise TypeError("local attachment content must be immutable bytes")
        _require_bounded_text(self.media_type, field_name="media_type", maximum=120)


DocumentSource = RemoteDocumentSource | LocalAttachmentSource


@dataclass(frozen=True, slots=True)
class DocumentRequest:
    operation_id: str
    source: DocumentSource
    permissions: DocumentPermissions = field(default_factory=DocumentPermissions)
    limits: DocumentLimits = field(default_factory=DocumentLimits)
    ocr_mode: OCRMode = OCRMode.IF_AVAILABLE

    def __post_init__(self) -> None:
        _require_identifier(self.operation_id, field_name="operation_id")
        if not isinstance(self.source, (RemoteDocumentSource, LocalAttachmentSource)):
            raise TypeError("source must be a tagged document source")
        if not isinstance(self.permissions, DocumentPermissions):
            raise TypeError("permissions must be DocumentPermissions")
        if not isinstance(self.limits, DocumentLimits):
            raise TypeError("limits must be DocumentLimits")
        if not isinstance(self.ocr_mode, OCRMode):
            raise TypeError("ocr_mode must be explicitly typed")
        if isinstance(self.source, RemoteDocumentSource):
            if self.permissions.network is not NetworkPermission.EXPLICIT_PUBLIC_HTTPS:
                raise ValueError("remote documents require explicit public-HTTPS permission")
        elif self.permissions.network is not NetworkPermission.DENIED:
            raise ValueError("local attachment parsing structurally denies network access")
        if self.permissions.external_transmission is not ExternalTransmissionPermission.DENIED:
            raise ValueError("document parsing never authorizes external transmission")
        if self.permissions.remote_ocr is not RemoteOCRPermission.DENIED:
            raise ValueError("document parsing never authorizes remote OCR")


@dataclass(frozen=True, slots=True)
class DocumentIssue:
    code: DocumentIssueCode
    stage: DocumentStage
    message: str
    retryable: bool = False
    page_number: int | None = None

    def __post_init__(self) -> None:
        _require_bounded_text(self.message, field_name="issue message", maximum=500)
        if self.page_number is not None and (
            isinstance(self.page_number, bool)
            or not isinstance(self.page_number, int)
            or self.page_number < 1
        ):
            raise ValueError("issue page_number must be one-based")

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["code"] = self.code.value
        value["stage"] = self.stage.value
        return value


@dataclass(frozen=True, slots=True)
class RedirectHop:
    url: str
    connected_ip: str
    resolved_addresses_sha256: str

    def __post_init__(self) -> None:
        _require_bounded_text(self.url, field_name="redirect hop URL", maximum=2_048)
        _require_bounded_text(self.connected_ip, field_name="connected_ip", maximum=64)
        _require_sha256(
            self.resolved_addresses_sha256,
            field_name="resolved_addresses_sha256",
        )


@dataclass(frozen=True, slots=True)
class MimeEvidence:
    declared_media_type: str | None
    url_suffix: str | None
    disposition_filename: str | None
    disposition_suffix: str | None
    pdf_magic_offset: int | None
    decision: str
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in (
            "declared_media_type",
            "url_suffix",
            "disposition_filename",
            "disposition_suffix",
        ):
            _require_bounded_text(
                getattr(self, name),
                field_name=name,
                maximum=255,
                allow_none=True,
            )
        if self.pdf_magic_offset is not None and not 0 <= self.pdf_magic_offset <= 1_023:
            raise ValueError("pdf_magic_offset must be within the first 1024 bytes")
        _require_bounded_text(self.decision, field_name="MIME decision", maximum=80)
        if len(self.warnings) > 8:
            raise ValueError("MIME warnings exceed their bound")
        for warning in self.warnings:
            _require_bounded_text(warning, field_name="MIME warning", maximum=200)


@dataclass(frozen=True, slots=True)
class DocumentSourceIdentity:
    kind: DocumentSourceKind
    requested_url: str | None = None
    final_url: str | None = None
    landing_url: str | None = None
    discovery_result_id: str | None = None
    attachment_id: str | None = None
    display_name: str | None = None

    def __post_init__(self) -> None:
        for name, maximum in (
            ("requested_url", 2_048),
            ("final_url", 2_048),
            ("landing_url", 2_048),
            ("display_name", 255),
        ):
            _require_bounded_text(
                getattr(self, name),
                field_name=name,
                maximum=maximum,
                allow_none=True,
            )
        if self.discovery_result_id is not None:
            _require_identifier(self.discovery_result_id, field_name="discovery_result_id")
        if self.attachment_id is not None:
            _require_identifier(self.attachment_id, field_name="attachment_id")
        if self.kind is DocumentSourceKind.REMOTE:
            if (
                self.requested_url is None
                or self.final_url is None
                or self.attachment_id is not None
            ):
                raise ValueError("remote source identity is incomplete")
        elif (
            self.attachment_id is None
            or self.requested_url is not None
            or self.final_url is not None
        ):
            raise ValueError("local attachment identity is incomplete")

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["kind"] = self.kind.value
        return {key: item for key, item in value.items() if item is not None}


@dataclass(frozen=True, slots=True)
class AcquisitionProvenance:
    source: DocumentSourceIdentity
    document_sha256: str
    size_bytes: int
    detected_media_type: str
    retrieval_time: str | None
    mime: MimeEvidence
    redirect_hops: tuple[RedirectHop, ...] = ()

    def __post_init__(self) -> None:
        _require_sha256(self.document_sha256, field_name="document_sha256")
        if (
            isinstance(self.size_bytes, bool)
            or not isinstance(self.size_bytes, int)
            or self.size_bytes < 1
        ):
            raise ValueError("size_bytes is invalid")
        _require_bounded_text(
            self.detected_media_type,
            field_name="detected_media_type",
            maximum=120,
        )
        _require_bounded_text(
            self.retrieval_time,
            field_name="retrieval_time",
            maximum=160,
            allow_none=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.to_dict(),
            "document_sha256": self.document_sha256,
            "size_bytes": self.size_bytes,
            "detected_media_type": self.detected_media_type,
            "retrieval_time": self.retrieval_time,
            "mime": asdict(self.mime),
            "redirect_hops": [asdict(hop) for hop in self.redirect_hops],
        }


@dataclass(frozen=True, slots=True)
class ParserIdentity:
    name: str
    version: str
    policy_version: str = DOCUMENT_PARSE_POLICY_VERSION

    def __post_init__(self) -> None:
        _require_bounded_text(self.name, field_name="parser name", maximum=80)
        _require_bounded_text(self.version, field_name="parser version", maximum=80)
        _require_bounded_text(self.policy_version, field_name="parser policy", maximum=120)


@dataclass(frozen=True, slots=True)
class OCRRecord:
    status: OCRStatus
    engine: str | None = None
    version: str | None = None
    language: str | None = None
    mean_confidence: float | None = None
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("engine", "version", "language"):
            _require_bounded_text(
                getattr(self, name),
                field_name=f"OCR {name}",
                maximum=80,
                allow_none=True,
            )
        if self.mean_confidence is not None and not 0 <= self.mean_confidence <= 1:
            raise ValueError("OCR confidence must be between zero and one")
        if self.status is not OCRStatus.USED and self.mean_confidence is not None:
            raise ValueError("OCR confidence is valid only when OCR was used")
        if len(self.limitations) > 8:
            raise ValueError("OCR limitations exceed their bound")


@dataclass(frozen=True, slots=True)
class DocumentPage:
    page_number: int
    text: str
    text_sha256: str
    text_source: PageTextSource
    ocr: OCRRecord
    page_label: str | None = None
    image_count: int = 0
    issues: tuple[DocumentIssue, ...] = ()

    def __post_init__(self) -> None:
        if (
            isinstance(self.page_number, bool)
            or not isinstance(self.page_number, int)
            or self.page_number < 1
        ):
            raise ValueError("page_number must be one-based")
        if not isinstance(self.text, str) or "\x00" in self.text:
            raise ValueError("page text is invalid")
        _require_sha256(self.text_sha256, field_name="page text_sha256")
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.text_sha256:
            raise ValueError("page text_sha256 does not match page text")
        _require_bounded_text(
            self.page_label,
            field_name="page_label",
            maximum=80,
            allow_none=True,
        )
        if (
            isinstance(self.image_count, bool)
            or not isinstance(self.image_count, int)
            or self.image_count < 0
        ):
            raise ValueError("image_count is invalid")
        if bool(self.text) != (self.text_source is not PageTextSource.NONE):
            raise ValueError("page text_source does not match page text")


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    chunk_id: str
    chunk_sha256: str
    document_sha256: str
    page_start: int
    page_end: int
    char_start: int
    char_end: int
    text: str
    text_sha256: str
    policy_version: str = DOCUMENT_CHUNK_POLICY_VERSION

    def __post_init__(self) -> None:
        _require_identifier(self.chunk_id, field_name="chunk_id")
        for name in ("chunk_sha256", "document_sha256", "text_sha256"):
            _require_sha256(getattr(self, name), field_name=name)
        if self.page_start < 1 or self.page_end != self.page_start:
            raise ValueError("chunks must address exactly one one-based page")
        if self.char_start < 0 or self.char_end <= self.char_start:
            raise ValueError("chunk offsets are invalid")
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("chunk text must be non-empty")
        if self.char_end - self.char_start != len(self.text):
            raise ValueError("chunk offsets do not span its exact text")
        if hashlib.sha256(self.text.encode("utf-8")).hexdigest() != self.text_sha256:
            raise ValueError("chunk text_sha256 does not match chunk text")
        identity = {
            "document_sha256": self.document_sha256,
            "page": self.page_start,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "text_sha256": self.text_sha256,
            "policy_version": self.policy_version,
        }
        expected_chunk_sha256 = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if self.chunk_sha256 != expected_chunk_sha256:
            raise ValueError("chunk_sha256 does not match chunk identity")
        _require_bounded_text(self.policy_version, field_name="chunk policy", maximum=120)


@dataclass(frozen=True, slots=True)
class DocumentCitation:
    citation_id: str
    source: DocumentSourceIdentity
    document_sha256: str
    extraction_sha256: str
    parser: ParserIdentity
    page_number: int
    page_text_sha256: str
    chunk_id: str
    chunk_sha256: str
    excerpt_start: int
    excerpt_end: int
    extracted_excerpt: str
    excerpt_sha256: str
    retrieval_time: str | None
    ocr_status: OCRStatus
    trust: Literal["untrusted"] = "untrusted"

    def __post_init__(self) -> None:
        _require_identifier(self.citation_id, field_name="citation_id")
        _require_identifier(self.chunk_id, field_name="chunk_id")
        for name in (
            "document_sha256",
            "extraction_sha256",
            "page_text_sha256",
            "chunk_sha256",
            "excerpt_sha256",
        ):
            _require_sha256(getattr(self, name), field_name=name)
        if self.page_number < 1 or self.excerpt_start < 0 or self.excerpt_end <= self.excerpt_start:
            raise ValueError("citation page or excerpt offsets are invalid")
        if not isinstance(self.extracted_excerpt, str) or not self.extracted_excerpt:
            raise ValueError("citation excerpt must be non-empty")
        if self.excerpt_end - self.excerpt_start != len(self.extracted_excerpt):
            raise ValueError("citation offsets do not span its exact excerpt")
        if (
            hashlib.sha256(self.extracted_excerpt.encode("utf-8")).hexdigest()
            != self.excerpt_sha256
        ):
            raise ValueError("citation excerpt_sha256 does not match its excerpt")
        if self.trust != "untrusted":
            raise ValueError("document citations are always untrusted evidence")
        _require_bounded_text(
            self.retrieval_time,
            field_name="retrieval_time",
            maximum=160,
            allow_none=True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "source": self.source.to_dict(),
            "parser": asdict(self.parser),
            "ocr_status": self.ocr_status.value,
        }


@dataclass(frozen=True, slots=True)
class DocumentUsage:
    fetched_bytes: int = 0
    redirect_count: int = 0
    parser_attempts: int = 0
    parser_wall_ms: int = 0
    pages_attempted: int = 0
    pages_parsed: int = 0
    pages_with_text: int = 0
    pages_without_text: int = 0
    ocr_pages: int = 0
    extracted_chars: int = 0
    chunk_count: int = 0

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("document usage values must be non-negative integers")

    def merged(self, other: DocumentUsage) -> DocumentUsage:
        return DocumentUsage(
            **{
                name: getattr(self, name) + getattr(other, name)
                for name in self.__dataclass_fields__
            }
        )

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    provenance: AcquisitionProvenance
    extraction_sha256: str
    normalization_version: str
    parser: ParserIdentity
    page_count: int
    pages: tuple[DocumentPage, ...]
    chunks: tuple[DocumentChunk, ...]
    title: str | None = None
    security_flags: tuple[str, ...] = ()
    issues: tuple[DocumentIssue, ...] = ()
    trust: Literal["untrusted"] = "untrusted"

    def __post_init__(self) -> None:
        _require_sha256(self.extraction_sha256, field_name="extraction_sha256")
        _require_bounded_text(
            self.normalization_version,
            field_name="normalization_version",
            maximum=120,
        )
        if self.page_count != len(self.pages) or self.page_count < 1:
            raise ValueError("page_count does not match parsed pages")
        if tuple(page.page_number for page in self.pages) != tuple(range(1, self.page_count + 1)):
            raise ValueError("document pages are not contiguous and one-based")
        extraction_payload = {
            "normalization_version": self.normalization_version,
            "pages": [
                {
                    "page_number": page.page_number,
                    "text_sha256": page.text_sha256,
                    "text_source": page.text_source.value,
                }
                for page in self.pages
            ],
        }
        expected_extraction_sha256 = hashlib.sha256(
            json.dumps(extraction_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if self.extraction_sha256 != expected_extraction_sha256:
            raise ValueError("extraction_sha256 does not match canonical pages")
        if any(chunk.document_sha256 != self.provenance.document_sha256 for chunk in self.chunks):
            raise ValueError("chunk belongs to a different document")
        for chunk in self.chunks:
            if chunk.page_start > self.page_count:
                raise ValueError("chunk page is outside the document")
            page = self.pages[chunk.page_start - 1]
            if page.text[chunk.char_start : chunk.char_end] != chunk.text:
                raise ValueError("chunk is not an exact canonical page substring")
        _require_bounded_text(self.title, field_name="document title", maximum=500, allow_none=True)
        if len(self.security_flags) > 16:
            raise ValueError("security flags exceed their bound")
        if self.trust != "untrusted":
            raise ValueError("parsed documents are always untrusted evidence")

    def to_dict(self) -> dict[str, Any]:
        return {
            "provenance": self.provenance.to_dict(),
            "extraction_sha256": self.extraction_sha256,
            "normalization_version": self.normalization_version,
            "parser": asdict(self.parser),
            "page_count": self.page_count,
            "pages": [asdict(page) for page in self.pages],
            "chunks": [asdict(chunk) for chunk in self.chunks],
            "title": self.title,
            "security_flags": list(self.security_flags),
            "issues": [issue.to_dict() for issue in self.issues],
            "trust": self.trust,
        }


@dataclass(frozen=True, slots=True)
class DocumentOutcome:
    operation_id: str
    status: DocumentOutcomeStatus
    document: ParsedDocument | None
    issues: tuple[DocumentIssue, ...]
    usage: DocumentUsage

    def __post_init__(self) -> None:
        _require_identifier(self.operation_id, field_name="operation_id")
        if self.status is DocumentOutcomeStatus.COMPLETE and self.document is None:
            raise ValueError("complete document outcome requires a document")
        if self.status is DocumentOutcomeStatus.PARTIAL and self.document is None:
            raise ValueError("partial document outcome requires a document")
        if len(self.issues) > 512:
            raise ValueError("document outcome issues exceed their bound")

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": self.operation_id,
            "status": self.status.value,
            "document": self.document.to_dict() if self.document is not None else None,
            "issues": [issue.to_dict() for issue in self.issues],
            "usage": self.usage.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class DocumentCapabilities:
    document_read_operational: bool
    operation_governor_configured: bool
    operation_governor_operational: bool
    operation_governor_backend: str | None
    remote_acquisition_configured: bool
    remote_acquisition_operational: bool
    local_attachment_acquisition_operational: bool
    bounded_process_runner_configured: bool
    bounded_process_runner_operational: bool
    bounded_process_runner_backend: str | None
    pdf_parser_dependency_configured: bool
    pdf_parser_operational: bool
    configured_parser: ParserIdentity | None
    optional_fallbacks: tuple[str, ...]
    ocr: bool
    ocr_backends: tuple[str, ...]
    default_limits: DocumentLimits
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_read_operational": self.document_read_operational,
            "operation_governor_configured": self.operation_governor_configured,
            "operation_governor_operational": self.operation_governor_operational,
            "operation_governor_backend": self.operation_governor_backend,
            "remote_acquisition_configured": self.remote_acquisition_configured,
            "remote_acquisition_operational": self.remote_acquisition_operational,
            "local_attachment_acquisition_operational": (
                self.local_attachment_acquisition_operational
            ),
            "bounded_process_runner_configured": self.bounded_process_runner_configured,
            "bounded_process_runner_operational": self.bounded_process_runner_operational,
            "bounded_process_runner_backend": self.bounded_process_runner_backend,
            "pdf_parser_dependency_configured": self.pdf_parser_dependency_configured,
            "pdf_parser_operational": self.pdf_parser_operational,
            "configured_parser": (
                asdict(self.configured_parser) if self.configured_parser is not None else None
            ),
            "optional_fallbacks": list(self.optional_fallbacks),
            "ocr": self.ocr,
            "ocr_backends": list(self.ocr_backends),
            "default_limits": self.default_limits.to_dict(),
            "limitations": list(self.limitations),
        }


__all__ = [
    "AcquisitionProvenance",
    "DOCUMENT_CHUNK_POLICY_VERSION",
    "DOCUMENT_NORMALIZATION_VERSION",
    "DOCUMENT_PARSE_POLICY_VERSION",
    "DocumentCapabilities",
    "DocumentChunk",
    "DocumentCitation",
    "DocumentIssue",
    "DocumentIssueCode",
    "DocumentLimits",
    "DocumentOutcome",
    "DocumentOutcomeStatus",
    "DocumentPage",
    "DocumentPermissions",
    "DocumentRequest",
    "DocumentSourceIdentity",
    "DocumentSourceKind",
    "DocumentStage",
    "DocumentUsage",
    "ExternalTransmissionPermission",
    "LocalAttachmentSource",
    "MimeEvidence",
    "NetworkPermission",
    "OCRMode",
    "OCRRecord",
    "OCRStatus",
    "PageTextSource",
    "ParsedDocument",
    "ParserIdentity",
    "RedirectHop",
    "RemoteDocumentSource",
    "RemoteOCRPermission",
]
