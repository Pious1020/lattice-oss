from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from api import config as config_module
from api.config import (
    AUTHENTICATION_ERROR_DETAIL,
    MAX_AUTHORIZATION_HEADER_BYTES,
    MAX_BEARER_TOKEN_BYTES,
    MAX_REQUEST_HEADER_COUNT,
    AuthenticationError,
    CachePolicy,
    ConfigurationError,
    RuntimeConfig,
    SecretValue,
    authorize_request,
    cache_headers,
    constant_time_token_matches,
    immutable_asset_headers,
    is_literal_loopback,
    no_store_headers,
)


STRONG_TOKEN = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ._~-"


def _remote_config(**extra: str) -> RuntimeConfig:
    return RuntimeConfig.from_env(
        {
            "LATTICE_API_BIND_HOST": "0.0.0.0",
            "LATTICE_API_BEARER_TOKEN": STRONG_TOKEN,
            **extra,
        }
    )


def _auth_error(config: RuntimeConfig, headers: list[tuple[bytes, bytes]]) -> str:
    with pytest.raises(AuthenticationError) as caught:
        authorize_request(config, headers)
    assert caught.value.status_code == 401
    assert caught.value.response_headers == (("WWW-Authenticate", "Bearer"),)
    return str(caught.value)


def test_defaults_are_immutable_loopback_first_and_retention_safe() -> None:
    config = RuntimeConfig.from_env({})

    assert config.bind_host == "127.0.0.1"
    assert config.bind_port == 8000
    assert config.token_free_loopback is True
    assert config.authentication_required is False
    assert config.bearer_token is None
    assert config.cors_origins == ()
    assert config.max_active_work > 0
    assert config.max_pending_work >= 0
    assert config.retention_enabled is False
    assert config.retention_dry_run is True
    assert config.retention_max_age_days > 0
    assert config.retention_max_terminal_runs > 0
    assert config.retention_max_bytes > 0
    with pytest.raises(FrozenInstanceError):
        config.bind_host = "0.0.0.0"  # type: ignore[misc]


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "127.0.0.2", "::1", "::ffff:127.0.0.1"],
)
def test_ipv4_and_ipv6_loopback_literals_are_token_free(address: str) -> None:
    config = RuntimeConfig.from_env({"LATTICE_API_BIND_HOST": address})

    assert is_literal_loopback(address)
    assert config.token_free_loopback
    assert authorize_request(config, [])


@pytest.mark.parametrize(
    "address",
    [
        "0.0.0.0",
        "::",
        "192.168.1.4",
        "localhost",
    ],
)
def test_every_nonliteral_loopback_bind_fails_closed_without_token(
    address: str,
) -> None:
    assert not is_literal_loopback(address)
    with pytest.raises(ConfigurationError, match="requires LATTICE_API_BEARER_TOKEN"):
        RuntimeConfig.from_env({"LATTICE_API_BIND_HOST": address})


@pytest.mark.parametrize("address", ["[::1]", "127.0.0.1:8000", "https://127.0.0.1", "\ud800"])
def test_bind_host_rejects_non_address_syntax(address: str) -> None:
    with pytest.raises(ConfigurationError, match="must be a bind address"):
        RuntimeConfig.from_env(
            {
                "LATTICE_API_BIND_HOST": address,
                "LATTICE_API_BEARER_TOKEN": STRONG_TOKEN,
            }
        )


def test_non_loopback_accepts_strong_token_and_repr_never_reveals_it() -> None:
    config = _remote_config()

    assert config.authentication_required
    assert config.bearer_token is not None
    assert config.bearer_token.reveal() == STRONG_TOKEN
    assert STRONG_TOKEN not in repr(config)
    assert STRONG_TOKEN not in repr(config.bearer_token)
    assert STRONG_TOKEN not in str(config.bearer_token)
    assert "redacted" in repr(config)


