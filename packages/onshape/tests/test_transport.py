"""Tests for onshape.transport.HmacTransport.

Run with:
    uv run pytest packages/onshape/tests/test_transport.py -q
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import urllib.request

import pytest

from onshape.transport import (
    AuthError,
    ForbiddenError,
    HmacTransport,
    _build_signature,
    env_transport,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

FIXED_ACCESS_KEY = "test-access-key"
FIXED_SECRET_KEY = "test-secret-key"
FIXED_NONCE = "abcde12345fghij67890klmno"  # 25 alnum chars
FIXED_DATE = "Wed, 09 Jul 2026 15:00:00 GMT"
FIXED_CONTENT_TYPE = "application/json"


def _make_transport(**kwargs) -> HmacTransport:
    """Return an HmacTransport with deterministic nonce/date and a stub http_fn."""
    defaults = dict(
        access_key=FIXED_ACCESS_KEY,
        secret_key=FIXED_SECRET_KEY,
        nonce_fn=lambda: FIXED_NONCE,
        date_fn=lambda: FIXED_DATE,
    )
    defaults.update(kwargs)
    return HmacTransport(**defaults)


def _expected_auth(method: str, path: str, query: str = "", content_type: str = FIXED_CONTENT_TYPE) -> str:
    """Independently compute the expected Authorization header value."""
    msg = "\n".join([
        method.lower(),
        FIXED_NONCE.lower(),
        FIXED_DATE.lower(),
        content_type.lower(),
        path.lower(),
        query.lower(),
        "",  # trailing newline
    ])
    sig_bytes = hmac.new(
        FIXED_SECRET_KEY.encode("utf-8"),
        msg.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    sig = base64.b64encode(sig_bytes).decode("ascii")
    return f"On {FIXED_ACCESS_KEY}:HmacSHA256:{sig}"


# ---------------------------------------------------------------------------
# Self-consistency vector tests
# ---------------------------------------------------------------------------


class TestSignatureVectors:
    """Verify exact Authorization header for fixed inputs."""

    def test_get_no_query(self):
        """GET /documents with no query string."""
        transport = _make_transport()
        req = transport.build_request("GET", "/documents")
        expected = _expected_auth("GET", "/documents", query="")
        assert req.get_header("Authorization") == expected

    def test_post_with_body(self):
        """POST /documents with a JSON body."""
        transport = _make_transport()
        req = transport.build_request(
            "POST", "/documents", body=b'{"name":"test"}', content_type="application/json"
        )
        expected = _expected_auth("POST", "/documents", content_type="application/json")
        assert req.get_header("Authorization") == expected

    def test_get_with_query(self):
        """Query string participates in the signature."""
        transport = _make_transport()
        req = transport.build_request("GET", "/documents", query="filter=0&offset=0")
        expected = _expected_auth("GET", "/documents", query="filter=0&offset=0")
        assert req.get_header("Authorization") == expected

    def test_nonce_in_header(self):
        """On-Nonce header must carry the injected nonce."""
        transport = _make_transport()
        req = transport.build_request("GET", "/documents")
        assert req.get_header("On-nonce") == FIXED_NONCE

    def test_date_in_header(self):
        """Date header must carry the injected date."""
        transport = _make_transport()
        req = transport.build_request("GET", "/documents")
        assert req.get_header("Date") == FIXED_DATE

    def test_method_case_normalised(self):
        """Lowercase method argument is normalised to uppercase in the URL request."""
        transport = _make_transport()
        req = transport.build_request("get", "/documents")
        assert req.get_method() == "GET"

    def test_url_built_correctly_no_query(self):
        """URL = base_url + path when query is empty."""
        transport = _make_transport(base_url="https://cad.onshape.com")
        req = transport.build_request("GET", "/api/v6/documents")
        assert req.full_url == "https://cad.onshape.com/api/v6/documents"

    def test_url_built_correctly_with_query(self):
        """URL = base_url + path + '?' + query when query present."""
        transport = _make_transport(base_url="https://cad.onshape.com")
        req = transport.build_request("GET", "/api/v6/documents", query="filter=0")
        assert req.full_url == "https://cad.onshape.com/api/v6/documents?filter=0"

    def test_different_paths_differ(self):
        """Two different paths must produce different Authorization values."""
        transport = _make_transport()
        req1 = transport.build_request("GET", "/documents")
        req2 = transport.build_request("GET", "/parts")
        assert req1.get_header("Authorization") != req2.get_header("Authorization")

    def test_signature_internal_helper(self):
        """_build_signature helper is self-consistent with the test's own hmac."""
        sig = _build_signature(
            FIXED_SECRET_KEY, "GET", FIXED_NONCE, FIXED_DATE, FIXED_CONTENT_TYPE, "/documents", ""
        )
        # Independently compute
        msg = "\n".join([
            "get", FIXED_NONCE.lower(), FIXED_DATE.lower(),
            FIXED_CONTENT_TYPE.lower(), "/documents", "", "",
        ])
        expected = base64.b64encode(
            hmac.new(FIXED_SECRET_KEY.encode(), msg.encode(), hashlib.sha256).digest()
        ).decode("ascii")
        assert sig == expected


