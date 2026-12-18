"""Guarded Google Gemini generateContent client.

Contract parity with ``cerebras_client`` and ``zai_client``: ``complete``,
``complete_bounded``, ``complete_multimodal_bounded``, the same typed error
hierarchy, the same bounded subprocess transport, and the same versioned
capability markers the router probes.

Two deliberate departures from the sibling clients, both from defects this
repository has already paid for:

1. **The error body crosses the process boundary.** ``cerebras_client`` and the
   pre-fix ``zai_client`` capture only the HTTP status out of the worker process, which
   is exactly how an unfunded Z.AI account was misreported as a rate limit for
   hours (LOOP_STATE 162). Gemini overloads 429 the same way -- quota exhaustion
   and depleted prepaid credits share a status code and differ only in the body
   -- so the error body is parsed at the socket and carried back as a
   distinct pipe category. A billing stop is NOT retryable and must never be
   reported as a rate limit.

2. **Blocked-service and depleted-credit failures are separate types.** Both are
   403/429 with a valid key. Neither is fixed by retrying, and they have
   different remedies (enable the API on the project vs. add credits), so they
   raise distinct errors that carry the remedy in the message.
"""

from __future__ import annotations

import email.utils
import json
import logging
import math
import multiprocessing
import os
import random
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ..guard import assert_clean
from ..router import record_provider_attempt
from ..gemini_schema import to_response_schema
from ..sampling_gemini import gemini_generation_config

# Two API surfaces accept the same request body, the same response schema, and
# the same `x-goog-api-key` header. They differ only in host, path shape, and
# which enablement/billing gate they sit behind:
#
#   aistudio -- generativelanguage.googleapis.com. Needs the Generative Language
#               API enabled on the key's project, and on a prepaid project it
#               refuses at zero balance.
#   vertex   -- aiplatform.googleapis.com, Express Mode. Publisher-global path,
#               no project segment, API-key auth, no gcloud or ADC required.
#
# Vertex is the default because it is the surface that works: measured on
# 2026-07-29, one key returned 200 on Vertex and 403 SERVICE_DISABLED /
# API_KEY_SERVICE_BLOCKED on AI Studio. Override with LATTICE_GEMINI_SURFACE.
GEMINI_AISTUDIO_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_VERTEX_BASE_URL = "https://aiplatform.googleapis.com/v1"
GEMINI_SURFACES = ("vertex", "aistudio")

# Retained under its original name: importers depend on it.
GEMINI_BASE_URL = GEMINI_AISTUDIO_BASE_URL


def resolved_gemini_surface() -> str:
    """Return the configured Gemini API surface."""

    configured = os.environ.get("LATTICE_GEMINI_SURFACE", "").strip().lower()
    if not configured:
        return "vertex"
    if configured not in GEMINI_SURFACES:
        raise ValueError(
            "LATTICE_GEMINI_SURFACE must be one of "
            f"{', '.join(GEMINI_SURFACES)}; got {configured!r}"
        )
    return configured
_MAX_HTTP_RESPONSE_BYTES = 8_000_000
_DEFAULT_BACKOFF_S = (0.25, 0.5, 1.0)
_MAX_RETRY_AFTER_S = 30.0
_USER_AGENT = "lattice-model-router/0.1"

# Mirrors the Z.AI multimodal bounds. Gemini accepts more, but the governed
# verification path is what consumes images and it is already written to these.
_MAX_MULTIMODAL_IMAGES = 7
_MAX_MULTIMODAL_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_MULTIMODAL_TOTAL_BYTES = 48 * 1024 * 1024

logger = logging.getLogger(__name__)

Transport = Callable[[dict[str, Any]], dict[str, Any]]
BoundedTransport = Callable[..., dict[str, Any]]
Sleep = Callable[[float], None]
Monotonic = Callable[[], float]
Jitter = Callable[[float], float]


def _default_jitter(limit: float) -> float:
    return random.uniform(0.0, limit)


def _is_cancelled(cancel: Any) -> bool:
    if cancel is None:
        return False
    for name in ("is_cancelled", "is_set"):
        probe = getattr(cancel, name, None)
        if callable(probe):
            try:
                return probe() is True
            except Exception:
                return True
    if callable(cancel):
        try:
            return cancel() is True
        except Exception:
            return True
    return False


def _validate_deadline(deadline: float) -> float:
    if (
        isinstance(deadline, bool)
        or not isinstance(deadline, (int, float))
        or not math.isfinite(deadline)
    ):
        raise ValueError("deadline must be a finite absolute monotonic timestamp")
    return float(deadline)


class MissingGeminiKeyError(RuntimeError):
    """Raised when ``GEMINI_API_KEY`` is unavailable."""


