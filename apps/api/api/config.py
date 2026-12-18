"""Bounded, framework-neutral runtime configuration for the Lattice API.

The configured bind address is the only input to the exposure decision.  In
particular, request metadata such as ``Host`` and forwarding headers never
changes whether authentication is required.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import math
import os
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Final
from urllib.parse import urlsplit


class ConfigurationError(ValueError):
    """Raised when runtime configuration fails closed."""


AUTHENTICATION_ERROR_DETAIL: Final = "authentication required"
MIN_BEARER_TOKEN_BYTES: Final = 32
MAX_BEARER_TOKEN_BYTES: Final = 256
MIN_BEARER_TOKEN_ENTROPY_BITS: Final = 128.0
MAX_AUTHORIZATION_HEADER_BYTES: Final = 512
MAX_REQUEST_HEADER_COUNT: Final = 128
MAX_REQUEST_HEADER_BYTES: Final = 32 * 1024
MAX_CORS_ORIGINS: Final = 32
MAX_ORIGIN_BYTES: Final = 2048

_BEARER_TOKEN_PATTERN: Final = re.compile(rb"[A-Za-z0-9._~+/\-]+={0,2}")
_DNS_LABEL_PATTERN: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_SHA256_PATTERN: Final = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class SecretValue:
    """A small repr-safe wrapper for a configured secret.

    Equality is intentionally not implemented so callers use
    :func:`constant_time_token_matches` for authentication decisions.
    """

    _value: str

    def __post_init__(self) -> None:
        if not isinstance(self._value, str):
            raise TypeError("secret value must be a string")

    def reveal(self) -> str:
        """Return the value only at the authentication boundary."""

        return self._value

    def __repr__(self) -> str:
        return "SecretValue(<redacted>)"

    def __str__(self) -> str:
        return "<redacted>"


class AuthenticationError(PermissionError):
    """Generic authentication failure suitable for an HTTP 401 envelope."""

    status_code: Final = 401
    detail: Final = AUTHENTICATION_ERROR_DETAIL
    response_headers: Final = (("WWW-Authenticate", "Bearer"),)

    def __init__(self) -> None:
        super().__init__(self.detail)


class CachePolicy(str, Enum):
    """Response caching policies understood by :func:`cache_headers`."""

    NO_STORE = "no_store"
    IMMUTABLE_PRIVATE = "immutable_private"


def is_literal_loopback(address: str) -> bool:
    """Return whether ``address`` is an IPv4/IPv6 loopback literal.

    DNS names (including ``localhost``), wildcard binds, bracketed IPv6, and
    request-derived values are intentionally not treated as local.
    """

    if not isinstance(address, str) or not address or address != address.strip():
        return False
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _estimated_entropy_bits(value: bytes) -> float:
    counts = Counter(value)
    length = len(value)
    if length == 0:
        return 0.0
    return -sum(count * math.log2(count / length) for count in counts.values())


def _validate_bearer_token(value: str) -> None:
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ConfigurationError("LATTICE_API_BEARER_TOKEN must be a strong bearer token") from exc
    if not MIN_BEARER_TOKEN_BYTES <= len(encoded) <= MAX_BEARER_TOKEN_BYTES:
        raise ConfigurationError("LATTICE_API_BEARER_TOKEN must be a strong bearer token")
    if _BEARER_TOKEN_PATTERN.fullmatch(encoded) is None:
        raise ConfigurationError("LATTICE_API_BEARER_TOKEN must be a strong bearer token")
    if _estimated_entropy_bits(encoded) < MIN_BEARER_TOKEN_ENTROPY_BITS:
        raise ConfigurationError("LATTICE_API_BEARER_TOKEN must be a strong bearer token")


def _secret_bytes(value: SecretValue | str | bytes) -> tuple[bytes, bool]:
    if isinstance(value, SecretValue):
        value = value.reveal()
    if isinstance(value, str):
        try:
            encoded = value.encode("ascii")
        except UnicodeEncodeError:
            return b"\x00", False
    elif isinstance(value, bytes):
        encoded = value
    else:
        return b"\x00", False
    if len(encoded) > MAX_BEARER_TOKEN_BYTES:
        return b"\x00", False
    return encoded, True


def constant_time_token_matches(
    configured: SecretValue | str | bytes,
    presented: SecretValue | str | bytes,
) -> bool:
    """Compare bounded token digests through ``hmac.compare_digest``.

    Fixed-size SHA-256 digests avoid exposing the configured token length
    through the comparison operation.  Invalid or oversized values still take
    the digest-comparison path before returning ``False``.
    """

    expected, expected_valid = _secret_bytes(configured)
    candidate, candidate_valid = _secret_bytes(presented)
    matches = hmac.compare_digest(
        hashlib.sha256(expected).digest(),
        hashlib.sha256(candidate).digest(),
    )
    return bool(matches and expected_valid and candidate_valid)


def _authentication_error() -> AuthenticationError:
    return AuthenticationError()


def _header_bytes(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        try:
            return value.encode("latin-1")
        except UnicodeEncodeError as exc:
            raise _authentication_error() from exc
    raise _authentication_error()


def _bounded_authorization_header(
    raw_headers: Iterable[tuple[str | bytes, str | bytes]],
) -> bytes | None:
    authorization: bytes | None = None
    header_count = 0
    header_bytes = 0
    try:
        for item in raw_headers:
            header_count += 1
            if header_count > MAX_REQUEST_HEADER_COUNT:
                raise _authentication_error()
            if not isinstance(item, tuple) or len(item) != 2:
                raise _authentication_error()
            name = _header_bytes(item[0])
            value = _header_bytes(item[1])
            header_bytes += len(name) + len(value)
            if header_bytes > MAX_REQUEST_HEADER_BYTES:
                raise _authentication_error()
            if name.lower() != b"authorization":
                continue
            if authorization is not None:
                raise _authentication_error()
            if len(value) > MAX_AUTHORIZATION_HEADER_BYTES:
                raise _authentication_error()
            authorization = value
    except AuthenticationError:
        raise
    except Exception as exc:
        raise _authentication_error() from exc
    return authorization


def validate_request_header_bounds(
    raw_headers: Iterable[tuple[str | bytes, str | bytes]],
) -> None:
    """Bound lossless request headers without requiring authentication.

    This narrow helper exists for exact CORS preflights, which carry no bearer
    credential but still must not bypass duplicate/oversized auth-header checks.
    """

    _bounded_authorization_header(raw_headers)


def authorize_request(
    config: RuntimeConfig,
    raw_headers: Iterable[tuple[str | bytes, str | bytes]],
) -> bool:
    """Authorize one request from its lossless raw header sequence.

    A raw sequence is required so duplicate ``Authorization`` fields cannot be
    hidden by a mapping.  Every failure has the same public exception.  The
    helper deliberately has no peer-address, Host, or forwarding-header input.
    """

    authorization = _bounded_authorization_header(raw_headers)

    if authorization is None:
        if config.authentication_required:
            raise _authentication_error()
        return True

    if config.bearer_token is None:
        raise _authentication_error()
    scheme, separator, token = authorization.partition(b" ")
    structurally_valid = bool(
        separator
        and scheme.lower() == b"bearer"
        and token
        and len(token) <= MAX_BEARER_TOKEN_BYTES
        and _BEARER_TOKEN_PATTERN.fullmatch(token) is not None
    )
    # Keep token comparison on the same fixed-size digest path for all shapes.
    compared_token = token if structurally_valid else b"\x00"
    matches = constant_time_token_matches(config.bearer_token, compared_token)
    if not structurally_valid or not matches:
        raise _authentication_error()
    return True


def _validate_bind_host(value: object) -> str:
    if not isinstance(value, str):
        raise ConfigurationError("LATTICE_API_BIND_HOST must be a bind address")
    host = value.strip()
    if len(host) > 255:
        raise ConfigurationError("LATTICE_API_BIND_HOST must be a bind address")
    try:
        encoded_host = host.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigurationError("LATTICE_API_BIND_HOST must be a bind address") from exc
    if (
        not host
        or len(encoded_host) > 255
        or host != value
        or any(ord(character) < 33 or ord(character) == 127 for character in host)
        or any(character in host for character in "/?#[]")
    ):
        raise ConfigurationError("LATTICE_API_BIND_HOST must be a bind address")
    try:
        host.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ConfigurationError("LATTICE_API_BIND_HOST must be a bind address") from exc
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if (
            ":" in host
            or host.endswith(".")
            or any(_DNS_LABEL_PATTERN.fullmatch(label) is None for label in host.split("."))
        ):
            raise ConfigurationError("LATTICE_API_BIND_HOST must be a bind address")
    return host


def _validate_origin(origin: object) -> str:
    if not isinstance(origin, str):
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
    if origin != origin.strip() or any(
        ord(character) < 32 or ord(character) == 127 for character in origin
    ):
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
    if len(origin) > MAX_ORIGIN_BYTES:
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
    try:
        encoded_origin = origin.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins") from exc
    if not origin or len(encoded_origin) > MAX_ORIGIN_BYTES or "*" in origin:
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError as exc:
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins") from exc
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.netloc.endswith(":")
    ):
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
    host = parsed.hostname
    if not host or port == 0 or "%" in host:
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
    try:
        host.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ConfigurationError("CORS origins must be exact HTTP(S) origins") from exc

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if host.endswith(".") or any(
            _DNS_LABEL_PATTERN.fullmatch(label) is None for label in host.split(".")
        ):
            raise ConfigurationError("CORS origins must be exact HTTP(S) origins")
        normalized_host = host.lower()
    else:
        normalized_host = str(address)

    scheme = parsed.scheme.lower()
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    if ":" in normalized_host:
        normalized_host = f"[{normalized_host}]"
    port_suffix = f":{port}" if port is not None else ""
    return f"{scheme}://{normalized_host}{port_suffix}"


def _parse_cors_origins(value: object) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    if not isinstance(value, str):
        raise ConfigurationError("LATTICE_API_CORS_ORIGINS must be a comma-separated list")
    entries = value.split(",")
    if len(entries) > MAX_CORS_ORIGINS or any(not entry.strip() for entry in entries):
        raise ConfigurationError("LATTICE_API_CORS_ORIGINS is invalid")
    return tuple(dict.fromkeys(_validate_origin(entry.strip()) for entry in entries))


def origin_is_allowed(origin: str | None, allowed_origins: tuple[str, ...]) -> bool:
    """Use exact origin matching; malformed and differently-cased values fail."""

    return isinstance(origin, str) and origin in allowed_origins


def _require_int(name: str, value: object, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigurationError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}")
    return value


def _require_float(name: str, value: object, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigurationError(f"{name} must be a number")
    numeric = float(value)
    if not math.isfinite(numeric) or not minimum <= numeric <= maximum:
        raise ConfigurationError(f"{name} must be between {minimum} and {maximum}")
    return numeric


def _env_int(
    env: Mapping[str, str],
    name: str,
    default: int,
) -> int:
    raw = env.get(name)
    if raw is None:
        return default
    if not isinstance(raw, str) or len(raw) > 64:
        raise ConfigurationError(f"{name} must be an integer")
    try:
        return int(raw, 10)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc


def _env_float(
    env: Mapping[str, str],
    name: str,
    default: float,
) -> float:
    raw = env.get(name)
    if raw is None:
        return default
    if not isinstance(raw, str) or len(raw) > 64:
        raise ConfigurationError(f"{name} must be a number")
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc


def _env_bool(
    env: Mapping[str, str],
    name: str,
    default: bool,
) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ConfigurationError(f"{name} must be a boolean")
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be a boolean")


def _env_alias(
    env: Mapping[str, str],
    primary: str,
    alias: str,
) -> str | None:
    primary_value = env.get(primary)
    alias_value = env.get(alias)
    if primary_value is not None and alias_value is not None and primary_value != alias_value:
        raise ConfigurationError(f"{primary} and {alias} cannot conflict")
    return primary_value if primary_value is not None else alias_value


def _env_alias_int(
    env: Mapping[str, str],
    primary: str,
    alias: str,
    default: int,
) -> int:
    raw = _env_alias(env, primary, alias)
    if raw is None:
        return default
    return _env_int({primary: raw}, primary, default)


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    """One immutable, typed API runtime configuration."""

    bind_host: str = "127.0.0.1"
    bind_port: int = 8000
    bearer_token: SecretValue | None = None
    cors_origins: tuple[str, ...] = ()

    max_active_work: int = 4
    max_pending_work: int = 32
    global_bucket_capacity: int = 64
    global_bucket_refill_per_second: float = 8.0
    per_client_bucket_capacity: int = 8
    per_client_bucket_refill_per_second: float = 2.0
    max_client_buckets: int = 4096

    shutdown_deadline_seconds: float = 30.0
    shutdown_cooperative_grace_seconds: float = 5.0

    store_max_bytes: int = 64 * 1024 * 1024
    store_max_records: int = 10_000
    store_max_record_bytes: int = 256 * 1024
    store_max_depth: int = 16
    store_max_nodes: int = 4096
    store_max_key_bytes: int = 256
    store_max_string_bytes: int = 64 * 1024
    store_max_list_limit: int = 1000

    retention_enabled: bool = False
    retention_dry_run: bool = True
    retention_max_age_days: int = 30
    retention_max_terminal_runs: int = 1000
    retention_max_bytes: int = 10 * 1024 * 1024 * 1024

    def __post_init__(self) -> None:
        host = _validate_bind_host(self.bind_host)
        object.__setattr__(self, "bind_host", host)
        _require_int("LATTICE_API_BIND_PORT", self.bind_port, 1, 65_535)

        if self.bearer_token is not None:
            if not isinstance(self.bearer_token, SecretValue):
                raise ConfigurationError("bearer_token must be a SecretValue")
            _validate_bearer_token(self.bearer_token.reveal())
        if not is_literal_loopback(host) and self.bearer_token is None:
            raise ConfigurationError("non-loopback API exposure requires LATTICE_API_BEARER_TOKEN")

        if not isinstance(self.cors_origins, tuple):
            raise ConfigurationError("cors_origins must be an immutable tuple")
        if len(self.cors_origins) > MAX_CORS_ORIGINS:
            raise ConfigurationError("too many CORS origins")
        normalized_origins = tuple(
            dict.fromkeys(_validate_origin(origin) for origin in self.cors_origins)
        )
        object.__setattr__(self, "cors_origins", normalized_origins)

        _require_int("LATTICE_API_MAX_ACTIVE_WORK", self.max_active_work, 1, 64)
        _require_int("LATTICE_API_MAX_PENDING_WORK", self.max_pending_work, 0, 4096)
        _require_int(
            "LATTICE_API_GLOBAL_BUCKET_CAPACITY",
            self.global_bucket_capacity,
            1,
            100_000,
        )
        global_refill = _require_float(
            "LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND",
            self.global_bucket_refill_per_second,
            0.001,
            10_000.0,
        )
        object.__setattr__(self, "global_bucket_refill_per_second", global_refill)
        _require_int(
            "LATTICE_API_PER_CLIENT_BUCKET_CAPACITY",
            self.per_client_bucket_capacity,
            1,
            10_000,
        )
        per_client_refill = _require_float(
            "LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND",
            self.per_client_bucket_refill_per_second,
            0.001,
            1000.0,
        )
        object.__setattr__(self, "per_client_bucket_refill_per_second", per_client_refill)
        _require_int(
            "LATTICE_API_MAX_CLIENT_BUCKETS",
            self.max_client_buckets,
            1,
            100_000,
        )

        deadline = _require_float(
            "LATTICE_API_SHUTDOWN_DEADLINE_SECONDS",
            self.shutdown_deadline_seconds,
            0.1,
            300.0,
        )
        object.__setattr__(self, "shutdown_deadline_seconds", deadline)
        grace = _require_float(
            "LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS",
            self.shutdown_cooperative_grace_seconds,
            0.0,
            300.0,
        )
        object.__setattr__(self, "shutdown_cooperative_grace_seconds", grace)
        if grace > deadline:
            raise ConfigurationError(
                "shutdown cooperative grace cannot exceed the shutdown deadline"
            )

        store_bytes = _require_int(
            "LATTICE_API_STORE_MAX_BYTES",
            self.store_max_bytes,
            1024 * 1024,
            1024 * 1024 * 1024,
        )
        _require_int(
            "LATTICE_API_STORE_MAX_RECORDS",
            self.store_max_records,
            1,
            1_000_000,
        )
        record_bytes = _require_int(
            "LATTICE_API_STORE_MAX_RECORD_BYTES",
            self.store_max_record_bytes,
            1024,
            64 * 1024 * 1024,
        )
        if record_bytes > store_bytes:
            raise ConfigurationError("store record bound cannot exceed store byte bound")
        _require_int("LATTICE_API_STORE_MAX_DEPTH", self.store_max_depth, 1, 64)
        _require_int(
            "LATTICE_API_STORE_MAX_NODES",
            self.store_max_nodes,
            1,
            1_000_000,
        )
        key_bytes = _require_int(
            "LATTICE_API_STORE_MAX_KEY_BYTES",
            self.store_max_key_bytes,
            1,
            4096,
        )
        string_bytes = _require_int(
            "LATTICE_API_STORE_MAX_STRING_BYTES",
            self.store_max_string_bytes,
            1,
            16 * 1024 * 1024,
        )
        if key_bytes > string_bytes or string_bytes > record_bytes:
            raise ConfigurationError(
                "store key/string bounds must fit within the record byte bound"
            )
        _require_int(
            "LATTICE_API_STORE_MAX_LIST_LIMIT",
            self.store_max_list_limit,
            1,
            100_000,
        )

        if not isinstance(self.retention_enabled, bool):
            raise ConfigurationError("LATTICE_API_RETENTION_ENABLED must be a boolean")
        if not isinstance(self.retention_dry_run, bool):
            raise ConfigurationError("LATTICE_API_RETENTION_DRY_RUN must be a boolean")
        _require_int(
            "LATTICE_API_RETENTION_MAX_AGE_DAYS",
            self.retention_max_age_days,
            1,
            36_500,
        )
        _require_int(
            "LATTICE_API_RETENTION_MAX_TERMINAL_RUNS",
            self.retention_max_terminal_runs,
            1,
            1_000_000,
        )
        _require_int(
            "LATTICE_API_RETENTION_MAX_BYTES",
            self.retention_max_bytes,
            1024 * 1024,
            1024 * 1024 * 1024 * 1024,
        )

    @property
    def token_free_loopback(self) -> bool:
        """Whether requests may omit Authorization on this literal bind."""

        return is_literal_loopback(self.bind_host) and self.bearer_token is None

    @property
    def authentication_required(self) -> bool:
        return not self.token_free_loopback

    @property
    def store_max_index_bytes(self) -> int:
        """JobStore-compatible name for the complete index byte bound."""

        return self.store_max_bytes

    @property
    def store_max_record_depth(self) -> int:
        return self.store_max_depth

    @property
    def store_max_record_nodes(self) -> int:
        return self.store_max_nodes

    def is_cors_origin_allowed(self, origin: str | None) -> bool:
        return origin_is_allowed(origin, self.cors_origins)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> RuntimeConfig:
        """Parse a complete configuration from an environment mapping."""

        source = os.environ if env is None else env
        raw_token = source.get("LATTICE_API_BEARER_TOKEN")
        if raw_token is not None and not isinstance(raw_token, str):
            raise ConfigurationError("LATTICE_API_BEARER_TOKEN must be a strong bearer token")
        token = SecretValue(raw_token) if raw_token else None
        bind_host = _env_alias(source, "LATTICE_API_BIND_HOST", "LATTICE_API_HOST")
        return cls(
            bind_host="127.0.0.1" if bind_host is None else bind_host,
            bind_port=_env_alias_int(source, "LATTICE_API_BIND_PORT", "LATTICE_API_PORT", 8000),
            bearer_token=token,
            cors_origins=_parse_cors_origins(source.get("LATTICE_API_CORS_ORIGINS")),
            max_active_work=_env_int(source, "LATTICE_API_MAX_ACTIVE_WORK", 4),
            max_pending_work=_env_int(source, "LATTICE_API_MAX_PENDING_WORK", 32),
            global_bucket_capacity=_env_int(source, "LATTICE_API_GLOBAL_BUCKET_CAPACITY", 64),
            global_bucket_refill_per_second=_env_float(
                source,
                "LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND",
                8.0,
            ),
            per_client_bucket_capacity=_env_int(
                source, "LATTICE_API_PER_CLIENT_BUCKET_CAPACITY", 8
            ),
            per_client_bucket_refill_per_second=_env_float(
                source,
                "LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND",
                2.0,
            ),
            max_client_buckets=_env_alias_int(
                source,
                "LATTICE_API_MAX_CLIENT_BUCKETS",
                "LATTICE_API_CLIENT_BUCKET_MAX_ENTRIES",
                4096,
            ),
            shutdown_deadline_seconds=_env_float(
                source, "LATTICE_API_SHUTDOWN_DEADLINE_SECONDS", 30.0
            ),
            shutdown_cooperative_grace_seconds=_env_float(
                source,
                "LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS",
                5.0,
            ),
            store_max_bytes=_env_int(source, "LATTICE_API_STORE_MAX_BYTES", 64 * 1024 * 1024),
            store_max_records=_env_int(source, "LATTICE_API_STORE_MAX_RECORDS", 10_000),
            store_max_record_bytes=_env_int(
                source,
                "LATTICE_API_STORE_MAX_RECORD_BYTES",
                256 * 1024,
            ),
            store_max_depth=_env_int(source, "LATTICE_API_STORE_MAX_DEPTH", 16),
            store_max_nodes=_env_int(source, "LATTICE_API_STORE_MAX_NODES", 4096),
            store_max_key_bytes=_env_int(source, "LATTICE_API_STORE_MAX_KEY_BYTES", 256),
            store_max_string_bytes=_env_int(
                source, "LATTICE_API_STORE_MAX_STRING_BYTES", 64 * 1024
            ),
            store_max_list_limit=_env_int(source, "LATTICE_API_STORE_MAX_LIST_LIMIT", 1000),
            retention_enabled=_env_bool(source, "LATTICE_API_RETENTION_ENABLED", False),
            retention_dry_run=_env_bool(source, "LATTICE_API_RETENTION_DRY_RUN", True),
            retention_max_age_days=_env_int(source, "LATTICE_API_RETENTION_MAX_AGE_DAYS", 30),
            retention_max_terminal_runs=_env_int(
                source,
                "LATTICE_API_RETENTION_MAX_TERMINAL_RUNS",
                1000,
            ),
            retention_max_bytes=_env_int(
                source,
                "LATTICE_API_RETENTION_MAX_BYTES",
                10 * 1024 * 1024 * 1024,
            ),
        )


def cache_headers(
    policy: CachePolicy,
    *,
    content_hash: str | None = None,
) -> dict[str, str]:
    """Return headers for sensitive state or immutable hash-addressed bytes."""

    if policy is CachePolicy.NO_STORE:
        if content_hash is not None:
            raise ValueError("no-store responses do not accept a content hash")
        return {"Cache-Control": "no-store"}
    if policy is CachePolicy.IMMUTABLE_PRIVATE:
        if not isinstance(content_hash, str) or _SHA256_PATTERN.fullmatch(content_hash) is None:
            raise ValueError("immutable responses require a lowercase SHA-256 hash")
        return {
            "Cache-Control": "private, max-age=31536000, immutable",
            "ETag": f'"sha256-{content_hash}"',
        }
    raise ValueError("unknown cache policy")


def no_store_headers() -> dict[str, str]:
    return cache_headers(CachePolicy.NO_STORE)


def immutable_asset_headers(content_hash: str) -> dict[str, str]:
    return cache_headers(CachePolicy.IMMUTABLE_PRIVATE, content_hash=content_hash)
