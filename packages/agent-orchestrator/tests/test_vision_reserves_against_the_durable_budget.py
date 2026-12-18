"""The CAD verification vision lane must spend through the budget, like the other one.

Measured 2026-08-05. `Router.call_multimodal_with_usage_bounded` already exists and its
docstring is the capability -- "govern one bounded vision call under the durable model
budget". It reserves against the durable ledger, opens a receipt scope, records an audit
event, and binds every image by SHA-256 into the prompt hash.

It has exactly one caller, and it is the wrong lane:

    universal_runtime.py:407        -> call_multimodal_with_usage_bounded    GOVERNED
    ZAIMultiviewInspector.inspect   -> complete_multimodal on a raw client   NOT

The second is the lane the fleet runs for every part's visual verification. So vision made no
budget reservation and left no invocation receipt: `LATTICE_MAX_RUN_COST_USD` could not
govern it, and a vision refusal could not be traced to a specific call afterwards. Across the
three variance runs that was $0.6043 of real spend the durable ledger never saw.

The governed caller supplies `cancel=threading.Event()` -- an Event nobody sets, so never
cancelled -- and a deadline from a timeout. That is what makes this a wiring job rather than a
redesign: the inspector today passes NO cancel and NO deadline to the provider at all, so
mirroring that pattern changes no cancellation semantics and adds a bound where none existed.

The injected-model seam is kept. A test or a caller that hands in its own model still gets a
direct call, because that seam is how vision is faked without a provider; only the lane that
builds its own model through `build_vision_model` goes through the Router, and that is exactly
the lane that spends real money.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.cad_verification import ZAIMultiviewInspector

_PAYLOAD = '{"feature_inspections": []}'


class _StubModel:
    """An injected model. Must still be called directly, with no Router involved."""

    def __init__(self) -> None:
        self.model_id = "gemini-3.6-flash"
        self.calls = 0

    def complete_multimodal(self, prompt, images, max_tokens=None, **kwargs):
        del prompt, images, max_tokens, kwargs
        self.calls += 1
        return (_PAYLOAD, 11, 13)


class _StubRouter:
    """Stands in for the governed path so the wiring is testable without a provider."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def call_multimodal_with_usage_bounded(
        self, task, prompt, images, max_tokens=2048, *, cancel, deadline, **kwargs
    ):
        del kwargs
        self.calls.append(
            {
                "task": task,
                "images": len(images),
                "max_tokens": max_tokens,
                "cancel": cancel,
                "deadline": deadline,
            }
        )
        return (_PAYLOAD, 11, 13)


def _inspect(inspector):
    return inspector.inspect(brief="a plate", required_feature_ids=(), views=())


def test_an_injected_model_is_still_called_directly():
    """The seam that lets vision be faked without a provider must survive."""

    model = _StubModel()
    inspector = ZAIMultiviewInspector(model, model_id="gemini-3.6-flash")
    _inspect(inspector)
    assert model.calls == 1


def test_the_built_lane_spends_through_the_router():
    """The lane that builds its own model is the one that spends real money."""

    router = _StubRouter()
    inspector = ZAIMultiviewInspector(
        model_id="gemini-3.6-flash", router=router
    )
    _inspect(inspector)
    assert len(router.calls) == 1, (
        "the CAD verification vision call did not go through the governed path"
    )


def test_the_governed_call_is_bounded():
    """A deadline where there was none, and a cancel handle the provider can see."""

    router = _StubRouter()
    inspector = ZAIMultiviewInspector(model_id="gemini-3.6-flash", router=router)
    _inspect(inspector)
    call = router.calls[0]
    assert call["deadline"] is not None
    assert call["cancel"] is not None
    # The 8,192 budget is load-bearing: 2,048 was measured too small and truncated a
    # multi-feature report mid-document on a part whose geometry was fine.
    assert call["max_tokens"] == 8_192


def test_the_usage_still_prices_from_the_model():
    """The governed path must not undo the pricing fix from be56e740."""

    from agent_orchestrator.cad_verification import authoring_usage_rates

    router = _StubRouter()
    inspector = ZAIMultiviewInspector(model_id="gemini-3.6-flash", router=router)
    usage = _inspect(inspector).usage
    provider, rate_in, _rate_out = authoring_usage_rates("gemini-3.6-flash")
    assert usage.provider == provider
    assert usage.input_usd_per_mtok == pytest.approx(rate_in)
