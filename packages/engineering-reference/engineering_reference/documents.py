"""Read pinned local PDFs through the repository's page-bound document service."""

from __future__ import annotations

from research_tools.document_acquisition import SafeDocumentAcquirer
from research_tools.document_contracts import (
    DocumentLimits,
    DocumentOutcomeStatus,
    DocumentRequest,
    LocalAttachmentSource,
    OCRMode,
    ParsedDocument,
)
from research_tools.document_parser import PypdfDocumentParser
from research_tools.document_service import DocumentService

from .runner import LocalOfflineBoundedRunner, SingleOperatorGovernor, python_executable
from .vendor import VendoredSource

_PYPDF_VERSION = "6.14.2"


class VendoredDocumentReadError(RuntimeError):
    """A hash-verified local PDF did not produce a usable physical-page document."""


def document_service() -> DocumentService:
    return DocumentService(
        SafeDocumentAcquirer(),
        PypdfDocumentParser(
            LocalOfflineBoundedRunner(),
            python_executable=python_executable(),
            parser_version=_PYPDF_VERSION,
        ),
        SingleOperatorGovernor(),
    )


def read_vendored_document(
    source: VendoredSource,
    *,
    service: DocumentService | None = None,
) -> ParsedDocument:
    """Read one verified excerpt without flattening away its physical pages."""

    reader = service if service is not None else document_service()
    request = DocumentRequest(
        operation_id=f"engineering-reference-{source.pin.source_id}",
        source=LocalAttachmentSource(
            attachment_id=f"engineering-reference-{source.pin.source_id}",
            owner_token="engineering-reference-offline-build",
            display_name=source.pin.vendored_file,
            expected_sha256=source.verified_sha256,
            content=source.content,
        ),
        limits=DocumentLimits(
            max_download_bytes=16 * 1024 * 1024,
            max_pages=8,
            max_total_chars=500_000,
            max_chunks=512,
            chunk_chars=1_600,
            chunk_overlap_chars=160,
        ),
        ocr_mode=OCRMode.NEVER,
    )
    outcome = reader.read(request)
    if outcome.status not in {DocumentOutcomeStatus.COMPLETE, DocumentOutcomeStatus.PARTIAL}:
        issues = "; ".join(f"{item.code.value}: {item.message}" for item in outcome.issues)
        raise VendoredDocumentReadError(
            f"{source.pin.source_id} could not be page-bound by DocumentService: {issues}"
        )
    if outcome.document is None:
        raise VendoredDocumentReadError(
            f"{source.pin.source_id} produced no parsed document"
        )
    if outcome.document.provenance.document_sha256 != source.verified_sha256:
        raise VendoredDocumentReadError(
            f"{source.pin.source_id} parsed document hash differs from its source pin"
        )
    return outcome.document


__all__ = [
    "VendoredDocumentReadError",
    "document_service",
    "read_vendored_document",
]
