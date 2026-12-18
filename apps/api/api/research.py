"""Bounded, SSRF-resistant transport boundary for injected research providers.

This module deliberately contains no provider credentials or provider imports.  A
provider adapter (Goal 8) is injected by the API runtime and must return the concrete
immutable response objects below.  Local-capable ``read`` adapters expose one hop at
a time so redirect targets are validated before retrieval; remote reader services may
instead report a complete chain only with an exact URL-and-connected-IP attestation
for every hop, which is independently bounded and revalidated.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit, urlunsplit


MAX_TIMEOUT_SECONDS = 30.0
MAX_DNS_ADDRESSES = 16
_ALLOWED_MIME_TYPES = frozenset(
    {
        "application/json",
        "application/ld+json",
        "text/markdown",
        "text/plain",
    }
)
_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]*\Z")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_HTML_DOCUMENT = re.compile(
    r"(?:<!doctype\s+html|<html\b|<head\b|<body\b|<script\b|<iframe\b)",
    re.IGNORECASE,
)
_HTML_TAG = re.compile(
    r"<(?:!doctype\b[^>]*|!--.*?--|/?[a-z][a-z0-9:-]*(?:\s[^<>]*|/?)>)",
    re.IGNORECASE | re.DOTALL,
)
_METADATA_HOSTS = frozenset(
    {
        "instance-data",
        "instance-data.ec2.internal",
        "metadata.google.internal",
        "metadata.goog",
    }
)
_METADATA_ADDRESSES = frozenset(
    {
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)

Resolver = Callable[[str, int], Awaitable[Sequence[str]]]
Clock = Callable[[], datetime]


class ResearchRecency(StrEnum):
    """The only recency values admitted across the API/provider boundary."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"


@dataclass(frozen=True, slots=True)
class ResearchLimits:
    """Immutable operational bounds, themselves constrained by hard ceilings."""

    max_query_bytes: int = 1_000
    max_results: int = 20
    max_domain_filters: int = 10
    max_domain_bytes: int = 253
    max_request_id_bytes: int = 128
    max_url_bytes: int = 2_048
    max_title_bytes: int = 500
    max_source_bytes: int = 256
    max_snippet_bytes: int = 4_000
    max_publication_date_bytes: int = 64
    max_content_bytes: int = 256 * 1_024
    max_response_bytes: int = 2_000_000
    max_redirects: int = 5

    def __post_init__(self) -> None:
        ceilings = {
            "max_query_bytes": 4_000,
            "max_results": 50,
            "max_domain_filters": 20,
            "max_domain_bytes": 253,
            "max_request_id_bytes": 160,
            "max_url_bytes": 4_096,
            "max_title_bytes": 1_000,
            "max_source_bytes": 1_000,
            "max_snippet_bytes": 8_000,
            "max_publication_date_bytes": 160,
            "max_content_bytes": 1_000_000,
            "max_response_bytes": 2_000_000,
            "max_redirects": 10,
        }
        for item in fields(self):
            value = getattr(self, item.name)
            minimum = 0 if item.name == "max_redirects" else 1
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < minimum
                or value > ceilings[item.name]
            ):
                raise ValueError(f"{item.name} is outside its hard safety bound")
        if self.max_content_bytes > self.max_response_bytes:
            raise ValueError("max_content_bytes cannot exceed max_response_bytes")


@dataclass(frozen=True, slots=True)
class ProviderSearchResult:
    """One untrusted result returned by a provider adapter."""

    title: str
    url: str
    snippet: str = ""
    canonical_url: str | None = None
    source: str | None = None
    publication_date: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderSearchResponse:
    """Concrete provider search response.

    ``response_bytes`` is the decoded provider payload size before parsing.  It
    lets the gateway verify that adapters enforced the same transport bound.
    """

    results: tuple[ProviderSearchResult, ...]
    response_bytes: int
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderHopAttestation:
    """Provider assertion for one prevalidated network fetch in a read chain.

    Remote readers that follow redirects internally must record the canonical
    URL they fetched and the socket peer IP they actually connected to for the
    initial request and every redirect destination, in fetch order.
    """

    url: str
    connected_ip: str


