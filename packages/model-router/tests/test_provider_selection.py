"""Tests for the planning/vision provider seam in ``model_router.router``.

Provider choice used to be hardcoded inline in ``model_for`` and
``vision_model``, so switching providers was a code change and one unfunded
account was a total outage. These tests pin the seam's behaviour, including the
back-compatible default that keeps Z.AI-only environments unchanged.
"""

from __future__ import annotations

from typing import Any

import pytest

from model_router.router import (
    GEMINI_TIER_THINKING,
    resolved_authoring_provider,
    resolved_authoring_thinking,
    MockModel,
    Router,
    resolved_text_provider,
)


def _any(pair: tuple[str, object]) -> tuple[str, Any]:
    """Widen the narrow Model protocol so concrete client fields are visible."""

    tier, model = pair
    return tier, model


@pytest.fixture(autouse=True)
def _clear_provider_env(monkeypatch):
    for name in (
        "LATTICE_TEXT_PROVIDER",
        "GEMINI_API_KEY",
        "ZAI_API_KEY",
        "LATTICE_STRONG_MODEL",
        "LATTICE_VISION_MODEL",
        "LATTICE_GEMINI_MODEL",
        "LATTICE_AUTHORING_PROVIDER",
        "LATTICE_AUTHORING_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


# ---- resolution order ----------------------------------------------------


def test_no_credential_resolves_to_mock():
    assert resolved_text_provider() == "mock"


def test_zai_key_alone_still_resolves_to_zai(monkeypatch):
    # Back-compat: an environment that only ever had Z.AI must behave as before.
    monkeypatch.setenv("ZAI_API_KEY", "z")
    assert resolved_text_provider() == "zai"


def test_gemini_key_is_preferred_over_zai(monkeypatch):
    monkeypatch.setenv("ZAI_API_KEY", "z")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert resolved_text_provider() == "gemini"


def test_explicit_configuration_overrides_credential_presence(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("ZAI_API_KEY", "z")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "zai")
    assert resolved_text_provider() == "zai"


@pytest.mark.parametrize("value", ["GEMINI", " gemini ", "Zai"])
def test_configuration_is_case_and_space_insensitive(monkeypatch, value):
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", value)
    assert resolved_text_provider() == value.strip().lower()


def test_unknown_provider_is_rejected_loudly(monkeypatch):
    # A typo must not silently fall through to a different provider: which model
    # plans is part of the reproducibility claim.
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "gemeni")
    with pytest.raises(ValueError, match="LATTICE_TEXT_PROVIDER"):
        resolved_text_provider()


# ---- what the router actually builds -------------------------------------


def test_mock_is_used_when_no_provider_is_configured():
    _tier, model = _any(Router().model_for("requirements_extraction"))
    assert isinstance(model, MockModel)


@pytest.mark.parametrize(
    ("tier_task", "expected_tier"),
    [
        ("requirements_extraction", "cheap"),
        ("cad_generation", "mid"),
        ("design_review", "strong"),
    ],
)
def test_gemini_tiers_carry_the_directed_thinking_level(
    monkeypatch, tier_task, expected_tier
):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    tier, model = _any(Router().model_for(tier_task))
    assert tier == expected_tier
    assert model.model_id == "gemini-3.6-flash"
    # Owner directive: medium for cheap/mid work, high for strong.
    assert model.thinking_level == GEMINI_TIER_THINKING[expected_tier]


