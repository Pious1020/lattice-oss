"""Official Z.AI Web Search/Web Reader provider boundary."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol

from model_router.router import Router

from .urls import Resolver, canonicalize_public_https, default_resolver, validate_redirect_chain

_SEARCH_URL = "https://api.z.ai/api/paas/v4/web_search"
_READER_URL = "https://api.z.ai/api/paas/v4/reader"
_MAX_PROVIDER_RESPONSE_BYTES = 2_000_000

Transport = Callable[[dict[str, Any]], dict[str, Any]]
RedirectVerifier = Callable[[str], tuple[str, ...]]


class MissingResearchKeyError(RuntimeError):
    """The live research provider is unavailable without `ZAI_API_KEY`."""


class ResearchProviderError(RuntimeError):
    """The provider failed or returned an untrusted protocol shape."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_provider_response",
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status_code = status_code


class ResearchProvider(Protocol):
    def search(self, query: str, *, count: int, request_id: str) -> dict[str, Any]: ...

    def read(self, url: str, *, request_id: str) -> dict[str, Any]: ...


class _PublicHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Capture and revalidate every HEAD redirect before it is followed."""

    def __init__(
        self,
        initial_url: str,
        *,
        resolver: Resolver = default_resolver,
        max_redirects: int = 5,
    ) -> None:
        super().__init__()
        self.chain = [initial_url]
        self.resolver = resolver
        self.max_redirects = max_redirects

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if len(self.chain) - 1 >= self.max_redirects:
            raise ResearchProviderError("redirect verifier exceeded its redirect bound")
        try:
            target = canonicalize_public_https(newurl, resolver=self.resolver)
        except ValueError as exc:
            raise ResearchProviderError("redirect verifier found an unsafe destination") from exc
        self.chain.append(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def default_redirect_verifier(
    url: str,
    *,
    resolver: Resolver = default_resolver,
) -> tuple[str, ...]:
    """Perform a bounded public-HTTPS HEAD walk and return its canonical chain."""

    try:
        initial = canonicalize_public_https(url, resolver=resolver)
        handler = _PublicHTTPSRedirectHandler(initial, resolver=resolver)
        opener = urllib.request.build_opener(handler)
        request = urllib.request.Request(initial, method="HEAD")
        with opener.open(request, timeout=10.0) as response:
            final = canonicalize_public_https(response.geturl(), resolver=resolver)
    except ResearchProviderError:
        raise
    except (TimeoutError, urllib.error.URLError, OSError, ValueError) as exc:
        raise ResearchProviderError("redirect verifier transport failed") from exc
    if handler.chain[-1] != final:
        raise ResearchProviderError("redirect verifier final URL mismatch")
    return tuple(handler.chain)


class ZAIResearchProvider:
    """Small adapter over the documented Z.AI tool endpoints.

    The transport is injectable so tests cannot accidentally access the network.
    Credentials are read only from the environment unless an explicit key is
    supplied by the in-process operator configuration.
    """

    provider_id = "zai.web"
    provider_version = "v4.search-prime"

    def __init__(
        self,
        *,
        router: Router,
        api_key: str | None = None,
        transport: Transport | None = None,
        redirect_verifier: RedirectVerifier | None = None,
        resolver: Resolver = default_resolver,
        timeout_s: float = 20.0,
        max_response_bytes: int = _MAX_PROVIDER_RESPONSE_BYTES,
    ) -> None:
        if not isinstance(router, Router):
            raise TypeError("ZAIResearchProvider requires a governed Router")
        resolved_key = api_key or os.environ.get("ZAI_API_KEY")
        if not resolved_key:
            raise MissingResearchKeyError("ZAI_API_KEY is required for live web research")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if max_response_bytes <= 0 or max_response_bytes > _MAX_PROVIDER_RESPONSE_BYTES:
            raise ValueError("max_response_bytes is outside the provider bound")
        self._api_key = resolved_key
        self._router = router
        self._transport = transport or self._http_transport
        if redirect_verifier is not None and not callable(redirect_verifier):
            raise TypeError("redirect_verifier must be callable")
        self._resolver = resolver
        self._redirect_verifier = redirect_verifier or (
            lambda url: default_redirect_verifier(url, resolver=self._resolver)
        )
        self._timeout_s = float(timeout_s)
        self._max_response_bytes = int(max_response_bytes)

    def search(self, query: str, *, count: int, request_id: str) -> dict[str, Any]:
        return self._request(
            "web.search",
            _SEARCH_URL,
            {
                "search_engine": "search-prime",
                "search_query": query,
                "count": count,
                "request_id": request_id,
            },
        )

    def read(self, url: str, *, request_id: str) -> dict[str, Any]:
        requested_url = canonicalize_public_https(url, resolver=self._resolver)
        verified_chain = self._verified_redirect_chain(requested_url)
        response = self._request(
            "web.read",
            _READER_URL,
            {
                "url": requested_url,
                "request_id": request_id,
                "timeout": max(1, min(60, round(self._timeout_s))),
                "return_format": "text",
                "retain_images": False,
                "keep_img_data_url": False,
                "with_images_summary": False,
                "with_links_summary": False,
            },
        )
        result = response.get("reader_result")
        if not isinstance(result, dict):
            raise ResearchProviderError("research provider reader_result is invalid")
        final_url = result.get("url")
        if not isinstance(final_url, str):
            raise ResearchProviderError("research provider reader final URL is invalid")
        try:
            canonical_final = canonicalize_public_https(final_url, resolver=self._resolver)
        except ValueError as exc:
            raise ResearchProviderError("research provider reader final URL is unsafe") from exc
        if canonical_final != verified_chain[-1]:
            raise ResearchProviderError("reader final URL disagrees with redirect provenance")
        copied = dict(response)
        copied_result = dict(result)
        copied_result["url"] = canonical_final
        copied_result["redirect_chain"] = list(verified_chain)
        copied_result["redirect_chain_verified"] = True
        copied["reader_result"] = copied_result
        return copied

    def _verified_redirect_chain(self, requested_url: str) -> tuple[str, ...]:
        response = self._router.call_external_provider(
            "research_summary",
            provider_id="lattice.redirect-verifier",
            operation="web.redirect_head",
            request_payload={"url": requested_url},
            invoke=lambda: {"redirect_chain": list(self._redirect_verifier(requested_url))},
            max_response_bytes=8_192,
        )
        chain = response.get("redirect_chain")
        if not isinstance(chain, list) or not all(isinstance(item, str) for item in chain):
            raise ResearchProviderError("redirect verifier returned an invalid chain")
        try:
            _requested, validated = validate_redirect_chain(
                requested_url,
                chain,
                resolver=self._resolver,
            )
        except ValueError as exc:
            raise ResearchProviderError("redirect verifier returned unsafe provenance") from exc
        return validated

    def _request(self, operation: str, url: str, body: dict[str, Any]) -> dict[str, Any]:
        request = {
            "url": url,
            "headers": {
                "authorization": f"Bearer {self._api_key}",
                "content-type": "application/json",
            },
            "body": json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
            "timeout": self._timeout_s,
            "max_response_bytes": self._max_response_bytes,
        }
        try:
            return self._router.call_external_provider(
                "research_summary",
                provider_id="zai.web",
                operation=operation,
                request_payload=body,
                invoke=lambda: self._transport(request),
                max_response_bytes=self._max_response_bytes,
            )
        except ResearchProviderError:
            raise
        except Exception as exc:
            raise ResearchProviderError("research provider request failed") from exc

    @staticmethod
    def _http_transport(request: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            request["url"],
            data=request["body"],
            headers=request["headers"],
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=request["timeout"]) as response:
                content_type = response.headers.get_content_type()
                if content_type != "application/json":
                    raise ResearchProviderError("research provider returned unsupported MIME")
                raw = response.read(request["max_response_bytes"] + 1)
        except ResearchProviderError:
            raise
        except urllib.error.HTTPError as exc:
            status_code = int(exc.code)
            if status_code == 429:
                code = "rate_limited"
                retryable = True
            elif status_code in {500, 502, 503, 504}:
                code = "provider_server_error"
                retryable = True
            elif status_code in {401, 403}:
                code = "provider_authentication_failed"
                retryable = False
            else:
                code = "provider_http_error"
                retryable = False
            raise ResearchProviderError(
                "research provider HTTP request failed",
                code=code,
                retryable=retryable,
                status_code=status_code,
            ) from exc
        except TimeoutError as exc:
            raise ResearchProviderError(
                "research provider request timed out",
                code="provider_timeout",
                retryable=True,
            ) from exc
        except urllib.error.URLError as exc:
            timeout = isinstance(exc.reason, TimeoutError)
            raise ResearchProviderError(
                "research provider transport failed",
                code="provider_timeout" if timeout else "provider_network_error",
                retryable=True,
            ) from exc
        except OSError as exc:
            raise ResearchProviderError(
                "research provider transport failed",
                code="provider_network_error",
                retryable=True,
            ) from exc
        if len(raw) > request["max_response_bytes"]:
            raise ResearchProviderError("research provider response exceeded byte bound")
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ResearchProviderError("research provider returned invalid JSON") from exc
        if not isinstance(value, dict):
            raise ResearchProviderError("research provider returned a non-object response")
        return value
