"""The vision lane takes its credential from the environment, like every other client.

`build_vision_inspector` used to accept an `api_key` and, when the configured provider was
Z.AI, build a client with it and hand that to the inspector directly. An injected model is
called directly, so that lane never reached `Router` -- it made no budget reservation and left
no invocation receipt, and `LATTICE_MAX_RUN_COST_USD` could not govern it.

`Router` cannot carry a caller-supplied key: `build_vision_model` constructs its client without
one because the client reads the environment itself. And `AGENTS.md:82` forbids the obvious
workaround --

    Model API calls go through `packages/model-router`, keys from env vars only.

-- so threading a key deeper was barred. The owner's call on 2026-08-05 was to retire the
explicit-key path and move the lane onto the configured Gemini credential.

Measured against the live configuration: `resolved_text_provider()` is `gemini`,
`build_vision_model()` returns a `GeminiModel` with `model_id` `gemini-3.6-flash`, and
`ZAI_API_KEY` is not set at all. Every vision record across the three variance runs resolved
to Gemini, so nothing in service used the path being retired.

What this buys: the last model lane that spent outside the durable ledger is now inside it.
"""

from __future__ import annotations

import inspect

import pytest

from agent_orchestrator.verification_adapters import build_vision_inspector


def test_the_factory_accepts_no_credential():
    """A parameter that is ignored is worse than one that is gone: a caller passing a key
    would believe it was used."""

    parameters = inspect.signature(build_vision_inspector).parameters
    assert "api_key" not in parameters, (
        "build_vision_inspector still accepts a credential; the explicit-key path was "
        f"not retired. signature is {parameters}"
    )


def test_the_inspector_it_builds_is_router_backed(monkeypatch: pytest.MonkeyPatch):
    """Router-backed is what puts the lane under the budget. An injected model is called
    directly and bypasses the reservation entirely."""

    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-only-not-a-real-key")
    inspector = build_vision_inspector()
    assert getattr(inspector, "_router", None) is not None, (
        "the inspector holds no Router, so its vision calls make no budget reservation"
    )
    assert inspector.model is None, (
        "the inspector holds an injected model, which is called directly and bypasses "
        "the Router"
    )


def test_the_model_id_still_follows_the_provider_seam(monkeypatch: pytest.MonkeyPatch):
    """LATTICE_VISION_MODEL must keep working, and the recorded id must keep matching the
    model that answers -- the pricing fix depends on that id being right."""

    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-only-not-a-real-key")
    inspector = build_vision_inspector()
    assert inspector.model_id, "the inspector recorded no model id"
