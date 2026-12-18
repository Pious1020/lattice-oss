"""Tests for model_router.clients.gemini_client.

The load-bearing tests here are the error-classification ones. Gemini overloads
429 for a genuine rate limit and for a project with no credits, and 403 for a bad
key and for an API that is not enabled on the project. Reading only the status
code is what turned an unfunded Z.AI account into a multi-hour "rate limit"
misdiagnosis (LOOP_STATE 162). These tests exist so that cannot recur here.
"""

from __future__ import annotations

import json
import time
import urllib.error
from collections.abc import Mapping
from typing import cast

import pytest

from model_router.clients.gemini_client import (
    GeminiHTTPError,
    GeminiInsufficientCreditError,
    GeminiModel,
    GeminiNetworkError,
    GeminiRateLimitError,
    GeminiResponseContentError,
    GeminiServiceBlockedError,
    GeminiServiceDisabledError,
    GeminiTruncatedResponseError,
    MissingGeminiKeyError,
)
from model_router.sampling_gemini import (
    gemini_generation_config,
    normalized_thinking_level,
)


def _usage(prompt: int = 11, candidates: int = 7, thoughts: int = 0) -> dict[str, object]:
    usage: dict[str, object] = {
        "promptTokenCount": prompt,
        "candidatesTokenCount": candidates,
    }
    if thoughts:
        usage["thoughtsTokenCount"] = thoughts
    return usage


def _ok_response(text: str = "hello", **usage_kwargs: int) -> dict[str, object]:
    return {
        "candidates": [
            {"finishReason": "STOP", "content": {"parts": [{"text": text}]}}
        ],
        "usageMetadata": _usage(**usage_kwargs),
        "modelVersion": "gemini-3.6-flash",
    }


def _model(transport, **kwargs) -> GeminiModel:
    return GeminiModel(
        api_key="test-key",
        transport=transport,
        sleep_fn=lambda _s: None,
        **kwargs,
    )


# ---- construction --------------------------------------------------------


def test_missing_key_is_explicit(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(MissingGeminiKeyError):
        GeminiModel()


def test_key_is_read_from_environment(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    model = GeminiModel(transport=lambda _r: _ok_response())
    assert model.complete("hi")[0] == "hello"


@pytest.mark.parametrize("level", ["low", "medium", "high", "HIGH", " Medium "])
def test_supported_thinking_levels_are_accepted(level):
    assert normalized_thinking_level(level) == level.strip().lower()


@pytest.mark.parametrize("level", ["ultra", "", "none", "0"])
def test_unsupported_thinking_level_is_rejected_before_a_call(level):
    # Rejected in the constructor so a bad level never costs a billed request.
    with pytest.raises(ValueError):
        GeminiModel(api_key="k", thinking_level=level, transport=lambda _r: {})


def test_non_string_thinking_level_is_rejected():
    with pytest.raises(TypeError):
        normalized_thinking_level(3)


def test_generation_config_carries_thinking_level_and_sampling():
    config = gemini_generation_config(max_output_tokens=64, thinking_level="high")
    assert config["maxOutputTokens"] == 64
    assert config["thinkingConfig"] == {"thinkingLevel": "high"}
    # Governed low-variance sampling, matching the Cerebras/Z.AI intent.
    assert config["temperature"] == 0.0
    assert config["topP"] == 1.0
    # Gemini exposes no seed on generateContent; none must be invented.
    assert "seed" not in config


def test_generation_config_omits_thinking_when_unset():
    assert "thinkingConfig" not in gemini_generation_config(
        max_output_tokens=8, thinking_level=None
    )


# ---- request shape -------------------------------------------------------


@pytest.mark.parametrize(
    ("surface", "expected_url"),
    [
        (
            # Default. Express Mode is publisher-global: no project or location
            # segment, and it accepts the API key directly.
            "vertex",
            "https://aiplatform.googleapis.com/v1/publishers/google/models/"
            "gemini-3.6-flash:generateContent",
        ),
        (
            "aistudio",
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.6-flash:generateContent",
        ),
    ],
)
def test_request_targets_the_selected_surface(surface, expected_url):
    seen: dict[str, object] = {}

    def transport(request):
        seen.update(request)
        return _ok_response()

    _model(
        transport,
        model_id="gemini-3.6-flash",
        thinking_level="high",
        surface=surface,
    ).complete("hi")
    assert seen["url"] == expected_url
    headers = seen["headers"]
    assert isinstance(headers, dict)
    # Auth keys (AQ.) and standard keys (AIza) both go in this header. A Bearer
    # token is rejected by the native endpoint as an OAuth credential.
    assert headers["x-goog-api-key"] == "test-key"
    assert "authorization" not in headers
    body = json.loads(cast(bytes, seen["body"]))
    assert body["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "high"}


def test_thinking_tokens_are_billed_as_output():
    # A high-thinking call bills thoughts as output but reports them separately.
    # Summing only candidatesTokenCount under-reports cost.
    model = _model(lambda _r: _ok_response(candidates=7, thoughts=120))
    _text, input_tokens, output_tokens, cache_read_tokens = model.complete("hi")
    assert input_tokens == 11
    assert output_tokens == 127
    assert cache_read_tokens is None


def test_cached_content_tokens_are_preserved_and_absence_stays_none():
    response = _ok_response()
    response["usageMetadata"]["cachedContentTokenCount"] = 9
    _text, _input, _output, cache_read_tokens = _model(lambda _r: response).complete("hi")
    assert cache_read_tokens == 9


def test_thought_parts_are_not_returned_as_answer_text():
    response = {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"text": "internal reasoning", "thought": True},
                        {"text": "the answer"},
                    ]
                },
            }
        ],
        "usageMetadata": _usage(),
    }
    assert _model(lambda _r: response).complete("hi")[0] == "the answer"


