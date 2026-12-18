"""Vision spend must be priced from the model that served it.

`ZAIMultiviewInspector.inspect` builds its `ModelUsage` with `provider="z.ai"` and the
GLM-5.2 rate constants, hardcoded, regardless of which provider actually served the call.
`build_vision_model` resolves the provider from configuration and returned GEMINI on the
fleet runs, so every retained record contradicts itself.

Measured 2026-08-05 across the three authorised variance runs -- all 33 vision records:

    provider='z.ai'   model_id='gemini-3.6-flash'   rates=1.2/4.1

`gemini-3.6-flash` is priced in the governance table at 1.5 / 7.5 per million. On 259,230
input and 28,723 output tokens that is:

    recorded at GLM-5.2 rates   $0.4288
    at the model's own rate     $0.6043
    understated by              $0.1754      (41% low)

`authoring_usage_rates(model_id)` already exists, already returns `(provider, input, output)`
resolved from the governance price table, and its own docstring records that this exact
defect was found and fixed for the authoring lane:

    This function used to hold its own constants while `model_router` priced the same
    calls by TIER, and the two disagreed by exactly 2x on Gemini 3.6 Flash for 6,272
    calls without anything detecting it. One number, one home.

The vision lane never got that fix. Same defect, same file, still open -- which is why this
is pinned by a test rather than only corrected.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.cad_verification import (
    ZAIMultiviewInspector,
    authoring_usage_rates,
)


class _StubMultimodalModel:
    """Returns one valid inspection payload without reaching a provider."""

    def __init__(self, model_id: str) -> None:
        self.model_id = model_id

    def complete_multimodal(self, prompt, images, max_tokens=None, **kwargs):
        del prompt, images, max_tokens, kwargs
        return ('{"feature_inspections": []}', 1_000_000, 1_000_000)


def _usage_for(model_id: str):
    inspector = ZAIMultiviewInspector(_StubMultimodalModel(model_id), model_id=model_id)
    inspection = inspector.inspect(brief="a plate", required_feature_ids=(), views=())
    return inspection.usage


@pytest.mark.parametrize("model_id", ["gemini-3.6-flash", "gemini-3.5-flash-lite"])
def test_the_rates_come_from_the_model_that_served_the_call(model_id):
    provider, expected_in, expected_out = authoring_usage_rates(model_id)
    usage = _usage_for(model_id)
    assert usage.input_usd_per_mtok == pytest.approx(expected_in), (
        f"{model_id} priced at {usage.input_usd_per_mtok} instead of {expected_in}"
    )
    assert usage.output_usd_per_mtok == pytest.approx(expected_out)
    assert usage.provider == provider, (
        f"{model_id} recorded provider {usage.provider!r} rather than {provider!r}"
    )


def test_a_record_never_names_one_provider_while_pricing_another():
    """The shape that made the retained records self-contradicting: a Gemini model id
    carried alongside a z.ai provider label and GLM-5.2 rates."""

    usage = _usage_for("gemini-3.6-flash")
    provider, rate_in, _rate_out = authoring_usage_rates(usage.model_id)
    assert usage.provider == provider
    assert usage.input_usd_per_mtok == pytest.approx(rate_in)


def test_the_cost_follows_the_corrected_rate():
    """One million tokens each way makes the arithmetic checkable by eye."""

    usage = _usage_for("gemini-3.6-flash")
    _provider, rate_in, rate_out = authoring_usage_rates("gemini-3.6-flash")
    assert usage.usd == pytest.approx(rate_in + rate_out, abs=1e-9)
