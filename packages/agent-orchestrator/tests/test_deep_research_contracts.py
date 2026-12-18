from __future__ import annotations

import json
import shutil
from dataclasses import replace

import pytest

from agent_orchestrator.deep_research.contracts import (
    DOCUMENT_CHUNK_POLICY_VERSION,
    DOCUMENT_NORMALIZATION_VERSION,
    ChunkRecord,
    ContractError,
    DocumentRecord,
    EvidenceRecord,
    LocalAttachmentRef,
    PageRecord,
    ResearchBudget,
    SourceRecord,
    sha256_json,
    sha256_text,
)
from agent_orchestrator.deep_research.ledger import (
    EvidenceAdmissionError,
    EvidenceLedger,
)
from agent_orchestrator.deep_research.prompt_suite import (
    default_prompt_root,
    load_prompt_suite,
)


def _source(identifier: str, url: str) -> SourceRecord:
    return SourceRecord(
        source_id=identifier,
        search_result_id=identifier,
        candidate_url=url,
        title="Bounded source",
        provider_id="fake-provider",
        metadata_sha256=sha256_text(f"metadata:{identifier}"),
        snippet_sha256=sha256_text(f"snippet:{identifier}"),
        dedupe_key=url,
        query_ids=("query-1",),
        attempt_ids=("attempt-1",),
        query_message_ids=("message-query-1",),
        retrieval_time="2026-01-01T00:00:00Z",
    )


def _document(
    *,
    document_id: str = "document-1",
    source_id: str = "search-result-1",
    requested_url: str = "https://example.com/a.pdf",
    document_sha256: str | None = None,
) -> tuple[DocumentRecord, EvidenceRecord]:
    text = "prefix exact cited text suffix"
    page = PageRecord(
        page_number=1,
        text=text,
        text_sha256=sha256_text(text),
        text_source="embedded",
    )
    raw_sha = document_sha256 or sha256_text("same raw bytes")
    chunk_text = "exact cited text"
    chunk_start = text.index(chunk_text)
    chunk_end = chunk_start + len(chunk_text)
    chunk_identity = {
        "document_sha256": raw_sha,
        "page": 1,
        "char_start": chunk_start,
        "char_end": chunk_end,
        "text_sha256": sha256_text(chunk_text),
        "policy_version": DOCUMENT_CHUNK_POLICY_VERSION,
    }
    chunk_sha = sha256_json(chunk_identity)
    chunk = ChunkRecord(
        chunk_id=f"chunk-{chunk_sha[:24]}",
        chunk_sha256=chunk_sha,
        document_sha256=raw_sha,
        page=1,
        char_start=chunk_start,
        char_end=chunk_end,
        text=chunk_text,
        text_sha256=sha256_text(chunk_text),
        policy_version=DOCUMENT_CHUNK_POLICY_VERSION,
    )
    extraction_sha = sha256_json(
        {
            "normalization_version": DOCUMENT_NORMALIZATION_VERSION,
            "pages": [
                {
                    "page_number": 1,
                    "text_sha256": page.text_sha256,
                    "text_source": "embedded",
                }
            ],
        }
    )
    document = DocumentRecord(
        document_id=document_id,
        artifact_id=f"artifact-{raw_sha[:24]}",
        source_id=source_id,
        attachment_id=None,
        requested_url=requested_url,
        final_url=requested_url,
        discovery_result_id=source_id,
        document_sha256=raw_sha,
        extraction_sha256=extraction_sha,
        normalization_version=DOCUMENT_NORMALIZATION_VERSION,
        media_type="application/pdf",
        parser_id="pypdf",
        parser_version="1",
        parser_policy_version="lattice.document-parse/v1",
        pages=(page,),
        chunks=(chunk,),
    )
    excerpt_start = chunk_start + len("exact ")
    excerpt = "cited text"
    excerpt_end = excerpt_start + len(excerpt)
    citation_hash = sha256_json(
        {
            "document_sha256": raw_sha,
            "extraction_sha256": extraction_sha,
            "page": 1,
            "page_text_sha256": page.text_sha256,
            "chunk_sha256": chunk_sha,
            "excerpt_start": excerpt_start,
            "excerpt_end": excerpt_end,
            "excerpt_sha256": sha256_text(excerpt),
        }
    )
    evidence = EvidenceRecord(
        evidence_id=f"evidence-{document_id}",
        citation_id=f"cite-{citation_hash[:24]}",
        document_id=document_id,
        document_sha256=raw_sha,
        extraction_sha256=extraction_sha,
        page_number=1,
        page_text_sha256=page.text_sha256,
        chunk_id=chunk.chunk_id,
        chunk_sha256=chunk_sha,
        start_offset=excerpt_start,
        end_offset=excerpt_end,
        excerpt=excerpt,
        excerpt_sha256=sha256_text(excerpt),
    )
    return document, evidence


def test_budget_and_attachment_contract_ceiling_and_zero_knobs() -> None:
    budget = ResearchBudget(
        max_followups=0,
        max_model_tokens=0,
        max_search_queries=0,
        max_search_attempts=0,
        max_document_reads=0,
        max_pdf_documents=0,
        max_pdf_pages=0,
        max_bytes=0,
        max_extracted_characters=0,
    )
    assert budget.max_workers == 5
    assert budget.max_concurrent_workers == 3
    with pytest.raises(ContractError):
        ResearchBudget(max_workers=6)
    with pytest.raises(ContractError):
        LocalAttachmentRef(
            attachment_id="attachment-1",
            sha256=sha256_text("bytes"),
            display_name="too-large.pdf",
            media_type="application/pdf",
            size_bytes=16 * 1024 * 1024 + 1,
        )