# ---- error classification: the reason this client exists -----------------


def _http_error(
    status: int,
    payload: Mapping[str, object],
    retry_after: str | None = None,
):
    class _Headers:
        def get(self, name):
            return retry_after if name == "Retry-After" else None

    body = json.dumps(payload).encode()

    class _Err(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("https://x", status, "err", _Headers(), None)  # type: ignore[arg-type]
            self._body = body

        def read(self, n=-1):  # noqa: ARG002 - stdlib signature
            return self._body

    return _Err()


def _urlopen_raising(error):
    """Patch stdlib urlopen so the REAL _http_transport handles the error.

    Classification lives in ``_http_transport`` because that is the only place
    the response body is available. A test double substituted for the transport
    would bypass the very code under test, so these tests drive the real socket
    path with a fake socket.
    """

    def urlopen(_request, timeout=None):  # noqa: ARG001
        raise error

    return urlopen


def _live_model(monkeypatch, error, **kwargs) -> GeminiModel:
    monkeypatch.setattr(
        "model_router.clients.gemini_client.urllib.request.urlopen",
        _urlopen_raising(error),
    )
    return GeminiModel(api_key="test-key", sleep_fn=lambda _s: None, **kwargs)


DEPLETED_BODY = {
    "error": {
        "code": 429,
        "message": (
            "Your prepayment credits are depleted. Please go to AI Studio at "
            "https://ai.studio/projects to manage your project and billing."
        ),
        "status": "RESOURCE_EXHAUSTED",
    }
}

BLOCKED_BODY = {
    "error": {
        "code": 403,
        "message": (
            "Requests to this API generativelanguage.googleapis.com method "
            "google.ai.generativelanguage.v1beta.GenerativeService.GenerateContent "
            "are blocked."
        ),
        "status": "PERMISSION_DENIED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "API_KEY_SERVICE_BLOCKED",
                "metadata": {"consumer": "projects/850347126463"},
            }
        ],
    }
}

QUOTA_BODY = {
    "error": {
        "code": 429,
        "message": "Quota exceeded for quota metric 'Generate requests per minute'.",
        "status": "RESOURCE_EXHAUSTED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "RATE_LIMIT_EXCEEDED",
            }
        ],
    }
}


