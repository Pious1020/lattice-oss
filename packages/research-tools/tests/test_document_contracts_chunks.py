from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from research_tools.document_chunks import (
    chunk_pages,
    citation_for_chunk,
    extraction_sha256,
    normalize_page_text,
    sha256_text,
    validate_citation,
)
from research_tools.document_contracts import (
    DOCUMENT_NORMALIZATION_VERSION,
    AcquisitionProvenance,
    DocumentLimits,
    DocumentPage,
    DocumentPermissions,
    DocumentRequest,
    DocumentSourceIdentity,
    DocumentSourceKind,
    DocumentUsage,
    LocalAttachmentSource,
    MimeEvidence,
    NetworkPermission,
    OCRRecord,
    OCRStatus,
    PageTextSource,
    ParsedDocument,
    ParserIdentity,
    RemoteDocumentSource,
)


def _document(text: str = "alpha beta gamma") -> ParsedDocument:
    raw_digest = hashlib.sha256(b"raw fixture bytes").hexdigest()
    page = DocumentPage(
        1,
        text,
        sha256_text(text),
        PageTextSource.EMBEDDED,
        OCRRecord(OCRStatus.NOT_NEEDED),
    )
    limits = DocumentLimits(chunk_chars=256, chunk_overlap_chars=32)
    chunks = chunk_pages((page,), document_sha256=raw_digest, limits=limits)
    provenance = AcquisitionProvenance(
        DocumentSourceIdentity(
            DocumentSourceKind.REMOTE,
            requested_url="https://docs.example/source.pdf",
            final_url="https://cdn.example/source.pdf",
        ),
        raw_digest,
        len(b"raw fixture bytes"),
        "application/pdf",
        "2026-07-18T12:00:00Z",
        MimeEvidence("application/pdf", ".pdf", None, None, 0, "pdf_magic_and_mime"),
    )
    return ParsedDocument(
        provenance,
        extraction_sha256((page,)),
        DOCUMENT_NORMALIZATION_VERSION,
        ParserIdentity("pypdf", "6.14.2"),
        1,
        (page,),
        chunks,
    )


def test_slots_usage_validates_and_merges() -> None:
    assert DocumentUsage(fetched_bytes=4).merged(DocumentUsage(parser_attempts=1)) == DocumentUsage(
        fetched_bytes=4,
        parser_attempts=1,
    )
    with pytest.raises(ValueError, match="non-negative"):
        DocumentUsage(fetched_bytes=-1)


@pytest.mark.parametrize(
    "name", ["../paper.pdf", "dir/paper.pdf", r"dir\paper.pdf", ".", "..", "bad\nname.pdf"]
)
def test_local_attachment_display_name_must_be_a_leaf(name: str) -> None:
    content = b"%PDF-1.4\n%%EOF\n"
    with pytest.raises(ValueError, match="leaf"):
        LocalAttachmentSource(
            "attachment-1",
            "opaque-owner-capability",
            name,
            hashlib.sha256(content).hexdigest(),
            content,
        )


def test_attachment_owner_token_is_opaque_in_repr() -> None:
    content = b"%PDF-1.4\n%%EOF\n"
    source = LocalAttachmentSource(
        "attachment-1",
        "do-not-disclose-owner-token",
        "paper.pdf",
        hashlib.sha256(content).hexdigest(),
        content,
    )
    assert "do-not-disclose-owner-token" not in repr(source)
    assert repr(content) not in repr(source)


def test_request_rejects_stringly_typed_permissions_and_ocr_mode() -> None:
    with pytest.raises(TypeError, match="network permission"):
        DocumentPermissions(network="denied")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="ocr_mode"):
        DocumentRequest(
            "document-op",
            RemoteDocumentSource("https://docs.example/paper.pdf"),
            DocumentPermissions(network=NetworkPermission.EXPLICIT_PUBLIC_HTTPS),
            ocr_mode="never",  # type: ignore[arg-type]
        )


def test_normalization_is_conservative_and_deterministic() -> None:
    decomposed = "\nCafe\u0301-\r\n  ordered text  \r\n\r\n"
    assert normalize_page_text(decomposed) == "Caf\u00e9-\n  ordered text"
    assert normalize_page_text(normalize_page_text(decomposed)) == "Caf\u00e9-\n  ordered text"


def test_raw_extraction_chunk_and_excerpt_hashes_are_distinct_identities() -> None:
    document = _document()
    citation = citation_for_chunk(document, document.chunks[0].chunk_id, excerpt_chars=5)

    assert document.provenance.document_sha256 != document.extraction_sha256
    assert document.extraction_sha256 != document.chunks[0].chunk_sha256
    assert citation.excerpt_sha256 == sha256_text("alpha")
    assert document.pages[0].text[citation.excerpt_start : citation.excerpt_end] == "alpha"
    validate_citation(document, citation)


def test_citation_rejects_substring_and_source_laundering() -> None:
    document = _document()
    citation = citation_for_chunk(document, document.chunks[0].chunk_id, excerpt_chars=5)
    other_source = replace(
        document.provenance.source,
        requested_url="https://other.example/same-bytes.pdf",
    )

    with pytest.raises(ValueError, match="source identity"):
        validate_citation(document, replace(citation, source=other_source))
    with pytest.raises(ValueError, match="excerpt_sha256"):
        replace(citation, extracted_excerpt="wrong")


def test_chunk_identity_rejects_offset_laundering() -> None:
    document = _document()
    chunk = document.chunks[0]
    with pytest.raises(ValueError, match="chunk_sha256"):
        replace(chunk, char_start=1, char_end=len(chunk.text) + 1)
