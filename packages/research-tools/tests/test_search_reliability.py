from __future__ import annotations

from dataclasses import replace

from research_tools.client import ResearchPolicy, SafeResearchClient
from research_tools.contracts import (
    SEARCH_CONTRACT_VERSION,
    SEARCH_POLICY_VERSION,
    SEARCH_RANKER_VERSION,
    CandidateFact,
    ClaimCitation,
    SearchBudgetV1,
    SearchRequestV1,
)
from research_tools.facts import compare_sources
from research_tools.provider import ResearchProviderError


NOW = "2026-07-18T12:00:00Z"


def resolver(_host: str, _port: int) -> tuple[str, ...]:
    return ("8.8.8.8",)


def result(
    title: str,
    url: str,
    *,
    snippet: str = "bounded source excerpt",
    source: str = "Fixture",
    published: str | None = "2026-07-17",
    canonical_url: str | None = None,
    landing_url: str | None = None,
    mime_type: str | None = None,
) -> dict:
    value = {
        "title": title,
        "link": url,
        "content": snippet,
        "media": source,
        "publish_date": published,
    }
    if canonical_url is not None:
        value["canonical_url"] = canonical_url
    if landing_url is not None:
        value["landing_url"] = landing_url
    if mime_type is not None:
        value["mime_type"] = mime_type
    return value


def payload(*items: dict) -> dict:
    return {"search_result": list(items)}


class ScriptedProvider:
    provider_id = "fixture.search"
    provider_version = "fixture-v1"

    def __init__(self, scripts: dict[str, list[object]]) -> None:
        self.scripts = {query: list(values) for query, values in scripts.items()}
        self.calls: list[tuple[str, int, str]] = []

    def search(self, query: str, *, count: int, request_id: str) -> dict:
        self.calls.append((query, count, request_id))
        values = self.scripts[query]
        value = values.pop(0) if len(values) > 1 else values[0]
        if isinstance(value, BaseException):
            raise value
        return value  # type: ignore[return-value]

    def read(self, _url: str, *, request_id: str) -> dict:
        raise AssertionError(f"reader must not be called: {request_id}")


def request(query: str, **changes) -> SearchRequestV1:
    values = {
        "request_id": "request-search-v1",
        "query": query,
        "privacy_partition": "workspace-fixture",
        "cache_enabled": False,
    }
    values.update(changes)
    return SearchRequestV1(**values)


def client(provider: ScriptedProvider) -> SafeResearchClient:
    return SafeResearchClient(provider, resolver=resolver, clock=lambda: NOW)


def test_v1_capabilities_and_authoritative_ranking_are_explicit() -> None:
    provider = ScriptedProvider(
        {
            "bearing load rating": [
                payload(
                    result(
                        "Best bearing roundup and buying guide",
                        "https://seo.example/review",
                        snippet="bearing load rating copied from elsewhere",
                    ),
                    result(
                        "Bearing load rating datasheet",
                        "https://manufacturer.example/datasheet",
                        snippet="official bearing load rating",
                        source="Manufacturer",
                    ),
                )
            ]
        }
    )
    service = client(provider)

    capabilities = service.search_capabilities()
    outcome = service.search_reliable(
        request(
            "bearing load rating",
            preferred_domains=("manufacturer.example",),
            intent="primary",
        )
    )

    assert capabilities.contract_version == SEARCH_CONTRACT_VERSION
    assert capabilities.policy_version == SEARCH_POLICY_VERSION
    assert capabilities.ranker_version == SEARCH_RANKER_VERSION
    assert capabilities.provider_id == "fixture.search"
    assert capabilities.max_results == 20
    assert outcome.state == "complete"
    assert outcome.results[0].domain == "manufacturer.example"
    assert "preferred_domain" in outcome.results[0].ranking_reasons
    assert outcome.results[0].evidence_state == "discovery_only"
    assert outcome.results[0].document_sha256 is None


def test_server_can_expose_the_fifty_result_protocol_ceiling() -> None:
    provider = ScriptedProvider({"unused": [payload()]})
    service = SafeResearchClient(
        provider,
        policy=ResearchPolicy(max_results=50),
        resolver=resolver,
        clock=lambda: NOW,
    )
    budget = SearchBudgetV1(
        results_per_query=50,
        max_candidates=100,
        max_results=50,
    )

    assert service.search_capabilities().max_results == 50
    assert budget.max_results == 50


