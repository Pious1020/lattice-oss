"""Onshape HMAC-SHA256 transport (API-key scheme).

Reference: https://onshape-public.github.io/docs/api-intro/authentication/

Signature string (all lowercase):
    method + "\\n" + nonce + "\\n" + date + "\\n" + content_type + "\\n" + path + "\\n" + query + "\\n"

Authorization header:
    On <access_key>:HmacSHA256:<base64(hmac_sha256(secret_key, signature_string))>
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import random
import string
import urllib.error
import urllib.request
from email.utils import formatdate
from typing import Callable

from common.errors import LatticeError

# ---------------------------------------------------------------------------
# Local error subclasses (do NOT add these to common/errors.py)
# ---------------------------------------------------------------------------


class AuthError(LatticeError):
    """HTTP 401 – missing or invalid API credentials."""


class ForbiddenError(LatticeError):
    """HTTP 403 – credentials valid but operation not permitted."""


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_NONCE_CHARS: str = string.ascii_letters + string.digits
_NONCE_LENGTH: int = 25
_DEFAULT_BASE_URL: str = "https://cad.onshape.com"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _default_nonce_fn() -> str:
    """Return 25 random alphanumeric characters."""
    return "".join(random.choices(_NONCE_CHARS, k=_NONCE_LENGTH))


def _default_date_fn() -> str:
    """Return current UTC time formatted as RFC 1123."""
    # formatdate(usegmt=True) produces the correct RFC 1123 / HTTP-date format.
    return formatdate(timeval=None, localtime=False, usegmt=True)


def _default_http_fn(request: urllib.request.Request) -> tuple[int, dict[str, str], bytes]:
    """Execute *request* via urllib and return (status, headers, body)."""
    try:
        with urllib.request.urlopen(request) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        return exc.code, dict(exc.headers) if exc.headers else {}, body


def _build_signature(
    secret_key: str,
    method: str,
    nonce: str,
    date: str,
    content_type: str,
    path: str,
    query: str,
) -> str:
    """Return the base64-encoded HMAC-SHA256 signature."""
    msg = "\n".join([
        method.lower(),
        nonce.lower(),
        date.lower(),
        content_type.lower(),
        path.lower(),
        query.lower(),
        "",  # trailing newline from the spec
    ])
    raw = hmac.new(
        secret_key.encode("utf-8"),
        msg.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------------------
# HmacTransport
# ---------------------------------------------------------------------------


class HmacTransport:
    """Onshape API-key transport using HMAC-SHA256 request signing.

    Parameters
    ----------
    access_key:
        Onshape access key (from developer portal).
    secret_key:
        Onshape secret key (from developer portal).
    base_url:
        Root URL for the Onshape API; defaults to ``https://cad.onshape.com``.
    nonce_fn:
        Callable that returns a 25-char alphanumeric nonce string.  Inject a
        deterministic version in tests.
    date_fn:
        Callable that returns an RFC 1123 date string.  Inject a fixed value
        in tests.
    http_fn:
        Callable ``(urllib.request.Request) -> (status, headers, body)`` that
        actually sends the HTTP request.  Inject a stub in tests.
    """

    def __init__(
        self,
        access_key: str,
        secret_key: str,
        base_url: str = _DEFAULT_BASE_URL,
        *,
        nonce_fn: Callable[[], str] = _default_nonce_fn,
        date_fn: Callable[[], str] = _default_date_fn,
        http_fn: Callable[
            [urllib.request.Request], tuple[int, dict[str, str], bytes]
        ] = _default_http_fn,
    ) -> None:
        self.access_key = access_key
        self.secret_key = secret_key
        self.base_url = base_url.rstrip("/")
        self._nonce_fn = nonce_fn
        self._date_fn = date_fn
        self._http_fn = http_fn

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def build_request(
        self,
        method: str,
        path: str,
        query: str = "",
        body: bytes | None = None,
        content_type: str = "application/json",
    ) -> urllib.request.Request:
        """Construct and sign a :class:`urllib.request.Request`.

        Parameters
        ----------
        method:
            HTTP verb (``GET``, ``POST``, …).
        path:
            API path, e.g. ``/documents``.  Must start with ``/``.
        query:
            URL-encoded query string (without leading ``?``).
        body:
            Raw request body bytes, or ``None`` for requests without a body.
        content_type:
            MIME type for the ``Content-Type`` header.
        """
        method = method.upper()
        nonce = self._nonce_fn()
        date = self._date_fn()

        signature = _build_signature(
            self.secret_key, method, nonce, date, content_type, path, query
        )
        auth = f"On {self.access_key}:HmacSHA256:{signature}"

        url = self.base_url + path
        if query:
            url = f"{url}?{query}"

        headers: dict[str, str] = {
            "Content-Type": content_type,
            "Date": date,
            "On-Nonce": nonce,
            "Authorization": auth,
            "Accept": "application/json",
        }

        return urllib.request.Request(url, data=body, headers=headers, method=method)

    def request(
        self,
        method: str,
        path: str,
        query: str = "",
        body: bytes | None = None,
        content_type: str = "application/json",
    ) -> tuple[int, dict[str, str], bytes]:
        """Sign and send a request; map 401/403 to local errors.

        Returns
        -------
        (status, headers, body)
        """
        req = self.build_request(method, path, query=query, body=body, content_type=content_type)
        status, headers, resp_body = self._http_fn(req)

        if status == 401:
            raise AuthError(f"Onshape 401 Unauthorized for {method} {path}")
        if status == 403:
            raise ForbiddenError(f"Onshape 403 Forbidden for {method} {path}")

        return status, headers, resp_body


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def env_transport() -> HmacTransport | None:
    """Build an :class:`HmacTransport` from environment variables.

    Expected variables:
    - ``ONSHAPE_ACCESS_KEY``
    - ``ONSHAPE_SECRET_KEY``
    - ``ONSHAPE_BASE_URL`` (optional, defaults to ``https://cad.onshape.com``)

    Returns ``None`` if any required variable is absent.
    """
    access_key = os.environ.get("ONSHAPE_ACCESS_KEY")
    secret_key = os.environ.get("ONSHAPE_SECRET_KEY")
    if not access_key or not secret_key:
        return None
    base_url = os.environ.get("ONSHAPE_BASE_URL", _DEFAULT_BASE_URL)
    return HmacTransport(access_key, secret_key, base_url)