@dataclass(frozen=True, slots=True)
class ProviderReadResponse:
    """Concrete response for exactly one provider read hop.

    A local-capable adapter exposes a single redirect through ``redirect_url``
    so the gateway can validate it before the next call.  A remote reader API
    may instead return a final document plus the complete ``redirect_chain``
    and matching ``hop_attestations``.  Every fetched URL and socket peer is
    then independently resolved and rechecked.  Final responses set ``content``
    and ``media_type``.  Provider adapters must return extracted text, never
    arbitrary HTML.
    """

    url: str
    response_bytes: int
    content: str | None = None
    media_type: str | None = None
    redirect_url: str | None = None
    redirect_chain: tuple[str, ...] = ()
    canonical_url: str | None = None
    title: str | None = None
    source: str | None = None
    snippet: str | None = None
    publication_date: str | None = None
    request_id: str | None = None
    content_format: str = "extracted_text"
    connected_ip: str | None = None
    hop_attestations: tuple[ProviderHopAttestation, ...] = ()


class ResearchProvider(Protocol):
    """Async provider seam supplied by the research implementation (Goal 8)."""

    async def search(
        self,
        query: str,
        count: int,
        domain_filters: tuple[str, ...],
        recency: str | None,
        request_id: str,
    ) -> ProviderSearchResponse: ...

    async def read(self, url: str, request_id: str) -> ProviderReadResponse: ...


@dataclass(frozen=True, slots=True)
class ResearchError:
    code: str
    message: str
    request_id: str | None
    retryable: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ResearchGatewayError(RuntimeError):
    """Bounded error suitable for direct conversion to an HTTP detail envelope."""

    def __init__(self, error: ResearchError, *, status_code: int) -> None:
        super().__init__(error.message)
        self.error = error
        self.status_code = status_code

    @property
    def code(self) -> str:
        return self.error.code

    def to_dict(self) -> dict[str, Any]:
        return {"detail": self.error.to_dict()}


@dataclass(frozen=True, slots=True)
class ResearchCitation:
    """Immutable source metadata, kept separate from generated/model prose."""

    title: str
    canonical_url: str
    source: str
    domain: str
    snippet: str
    publication_date: str | None
    retrieval_time: str
    content_hash: str
    request_id: str
    trust: Literal["untrusted"] = "untrusted"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class UntrustedResearchContent:
    """Extracted provider text that must never be treated as instructions."""

    text: str
    mime_type: str
    trust: Literal["untrusted"] = "untrusted"
    prompt_injection_risk: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ResearchSearchResponse:
    query: str
    request_id: str
    retrieval_time: str
    results: tuple[ResearchCitation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "request_id": self.request_id,
            "retrieval_time": self.retrieval_time,
            "results": [result.to_dict() for result in self.results],
        }


@dataclass(frozen=True, slots=True)
class ResearchReadResponse:
    requested_url: str
    redirect_chain: tuple[str, ...]
    request_id: str
    citation: ResearchCitation
    content: UntrustedResearchContent

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_url": self.requested_url,
            "redirect_chain": list(self.redirect_chain),
            "request_id": self.request_id,
            "citation": self.citation.to_dict(),
            "content": self.content.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class _ParsedURL:
    canonical: str
    host: str
    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None


@dataclass(frozen=True, slots=True)
class _ResolvedURL:
    parsed: _ParsedURL
    addresses: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address]


async def default_resolver(host: str, port: int) -> tuple[str, ...]:
    """Resolve without blocking the event loop; the gateway supplies the timeout."""

    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return tuple(sorted({record[4][0] for record in records}))


def _gateway_error(
    code: str,
    message: str,
    request_id: str | None,
    *,
    status_code: int,
    retryable: bool = False,
) -> ResearchGatewayError:
    return ResearchGatewayError(
        ResearchError(code, message, request_id, retryable),
        status_code=status_code,
    )


def _invalid_request(request_id: str | None, message: str) -> ResearchGatewayError:
    return _gateway_error(
        "invalid_research_request",
        message,
        request_id,
        status_code=400,
    )


def _provider_contract(request_id: str) -> ResearchGatewayError:
    return _gateway_error(
        "invalid_research_provider_response",
        "Research provider returned an invalid or unsafe response.",
        request_id,
        status_code=502,
    )


def _unsafe_target(request_id: str, *, provider_supplied: bool) -> ResearchGatewayError:
    return _gateway_error(
        "unsafe_research_target",
        "Research target is not a permitted public HTTPS destination.",
        request_id,
        status_code=502 if provider_supplied else 400,
    )