def test_tracking_and_provider_canonical_aliases_dedupe_without_rewriting_fetch_url() -> None:
    provider = ScriptedProvider(
        {
            "motor manual": [
                payload(
                    result(
                        "Motor manual",
                        "https://docs.example/manual.pdf?utm_source=newsletter&id=7",
                    ),
                    result(
                        "Motor manual copy",
                        "https://docs.example/manual.pdf?id=7&fbclid=tracking",
                    ),
                    result(
                        "Motor landing",
                        "https://docs.example/download?id=other",
                        canonical_url="https://docs.example/manual.pdf?id=7",
                        landing_url="https://redirector.example/final",
                    ),
                )
            ]
        }
    )

    outcome = client(provider).search_reliable(request("motor manual"))

    assert outcome.state == "complete"
    assert len(outcome.results) == 2
    assert outcome.duplicate_count == 1
    by_key = {item.dedupe_key: item for item in outcome.results}
    manual = by_key["https://docs.example/manual.pdf?id=7"]
    landing = by_key["https://docs.example/download?id=other"]
    assert manual.candidate_url.startswith("https://docs.example/manual.pdf?")
    assert len(manual.alias_urls) == 2
    assert all("manual.pdf" in alias for alias in manual.alias_urls)
    assert manual.metadata_sha256 != manual.snippet_sha256
    assert landing.candidate_url == "https://docs.example/download?id=other"
    assert landing.alias_urls == (landing.candidate_url,)
    assert landing.provider_canonical_url == "https://docs.example/manual.pdf?id=7"
    assert landing.landing_url == "https://redirector.example/final"
    assert landing.search_result_id != manual.search_result_id


def test_unverified_alias_metadata_cannot_change_or_invalidate_candidate_identity() -> None:
    query = "bearing document"
    candidate_url = "https://manufacturer.example/bearing.pdf?id=4"
    first = client(
        ScriptedProvider(
            {
                query: [
                    payload(
                        result(
                            "Bearing document",
                            candidate_url,
                            canonical_url="https://catalog.example/bearing",
                        )
                    )
                ]
            }
        )
    ).search_reliable(request(query))
    second = client(
        ScriptedProvider(
            {
                query: [
                    payload(
                        result(
                            "Bearing document",
                            candidate_url,
                            canonical_url="https://mirror.example/bearing",
                            landing_url="https://127.0.0.1/private",
                        )
                    )
                ]
            }
        )
    ).search_reliable(request(query))

    assert first.state == second.state == "complete"
    first_result = first.results[0]
    second_result = second.results[0]
    assert first_result.search_result_id == second_result.search_result_id
    assert first_result.candidate_url == second_result.candidate_url == candidate_url
    assert first_result.dedupe_key == second_result.dedupe_key == candidate_url
    assert first_result.metadata_sha256 != second_result.metadata_sha256
    assert second_result.provider_canonical_url == "https://mirror.example/bearing"
    assert second_result.landing_url is None


def test_unverified_aliases_neither_satisfy_nor_invalidate_hard_domain_filter() -> None:
    provider = ScriptedProvider(
        {
            "trusted standard": [
                payload(
                    result(
                        "Laundered result",
                        "https://aggregator.example/copy",
                        canonical_url="https://standards.example/original",
                    ),
                    result(
                        "Actual standard",
                        "https://standards.example/original",
                        canonical_url="https://aggregator.example/copy",
                        landing_url="https://redirector.example/standard",
                    ),
                )
            ]
        }
    )

    outcome = client(provider).search_reliable(
        request(
            "trusted standard",
            domain_filters=("standards.example",),
            budget=SearchBudgetV1(max_planned_queries=1, max_total_attempts=3),
        )
    )

    assert outcome.state == "partial"
    assert [item.domain for item in outcome.results] == ["standards.example"]
    assert "domain_filter_mismatch" in {failure.code for failure in outcome.failures}
    accepted = outcome.results[0]
    assert accepted.provider_canonical_url == "https://aggregator.example/copy"
    assert accepted.landing_url == "https://redirector.example/standard"
    assert accepted.alias_urls == ("https://standards.example/original",)


def test_hard_recency_filter_rejects_stale_missing_and_malformed_dates() -> None:
    provider = ScriptedProvider(
        {
            "current actuator": [
                payload(
                    result("Current", "https://current.example/a", published="2026-07-17"),
                    result("Stale", "https://stale.example/a", published="2024-01-01"),
                    result("Missing", "https://missing.example/a", published=None),
                    result("Malformed", "https://malformed.example/a", published="yesterday"),
                )
            ]
        }
    )

    outcome = client(provider).search_reliable(
        request("current actuator", recency="month", intent="current")
    )

    assert outcome.state == "partial"
    assert [item.title for item in outcome.results] == ["Current"]
    assert {failure.code for failure in outcome.failures} == {
        "malformed_publication_time",
        "missing_publication_time",
        "recency_filter_mismatch",
    }


