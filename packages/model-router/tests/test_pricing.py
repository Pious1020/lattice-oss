"""Pricing regressions: a call must be billed at its model's published rate."""

import pytest

def test_published_model_rate_is_used_instead_of_the_tier_ceiling():
    """A model with a published rate must not be billed at its tier's ceiling.

    Measured against the durable ledger on 2026-07-31: 6,272 `layout_proposal` calls
    ran on gemini-3.6-flash at tier `mid`, and were charged $254.13 when the published
    rate makes them $127.06 -- exactly 2x. Because `committed = spent + reservations`
    gates the cap, that phantom spend refused 64 parts that cost nothing and produced
    nothing. This pins the arithmetic that was wrong.
    """

    from model_router.router import _token_cost

    in_tok, out_tok = 10_451_468, 14_851_384
    tier_ceiling = in_tok / 1e6 * 3 + out_tok / 1e6 * 15
    published = in_tok / 1e6 * 1.5 + out_tok / 1e6 * 7.5

    assert _token_cost("mid", in_tok, out_tok, model_id="gemini-3.6-flash") == pytest.approx(
        published
    )
    assert tier_ceiling == pytest.approx(2 * published)


def test_cache_absence_or_zero_preserves_historical_cost_bytes():
    from model_router.router import _token_cost

    args = ("mid", 123_456, 78_901)
    historical = _token_cost(*args, model_id="gemini-3.6-flash")
    assert repr(_token_cost(*args, model_id="gemini-3.6-flash", cache_read_tokens=None)) == repr(
        historical
    )
    assert repr(_token_cost(*args, model_id="gemini-3.6-flash", cache_read_tokens=0)) == repr(
        historical
    )


def test_cache_reads_use_provider_rate_and_reduce_normal_input_tokens():
    from model_router.router import _token_cost

    cost = _token_cost(
        "mid",
        1_000_000,
        0,
        model_id="gemini-3.6-flash",
        cache_read_tokens=400_000,
    )
    assert cost == pytest.approx(0.6 * 1.5 + 0.4 * 0.15)


def test_unregistered_model_keeps_the_conservative_tier_rate():
    """An unknown model must fall back UP to the tier ceiling, never down.

    Inventing a rate for an unknown model would under-charge the durable ledger and
    blow the real budget silently, which is strictly worse than over-reserving.
    """

    from model_router.router import _token_cost

    tier = _token_cost("mid", 1_000_000, 1_000_000)
    assert _token_cost("mid", 1_000_000, 1_000_000, model_id="CannedModel") == tier
    assert tier == pytest.approx(3 + 15)


def test_flash_lite_never_resolves_to_the_costlier_flash_rate():
    """Prefix order matters: a 3.5-flash-lite id must not pick up the 3.6 rate."""

    from model_router.pricing import published_model_rate_id

    assert published_model_rate_id("gemini-3.5-flash-lite-preview") == "gemini-3.5-flash-lite"
    assert published_model_rate_id("gemini-3.6-flash") == "gemini-3.6-flash"
    assert published_model_rate_id("some-unreleased-model") is None


def test_verification_rates_and_ledger_rates_are_the_same_numbers():
    """The two copies that silently disagreed for 6,272 calls must now be one."""

    from agent_orchestrator.cad_verification import authoring_usage_rates
    from model_router.pricing import (
        DEFAULT_PRICE_REGISTRY,
        PUBLISHED_MODEL_PRICE_VERSION,
        published_model_rate_id,
    )

    for model_id in ("gemini-3.6-flash", "gemini-3.5-flash-lite", "glm-5.2", "gpt-oss-120b"):
        rate = DEFAULT_PRICE_REGISTRY.rate(
            PUBLISHED_MODEL_PRICE_VERSION, published_model_rate_id(model_id)
        )
        _, in_rate, out_rate = authoring_usage_rates(model_id)
        assert (in_rate, out_rate) == (float(rate.input_per_million), float(rate.output_per_million))
