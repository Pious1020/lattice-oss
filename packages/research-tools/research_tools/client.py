"""Bounded search and reader orchestration over an injected provider."""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .contracts import (
    ReadDocument,
    ReliableSearchOutcomeV1,
    SearchCapabilitiesV1,
    SearchRequestV1,
    SearchResponse,
    SearchResult,
)
from .provider import ResearchProvider, ResearchProviderError
from .search import CancelProbe, Jitter, Monotonic, ReliableSearchEngine, Sleeper
from .urls import Resolver, canonicalize_public_https, default_resolver, validate_redirect_chain

_ALLOWED_READER_MIME = frozenset({"text/plain", "text/markdown", "text/html"})
_SCRIPT_BLOCK = re.compile(r"<script\b[^>]*>.*?</script\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class ResearchPolicy:
    max_query_chars: int = 1_000
    max_results: int = 20
    max_title_chars: int = 500
    max_snippet_chars: int = 4_000
    max_document_bytes: int = 1_000_000
    max_document_chars: int = 250_000
    max_redirects: int = 5

    def __post_init__(self) -> None:
        values = tuple(self.__dict__.values())
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in values):
            raise ValueError("research policy bounds must be positive integers")
        if self.max_results > 50 or self.max_document_bytes > 2_000_000:
            raise ValueError("research policy exceeds hard safety bounds")


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _bounded_text(value: Any, limit: int, *, field: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ResearchProviderError(f"provider {field} must be text")
    cleaned = value.replace("\x00", "").strip()
    if not cleaned and not allow_empty:
        raise ResearchProviderError(f"provider {field} is empty")
    if len(cleaned) > limit:
        raise ResearchProviderError(f"provider {field} exceeded its bound")
    return cleaned


def _content_hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _request_id(value: Any, fallback: str) -> str:
    if value is None:
        return fallback
    return _bounded_text(value, 160, field="request_id")


class SafeResearchClient:
    def __init__(
        self,
        provider: ResearchProvider,
        *,
        policy: ResearchPolicy | None = None,
        resolver: Resolver = default_resolver,
        clock: Any = _now,
    ) -> None:
        self._provider = provider
        self.policy = policy or ResearchPolicy()
        self._resolver = resolver
        self._clock = clock
        self._reliable_search = ReliableSearchEngine(
            provider,
            resolver=resolver,
            wall_clock=clock,
            max_provider_results=self.policy.max_results,
        )

    def capabilities(self) -> SearchCapabilitiesV1:
        """Return the additive v1 search-policy capability snapshot."""

        return self._reliable_search.capabilities()

    def search_capabilities(self) -> SearchCapabilitiesV1:
        """Compatibility spelling for callers that namespace service capabilities."""

        return self.capabilities()

    def search_reliable(
        self,
        request: SearchRequestV1,
        *,
        cancel: CancelProbe | None = None,
        deadline: float | None = None,
        monotonic: Monotonic | None = None,
        sleeper: Sleeper | None = None,
        jitter: Jitter | None = None,
    ) -> ReliableSearchOutcomeV1:
        """Execute bounded search v1 without changing legacy ``search`` semantics."""

        kwargs: dict[str, Any] = {"cancel": cancel, "deadline": deadline}
        if monotonic is not None:
            kwargs["monotonic"] = monotonic
        if sleeper is not None:
            kwargs["sleeper"] = sleeper
        if jitter is not None:
            kwargs["jitter"] = jitter
        return self._reliable_search.search(request, **kwargs)

    def search(self, query: str, *, count: int = 10, request_id: str | None = None) -> SearchResponse:
        query = _bounded_text(query, self.policy.max_query_chars, field="query")
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= self.policy.max_results:
            raise ValueError("count is outside the configured result bound")
        supplied_id = request_id or uuid.uuid4().hex
        supplied_id = _bounded_text(supplied_id, 160, field="request_id")
        retrieved_at = self._clock()
        payload = self._provider.search(query, count=count, request_id=supplied_id)
        raw_results = payload.get("search_result")
        if not isinstance(raw_results, list) or len(raw_results) > count:
            raise ResearchProviderError("provider search_result violated the result bound")
        response_id = _request_id(payload.get("request_id", payload.get("id")), supplied_id)
        results: list[SearchResult] = []
        for raw in raw_results:
            if not isinstance(raw, dict):
                raise ResearchProviderError("provider search result must be an object")
            canonical_url = canonicalize_public_https(
                _bounded_text(raw.get("link"), 2_048, field="result URL"),
                resolver=self._resolver,
            )
            title = _bounded_text(raw.get("title"), self.policy.max_title_chars, field="title")
            snippet = _bounded_text(
                raw.get("content", ""),
                self.policy.max_snippet_chars,
                field="snippet",
                allow_empty=True,
            )
            domain = urlsplit(canonical_url).hostname or ""
            source = _bounded_text(
                raw.get("media") or domain,
                self.policy.max_title_chars,
                field="source",
            )
            published = raw.get("publish_date")
            if published is not None:
                published = _bounded_text(published, 160, field="publication time")
            results.append(
                SearchResult(
                    query=query,
                    title=title,
                    canonical_url=canonical_url,
                    domain=domain,
                    source=source,
                    snippet=snippet,
                    publication_time=published,
                    retrieval_time=retrieved_at,
                    content_hash=_content_hash(title, canonical_url, snippet),
                    request_id=response_id,
                )
            )
        return SearchResponse(query, response_id, retrieved_at, tuple(results))

    def read(self, url: str, *, request_id: str | None = None) -> ReadDocument:
        supplied_id = _bounded_text(request_id or uuid.uuid4().hex, 160, field="request_id")
        requested_url = canonicalize_public_https(url, resolver=self._resolver)
        payload = self._provider.read(requested_url, request_id=supplied_id)
        result = payload.get("reader_result")
        if not isinstance(result, dict):
            raise ResearchProviderError("provider reader_result must be an object")
        if result.get("redirect_chain_verified") is not True:
            raise ResearchProviderError("provider reader redirect provenance is not attested")
        raw_chain = result.get("redirect_chain")
        if not isinstance(raw_chain, (list, tuple)) or not all(isinstance(item, str) for item in raw_chain):
            raise ResearchProviderError("provider redirect chain is invalid")
        final_url = _bounded_text(result.get("url"), 2_048, field="reader final URL")
        requested_url, validated_chain = validate_redirect_chain(
            requested_url,
            raw_chain,
            resolver=self._resolver,
            max_redirects=self.policy.max_redirects,
        )
        final_url = canonicalize_public_https(final_url, resolver=self._resolver)
        if validated_chain[-1] != final_url:
            raise ResearchProviderError("provider final URL does not match redirect provenance")
        canonical_url = final_url
        mime_type = result.get("mime_type", "text/plain")
        mime_type = _bounded_text(mime_type, 120, field="reader MIME").split(";", 1)[0].lower()
        if mime_type not in _ALLOWED_READER_MIME:
            raise ResearchProviderError("provider reader MIME is unsupported")
        raw_text = _bounded_text(
            result.get("content"),
            self.policy.max_document_chars,
            field="reader content",
        )
        if len(raw_text.encode("utf-8")) > self.policy.max_document_bytes:
            raise ResearchProviderError("provider reader content exceeded the byte bound")
        if mime_type == "text/html":
            raw_text = _SCRIPT_BLOCK.sub(" ", raw_text)
            raw_text = _TAG.sub(" ", raw_text)
        text = _SPACE.sub(" ", raw_text).strip()
        if not text:
            raise ResearchProviderError("provider reader content contained no bounded text")
        title = _bounded_text(
            result.get("title") or canonical_url,
            self.policy.max_title_chars,
            field="reader title",
        )
        source = _bounded_text(
            result.get("source") or (urlsplit(canonical_url).hostname or "unknown"),
            self.policy.max_title_chars,
            field="reader source",
        )
        published = result.get("publication_time")
        if published is not None:
            published = _bounded_text(published, 160, field="publication time")
        response_id = _request_id(payload.get("request_id", payload.get("id")), supplied_id)
        retrieved_at = self._clock()
        domain = urlsplit(canonical_url).hostname or ""
        return ReadDocument(
            requested_url=requested_url,
            canonical_url=canonical_url,
            redirect_chain=validated_chain,
            domain=domain,
            source=source,
            title=title,
            text=text,
            mime_type=mime_type,
            publication_time=published,
            retrieval_time=retrieved_at,
            content_hash=_content_hash(canonical_url, text),
            request_id=response_id,
        )
