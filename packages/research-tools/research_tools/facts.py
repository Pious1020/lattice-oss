"""Deterministic candidate-fact extraction and provenance comparison."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping

from .contracts import CandidateFact, ClaimCitation, ReadDocument, SourceComparison

_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_VALUE = re.compile(
    r"(?<!\w)(?:[-+]?\d+(?:\.\d+)?(?:\s*(?:mm|cm|m|in|inch|inches|pa|kpa|mpa|gpa|n|kg|g|%|°c))?|"
    r"(?:yes|no|true|false))(?!\w)",
    re.IGNORECASE,
)


def _source_quality(document: ReadDocument, preferred_domains: frozenset[str]) -> str:
    domain = document.domain.lower()
    if domain in preferred_domains:
        return "preferred_primary"
    if domain.endswith(".gov") or domain.endswith(".edu"):
        return "primary_or_institutional"
    return "secondary_or_unclassified"


def _citation(claim_id: str, document: ReadDocument, excerpt: str) -> ClaimCitation:
    digest = hashlib.sha256(
        f"{claim_id}\x1f{document.content_hash}\x1f{excerpt}".encode("utf-8")
    ).hexdigest()
    return ClaimCitation(
        citation_id=f"cite-{digest[:20]}",
        claim_id=claim_id,
        canonical_url=document.canonical_url,
        domain=document.domain,
        title=document.title,
        content_hash=document.content_hash,
        request_id=document.request_id,
        retrieved_at=document.retrieval_time,
        source_excerpt=excerpt[:500],
    )


def extract_candidate_facts(
    documents: Iterable[ReadDocument],
    *,
    relevance_terms: Iterable[str] = (),
    preferred_domains: Iterable[str] = (),
    max_facts: int = 50,
) -> tuple[CandidateFact, ...]:
    """Extract bounded, cited values without granting them verification status."""

    if isinstance(max_facts, bool) or not isinstance(max_facts, int) or not 1 <= max_facts <= 200:
        raise ValueError("max_facts is outside the extraction bound")
    terms = tuple(term.strip().lower() for term in relevance_terms if term.strip())
    preferred = frozenset(domain.lower() for domain in preferred_domains)
    facts: list[CandidateFact] = []
    for document in documents:
        if document.trust != "untrusted":
            raise ValueError("retrieved documents must remain marked untrusted")
        for sentence in _SENTENCE.split(document.text):
            excerpt = " ".join(sentence.split()).strip()
            if not excerpt or len(excerpt) > 2_000:
                continue
            matches = tuple(match.group(0).strip() for match in _VALUE.finditer(excerpt))
            if not matches:
                continue
            lowered = excerpt.lower()
            matched_terms = tuple(term for term in terms if term in lowered)
            if terms and not matched_terms:
                continue
            relevance = ", ".join(matched_terms) if matched_terms else "unspecified engineering relevance"
            for value in matches:
                claim_hash = hashlib.sha256(
                    f"{document.content_hash}\x1f{excerpt}\x1f{value}".encode("utf-8")
                ).hexdigest()
                claim_id = f"claim-{claim_hash[:20]}"
                facts.append(
                    CandidateFact(
                        claim_id=claim_id,
                        claim=excerpt,
                        value=value,
                        engineering_relevance=relevance,
                        source_quality=_source_quality(document, preferred),
                        geometrically_verified=False,
                        status="candidate",
                        citations=(_citation(claim_id, document, excerpt),),
                    )
                )
                if len(facts) >= max_facts:
                    return tuple(facts)
    return tuple(facts)


def compare_sources(
    facts: Iterable[CandidateFact],
    *,
    equivalence: Mapping[str, str] | None = None,
) -> tuple[SourceComparison, ...]:
    """Group claims and report agreement/conflict without inventing a winner."""

    normalized = dict(equivalence or {})
    groups: dict[str, list[CandidateFact]] = defaultdict(list)
    for fact in facts:
        if fact.status != "candidate" or fact.geometrically_verified:
            raise ValueError("only unverified candidate facts may enter source comparison")
        claim_key = fact.claim.casefold()
        value_key = fact.value.casefold()
        if value_key in claim_key:
            claim_key = claim_key.replace(value_key, "<candidate-value>", 1)
        groups[claim_key].append(fact)
    comparisons: list[SourceComparison] = []
    for claim_key in sorted(groups):
        group = groups[claim_key]
        values = tuple(sorted({normalized.get(item.value, item.value) for item in group}))
        independent_domains = {
            citation.domain.casefold()
            for item in group
            for citation in item.citations
        }
        preferred = tuple(
            sorted(item.claim_id for item in group if item.source_quality.startswith("preferred"))
        )
        if len(values) == 1 and len(independent_domains) > 1:
            status = "corroborated_candidate"
            rationale = "Independent candidate sources report the same normalized value."
        elif len(values) == 1:
            status = "single_source_candidate"
            rationale = (
                "Only one independent source domain supports this value; duplicate or "
                "same-source records do not count as corroboration."
            )
        else:
            status = "conflict_requires_clarification"
            rationale = "Candidate sources disagree; no value was silently selected."
        citations = tuple(citation for item in group for citation in item.citations)
        comparisons.append(
            SourceComparison(
                claim=group[0].claim,
                status=status,
                values=values,
                preferred_claim_ids=preferred,
                rationale=rationale,
                citations=citations,
            )
        )
    return tuple(comparisons)