def test_depleted_credits_is_not_a_rate_limit(monkeypatch):
    """A 429 for missing credits must never be reported as throttling.

    This is the LOOP_STATE 162 defect in Gemini's dialect. The remedy is adding
    credits; a caller that believes it is rate limited will burn its entire
    repair budget waiting for a limit that will never clear.
    """

    calls = {"n": 0}
    error = _http_error(429, DEPLETED_BODY)

    def urlopen(_request, timeout=None):  # noqa: ARG001
        calls["n"] += 1
        raise error

    monkeypatch.setattr(
        "model_router.clients.gemini_client.urllib.request.urlopen", urlopen
    )
    model = GeminiModel(api_key="test-key", sleep_fn=lambda _s: None)
    with pytest.raises(GeminiInsufficientCreditError) as excinfo:
        model.complete("hi")
    assert not isinstance(excinfo.value, GeminiRateLimitError)
    assert excinfo.value.provider_rate_limited is False
    # Not retried: retrying cannot help, and each retry costs wall-clock.
    assert calls["n"] == 1
    assert "retrying cannot help" in str(excinfo.value)


def test_genuine_quota_error_is_a_retryable_rate_limit(monkeypatch):
    calls = {"n": 0}
    error = _http_error(429, QUOTA_BODY, retry_after="0")

    def urlopen(_request, timeout=None):  # noqa: ARG001
        calls["n"] += 1
        raise error

    monkeypatch.setattr(
        "model_router.clients.gemini_client.urllib.request.urlopen", urlopen
    )
    model = GeminiModel(api_key="test-key", sleep_fn=lambda _s: None, max_retries=2)
    with pytest.raises(GeminiRateLimitError) as excinfo:
        model.complete("hi")
    assert excinfo.value.provider_rate_limited is True
    # Genuinely retryable, so the attempt budget is spent.
    assert calls["n"] == 3


def test_service_blocked_is_distinct_and_not_retried(monkeypatch):
    calls = {"n": 0}
    error = _http_error(403, BLOCKED_BODY)

    def urlopen(_request, timeout=None):  # noqa: ARG001
        calls["n"] += 1
        raise error

    monkeypatch.setattr(
        "model_router.clients.gemini_client.urllib.request.urlopen", urlopen
    )
    model = GeminiModel(api_key="test-key", sleep_fn=lambda _s: None)
    with pytest.raises(GeminiServiceBlockedError) as excinfo:
        model.complete("hi")
    assert excinfo.value.reason == "API_KEY_SERVICE_BLOCKED"
    assert excinfo.value.provider_rate_limited is False
    assert calls["n"] == 1
    # The remedy is in the message, because the status alone does not imply it.
    assert "enable the Generative" in str(excinfo.value)


def test_unclassified_http_error_keeps_its_status_and_body(monkeypatch):
    body = {"error": {"code": 400, "message": "bad request", "status": "INVALID_ARGUMENT"}}
    model = _live_model(monkeypatch, _http_error(400, body))
    with pytest.raises(GeminiHTTPError) as excinfo:
        model.complete("hi")
    assert type(excinfo.value) is GeminiHTTPError
    assert excinfo.value.status_code == 400
    assert "bad request" in str(excinfo.value)


def test_missing_error_body_does_not_fabricate_a_diagnosis(monkeypatch):
    # No body means no reason. Say nothing rather than guess: a fabricated
    # diagnosis is worse than an unclassified one.
    model = _live_model(monkeypatch, _http_error(403, {}))
    with pytest.raises(GeminiHTTPError) as excinfo:
        model.complete("hi")
    assert type(excinfo.value) is GeminiHTTPError
    assert excinfo.value.reason is None


# ---- response interpretation --------------------------------------------


def test_token_limit_with_no_content_names_the_remedy():
    response = {
        "candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}],
        "usageMetadata": _usage(candidates=0, thoughts=512),
    }
    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        _model(lambda _r: response, max_retries=0).complete("hi")
    message = str(excinfo.value)
    assert "truncated" in message
    assert "token limit" in message
    assert "thinking_level" in message


