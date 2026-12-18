"""Sealed replay must make a model call impossible, not merely unlikely.

ROADMAP Phase 1 row 2 asks for a "sealed-replay mode (no model calls)". Measured
2026-08-05, no such switch exists: `LATTICE_OFFLINE_PLANNER` covers the planner alone
(`generated_cad.py:231`), and the replay primitive itself is already sealed and already
deterministic -- `replay_construction_record` re-executes the RECORDED source and reproduced
the canonical STEP digest on 93 of 93 retained construction records. What was missing is the
guarantee that a run claiming to be sealed did not quietly call a provider.

The seal is placed at the three FACTORIES rather than at `Router.call`, and that placement is
the point. Measured the same day: the vision lane never passes through `Router.call` at all
-- `build_vision_model` returns a raw provider client and `ZAIMultiviewInspector.inspect`
calls `complete_multimodal` on it directly, so `record_provider_attempt` no-ops for want of
an active receipt scope. A seal on the call path would have left that lane open and reported
success. A seal on construction closes it, because a model that was never built cannot be
called.

Fails closed and loudly: the error names the variable, so a reader who hits it knows both
what stopped them and how it was turned on.
"""

from __future__ import annotations

import pytest

from model_router.router import (
    SEALED_REPLAY_ENV,
    SealedReplayViolation,
    build_authoring_model,
    build_text_model,
    build_vision_model,
    sealed_replay_enabled,
)


def test_the_seal_is_off_by_default(monkeypatch):
    """A mode that defaults on would silently break every real run."""

    monkeypatch.delenv(SEALED_REPLAY_ENV, raising=False)
    assert sealed_replay_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes"])
def test_the_seal_turns_on(monkeypatch, value):
    monkeypatch.setenv(SEALED_REPLAY_ENV, value)
    assert sealed_replay_enabled() is True


@pytest.mark.parametrize("value", ["0", "false", "", "no"])
def test_an_unset_looking_value_leaves_the_seal_off(monkeypatch, value):
    """`LATTICE_SEALED_REPLAY=0` must not seal. A truthy-string bug here would look like
    the pipeline being broken rather than like a mode being on."""

    monkeypatch.setenv(SEALED_REPLAY_ENV, value)
    assert sealed_replay_enabled() is False


@pytest.mark.parametrize(
    "factory,label",
    [
        (lambda: build_text_model("cheap"), "text"),
        (build_authoring_model, "authoring"),
        (build_vision_model, "vision"),
    ],
)
def test_no_model_can_be_built_while_sealed(monkeypatch, factory, label):
    """Every provider-backed factory refuses. The vision one matters most: it is the lane
    that does not pass through Router.call, so sealing the call path alone would miss it."""

    monkeypatch.setenv(SEALED_REPLAY_ENV, "1")
    with pytest.raises(SealedReplayViolation) as raised:
        factory()
    message = str(raised.value)
    assert SEALED_REPLAY_ENV in message, (
        f"the {label} refusal does not name the variable that caused it: {message!r}"
    )


def test_the_refusal_says_what_was_attempted(monkeypatch):
    """A reader must be able to tell WHICH lane tried to call out, or a sealed run that
    fails tells them only that something, somewhere, wanted a model."""

    monkeypatch.setenv(SEALED_REPLAY_ENV, "1")
    with pytest.raises(SealedReplayViolation) as raised:
        build_vision_model()
    assert "vision" in str(raised.value).lower()