# ---------------------------------------------------------------------------
# HTTP error mapping tests
# ---------------------------------------------------------------------------


class TestErrorMapping:
    """401 -> AuthError, 403 -> ForbiddenError."""

    def _stub_http(self, status: int):
        def _fn(req: urllib.request.Request) -> tuple[int, dict, bytes]:
            return status, {}, b""
        return _fn

    def test_401_raises_auth_error(self):
        transport = _make_transport(http_fn=self._stub_http(401))
        with pytest.raises(AuthError):
            transport.request("GET", "/documents")

    def test_403_raises_forbidden_error(self):
        transport = _make_transport(http_fn=self._stub_http(403))
        with pytest.raises(ForbiddenError):
            transport.request("GET", "/documents")

    def test_200_no_error(self):
        transport = _make_transport(http_fn=self._stub_http(200))
        status, headers, body = transport.request("GET", "/documents")
        assert status == 200

    def test_auth_error_is_lattice_error(self):
        from common.errors import LatticeError
        transport = _make_transport(http_fn=self._stub_http(401))
        with pytest.raises(LatticeError):
            transport.request("GET", "/documents")

    def test_forbidden_error_is_lattice_error(self):
        from common.errors import LatticeError
        transport = _make_transport(http_fn=self._stub_http(403))
        with pytest.raises(LatticeError):
            transport.request("GET", "/documents")


# ---------------------------------------------------------------------------
# env_transport tests
# ---------------------------------------------------------------------------


class TestEnvTransport:
    def test_returns_none_when_env_missing(self, monkeypatch):
        monkeypatch.delenv("ONSHAPE_ACCESS_KEY", raising=False)
        monkeypatch.delenv("ONSHAPE_SECRET_KEY", raising=False)
        assert env_transport() is None

    def test_returns_none_when_only_access_key(self, monkeypatch):
        monkeypatch.setenv("ONSHAPE_ACCESS_KEY", "ak")
        monkeypatch.delenv("ONSHAPE_SECRET_KEY", raising=False)
        assert env_transport() is None

    def test_returns_none_when_only_secret_key(self, monkeypatch):
        monkeypatch.delenv("ONSHAPE_ACCESS_KEY", raising=False)
        monkeypatch.setenv("ONSHAPE_SECRET_KEY", "sk")
        assert env_transport() is None

    def test_returns_transport_when_both_set(self, monkeypatch):
        monkeypatch.setenv("ONSHAPE_ACCESS_KEY", "ak")
        monkeypatch.setenv("ONSHAPE_SECRET_KEY", "sk")
        t = env_transport()
        assert isinstance(t, HmacTransport)
        assert t.access_key == "ak"
        assert t.secret_key == "sk"

    def test_custom_base_url_from_env(self, monkeypatch):
        monkeypatch.setenv("ONSHAPE_ACCESS_KEY", "ak")
        monkeypatch.setenv("ONSHAPE_SECRET_KEY", "sk")
        monkeypatch.setenv("ONSHAPE_BASE_URL", "https://partner.onshape.com")
        t = env_transport()
        assert t is not None
        assert t.base_url == "https://partner.onshape.com"

    def test_default_base_url(self, monkeypatch):
        monkeypatch.setenv("ONSHAPE_ACCESS_KEY", "ak")
        monkeypatch.setenv("ONSHAPE_SECRET_KEY", "sk")
        monkeypatch.delenv("ONSHAPE_BASE_URL", raising=False)
        t = env_transport()
        assert t is not None
        assert t.base_url == "https://cad.onshape.com"


# ---------------------------------------------------------------------------
# Live smoke test (skipped unless ONSHAPE_ACCESS_KEY is present)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("ONSHAPE_ACCESS_KEY"),
    reason="MB-02: live Onshape credentials not available in this environment",
)
def test_live_smoke_list_documents():
    """Send a real signed GET /api/v6/documents request to Onshape.

    Verifies that the HMAC signature is accepted (HTTP 200 or 206) and the
    response body is non-empty JSON.  Requires ONSHAPE_ACCESS_KEY and
    ONSHAPE_SECRET_KEY to be set.
    """
    import json as _json

    transport = env_transport()
    assert transport is not None, "env_transport() returned None despite env vars being set"

    status, headers, body = transport.request("GET", "/api/v6/documents", query="filter=0&limit=1")
    assert status in (200, 206), f"Unexpected status {status}: {body[:200]!r}"
    parsed = _json.loads(body)
    assert isinstance(parsed, dict), "Expected a JSON object in the response"