def test_partial_text_at_the_token_limit_is_truncation_not_a_completion():
    # The defect this pins: a candidate that emitted part of an answer and then
    # hit MAX_TOKENS used to be returned as if the model had finished, so the
    # vision inspector reported a generic "invalid JSON: JSON syntax at line 9
    # column 21" and failed the part for formatting. The truncation must be
    # named here, at the only place that can still see finishReason.
    partial = '{"feature_inspections": [{"feature_id": "bore", "stat'
    response = {
        "candidates": [
            {"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": partial}]}}
        ],
        "usageMetadata": _usage(candidates=2_048, thoughts=1_600),
    }
    with pytest.raises(GeminiTruncatedResponseError) as excinfo:
        _model(lambda _r: response, max_retries=0).complete("hi")
    message = str(excinfo.value)
    assert "truncated" in message
    assert "token limit" in message
    assert "max_tokens" in message
    # The partial text must never travel back to a caller that would parse it.
    assert partial not in message


def test_truncation_is_a_content_error_not_a_retryable_transport_error():
    # An identical request truncates at the identical place, so classifying
    # truncation as a network fault would spend the retry budget re-earning the
    # same failure and hide the one thing that fixes it.
    assert issubclass(GeminiTruncatedResponseError, GeminiResponseContentError)
    assert not issubclass(GeminiTruncatedResponseError, GeminiNetworkError)


def test_partial_text_stopped_by_a_safety_filter_is_rejected():
    response = {
        "candidates": [
            {"finishReason": "SAFETY", "content": {"parts": [{"text": "half an ans"}]}}
        ],
        "usageMetadata": _usage(),
    }
    with pytest.raises(GeminiResponseContentError, match="SAFETY"):
        _model(lambda _r: response, max_retries=0).complete("hi")


def test_multimodal_truncation_is_reported_as_truncation():
    # The vision inspection path travels through complete_multimodal, so the
    # image-bearing seam needs its own pin, not just the text one.
    response = {
        "candidates": [
            {
                "finishReason": "MAX_TOKENS",
                "content": {"parts": [{"text": '{"feature_inspections": [{"fe'}]},
            }
        ],
        "usageMetadata": _usage(candidates=4_096, thoughts=3_000),
    }
    with pytest.raises(GeminiTruncatedResponseError, match="truncated"):
        _model(lambda _r: response, max_retries=0).complete_multimodal(
            "Inspect every view.",
            [("iso", "image/png", b"\x89PNG\r\n\x1a\nfixture")],
            max_tokens=4_096,
        )


def test_safety_refusal_is_a_content_error_not_a_transport_error():
    # Retrying an identical refused prompt cannot succeed, so this must not be
    # classified as a retryable network fault.
    response = {
        "promptFeedback": {"blockReason": "SAFETY"},
        "usageMetadata": _usage(candidates=0),
    }
    with pytest.raises(GeminiResponseContentError):
        _model(lambda _r: response, max_retries=0).complete("hi")


def test_invalid_usage_metadata_is_rejected():
    response = {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "x"}]}}],
        "usageMetadata": {"promptTokenCount": -1, "candidatesTokenCount": 2},
    }
    with pytest.raises(GeminiNetworkError):
        _model(lambda _r: response, max_retries=0).complete("hi")


@pytest.mark.parametrize("bad", [0, -1, 2.5, True])
def test_max_tokens_must_be_a_positive_int(bad):
    with pytest.raises(ValueError):
        _model(lambda _r: _ok_response()).complete("hi", max_tokens=bad)


# ---- bounded completion --------------------------------------------------


def test_bounded_completion_is_unavailable_for_legacy_transports():
    # A plain callback has no abort contract, so the capability marker must not
    # claim bounded completion.
    model = _model(lambda _r: _ok_response())
    assert model.bounded_completion_version is None
    with pytest.raises(GeminiNetworkError):
        model.complete_bounded(
            "hi", cancel=None, deadline=time.monotonic() + 5
        )


def test_bounded_transport_advertises_the_capability():
    model = GeminiModel(
        api_key="k",
        bounded_transport=lambda _r, **_k: _ok_response(),
        sleep_fn=lambda _s: None,
    )
    assert model.bounded_completion_version == 1
    assert model.bounded_multimodal_completion_version == 1
    text, _i, _o, _cache = model.complete_bounded(
        "hi", cancel=None, deadline=time.monotonic() + 5
    )
    assert text == "hello"