def test_established_host_and_port_aliases_are_supported_without_ambiguity() -> None:
    config = RuntimeConfig.from_env({"LATTICE_API_HOST": "::1", "LATTICE_API_PORT": "9000"})

    assert config.bind_host == "::1"
    assert config.bind_port == 9000
    with pytest.raises(ConfigurationError, match="cannot conflict"):
        RuntimeConfig.from_env({"LATTICE_API_BIND_PORT": "8000", "LATTICE_API_PORT": "9000"})
    alias_config = RuntimeConfig.from_env({"LATTICE_API_CLIENT_BUCKET_MAX_ENTRIES": "100"})
    assert alias_config.max_client_buckets == 100


@pytest.mark.parametrize(
    "token",
    [
        "short",
        "A" * 64,
        "abc123" * 6,
        "contains whitespace " + "x" * 40,
        "not-ascii-é" * 8,
        "0123456789abcdef" * ((MAX_BEARER_TOKEN_BYTES // 16) + 1),
    ],
)
def test_weak_malformed_and_oversize_configured_tokens_are_rejected(
    token: str,
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        RuntimeConfig.from_env(
            {
                "LATTICE_API_BIND_HOST": "0.0.0.0",
                "LATTICE_API_BEARER_TOKEN": token,
            }
        )
    assert token not in str(caught.value)


def test_authorization_uses_bearer_token_and_ignores_locality_spoof_headers() -> None:
    config = _remote_config()
    spoofed_locality = [
        (b"host", b"127.0.0.1:8000"),
        (b"forwarded", b"for=127.0.0.1;host=localhost"),
        (b"x-forwarded-for", b"127.0.0.1"),
        (b"x-real-ip", b"127.0.0.1"),
    ]

    assert _auth_error(config, spoofed_locality) == AUTHENTICATION_ERROR_DETAIL
    assert authorize_request(
        config,
        [*spoofed_locality, (b"authorization", f"Bearer {STRONG_TOKEN}".encode())],
    )


def test_explicit_token_on_loopback_enables_authentication() -> None:
    config = RuntimeConfig.from_env({"LATTICE_API_BEARER_TOKEN": STRONG_TOKEN})

    assert config.token_free_loopback is False
    assert config.authentication_required is True
    assert _auth_error(config, []) == AUTHENTICATION_ERROR_DETAIL


def test_token_free_loopback_rejects_unconfigured_authorization_header() -> None:
    config = RuntimeConfig.from_env({})

    assert (
        _auth_error(config, [(b"authorization", f"Bearer {STRONG_TOKEN}".encode())])
        == AUTHENTICATION_ERROR_DETAIL
    )


@pytest.mark.parametrize(
    "headers",
    [
        [(b"authorization", b"Bearer wrong")],
        [(b"authorization", b"Basic abc")],
        [(b"authorization", b"bearer")],
        [(b"authorization", b"Bearer two tokens")],
        [(b"authorization", b"Bearer ")],
        [(b"authorization", b"Bearer bad:token")],
    ],
)
def test_malformed_and_wrong_auth_headers_have_one_generic_error(
    headers: list[tuple[bytes, bytes]],
) -> None:
    assert _auth_error(_remote_config(), headers) == AUTHENTICATION_ERROR_DETAIL


def test_duplicate_oversize_and_excess_header_counts_are_bounded() -> None:
    config = _remote_config()
    valid = f"Bearer {STRONG_TOKEN}".encode()
    cases = [
        [(b"authorization", valid), (b"authorization", valid)],
        [(b"authorization", b"B" * (MAX_AUTHORIZATION_HEADER_BYTES + 1))],
        [(b"x", b"y")] * (MAX_REQUEST_HEADER_COUNT + 1),
        [(b"x", b"y" * config_module.MAX_REQUEST_HEADER_BYTES)],
    ]

    errors = [_auth_error(config, headers) for headers in cases]
    assert errors == [AUTHENTICATION_ERROR_DETAIL] * len(cases)


def test_constant_time_helper_uses_fixed_size_compare_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    real_compare = config_module.hmac.compare_digest

    def spy(left: bytes, right: bytes) -> bool:
        calls.append((left, right))
        return real_compare(left, right)

    monkeypatch.setattr(config_module.hmac, "compare_digest", spy)

    assert constant_time_token_matches(SecretValue(STRONG_TOKEN), STRONG_TOKEN)
    assert not constant_time_token_matches(SecretValue(STRONG_TOKEN), "wrong")
    assert not constant_time_token_matches(
        SecretValue(STRONG_TOKEN), b"x" * (MAX_BEARER_TOKEN_BYTES + 1)
    )
    assert len(calls) == 3
    assert all(len(left) == len(right) == 32 for left, right in calls)


def test_exact_cors_origins_are_canonical_bounded_and_default_disabled() -> None:
    config = RuntimeConfig.from_env(
        {
            "LATTICE_API_CORS_ORIGINS": (
                " HTTPS://EXAMPLE.COM:8443,http://127.0.0.1:3000,"
                "https://[0:0:0:0:0:0:0:1]:4443,https://DEFAULT.example:443 "
            )
        }
    )

    assert config.cors_origins == (
        "https://example.com:8443",
        "http://127.0.0.1:3000",
        "https://[::1]:4443",
        "https://default.example",
    )
    assert config.is_cors_origin_allowed("https://example.com:8443")
    assert not config.is_cors_origin_allowed("HTTPS://EXAMPLE.COM:8443")
    assert not config.is_cors_origin_allowed("https://example.com:8443/")
    assert RuntimeConfig.from_env({}).cors_origins == ()


@pytest.mark.parametrize(
    "origin",
    [
        "*",
        "https://*.example.com",
        "ftp://example.com",
        "https://user:password@example.com",
        "https://example.com/path",
        "https://example.com/",
        "https://example.com?query=yes",
        "https://example.com#fragment",
        "example.com",
        "null",
        "https://example.com:",
        "https://example.com:0",
        "https://example.com:99999",
        "https://[fe80::1%25lo0]",
        "https://example.com\r\nX-Evil: yes",
        "https://\ud800.example",
        "https://example.com,",
        ",https://example.com",
    ],
)
def test_malformed_cors_origins_fail_closed(origin: str) -> None:
    with pytest.raises(ConfigurationError):
        RuntimeConfig.from_env({"LATTICE_API_CORS_ORIGINS": origin})


def test_cors_origin_count_is_bounded() -> None:
    origins = ",".join(
        f"https://origin-{index}.example" for index in range(config_module.MAX_CORS_ORIGINS + 1)
    )

    with pytest.raises(ConfigurationError):
        RuntimeConfig.from_env({"LATTICE_API_CORS_ORIGINS": origins})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LATTICE_API_BIND_PORT", "0"),
        ("LATTICE_API_BIND_PORT", "65536"),
        ("LATTICE_API_MAX_ACTIVE_WORK", "0"),
        ("LATTICE_API_MAX_ACTIVE_WORK", "65"),
        ("LATTICE_API_MAX_PENDING_WORK", "-1"),
        ("LATTICE_API_MAX_PENDING_WORK", "4097"),
        ("LATTICE_API_GLOBAL_BUCKET_CAPACITY", "0"),
        ("LATTICE_API_GLOBAL_BUCKET_CAPACITY", "100001"),
        ("LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND", "0"),
        ("LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND", "nan"),
        ("LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND", "10001"),
        ("LATTICE_API_PER_CLIENT_BUCKET_CAPACITY", "0"),
        ("LATTICE_API_PER_CLIENT_BUCKET_CAPACITY", "10001"),
        ("LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND", "inf"),
        ("LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND", "1001"),
        ("LATTICE_API_MAX_CLIENT_BUCKETS", "0"),
        ("LATTICE_API_MAX_CLIENT_BUCKETS", "100001"),
        ("LATTICE_API_SHUTDOWN_DEADLINE_SECONDS", "0"),
        ("LATTICE_API_SHUTDOWN_DEADLINE_SECONDS", "301"),
        ("LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS", "-1"),
        ("LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS", "301"),
        ("LATTICE_API_STORE_MAX_BYTES", "1048575"),
        ("LATTICE_API_STORE_MAX_BYTES", "1073741825"),
        ("LATTICE_API_STORE_MAX_RECORDS", "0"),
        ("LATTICE_API_STORE_MAX_RECORDS", "1000001"),
        ("LATTICE_API_STORE_MAX_RECORD_BYTES", "1023"),
        ("LATTICE_API_STORE_MAX_RECORD_BYTES", "67108865"),
        ("LATTICE_API_STORE_MAX_DEPTH", "0"),
        ("LATTICE_API_STORE_MAX_DEPTH", "65"),
        ("LATTICE_API_STORE_MAX_NODES", "0"),
        ("LATTICE_API_STORE_MAX_NODES", "1000001"),
        ("LATTICE_API_STORE_MAX_KEY_BYTES", "0"),
        ("LATTICE_API_STORE_MAX_KEY_BYTES", "4097"),
        ("LATTICE_API_STORE_MAX_STRING_BYTES", "0"),
        ("LATTICE_API_STORE_MAX_STRING_BYTES", "16777217"),
        ("LATTICE_API_STORE_MAX_LIST_LIMIT", "0"),
        ("LATTICE_API_STORE_MAX_LIST_LIMIT", "100001"),
        ("LATTICE_API_RETENTION_MAX_AGE_DAYS", "0"),
        ("LATTICE_API_RETENTION_MAX_AGE_DAYS", "36501"),
        ("LATTICE_API_RETENTION_MAX_TERMINAL_RUNS", "0"),
        ("LATTICE_API_RETENTION_MAX_TERMINAL_RUNS", "1000001"),
        ("LATTICE_API_RETENTION_MAX_BYTES", "1048575"),
        ("LATTICE_API_RETENTION_MAX_BYTES", "1099511627777"),
    ],
)
def test_every_numeric_runtime_family_is_bounded(name: str, value: str) -> None:
    with pytest.raises(ConfigurationError):
        RuntimeConfig.from_env({name: value})


def test_numeric_settings_parse_to_typed_values() -> None:
    config = RuntimeConfig.from_env(
        {
            "LATTICE_API_MAX_ACTIVE_WORK": "7",
            "LATTICE_API_MAX_PENDING_WORK": "0",
            "LATTICE_API_GLOBAL_BUCKET_CAPACITY": "70",
            "LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND": "3.5",
            "LATTICE_API_PER_CLIENT_BUCKET_CAPACITY": "9",
            "LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND": "1.25",
            "LATTICE_API_MAX_CLIENT_BUCKETS": "250",
            "LATTICE_API_SHUTDOWN_DEADLINE_SECONDS": "12.5",
            "LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS": "2.5",
            "LATTICE_API_STORE_MAX_BYTES": str(8 * 1024 * 1024),
            "LATTICE_API_STORE_MAX_RECORDS": "500",
            "LATTICE_API_STORE_MAX_RECORD_BYTES": str(64 * 1024),
            "LATTICE_API_STORE_MAX_DEPTH": "12",
            "LATTICE_API_STORE_MAX_NODES": "2000",
            "LATTICE_API_STORE_MAX_KEY_BYTES": "128",
            "LATTICE_API_STORE_MAX_STRING_BYTES": "32768",
            "LATTICE_API_STORE_MAX_LIST_LIMIT": "100",
            "LATTICE_API_RETENTION_ENABLED": "yes",
            "LATTICE_API_RETENTION_DRY_RUN": "off",
            "LATTICE_API_RETENTION_MAX_AGE_DAYS": "60",
            "LATTICE_API_RETENTION_MAX_TERMINAL_RUNS": "250",
            "LATTICE_API_RETENTION_MAX_BYTES": str(1024 * 1024 * 1024),
        }
    )

    assert config.max_active_work == 7
    assert config.max_pending_work == 0
    assert config.global_bucket_capacity == 70
    assert config.global_bucket_refill_per_second == 3.5
    assert config.per_client_bucket_capacity == 9
    assert config.per_client_bucket_refill_per_second == 1.25
    assert config.max_client_buckets == 250
    assert config.shutdown_deadline_seconds == 12.5
    assert config.shutdown_cooperative_grace_seconds == 2.5
    assert config.store_max_bytes == 8 * 1024 * 1024
    assert config.store_max_records == 500
    assert config.store_max_record_bytes == 64 * 1024
    assert config.store_max_depth == 12
    assert config.store_max_nodes == 2000
    assert config.store_max_key_bytes == 128
    assert config.store_max_string_bytes == 32768
    assert config.store_max_list_limit == 100
    assert config.store_max_index_bytes == config.store_max_bytes
    assert config.store_max_record_depth == config.store_max_depth
    assert config.store_max_record_nodes == config.store_max_nodes
    assert config.retention_enabled is True
    assert config.retention_dry_run is False
    assert config.retention_max_age_days == 60
    assert config.retention_max_terminal_runs == 250
    assert config.retention_max_bytes == 1024 * 1024 * 1024


def test_direct_numeric_construction_normalizes_float_fields() -> None:
    config = RuntimeConfig(
        global_bucket_refill_per_second=1,
        per_client_bucket_refill_per_second=1,
        shutdown_deadline_seconds=10,
        shutdown_cooperative_grace_seconds=1,
    )

    assert isinstance(config.global_bucket_refill_per_second, float)
    assert isinstance(config.per_client_bucket_refill_per_second, float)
    assert isinstance(config.shutdown_deadline_seconds, float)
    assert isinstance(config.shutdown_cooperative_grace_seconds, float)


@pytest.mark.parametrize(
    "env",
    [
        {
            "LATTICE_API_SHUTDOWN_DEADLINE_SECONDS": "1",
            "LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS": "2",
        },
        {
            "LATTICE_API_STORE_MAX_BYTES": str(1024 * 1024),
            "LATTICE_API_STORE_MAX_RECORD_BYTES": str(2 * 1024 * 1024),
        },
        {
            "LATTICE_API_STORE_MAX_RECORD_BYTES": "4096",
            "LATTICE_API_STORE_MAX_STRING_BYTES": "8192",
        },
        {
            "LATTICE_API_STORE_MAX_KEY_BYTES": "512",
            "LATTICE_API_STORE_MAX_STRING_BYTES": "256",
        },
        {"LATTICE_API_RETENTION_ENABLED": "maybe"},
        {"LATTICE_API_RETENTION_DRY_RUN": "sometimes"},
    ],
)
def test_cross_field_and_boolean_settings_fail_closed(env: dict[str, str]) -> None:
    with pytest.raises(ConfigurationError):
        RuntimeConfig.from_env(env)


def test_cache_helpers_distinguish_sensitive_and_immutable_responses() -> None:
    digest = "a" * 64

    assert no_store_headers() == {"Cache-Control": "no-store"}
    assert cache_headers(CachePolicy.NO_STORE) == {"Cache-Control": "no-store"}
    assert immutable_asset_headers(digest) == {
        "Cache-Control": "private, max-age=31536000, immutable",
        "ETag": f'"sha256-{digest}"',
    }
    with pytest.raises(ValueError):
        immutable_asset_headers("not-a-content-hash")
    with pytest.raises(ValueError):
        cache_headers(CachePolicy.NO_STORE, content_hash=digest)