class GeminiHTTPError(RuntimeError):
    """Provider HTTP failure with bounded retry metadata."""

    def __init__(
        self,
        status_code: int,
        retry_after_s: float | None = None,
        *,
        reason: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        # ``reason`` is Google's machine-readable ErrorInfo.reason, e.g.
        # API_KEY_SERVICE_BLOCKED. It is the only field that reliably
        # distinguishes the 403 and 429 subclasses below.
        self.reason = reason
        self.detail = detail
        message = f"Gemini request failed with HTTP {status_code}"
        if reason:
            message = f"{message} ({reason})"
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


class GeminiRateLimitError(GeminiHTTPError):
    """A genuine quota or rate limit. Retrying can help."""

    provider_rate_limited = True


class GeminiInsufficientCreditError(GeminiHTTPError):
    """Billing stop: the project has no credits. Retrying cannot help.

    Gemini returns this as 429 RESOURCE_EXHAUSTED, the same status as a real
    rate limit, and the two are only separable from the response body. Never
    map this to a rate limit: the remedy is adding credits, and a caller that
    thinks it is throttled will burn its whole repair budget waiting.
    """

    provider_rate_limited = False


class GeminiServiceBlockedError(GeminiHTTPError):
    """The key authenticates but the project may not call this API.

    403 PERMISSION_DENIED with reason API_KEY_SERVICE_BLOCKED. Not retryable.
    The remedy is enabling the Generative Language API on the consumer project
    (and billing), which no amount of retrying accomplishes.
    """

    provider_rate_limited = False


class GeminiServiceDisabledError(GeminiHTTPError):
    """The Gemini API is not enabled on the key's project.

    403 PERMISSION_DENIED with reason SERVICE_DISABLED. Distinct from
    ``GeminiServiceBlockedError``: nothing is restricting the key, the service
    has simply never been switched on for that project. Google supplies a
    machine-readable ``activationUrl``, which is carried through rather than
    paraphrased -- a one-click remedy is worth more than a description of it.

    Not retryable in-process. Note that Google's own message says to wait a few
    minutes after enabling for propagation, so a caller that has just enabled it
    should retry at the run level, not inside the request's retry budget.
    """

    provider_rate_limited = False

    def __init__(
        self,
        status_code: int,
        retry_after_s: float | None = None,
        *,
        reason: str | None = None,
        detail: str | None = None,
        activation_url: str | None = None,
    ) -> None:
        self.activation_url = activation_url
        super().__init__(status_code, retry_after_s, reason=reason, detail=detail)


class GeminiNetworkError(RuntimeError):
    """Retryable network or bounded-response failure."""


class GeminiResponseContentError(RuntimeError):
    """The provider returned a well-formed envelope with unusable content."""


class GeminiTruncatedResponseError(GeminiResponseContentError):
    """Generation stopped on its output budget, so the text is incomplete.

    A distinct type because it is the one content failure whose remedy is a
    number -- raise ``max_tokens`` or lower ``thinking_level`` -- and because it
    is never retryable as issued: the identical request truncates at the
    identical place. Callers must not parse the partial text; see ``_result``
    for what a truncated candidate costs downstream.
    """


class GeminiBoundedTransportError(RuntimeError):
    """A bounded transport could not prove quiescence. Never retryable."""


def _default_timeout_s() -> float:
    raw = os.environ.get("GEMINI_TIMEOUT_S")
    if raw is None:
        return 300.0
    try:
        value = float(raw)
    except ValueError:
        return 300.0
    return value if value > 0 else 300.0


def _error_fields(payload: object) -> tuple[str | None, str | None, str | None]:
    """Extract ``(reason, message, activation_url)`` from a Google error envelope.

    Returns ``None`` for each field that is not present rather than guessing --
    a fabricated diagnosis is worse than no diagnosis.
    """

    if not isinstance(payload, Mapping):
        return None, None, None
    error = payload.get("error")
    if not isinstance(error, Mapping):
        return None, None, None
    message = error.get("message")
    text = message.strip() if isinstance(message, str) and message.strip() else None
    reason: str | None = None
    activation_url: str | None = None
    details = error.get("details")
    if isinstance(details, Sequence) and not isinstance(details, (str, bytes)):
        for entry in details:
            if not isinstance(entry, Mapping):
                continue
            candidate = entry.get("reason")
            if reason is None and isinstance(candidate, str) and candidate.strip():
                reason = candidate.strip()
            metadata = entry.get("metadata")
            if activation_url is None and isinstance(metadata, Mapping):
                url = metadata.get("activationUrl")
                if isinstance(url, str) and url.strip():
                    activation_url = url.strip()
    if reason is None:
        status = error.get("status")
        if isinstance(status, str) and status.strip():
            reason = status.strip()
    return reason, text, activation_url


def _classify_http_error(
    status_code: int,
    retry_after_s: float | None,
    body: object,
) -> GeminiHTTPError:
    """Turn one status + body into the narrowest correct typed error.

    This is the whole point of retaining the body. ``429`` alone cannot
    distinguish "slow down" from "you have no money", and ``403`` alone cannot
    distinguish "bad key" from "API not enabled on this project".
    """

    reason, detail, activation_url = _error_fields(body)
    haystack = f"{reason or ''} {detail or ''}".casefold()
    if status_code == 429:
        # Google's depleted-credit body has no distinct ErrorInfo.reason -- it
        # arrives as plain RESOURCE_EXHAUSTED -- so the message text is the only
        # available signal. Match on the billing vocabulary, not on the status.
        if any(
            token in haystack
            for token in ("prepayment credit", "credits are depleted", "billing", "recharge")
        ):
            return GeminiInsufficientCreditError(
                status_code,
                None,
                reason=reason,
                detail=(
                    f"{detail} [lattice: this is a billing stop, not a rate limit; "
                    "retrying cannot help. Add credits at ai.studio/projects.]"
                    if detail
                    else "Gemini project has no credits; retrying cannot help."
                ),
            )
        return GeminiRateLimitError(status_code, retry_after_s, reason=reason, detail=detail)
    if status_code == 403:
        if reason == "SERVICE_DISABLED" or "has not been used in project" in haystack:
            return GeminiServiceDisabledError(
                status_code,
                None,
                reason=reason,
                detail=(
                    f"{detail} [lattice: the Gemini API is not enabled on this key's "
                    "project. Enable it, then wait a few minutes for propagation. "
                    "Not retryable in-process.]"
                    if detail
                    else "The Gemini API is not enabled on this key's project."
                ),
                activation_url=activation_url,
            )
        if reason == "API_KEY_SERVICE_BLOCKED" or "are blocked" in haystack:
            return GeminiServiceBlockedError(
                status_code,
                None,
                reason=reason,
                detail=(
                    f"{detail} [lattice: the key authenticates but its project may not "
                    "call generativelanguage.googleapis.com; enable the Generative "
                    "Language API and billing on the consumer project. Not retryable.]"
                    if detail
                    else "Gemini project is not permitted to call this API."
                ),
            )
    return GeminiHTTPError(status_code, retry_after_s, reason=reason, detail=detail)


def _bounded_http_worker(
    sender: Any,
    request: dict[str, Any],
    deadline: float,
    configured_timeout_s: float,
) -> None:
    """Own one HTTP socket in a process the caller can terminate safely.

    Unlike the sibling clients this forwards the parsed error body, so the
    parent can tell a billing stop from a rate limit. Losing the body here is
    what made LOOP_STATE 162 a multi-hour misdiagnosis.
    """

    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            sender.send(("deadline", None))
            return
        bounded_request = dict(request)
        bounded_request["timeout"] = min(configured_timeout_s, remaining)
        sender.send(("ok", GeminiModel._http_transport(bounded_request)))
    except GeminiHTTPError as exc:
        sender.send(
            (
                "http",
                {
                    "status_code": exc.status_code,
                    "retry_after_s": exc.retry_after_s,
                    "reason": exc.reason,
                    "detail": exc.detail,
                    # Carried explicitly: a one-click remedy is the most useful
                    # field in the whole envelope and must not be lost here.
                    "activation_url": getattr(exc, "activation_url", None),
                },
            )
        )
    except GeminiNetworkError:
        sender.send(("network", None))
    except Exception:
        sender.send(("network", None))
    finally:
        sender.close()


def _rebuild_http_error(payload: object) -> GeminiHTTPError:
    """Reconstruct the typed error the worker process raised."""

    if not isinstance(payload, Mapping):
        raise GeminiNetworkError("Gemini bounded HTTP transport failed")
    status = payload.get("status_code")
    if isinstance(status, bool) or not isinstance(status, int):
        raise GeminiNetworkError("Gemini bounded HTTP transport failed")
    retry_after = payload.get("retry_after_s")
    retry_after_s = (
        float(retry_after)
        if isinstance(retry_after, (int, float)) and not isinstance(retry_after, bool)
        else None
    )
    reason = payload.get("reason")
    detail = payload.get("detail")
    activation_url = payload.get("activation_url")
    detail_entry: dict[str, object] = {}
    if isinstance(reason, str) and reason:
        detail_entry["reason"] = reason
    if isinstance(activation_url, str) and activation_url:
        detail_entry["metadata"] = {"activationUrl": activation_url}
    synthetic = {
        "error": {
            "message": detail if isinstance(detail, str) else "",
            "status": reason if isinstance(reason, str) else "",
            "details": [detail_entry] if detail_entry else [],
        }
    }
    return _classify_http_error(status, retry_after_s, synthetic)


class GeminiModel:
    """Text and image client for the Gemini generateContent API."""

    provider_id = "gemini"
    provider_attempt_receipts_version = 1

    def __init__(
        self,
        model_id: str = "gemini-3.6-flash",
        *,
        api_key: str | None = None,
        thinking_level: str | None = None,
        surface: str | None = None,
        transport: Transport | None = None,
        bounded_transport: BoundedTransport | None = None,
        timeout_s: float | None = None,
        max_retries: int = 3,
        backoff_s: tuple[float, ...] = _DEFAULT_BACKOFF_S,
        jitter_fn: Jitter = _default_jitter,
        sleep_fn: Sleep = time.sleep,
        monotonic: Monotonic = time.monotonic,
        http_worker: Callable[..., None] = _bounded_http_worker,
    ) -> None:
        resolved_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not resolved_key:
            raise MissingGeminiKeyError("GEMINI_API_KEY is required")
        resolved_timeout = _default_timeout_s() if timeout_s is None else timeout_s
        if resolved_timeout <= 0:
            raise ValueError("timeout_s must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        # Injected callables are held as ``object`` so these guards survive
        # static narrowing. Callers reach this constructor from config and test
        # fixtures where the declared type is a claim, not a guarantee.
        injected: tuple[tuple[str, object], ...] = (
            ("jitter_fn", jitter_fn),
            ("sleep_fn", sleep_fn),
            ("monotonic", monotonic),
            ("http_worker", http_worker),
            ("bounded_transport", bounded_transport),
        )
        for name, fn in injected:
            if fn is None and name == "bounded_transport":
                continue
            if not callable(fn):
                raise TypeError(f"{name} must be callable")
        raw_model_id: object = model_id
        if not isinstance(raw_model_id, str) or not raw_model_id.strip():
            raise ValueError("model_id must be non-empty text")
        # Validate eagerly so a bad level fails before a call is billed.
        gemini_generation_config(max_output_tokens=1, thinking_level=thinking_level)
        self.model_id = raw_model_id.strip()
        self._surface = (
            resolved_gemini_surface() if surface is None else surface.strip().lower()
        )
        if self._surface not in GEMINI_SURFACES:
            raise ValueError(
                f"surface must be one of {', '.join(GEMINI_SURFACES)}; "
                f"got {surface!r}"
            )
        self._thinking_level = thinking_level
        self._api_key = resolved_key
        self._transport = transport or self._http_transport
        if bounded_transport is not None:
            self._bounded_transport: BoundedTransport | None = bounded_transport
        elif transport is None:
            self._bounded_transport = self._http_transport_bounded
        else:
            # Legacy callbacks have no abort contract. Preserve them for
            # complete(), but never claim they satisfy bounded completion.
            self._bounded_transport = None
        self._timeout_s = float(resolved_timeout)
        self._max_retries = max_retries
        self._backoff_s = backoff_s
        self._jitter_fn = jitter_fn
        self._sleep_fn = sleep_fn
        self._monotonic = monotonic
        self._http_worker = http_worker

    @property
    def thinking_level(self) -> str | None:
        return self._thinking_level

    @property
    def bounded_completion_version(self) -> int | None:
        """Versioned capability marker consumed by bounded router calls."""

        return 1 if self._bounded_transport is not None else None

    @property
    def bounded_multimodal_completion_version(self) -> int | None:
        """Versioned image capability marker consumed by verification calls."""

        return 1 if self._bounded_transport is not None else None

    # ---- request construction -------------------------------------------

    @property
    def surface(self) -> str:
        return self._surface

    def _endpoint(self) -> str:
        if self._surface == "vertex":
            # Express Mode: publisher-global, no project or location segment.
            return (
                f"{GEMINI_VERTEX_BASE_URL}/publishers/google/models/"
                f"{self.model_id}:generateContent"
            )
        return f"{GEMINI_AISTUDIO_BASE_URL}/models/{self.model_id}:generateContent"

    def _headers(self) -> dict[str, str]:
        return {
            "accept": "application/json",
            # Auth keys (AQ. prefix) and standard keys (AIza) both authenticate
            # through this header. Do not use Authorization: Bearer -- the
            # native endpoint rejects it as an OAuth token.
            "x-goog-api-key": self._api_key,
            "content-type": "application/json",
            "user-agent": _USER_AGENT,
        }

    def _text_request(
        self,
        prompt: str,
        max_tokens: int,
        *,
        response_schema: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        config = gemini_generation_config(
            max_output_tokens=max_tokens,
            thinking_level=self._thinking_level,
            response_mime_type="application/json" if response_schema else None,
        )
        if response_schema is not None:
            config["responseSchema"] = to_response_schema(response_schema)
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": config,
            },
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return {
            "url": self._endpoint(),
            "headers": self._headers(),
            "body": body,
            "timeout": self._timeout_s,
        }

    def _multimodal_request(
        self,
        prompt: str,
        images: list[tuple[str, str, bytes]],
        max_tokens: int,
        *,
        as_json: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(images, list) or not images:
            raise ValueError("images must be a non-empty list")
        if len(images) > _MAX_MULTIMODAL_IMAGES:
            raise ValueError(f"at most {_MAX_MULTIMODAL_IMAGES} images are allowed")
        parts: list[dict[str, Any]] = [{"text": prompt}]
        total = 0
        for entry in images:
            if not isinstance(entry, tuple) or len(entry) != 3:
                raise ValueError("each image must be a (name, media_type, bytes) tuple")
            name, media_type, payload = entry
            if not isinstance(name, str) or not name.strip():
                raise ValueError("image name must be non-empty text")
            if not isinstance(media_type, str) or not media_type.startswith("image/"):
                raise ValueError("image media_type must be an image/* type")
            if not isinstance(payload, bytes) or not payload:
                raise ValueError("image payload must be non-empty bytes")
            if len(payload) > _MAX_MULTIMODAL_IMAGE_BYTES:
                raise ValueError(f"image {name} exceeds the per-image byte bound")
            total += len(payload)
            if total > _MAX_MULTIMODAL_TOTAL_BYTES:
                raise ValueError("images exceed the total byte bound")
            import base64

            # NAME THE VIEW BEFORE THE IMAGE IT NAMES.
            #
            # `name` is validated above and was then thrown away, so this provider
            # sent seven unlabelled orthographic renders while the inspection prompt
            # told the model it was looking at "the seven LABELED canonical CAD
            # renders". Front and back, left and right, top and bottom of a machined
            # part are near-identical silhouettes; without the label there is no way
            # to tell which is which, and "the boss is on the top face" becomes a
            # guess. The Z.AI client has always emitted this same line, so vision
            # behaviour silently depended on which provider was configured -- and
            # `.env.local` selects gemini.
            parts.append({"text": f"Canonical view: {name}"})
            parts.append(
                {
                    "inlineData": {
                        "mimeType": media_type,
                        "data": base64.b64encode(payload).decode("ascii"),
                    }
                }
            )
        # Multimodal calls in this codebase are geometry INSPECTIONS and their
        # callers parse the reply as JSON. Asking for `application/json` makes a
        # Markdown fence structurally impossible.
        #
        # Measured 2026-07-30: without it, a desk part failed with
        # "vision inspection returned invalid JSON: model output starts with a
        # Markdown fence". That is the same fence failure LOOP_STATE recorded
        # against another provider, and the fix belongs here rather than in the
        # parser -- widening a parser to swallow arbitrary preamble would accept
        # output that is not the contract.
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": gemini_generation_config(
                    max_output_tokens=max_tokens,
                    thinking_level=self._thinking_level,
                    response_mime_type="application/json" if as_json else None,
                ),
            },
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return {
            "url": self._endpoint(),
            "headers": self._headers(),
            "body": body,
            "timeout": self._timeout_s,
        }

    # ---- response interpretation ----------------------------------------

    @staticmethod
    def _result(
        response: object, requested_max_tokens: int | None = None
    ) -> tuple[str, int, int, int | None]:
        """Extract text, token usage, and provider cache telemetry.

        *requested_max_tokens* is carried in only so a truncation can name the budget it
        exhausted. Measured 2026-08-06: a 311-piece placement reported
        ``output_tokens=25551`` against a budget whose own floor is 32,768, and the
        message gave a reader no way to tell a budget that never arrived from thinking
        that spent it. Optional because two callers reach this without one.
        """

        if not isinstance(response, Mapping):
            raise GeminiNetworkError("Gemini response was not an object")
        usage = response.get("usageMetadata")
        if not isinstance(usage, Mapping):
            raise GeminiNetworkError("Gemini response had no usage metadata")
        input_tokens = usage.get("promptTokenCount")
        cached_content_tokens = usage.get("cachedContentTokenCount")
        if cached_content_tokens is not None and (
            isinstance(cached_content_tokens, bool)
            or not isinstance(cached_content_tokens, int)
            or cached_content_tokens < 0
        ):
            raise GeminiNetworkError("Gemini response had invalid cache usage metadata")
        # Thinking tokens are billed as output but reported separately, so a
        # cost figure built only on candidatesTokenCount under-reports a
        # high-thinking call. Sum every non-prompt output component.
        output_tokens = 0
        components: dict[str, int] = {}
        for key in ("candidatesTokenCount", "thoughtsTokenCount", "toolUsePromptTokenCount"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                output_tokens += value
                components[key] = value
        if (
            isinstance(input_tokens, bool)
            or not isinstance(input_tokens, int)
            or input_tokens < 0
        ):
            raise GeminiNetworkError("Gemini response had invalid usage metadata")
        candidates = response.get("candidates")
        if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
            # A prompt rejected by a safety filter returns promptFeedback and no
            # candidates at all. That is a content refusal, not a broken
            # transport, and retrying the identical prompt cannot fix it.
            feedback = response.get("promptFeedback")
            if isinstance(feedback, Mapping):
                raise GeminiResponseContentError(
                    "Gemini refused the prompt before generating: "
                    f"{json.dumps(feedback, sort_keys=True)[:400]}"
                )
            raise GeminiNetworkError("Gemini response had no candidates")
        if not candidates:
            raise GeminiNetworkError("Gemini response had no candidates")
        candidate = candidates[0]
        if not isinstance(candidate, Mapping):
            raise GeminiNetworkError("Gemini candidate was not an object")
        finish_reason = candidate.get("finishReason")
        content = candidate.get("content")
        text = ""
        if isinstance(content, Mapping):
            parts = content.get("parts")
            if isinstance(parts, Sequence) and not isinstance(parts, (str, bytes)):
                fragments = [
                    part["text"]
                    for part in parts
                    if isinstance(part, Mapping)
                    and isinstance(part.get("text"), str)
                    # A thinking part carries thought=True and is not the answer.
                    and part.get("thought") is not True
                ]
                text = "".join(fragments)
        # Truncation is decided from finishReason BEFORE the text is handed back,
        # not only when the text came out empty. A run that spends part of its
        # budget on an answer and then hits the cap returns a perfectly
        # well-formed envelope carrying a half-written string, and returning that
        # string makes the caller diagnose the wrong thing: the vision inspector
        # reported "invalid JSON: JSON syntax at line 9 column 21" and failed the
        # part for bad model formatting when the real cause was a 2,048-token
        # budget shared with medium-level thinking. The worse case is quieter --
        # a truncated report whose braces happen to close parses as a COMPLETE
        # verification report, so evidence the model never finished producing is
        # read as evidence it produced. Refuse the candidate instead.
        if finish_reason == "MAX_TOKENS":
            produced = (
                "before emitting any content, most likely while thinking"
                if not text
                else f"after {len(text)} characters of partial output"
            )
            # THE SPEND HAS TO BE SHOWN SPLIT, and an unreported component has to read
            # as unreported. `output_tokens` above is a SUM, so a provider that omits
            # thoughtsTokenCount from a truncated response reports only the answer --
            # which is what makes a spend of 25,551 against a 56,966 budget look like a
            # budget that never arrived, when it may be a budget that thinking ate.
            thinking = components.get("thoughtsTokenCount")
            spend = (
                f"output_tokens={output_tokens}"
                f", answer={components.get('candidatesTokenCount', 0)}"
                f", thinking={'unreported' if thinking is None else thinking}"
            )
            if requested_max_tokens is not None:
                spend = f"{spend}; requested max_tokens={requested_max_tokens}"
            raise GeminiTruncatedResponseError(
                "Gemini output was truncated: the completion stopped on its token "
                f"limit {produced} ({spend}). The partial "
                "text is not a completion and must not be parsed. Raise max_tokens "
                "or lower thinking_level."
            )
        if text and isinstance(finish_reason, str) and finish_reason not in ("STOP", ""):
            # Same hazard through a different door: SAFETY or RECITATION can also
            # stop generation mid-answer, and the partial text left behind is no
            # more complete than a MAX_TOKENS one.
            raise GeminiResponseContentError(
                "Gemini stopped before finishing the completion; "
                f"finishReason={finish_reason}; the partial text is not a completion"
            )
        if not text:
            if isinstance(finish_reason, str) and finish_reason not in ("STOP", ""):
                raise GeminiResponseContentError(
                    f"Gemini returned no content; finishReason={finish_reason}"
                )
            raise GeminiNetworkError("Gemini response had an invalid schema")
        logger.info(
            "Gemini completion usage model=%s thinking=%s input_tokens=%d output_tokens=%d",
            response.get("modelVersion", "?"),
            "-",
            input_tokens,
            output_tokens,
        )
        return text, input_tokens, output_tokens, cached_content_tokens

    # ---- public surface --------------------------------------------------

    def complete(self, prompt: str, max_tokens: int = 8_192) -> tuple[str, int, int, int | None]:
        """Return response text and provider-reported token usage."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        response = self._send_with_retries(self._text_request(prompt, max_tokens))
        return self._result(response, max_tokens)

    @property
    def structured_output_version(self) -> int:
        """Versioned marker for schema-constrained generation.

        Probed by ``complete_json`` so it can constrain the response instead of
        scraping JSON out of prose. Scraping is why a large object -- a
        multi-part decomposition graph, say -- failed with "no valid JSON object
        found" and "expected object, got list": the model was free to answer in
        any shape it liked.
        """

        return 1

    def complete_structured(
        self,
        prompt: str,
        schema: Mapping[str, Any],
        max_tokens: int = 65_536,
    ) -> tuple[str, int, int, int | None]:
        """Complete with generation constrained to *schema*.

        The default token budget is far above the text default on purpose. A
        constrained object is often large, and thinking tokens are charged
        against the same budget, so a budget sized for the answer alone
        truncates before the response begins.

        RAISED FROM 32,768, WHICH WAS SIZED AGAINST 1,145 MEASURED THINKING
        TOKENS AND IS NOW STALE BY MORE THAN AN ORDER OF MAGNITUDE. Measured
        2026-08-07, live, killing two parts of a Geneva run outright:

            the completion stopped on its token limit after 2885 characters of
            partial output (output_tokens=32764, answer=1310, thinking=31454;
            requested max_tokens=32768)

        Thinking took 31,454 and the answer got 1,310 -- 32,764 against 32,768,
        four tokens of headroom -- so a prompt only slightly heavier than the
        ones that survived died. This is the same defect repaired three times at
        three sizes now (2,048, 8,192, 32,768), each time by measuring one call
        and sizing the constant just above it. Thinking scales with the question,
        not with the answer, so the constant is set at the provider ceiling
        instead: there is nothing above it to creep to.

        Raising a ceiling costs nothing when it is not used. Output tokens are
        billed on what the model emits, not on what it was allowed, so a call
        needing 4k still spends 4k. What the ceiling buys is that a call needing
        33k is not thrown away after paying for all 33k of it.
        """

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        if not isinstance(schema, Mapping):
            raise TypeError("schema must be a mapping")
        response = self._send_with_retries(
            self._text_request(prompt, max_tokens, response_schema=schema)
        )
        return self._result(response, max_tokens)

    def complete_bounded(
        self,
        prompt: str,
        max_tokens: int = 8_192,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int, int | None]:
        """Complete within one absolute deadline and cancellation domain."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        deadline = _validate_deadline(deadline)
        if self._bounded_transport is None:
            raise GeminiNetworkError(
                "configured Gemini transport does not support bounded completion"
            )
        self._check_stop(cancel, deadline)
        response = self._send_bounded(
            self._text_request(prompt, max_tokens),
            cancel=cancel,
            deadline=deadline,
        )
        self._check_stop(cancel, deadline)
        return self._result(response, max_tokens)

    def complete_multimodal_bounded(
        self,
        prompt: str,
        images: list[tuple[str, str, bytes]],
        max_tokens: int = 4_096,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int, int | None]:
        """Complete one image-bearing request inside the stop domain."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        deadline = _validate_deadline(deadline)
        if self._bounded_transport is None:
            raise GeminiNetworkError(
                "configured Gemini transport does not support bounded completion"
            )
        self._check_stop(cancel, deadline)
        response = self._send_bounded(
            self._multimodal_request(prompt, images, max_tokens),
            cancel=cancel,
            deadline=deadline,
        )
        self._check_stop(cancel, deadline)
        return self._result(response, max_tokens)

    def complete_multimodal(
        self,
        prompt: str,
        images: list[tuple[str, str, bytes]],
        max_tokens: int = 4_096,
    ) -> tuple[str, int, int, int | None]:
        """Unbounded image completion, for parity with ``ZAIModel``."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        response = self._send_with_retries(
            self._multimodal_request(prompt, images, max_tokens)
        )
        return self._result(response, max_tokens)

    # ---- retry / transport ----------------------------------------------

    def _send_with_retries(self, request: dict[str, Any]) -> dict[str, Any]:
        attempt = 0
        while True:
            try:
                return record_provider_attempt(
                    provider_id=self.provider_id,
                    model_id=self.model_id,
                    request=request,
                    invoke=lambda: self._transport(request),
                )
            except (GeminiInsufficientCreditError, GeminiServiceBlockedError):
                # Raised FIRST and never retried. Both subclass GeminiHTTPError,
                # so an ordinary 429/403 clause below would otherwise swallow
                # them and retry a failure that retrying cannot fix.
                raise
            except GeminiHTTPError as exc:
                if not self._is_retryable(exc.status_code) or attempt >= self._max_retries:
                    if exc.status_code == 429 and attempt >= self._max_retries:
                        raise GeminiRateLimitError(
                            exc.status_code,
                            exc.retry_after_s,
                            reason=exc.reason,
                            detail=exc.detail,
                        ) from exc
                    raise
                self._sleep_fn(self._backoff_delay(attempt, exc.retry_after_s))
                attempt += 1
            except GeminiNetworkError:
                if attempt >= self._max_retries:
                    raise
                self._sleep_fn(self._backoff_delay(attempt))
                attempt += 1

    def _send_bounded(
        self,
        request: dict[str, Any],
        *,
        cancel: Any,
        deadline: float,
    ) -> dict[str, Any]:
        transport = self._bounded_transport
        if transport is None:
            raise GeminiNetworkError(
                "configured Gemini transport does not support bounded completion"
            )
        attempt = 0
        while True:
            remaining = self._remaining(cancel, deadline)
            attempt_request = dict(request)
            attempt_request["timeout"] = min(self._timeout_s, remaining)
            try:
                response = record_provider_attempt(
                    provider_id=self.provider_id,
                    model_id=self.model_id,
                    request=attempt_request,
                    invoke=lambda: transport(
                        attempt_request,
                        cancel=cancel,
                        deadline=deadline,
                    ),
                    cancel=cancel,
                    deadline=deadline,
                    monotonic=self._monotonic,
                )
                self._check_stop(cancel, deadline)
                return response
            except (GeminiInsufficientCreditError, GeminiServiceBlockedError):
                self._check_stop(cancel, deadline)
                raise
            except GeminiHTTPError as exc:
                self._check_stop(cancel, deadline)
                if not self._is_retryable(exc.status_code) or attempt >= self._max_retries:
                    if exc.status_code == 429 and attempt >= self._max_retries:
                        raise GeminiRateLimitError(
                            exc.status_code,
                            exc.retry_after_s,
                            reason=exc.reason,
                            detail=exc.detail,
                        ) from exc
                    raise
                delay = self._backoff_delay(attempt, exc.retry_after_s)
            except GeminiNetworkError:
                self._check_stop(cancel, deadline)
                if attempt >= self._max_retries:
                    raise
                delay = self._backoff_delay(attempt)
            attempt += 1
            self._sleep_bounded(delay, cancel=cancel, deadline=deadline)

    def _sleep_bounded(self, delay: float, *, cancel: Any, deadline: float) -> None:
        self._check_stop(cancel, deadline)
        if delay <= 0:
            return
        remaining = deadline - self._monotonic()
        if remaining <= 0:
            raise TimeoutError("Gemini request exceeded its absolute deadline")
        self._sleep_fn(min(delay, remaining))
        self._check_stop(cancel, deadline)

    def _remaining(self, cancel: Any, deadline: float) -> float:
        self._check_stop(cancel, deadline)
        return deadline - self._monotonic()

    def _check_stop(self, cancel: Any, deadline: float) -> None:
        if _is_cancelled(cancel):
            raise TimeoutError("Gemini request was canceled")
        if self._monotonic() >= deadline:
            raise TimeoutError("Gemini request exceeded its absolute deadline")

    def _backoff_delay(self, attempt: int, retry_after_s: float | None = None) -> float:
        if not self._backoff_s:
            base = 0.0
        else:
            base = self._backoff_s[min(attempt, len(self._backoff_s) - 1)]
        if not isinstance(base, (int, float)) or not math.isfinite(float(base)) or base < 0:
            raise ValueError("backoff_s must contain finite non-negative values")
        delay = max(float(base), retry_after_s or 0.0)
        if delay <= 0:
            return 0.0
        jitter = self._jitter_fn(delay * 0.25)
        if not isinstance(jitter, (int, float)) or not math.isfinite(float(jitter)) or jitter < 0:
            raise ValueError("jitter_fn must return a finite non-negative value")
        return delay + float(jitter)

    @staticmethod
    def _retry_after_seconds(value: object) -> float | None:
        if value is None:
            return None
        try:
            seconds = float(str(value).strip())
        except (TypeError, ValueError):
            try:
                parsed = email.utils.parsedate_to_datetime(str(value))
                seconds = parsed.timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                return None
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return min(seconds, _MAX_RETRY_AFTER_S)

    @staticmethod
    def _is_retryable(status_code: int) -> bool:
        return status_code == 429 or 500 <= status_code <= 599

    def _http_transport_bounded(
        self,
        request: dict[str, Any],
        *,
        cancel: Any,
        deadline: float,
    ) -> dict[str, Any]:
        """Run blocking stdlib HTTP in a process that can be terminated."""

        self._check_stop(cancel, deadline)
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(
            target=self._http_worker,
            args=(sender, request, deadline, self._timeout_s),
            name="lattice-gemini-http",
        )
        process.daemon = True
        started = False
        try:
            process.start()
            started = True
            sender.close()
            while True:
                if _is_cancelled(cancel):
                    self._stop_http_process(process)
                    raise TimeoutError("Gemini request was canceled")
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    self._stop_http_process(process)
                    raise TimeoutError("Gemini request exceeded its absolute deadline")
                if receiver.poll(min(0.05, remaining)):
                    try:
                        category, payload = receiver.recv()
                    except EOFError as exc:
                        self._stop_http_process(process)
                        raise GeminiNetworkError(
                            "Gemini bounded HTTP transport ended without a result"
                        ) from exc
                    self._stop_http_process(process, completed=True)
                    if category == "ok" and isinstance(payload, dict):
                        return payload
                    if category == "http":
                        raise _rebuild_http_error(payload)
                    if category == "deadline":
                        raise TimeoutError("Gemini request exceeded its absolute deadline")
                    raise GeminiNetworkError("Gemini bounded HTTP transport failed")
        finally:
            receiver.close()
            try:
                sender.close()
            except (OSError, ValueError):
                pass
            try:
                if started and process.is_alive():
                    self._stop_http_process(process)
                process.close()
            except (AssertionError, OSError, ValueError):
                pass

    @staticmethod
    def _stop_http_process(process: Any, *, completed: bool = False) -> None:
        if completed:
            process.join(timeout=0.05)
        if process.is_alive():
            process.terminate()
            process.join(timeout=0.25)
        if process.is_alive():
            kill = getattr(process, "kill", None)
            if callable(kill):
                kill()
                process.join(timeout=0.25)
        if process.is_alive():
            raise GeminiBoundedTransportError(
                "Gemini bounded HTTP transport could not be stopped"
            )

    @staticmethod
    def _http_transport(request: dict[str, Any]) -> dict[str, Any]:
        provider_request = urllib.request.Request(
            request["url"],
            data=request["body"],
            headers=request["headers"],
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                provider_request, timeout=request["timeout"]
            ) as response:
                raw = response.read(_MAX_HTTP_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            retry_after = GeminiModel._retry_after_seconds(
                exc.headers.get("Retry-After") if exc.headers is not None else None
            )
            # READ THE BODY. A 429 that is really a billing stop and a 403 that
            # is really a disabled API are indistinguishable from the status
            # alone, and both are unretryable. See LOOP_STATE 162.
            body: object = None
            try:
                payload = exc.read(_MAX_HTTP_RESPONSE_BYTES + 1)
                if len(payload) <= _MAX_HTTP_RESPONSE_BYTES:
                    body = json.loads(payload)
            except Exception:
                body = None
            raise _classify_http_error(exc.code, retry_after, body) from exc
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            raise GeminiNetworkError("Gemini HTTP transport failed") from exc
        if len(raw) > _MAX_HTTP_RESPONSE_BYTES:
            raise GeminiNetworkError("Gemini response exceeded byte bound")
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise GeminiNetworkError("Gemini response was invalid JSON") from exc
        if not isinstance(value, dict):
            raise GeminiNetworkError("Gemini response was not an object")
        return value


__all__ = [
    "GEMINI_AISTUDIO_BASE_URL",
    "GEMINI_BASE_URL",
    "GEMINI_SURFACES",
    "GEMINI_VERTEX_BASE_URL",
    "GeminiBoundedTransportError",
    "GeminiHTTPError",
    "GeminiInsufficientCreditError",
    "GeminiModel",
    "GeminiNetworkError",
    "GeminiRateLimitError",
    "GeminiResponseContentError",
    "GeminiServiceBlockedError",
    "GeminiServiceDisabledError",
    "GeminiTruncatedResponseError",
    "MissingGeminiKeyError",
    "resolved_gemini_surface",
]
