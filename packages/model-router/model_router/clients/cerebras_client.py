"""Guarded Cerebras OpenAI-compatible chat-completions client."""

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
from ..sampling import CEREBRAS_SAMPLING_PARAMETERS, with_sampling

CEREBRAS_BASE_URL = "https://api.cerebras.ai/v1"
_API_URL = f"{CEREBRAS_BASE_URL}/chat/completions"
_MAX_HTTP_RESPONSE_BYTES = 2_000_000
_DEFAULT_BACKOFF_S = (0.25, 0.5, 1.0)
_MAX_RETRY_AFTER_S = 30.0
_USER_AGENT = "lattice-model-router/0.1"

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


def _bounded_http_worker(
    sender: Any,
    request: dict[str, Any],
    deadline: float,
    configured_timeout_s: float,
) -> None:
    """Own one HTTP socket in a process the caller can terminate safely."""

    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            sender.send(("deadline", None))
            return
        bounded_request = dict(request)
        bounded_request["timeout"] = min(configured_timeout_s, remaining)
        sender.send(("ok", CerebrasModel._http_transport(bounded_request)))
    except CerebrasHTTPError as exc:
        sender.send(("http", (exc.status_code, exc.retry_after_s)))
    except CerebrasNetworkError:
        sender.send(("network", None))
    except Exception:
        sender.send(("network", None))
    finally:
        sender.close()


class MissingCerebrasKeyError(RuntimeError):
    """Raised when ``CEREBRAS_API_KEY`` is unavailable."""


class CerebrasHTTPError(RuntimeError):
    """Provider HTTP failure with bounded retry metadata."""

    def __init__(self, status_code: int, retry_after_s: float | None = None) -> None:
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        super().__init__(f"Cerebras request failed with HTTP {status_code}")


class CerebrasRateLimitError(CerebrasHTTPError):
    """Provider rate-limit retries were exhausted."""

    provider_rate_limited = True


class CerebrasNetworkError(RuntimeError):
    """Retryable network or bounded-response failure."""


class CerebrasBoundedTransportError(RuntimeError):
    """A bounded transport could not prove quiescence. Never retryable."""


def _is_reasoning_truncation(response: object) -> bool:
    """Report a response that stopped on its token limit before any content.

    Reasoning models emit ``reasoning`` before ``content``.  When the budget
    runs out first the provider still returns a valid envelope, but the message
    has no ``content`` key at all.
    """

    if not isinstance(response, Mapping):
        return False
    choices = response.get("choices")
    if not isinstance(choices, Sequence) or isinstance(choices, (str, bytes)):
        return False
    if not choices:
        return False
    choice = choices[0]
    if not isinstance(choice, Mapping):
        return False
    message = choice.get("message")
    if not isinstance(message, Mapping):
        return False
    return (
        choice.get("finish_reason") == "length"
        and "content" not in message
        and "reasoning" in message
    )


def _default_timeout_s() -> float:
    raw = os.environ.get("CEREBRAS_TIMEOUT_S")
    if raw is None:
        return 300.0
    try:
        value = float(raw)
    except ValueError:
        return 300.0
    return value if value > 0 else 300.0