def test_bounded_completion_honours_cancellation():
    model = GeminiModel(
        api_key="k",
        bounded_transport=lambda _r, **_k: _ok_response(),
        sleep_fn=lambda _s: None,
    )
    with pytest.raises(TimeoutError):
        model.complete_bounded(
            "hi", cancel=lambda: True, deadline=time.monotonic() + 5
        )


def test_bounded_completion_rejects_a_non_finite_deadline():
    model = GeminiModel(
        api_key="k",
        bounded_transport=lambda _r, **_k: _ok_response(),
    )
    with pytest.raises(ValueError):
        model.complete_bounded("hi", cancel=None, deadline=float("inf"))


def test_bounded_billing_stop_is_not_retried():
    calls = {"n": 0}

    def bounded(_request, **_kwargs):
        calls["n"] += 1
        # The bounded transport rebuilds the typed error from the worker pipe,
        # so it hands back an already-classified error rather than an HTTPError.
        raise GeminiInsufficientCreditError(
            429, None, reason="RESOURCE_EXHAUSTED", detail="credits are depleted"
        )

    model = GeminiModel(api_key="k", bounded_transport=bounded, sleep_fn=lambda _s: None)
    with pytest.raises(GeminiInsufficientCreditError):
        model.complete_bounded("hi", cancel=None, deadline=time.monotonic() + 30)
    assert calls["n"] == 1


# ---- multimodal ----------------------------------------------------------


def _png() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"0" * 32


def test_multimodal_request_inlines_base64_image_data():
    seen: dict[str, object] = {}

    def bounded(request, **_kwargs):
        seen.update(request)
        return _ok_response("described")

    model = GeminiModel(api_key="k", bounded_transport=bounded, sleep_fn=lambda _s: None)
    text, _i, _o, _cache = model.complete_multimodal_bounded(
        "describe",
        [("shot.png", "image/png", _png())],
        cancel=None,
        deadline=time.monotonic() + 30,
    )
    assert text == "described"
    parts = json.loads(cast(bytes, seen["body"]))["contents"][0]["parts"]
    assert parts[0] == {"text": "describe"}
    # THE VIEW IS NAMED BEFORE THE IMAGE IT NAMES. The inspection prompt tells the
    # model it is looking at "the seven LABELED canonical CAD renders"; this client
    # validated the name and then dropped it, so the model saw seven unlabelled
    # orthographic silhouettes and could not tell top from bottom.
    assert parts[1] == {"text": "Canonical view: shot.png"}
    assert parts[2]["inlineData"]["mimeType"] == "image/png"
    assert parts[2]["inlineData"]["data"]


@pytest.mark.parametrize(
    "images",
    [
        [],
        [("a.png", "text/plain", b"x")],
        [("a.png", "image/png", b"")],
        [("", "image/png", b"x")],
    ],
)
def test_multimodal_rejects_malformed_images(images):
    model = GeminiModel(
        api_key="k",
        bounded_transport=lambda _r, **_k: _ok_response(),
    )
    with pytest.raises(ValueError):
        model.complete_multimodal_bounded(
            "p", images, cancel=None, deadline=time.monotonic() + 5
        )


def test_multimodal_enforces_the_image_count_bound():
    model = GeminiModel(
        api_key="k",
        bounded_transport=lambda _r, **_k: _ok_response(),
    )
    with pytest.raises(ValueError):
        model.complete_multimodal_bounded(
            "p",
            [(f"{i}.png", "image/png", _png()) for i in range(8)],
            cancel=None,
            deadline=time.monotonic() + 5,
        )


# ---- the subprocess boundary: the LOOP_STATE 162 regression guard --------