def test_prompt_suite_is_versioned_hashed_and_mutation_fails(tmp_path) -> None:
    suite = load_prompt_suite()
    assert suite.reference.version == "1.0.0"
    assert suite.reference.content_sha256 == (
        "53d7726a6e8832bc4d6ba2f4b8002cb771b8dfe92dbdc67d2e9d60e6176cff9b"
    )
    copied = tmp_path / "prompts"
    shutil.copytree(default_prompt_root(), copied)
    (copied / "verifier.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(ContractError, match="suite hash mismatch"):
        load_prompt_suite(copied)


def test_pdf_hashes_and_absolute_chunk_bounded_citation_are_recomputed() -> None:
    source = _source("search-result-1", "https://example.com/a.pdf")
    document, evidence = _document()
    ledger = EvidenceLedger()
    ledger.sources[source.source_id] = source
    ledger.documents[document.document_id] = document
    ledger._admit_evidence(evidence)
    assert evidence.citation_id in ledger.citations

    with pytest.raises(ContractError, match="extraction sha256"):
        replace(document, extraction_sha256=sha256_text("worker supplied lie"))

    outside_start = 0
    outside_excerpt = document.pages[0].text[:5]
    outside_end = len(outside_excerpt)
    bad_hash = sha256_json(
        {
            "document_sha256": document.document_sha256,
            "extraction_sha256": document.extraction_sha256,
            "page": 1,
            "page_text_sha256": document.pages[0].text_sha256,
            "chunk_sha256": document.chunks[0].chunk_sha256,
            "excerpt_start": outside_start,
            "excerpt_end": outside_end,
            "excerpt_sha256": sha256_text(outside_excerpt),
        }
    )
    outside = replace(
        evidence,
        evidence_id="evidence-outside",
        citation_id=f"cite-{bad_hash[:24]}",
        start_offset=outside_start,
        end_offset=outside_end,
        excerpt=outside_excerpt,
        excerpt_sha256=sha256_text(outside_excerpt),
    )
    with pytest.raises(EvidenceAdmissionError, match="escape the cited chunk"):
        ledger._admit_evidence(outside)


def test_acquisition_authority_is_candidate_url_and_mirrors_keep_distinct_identity() -> None:
    source_a = _source("search-result-a", "https://a.example/file.pdf")
    source_b = _source("search-result-b", "https://b.example/file.pdf")
    document_a, evidence_a = _document(
        document_id="document-a",
        source_id=source_a.source_id,
        requested_url=source_a.candidate_url,
    )
    document_b, evidence_b = _document(
        document_id="document-b",
        source_id=source_b.source_id,
        requested_url=source_b.candidate_url,
        document_sha256=document_a.document_sha256,
    )
    assert document_a.artifact_id == document_b.artifact_id
    assert document_a.document_id != document_b.document_id
    ledger = EvidenceLedger()
    ledger.sources.update({source_a.source_id: source_a, source_b.source_id: source_b})

    from agent_orchestrator.deep_research.contracts import MessageKind, ResearchMessage

    def admitted_message(document: DocumentRecord, evidence: EvidenceRecord) -> ResearchMessage:
        payload = {"document": document.to_dict(), "evidence": [evidence.to_dict()]}
        return ResearchMessage(
            schema_version=1,
            message_id=f"message-{document.document_id}",
            run_id="research-000000000000000000000000",
            epoch=0,
            task_id=f"task-{document.document_id}",
            sender_worker_id="worker-document",
            sender_role="document_analyst",
            recipient_role=None,
            kind=MessageKind.DOCUMENT_READ,
            created_at="2026-01-01T00:00:00Z",
            input_message_ids=(),
            payload=payload,
            payload_sha256=sha256_json(payload),
        )

    ledger.apply_message(admitted_message(document_a, evidence_a))
    ledger.apply_message(admitted_message(document_b, evidence_b))
    assert len(ledger.documents) == 2

    laundered = replace(
        document_a,
        document_id="document-laundered",
        source_id=source_b.source_id,
        discovery_result_id=source_b.search_result_id,
        requested_url=source_a.candidate_url,
    )
    with pytest.raises(EvidenceAdmissionError, match="candidate authority"):
        ledger.apply_message(admitted_message(laundered, evidence_a))


def test_search_media_hint_survives_without_promoting_alias_authority() -> None:
    source = replace(
        _source("search-result-pdf", "https://example.com/download?id=42"),
        provider_canonical_url="https://provider.example/not-fetch-authority.pdf",
        media_hint="pdf",
        media_hint_reasons=("provider_media_type_pdf", "title_suffix_pdf"),
    )
    replayed = SourceRecord(**source.to_dict())
    assert replayed.media_hint == "pdf"
    assert replayed.media_hint_reasons == (
        "provider_media_type_pdf",
        "title_suffix_pdf",
    )
    legacy = source.to_dict()
    legacy.pop("media_hint")
    legacy.pop("media_hint_reasons")
    assert SourceRecord(**legacy).media_hint == "unknown"
    document, evidence = _document(
        document_id="document-hint",
        source_id=source.source_id,
        requested_url=source.candidate_url,
    )
    ledger = EvidenceLedger()
    ledger.sources[source.source_id] = source
    ledger.documents[document.document_id] = document
    ledger._admit_evidence(evidence)
    assert document.requested_url == source.candidate_url
    assert document.requested_url != source.provider_canonical_url


def test_prompt_manifest_is_strict_json() -> None:
    manifest = json.loads((default_prompt_root() / "manifest.json").read_text())
    assert set(manifest["prompts"]) == {
        "lead",
        "strategist",
        "source_scout",
        "document_analyst",
        "verifier",
        "synthesizer",
    }
