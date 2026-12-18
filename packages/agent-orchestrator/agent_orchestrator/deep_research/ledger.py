"""Evidence admission and structured report rendering for deep research."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Any, Iterable, Mapping

from .contracts import (
    CitationRecord,
    ClaimRecord,
    ClaimStatus,
    ConflictRecord,
    ContractError,
    DocumentRecord,
    EvidenceRecord,
    GapRecord,
    MessageKind,
    PromptSuiteRef,
    ReportDraft,
    ResearchMessage,
    ResearchReport,
    SourceRecord,
    sha256_json,
    sha256_text,
)


_LIMITATION_TEXT = {
    "budget_exhausted": "The configured research budget was exhausted.",
    "capability_unavailable": "One or more requested capabilities were unavailable.",
    "conflicting_evidence": "Material source disagreement remains unresolved.",
    "document_unavailable": "One or more candidate documents could not be read.",
    "indeterminate_operation": "A prior external operation ended indeterminately.",
    "no_supported_claims": "No claim reached structurally supported status.",
    "ocr_unavailable": "OCR was unavailable for some document pages.",
    "partial_search": "The bounded search plan completed only partially.",
    "worker_failed": "A bounded worker failed after preserving useful partial work.",
}


class EvidenceAdmissionError(ContractError):
    """A worker attempted to launder unsupported or mismatched evidence."""


def _exact_keys(value: Any, required: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping) or set(value) != required:
        raise EvidenceAdmissionError(f"{label} has an invalid schema")
    return dict(value)


class EvidenceLedger:
    """Shared typed ledger; all mutation is coordinator-authorized.

    Exact duplicates are idempotent for crash replay.  Reusing an identifier for
    different content fails closed.  Semantic support remains a model judgment
    named ``supported``; this class never calls it deterministic verification.
    """

    def __init__(
        self,
        *,
        attachment_ids: Iterable[str] = (),
        allowed_urls: Iterable[str] = (),
    ) -> None:
        self.attachment_ids = frozenset(attachment_ids)
        self.allowed_urls = frozenset(allowed_urls)
        self.sources: dict[str, SourceRecord] = {}
        self.documents: dict[str, DocumentRecord] = {}
        self.evidence: dict[str, EvidenceRecord] = {}
        self.citations: dict[str, CitationRecord] = {}
        self.claims: dict[str, ClaimRecord] = {}
        self.conflicts: dict[str, ConflictRecord] = {}
        self.gaps: dict[str, GapRecord] = {}

    def clone(self) -> "EvidenceLedger":
        return deepcopy(self)

    @staticmethod
    def _admit(target: dict[str, Any], identifier: str, value: Any, label: str) -> None:
        previous = target.get(identifier)
        if previous is not None and previous != value:
            raise EvidenceAdmissionError(f"{label} identifier was reused for different content")
        target[identifier] = value

    def apply_message(self, message: ResearchMessage) -> None:
        kind = message.kind
        payload = message.payload
        if kind == MessageKind.SOURCE_FOUND:
            raw = _exact_keys(payload, {"source"}, "source_found payload")
            source = SourceRecord(**dict(raw["source"]))
            if not source.query_message_ids:
                raise EvidenceAdmissionError("source must retain query provenance")
            self._admit(self.sources, source.source_id, source, "source")
            return
        if kind == MessageKind.DOCUMENT_READ:
            raw = _exact_keys(payload, {"document", "evidence"}, "document_read payload")
            document = DocumentRecord.from_mapping(raw["document"])
            if document.source_id is not None:
                source = self.sources.get(document.source_id)
                if source is None:
                    raise EvidenceAdmissionError("document references an unknown source")
                if (
                    document.requested_url != source.candidate_url
                    or document.discovery_result_id != source.search_result_id
                ):
                    raise EvidenceAdmissionError(
                        "document acquisition is not bound to its candidate authority"
                    )
            elif (
                document.requested_url is not None
                and document.requested_url not in self.allowed_urls
            ):
                raise EvidenceAdmissionError(
                    "document acquisition was not assigned by the request"
                )
            if (
                document.attachment_id is not None
                and document.attachment_id not in self.attachment_ids
            ):
                raise EvidenceAdmissionError("document references an unowned attachment")
            self._admit(self.documents, document.document_id, document, "document")
            raw_evidence = raw["evidence"]
            if not isinstance(raw_evidence, list) or len(raw_evidence) > 256:
                raise EvidenceAdmissionError("document evidence exceeds its bound")
            for item in raw_evidence:
                self._admit_evidence(EvidenceRecord(**dict(item)))
            return
        if kind == MessageKind.CLAIM_PROPOSED:
            raw = _exact_keys(payload, {"claim"}, "claim_proposed payload")
            claim = ClaimRecord(**dict(raw["claim"]))
            if claim.status != ClaimStatus.PROPOSED:
                raise EvidenceAdmissionError("worker may only propose a claim")
            if not claim.evidence_ids:
                raise EvidenceAdmissionError("factual claims require read evidence")
            unknown = set(claim.evidence_ids) - set(self.evidence)
            if unknown:
                raise EvidenceAdmissionError("claim references unknown evidence")
            self._admit(self.claims, claim.claim_id, claim, "claim")
            return
        if kind in {MessageKind.CLAIM_REVIEWED, MessageKind.CLAIM_CHALLENGED}:
            required = {"claim_id", "verdict", "reason_codes"}
            raw = _exact_keys(payload, required, "claim review payload")
            claim_id = raw["claim_id"]
            claim = self.claims.get(claim_id)
            if claim is None:
                raise EvidenceAdmissionError("claim review references an unknown claim")
            verdict = raw["verdict"]
            if verdict not in {"supported", "challenged", "rejected"}:
                raise EvidenceAdmissionError("claim review verdict is unsupported")
            reasons = raw["reason_codes"]
            if (
                not isinstance(reasons, list)
                or len(reasons) > 16
                or any(not isinstance(item, str) or not item for item in reasons)
            ):
                raise EvidenceAdmissionError("claim review reasons are invalid")
            status = ClaimStatus(verdict)
            if status == ClaimStatus.SUPPORTED and not claim.evidence_ids:
                raise EvidenceAdmissionError("unsupported claim cannot be admitted")
            self.claims[claim_id] = replace(claim, status=status)
            return
        if kind == MessageKind.CONFLICT_FOUND:
            raw = _exact_keys(payload, {"conflict"}, "conflict payload")
            conflict = ConflictRecord(**dict(raw["conflict"]))
            if set(conflict.claim_ids) - set(self.claims):
                raise EvidenceAdmissionError("conflict references an unknown claim")
            self._admit(self.conflicts, conflict.conflict_id, conflict, "conflict")
            for claim_id in conflict.claim_ids:
                self.claims[claim_id] = replace(
                    self.claims[claim_id], status=ClaimStatus.CONFLICTED
                )
            return
        if kind == MessageKind.GAP_IDENTIFIED:
            raw = _exact_keys(payload, {"gap"}, "gap payload")
            gap = GapRecord(**dict(raw["gap"]))
            self._admit(self.gaps, gap.gap_id, gap, "gap")
            return

    def _admit_evidence(self, evidence: EvidenceRecord) -> None:
        document = self.documents.get(evidence.document_id)
        if document is None:
            raise EvidenceAdmissionError("evidence references an unknown document")
        if (
            evidence.document_sha256 != document.document_sha256
            or evidence.extraction_sha256 != document.extraction_sha256
        ):
            raise EvidenceAdmissionError("evidence document or extraction hash mismatch")
        if evidence.page_number > len(document.pages):
            raise EvidenceAdmissionError("evidence page is outside the document")
        page = document.pages[evidence.page_number - 1]
        if evidence.page_text_sha256 != page.text_sha256:
            raise EvidenceAdmissionError("evidence page-text hash mismatch")
        if evidence.end_offset > len(page.text):
            raise EvidenceAdmissionError("evidence excerpt exceeds page text")
        if page.text[evidence.start_offset : evidence.end_offset] != evidence.excerpt:
            raise EvidenceAdmissionError("evidence excerpt is not the cited page substring")
        chunks = {item.chunk_id: item for item in document.chunks}
        chunk = chunks.get(evidence.chunk_id)
        if chunk is None or chunk.chunk_sha256 != evidence.chunk_sha256:
            raise EvidenceAdmissionError("evidence chunk binding is invalid")
        if chunk.page != evidence.page_number:
            raise EvidenceAdmissionError("evidence page differs from the cited chunk")
        if not (
            chunk.char_start
            <= evidence.start_offset
            < evidence.end_offset
            <= chunk.char_end
        ):
            raise EvidenceAdmissionError("evidence excerpt offsets escape the cited chunk")
        relative_start = evidence.start_offset - chunk.char_start
        relative_end = evidence.end_offset - chunk.char_start
        if chunk.text[relative_start:relative_end] != evidence.excerpt:
            raise EvidenceAdmissionError(
                "evidence excerpt is not the exact canonical chunk substring"
            )
        self._admit(self.evidence, evidence.evidence_id, evidence, "evidence")
        citation_id = evidence.citation_id
        citation = CitationRecord(
            citation_id=citation_id,
            evidence_ids=(evidence.evidence_id,),
            document_ids=(evidence.document_id,),
            document_sha256=evidence.document_sha256,
            extraction_sha256=evidence.extraction_sha256,
            page_number=evidence.page_number,
            page_text_sha256=evidence.page_text_sha256,
            chunk_id=evidence.chunk_id,
            chunk_sha256=evidence.chunk_sha256,
            start_offset=evidence.start_offset,
            end_offset=evidence.end_offset,
            excerpt_sha256=evidence.excerpt_sha256,
        )
        previous = self.citations.get(citation_id)
        if previous is None:
            self.citations[citation_id] = citation
        else:
            if replace(
                previous,
                evidence_ids=citation.evidence_ids,
                document_ids=citation.document_ids,
            ) != citation:
                raise EvidenceAdmissionError(
                    "citation identity was reused for a different canonical locator"
                )
            self.citations[citation_id] = replace(
                previous,
                evidence_ids=tuple(
                    sorted({*previous.evidence_ids, evidence.evidence_id})
                ),
                document_ids=tuple(
                    sorted({*previous.document_ids, evidence.document_id})
                ),
            )

    def citation_ids_for_claim(self, claim: ClaimRecord) -> tuple[str, ...]:
        evidence_ids = set(claim.evidence_ids)
        return tuple(
            sorted(
                citation.citation_id
                for citation in self.citations.values()
                if evidence_ids.intersection(citation.evidence_ids)
            )
        )

    def validate_report(
        self,
        *,
        run_id: str,
        prompt_suite: PromptSuiteRef,
        draft: ReportDraft,
    ) -> ResearchReport:
        report_claim_ids = {item.claim_id for item in draft.claims}
        disclosed_conflict_claim_ids = {
            claim_id
            for conflict_id in draft.conflict_ids
            if conflict_id in self.conflicts
            for claim_id in self.conflicts[conflict_id].claim_ids
        }
        for item in draft.claims:
            claim = self.claims.get(item.claim_id)
            admissible = claim is not None and (
                claim.status == ClaimStatus.SUPPORTED
                or (
                    claim.status == ClaimStatus.CONFLICTED
                    and item.claim_id in disclosed_conflict_claim_ids
                )
            )
            if not admissible:
                raise EvidenceAdmissionError("report references a claim that is not supported")
            if item.text != claim.statement:
                raise EvidenceAdmissionError("report claim text differs from the admitted claim")
            allowed = set(self.citation_ids_for_claim(claim))
            if not set(item.citation_ids).issubset(allowed):
                raise EvidenceAdmissionError("report cites evidence not bound to its claim")
        if set(draft.conflict_ids) - set(self.conflicts):
            raise EvidenceAdmissionError("report references an unknown conflict")
        if set(draft.source_ids) - set(self.sources):
            raise EvidenceAdmissionError("report references an unknown discovery source")
        if set(draft.gap_ids) - set(self.gaps):
            raise EvidenceAdmissionError("report references an unknown gap")
        if set(draft.limitation_codes) - set(_LIMITATION_TEXT):
            raise EvidenceAdmissionError("report contains an unknown limitation code")

        # The title and section prose are coordinator-owned constants.  Every
        # variable factual sentence comes from one exact supported ClaimRecord.
        lines = ["# Research report", "", "## Evidence-bound findings", ""]
        if draft.claims:
            for item in draft.claims:
                citations = ", ".join(f"[{citation_id}]" for citation_id in item.citation_ids)
                lines.append(f"- {item.text} {citations}")
        else:
            lines.append("- No structurally supported claim was produced.")
        if draft.source_ids:
            lines.extend(["", "## Unverified discovery candidates", ""])
            for source_id in draft.source_ids:
                source = self.sources[source_id]
                lines.append(
                    f"- [{source.title}]({source.candidate_url}) ({source_id}; metadata only)"
                )
        if draft.conflict_ids:
            lines.extend(["", "## Conflicts", ""])
            for conflict_id in draft.conflict_ids:
                conflict = self.conflicts[conflict_id]
                lines.append(f"- {conflict.description} ({conflict_id})")
        if draft.gap_ids:
            lines.extend(["", "## Gaps", ""])
            for gap_id in draft.gap_ids:
                gap = self.gaps[gap_id]
                lines.append(f"- {gap.description} ({gap_id})")
        if draft.limitation_codes:
            lines.extend(["", "## Limitations", ""])
            for code in draft.limitation_codes:
                lines.append(f"- {_LIMITATION_TEXT[code]} ({code})")
        markdown = "\n".join(lines).rstrip() + "\n"
        citation_ids = tuple(
            sorted({citation for item in draft.claims for citation in item.citation_ids})
        )
        return ResearchReport(
            run_id=run_id,
            prompt_suite=prompt_suite,
            markdown=markdown,
            markdown_sha256=sha256_text(markdown),
            claim_ids=tuple(sorted(report_claim_ids)),
            citation_ids=citation_ids,
            source_ids=tuple(sorted(draft.source_ids)),
            citations=tuple(self.citations[item] for item in citation_ids),
            sources=tuple(self.sources[item] for item in sorted(draft.source_ids)),
            conflict_ids=tuple(sorted(draft.conflict_ids)),
            gap_ids=tuple(sorted(draft.gap_ids)),
            limitation_codes=tuple(sorted(draft.limitation_codes)),
        )

    def document_metadata(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            {
                "document_id": document.document_id,
                "artifact_id": document.artifact_id,
                "source_id": document.source_id,
                "attachment_id": document.attachment_id,
                "requested_url": document.requested_url,
                "final_url": document.final_url,
                "discovery_result_id": document.discovery_result_id,
                "document_sha256": document.document_sha256,
                "extraction_sha256": document.extraction_sha256,
                "media_type": document.media_type,
                "parser_id": document.parser_id,
                "parser_version": document.parser_version,
                "parser_policy_version": document.parser_policy_version,
                "page_count": len(document.pages),
                "chunk_count": len(document.chunks),
                "retrieved_at": document.retrieved_at,
                "trust": document.trust,
            }
            for document in sorted(self.documents.values(), key=lambda item: item.document_id)
        )

    def citation_metadata(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            citation.to_dict()
            for citation in sorted(
                self.citations.values(), key=lambda item: item.citation_id
            )
        )

    def admitted_projection(self) -> dict[str, Any]:
        supported = [
            claim for claim in self.claims.values() if claim.status == ClaimStatus.SUPPORTED
        ]
        return {
            "claims": [claim.to_dict() for claim in sorted(supported, key=lambda item: item.claim_id)],
            "citations": [
                citation.to_dict()
                for citation in sorted(self.citations.values(), key=lambda item: item.citation_id)
                if any(set(citation.evidence_ids).intersection(claim.evidence_ids) for claim in supported)
            ],
            "conflicts": [
                item.to_dict() for item in sorted(self.conflicts.values(), key=lambda item: item.conflict_id)
            ],
            "gaps": [item.to_dict() for item in sorted(self.gaps.values(), key=lambda item: item.gap_id)],
        }

    def fingerprint(self) -> str:
        return sha256_json(
            {
                "sources": [item.to_dict() for item in self.sources.values()],
                "documents": [item.to_dict() for item in self.documents.values()],
                "evidence": [item.to_dict() for item in self.evidence.values()],
                "claims": [item.to_dict() for item in self.claims.values()],
                "conflicts": [item.to_dict() for item in self.conflicts.values()],
                "gaps": [item.to_dict() for item in self.gaps.values()],
            }
        )


__all__ = ["EvidenceAdmissionError", "EvidenceLedger"]