def test_unknown_publication_times_are_retained_without_a_hard_recency_filter() -> None:
    provider = ScriptedProvider(
        {
            "actuator sources": [
                payload(
                    result("Reported", "https://reported.example/a"),
                    result("Missing", "https://missing.example/a", published=None),
                    result("Malformed", "https://malformed.example/a", published="yesterday"),
                )
            ]
        }
    )

    outcome = client(provider).search_reliable(request("actuator sources"))

    assert outcome.state == "complete"
    by_title = {item.title: item for item in outcome.results}
    assert by_title["Reported"].publication_time_state == "reported"
    assert by_title["Reported"].publication_time_reasons == (
        "provider_publication_time_parsed",
    )
    assert by_title["Missing"].publication_time is None
    assert by_title["Missing"].publication_time_state == "unknown"
    assert by_title["Missing"].publication_time_reasons == ("publication_time_missing",)
    assert by_title["Malformed"].publication_time is None
    assert by_title["Malformed"].publication_time_state == "unknown"
    assert by_title["Malformed"].publication_time_reasons == (
        "publication_time_malformed",
    )


def test_explicit_synonym_finds_useful_result_after_empty_first_query() -> None:
    provider = ScriptedProvider(
        {
            "linear guide preload": [payload()],
            "linear guide preload carriage": [
                payload(result("Carriage preload", "https://maker.example/preload"))
            ],
        }
    )

    outcome = client(provider).search_reliable(
        request(
            "linear guide preload",
            synonyms=("carriage",),
            budget=SearchBudgetV1(max_planned_queries=2, max_total_attempts=4),
        )
    )

    assert outcome.state == "complete"
    assert outcome.planned_query_count == outcome.completed_query_count == 2
    assert [call[0] for call in provider.calls] == [
        "linear guide preload",
        "linear guide preload carriage",
    ]
    assert outcome.results[0].query_ids == (outcome.plan.queries[1].query_id,)


def test_pdf_discovery_is_disclosed_ranked_and_never_claims_document_bytes() -> None:
    original = "servo drive datasheet"
    pdf_query = f"{original} filetype:pdf"
    official_query = f"{original} filetype:pdf site:manufacturer.example"
    official = result(
        "Servo drive datasheet PDF",
        "https://manufacturer.example/files/servo.pdf",
        source="Manufacturer",
        mime_type="application/pdf",
    )
    provider = ScriptedProvider(
        {
            original: [payload(result("SEO datasheet copy", "https://seo.example/servo"))],
            pdf_query: [payload(official)],
            official_query: [payload(official)],
        }
    )

    outcome = client(provider).search_reliable(
        request(
            original,
            intent="pdf",
            preferred_domains=("manufacturer.example",),
            budget=SearchBudgetV1(max_planned_queries=3, max_total_attempts=6),
        )
    )

    assert [query.purpose for query in outcome.plan.queries] == [
        "original",
        "pdf_discovery",
        "pdf_official_domain",
    ]
    assert outcome.results[0].media_hint == "pdf"
    assert "url_pdf_suffix" in outcome.results[0].media_hint_reasons
    assert outcome.results[0].document_sha256 is None
    assert outcome.results[0].query_ids == tuple(
        query.query_id for query in outcome.plan.queries[1:]
    )


def test_rate_limit_and_timeout_retry_with_one_stable_subrequest_id() -> None:
    retryable_rate_limit = ResearchProviderError(
        "rate limited",
        code="rate_limited",
        retryable=True,
        status_code=429,
    )
    provider = ScriptedProvider(
        {
            "bearing standard": [
                retryable_rate_limit,
                TimeoutError("fixture timeout"),
                payload(result("Bearing standard", "https://standards.example/bearing")),
            ]
        }
    )
    sleeps: list[float] = []

    outcome = client(provider).search_reliable(
        request("bearing standard"),
        sleeper=sleeps.append,
        jitter=lambda _query, _attempt, _base: 0.0,
    )

    assert outcome.state == "complete"
    assert [attempt.failure_code for attempt in outcome.attempts] == [
        "rate_limited",
        "provider_timeout",
        None,
    ]
    assert len({call[2] for call in provider.calls}) == 1
    assert outcome.attempt_count == outcome.provider_call_count == 3
    assert round(sum(sleeps), 4) == 0.6


def test_malformed_query_response_does_not_retry_and_other_query_is_partial_success() -> None:
    provider = ScriptedProvider(
        {
            "thread specification": [{"search_result": "bad"}],
            "thread specification screw": [
                payload(result("Screw standard", "https://standards.example/screw"))
            ],
        }
    )

    outcome = client(provider).search_reliable(
        request(
            "thread specification",
            synonyms=("screw",),
            budget=SearchBudgetV1(max_planned_queries=2, max_total_attempts=4),
        )
    )

    assert outcome.state == "partial"
    assert outcome.provider_call_count == 2
    assert [attempt.attempt_number for attempt in outcome.attempts] == [1, 1]
    assert outcome.results[0].title == "Screw standard"
    assert "query_failed" in outcome.partial_reasons


