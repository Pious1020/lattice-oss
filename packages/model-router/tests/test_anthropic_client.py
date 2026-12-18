"""Tests for model_router.clients.anthropic_client."""

from __future__ import annotations

import json
from typing import Any

import pytest

from model_router.clients.anthropic_client import AnthropicModel, MissingKeyError
from model_router.guard import SecretLeakError


# ---------------------------------------------------------------------------
# Fake transport builder
# ---------------------------------------------------------------------------


def _make_transport(
    text: str = "hello",
    input_tokens: int = 10,
    output_tokens: int = 5,
    *,
    capture: list[dict[str, Any]] | None = None,
):
    """Return a fake transport that records every request dict it receives."""

    def transport(req: dict[str, Any]) -> dict[str, Any]:
        if capture is not None:
            capture.append(req)
        return {
            "content": [{"type": "text", "text": text}],
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        }

    return transport


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_missing_key_raises_on_construction(monkeypatch) -> None:
    """No api_key and no env var → MissingKeyError('MB-01') at construction."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(MissingKeyError, match="MB-01"):
        AnthropicModel(api_key=None, transport=_make_transport())


def test_missing_key_env_var_accepted(monkeypatch) -> None:
    """ANTHROPIC_API_KEY env var is used as fallback — no error."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-test-key")
    # Supply a transport so no real HTTP call is made
    model = AnthropicModel(transport=_make_transport("ok", 5, 3))
    text, in_tok, out_tok = model.complete("hi", max_tokens=10)
    assert text == "ok"
    assert in_tok == 5
    assert out_tok == 3


def test_env_var_fallback_with_transport(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key-123")
    requests: list[dict[str, Any]] = []
    model = AnthropicModel(transport=_make_transport("hello", capture=requests))
    text, in_tok, out_tok = model.complete("say hello", max_tokens=100)
    assert text == "hello"
    assert in_tok == 10
    assert out_tok == 5


def test_explicit_key_with_transport(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    model = AnthropicModel(api_key="sk-test", transport=_make_transport("result", 20, 8))
    text, in_tok, out_tok = model.complete("test prompt", max_tokens=512)
    assert text == "result"
    assert in_tok == 20
    assert out_tok == 8


def test_transport_receives_correct_url(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reqs: list[dict[str, Any]] = []
    model = AnthropicModel(api_key="sk-test", transport=_make_transport(capture=reqs))
    model.complete("prompt", max_tokens=100)
    assert len(reqs) == 1
    assert reqs[0]["url"] == "https://api.anthropic.com/v1/messages"


def test_transport_receives_correct_headers(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reqs: list[dict[str, Any]] = []
    model = AnthropicModel(api_key="my-key", transport=_make_transport(capture=reqs))
    model.complete("prompt", max_tokens=256)
    headers = reqs[0]["headers"]
    assert headers["x-api-key"] == "my-key"
    assert headers["anthropic-version"] == "2023-06-01"
    assert headers["content-type"] == "application/json"


def test_transport_receives_correct_body_shape(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reqs: list[dict[str, Any]] = []
    model = AnthropicModel(
        api_key="sk-test", model_id="claude-haiku-4-5", transport=_make_transport(capture=reqs)
    )
    model.complete("hello world", max_tokens=128)
    body = json.loads(reqs[0]["body"])
    assert body["model"] == "claude-haiku-4-5"
    assert body["max_tokens"] == 128
    assert body["messages"] == [{"role": "user", "content": "hello world"}]


def test_default_model_id(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reqs: list[dict[str, Any]] = []
    model = AnthropicModel(api_key="sk-x", transport=_make_transport(capture=reqs))
    model.complete("x", max_tokens=64)
    body = json.loads(reqs[0]["body"])
    assert body["model"] == "claude-sonnet-5"


def test_body_is_bytes(monkeypatch) -> None:
    """The body passed to transport must be bytes (ready for HTTP)."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    reqs: list[dict[str, Any]] = []
    model = AnthropicModel(api_key="sk-x", transport=_make_transport(capture=reqs))
    model.complete("x", max_tokens=64)
    assert isinstance(reqs[0]["body"], bytes)


def test_complete_returns_text_and_tokens(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    model = AnthropicModel(
        api_key="sk-t", transport=_make_transport("response text", 42, 17)
    )
    text, in_tok, out_tok = model.complete("q", max_tokens=512)
    assert text == "response text"
    assert in_tok == 42
    assert out_tok == 17


def test_direct_client_rejects_secret_prompt_before_transport(monkeypatch) -> None:
    requests = []
    model = AnthropicModel(api_key="configured-key", transport=requests.append)
    leaked = "active-anthropic-token"

    with pytest.raises(SecretLeakError) as exc_info:
        model.complete(f"ANTHROPIC_API_KEY={leaked}")

    assert requests == []
    assert leaked not in str(exc_info.value)