def test_worker_forwards_the_error_body_across_the_process_boundary():
    """A billing stop must survive the pipe as a billing stop.

    The bounded transport runs HTTP in a separate process. The sibling clients
    send only ``(status, retry_after)`` back, which is precisely how a depleted
    account became an unretryable-but-retried "rate limit". This test drives the
    real worker function against a fake socket and asserts the reconstructed
    error on the parent side is still the narrow type.
    """

    from model_router.clients.gemini_client import (
        _bounded_http_worker,
        _rebuild_http_error,
    )

    sent: list[tuple[str, object]] = []

    class _Sender:
        def send(self, payload):
            sent.append(payload)

        def close(self):
            return None

    error = _http_error(429, DEPLETED_BODY)
    original = urllib.request.urlopen
    urllib.request.urlopen = lambda _r, timeout=None: (_ for _ in ()).throw(error)
    try:
        _bounded_http_worker(
            _Sender(),
            {
                "url": "https://x",
                "headers": {},
                "body": b"{}",
                "timeout": 5,
            },
            time.monotonic() + 30,
            5.0,
        )
    finally:
        urllib.request.urlopen = original

    assert len(sent) == 1
    category, payload = sent[0]
    assert category == "http"
    # The body-derived detail is in the pipe payload, not just the status.
    assert isinstance(payload, dict)
    assert payload["status_code"] == 429
    assert "depleted" in str(payload["detail"])

    rebuilt = _rebuild_http_error(payload)
    assert isinstance(rebuilt, GeminiInsufficientCreditError)
    assert rebuilt.provider_rate_limited is False


def test_worker_forwards_a_blocked_service_across_the_process_boundary():
    from model_router.clients.gemini_client import (
        _bounded_http_worker,
        _rebuild_http_error,
    )

    sent: list[tuple[str, object]] = []

    class _Sender:
        def send(self, payload):
            sent.append(payload)

        def close(self):
            return None

    error = _http_error(403, BLOCKED_BODY)
    original = urllib.request.urlopen
    urllib.request.urlopen = lambda _r, timeout=None: (_ for _ in ()).throw(error)
    try:
        _bounded_http_worker(
            _Sender(),
            {"url": "https://x", "headers": {}, "body": b"{}", "timeout": 5},
            time.monotonic() + 30,
            5.0,
        )
    finally:
        urllib.request.urlopen = original

    category, payload = sent[0]
    assert category == "http"
    assert isinstance(payload, dict)
    assert payload["reason"] == "API_KEY_SERVICE_BLOCKED"
    assert isinstance(_rebuild_http_error(payload), GeminiServiceBlockedError)


# ---- SERVICE_DISABLED: a fresh project with the API never switched on ----

DISABLED_BODY = {
    "error": {
        "code": 403,
        "message": (
            "Gemini API has not been used in project 933736835077 before or it is "
            "disabled. Enable it by visiting https://console.developers.google.com/"
            "apis/api/generativelanguage.googleapis.com/overview?project=933736835077 "
            "then retry."
        ),
        "status": "PERMISSION_DENIED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "SERVICE_DISABLED",
                "metadata": {
                    "activationUrl": (
                        "https://console.developers.google.com/apis/api/"
                        "generativelanguage.googleapis.com/overview?project=933736835077"
                    ),
                    "consumer": "projects/933736835077",
                },
            }
        ],
    }
}


def test_disabled_service_is_distinct_from_a_blocked_key(monkeypatch):
    """SERVICE_DISABLED and API_KEY_SERVICE_BLOCKED have different remedies.

    Nothing restricts the key here -- the API was simply never enabled on the
    project. Collapsing the two would send someone to audit key restrictions
    when the fix is one click on an activation URL.
    """

    model = _live_model(monkeypatch, _http_error(403, DISABLED_BODY))
    with pytest.raises(GeminiServiceDisabledError) as excinfo:
        model.complete("hi")
    assert not isinstance(excinfo.value, GeminiServiceBlockedError)
    assert excinfo.value.reason == "SERVICE_DISABLED"
    assert excinfo.value.provider_rate_limited is False
    # The machine-readable remedy is preserved verbatim, not paraphrased.
    assert excinfo.value.activation_url == (
        "https://console.developers.google.com/apis/api/"
        "generativelanguage.googleapis.com/overview?project=933736835077"
    )


def test_disabled_service_is_not_retried(monkeypatch):
    calls = {"n": 0}
    error = _http_error(403, DISABLED_BODY)

    def urlopen(_request, timeout=None):  # noqa: ARG001
        calls["n"] += 1
        raise error

    monkeypatch.setattr(
        "model_router.clients.gemini_client.urllib.request.urlopen", urlopen
    )
    model = GeminiModel(api_key="k", sleep_fn=lambda _s: None, max_retries=3)
    with pytest.raises(GeminiServiceDisabledError):
        model.complete("hi")
    assert calls["n"] == 1