def test_one_unsafe_result_is_dropped_without_destroying_safe_results() -> None:
    provider = ScriptedProvider(
        {
            "safe source": [
                payload(
                    result("Unsafe", "https://127.0.0.1/private"),
                    result("Safe", "https://public.example/source"),
                )
            ]
        }
    )

    outcome = client(provider).search_reliable(request("safe source"))

    assert outcome.state == "partial"
    assert [item.title for item in outcome.results] == ["Safe"]
    assert outcome.failures[0].code == "unsafe_result_url"
    assert outcome.attempts[0].provider_result_count == 2
    assert outcome.attempts[0].accepted_result_count == 1


def test_cancellation_propagates_during_retry_backoff() -> None:
    provider = ScriptedProvider(
        {
            "cancel search": [
                ResearchProviderError(
                    "busy",
                    code="rate_limited",
                    retryable=True,
                )
            ]
        }
    )
    canceled = [False]

    def sleeper(_delay: float) -> None:
        canceled[0] = True

    outcome = client(provider).search_reliable(
        request("cancel search"),
        cancel=lambda: canceled[0],
        sleeper=sleeper,
        jitter=lambda _query, _attempt, _base: 0.0,
    )

    assert outcome.state == "canceled"
    assert outcome.provider_call_count == 1
    assert "canceled" in outcome.partial_reasons


def test_absolute_deadline_stops_before_provider_work() -> None:
    provider = ScriptedProvider({"deadline search": [payload()]})

    outcome = client(provider).search_reliable(
        request("deadline search"),
        deadline=5.0,
        monotonic=lambda: 5.0,
    )

    assert outcome.state == "failed"
    assert outcome.provider_call_count == 0
    assert outcome.partial_reasons == ("deadline_exceeded", "plan_incomplete")


def test_complete_outcomes_use_privacy_partitioned_ttl_cache_and_expire() -> None:
    provider = ScriptedProvider(
        {
            "cache search": [
                payload(result("Cached source", "https://cache.example/source")),
                payload(result("Fresh source", "https://cache.example/fresh")),
            ]
        }
    )
    service = client(provider)
    monotonic_now = [10.0]
    search_request = request("cache search", cache_enabled=True, cache_ttl_seconds=5)

    first = service.search_reliable(search_request, monotonic=lambda: monotonic_now[0])
    same_partition = replace(search_request, request_id="request-search-v1-retry")
    second = service.search_reliable(same_partition, monotonic=lambda: monotonic_now[0])
    monotonic_now[0] = 16.0
    third = service.search_reliable(search_request, monotonic=lambda: monotonic_now[0])

    assert first.cache_status == "stored"
    assert second.cache_status == "hit"
    assert second.provider_call_count == second.attempt_count == 0
    assert second.request_id == "request-search-v1-retry"
    assert second.results[0].attempt_ids == ()
    assert third.cache_status == "refreshed"
    assert third.results[0].title == "Fresh source"
    assert len(provider.calls) == 2

    other_partition = replace(search_request, privacy_partition="another-workspace")
    service.search_reliable(other_partition, monotonic=lambda: monotonic_now[0])
    assert len(provider.calls) == 3


def test_same_source_duplicates_do_not_become_independent_corroboration() -> None:
    citation = ClaimCitation(
        citation_id="cite-a",
        claim_id="claim-a",
        canonical_url="https://manufacturer.example/a",
        domain="manufacturer.example",
        title="Datasheet A",
        content_hash="a" * 64,
        request_id="read-a",
        retrieved_at=NOW,
        source_excerpt="Hole diameter is 4 mm.",
    )
    first = CandidateFact(
        claim_id="claim-a",
        claim="Hole diameter is 4 mm.",
        value="4 mm",
        engineering_relevance="hole diameter",
        source_quality="preferred_primary",
        geometrically_verified=False,
        status="candidate",
        citations=(citation,),
    )
    duplicate = replace(
        first,
        claim_id="claim-b",
        citations=(
            replace(
                citation,
                citation_id="cite-b",
                claim_id="claim-b",
                canonical_url="https://manufacturer.example/mirror",
                content_hash="b" * 64,
            ),
        ),
    )

    comparison = compare_sources((first, duplicate))[0]

    assert comparison.status == "single_source_candidate"
    assert "one independent source domain" in comparison.rationale