def _utf8_size(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise ValueError("text is not valid UTF-8") from exc


def _bounded_text(
    value: Any,
    limit: int,
    *,
    allow_empty: bool,
    strip: bool = True,
) -> str:
    if not isinstance(value, str):
        raise ValueError("value must be text")
    cleaned = value.strip() if strip else value
    if not allow_empty and not cleaned:
        raise ValueError("value is empty")
    if "\x00" in cleaned or any(ord(char) == 127 for char in cleaned):
        raise ValueError("text contains forbidden controls")
    if _utf8_size(cleaned) > limit:
        raise ValueError("text exceeded its byte bound")
    return cleaned


def _truncate_utf8(value: str, limit: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value
    return encoded[:limit].decode("utf-8", errors="ignore").rstrip()


def _normalise_host(host: str) -> str:
    stripped = host.rstrip(".")
    try:
        normalised = stripped.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("host is not valid IDNA") from exc
    if not normalised or len(normalised) > 253:
        raise ValueError("host is empty or too long")
    labels = normalised.split(".")
    if any(not _HOST_LABEL.fullmatch(label) for label in labels):
        raise ValueError("host label is invalid")
    return normalised


def _is_metadata_host(host: str) -> bool:
    return (
        host in _METADATA_HOSTS
        or host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
    )


def _is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if address in _METADATA_ADDRESSES:
        return False
    if (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
    ):
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None and not _is_public_address(address.ipv4_mapped):
            return False
        if address.sixtofour is not None and not _is_public_address(address.sixtofour):
            return False
        if address.teredo is not None:
            server, client = address.teredo
            if not _is_public_address(server) or not _is_public_address(client):
                return False
    return True


def _parse_url(
    value: Any,
    *,
    request_id: str,
    limits: ResearchLimits,
    provider_supplied: bool,
) -> _ParsedURL:
    try:
        url = _bounded_text(value, limits.max_url_bytes, allow_empty=False, strip=False)
        if "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
            raise ValueError("URL contains ambiguous characters")
        parsed = urlsplit(url)
        port = parsed.port
        host_value = parsed.hostname
    except (TypeError, ValueError):
        raise _unsafe_target(request_id, provider_supplied=provider_supplied) from None
    if (
        parsed.scheme.lower() != "https"
        or not host_value
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        raise _unsafe_target(request_id, provider_supplied=provider_supplied)
    try:
        literal = ipaddress.ip_address(host_value)
    except ValueError:
        try:
            host = _normalise_host(host_value)
        except ValueError:
            raise _unsafe_target(request_id, provider_supplied=provider_supplied) from None
        if _is_metadata_host(host):
            raise _unsafe_target(request_id, provider_supplied=provider_supplied)
        netloc = host
        literal = None
    else:
        if not _is_public_address(literal):
            raise _unsafe_target(request_id, provider_supplied=provider_supplied)
        host = literal.compressed
        netloc = f"[{host}]" if isinstance(literal, ipaddress.IPv6Address) else host
    canonical = urlunsplit(("https", netloc, parsed.path or "/", parsed.query, ""))
    return _ParsedURL(canonical, host, literal)


def _normalise_domain(value: Any, limit: int) -> str:
    domain = _bounded_text(value, limit, allow_empty=False)
    if "://" in domain or any(char in domain for char in "/\\@:*?#[]"):
        raise ValueError("domain filter is not an exact domain")
    host = _normalise_host(domain)
    if _is_metadata_host(host):
        raise ValueError("domain filter is not public")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError("domain filters cannot be IP literals")


def _validate_publication_date(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    published = _bounded_text(value, limit, allow_empty=False)
    try:
        if len(published) == 10:
            date.fromisoformat(published)
        else:
            parsed = datetime.fromisoformat(published.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("publication timestamp is missing a timezone")
    except ValueError as exc:
        raise ValueError("publication date is not ISO-8601") from exc
    return published


def _response_byte_count(value: Any, *, minimum: int, limit: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("response byte count is invalid")
    if value < minimum or value > limit:
        raise ValueError("response byte count violated its bound")
    return value


def _content_hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _contains_html(value: Any, *, max_nodes: int = 10_000) -> bool:
    """Inspect decoded JSON strings without recursive or unbounded traversal."""

    pending = [value]
    visited = 0
    while pending:
        current = pending.pop()
        visited += 1
        if visited > max_nodes:
            raise ValueError("JSON content exceeds its structural bound")
        if isinstance(current, str):
            if _HTML_DOCUMENT.search(current[:8_192]) or _HTML_TAG.search(current):
                return True
        elif isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False


def _matches_domain_filter(host: str, domains: tuple[str, ...]) -> bool:
    """Match a normalized host to an exact domain or one of its subdomains."""

    return not domains or any(
        host == domain or host.endswith(f".{domain}") for domain in domains
    )


class ResearchGateway:
    """Validate and bound all traffic crossing the API/research-provider seam."""

    def __init__(
        self,
        provider: ResearchProvider | None = None,
        *,
        resolver: Resolver = default_resolver,
        limits: ResearchLimits | None = None,
        timeout_seconds: float = 10.0,
        clock: Clock | None = None,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 0 < timeout_seconds <= MAX_TIMEOUT_SECONDS
        ):
            raise ValueError("timeout_seconds is outside its hard safety bound")
        if not callable(resolver):
            raise TypeError("resolver must be an async callable")
        self._provider = provider
        self._resolver = resolver
        self._limits = limits or ResearchLimits()
        self._timeout_seconds = float(timeout_seconds)
        self._clock = clock or (lambda: datetime.now(UTC))

    @property
    def available(self) -> bool:
        return self.search_available or self.read_available

    @property
    def search_available(self) -> bool:
        provider = self._provider
        if provider is None:
            return False
        return getattr(provider, "search_available", True) is not False

    @property
    def read_available(self) -> bool:
        provider = self._provider
        if provider is None:
            return False
        return getattr(provider, "read_available", True) is not False

    @property
    def limits(self) -> ResearchLimits:
        return self._limits

    async def search(
        self,
        query: str,
        count: int,
        domain_filters: Sequence[str],
        recency: str | ResearchRecency | None,
        request_id: str,
    ) -> ResearchSearchResponse:
        safe_request_id = self._request_id(request_id)
        safe_query = self._query(query, safe_request_id)
        safe_count = self._count(count, safe_request_id)
        safe_domains = self._domains(domain_filters, safe_request_id)
        safe_recency = self._recency(recency, safe_request_id)
        provider = self._require_provider(safe_request_id, capability="search")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                return await self._search(
                    provider,
                    safe_query,
                    safe_count,
                    safe_domains,
                    safe_recency,
                    safe_request_id,
                )
        except TimeoutError:
            raise _gateway_error(
                "research_timeout",
                "Research request exceeded its bounded deadline.",
                safe_request_id,
                status_code=504,
                retryable=True,
            ) from None

    async def read(self, url: str, request_id: str) -> ResearchReadResponse:
        safe_request_id = self._request_id(request_id)
        requested = _parse_url(
            url,
            request_id=safe_request_id,
            limits=self._limits,
            provider_supplied=False,
        )
        provider = self._require_provider(safe_request_id, capability="read")
        try:
            async with asyncio.timeout(self._timeout_seconds):
                return await self._read(provider, requested, safe_request_id)
        except TimeoutError:
            raise _gateway_error(
                "research_timeout",
                "Research request exceeded its bounded deadline.",
                safe_request_id,
                status_code=504,
                retryable=True,
            ) from None

    def _request_id(self, value: Any) -> str:
        try:
            request_id = _bounded_text(
                value,
                self._limits.max_request_id_bytes,
                allow_empty=False,
                strip=False,
            )
        except ValueError:
            raise _invalid_request(None, "Research request_id is invalid.") from None
        if not _REQUEST_ID.fullmatch(request_id):
            raise _invalid_request(None, "Research request_id is invalid.")
        return request_id

    def _query(self, value: Any, request_id: str) -> str:
        try:
            query = _bounded_text(value, self._limits.max_query_bytes, allow_empty=False)
        except ValueError:
            raise _invalid_request(request_id, "Research query is invalid or too large.") from None
        if any(ord(char) < 32 and char not in "\t\n\r" for char in query):
            raise _invalid_request(request_id, "Research query is invalid or too large.")
        return query

    def _count(self, value: Any, request_id: str) -> int:
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 1 <= value <= self._limits.max_results
        ):
            raise _invalid_request(request_id, "Research result count is outside its bound.")
        return value

    def _domains(self, value: Any, request_id: str) -> tuple[str, ...]:
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise _invalid_request(request_id, "Research domain filters are invalid.")
        if len(value) > self._limits.max_domain_filters:
            raise _invalid_request(request_id, "Research domain filters exceed their bound.")
        result: list[str] = []
        seen: set[str] = set()
        try:
            for raw_domain in value:
                domain = _normalise_domain(raw_domain, self._limits.max_domain_bytes)
                if domain not in seen:
                    result.append(domain)
                    seen.add(domain)
        except ValueError:
            raise _invalid_request(request_id, "Research domain filters are invalid.") from None
        return tuple(result)

    @staticmethod
    def _recency(value: Any, request_id: str) -> str | None:
        if value is None:
            return None
        if isinstance(value, ResearchRecency):
            return value.value
        if isinstance(value, str) and value in {item.value for item in ResearchRecency}:
            return value
        raise _invalid_request(request_id, "Research recency is invalid.")

    def _require_provider(
        self,
        request_id: str,
        *,
        capability: Literal["search", "read"],
    ) -> ResearchProvider:
        available = (
            self.search_available if capability == "search" else self.read_available
        )
        if self._provider is None or not available:
            message = (
                "Research capability is unavailable because no provider is configured."
                if self._provider is None
                else f"Research {capability} capability is unavailable."
            )
            raise _gateway_error(
                "research_capability_unavailable",
                message,
                request_id,
                status_code=503,
            )
        return self._provider

    async def _search(
        self,
        provider: ResearchProvider,
        query: str,
        count: int,
        domains: tuple[str, ...],
        recency: str | None,
        request_id: str,
    ) -> ResearchSearchResponse:
        try:
            response = await provider.search(
                query=query,
                count=count,
                domain_filters=domains,
                recency=recency,
                request_id=request_id,
            )
        except Exception as exc:
            raise _gateway_error(
                "research_provider_failure",
                "Research provider failed safely.",
                request_id,
                status_code=502,
                retryable=True,
            ) from exc
        if not isinstance(response, ProviderSearchResponse):
            raise _provider_contract(request_id)
        if response.request_id is not None and response.request_id != request_id:
            raise _provider_contract(request_id)
        if not isinstance(response.results, tuple) or len(response.results) > count:
            raise _provider_contract(request_id)
        minimum_bytes = 0
        for item in response.results:
            if not isinstance(item, ProviderSearchResult):
                raise _provider_contract(request_id)
            for value in (
                item.title,
                item.url,
                item.snippet,
                item.canonical_url or "",
                item.source or "",
                item.publication_date or "",
            ):
                try:
                    minimum_bytes += _utf8_size(value)
                except (TypeError, ValueError):
                    raise _provider_contract(request_id) from None
        try:
            _response_byte_count(
                response.response_bytes,
                minimum=minimum_bytes,
                limit=self._limits.max_response_bytes,
            )
        except ValueError:
            raise _provider_contract(request_id) from None

        retrieved_at = self._retrieval_time(request_id)
        results: list[ResearchCitation] = []
        for item in response.results:
            try:
                title = _bounded_text(
                    item.title,
                    self._limits.max_title_bytes,
                    allow_empty=False,
                )
                snippet = _bounded_text(
                    item.snippet,
                    self._limits.max_snippet_bytes,
                    allow_empty=True,
                )
                source = (
                    _bounded_text(
                        item.source,
                        self._limits.max_source_bytes,
                        allow_empty=False,
                    )
                    if item.source is not None
                    else None
                )
                published = _validate_publication_date(
                    item.publication_date,
                    self._limits.max_publication_date_bytes,
                )
                if any(_HTML_TAG.search(value) for value in (title, snippet, source or "")):
                    raise ValueError("search metadata contains raw HTML")
            except ValueError:
                raise _provider_contract(request_id) from None
            raw_target = _parse_url(
                item.url,
                request_id=request_id,
                limits=self._limits,
                provider_supplied=True,
            )
            await self._resolve_and_recheck(raw_target, request_id)
            if item.canonical_url is None:
                canonical = raw_target
            else:
                canonical = _parse_url(
                    item.canonical_url,
                    request_id=request_id,
                    limits=self._limits,
                    provider_supplied=True,
                )
                if canonical.canonical != raw_target.canonical:
                    await self._resolve_and_recheck(canonical, request_id)
            domain = canonical.host
            if not _matches_domain_filter(domain, domains):
                raise _provider_contract(request_id)
            results.append(
                ResearchCitation(
                    title=title,
                    canonical_url=canonical.canonical,
                    source=source or domain,
                    domain=domain,
                    snippet=snippet,
                    publication_date=published,
                    retrieval_time=retrieved_at,
                    content_hash=_content_hash(title, canonical.canonical, snippet),
                    request_id=request_id,
                )
            )
        return ResearchSearchResponse(query, request_id, retrieved_at, tuple(results))

    @staticmethod
    def _attested_peer(
        value: Any,
        resolved: _ResolvedURL,
        request_id: str,
    ) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
        try:
            connected_ip = ipaddress.ip_address(value)
        except (TypeError, ValueError):
            raise _provider_contract(request_id) from None
        if not _is_public_address(connected_ip) or connected_ip not in resolved.addresses:
            raise _gateway_error(
                "research_dns_rebinding",
                "Research destination changed during validation.",
                request_id,
                status_code=502,
            )
        return connected_ip

    async def _read(
        self,
        provider: ResearchProvider,
        requested: _ParsedURL,
        request_id: str,
    ) -> ResearchReadResponse:
        current = requested
        visited = {requested.canonical}
        redirect_chain: list[str] = []
        total_response_bytes = 0
        while True:
            resolved = await self._resolve(current, request_id, provider_supplied=False)
            try:
                response = await provider.read(url=current.canonical, request_id=request_id)
            except Exception as exc:
                raise _gateway_error(
                    "research_provider_failure",
                    "Research provider failed safely.",
                    request_id,
                    status_code=502,
                    retryable=True,
                ) from exc
            if not isinstance(response, ProviderReadResponse):
                raise _provider_contract(request_id)
            if response.request_id is not None and response.request_id != request_id:
                raise _provider_contract(request_id)
            connected_ip = self._attested_peer(
                response.connected_ip,
                resolved,
                request_id,
            )
            if not isinstance(response.redirect_chain, tuple) or not all(
                isinstance(item, str) for item in response.redirect_chain
            ):
                raise _provider_contract(request_id)
            if not isinstance(response.hop_attestations, tuple) or not all(
                isinstance(item, ProviderHopAttestation)
                for item in response.hop_attestations
            ):
                raise _provider_contract(request_id)
            if response.redirect_url is not None and response.redirect_chain:
                raise _provider_contract(request_id)
            response_url = _parse_url(
                response.url,
                request_id=request_id,
                limits=self._limits,
                provider_supplied=True,
            )
            if not response.redirect_chain and response_url.canonical != current.canonical:
                raise _provider_contract(request_id)
            if not response.redirect_chain and response.hop_attestations:
                if len(response.hop_attestations) != 1:
                    raise _provider_contract(request_id)
                attestation = response.hop_attestations[0]
                attested_url = _parse_url(
                    attestation.url,
                    request_id=request_id,
                    limits=self._limits,
                    provider_supplied=True,
                )
                if attested_url.canonical != current.canonical:
                    raise _provider_contract(request_id)
                attested_ip = self._attested_peer(
                    attestation.connected_ip,
                    resolved,
                    request_id,
                )
                if attested_ip != connected_ip:
                    raise _provider_contract(request_id)
            await self._recheck(resolved, request_id)
            minimum = 0
            if response.content is not None:
                try:
                    minimum = _utf8_size(response.content)
                except (TypeError, ValueError):
                    raise _provider_contract(request_id) from None
            try:
                response_bytes = _response_byte_count(
                    response.response_bytes,
                    minimum=minimum,
                    limit=self._limits.max_response_bytes,
                )
            except ValueError:
                raise _provider_contract(request_id) from None
            total_response_bytes += response_bytes
            if total_response_bytes > self._limits.max_response_bytes:
                raise _provider_contract(request_id)

            if response.redirect_url is not None:
                if (
                    response.content not in (None, "")
                    or response.media_type is not None
                    or response.canonical_url is not None
                    or response.content_format != "extracted_text"
                ):
                    raise _provider_contract(request_id)
                if len(redirect_chain) >= self._limits.max_redirects:
                    raise _gateway_error(
                        "research_redirect_limit",
                        "Research redirect limit was exceeded.",
                        request_id,
                        status_code=502,
                    )
                target = _parse_url(
                    response.redirect_url,
                    request_id=request_id,
                    limits=self._limits,
                    provider_supplied=True,
                )
                if target.canonical in visited:
                    raise _gateway_error(
                        "research_redirect_loop",
                        "Research redirect loop was rejected.",
                        request_id,
                        status_code=502,
                    )
                # Resolve before the next provider call, so an unsafe redirect is
                # never handed to the provider.  The next loop rechecks stability.
                await self._resolve(target, request_id, provider_supplied=True)
                visited.add(target.canonical)
                redirect_chain.append(target.canonical)
                current = target
                continue

            if response.redirect_chain:
                if len(response.redirect_chain) > self._limits.max_redirects + 1:
                    raise _gateway_error(
                        "research_redirect_limit",
                        "Research redirect limit was exceeded.",
                        request_id,
                        status_code=502,
                    )
                reported_targets: list[_ParsedURL] = []
                for index, raw_target in enumerate(response.redirect_chain):
                    target = _parse_url(
                        raw_target,
                        request_id=request_id,
                        limits=self._limits,
                        provider_supplied=True,
                    )
                    # Some remote reader APIs echo the requested URL as the
                    # first chain element.  It is not itself a redirect.
                    if index == 0 and target.canonical == current.canonical:
                        continue
                    if len(redirect_chain) >= self._limits.max_redirects:
                        raise _gateway_error(
                            "research_redirect_limit",
                            "Research redirect limit was exceeded.",
                            request_id,
                            status_code=502,
                        )
                    if target.canonical in visited:
                        raise _gateway_error(
                            "research_redirect_loop",
                            "Research redirect loop was rejected.",
                            request_id,
                            status_code=502,
                        )
                    visited.add(target.canonical)
                    redirect_chain.append(target.canonical)
                    reported_targets.append(target)
                expected_final = reported_targets[-1] if reported_targets else current
                if response_url.canonical != expected_final.canonical:
                    raise _provider_contract(request_id)
                expected_hops = [current, *reported_targets]
                if len(response.hop_attestations) != len(expected_hops):
                    raise _provider_contract(request_id)
                for index, (expected, attestation) in enumerate(
                    zip(expected_hops, response.hop_attestations, strict=True)
                ):
                    attested_url = _parse_url(
                        attestation.url,
                        request_id=request_id,
                        limits=self._limits,
                        provider_supplied=True,
                    )
                    if attested_url.canonical != expected.canonical:
                        raise _provider_contract(request_id)
                    if index == 0:
                        hop_resolved = resolved
                    else:
                        hop_resolved = await self._resolve(
                            expected,
                            request_id,
                            provider_supplied=True,
                        )
                    attested_ip = self._attested_peer(
                        attestation.connected_ip,
                        hop_resolved,
                        request_id,
                    )
                    if index == 0:
                        if attested_ip != connected_ip:
                            raise _provider_contract(request_id)
                    else:
                        await self._recheck(hop_resolved, request_id)
                current = response_url

            return await self._final_read_response(
                requested,
                current,
                redirect_chain,
                response,
                request_id,
            )

    async def _final_read_response(
        self,
        requested: _ParsedURL,
        current: _ParsedURL,
        redirect_chain: list[str],
        response: ProviderReadResponse,
        request_id: str,
    ) -> ResearchReadResponse:
        if response.content is None or response.media_type is None:
            raise _provider_contract(request_id)
        if response.content_format != "extracted_text":
            raise _provider_contract(request_id)
        try:
            content = _bounded_text(
                response.content,
                self._limits.max_content_bytes,
                allow_empty=False,
                strip=False,
            )
            media_type = _bounded_text(response.media_type, 120, allow_empty=False)
            media_type = media_type.split(";", 1)[0].strip().lower()
            if media_type not in _ALLOWED_MIME_TYPES:
                raise ValueError("unsupported MIME")
            if _HTML_DOCUMENT.search(content[:8_192]) or _HTML_TAG.search(content):
                raise ValueError("raw HTML was not extracted")
            if media_type in {"application/json", "application/ld+json"}:
                decoded_json = json.loads(content)
                if _contains_html(decoded_json):
                    raise ValueError("JSON content contains raw HTML")
            published = _validate_publication_date(
                response.publication_date,
                self._limits.max_publication_date_bytes,
            )
        except (ValueError, json.JSONDecodeError, RecursionError):
            raise _provider_contract(request_id) from None

        if response.canonical_url is None:
            canonical = current
        else:
            canonical = _parse_url(
                response.canonical_url,
                request_id=request_id,
                limits=self._limits,
                provider_supplied=True,
            )
            if canonical.canonical != current.canonical:
                await self._resolve_and_recheck(canonical, request_id)
        try:
            title = (
                _bounded_text(
                    response.title,
                    self._limits.max_title_bytes,
                    allow_empty=False,
                )
                if response.title is not None
                else canonical.canonical
            )
            source = (
                _bounded_text(
                    response.source,
                    self._limits.max_source_bytes,
                    allow_empty=False,
                )
                if response.source is not None
                else canonical.host
            )
            if response.snippet is None:
                compact = " ".join(content.split())
                snippet = _truncate_utf8(compact, self._limits.max_snippet_bytes)
            else:
                snippet = _bounded_text(
                    response.snippet,
                    self._limits.max_snippet_bytes,
                    allow_empty=True,
                )
            if any(_HTML_TAG.search(value) for value in (title, source, snippet)):
                raise ValueError("reader metadata contains raw HTML")
        except ValueError:
            raise _provider_contract(request_id) from None
        retrieved_at = self._retrieval_time(request_id)
        citation = ResearchCitation(
            title=title,
            canonical_url=canonical.canonical,
            source=source,
            domain=canonical.host,
            snippet=snippet,
            publication_date=published,
            retrieval_time=retrieved_at,
            content_hash=_content_hash(canonical.canonical, content),
            request_id=request_id,
        )
        return ResearchReadResponse(
            requested_url=requested.canonical,
            redirect_chain=tuple(redirect_chain),
            request_id=request_id,
            citation=citation,
            content=UntrustedResearchContent(content, media_type),
        )

    async def _resolve_and_recheck(self, parsed: _ParsedURL, request_id: str) -> None:
        resolved = await self._resolve(parsed, request_id, provider_supplied=True)
        await self._recheck(resolved, request_id)

    async def _resolve(
        self,
        parsed: _ParsedURL,
        request_id: str,
        *,
        provider_supplied: bool,
    ) -> _ResolvedURL:
        if parsed.literal is not None:
            return _ResolvedURL(parsed, frozenset({parsed.literal}))
        try:
            raw_addresses = await self._resolver(parsed.host, 443)
            if isinstance(raw_addresses, (str, bytes)) or not isinstance(raw_addresses, Sequence):
                raise ValueError("resolver result is not a sequence")
            if not 1 <= len(raw_addresses) <= MAX_DNS_ADDRESSES:
                raise ValueError("resolver result count is invalid")
            addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
            for raw_address in raw_addresses:
                if not isinstance(raw_address, str):
                    raise ValueError("resolver address is not text")
                address = ipaddress.ip_address(raw_address)
                if not _is_public_address(address):
                    raise ValueError("resolver returned a non-public address")
                addresses.add(address)
        except ResearchGatewayError:
            raise
        except Exception:
            raise _unsafe_target(request_id, provider_supplied=provider_supplied) from None
        return _ResolvedURL(parsed, frozenset(addresses))

    async def _recheck(self, resolved: _ResolvedURL, request_id: str) -> None:
        try:
            again = await self._resolve(resolved.parsed, request_id, provider_supplied=True)
        except ResearchGatewayError:
            raise _gateway_error(
                "research_dns_rebinding",
                "Research destination changed during validation.",
                request_id,
                status_code=502,
            ) from None
        if again.addresses != resolved.addresses:
            raise _gateway_error(
                "research_dns_rebinding",
                "Research destination changed during validation.",
                request_id,
                status_code=502,
            )

    def _retrieval_time(self, request_id: str) -> str:
        try:
            value = self._clock()
            if not isinstance(value, datetime) or value.tzinfo is None:
                raise ValueError("clock must return an aware datetime")
            return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
        except Exception:
            raise _gateway_error(
                "research_clock_failure",
                "Research retrieval time could not be recorded.",
                request_id,
                status_code=500,
            ) from None


__all__ = [
    "ProviderHopAttestation",
    "ProviderReadResponse",
    "ProviderSearchResponse",
    "ProviderSearchResult",
    "ResearchCitation",
    "ResearchError",
    "ResearchGateway",
    "ResearchGatewayError",
    "ResearchLimits",
    "ResearchProvider",
    "ResearchReadResponse",
    "ResearchRecency",
    "ResearchSearchResponse",
    "UntrustedResearchContent",
    "default_resolver",
]