def test_activation_url_survives_the_process_boundary():
    from model_router.clients.gemini_client import (
        _bounded_http_worker,
        _rebuild_http_error,
    )

    sent: list[tuple[str, object]] = []

    class _Sender:
        def send(self, payload):
            sent.append(payload)

        def close(self):
            return None

    error = _http_error(403, DISABLED_BODY)
    original = urllib.request.urlopen
    urllib.request.urlopen = lambda _r, timeout=None: (_ for _ in ()).throw(error)
    try:
        _bounded_http_worker(
            _Sender(),
            {"url": "https://x", "headers": {}, "body": b"{}", "timeout": 5},
            time.monotonic() + 30,
            5.0,
        )
    finally:
        urllib.request.urlopen = original

    _category, payload = sent[0]
    rebuilt = _rebuild_http_error(payload)
    assert isinstance(rebuilt, GeminiServiceDisabledError)
    assert rebuilt.activation_url and "project=933736835077" in rebuilt.activation_url


def test_default_surface_is_vertex(monkeypatch):
    """Vertex is the default because it is the surface that works.

    Measured 2026-07-29: one key returned 200 on Vertex Express Mode and 403 on
    AI Studio. Express Mode needs no gcloud, ADC, or project path.
    """

    monkeypatch.delenv("LATTICE_GEMINI_SURFACE", raising=False)
    assert GeminiModel(api_key="k").surface == "vertex"


def test_surface_is_configurable(monkeypatch):
    monkeypatch.setenv("LATTICE_GEMINI_SURFACE", "aistudio")
    assert GeminiModel(api_key="k").surface == "aistudio"


def test_unknown_surface_is_rejected(monkeypatch):
    monkeypatch.setenv("LATTICE_GEMINI_SURFACE", "vertexai")
    with pytest.raises(ValueError, match="LATTICE_GEMINI_SURFACE"):
        GeminiModel(api_key="k")


def test_structured_output_sets_mime_type_and_converted_schema():
    seen: dict[str, object] = {}

    def transport(request):
        seen.update(request)
        return _ok_response('{"a":"x"}')

    schema = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/A"}},
        "required": ["a"],
        "$defs": {"A": {"type": "string", "maxLength": 4, "title": "A"}},
    }
    _model(transport).complete_structured("hi", schema)
    config = json.loads(cast(bytes, seen["body"]))["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    converted = config["responseSchema"]
    # $ref inlined; `title` dropped; `maxLength` KEPT, because telling the
    # model the bound is what stops it returning output the host rejects.
    assert converted["properties"]["a"] == {"type": "string", "maxLength": 4}
    assert "$defs" not in json.dumps(converted)


def test_structured_output_advertises_its_capability():
    assert _model(lambda _r: _ok_response()).structured_output_version == 1


def test_multimodal_requests_json_so_a_fence_is_impossible():
    """A vision inspection's reply is parsed as JSON, so ask for JSON.

    Measured 2026-07-30: without this a desk part failed with "vision inspection
    returned invalid JSON: model output starts with a Markdown fence" -- the same
    fence failure LOOP_STATE recorded against another provider. The fix belongs in
    the request, not the parser: widening a parser to swallow arbitrary preamble
    accepts output that is not the contract.
    """

    seen: dict[str, object] = {}

    def bounded(request, **_kwargs):
        seen.update(request)
        return _ok_response('{"features": []}')

    model = GeminiModel(api_key="k", bounded_transport=bounded, sleep_fn=lambda _s: None)
    model.complete_multimodal_bounded(
        "inspect",
        [("v.png", "image/png", _png())],
        cancel=None,
        deadline=time.monotonic() + 30,
    )
    config = json.loads(cast(bytes, seen["body"]))["generationConfig"]
    assert config["responseMimeType"] == "application/json"


def test_unbounded_multimodal_also_requests_json():
    seen: dict[str, object] = {}

    def transport(request):
        seen.update(request)
        return _ok_response('{"features": []}')

    _model(transport).complete_multimodal("inspect", [("v.png", "image/png", _png())])
    config = json.loads(cast(bytes, seen["body"]))["generationConfig"]
    assert config["responseMimeType"] == "application/json"