def test_strong_tier_model_id_is_overridable(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("LATTICE_STRONG_MODEL", "gemini-3-pro-preview")
    _tier, model = _any(Router().model_for("design_review"))
    assert model.model_id == "gemini-3-pro-preview"
    assert model.thinking_level == "high"


def test_gemini_model_id_is_overridable(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("LATTICE_GEMINI_MODEL", "gemini-3.5-flash")
    _tier, model = _any(Router().model_for("cad_generation"))
    assert model.model_id == "gemini-3.5-flash"


def test_vision_uses_gemini_when_selected(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    tier, model = _any(Router().vision_model())
    assert tier == "vision"
    assert model.provider_id == "gemini"
    assert model.bounded_multimodal_completion_version == 1


def test_vision_never_degrades_to_mock(monkeypatch):
    """Vision must fail loudly rather than pretend an image was inspected.

    A text stand-in would let a run report `not_attempted` as though the image
    had been looked at, which is a false verification status.
    """

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ZAI_API_KEY", raising=False)
    with pytest.raises(Exception) as excinfo:
        Router().vision_model()
    assert not isinstance(excinfo.value, AssertionError)


def test_tier_models_are_cached_per_router(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    router = Router()
    _t1, first = router.model_for("cad_generation")
    _t2, second = router.model_for("cad_generation")
    assert first is second


def test_authoring_role_is_selected_independently_of_the_text_provider(monkeypatch):
    """Authoring has its own capability constraint and its own selector.

    It must not follow LATTICE_TEXT_PROVIDER: authoring capability, not cost, is
    what limits which parts can be built, so the two roles are configured apart.
    """

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("CEREBRAS_API_KEY", "c")
    # Text routed to Z.AI must not drag authoring along with it.
    monkeypatch.setenv("ZAI_API_KEY", "z")
    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "zai")
    _tier, model = _any(Router().model_for("cad_authoring"))
    assert model.provider_id == "gemini"
    # The LEVEL is a measured tradeoff, not a fixed property, so this pins the
    # contract rather than the value: authoring carries whatever
    # AUTHORING_THINKING_LEVEL currently resolves to, and it is settable.
    assert model.thinking_level == resolved_authoring_thinking()


def test_authoring_thinking_is_configurable_and_defaults_to_medium(monkeypatch):
    """Gemini charges THINKING tokens against maxOutputTokens, and 65,536 is the
    API's hard ceiling -- 131,072 is rejected with INVALID_ARGUMENT, so the budget
    cannot be raised to make room. At `high`, complex parts spent nearly the whole
    budget reasoning and stopped after ~1,300-1,650 characters of partial source.
    A part that truncates costs the full repair budget and produces nothing.

    `high` stays one env var away, because deeper thinking is genuinely better when
    it fits. Resolved at CALL time, so this needs no module reload -- reloading was
    the first attempt and it broke fifteen unrelated tests holding references to the
    old module.
    """

    monkeypatch.delenv("LATTICE_AUTHORING_THINKING", raising=False)
    assert resolved_authoring_thinking() == "medium"
    monkeypatch.setenv("LATTICE_AUTHORING_THINKING", "high")
    assert resolved_authoring_thinking() == "high"
    monkeypatch.setenv("LATTICE_AUTHORING_THINKING", "  LOW  ")
    assert resolved_authoring_thinking() == "low"
    monkeypatch.setenv("LATTICE_AUTHORING_THINKING", "   ")
    assert resolved_authoring_thinking() == "medium"


def test_authoring_provider_is_explicitly_overridable(monkeypatch):
    """Cerebras stays fully wired so it can be A/B'd against Gemini."""

    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("CEREBRAS_API_KEY", "c")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "cerebras")
    monkeypatch.setenv("LATTICE_AUTHORING_MODEL", "gpt-oss-120b")
    _tier, model = _any(Router().model_for("cad_authoring"))
    assert model.provider_id == "cerebras"
    assert model.model_id == "gpt-oss-120b"


def test_unknown_authoring_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "anthropic")
    with pytest.raises(ValueError, match="LATTICE_AUTHORING_PROVIDER"):
        resolved_authoring_provider()


def test_authoring_never_degrades_to_a_mock(monkeypatch):
    """A mock standing in for the authoring model would report a capability
    failure that is really a missing credential."""

    for name in ("GEMINI_API_KEY", "CEREBRAS_API_KEY", "LATTICE_AUTHORING_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(Exception) as excinfo:
        Router().model_for("cad_authoring")
    assert not isinstance(excinfo.value, AssertionError)
