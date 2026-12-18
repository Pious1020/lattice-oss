"""Anthropic API client for the Lattice model-router.

Uses only the Python standard library (urllib.request) so no extra deps are
required. The ``transport`` parameter allows injecting a fake callable for
tests:

    transport(request_dict) -> response_dict

where ``request_dict`` has keys ``url``, ``headers``, ``body`` (bytes) and
``response_dict`` must have keys ``content`` (list[dict]), ``usage`` (dict).

If *api_key* is not supplied (and ``ANTHROPIC_API_KEY`` env var is absent),
``MissingKeyError`` is raised immediately at construction time so the caller
fails fast rather than making a network request that would 401.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Callable

from ..guard import assert_clean

_API_URL = "https://api.anthropic.com/v1/messages"
_ANTHROPIC_VERSION = "2023-06-01"

Transport = Callable[[dict[str, Any]], dict[str, Any]]


class MissingKeyError(RuntimeError):
    """Raised when no Anthropic API key is available (error code MB-01)."""


class AnthropicModel:
    """Thin Anthropic Messages API client.

    Parameters
    ----------
    api_key:
        Anthropic API key. If *None*, falls back to the ``ANTHROPIC_API_KEY``
        environment variable. Raises ``MissingKeyError("MB-01")`` if neither
        is set.
    model_id:
        Anthropic model identifier (default: ``"claude-sonnet-5"``).
    transport:
        Optional callable ``(request_dict) -> response_dict`` used instead of
        a real HTTP call. Useful for unit tests.
    """

    def __init__(
        self,
        api_key: str | None = None,
        model_id: str = "claude-sonnet-5",
        transport: Transport | None = None,
        oauth_token: str | None = None,
    ) -> None:
        resolved_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if resolved_key:
            self._mode = "key"
            self._api_key: str = resolved_key
            self._oauth_token: str = ""
        elif oauth_token:
            self._mode = "oauth"
            self._api_key = ""
            self._oauth_token = oauth_token
        else:
            raise MissingKeyError("MB-01")
        self.model_id: str = model_id
        self._transport: Transport | None = transport

    # ------------------------------------------------------------------

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        """Call the Anthropic Messages API and return (text, in_tok, out_tok).

        Parameters
        ----------
        prompt:
            The user message content.
        max_tokens:
            Maximum tokens to generate.

        Returns
        -------
        tuple[str, int, int]
            ``(response_text, input_tokens, output_tokens)``
        """
        assert_clean(prompt)
        body = {
            "model": self.model_id,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self._mode == "oauth":
            # Claude subscription OAuth (demo-only): Bearer token plus the OAuth
            # beta, and the first system block must identify as Claude Code.
            body["system"] = "You are Claude Code, Anthropic's official CLI for Claude."
            headers = {
                "authorization": f"Bearer {self._oauth_token}",
                "anthropic-beta": "oauth-2025-04-20",
                "anthropic-version": _ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
        else:
            headers = {
                "x-api-key": self._api_key,
                "anthropic-version": _ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
        body_bytes = json.dumps(body).encode()

        if self._transport is not None:
            response = self._transport(
                {"url": _API_URL, "headers": dict(headers), "body": body_bytes}
            )
        else:
            req = urllib.request.Request(
                _API_URL,
                data=body_bytes,
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                response = json.loads(resp.read())

        text = response["content"][0]["text"]
        usage = response["usage"]
        in_tok: int = usage["input_tokens"]
        out_tok: int = usage["output_tokens"]
        return text, in_tok, out_tok