class CerebrasModel:
    """Thin text-only client used by the CAD code-authoring role."""

    provider_id = "cerebras"
    provider_attempt_receipts_version = 1

    def __init__(
        self,
        model_id: str = "gpt-oss-120b",
        *,
        api_key: str | None = None,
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
        resolved_key = api_key or os.environ.get("CEREBRAS_API_KEY")
        if not resolved_key:
            raise MissingCerebrasKeyError("CEREBRAS_API_KEY is required")
        resolved_timeout = _default_timeout_s() if timeout_s is None else timeout_s
        if resolved_timeout <= 0:
            raise ValueError("timeout_s must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if not callable(jitter_fn):
            raise TypeError("jitter_fn must be callable")
        if not callable(sleep_fn):
            raise TypeError("sleep_fn must be callable")
        if not callable(monotonic):
            raise TypeError("monotonic must be callable")
        if not callable(http_worker):
            raise TypeError("http_worker must be callable")
        if bounded_transport is not None and not callable(bounded_transport):
            raise TypeError("bounded_transport must be callable")
        self.model_id = model_id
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
    def bounded_completion_version(self) -> int | None:
        """Versioned capability marker consumed by bounded router calls."""

        return 1 if self._bounded_transport is not None else None

    def complete(self, prompt: str, max_tokens: int = 8_192) -> tuple[str, int, int]:
        """Return response text and provider-reported token usage."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        body = json.dumps(
            with_sampling(
                {
                    "model": self.model_id,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                    "stream": False,
                },
                CEREBRAS_SAMPLING_PARAMETERS,
            ),
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        response = self._send_with_retries(
            {
                "url": _API_URL,
                "headers": {
                    "accept": "application/json",
                    "authorization": f"Bearer {self._api_key}",
                    "content-type": "application/json",
                    "user-agent": _USER_AGENT,
                },
                "body": body,
                "timeout": self._timeout_s,
            }
        )
        try:
            text = response["choices"][0]["message"]["content"]
            usage = response["usage"]
            input_tokens = usage["prompt_tokens"]
            output_tokens = usage["completion_tokens"]
        except (KeyError, IndexError, TypeError) as exc:
            # A reasoning model that exhausts max_tokens before its first content
            # token returns a well-formed response whose message carries only
            # ``reasoning``.  That is a truncated completion, not a malformed
            # provider schema; say so, because the two have entirely different
            # remedies (raise the token budget vs. distrust the transport).
            if _is_reasoning_truncation(response):
                raise CerebrasNetworkError(
                    "Cerebras returned no content: the completion stopped on its "
                    "token limit while still reasoning. Raise max_tokens."
                ) from exc
            raise CerebrasNetworkError("Cerebras response had an invalid schema") from exc
        if (
            not isinstance(text, str)
            or isinstance(input_tokens, bool)
            or not isinstance(input_tokens, int)
            or isinstance(output_tokens, bool)
            or not isinstance(output_tokens, int)
            or input_tokens < 0
            or output_tokens < 0
        ):
            raise CerebrasNetworkError("Cerebras response had invalid usage metadata")
        logger.info(
            "Cerebras completion usage model=%s input_tokens=%d output_tokens=%d",
            self.model_id,
            input_tokens,
            output_tokens,
        )
        return text, input_tokens, output_tokens

    def complete_bounded(
        self,
        prompt: str,
        max_tokens: int = 8_192,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        """Complete within one absolute deadline and cancellation domain."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        deadline = _validate_deadline(deadline)
        if self._bounded_transport is None:
            raise CerebrasNetworkError(
                "configured Cerebras transport does not support bounded completion"
            )
        self._check_stop(cancel, deadline)
        body = json.dumps(
            with_sampling(
                {
                    "model": self.model_id,
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                    "stream": False,
                },
                CEREBRAS_SAMPLING_PARAMETERS,
            ),
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        response = self._send_bounded(
            {
                "url": _API_URL,
                "headers": {
                    "accept": "application/json",
                    "authorization": f"Bearer {self._api_key}",
                    "content-type": "application/json",
                    "user-agent": _USER_AGENT,
                },
                "body": body,
                # Recomputed against the remaining absolute deadline before
                # the single provider attempt by _send_bounded.
                "timeout": self._timeout_s,
            },
            cancel=cancel,
            deadline=deadline,
        )
        self._check_stop(cancel, deadline)
        try:
            text = response["choices"][0]["message"]["content"]
            usage = response["usage"]
            input_tokens = usage["prompt_tokens"]
            output_tokens = usage["completion_tokens"]
        except (KeyError, IndexError, TypeError) as exc:
            # A reasoning model that exhausts max_tokens before its first content
            # token returns a well-formed response whose message carries only
            # ``reasoning``.  That is a truncated completion, not a malformed
            # provider schema; say so, because the two have entirely different
            # remedies (raise the token budget vs. distrust the transport).
            if _is_reasoning_truncation(response):
                raise CerebrasNetworkError(
                    "Cerebras returned no content: the completion stopped on its "
                    "token limit while still reasoning. Raise max_tokens."
                ) from exc
            raise CerebrasNetworkError("Cerebras response had an invalid schema") from exc
        if (
            not isinstance(text, str)
            or isinstance(input_tokens, bool)
            or not isinstance(input_tokens, int)
            or isinstance(output_tokens, bool)
            or not isinstance(output_tokens, int)
            or input_tokens < 0
            or output_tokens < 0
        ):
            raise CerebrasNetworkError("Cerebras response had invalid usage metadata")
        logger.info(
            "Cerebras completion usage model=%s input_tokens=%d output_tokens=%d",
            self.model_id,
            input_tokens,
            output_tokens,
        )
        return text, input_tokens, output_tokens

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
            except CerebrasHTTPError as exc:
                if not self._is_retryable(exc.status_code) or attempt >= self._max_retries:
                    if exc.status_code == 429 and attempt >= self._max_retries:
                        raise CerebrasRateLimitError(
                            exc.status_code, exc.retry_after_s
                        ) from exc
                    raise
                self._sleep_fn(self._backoff_delay(attempt, exc.retry_after_s))
                attempt += 1
            except CerebrasNetworkError:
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
            raise CerebrasNetworkError(
                "configured Cerebras transport does not support bounded completion"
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
            except CerebrasHTTPError as exc:
                self._check_stop(cancel, deadline)
                if not self._is_retryable(exc.status_code) or attempt >= self._max_retries:
                    if exc.status_code == 429 and attempt >= self._max_retries:
                        raise CerebrasRateLimitError(
                            exc.status_code, exc.retry_after_s
                        ) from exc
                    raise
                delay = self._backoff_delay(attempt, exc.retry_after_s)
            except CerebrasNetworkError:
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
            raise TimeoutError("Cerebras request exceeded its absolute deadline")
        self._sleep_fn(min(delay, remaining))
        self._check_stop(cancel, deadline)
        return




    def _remaining(self, cancel: Any, deadline: float) -> float:
        self._check_stop(cancel, deadline)
        return deadline - self._monotonic()

    def _check_stop(self, cancel: Any, deadline: float) -> None:
        if _is_cancelled(cancel):
            raise TimeoutError("Cerebras request was canceled")
        if self._monotonic() >= deadline:
            raise TimeoutError("Cerebras request exceeded its absolute deadline")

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
            name="lattice-cerebras-http",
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
                    raise TimeoutError("Cerebras request was canceled")
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    self._stop_http_process(process)
                    raise TimeoutError("Cerebras request exceeded its absolute deadline")
                if receiver.poll(min(0.05, remaining)):
                    try:
                        category, payload = receiver.recv()
                    except EOFError as exc:
                        self._stop_http_process(process)
                        raise CerebrasNetworkError(
                            "Cerebras bounded HTTP transport ended without a result"
                        ) from exc
                    self._stop_http_process(process, completed=True)
                    if category == "ok" and isinstance(payload, dict):
                        return payload
                    if (
                        category == "http"
                        and isinstance(payload, tuple)
                        and len(payload) == 2
                        and isinstance(payload[0], int)
                    ):
                        raise CerebrasHTTPError(payload[0], payload[1])
                    if category == "http" and isinstance(payload, int):
                        raise CerebrasHTTPError(payload)
                    if category == "deadline":
                        raise TimeoutError(
                            "Cerebras request exceeded its absolute deadline"
                        )
                    raise CerebrasNetworkError("Cerebras bounded HTTP transport failed")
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
            raise CerebrasBoundedTransportError(
                "Cerebras bounded HTTP transport could not be stopped"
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
            retry_after = CerebrasModel._retry_after_seconds(
                exc.headers.get("Retry-After") if exc.headers is not None else None
            )
            raise CerebrasHTTPError(exc.code, retry_after) from exc
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            raise CerebrasNetworkError("Cerebras HTTP transport failed") from exc
        if len(raw) > _MAX_HTTP_RESPONSE_BYTES:
            raise CerebrasNetworkError("Cerebras response exceeded byte bound")
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise CerebrasNetworkError("Cerebras response was invalid JSON") from exc
        if not isinstance(value, dict):
            raise CerebrasNetworkError("Cerebras response was not an object")
        return value


__all__ = [
    "CEREBRAS_BASE_URL",
    "CerebrasBoundedTransportError",
    "CerebrasHTTPError",
    "CerebrasRateLimitError",
    "CerebrasModel",
    "CerebrasNetworkError",
    "MissingCerebrasKeyError",
]
