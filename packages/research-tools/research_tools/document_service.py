"""Capability and read seam for bounded untrusted PDF documents."""

from __future__ import annotations

import time
from typing import Protocol

from .document_acquisition import (
    CancellationToken,
    DocumentAcquisitionFailure,
    SafeDocumentAcquirer,
)
from .document_contracts import (
    DocumentCapabilities,
    DocumentIssue,
    DocumentIssueCode,
    DocumentLimits,
    DocumentOutcome,
    DocumentOutcomeStatus,
    DocumentRequest,
    DocumentSourceKind,
    DocumentStage,
    DocumentUsage,
    LocalAttachmentSource,
    RemoteDocumentSource,
)
from .document_parser import PypdfDocumentParser


class DocumentOperationReservation(Protocol):
    """A governor-owned reservation held across acquisition and parsing."""

    def __enter__(self) -> None: ...

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> bool | None: ...


class DocumentOperationGovernor(Protocol):
    """Admission governor that reserves capacity before bytes or parser work."""

    @property
    def operational(self) -> bool: ...

    @property
    def backend(self) -> str: ...

    def reserve(
        self,
        operation_id: str,
        *,
        source_kind: DocumentSourceKind,
        deadline: float,
    ) -> DocumentOperationReservation: ...


class DocumentReservationFailure(RuntimeError):
    """Typed capacity/admission failure raised before acquisition begins."""

    def __init__(self, issue: DocumentIssue) -> None:
        super().__init__(issue.message)
        self.issue = issue


_UNAVAILABLE_CODES = frozenset(
    {
        DocumentIssueCode.HTTP_STATUS,
        DocumentIssueCode.HTML_LANDING_PAGE,
        DocumentIssueCode.NOT_PDF,
        DocumentIssueCode.PARSER_UNAVAILABLE,
        DocumentIssueCode.RESOURCE_LIMIT,
    }
)


def _status_for_issue(issue: DocumentIssue) -> DocumentOutcomeStatus:
    if issue.code is DocumentIssueCode.CANCELED:
        return DocumentOutcomeStatus.CANCELED
    if issue.code in _UNAVAILABLE_CODES:
        return DocumentOutcomeStatus.UNAVAILABLE
    return DocumentOutcomeStatus.FAILED


