"""Immutable, bounded research and citation contracts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


SEARCH_CONTRACT_VERSION = "lattice.search/v1"
SEARCH_POLICY_VERSION = "lattice.search-policy/1.0.0"
SEARCH_RANKER_VERSION = "lattice.search-ranker/1.0.0"


def _json_value(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    return value


class _V1Contract:
    def to_dict(self) -> dict[str, Any]:
        return _json_value(asdict(self))


def _bounded_string(value: str, *, field: str, maximum: int) -> None:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be non-empty bounded text")
    if len(value.encode("utf-8")) > maximum:
        raise ValueError(f"{field} exceeded its byte bound")


def _bounded_strings(
    values: tuple[str, ...],
    *,
    field: str,
    maximum_items: int,
    maximum_bytes: int,
) -> None:
    if not isinstance(values, tuple) or len(values) > maximum_items:
        raise ValueError(f"{field} exceeded its item bound")
    for value in values:
        _bounded_string(value, field=field, maximum=maximum_bytes)


@dataclass(frozen=True)
class SearchResult:
    query: str
    title: str
    canonical_url: str
    domain: str
    source: str
    snippet: str
    publication_time: str | None
    retrieval_time: str
    content_hash: str
    request_id: str
    trust: str = "untrusted"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SearchResponse:
    query: str
    request_id: str
    retrieval_time: str
    results: tuple[SearchResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "request_id": self.request_id,
            "retrieval_time": self.retrieval_time,
            "results": [result.to_dict() for result in self.results],
        }


@dataclass(frozen=True)
class ReadDocument:
    requested_url: str
    canonical_url: str
    redirect_chain: tuple[str, ...]
    domain: str
    source: str
    title: str
    text: str
    mime_type: str
    publication_time: str | None
    retrieval_time: str
    content_hash: str
    request_id: str
    trust: str = "untrusted"

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["redirect_chain"] = list(self.redirect_chain)
        return value


@dataclass(frozen=True)
class ClaimCitation:
    citation_id: str
    claim_id: str
    canonical_url: str
    domain: str
    title: str
    content_hash: str
    request_id: str
    retrieved_at: str
    source_excerpt: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CandidateFact:
    claim_id: str
    claim: str
    value: str
    engineering_relevance: str
    source_quality: str
    geometrically_verified: bool
    status: str
    citations: tuple[ClaimCitation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "citations": [citation.to_dict() for citation in self.citations],
        }


@dataclass(frozen=True)
class SourceComparison:
    claim: str
    status: str
    values: tuple[str, ...]
    preferred_claim_ids: tuple[str, ...]
    rationale: str
    citations: tuple[ClaimCitation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "values": list(self.values),
            "preferred_claim_ids": list(self.preferred_claim_ids),
            "citations": [citation.to_dict() for citation in self.citations],
        }


@dataclass(frozen=True, slots=True)
class SearchBudgetV1(_V1Contract):
    """Hard-bounded quick-search work budget."""

    max_planned_queries: int = 4
    max_attempts_per_query: int = 3
    max_total_attempts: int = 8
    results_per_query: int = 10
    max_candidates: int = 40
    max_results: int = 10

    def __post_init__(self) -> None:
        bounds = {
            "max_planned_queries": (1, 6),
            "max_attempts_per_query": (1, 3),
            "max_total_attempts": (1, 12),
            "results_per_query": (1, 50),
            "max_candidates": (1, 100),
            "max_results": (1, 50),
        }
        for field, (minimum, maximum) in bounds.items():
            value = getattr(self, field)
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not minimum <= value <= maximum
            ):
                raise ValueError(f"{field} is outside its hard bound")
        if self.max_results > self.max_candidates:
            raise ValueError("max_results cannot exceed max_candidates")
        if self.max_total_attempts < self.max_planned_queries:
            raise ValueError("max_total_attempts must admit every planned query once")


@dataclass(frozen=True, slots=True)
class PlannedQueryV1(_V1Contract):
    query_id: str
    text: str
    purpose: str

    def __post_init__(self) -> None:
        _bounded_string(self.query_id, field="query_id", maximum=128)
        _bounded_string(self.text, field="planned query", maximum=1_000)
        _bounded_string(self.purpose, field="query purpose", maximum=64)


@dataclass(frozen=True, slots=True)
class SearchPlanV1(_V1Contract):
    plan_id: str
    question: str
    queries: tuple[PlannedQueryV1, ...]
    contract_version: str = SEARCH_CONTRACT_VERSION

    def __post_init__(self) -> None:
        _bounded_string(self.plan_id, field="plan_id", maximum=128)
        _bounded_string(self.question, field="question", maximum=1_000)
        if self.contract_version != SEARCH_CONTRACT_VERSION:
            raise ValueError("unsupported search contract version")
        if not isinstance(self.queries, tuple) or not 1 <= len(self.queries) <= 6:
            raise ValueError("search plan query count is outside its bound")
        identifiers = tuple(query.query_id for query in self.queries)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("search plan query IDs must be unique")


@dataclass(frozen=True, slots=True)
class SearchRequestV1(_V1Contract):
    request_id: str
    query: str
    privacy_partition: str
    intent: str = "general"
    domain_filters: tuple[str, ...] = ()
    preferred_domains: tuple[str, ...] = ()
    recency: str | None = None
    synonyms: tuple[str, ...] = ()
    exact_phrases: tuple[str, ...] = ()
    budget: SearchBudgetV1 = SearchBudgetV1()
    cache_enabled: bool = True
    cache_ttl_seconds: int = 300
    contract_version: str = SEARCH_CONTRACT_VERSION

    def __post_init__(self) -> None:
        _bounded_string(self.request_id, field="request_id", maximum=128)
        _bounded_string(self.query, field="query", maximum=1_000)
        _bounded_string(self.privacy_partition, field="privacy_partition", maximum=128)
        if self.intent not in {"general", "current", "primary", "pdf"}:
            raise ValueError("search intent is invalid")
        if self.recency not in {None, "day", "week", "month", "year"}:
            raise ValueError("search recency is invalid")
        _bounded_strings(
            self.domain_filters,
            field="domain_filters",
            maximum_items=10,
            maximum_bytes=253,
        )
        _bounded_strings(
            self.preferred_domains,
            field="preferred_domains",
            maximum_items=10,
            maximum_bytes=253,
        )
        _bounded_strings(
            self.synonyms,
            field="synonyms",
            maximum_items=8,
            maximum_bytes=160,
        )
        _bounded_strings(
            self.exact_phrases,
            field="exact_phrases",
            maximum_items=8,
            maximum_bytes=160,
        )
        if not isinstance(self.cache_enabled, bool):
            raise ValueError("cache_enabled must be boolean")
        if (
            isinstance(self.cache_ttl_seconds, bool)
            or not isinstance(self.cache_ttl_seconds, int)
            or not 0 <= self.cache_ttl_seconds <= 3_600
        ):
            raise ValueError("cache_ttl_seconds is outside its bound")
        if self.contract_version != SEARCH_CONTRACT_VERSION:
            raise ValueError("unsupported search contract version")


@dataclass(frozen=True, slots=True)
class SearchCapabilitiesV1(_V1Contract):
    available: bool
    provider_id: str
    provider_version: str
    policy_version: str = SEARCH_POLICY_VERSION
    ranker_version: str = SEARCH_RANKER_VERSION
    contract_version: str = SEARCH_CONTRACT_VERSION
    local_domain_filtering: bool = True
    local_recency_filtering: bool = True
    pdf_discovery: bool = True
    bounded_retries: bool = True
    bounded_ttl_cache: bool = True
    max_planned_queries: int = 6
    max_total_attempts: int = 12
    max_results: int = 50


@dataclass(frozen=True, slots=True)
class SearchFailureV1(_V1Contract):
    failure_id: str
    code: str
    message: str
    retryable: bool
    scope: str
    query_id: str | None = None
    attempt_id: str | None = None
    result_index: int | None = None


@dataclass(frozen=True, slots=True)
class SearchAttemptV1(_V1Contract):
    attempt_id: str
    query_id: str
    subrequest_id: str
    attempt_number: int
    status: str
    provider_result_count: int
    accepted_result_count: int
    provider_calls: int
    failure_code: str | None = None
    retryable: bool = False


@dataclass(frozen=True, slots=True)
class RankedSearchResultV1(_V1Contract):
    search_result_id: str
    title: str
    provider_result_url: str
    candidate_url: str
    provider_canonical_url: str | None
    landing_url: str | None
    alias_urls: tuple[str, ...]
    dedupe_key: str
    domain: str
    source: str
    snippet: str
    publication_time: str | None
    publication_time_state: str
    publication_time_reasons: tuple[str, ...]
    retrieval_time: str
    provider_id: str
    query_ids: tuple[str, ...]
    attempt_ids: tuple[str, ...]
    best_provider_rank: int
    score: int
    ranking_reasons: tuple[str, ...]
    metadata_sha256: str
    snippet_sha256: str
    media_hint: str
    media_hint_reasons: tuple[str, ...]
    document_sha256: None = None
    evidence_state: str = "discovery_only"
    trust: str = "untrusted"


@dataclass(frozen=True, slots=True)
class ReliableSearchOutcomeV1(_V1Contract):
    state: str
    request_id: str
    plan: SearchPlanV1
    provider_id: str
    provider_version: str
    retrieval_time: str
    results: tuple[RankedSearchResultV1, ...]
    attempts: tuple[SearchAttemptV1, ...]
    failures: tuple[SearchFailureV1, ...]
    partial_reasons: tuple[str, ...]
    planned_query_count: int
    completed_query_count: int
    attempt_count: int
    provider_call_count: int
    candidate_count: int
    duplicate_count: int
    cache_status: str
    cache_ttl_seconds: int
    policy_version: str = SEARCH_POLICY_VERSION
    ranker_version: str = SEARCH_RANKER_VERSION
    contract_version: str = SEARCH_CONTRACT_VERSION
