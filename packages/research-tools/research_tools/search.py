"""Deterministic, bounded, provenance-first search policy v1."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from .contracts import (
    SEARCH_CONTRACT_VERSION,
    SEARCH_POLICY_VERSION,
    SEARCH_RANKER_VERSION,
    PlannedQueryV1,
    RankedSearchResultV1,
    ReliableSearchOutcomeV1,
    SearchAttemptV1,
    SearchCapabilitiesV1,
    SearchFailureV1,
    SearchPlanV1,
    SearchRequestV1,
)
from .provider import MissingResearchKeyError, ResearchProvider, ResearchProviderError
from .urls import (
    Resolver,
    UnsafeDestinationError,
    canonicalize_public_https,
    tracking_dedupe_key,
)

CancelProbe = Callable[[], bool]
Monotonic = Callable[[], float]
Sleeper = Callable[[float], None]
Jitter = Callable[[str, int, float], float]
WallClock = Callable[[], str]

_SPACE = re.compile(r"\s+")
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.+-]*", re.IGNORECASE)
_DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_PDF_TITLE = re.compile(r"(?:\bpdf\b|datasheet|data\s+sheet|whitepaper|manual)", re.IGNORECASE)
_BACKOFF_SECONDS = (0.1, 0.5)
_RECENCY_DAYS = {"day": 1, "week": 7, "month": 31, "year": 366}
_CACHE_MAX_ENTRIES = 32
_CACHE_MAX_BYTES = 2_000_000


class _ResultRejected(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _SearchStop(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class _ClassifiedError:
    code: str
    message: str
    retryable: bool
    unavailable: bool = False


@dataclass(frozen=True, slots=True)
class _CacheRecord:
    expires_at: float
    size_bytes: int
    outcome: ReliableSearchOutcomeV1


def _sha256(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _normalise_query(value: str) -> str:
    cleaned = _SPACE.sub(" ", value).strip()
    if not cleaned or "\x00" in cleaned or len(cleaned.encode("utf-8")) > 1_000:
        raise ValueError("search query is invalid or too large")
    return cleaned


def _normalise_domain(value: str) -> str:
    if not isinstance(value, str) or "://" in value or any(
        marker in value for marker in "/\\@:*?#[]"
    ):
        raise ValueError("search domain filter is invalid")
    try:
        domain = value.strip().rstrip(".").encode("idna").decode("ascii").casefold()
    except UnicodeError as exc:
        raise ValueError("search domain filter is invalid") from exc
    if not domain or len(domain) > 253 or any(
        not _DOMAIN_LABEL.fullmatch(label) for label in domain.split(".")
    ):
        raise ValueError("search domain filter is invalid")
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        return domain
    raise ValueError("search domain filters cannot be IP literals")


def _normalise_domains(values: tuple[str, ...]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        domain = _normalise_domain(value)
        if domain not in seen:
            result.append(domain)
            seen.add(domain)
    return tuple(result)


def _matches_domain(host: str, domains: tuple[str, ...]) -> bool:
    return not domains or any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _provider_text(
    value: Any,
    *,
    field: str,
    maximum: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise _ResultRejected("malformed_result", f"provider {field} is invalid")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        raise _ResultRejected("malformed_result", f"provider {field} is empty")
    if len(cleaned.encode("utf-8")) > maximum:
        raise _ResultRejected("oversized_result", f"provider {field} exceeded its bound")
    return cleaned


def _publication_time(value: Any) -> tuple[str | None, datetime | None, str | None]:
    if value is None:
        return None, None, None
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 160:
        return None, None, "malformed_publication_time"
    published = value.strip()
    try:
        if len(published) == 10:
            parsed_date = date.fromisoformat(published)
            parsed = datetime.combine(parsed_date, datetime.min.time(), tzinfo=UTC)
        else:
            parsed = datetime.fromisoformat(published.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timezone required")
            parsed = parsed.astimezone(UTC)
    except ValueError:
        return None, None, "malformed_publication_time"
    return published, parsed, None


def _retrieval_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError("search wall clock returned an invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("search wall clock timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


def _media_hint(
    *,
    candidate_url: str,
    title: str,
    media_type: Any,
    query_purpose: str,
) -> tuple[str, tuple[str, ...]]:
    reasons: list[str] = []
    path = urlsplit(candidate_url).path.casefold()
    declared = media_type.strip().casefold() if isinstance(media_type, str) else ""
    if path.endswith(".pdf"):
        reasons.append("url_pdf_suffix")
    if declared.split(";", 1)[0] == "application/pdf":
        reasons.append("provider_pdf_media_type_unverified")
    if _PDF_TITLE.search(title):
        reasons.append("title_pdf_signal")
    if query_purpose.startswith("pdf"):
        reasons.append("pdf_query_variant")
    if any(reason != "pdf_query_variant" for reason in reasons):
        return "pdf", tuple(reasons)
    if path.endswith((".html", ".htm")) or declared.startswith("text/html"):
        return "html", tuple(reasons or ["html_signal"])
    return "unknown", tuple(reasons)


def _default_jitter(query_id: str, attempt_number: int, base_delay: float) -> float:
    digest = hashlib.sha256(f"{query_id}:{attempt_number}".encode()).digest()
    fraction = int.from_bytes(digest[:2], "big") / 65_535
    return base_delay * 0.25 * fraction


class ReliableSearchEngine:
    """Execute a small disclosed plan with deterministic ranking and failure isolation."""

    def __init__(
        self,
        provider: ResearchProvider,
        *,
        resolver: Resolver,
        wall_clock: WallClock,
        max_provider_results: int = 20,
    ) -> None:
        if (
            isinstance(max_provider_results, bool)
            or not isinstance(max_provider_results, int)
            or not 1 <= max_provider_results <= 50
        ):
            raise ValueError("max_provider_results is outside its bound")
        self._provider = provider
        self._resolver = resolver
        self._wall_clock = wall_clock
        self._max_provider_results = max_provider_results
        self._provider_id = str(getattr(provider, "provider_id", type(provider).__name__))[:160]
        self._provider_version = str(getattr(provider, "provider_version", "unknown"))[:160]
        self._cache: OrderedDict[str, _CacheRecord] = OrderedDict()
        self._cache_bytes = 0
        self._cache_lock = threading.RLock()

    def capabilities(self) -> SearchCapabilitiesV1:
        return SearchCapabilitiesV1(
            available=True,
            provider_id=self._provider_id,
            provider_version=self._provider_version,
            max_results=self._max_provider_results,
        )

    def plan(self, request: SearchRequestV1) -> SearchPlanV1:
        question = _normalise_query(request.query)
        domains = _normalise_domains(request.domain_filters)
        preferred = _normalise_domains(request.preferred_domains)
        variants: list[tuple[str, str]] = [(question, "original")]
        if request.intent == "pdf":
            variants.append((f"{question} filetype:pdf", "pdf_discovery"))
            site = (preferred or domains)
            if site:
                variants.append(
                    (
                        f"{question} filetype:pdf site:{site[0]}",
                        "pdf_official_domain",
                    )
                )
        for phrase in request.exact_phrases:
            cleaned = _normalise_query(phrase)
            variants.append((f'{question} "{cleaned}"', "exact_phrase"))
        for synonym in request.synonyms:
            cleaned = _normalise_query(synonym)
            variants.append((f"{question} {cleaned}", "explicit_synonym"))
        if domains and request.intent != "pdf":
            variants.append((f"{question} site:{domains[0]}", "domain_constrained"))

        unique: list[tuple[str, str]] = []
        seen: set[str] = set()
        for text, purpose in variants:
            try:
                normalized = _normalise_query(text)
            except ValueError:
                if purpose == "original":
                    raise
                continue
            key = normalized.casefold()
            if key in seen:
                continue
            unique.append((normalized, purpose))
            seen.add(key)
            if len(unique) >= request.budget.max_planned_queries:
                break
        payload = {
            "contract_version": SEARCH_CONTRACT_VERSION,
            "policy_version": SEARCH_POLICY_VERSION,
            "question": question,
            "queries": unique,
            "domains": domains,
            "preferred": preferred,
            "recency": request.recency,
            "intent": request.intent,
        }
        plan_id = f"plan-{_sha256(_canonical_json(payload))[:24]}"
        queries = tuple(
            PlannedQueryV1(f"{plan_id}:q{index:02d}", text, purpose)
            for index, (text, purpose) in enumerate(unique, start=1)
        )
        return SearchPlanV1(plan_id, question, queries)

    def search(
        self,
        request: SearchRequestV1,
        *,
        cancel: CancelProbe | None = None,
        deadline: float | None = None,
        monotonic: Monotonic = time.monotonic,
        sleeper: Sleeper = time.sleep,
        jitter: Jitter = _default_jitter,
    ) -> ReliableSearchOutcomeV1:
        cancel_probe = cancel or (lambda: False)
        if deadline is not None and (
            isinstance(deadline, bool)
            or not isinstance(deadline, (int, float))
            or not math.isfinite(deadline)
        ):
            raise ValueError("deadline must be an absolute finite monotonic time")
        domains = _normalise_domains(request.domain_filters)
        preferred_domains = _normalise_domains(request.preferred_domains)
        plan = self.plan(request)
        initial_stop = self._stop_code(cancel_probe, deadline, monotonic)
        if initial_stop is not None:
            retrieved_at = self._wall_clock()
            return ReliableSearchOutcomeV1(
                state="canceled" if initial_stop == "canceled" else "failed",
                request_id=request.request_id,
                plan=plan,
                provider_id=self._provider_id,
                provider_version=self._provider_version,
                retrieval_time=retrieved_at,
                results=(),
                attempts=(),
                failures=(),
                partial_reasons=(initial_stop, "plan_incomplete"),
                planned_query_count=len(plan.queries),
                completed_query_count=0,
                attempt_count=0,
                provider_call_count=0,
                candidate_count=0,
                duplicate_count=0,
                cache_status="disabled" if not request.cache_enabled else "miss",
                cache_ttl_seconds=request.cache_ttl_seconds,
            )
        cache_key = self._cache_key(request, plan, domains, preferred_domains)
        cache_status = "disabled"
        if request.cache_enabled and request.cache_ttl_seconds > 0:
            cached, cache_status = self._cache_get(cache_key, monotonic())
            if cached is not None:
                return replace(
                    cached,
                    request_id=request.request_id,
                    results=tuple(replace(item, attempt_ids=()) for item in cached.results),
                    attempts=(),
                    attempt_count=0,
                    provider_call_count=0,
                    cache_status="hit",
                )

        retrieved_at = self._wall_clock()
        retrieval_now = _retrieval_datetime(retrieved_at)
        attempts: list[SearchAttemptV1] = []
        failures: list[SearchFailureV1] = []
        candidates: list[RankedSearchResultV1] = []
        partial_reasons: set[str] = set()
        completed_queries = 0
        provider_calls = 0
        explicit_cancel = False
        unavailable = False
        stop_all = False

        for planned in plan.queries:
            stop_code = self._stop_code(cancel_probe, deadline, monotonic)
            if stop_code is not None:
                partial_reasons.add(stop_code)
                explicit_cancel = stop_code == "canceled"
                break
            if len(attempts) >= request.budget.max_total_attempts:
                partial_reasons.add("attempt_budget_exhausted")
                break
            subrequest_id = f"search-{_sha256(request.request_id, planned.query_id)[:32]}"
            query_complete = False
            provider_count = min(
                self._max_provider_results,
                request.budget.max_candidates,
                max(request.budget.results_per_query, request.budget.results_per_query * 2),
            )
            for attempt_number in range(1, request.budget.max_attempts_per_query + 1):
                if len(attempts) >= request.budget.max_total_attempts:
                    partial_reasons.add("attempt_budget_exhausted")
                    break
                stop_code = self._stop_code(cancel_probe, deadline, monotonic)
                if stop_code is not None:
                    partial_reasons.add(stop_code)
                    explicit_cancel = stop_code == "canceled"
                    stop_all = True
                    break
                attempt_id = f"{subrequest_id}:a{attempt_number}"
                try:
                    provider_calls += 1
                    payload = self._provider.search(
                        planned.text,
                        count=provider_count,
                        request_id=subrequest_id,
                    )
                    if not isinstance(payload, Mapping):
                        raise ResearchProviderError("provider search response must be an object")
                    raw_results = payload.get("search_result")
                    if not isinstance(raw_results, list) or len(raw_results) > provider_count:
                        raise ResearchProviderError(
                            "provider search_result violated the result bound"
                        )
                    accepted_before = len(candidates)
                    dropped = False
                    for result_index, raw in enumerate(raw_results):
                        if len(candidates) >= request.budget.max_candidates:
                            partial_reasons.add("candidate_budget_exhausted")
                            dropped = True
                            break
                        try:
                            candidate = self._candidate(
                                raw,
                                request=request,
                                planned=planned,
                                attempt_id=attempt_id,
                                result_index=result_index,
                                domains=domains,
                                preferred_domains=preferred_domains,
                                retrieved_at=retrieved_at,
                                retrieval_now=retrieval_now,
                            )
                        except _ResultRejected as exc:
                            dropped = True
                            partial_reasons.add("result_rejected")
                            failures.append(
                                self._failure(
                                    request.request_id,
                                    exc.code,
                                    exc.message,
                                    retryable=False,
                                    scope="result",
                                    query_id=planned.query_id,
                                    attempt_id=attempt_id,
                                    result_index=result_index,
                                )
                            )
                            continue
                        candidates.append(candidate)
                    accepted = len(candidates) - accepted_before
                    status = "empty" if not raw_results else "success"
                    attempts.append(
                        SearchAttemptV1(
                            attempt_id,
                            planned.query_id,
                            subrequest_id,
                            attempt_number,
                            status,
                            len(raw_results),
                            accepted,
                            1,
                        )
                    )
                    query_complete = True
                    completed_queries += 1
                    if dropped:
                        partial_reasons.add("query_results_incomplete")
                    post_call_stop = self._stop_code(cancel_probe, deadline, monotonic)
                    if post_call_stop is not None:
                        partial_reasons.add(post_call_stop)
                        explicit_cancel = post_call_stop == "canceled"
                        stop_all = True
                    break
                except Exception as exc:  # provider boundary: typed below
                    classified = self._classify_error(exc)
                    attempts.append(
                        SearchAttemptV1(
                            attempt_id,
                            planned.query_id,
                            subrequest_id,
                            attempt_number,
                            "failed",
                            0,
                            0,
                            1,
                            classified.code,
                            classified.retryable,
                        )
                    )
                    failures.append(
                        self._failure(
                            request.request_id,
                            classified.code,
                            classified.message,
                            retryable=classified.retryable,
                            scope="attempt",
                            query_id=planned.query_id,
                            attempt_id=attempt_id,
                        )
                    )
                    if classified.unavailable:
                        unavailable = True
                        partial_reasons.add("provider_unavailable")
                        stop_all = True
                        break
                    can_retry = (
                        classified.retryable
                        and attempt_number < request.budget.max_attempts_per_query
                        and len(attempts) < request.budget.max_total_attempts
                    )
                    if not can_retry:
                        partial_reasons.add("query_failed")
                        break
                    base_delay = _BACKOFF_SECONDS[min(attempt_number - 1, len(_BACKOFF_SECONDS) - 1)]
                    extra = jitter(planned.query_id, attempt_number, base_delay)
                    if (
                        isinstance(extra, bool)
                        or not isinstance(extra, (int, float))
                        or not math.isfinite(extra)
                        or not 0 <= extra <= base_delay
                    ):
                        raise ValueError("jitter returned an invalid delay")
                    try:
                        self._sleep_with_cancel(
                            base_delay + float(extra),
                            cancel_probe,
                            deadline,
                            monotonic,
                            sleeper,
                        )
                    except _SearchStop as stopped:
                        partial_reasons.add(stopped.code)
                        explicit_cancel = stopped.code == "canceled"
                        stop_all = True
                        break
            if not query_complete and not stop_all:
                partial_reasons.add("query_incomplete")
            if stop_all:
                break

        if completed_queries < len(plan.queries):
            partial_reasons.add("plan_incomplete")

        deduped, duplicate_count = self._deduplicate(candidates)
        ranked = self._rank_with_diversity(deduped, request.budget.max_results)
        if explicit_cancel and not ranked:
            state = "canceled"
        elif unavailable and not ranked:
            state = "unavailable"
        elif partial_reasons:
            state = "partial" if ranked or completed_queries else "failed"
        else:
            state = "complete"
        outcome = ReliableSearchOutcomeV1(
            state=state,
            request_id=request.request_id,
            plan=plan,
            provider_id=self._provider_id,
            provider_version=self._provider_version,
            retrieval_time=retrieved_at,
            results=ranked,
            attempts=tuple(attempts),
            failures=tuple(failures),
            partial_reasons=tuple(sorted(partial_reasons)),
            planned_query_count=len(plan.queries),
            completed_query_count=completed_queries,
            attempt_count=len(attempts),
            provider_call_count=provider_calls,
            candidate_count=len(candidates),
            duplicate_count=duplicate_count,
            cache_status=cache_status,
            cache_ttl_seconds=request.cache_ttl_seconds,
        )
        if state == "complete" and request.cache_enabled and request.cache_ttl_seconds > 0:
            stored_status = "refreshed" if cache_status == "expired" else "stored"
            outcome = replace(outcome, cache_status=stored_status)
            self._cache_put(
                cache_key,
                outcome,
                monotonic() + request.cache_ttl_seconds,
            )
        return outcome

    def _candidate(
        self,
        raw: Any,
        *,
        request: SearchRequestV1,
        planned: PlannedQueryV1,
        attempt_id: str,
        result_index: int,
        domains: tuple[str, ...],
        preferred_domains: tuple[str, ...],
        retrieved_at: str,
        retrieval_now: datetime,
    ) -> RankedSearchResultV1:
        if not isinstance(raw, Mapping):
            raise _ResultRejected("malformed_result", "provider result is not an object")
        provider_result_url = _provider_text(
            raw.get("link"), field="result URL", maximum=2_048
        )
        try:
            candidate_url = canonicalize_public_https(
                provider_result_url,
                resolver=self._resolver,
            )
        except (UnsafeDestinationError, ValueError) as exc:
            raise _ResultRejected(
                "unsafe_result_url",
                "provider result URL is not a permitted public HTTPS destination",
            ) from exc
        candidate_host = (urlsplit(candidate_url).hostname or "").casefold()
        if not _matches_domain(candidate_host, domains):
            raise _ResultRejected(
                "domain_filter_mismatch",
                "provider result did not satisfy the hard domain filter",
            )
        provider_canonical_url = self._optional_discovery_url(raw.get("canonical_url"))
        landing_url = self._optional_discovery_url(raw.get("landing_url"))

        title = _provider_text(raw.get("title"), field="title", maximum=500)
        snippet = _provider_text(
            raw.get("content", ""),
            field="snippet",
            maximum=4_000,
            allow_empty=True,
        )
        source = _provider_text(
            raw.get("media") or candidate_host,
            field="source",
            maximum=500,
        )
        published, parsed_publication, publication_error = _publication_time(
            raw.get("publish_date")
        )
        publication_time_state = "reported"
        publication_time_reasons = ("provider_publication_time_parsed",)
        if request.recency is not None:
            if publication_error is not None:
                raise _ResultRejected(
                    publication_error,
                    "provider publication time was malformed",
                )
            if parsed_publication is None:
                raise _ResultRejected(
                    "missing_publication_time",
                    "provider result could not satisfy the hard recency filter",
                )
            cutoff = retrieval_now - timedelta(days=_RECENCY_DAYS[request.recency])
            if not cutoff <= parsed_publication <= retrieval_now:
                raise _ResultRejected(
                    "recency_filter_mismatch",
                    "provider result did not satisfy the hard recency filter",
                )
        elif parsed_publication is None:
            publication_time_state = "unknown"
            publication_time_reasons = (
                "publication_time_malformed"
                if publication_error is not None
                else "publication_time_missing",
            )

        media_hint, media_reasons = _media_hint(
            candidate_url=candidate_url,
            title=title,
            media_type=raw.get("mime_type"),
            query_purpose=planned.purpose,
        )
        score, ranking_reasons = self._score(
            question=request.query,
            title=title,
            snippet=snippet,
            candidate_url=candidate_url,
            domain=candidate_host,
            preferred_domains=preferred_domains,
            hard_domains=domains,
            provider_rank=result_index + 1,
            intent=request.intent,
            media_hint=media_hint,
            publication_time=parsed_publication,
            retrieval_now=retrieval_now,
        )
        dedupe_key = tracking_dedupe_key(candidate_url)
        alias_urls = (candidate_url,)
        snippet_sha256 = hashlib.sha256(snippet.encode("utf-8")).hexdigest()
        record_payload = {
            "provider_id": self._provider_id,
            "title": title,
            "provider_result_url": provider_result_url,
            "candidate_url": candidate_url,
            "provider_canonical_url": provider_canonical_url,
            "landing_url": landing_url,
            "source": source,
            "snippet_sha256": snippet_sha256,
            "publication_time": published,
            "publication_time_state": publication_time_state,
            "publication_time_reasons": publication_time_reasons,
        }
        record_hash = hashlib.sha256(_canonical_json(record_payload).encode()).hexdigest()
        result_id = f"search-result-{_sha256(self._provider_id, dedupe_key)[:24]}"
        return RankedSearchResultV1(
            search_result_id=result_id,
            title=title,
            provider_result_url=provider_result_url,
            candidate_url=candidate_url,
            provider_canonical_url=provider_canonical_url,
            landing_url=landing_url,
            alias_urls=alias_urls,
            dedupe_key=dedupe_key,
            domain=candidate_host,
            source=source,
            snippet=snippet,
            publication_time=published,
            publication_time_state=publication_time_state,
            publication_time_reasons=publication_time_reasons,
            retrieval_time=retrieved_at,
            provider_id=self._provider_id,
            query_ids=(planned.query_id,),
            attempt_ids=(attempt_id,),
            best_provider_rank=result_index + 1,
            score=score,
            ranking_reasons=ranking_reasons,
            metadata_sha256=record_hash,
            snippet_sha256=snippet_sha256,
            media_hint=media_hint,
            media_hint_reasons=media_reasons,
        )

    def _optional_discovery_url(self, value: Any) -> str | None:
        if value is None:
            return None
        try:
            raw = _provider_text(value, field="URL alias", maximum=2_048)
            return canonicalize_public_https(raw, resolver=self._resolver)
        except (UnsafeDestinationError, ValueError):
            return None

    @staticmethod
    def _score(
        *,
        question: str,
        title: str,
        snippet: str,
        candidate_url: str,
        domain: str,
        preferred_domains: tuple[str, ...],
        hard_domains: tuple[str, ...],
        provider_rank: int,
        intent: str,
        media_hint: str,
        publication_time: datetime | None,
        retrieval_now: datetime,
    ) -> tuple[int, tuple[str, ...]]:
        reasons: list[str] = []
        score = max(0, 21 - provider_rank)
        reasons.append("provider_rank")
        query_tokens = set(_TOKEN.findall(question.casefold()))
        title_tokens = set(_TOKEN.findall(title.casefold()))
        corpus_tokens = set(_TOKEN.findall(f"{title} {snippet} {candidate_url}".casefold()))
        if question.casefold() in title.casefold():
            score += 40
            reasons.append("exact_question_in_title")
        if query_tokens:
            overlap = len(query_tokens & corpus_tokens) / len(query_tokens)
            score += round(overlap * 30)
            if overlap:
                reasons.append("query_term_overlap")
            if query_tokens.issubset(title_tokens):
                score += 20
                reasons.append("all_query_terms_in_title")
        if _matches_domain(domain, preferred_domains) and preferred_domains:
            score += 50
            reasons.append("preferred_domain")
        if hard_domains:
            score += 10
            reasons.append("hard_domain_match")
        if domain.endswith(".gov") or domain.endswith(".edu"):
            score += 20
            reasons.append("institutional_domain")
        if intent == "primary" and (
            _matches_domain(domain, preferred_domains)
            or domain.endswith(".gov")
            or domain.endswith(".edu")
        ):
            score += 15
            reasons.append("primary_source_intent")
        if intent == "pdf" and media_hint == "pdf":
            score += 25
            reasons.append("pdf_intent_match")
        if (
            publication_time is not None
            and retrieval_now - timedelta(days=366) <= publication_time <= retrieval_now
        ):
            score += 10
            reasons.append("recent_publication")
        return score, tuple(reasons)

    def _deduplicate(
        self,
        candidates: list[RankedSearchResultV1],
    ) -> tuple[tuple[RankedSearchResultV1, ...], int]:
        groups: list[list[RankedSearchResultV1]] = []
        group_keys: list[set[str]] = []
        for candidate in candidates:
            keys = {candidate.dedupe_key}
            matches = [index for index, known in enumerate(group_keys) if known & keys]
            if not matches:
                groups.append([candidate])
                group_keys.append(keys)
                continue
            target = matches[0]
            groups[target].append(candidate)
            group_keys[target].update(keys)
            for index in reversed(matches[1:]):
                groups[target].extend(groups.pop(index))
                group_keys[target].update(group_keys.pop(index))
        merged = tuple(self._merge_group(group) for group in groups)
        return merged, len(candidates) - len(merged)

    @staticmethod
    def _merge_group(
        group: list[RankedSearchResultV1],
    ) -> RankedSearchResultV1:
        best = min(group, key=lambda item: (-item.score, item.best_provider_rank, item.search_result_id))
        query_ids = tuple(sorted({item for result in group for item in result.query_ids}))
        attempt_ids = tuple(sorted({item for result in group for item in result.attempt_ids}))
        aliases = tuple(sorted({item for result in group for item in result.alias_urls}))
        reasons = set(best.ranking_reasons)
        score = best.score
        if len(query_ids) > 1:
            score += 5
            reasons.add("multi_query_discovery")
        media_reasons = tuple(
            sorted({item for result in group for item in result.media_hint_reasons})
        )
        media_hint = "pdf" if any(item.media_hint == "pdf" for item in group) else best.media_hint
        payload = {
            "member_records": sorted(item.metadata_sha256 for item in group),
            "aliases": aliases,
        }
        record_hash = hashlib.sha256(_canonical_json(payload).encode()).hexdigest()
        return replace(
            best,
            alias_urls=aliases,
            query_ids=query_ids,
            attempt_ids=attempt_ids,
            score=score,
            ranking_reasons=tuple(sorted(reasons)),
            metadata_sha256=record_hash,
            media_hint=media_hint,
            media_hint_reasons=media_reasons,
        )

    @staticmethod
    def _rank_with_diversity(
        candidates: tuple[RankedSearchResultV1, ...],
        limit: int,
    ) -> tuple[RankedSearchResultV1, ...]:
        remaining = list(candidates)
        selected: list[RankedSearchResultV1] = []
        domain_counts: dict[str, int] = {}
        while remaining and len(selected) < limit:
            def key(item: RankedSearchResultV1) -> tuple[int, int, str]:
                penalty = domain_counts.get(item.domain, 0) * 12
                return (-(item.score - penalty), item.best_provider_rank, item.search_result_id)

            chosen = min(remaining, key=key)
            remaining.remove(chosen)
            penalty = domain_counts.get(chosen.domain, 0) * 12
            if penalty:
                chosen = replace(
                    chosen,
                    score=chosen.score - penalty,
                    ranking_reasons=tuple(
                        sorted({*chosen.ranking_reasons, "domain_diversity_penalty"})
                    ),
                )
            selected.append(chosen)
            domain_counts[chosen.domain] = domain_counts.get(chosen.domain, 0) + 1
        return tuple(selected)

    @staticmethod
    def _classify_error(exc: Exception) -> _ClassifiedError:
        if isinstance(exc, MissingResearchKeyError):
            return _ClassifiedError(
                "provider_unavailable",
                "search provider capability is unavailable",
                False,
                True,
            )
        if isinstance(exc, ResearchProviderError):
            return _ClassifiedError(
                exc.code,
                "search provider failed safely",
                exc.retryable,
            )
        if isinstance(exc, TimeoutError):
            return _ClassifiedError("provider_timeout", "search provider timed out", True)
        if isinstance(exc, (ConnectionError, OSError)):
            return _ClassifiedError(
                "provider_network_error",
                "search provider transport failed",
                True,
            )
        return _ClassifiedError(
            "provider_failure",
            "search provider failed safely",
            False,
        )

    @staticmethod
    def _failure(
        request_id: str,
        code: str,
        message: str,
        *,
        retryable: bool,
        scope: str,
        query_id: str | None = None,
        attempt_id: str | None = None,
        result_index: int | None = None,
    ) -> SearchFailureV1:
        digest = _sha256(
            request_id,
            code,
            scope,
            query_id or "",
            attempt_id or "",
            "" if result_index is None else str(result_index),
        )
        return SearchFailureV1(
            f"failure-{digest[:24]}",
            code,
            message[:256],
            retryable,
            scope,
            query_id,
            attempt_id,
            result_index,
        )

    @staticmethod
    def _stop_code(
        cancel: CancelProbe,
        deadline: float | None,
        monotonic: Monotonic,
    ) -> str | None:
        if cancel():
            return "canceled"
        if deadline is not None and monotonic() >= deadline:
            return "deadline_exceeded"
        return None

    @classmethod
    def _sleep_with_cancel(
        cls,
        delay: float,
        cancel: CancelProbe,
        deadline: float | None,
        monotonic: Monotonic,
        sleeper: Sleeper,
    ) -> None:
        remaining = delay
        while remaining > 0:
            stop_code = cls._stop_code(cancel, deadline, monotonic)
            if stop_code is not None:
                raise _SearchStop(stop_code)
            chunk = min(0.05, remaining)
            if deadline is not None:
                available = deadline - monotonic()
                if available <= 0:
                    raise _SearchStop("deadline_exceeded")
                chunk = min(chunk, available)
            sleeper(chunk)
            remaining -= chunk
        stop_code = cls._stop_code(cancel, deadline, monotonic)
        if stop_code is not None:
            raise _SearchStop(stop_code)

    def _cache_key(
        self,
        request: SearchRequestV1,
        plan: SearchPlanV1,
        domains: tuple[str, ...],
        preferred_domains: tuple[str, ...],
    ) -> str:
        value = {
            "contract_version": SEARCH_CONTRACT_VERSION,
            "policy_version": SEARCH_POLICY_VERSION,
            "ranker_version": SEARCH_RANKER_VERSION,
            "provider_id": self._provider_id,
            "provider_version": self._provider_version,
            "privacy_partition": request.privacy_partition,
            "question": plan.question,
            "queries": [(item.text, item.purpose) for item in plan.queries],
            "domains": domains,
            "preferred_domains": preferred_domains,
            "recency": request.recency,
            "intent": request.intent,
            "budget": request.budget.to_dict(),
            "cache_ttl_seconds": request.cache_ttl_seconds,
        }
        return hashlib.sha256(_canonical_json(value).encode()).hexdigest()

    def _cache_get(
        self,
        key: str,
        now: float,
    ) -> tuple[ReliableSearchOutcomeV1 | None, str]:
        with self._cache_lock:
            record = self._cache.get(key)
            if record is None:
                return None, "miss"
            if not isinstance(record, _CacheRecord) or record.expires_at <= now:
                if isinstance(record, _CacheRecord):
                    self._cache_bytes -= record.size_bytes
                self._cache.pop(key, None)
                return None, "expired"
            self._cache.move_to_end(key)
            return record.outcome, "hit"

    def _cache_put(
        self,
        key: str,
        outcome: ReliableSearchOutcomeV1,
        expires_at: float,
    ) -> None:
        encoded = _canonical_json(outcome.to_dict()).encode("utf-8")
        if len(encoded) > _CACHE_MAX_BYTES:
            return
        record = _CacheRecord(expires_at, len(encoded), outcome)
        with self._cache_lock:
            previous = self._cache.pop(key, None)
            if previous is not None:
                self._cache_bytes -= previous.size_bytes
            self._cache[key] = record
            self._cache_bytes += record.size_bytes
            while (
                len(self._cache) > _CACHE_MAX_ENTRIES
                or self._cache_bytes > _CACHE_MAX_BYTES
            ):
                _old_key, old = self._cache.popitem(last=False)
                self._cache_bytes -= old.size_bytes


__all__ = ["ReliableSearchEngine"]