class DocumentService:
    """Reserve, acquire, parse, and clean up one document under one deadline."""

    def __init__(
        self,
        acquirer: SafeDocumentAcquirer,
        parser: PypdfDocumentParser,
        governor: DocumentOperationGovernor,
        *,
        monotonic=time.monotonic,
    ) -> None:
        if not callable(getattr(acquirer, "acquire_remote", None)):
            raise TypeError("a document acquirer is required")
        if not callable(getattr(acquirer, "stage_local", None)):
            raise TypeError("a local document acquirer is required")
        if not callable(getattr(parser, "parse", None)):
            raise TypeError("a document parser is required")
        if not callable(getattr(governor, "reserve", None)):
            raise TypeError("a document operation governor is required")
        if not callable(monotonic):
            raise TypeError("monotonic clock must be callable")
        self._acquirer = acquirer
        self._parser = parser
        self._governor = governor
        self._monotonic = monotonic

    def capabilities(self) -> DocumentCapabilities:
        governor_operational = getattr(self._governor, "operational", False) is True
        governor_backend = getattr(self._governor, "backend", None)
        if not isinstance(governor_backend, str) or not governor_backend:
            governor_backend = None
        parser_operational = self._parser.available
        remote_operational = getattr(self._acquirer, "remote_available", False) is True
        limitations = [
            "Only public HTTPS remote acquisition and ownership-bound local bytes are accepted.",
            "No external transmission, remote OCR, embedded-file extraction, or PDF action execution.",
            "No local OCR backend is configured; image-only pages are reported without invented text.",
        ]
        if not governor_operational:
            limitations.append("The document operation governor is not operational.")
        if not self._parser.configured:
            limitations.append("The exact supported pypdf dependency is not configured.")
        if not self._parser.runner_operational:
            limitations.append(
                "The bounded, network-denied child-process runner is not operational."
            )
        return DocumentCapabilities(
            document_read_operational=governor_operational and parser_operational,
            operation_governor_configured=True,
            operation_governor_operational=governor_operational,
            operation_governor_backend=governor_backend,
            remote_acquisition_configured=True,
            remote_acquisition_operational=remote_operational,
            local_attachment_acquisition_operational=True,
            bounded_process_runner_configured=True,
            bounded_process_runner_operational=self._parser.runner_operational,
            bounded_process_runner_backend=self._parser.runner_backend,
            pdf_parser_dependency_configured=self._parser.configured,
            pdf_parser_operational=parser_operational,
            configured_parser=self._parser.identity,
            optional_fallbacks=self._parser.optional_fallbacks,
            ocr=False,
            ocr_backends=(),
            default_limits=DocumentLimits(),
            limitations=tuple(limitations),
        )

    def read(
        self,
        request: DocumentRequest,
        *,
        cancel: CancellationToken | None = None,
        deadline: float | None = None,
    ) -> DocumentOutcome:
        if not isinstance(request, DocumentRequest):
            raise TypeError("request must be a DocumentRequest")
        now = self._monotonic()
        if deadline is not None and (
            isinstance(deadline, bool) or not isinstance(deadline, (int, float))
        ):
            issue = DocumentIssue(
                DocumentIssueCode.INVALID_REQUEST,
                DocumentStage.ADMISSION,
                "Document deadline must be an absolute monotonic timestamp.",
            )
            return DocumentOutcome(
                request.operation_id,
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                DocumentUsage(),
            )
        effective_deadline = now + request.limits.total_timeout_seconds
        if deadline is not None:
            effective_deadline = min(effective_deadline, float(deadline))
        if cancel is not None and cancel.is_cancelled():
            issue = DocumentIssue(
                DocumentIssueCode.CANCELED,
                DocumentStage.ADMISSION,
                "Document operation was canceled.",
            )
            return DocumentOutcome(
                request.operation_id,
                DocumentOutcomeStatus.CANCELED,
                None,
                (issue,),
                DocumentUsage(),
            )
        if effective_deadline <= now:
            issue = DocumentIssue(
                DocumentIssueCode.DEADLINE_EXCEEDED,
                DocumentStage.ADMISSION,
                "Document operation exceeded its absolute deadline.",
                True,
            )
            return DocumentOutcome(
                request.operation_id,
                DocumentOutcomeStatus.FAILED,
                None,
                (issue,),
                DocumentUsage(),
            )
        if not self._parser.available:
            issue = DocumentIssue(
                DocumentIssueCode.PARSER_UNAVAILABLE,
                DocumentStage.PARSE,
                (
                    "The exact supported pypdf dependency is unavailable."
                    if not self._parser.configured
                    else "The bounded, network-denied PDF parser runner is unavailable."
                ),
            )
            return DocumentOutcome(
                request.operation_id,
                DocumentOutcomeStatus.UNAVAILABLE,
                None,
                (issue,),
                DocumentUsage(),
            )
        if getattr(self._governor, "operational", False) is not True:
            issue = DocumentIssue(
                DocumentIssueCode.RESOURCE_LIMIT,
                DocumentStage.ADMISSION,
                "Document operation capacity is unavailable.",
                True,
            )
            return DocumentOutcome(
                request.operation_id,
                DocumentOutcomeStatus.UNAVAILABLE,
                None,
                (issue,),
                DocumentUsage(),
            )

        source_kind = (
            DocumentSourceKind.REMOTE
            if isinstance(request.source, RemoteDocumentSource)
            else DocumentSourceKind.LOCAL_ATTACHMENT
        )
        try:
            reservation = self._governor.reserve(
                request.operation_id,
                source_kind=source_kind,
                deadline=effective_deadline,
            )
            with reservation:
                if isinstance(request.source, RemoteDocumentSource):
                    handle = self._acquirer.acquire_remote(
                        request.source,
                        request.limits,
                        cancel=cancel,
                        deadline=effective_deadline,
                    )
                elif isinstance(request.source, LocalAttachmentSource):
                    handle = self._acquirer.stage_local(
                        request.source,
                        request.limits,
                        cancel=cancel,
                        deadline=effective_deadline,
                    )
                else:  # pragma: no cover - DocumentRequest enforces the tagged union
                    raise TypeError("unsupported document source")
                with handle:
                    parsed = self._parser.parse(
                        handle.path,
                        handle.provenance,
                        request.limits,
                        ocr_mode=request.ocr_mode,
                        cancel=cancel,
                        deadline=effective_deadline,
                    )
                    usage = handle.usage.merged(parsed.usage)
                    return DocumentOutcome(
                        request.operation_id,
                        parsed.status,
                        parsed.document,
                        parsed.issues,
                        usage,
                    )
        except DocumentAcquisitionFailure as failure:
            return DocumentOutcome(
                request.operation_id,
                _status_for_issue(failure.issue),
                None,
                (failure.issue,),
                failure.usage,
            )
        except DocumentReservationFailure as failure:
            return DocumentOutcome(
                request.operation_id,
                _status_for_issue(failure.issue),
                None,
                (failure.issue,),
                DocumentUsage(),
            )


__all__ = [
    "DocumentOperationGovernor",
    "DocumentOperationReservation",
    "DocumentReservationFailure",
    "DocumentService",
]
