"""SSRF-resistant URL and destination validation."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Iterable
from itertools import islice
from urllib.parse import SplitResult, unquote_plus, urlsplit, urlunsplit


Resolver = Callable[[str, int], Iterable[str]]
_MAX_DNS_ADDRESSES = 16
_TRACKING_KEYS = frozenset(
    {
        "_ga",
        "dclid",
        "fbclid",
        "gclid",
        "igshid",
        "msclkid",
    }
)
_TRACKING_PREFIXES = ("utm_", "mc_")


class UnsafeDestinationError(ValueError):
    """A URL cannot be proven to target a public HTTPS destination."""


def default_resolver(host: str, port: int) -> tuple[str, ...]:
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeDestinationError("destination DNS resolution failed") from exc
    return tuple(sorted({record[4][0] for record in records}))


def _canonical_parts(url: str) -> SplitResult:
    if not isinstance(url, str) or not url or len(url) > 2_048:
        raise UnsafeDestinationError("destination URL is empty or too long")
    if "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
        raise UnsafeDestinationError("destination URL contains ambiguous characters")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise UnsafeDestinationError("destination URL is malformed") from exc
    if parsed.scheme.lower() != "https":
        raise UnsafeDestinationError("destination must use HTTPS")
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise UnsafeDestinationError("destination authority is invalid")
    if port not in {None, 443}:
        raise UnsafeDestinationError("destination must use the HTTPS port")
    if parsed.fragment:
        parsed = parsed._replace(fragment="")
    return parsed


def canonicalize_public_https(url: str, *, resolver: Resolver = default_resolver) -> str:
    parsed = _canonical_parts(url)
    host = parsed.hostname
    assert host is not None
    if host.rstrip(".").lower() in {"localhost", "localhost.localdomain"}:
        raise UnsafeDestinationError("local destinations are forbidden")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        addresses = tuple(islice(resolver(host, 443), _MAX_DNS_ADDRESSES + 1))
        if not 1 <= len(addresses) <= _MAX_DNS_ADDRESSES:
            raise UnsafeDestinationError("destination DNS result count is invalid")
    else:
        addresses = (str(literal),)
    for raw_address in addresses:
        try:
            address = ipaddress.ip_address(raw_address)
        except ValueError as exc:
            raise UnsafeDestinationError("DNS returned an invalid address") from exc
        if not address.is_global:
            raise UnsafeDestinationError("destination resolved to a non-public address")
    hostname = host.encode("idna").decode("ascii").lower().rstrip(".")
    netloc = f"[{hostname}]" if ":" in hostname else hostname
    path = parsed.path or "/"
    return urlunsplit(("https", netloc, path, parsed.query, ""))


def tracking_dedupe_key(canonical_url: str) -> str:
    """Remove only well-known tracking keys without rewriting a fetch URL.

    The returned value is suitable only for duplicate grouping. It must never be
    fetched or cited because even conservative query removal can alter meaning.
    """

    parsed = urlsplit(canonical_url)
    retained: list[str] = []
    for component in parsed.query.split("&") if parsed.query else ():
        raw_key = component.split("=", 1)[0]
        try:
            key = unquote_plus(raw_key).casefold()
        except UnicodeError:
            retained.append(component)
            continue
        if key in _TRACKING_KEYS or key.startswith(_TRACKING_PREFIXES):
            continue
        retained.append(component)
    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            "&".join(retained),
            "",
        )
    )


def validate_redirect_chain(
    requested_url: str,
    redirect_chain: Iterable[str],
    *,
    resolver: Resolver = default_resolver,
    max_redirects: int = 5,
) -> tuple[str, tuple[str, ...]]:
    requested = canonicalize_public_https(requested_url, resolver=resolver)
    chain = tuple(redirect_chain)
    if not chain:
        raise UnsafeDestinationError("redirect provenance is required")
    if len(chain) - 1 > max_redirects:
        raise UnsafeDestinationError("redirect limit exceeded")
    validated: list[str] = []
    for target in chain:
        validated.append(canonicalize_public_https(target, resolver=resolver))
    if validated[0] != requested:
        raise UnsafeDestinationError("redirect chain is not anchored to the requested URL")
    return requested, tuple(validated)
