"""Conservative page normalization, deterministic chunks, and exact citations."""

from __future__ import annotations

import hashlib
import json
import unicodedata

from .document_contracts import (
    DOCUMENT_CHUNK_POLICY_VERSION,
    DOCUMENT_NORMALIZATION_VERSION,
    DocumentChunk,
    DocumentCitation,
    DocumentLimits,
    DocumentPage,
    ParsedDocument,
)


class DocumentChunkLimitError(ValueError):
    """The deterministic page chunk policy exceeded its admitted output count."""


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_page_text(value: str) -> str:
    """Normalize representation without dehyphenating, reordering, or folding meaning."""

    if not isinstance(value, str):
        raise TypeError("page text must be a string")
    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    value = unicodedata.normalize("NFC", value)
    lines = [line.rstrip(" \t") for line in value.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def extraction_sha256(pages: tuple[DocumentPage, ...]) -> str:
    payload = {
        "normalization_version": DOCUMENT_NORMALIZATION_VERSION,
        "pages": [
            {
                "page_number": page.page_number,
                "text_sha256": page.text_sha256,
                "text_source": page.text_source.value,
            }
            for page in pages
        ],
    }
    wire = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(wire).hexdigest()


def _chunk_end(text: str, start: int, maximum: int) -> int:
    hard_end = min(len(text), start + maximum)
    if hard_end == len(text):
        return hard_end
    minimum_break = start + maximum // 2
    candidates = [
        text.rfind("\n", minimum_break, hard_end),
        text.rfind(". ", minimum_break, hard_end),
        text.rfind(" ", minimum_break, hard_end),
    ]
    boundary = max(candidates)
    if boundary < minimum_break:
        return hard_end
    if text.startswith(". ", boundary):
        return boundary + 1
    return boundary


def chunk_pages(
    pages: tuple[DocumentPage, ...],
    *,
    document_sha256: str,
    limits: DocumentLimits,
) -> tuple[DocumentChunk, ...]:
    """Create stable chunks that never cross a physical PDF page boundary."""

    chunks: list[DocumentChunk] = []
    for page in pages:
        text = page.text
        if not text:
            continue
        start = 0
        while start < len(text):
            end = _chunk_end(text, start, limits.chunk_chars)
            while start < end and text[start].isspace():
                start += 1
            while end > start and text[end - 1].isspace():
                end -= 1
            if end <= start:
                break
            chunk_text = text[start:end]
            text_digest = sha256_text(chunk_text)
            identity = {
                "document_sha256": document_sha256,
                "page": page.page_number,
                "char_start": start,
                "char_end": end,
                "text_sha256": text_digest,
                "policy_version": DOCUMENT_CHUNK_POLICY_VERSION,
            }
            wire = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
            chunk_digest = hashlib.sha256(wire).hexdigest()
            chunks.append(
                DocumentChunk(
                    chunk_id=f"chunk-{chunk_digest[:24]}",
                    chunk_sha256=chunk_digest,
                    document_sha256=document_sha256,
                    page_start=page.page_number,
                    page_end=page.page_number,
                    char_start=start,
                    char_end=end,
                    text=chunk_text,
                    text_sha256=text_digest,
                )
            )
            if len(chunks) > limits.max_chunks:
                raise DocumentChunkLimitError("document chunk count exceeded its bound")
            if end >= len(text):
                break
            next_start = max(start + 1, end - limits.chunk_overlap_chars)
            start = next_start
    return tuple(chunks)


def citation_for_chunk(
    document: ParsedDocument,
    chunk_id: str,
    *,
    excerpt_start: int = 0,
    excerpt_chars: int = 500,
) -> DocumentCitation:
    """Create a citation only after verifying exact page/chunk substring offsets."""

    if (
        isinstance(excerpt_chars, bool)
        or not isinstance(excerpt_chars, int)
        or not 1 <= excerpt_chars <= 1_000
    ):
        raise ValueError("excerpt_chars is outside its bound")
    chunk = next((item for item in document.chunks if item.chunk_id == chunk_id), None)
    if chunk is None:
        raise ValueError("unknown document chunk")
    if isinstance(excerpt_start, bool) or not isinstance(excerpt_start, int) or excerpt_start < 0:
        raise ValueError("excerpt_start is invalid")
    if excerpt_start >= len(chunk.text):
        raise ValueError("excerpt_start is outside the chunk")
    page = document.pages[chunk.page_start - 1]
    if page.text[chunk.char_start : chunk.char_end] != chunk.text:
        raise ValueError("chunk no longer matches canonical page text")
    local_end = min(len(chunk.text), excerpt_start + excerpt_chars)
    excerpt = chunk.text[excerpt_start:local_end]
    absolute_start = chunk.char_start + excerpt_start
    absolute_end = chunk.char_start + local_end
    if page.text[absolute_start:absolute_end] != excerpt:
        raise ValueError("citation excerpt does not match canonical page text")
    excerpt_digest = sha256_text(excerpt)
    citation_wire = json.dumps(
        {
            "document_sha256": document.provenance.document_sha256,
            "extraction_sha256": document.extraction_sha256,
            "page": page.page_number,
            "page_text_sha256": page.text_sha256,
            "chunk_sha256": chunk.chunk_sha256,
            "excerpt_start": absolute_start,
            "excerpt_end": absolute_end,
            "excerpt_sha256": excerpt_digest,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    citation_digest = hashlib.sha256(citation_wire).hexdigest()
    return DocumentCitation(
        citation_id=f"cite-{citation_digest[:24]}",
        source=document.provenance.source,
        document_sha256=document.provenance.document_sha256,
        extraction_sha256=document.extraction_sha256,
        parser=document.parser,
        page_number=page.page_number,
        page_text_sha256=page.text_sha256,
        chunk_id=chunk.chunk_id,
        chunk_sha256=chunk.chunk_sha256,
        excerpt_start=absolute_start,
        excerpt_end=absolute_end,
        extracted_excerpt=excerpt,
        excerpt_sha256=excerpt_digest,
        retrieval_time=document.provenance.retrieval_time,
        ocr_status=page.ocr.status,
    )


def validate_citation(document: ParsedDocument, citation: DocumentCitation) -> None:
    """Reject citation laundering or offsets detached from admitted document text."""

    if citation.document_sha256 != document.provenance.document_sha256:
        raise ValueError("citation document hash does not match")
    if citation.source != document.provenance.source:
        raise ValueError("citation source identity does not match")
    if citation.extraction_sha256 != document.extraction_sha256:
        raise ValueError("citation extraction hash does not match")
    if citation.parser != document.parser:
        raise ValueError("citation parser identity does not match")
    if not 1 <= citation.page_number <= document.page_count:
        raise ValueError("citation page is outside the document")
    page = document.pages[citation.page_number - 1]
    if citation.page_text_sha256 != page.text_sha256:
        raise ValueError("citation page hash does not match")
    chunk = next((item for item in document.chunks if item.chunk_id == citation.chunk_id), None)
    if chunk is None or chunk.chunk_sha256 != citation.chunk_sha256:
        raise ValueError("citation chunk is not admitted")
    if chunk.page_start != citation.page_number:
        raise ValueError("citation chunk belongs to a different page")
    if page.text[chunk.char_start : chunk.char_end] != chunk.text:
        raise ValueError("citation chunk is not an exact canonical page substring")
    if not chunk.char_start <= citation.excerpt_start < citation.excerpt_end <= chunk.char_end:
        raise ValueError("citation excerpt offsets escape the chunk")
    excerpt = page.text[citation.excerpt_start : citation.excerpt_end]
    if excerpt != citation.extracted_excerpt or sha256_text(excerpt) != citation.excerpt_sha256:
        raise ValueError("citation excerpt is not an exact canonical page substring")
    if citation.retrieval_time != document.provenance.retrieval_time:
        raise ValueError("citation retrieval time does not match")
    if citation.ocr_status != page.ocr.status:
        raise ValueError("citation OCR provenance does not match")


__all__ = [
    "DocumentChunkLimitError",
    "chunk_pages",
    "citation_for_chunk",
    "extraction_sha256",
    "normalize_page_text",
    "sha256_text",
    "validate_citation",
]
