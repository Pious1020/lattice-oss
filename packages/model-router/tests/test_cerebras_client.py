from __future__ import annotations

import json
import multiprocessing
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from model_router.clients import cerebras_client
from model_router.clients.cerebras_client import (
    CEREBRAS_BASE_URL,
    CerebrasHTTPError,
    CerebrasModel,
    CerebrasNetworkError,
    MissingCerebrasKeyError,
)
from model_router.guard import SecretLeakError


def _response(text: str = "{}", prompt_tokens: int = 12, completion_tokens: int = 5):
    return {
        "choices": [{"message": {"content": text}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    }


def _blocking_http_worker(
    _sender: Any,
    _request: dict[str, Any],
    _deadline: float,
    _timeout_s: float,
) -> None:
    """Spawn-safe fixture standing in for a blocked socket owner."""

    while True:
        time.sleep(0.05)


def test_cerebras_requires_its_dedicated_key(monkeypatch):
    monkeypatch.delenv("CEREBRAS_API_KEY", raising=False)

    with pytest.raises(MissingCerebrasKeyError, match="CEREBRAS_API_KEY is required"):
        CerebrasModel()


def test_cerebras_builds_openai_compatible_gpt_oss_request(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    requests = []
    model = CerebrasModel(transport=lambda request: requests.append(request) or _response())

    text, input_tokens, output_tokens = model.complete("author the full plan", 256)

    assert (text, input_tokens, output_tokens) == ("{}", 12, 5)
    assert model.model_id == "gpt-oss-120b"
    request = requests[0]
    assert request["url"] == f"{CEREBRAS_BASE_URL}/chat/completions"
    assert request["headers"]["accept"] == "application/json"
    assert request["headers"]["authorization"] == "Bearer cerebras-fixture-secret"
    assert request["headers"]["content-type"] == "application/json"
    assert request["headers"]["user-agent"] == "lattice-model-router/0.1"
    assert json.loads(request["body"]) == {
        "model": "gpt-oss-120b",
        "messages": [{"role": "user", "content": "author the full plan"}],
        "max_tokens": 256,
        "stream": False,
        "temperature": 0.0,
        "top_p": 1.0,
        "seed": 0,
    }


def test_cerebras_retries_transient_status_without_leaking_key(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    calls = 0
    sleeps = []

    def transport(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise CerebrasHTTPError(429)
        return _response()

    CerebrasModel(
        transport=transport, sleep_fn=sleeps.append, jitter_fn=lambda _limit: 0.0
    ).complete("safe prompt")

    assert calls == 2
    assert sleeps == [0.25]


def test_cerebras_http_transport_overrides_urllib_browser_signature(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    captured = {}
    payload = json.dumps(_response()).encode("utf-8")

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            return payload

    def urlopen(request, *, timeout):
        captured["headers"] = {
            key.casefold(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(cerebras_client.urllib.request, "urlopen", urlopen)

    CerebrasModel(timeout_s=17.5, max_retries=0).complete("safe prompt")

    assert captured == {
        "headers": {
            "accept": "application/json",
            "authorization": "Bearer cerebras-fixture-secret",
            "content-type": "application/json",
            "user-agent": "lattice-model-router/0.1",
        },
        "timeout": 17.5,
    }


def test_cerebras_direct_client_rejects_credentials_in_prompt(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "configured-provider-key")
    model = CerebrasModel(transport=lambda _request: _response())

    with pytest.raises(SecretLeakError):
        model.complete("CEREBRAS_API_KEY=cerebras-secret-value")


def test_cerebras_injected_bounded_transport_declares_capability(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    cancel = threading.Event()
    requests: list[dict[str, Any]] = []

    def bounded_transport(
        request: dict[str, Any], *, cancel: threading.Event, deadline: float
    ) -> dict[str, Any]:
        assert cancel.is_set() is False
        assert deadline == 50.0
        requests.append(request)
        return _response("bounded", 7, 3)

    model = CerebrasModel(
        transport=lambda _request: _response("legacy"),
        bounded_transport=bounded_transport,
        monotonic=lambda: 10.0,
    )

    assert model.bounded_completion_version == 1
    assert model.complete_bounded(
        "bounded prompt", 256, cancel=cancel, deadline=50.0
    ) == ("bounded", 7, 3)
    assert requests[0]["timeout"] == 40.0
    body = json.loads(requests[0]["body"])
    assert body["max_tokens"] == 256
    assert {key: body[key] for key in ("temperature", "top_p", "seed")} == {
        "temperature": 0.0,
        "top_p": 1.0,
        "seed": 0,
    }


def test_cerebras_legacy_injected_transport_is_not_claimed_as_bounded(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    calls: list[dict[str, Any]] = []
    model = CerebrasModel(transport=lambda request: calls.append(request) or _response())

    assert model.complete("legacy prompt") == ("{}", 12, 5)
    assert model.bounded_completion_version is None
    with pytest.raises(CerebrasNetworkError, match="does not support bounded"):
        model.complete_bounded(
            "bounded prompt",
            cancel=threading.Event(),
            deadline=time.monotonic() + 10,
        )
    assert len(calls) == 1


def test_cerebras_bounded_429_retries_and_exhaustion_is_rate_limited(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    requests: list[dict[str, Any]] = []
    sleeps: list[float] = []

    class Clock:
        value = 1.0

        def monotonic(self) -> float:
            return self.value

        def sleep(self, duration: float) -> None:
            sleeps.append(duration)
            self.value += duration

    clock = Clock()

    def bounded_transport(
        request: dict[str, Any], *, cancel: threading.Event, deadline: float
    ) -> dict[str, Any]:
        assert cancel.is_set() is False
        assert deadline == 10.0
        requests.append(request)
        raise CerebrasHTTPError(429)

    model = CerebrasModel(
        transport=lambda _request: _response(),
        bounded_transport=bounded_transport,
        timeout_s=20.0,
        max_retries=2,
        backoff_s=(1.0,),
        jitter_fn=lambda _limit: 0.0,
        sleep_fn=clock.sleep,
        monotonic=clock.monotonic,
    )

    with pytest.raises(CerebrasHTTPError) as exc_info:
        model.complete_bounded("prompt", cancel=threading.Event(), deadline=10.0)
    assert exc_info.value.status_code == 429
    assert getattr(exc_info.value, "provider_rate_limited", False) is True
    assert len(requests) == 3
    assert [request["timeout"] for request in requests] == [9.0, 8.0, 7.0]
    assert sleeps == [1.0, 1.0]


def test_cerebras_bounded_429_honors_retry_after(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    sleeps: list[float] = []
    calls = 0

    class Clock:
        value = 1.0

        def monotonic(self) -> float:
            return self.value

        def sleep(self, duration: float) -> None:
            sleeps.append(duration)
            self.value += duration

    clock = Clock()

    def bounded_transport(
        _request: dict[str, Any], *, cancel: threading.Event, deadline: float
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise CerebrasHTTPError(429, retry_after_s=2.0)
        return _response("ok")

    model = CerebrasModel(
        transport=lambda _request: _response(),
        bounded_transport=bounded_transport,
        max_retries=1,
        jitter_fn=lambda _limit: 0.0,
        sleep_fn=clock.sleep,
        monotonic=clock.monotonic,
    )
    assert model.complete_bounded(
        "prompt", cancel=threading.Event(), deadline=10.0
    ) == ("ok", 12, 5)
    assert sleeps == [2.0]


def test_cerebras_retry_after_header_is_parsed(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    assert CerebrasModel._retry_after_seconds("2") == 2.0
    assert CerebrasModel._retry_after_seconds("not-a-delay") is None


def test_cerebras_bounded_transport_failure_respects_expired_deadline(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")

    class Clock:
        value = 1.0

        def monotonic(self) -> float:
            return self.value

    clock = Clock()
    attempts = 0

    def bounded_transport(
        _request: dict[str, Any], *, cancel: threading.Event, deadline: float
    ) -> dict[str, Any]:
        nonlocal attempts
        attempts += 1
        assert cancel.is_set() is False
        assert deadline == 1.12
        clock.value = deadline
        raise CerebrasNetworkError("fixture transient")

    model = CerebrasModel(
        transport=lambda _request: _response(),
        bounded_transport=bounded_transport,
        max_retries=3,
        backoff_s=(10.0,),
        monotonic=clock.monotonic,
    )

    with pytest.raises(TimeoutError, match="absolute deadline"):
        model.complete_bounded(
            "prompt", cancel=threading.Event(), deadline=1.12
        )
    assert attempts == 1


def test_cerebras_bounded_call_cancels_during_blocked_transport(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    entered = threading.Event()
    cancel = threading.Event()

    def bounded_transport(
        _request: dict[str, Any], *, cancel: threading.Event, deadline: float
    ) -> dict[str, Any]:
        assert deadline > time.monotonic()
        entered.set()
        assert cancel.wait(timeout=5)
        raise TimeoutError("fixture transport observed cancellation")

    model = CerebrasModel(
        transport=lambda _request: _response(),
        bounded_transport=bounded_transport,
        max_retries=0,
    )
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            model.complete_bounded,
            "prompt",
            cancel=cancel,
            deadline=time.monotonic() + 10,
        )
        assert entered.wait(timeout=5)
        cancel.set()
        with pytest.raises(TimeoutError, match="observed cancellation"):
            future.result(timeout=5)


def test_cerebras_default_http_owner_is_terminated_and_reaped(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "cerebras-fixture-secret")
    model = CerebrasModel(max_retries=0, http_worker=_blocking_http_worker)
    assert model.bounded_completion_version == 1

    def active_children() -> list[multiprocessing.Process]:
        return [
            child
            for child in multiprocessing.active_children()
            if child.name == "lattice-cerebras-http"
        ]

    def wait_for_child(expected: bool, timeout: float = 5.0) -> None:
        until = time.monotonic() + timeout
        while bool(active_children()) is not expected and time.monotonic() < until:
            time.sleep(0.01)
        assert bool(active_children()) is expected

    for _ in range(2):
        cancel = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                model.complete_bounded,
                "prompt",
                cancel=cancel,
                deadline=time.monotonic() + 10,
            )
            wait_for_child(True)
            cancel.set()
            with pytest.raises(TimeoutError, match="canceled"):
                future.result(timeout=5)
        wait_for_child(False)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            model.complete_bounded,
            "prompt",
            cancel=threading.Event(),
            deadline=time.monotonic() + 0.5,
        )
        wait_for_child(True)
        with pytest.raises(TimeoutError, match="absolute deadline"):
            future.result(timeout=5)
    wait_for_child(False)
