"""Cost-aware model routing with durable budget and audit enforcement."""

from __future__ import annotations

import contextvars
import json
import logging
import math
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, TypeVar

from .calllog import CallLog
from .governance import (
    DurableBudget,
    Reservation,
    default_audit_path,
    default_ledger_path,
)
from .guard import assert_clean
from .invocation_receipts import (
    CancellationFacts,
    InvocationReceiptLedger,
    InvocationSettlement,
    InvocationStart,
    ProviderBillingFacts,
    ProviderUsage,
    sha256_digest,
)
from .pricing import (
    DEFAULT_PRICE_REGISTRY,
    LEGACY_ROUTER_PRICE_VERSION,
    PUBLISHED_MODEL_CACHE_PRICE_VERSION,
    PUBLISHED_MODEL_PRICE_VERSION,
    PriceRegistryError,
    PriceTupleView,
    published_model_rate_id,
)

_LOGGER = logging.getLogger(__name__)
_RECEIPT_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
_RECEIPT_EMPTY_SHA256 = sha256_digest(b"")
# New receipts bind the cache-aware published model table. Existing receipts retain
# their own immutable version and continue to reconcile against the historical table
# they recorded.
_RECEIPT_VERSION = PUBLISHED_MODEL_CACHE_PRICE_VERSION
_T = TypeVar("_T")

VISION_MODEL_ID = "glm-5v-turbo"
_MAX_MULTIMODAL_IMAGES = 7
_MAX_MULTIMODAL_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_MULTIMODAL_TOTAL_BYTES = 48 * 1024 * 1024
_MULTIMODAL_REQUEST_OVERHEAD_BYTES = 4_096

# ---------------------------------------------------------------------------
# Provider selection
#
# Before this seam existed, provider choice was hardcoded inline in
# ``model_for`` and ``vision_model``: every planning and vision tier resolved to
# Z.AI and only code authoring reached Cerebras. That made one unfunded account
# a total product outage while a healthy provider sat unused, and it made
# "switch providers" a code change rather than configuration.
#
# ``LATTICE_TEXT_PROVIDER`` selects the planning/vision provider explicitly.
# When unset the router prefers Gemini if its key is present, then Z.AI, then
# the deterministic mock -- so existing Z.AI-only environments behave exactly as
# before and no test needs to know this seam exists.
# ---------------------------------------------------------------------------

# Default only. Read through `gemini_text_model_id()` -- capturing the env at
# import time makes the setting silently unoverridable for anything configured
# after import, which is every test and every runtime reconfiguration.
GEMINI_TEXT_MODEL_ID_DEFAULT = "gemini-3.6-flash"


SEALED_REPLAY_ENV = "LATTICE_SEALED_REPLAY"

_TRUTHY = frozenset({"1", "true", "yes", "on"})


class SealedReplayViolation(RuntimeError):
    """A sealed replay tried to reach a model provider."""


def sealed_replay_enabled() -> bool:
    """Is this process forbidden from reaching a model provider?

    Read at CALL time, never at import time, so a test or a runtime reconfiguration can
    turn it on -- the same reason `gemini_text_model_id` is read this way.

    Only an explicitly truthy value seals. `LATTICE_SEALED_REPLAY=0` leaving the seal ON
    would present as the whole pipeline being broken rather than as a mode being set, and
    a reader would hunt the wrong bug.
    """

    return os.environ.get(SEALED_REPLAY_ENV, "").strip().casefold() in _TRUTHY


def _refuse_if_sealed(lane: str) -> None:
    """Fail closed before a provider-backed model is constructed.

    THE SEAL IS ON CONSTRUCTION, NOT ON `Router.call`, and that placement is the whole
    guarantee. Measured 2026-08-05: the vision lane never passes through `Router.call` --
    `build_vision_model` hands back a raw provider client and the inspector calls
    `complete_multimodal` on it directly, so `record_provider_attempt` no-ops for want of an
    active receipt scope. A seal on the call path would have left that lane open and then
    reported a clean sealed run. A model that was never built cannot be called.

    The lane is named because a sealed run that fails should say WHICH lane wanted a model,
    not merely that something did.
    """

    if sealed_replay_enabled():
        raise SealedReplayViolation(
            f"{SEALED_REPLAY_ENV} is set, so this process may not reach a model provider; "
            f"the {lane} lane attempted to build one. A sealed replay re-executes recorded "
            "decisions and must make no model call."
        )


def gemini_text_model_id() -> str:
    """Return the configured Gemini model id, read at call time."""

    configured = os.environ.get("LATTICE_GEMINI_MODEL", "").strip()
    return configured or GEMINI_TEXT_MODEL_ID_DEFAULT

# Owner directive 2026-08-06: Gemini 3.6 Flash at HIGH thinking for everything.
#
# It was cheap/mid `medium` and strong/authoring `high`, which put the decomposer,
# the dimensional allocator, the placer and the CAD repair path all on medium --
# every stage that decides WHAT a part is, as opposed to writing the source for one.
#
# THE COST IS REAL AND IS CHARGED AGAINST THE OUTPUT BUDGET, not billed separately.
# `complete_structured` documents it and the 311-piece V8 measured it: placement asked
# for 56,966 tokens, answered 25,551, and roughly 31,415 went to thinking -- at MEDIUM.
# High will take more, and the provider ceiling is 65,536 for everyone. So a stage whose
# answer scales with the part count can now truncate where it did not before.
#
# That is a measurement this repository does not have, and the truncation message was
# changed on the same day to report the split (answer, thinking, budget requested). The
# next truncation prints the number instead of leaving it to be inferred. Sized from that
# number, not from a guess about it.
#
# A tier absent here sends no thinkingConfig at all.
GEMINI_TIER_THINKING = {
    "cheap": "high",
    "mid": "high",
    "strong": "high",
    "vision": "high",
}


def resolved_text_provider() -> str:
    """Return the provider id serving planning and vision tiers.

    Explicit configuration wins. Otherwise prefer whichever provider actually
    has a credential, because a router that resolves to a provider it cannot
    call reports capability failures that are really configuration failures.
    """

    configured = os.environ.get("LATTICE_TEXT_PROVIDER", "").strip().lower()
    if configured:
        if configured not in ("gemini", "zai", "mock"):
            raise ValueError(
                "LATTICE_TEXT_PROVIDER must be one of gemini, zai, mock; "
                f"got {configured!r}"
            )
        return configured
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("ZAI_API_KEY"):
        return "zai"
    return "mock"


def build_text_model(tier: str, *, model_id_override: str | None = None) -> Any:
    """Construct one planning-tier client for the configured provider.

    Module-level so callers that pre-populate ``Router(models=...)`` resolve the
    provider through the same seam. ``production.py`` built every tier as a
    ZAIModel and injected it, which pre-filled the router's cache and meant the
    seam never ran for the app path.

    ``model_id_override`` swaps the model this tier's client runs, and nothing
    else -- same provider, same keyless fallback to MockModel. It exists so a task
    can be moved onto the authoring model without also inheriting the authoring
    role's refusal to fall back, which is a separate decision and was measured to
    break 15 keyless tests when the two were taken together. The override is
    ignored where there is no live client to apply it to, because a MockModel
    labelled with a real model id would misreport which model ran.
    """
    _refuse_if_sealed("text")

    provider = resolved_text_provider()
    if provider == "gemini":
        from .clients.gemini_client import GeminiModel

        model_id = model_id_override or _gemini_tier_model_id(tier)
        _LOGGER.info(
            "model-router tier %s -> LIVE gemini %s (thinking=%s)",
            tier,
            model_id,
            GEMINI_TIER_THINKING.get(tier) or "default",
        )
        return GeminiModel(
            model_id=model_id, thinking_level=GEMINI_TIER_THINKING.get(tier)
        )
    if provider == "zai":
        from .clients.zai_client import ZAIModel

        model_id = model_id_override or (
            os.environ.get("LATTICE_STRONG_MODEL", TIERS[tier])
            if tier == "strong"
            else TIERS[tier]
        )
        _LOGGER.info("model-router tier %s -> LIVE zai %s", tier, model_id)
        return ZAIModel(model_id=model_id)
    _LOGGER.warning(
        "model-router tier %s -> MockModel (no provider key configured; "
        "generation is NOT live)",
        tier,
    )
    return MockModel()


def build_authoring_model() -> Any:
    """Construct the code-authoring client for the configured provider."""
    _refuse_if_sealed("authoring")

    provider = resolved_authoring_provider()
    model_id = authoring_model_id()
    if provider == "gemini":
        from .clients.gemini_client import GeminiModel

        thinking = resolved_authoring_thinking()
        _LOGGER.info(
            "model-router cad_authoring -> LIVE gemini %s (thinking=%s)",
            model_id,
            thinking,
        )
        return GeminiModel(model_id=model_id, thinking_level=thinking)
    from .clients.cerebras_client import CerebrasModel

    _LOGGER.info("model-router cad_authoring -> LIVE cerebras %s", model_id)
    return CerebrasModel(model_id=model_id)


def build_vision_model(model_id: str | None = None) -> Any:
    """Construct the image-inspection client for the configured provider.

    Single decision point. Vision was previously constructed directly as a
    ZAIModel at each call site, so `LATTICE_VISION_MODEL` could change the model
    id but never the provider -- and one unfunded Z.AI account then failed every
    inspection even with a healthy provider configured elsewhere.

    Never returns a text-only or mock model. A stand-in that cannot see an image
    reports `not_attempted` as though the image had been inspected, which is a
    false verification status rather than a missing capability.
    """
    _refuse_if_sealed("vision")

    provider = resolved_text_provider()
    if provider == "gemini":
        from .clients.gemini_client import GeminiModel

        resolved = model_id or _gemini_tier_model_id("vision")
        return GeminiModel(
            model_id=resolved,
            thinking_level=GEMINI_TIER_THINKING.get("vision"),
        )
    from .clients.zai_client import ZAIModel

    resolved = model_id or os.environ.get("LATTICE_VISION_MODEL", VISION_MODEL_ID)
    return ZAIModel(model_id=resolved)


def _gemini_tier_model_id(tier: str) -> str:
    default = gemini_text_model_id()
    if tier == "strong":
        return os.environ.get("LATTICE_STRONG_MODEL", "").strip() or default
    if tier == "vision":
        return os.environ.get("LATTICE_VISION_MODEL", "").strip() or default
    return default


TIERS = {
    "cheap": "glm-5.2",
    "mid": "glm-5.2",
    "strong": os.environ.get("LATTICE_STRONG_MODEL", "glm-5.2"),
    "vision": VISION_MODEL_ID,
}

# The role that writes CAD source. Authoring capability -- not cost -- is what
# limits which parts can be built at all: a measured trial showed ~2.5k output
# tokens and ~$0.05 per attempt, so the cheapest model was never the constraint
# the original design assumed.
#
# Now Gemini 3.6 Flash at thinking level `high`. Authoring is the single hardest
# generative step in the product and the one whose failures are most expensive
# (a failed run exhausts the whole repair budget and costs ~7x a successful one),
# so it gets the deepest thinking available rather than the cheapest.
#
# Cerebras remains fully wired and selectable: set LATTICE_AUTHORING_PROVIDER to
# `cerebras` with LATTICE_AUTHORING_MODEL=gpt-oss-120b (or zai-glm-4.7) to A/B
# against it. Provider and model are read at call time, never captured at import.
# MEASURED 2026-07-30, and the reason this is no longer unconditionally "high":
# Gemini charges THINKING tokens against `maxOutputTokens`. 65,536 is the API's hard
# ceiling -- 131,072 is rejected outright with INVALID_ARGUMENT -- so the budget
# cannot be raised to make room. At `high`, complex parts spent nearly the whole
# budget reasoning and stopped after ~1,300-1,650 characters of PARTIAL SOURCE,
# failing with GeminiTruncatedResponseError. A part that truncates costs the full
# repair budget and produces nothing, which is strictly worse than one authored with
# slightly less deliberation.
#
# `high` remains one env var away for A/B: deeper thinking is genuinely better when
# it fits, and this trades a share of it for the budget to finish writing the code.
# Read at CALL time, never captured at import -- the same contract the provider and
# model already follow two paragraphs above. A module-level constant would make the
# override depend on import order and force tests to reload the module, which
# silently breaks every other module holding a reference to it.
_DEFAULT_AUTHORING_THINKING = "medium"


def resolved_authoring_thinking() -> str:
    """Thinking level for the authoring role, resolved now."""

    configured = os.environ.get("LATTICE_AUTHORING_THINKING", "").strip().lower()
    return configured or _DEFAULT_AUTHORING_THINKING


def resolved_authoring_provider() -> str:
    """Return the provider serving the code-authoring role."""

    configured = os.environ.get("LATTICE_AUTHORING_PROVIDER", "").strip().lower()
    if configured:
        if configured not in ("gemini", "cerebras"):
            raise ValueError(
                "LATTICE_AUTHORING_PROVIDER must be gemini or cerebras; "
                f"got {configured!r}"
            )
        return configured
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    return "cerebras"


def authoring_model_id_for_text_tier() -> str | None:
    """The authoring model id, but only where a text tier can actually run it.

    A model id is meaningless outside its provider. Measured while wiring this:
    with `LATTICE_TEXT_PROVIDER=zai` and no `LATTICE_AUTHORING_MODEL` set,
    `authoring_model_id()` falls back to the Cerebras default `gpt-oss-120b`, and
    handing that to a ZAI client produces a client claiming to run a model that
    provider has never heard of. The receipts would then record a model id that
    never ran, which is worse than the routing defect this override exists to fix.

    So the override applies only when it is an explicit instruction -- the variable
    is actually set -- and only when the authoring role and the text tier resolve to
    the same provider. Otherwise the tier keeps its own model and nothing is
    silently substituted.
    """

    if not os.environ.get("LATTICE_AUTHORING_MODEL", "").strip():
        return None
    if resolved_authoring_provider() != resolved_text_provider():
        return None
    return authoring_model_id()


def authoring_model_id() -> str:
    """Return the authoring model id, resolved at call time."""

    configured = os.environ.get("LATTICE_AUTHORING_MODEL", "").strip()
    if configured:
        return configured
    if resolved_authoring_provider() == "gemini":
        return gemini_text_model_id()
    return "gpt-oss-120b"


# Backwards-compatible module attribute. Prefer authoring_model_id().
AUTHORING_MODEL_ID = os.environ.get("LATTICE_AUTHORING_MODEL", "gpt-oss-120b")
MODEL_ROLES = {
    "code_authoring": {
        "model_id": AUTHORING_MODEL_ID,
        "provider": "cerebras",
    },
    "orchestration_vision": {
        "model_id": VISION_MODEL_ID,
        "provider": "zai",
    },
}

ROUTES: dict[str, list[str]] = {
    "requirements_extraction": ["cheap", "mid"],
    "research_summary": ["cheap"],
    "layout_proposal": ["mid", "strong"],
    "planning": ["mid", "strong"],
    "allocation": ["mid", "strong"],
    "placement": ["mid", "strong"],
    "cad_generation": ["mid", "strong"],
    "cad_authoring": ["mid"],
    "cad_repair": ["mid", "mid", "strong"],
    "bom_cleanup": ["cheap"],
    "design_review": ["strong"],
}

# Which tasks take the authoring model, and HOW MUCH of the authoring role they take.
#
# WHY THIS EXISTS
# `model_for` tested `task == "cad_authoring"` directly, so LATTICE_AUTHORING_MODEL
# and LATTICE_AUTHORING_PROVIDER reached exactly one task. Measured 2026-08-01 over
# the 8,876-row durable receipt log, that task is FOUR calls and $0.0013 of $307.04
# lifetime spend. The path that actually writes geometry is
# `generation_loop/engine.py:462`, which asks for `cad_generation` and so took tier
# `mid`. Every authoring setting had been pointed at a dead branch, silently: there
# is no error when a knob turns nothing.
#
# WHY TWO TABLES AND NOT ONE
# Routing `cad_generation` through the whole authoring role was tried first and is
# wrong. The role deliberately never degrades to MockModel -- a silently mocked CAD
# author is the same defect class as the silent provider fallback this project has
# already been bitten by -- so inheriting it also made `cad_generation` demand a
# provider key. Measured: 15 previously-green model-router tests failed with
# MissingCerebrasKeyError, because they use `cad_generation` as an ordinary routed
# task in a keyless environment and that keyless-fallback coverage is worth keeping.
#
# The two are separate facts. One is "which client writes this", the other is "which
# model id does the tier's client use". Naming them separately is what makes the
# difference visible instead of surprising.
#
# `cad_repair` is deliberately in neither. ROUTES already escalates it
# ["mid", "mid", "strong"], so a repair that keeps failing reaches for a stronger
# model than the one that wrote the source; pinning it to the authoring model would
# delete that escalation.

# Takes the authoring CLIENT entire: its provider, its model, and its refusal to
# fall back. Nothing else may join this without accepting all three.
AUTHORING_ROLE_TASKS: frozenset[str] = frozenset({"cad_authoring"})

# Keeps the tier's provider and its keyless fallback, and only swaps the model id.
# This is the seam that reaches the real geometry-writing path.
AUTHORING_MODEL_TASKS: frozenset[str] = frozenset({"cad_generation"})

# Read-only tuple compatibility view.  The authoritative values live in the
# immutable, effective-dated registry in ``model_router.pricing``.
PRICES = PriceTupleView(DEFAULT_PRICE_REGISTRY, LEGACY_ROUTER_PRICE_VERSION)


class BudgetExceeded(RuntimeError):
    """A call was refused before provider invocation."""


class InvalidModelUsage(RuntimeError):
    """Provider usage metadata violated the reserved request bounds."""


class ToolTurnError(ValueError):
    """A provider tool-turn response violated the governed protocol."""


@dataclass(frozen=True)
class ProviderToolCall:
    """One fully assembled, schema-ready provider tool invocation."""

    call_id: str
    tool_id: str
    arguments: dict[str, Any]
    idempotency_key: str


@dataclass(frozen=True)
class ProviderToolTurn:
    """Structured provider response for a single governed model turn."""

    content: str
    tool_calls: tuple[ProviderToolCall, ...]
    input_tokens: int
    output_tokens: int


class ToolTurnModel(Protocol):
    """Provider capability used only through :meth:`Router.call_tool_turn`."""

    model_id: str

    def complete_turn(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int
    ) -> ProviderToolTurn | dict[str, Any]:
        """Return a structured assistant response and bounded usage metadata."""


class Ledger:
    """Compatibility facade over the authoritative durable budget state."""

    def __init__(
        self,
        cap_usd: float | None = None,
        spent_usd: float = 0.0,
        calls: list[dict[str, Any]] | None = None,
        *,
        path: str | Path | None = None,
    ) -> None:
        self.cap_usd = (
            float(os.environ.get("LATTICE_MAX_RUN_COST_USD", 50.0))
            if cap_usd is None
            else cap_usd
        )
        self.path = default_ledger_path() if path is None else Path(path).expanduser()
        self.calls = list(calls or [])
        self._budget = DurableBudget(
            self.path, self.cap_usd, initial_spent_usd=spent_usd
        )
        # Preserve the legacy run-local reporting contract while decisions use
        # total_spent_usd plus durable reservations across every process.
        self._session_spent_usd = spent_usd

    @property
    def spent_usd(self) -> float:
        return self._session_spent_usd

    @property
    def total_spent_usd(self) -> float:
        return float(self._budget.snapshot()["spent_usd"])

    @property
    def reserved_usd(self) -> float:
        return float(self._budget.snapshot()["reserved_usd"])

    def check(self, est_usd: float) -> None:
        self._budget.check(est_usd)

    def reserve(self, task: str, tier: str, est_usd: float) -> Reservation:
        return self._budget.reserve(task, tier, est_usd)

    def settle(
        self,
        reservation: Reservation,
        *,
        task: str,
        tier: str,
        in_tok: int,
        out_tok: int,
        model_id: str | None = None,
        cache_read_tokens: int | None = None,
    ) -> float:
        # Defaults to None so a caller that does not know its model keeps the previous
        # conservative tier price rather than silently acquiring a cheaper one.
        cost = _token_cost(
            tier,
            in_tok,
            out_tok,
            model_id=model_id,
            cache_read_tokens=cache_read_tokens,
        )
        self._budget.settle(reservation, cost)
        self._session_spent_usd += cost
        self.calls.append(
            {
                "task": task,
                "tier": tier,
                "model_id": model_id,
                "in": in_tok,
                "out": out_tok,
                "usd": round(cost, 6),
            }
        )
        return cost

    def consume(self, reservation: Reservation) -> None:
        self._budget.consume(reservation)
        self._session_spent_usd += reservation.reserved_usd

    def cancel(self, reservation: Reservation) -> None:
        self._budget.cancel(reservation)

    def settle_external(
        self,
        reservation: Reservation,
        *,
        task: str,
        request_bytes: int,
        response_bytes: int,
    ) -> None:
        """Settle a byte-accounted provider call with no invented token price."""

        self._budget.settle(reservation, 0.0)
        self.calls.append(
            {
                "task": task,
                "tier": "external",
                "usage_unit": "bytes",
                "request_bytes": request_bytes,
                "response_bytes": response_bytes,
                "usd": 0.0,
            }
        )

    def record(
        self,
        task: str,
        tier: str,
        in_tok: int,
        out_tok: int,
        model_id: str | None = None,
    ) -> float:
        """Atomically record a known call for legacy callers."""

        cost = _token_cost(tier, in_tok, out_tok, model_id=model_id)
        reservation = self.reserve(task, tier, cost)
        return self.settle(
            reservation,
            task=task,
            tier=tier,
            in_tok=in_tok,
            out_tok=out_tok,
            model_id=model_id,
        )


class Model(Protocol):
    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        """Return ``(text, input_tokens, output_tokens)``."""


class BoundedModel(Protocol):
    """Versioned cancellation/deadline capability for governed calls."""

    bounded_completion_version: int

    def complete_bounded(
        self,
        prompt: str,
        max_tokens: int,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        """Return usage only after quiescing within the stop domain."""


class BoundedMultimodalModel(Protocol):
    """Versioned image capability used by governed verification calls."""

    model_id: str
    bounded_multimodal_completion_version: int

    def complete_multimodal_bounded(
        self,
        prompt: str,
        images: list[tuple[str, str, bytes]],
        max_tokens: int,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        """Return usage after one provider attempt quiesces."""


class MockModel:
    """Deterministic stand-in when no provider key is configured."""

    provider_id = "mock"
    model_id = "mock"

    def __init__(self, canned: str = "MOCK_OUTPUT"):
        self.canned = canned

    def complete(self, prompt: str, max_tokens: int = 1024) -> tuple[str, int, int]:
        return self.canned, max(1, len(prompt) // 4), max(1, len(self.canned) // 4)

    @property
    def bounded_completion_version(self) -> int:
        return 1

    def complete_bounded(
        self,
        prompt: str,
        max_tokens: int = 1024,
        *,
        cancel: Any,
        deadline: float,
    ) -> tuple[str, int, int]:
        if _is_cancelled(cancel):
            raise TimeoutError("model call was canceled")
        if time.monotonic() >= deadline:
            raise TimeoutError("model call exceeded its absolute deadline")
        return self.complete(prompt, max_tokens)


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


def _token_cost(
    tier: str,
    in_tok: int,
    out_tok: int,
    *,
    model_id: str | None = None,
    cache_read_tokens: int | None = None,
) -> float:
    """Price a call at its model's published rate, or at the tier rate if unknown.

    The tier rate is a ceiling standing in for every model that might serve a tier, so
    charging it to a model whose real price is published overstates spend -- measured at
    exactly 2.00x for Gemini 3.6 Flash on `mid`. Since `committed = spent + reservations`
    gates the budget, that overstatement refuses work that the cap would otherwise allow.

    An unregistered model keeps the tier rate. That direction is deliberate: falling back
    to a conservative ceiling can only ever over-reserve, while inventing a rate for an
    unknown model would under-charge the durable ledger and blow the real cap silently.
    """

    rate_id = published_model_rate_id(model_id)
    if cache_read_tokens in (None, 0):
        # Preserve the historical arithmetic byte-for-byte when the provider did
        # not report a cache count or explicitly reported no cache reads.
        version = LEGACY_ROUTER_PRICE_VERSION if rate_id is None else PUBLISHED_MODEL_PRICE_VERSION
        return float(
            DEFAULT_PRICE_REGISTRY.unrounded_estimate(
                version=version,
                rate_id=tier if rate_id is None else rate_id,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        )
    if rate_id is None:
        raise ValueError("cache-read usage requires a published model rate")
    return float(
        DEFAULT_PRICE_REGISTRY.unrounded_estimate(
            version=PUBLISHED_MODEL_CACHE_PRICE_VERSION,
            rate_id=rate_id,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cache_read_tokens=cache_read_tokens,
        )
    )


def _reservation_cost(
    tier: str, prompt: str, max_tokens: int, *, model_id: str | None = None
) -> float:
    # A UTF-8 byte is a conservative upper bound for provider prompt tokens;
    # max_tokens already bounds completion usage.
    input_upper_bound = max(1, len(prompt.encode("utf-8")))
    return _token_cost(tier, input_upper_bound, max_tokens, model_id=model_id)


def _validate_multimodal_images(
    images: Any,
) -> list[tuple[str, str, bytes]]:
    """Mirror the direct Z.AI client's public image admission contract."""

    if not isinstance(images, list) or not 1 <= len(images) <= _MAX_MULTIMODAL_IMAGES:
        raise ValueError("images must contain between 1 and 7 labeled images")
    total_bytes = 0
    labels: set[str] = set()
    validated: list[tuple[str, str, bytes]] = []
    for item in images:
        if not isinstance(item, tuple) or len(item) != 3:
            raise ValueError("each image must be a label, media type, and bytes tuple")
        label, media_type, payload = item
        if (
            not isinstance(label, str)
            or not label
            or label in labels
            or len(label.encode("utf-8")) > 64
        ):
            raise ValueError("image label is invalid or duplicated")
        if media_type not in {"image/png", "image/jpeg"}:
            raise ValueError("image media type must be PNG or JPEG")
        if (
            not isinstance(payload, bytes)
            or not payload
            or len(payload) > _MAX_MULTIMODAL_IMAGE_BYTES
        ):
            raise ValueError("image bytes exceed the per-image bound")
        total_bytes += len(payload)
        if total_bytes > _MAX_MULTIMODAL_TOTAL_BYTES:
            raise ValueError("image bytes exceed the request bound")
        labels.add(label)
        validated.append((label, media_type, payload))
    return validated


def _multimodal_input_upper_bound(
    prompt: str,
    images: list[tuple[str, str, bytes]],
) -> int:
    """Bound chargeable input by the maximum encoded request size.

    JSON escaping can expand a UTF-8 byte to six ASCII bytes. Base64 has an
    exact four-byte quantum. The fixed allowance covers the system message and
    request structure, yielding a conservative finite reservation without
    persisting image contents.
    """

    encoded = _MULTIMODAL_REQUEST_OVERHEAD_BYTES + 6 * len(prompt.encode("utf-8"))
    for label, _media_type, payload in images:
        encoded += 6 * len(label.encode("utf-8"))
        encoded += 4 * ((len(payload) + 2) // 3)
    return max(1, encoded)


def _model_label(model: Model) -> str:
    value = getattr(model, "model_id", type(model).__name__)
    label = str(value).replace("\n", " ").replace("\r", " ")
    return label[:160]


def _receipt_identifier(value: object, *, prefix: str) -> str:
    text = str(value)
    if _RECEIPT_IDENTIFIER.fullmatch(text) is not None:
        return text
    return f"{prefix}:{sha256_digest(text)[:32]}"


def _receipt_timestamp(value: datetime | None = None) -> str:
    moment = value or datetime.now(UTC)
    canonical = moment.astimezone(UTC).isoformat(
        timespec="microseconds" if moment.microsecond else "seconds"
    )
    return canonical.replace("+00:00", "Z")


def _request_body_sha256(request: dict[str, Any]) -> str:
    body = request.get("body")
    if isinstance(body, str):
        return sha256_digest(body)
    if isinstance(body, bytes):
        return sha256_digest(body)
    public_request = {key: value for key, value in request.items() if key != "headers"}
    encoded = json.dumps(
        public_request,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return sha256_digest(encoded)


def _response_sha256(value: object) -> str:
    def bounded_default(item: object) -> dict[str, object]:
        if isinstance(item, bytes):
            return {
                "type": "bytes",
                "size": len(item),
                "sha256": sha256_digest(item),
            }
        try:
            rendered = repr(item)
        except Exception:
            rendered = "<unrepresentable>"
        return {
            "type": f"{type(item).__module__}.{type(item).__qualname__}",
            "representation_sha256": sha256_digest(rendered),
        }

    try:
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            default=bounded_default,
        )
    except (TypeError, ValueError):
        try:
            rendered = repr(value)
        except Exception:
            rendered = "<unrepresentable>"
        encoded = json.dumps(
            {
                "type": f"{type(value).__module__}.{type(value).__qualname__}",
                "representation_sha256": sha256_digest(rendered),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    return sha256_digest(encoded)


def _openai_usage(value: object) -> ProviderUsage:
    if not isinstance(value, dict):
        return ProviderUsage.incomplete("provider_omitted")
    usage = value.get("usage")
    if isinstance(usage, dict):
        input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
        output_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
        cache_read_tokens = usage.get("cache_read_tokens")
        cache_write_tokens = usage.get("cache_write_tokens")
    else:
        usage = value.get("usageMetadata")
        if not isinstance(usage, dict):
            return ProviderUsage.incomplete("provider_omitted")
        input_tokens = usage.get("promptTokenCount")
        output_tokens = sum(
            usage.get(key, 0)
            for key in ("candidatesTokenCount", "thoughtsTokenCount", "toolUsePromptTokenCount")
            if isinstance(usage.get(key, 0), int) and not isinstance(usage.get(key, 0), bool)
        )
        cache_read_tokens = usage.get("cachedContentTokenCount")
        cache_write_tokens = None

    counts = (input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)
    if (
        any(
            item is not None
            and (isinstance(item, bool) or not isinstance(item, int) or item < 0)
            for item in counts
        )
        or input_tokens is None
        or output_tokens is None
        or (
            cache_read_tokens is not None
            and isinstance(input_tokens, int)
            and cache_read_tokens > input_tokens
        )
    ):
        return ProviderUsage.incomplete("provider_omitted")
    return ProviderUsage.reported(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )


def normalize_completion(value: object) -> tuple[str, int, int, int | None]:
    """Normalize a provider's three- or four-field completion tuple.

    The fourth field carries provider cache-read telemetry.  A three-field tuple
    leaves it absent (``None``), while an explicit fourth-field zero remains
    distinguishable in the normalized result.
    """

    if not isinstance(value, tuple) or len(value) not in (3, 4):
        raise ValueError(
            "model completion must be a 3-tuple or 4-tuple: "
            "(text, input_tokens, output_tokens[, cache_read_tokens])"
        )
    text, input_tokens, output_tokens = value[:3]
    cache_read_tokens = value[3] if len(value) == 4 else None
    if (
        not isinstance(text, str)
        or isinstance(input_tokens, bool)
        or not isinstance(input_tokens, int)
        or input_tokens < 0
        or isinstance(output_tokens, bool)
        or not isinstance(output_tokens, int)
        or output_tokens < 0
        or (
            cache_read_tokens is not None
            and (
                isinstance(cache_read_tokens, bool)
                or not isinstance(cache_read_tokens, int)
                or cache_read_tokens < 0
                or cache_read_tokens > input_tokens
            )
        )
    ):
        raise ValueError(
            "model completion tuple contains invalid token usage metadata"
        )
    return text, input_tokens, output_tokens, cache_read_tokens


def _tuple_usage(value: object) -> ProviderUsage:
    try:
        _text, input_tokens, output_tokens, cache_read_tokens = normalize_completion(value)
    except ValueError:
        return ProviderUsage.incomplete("provider_omitted")
    return ProviderUsage.reported(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
    )


def _tool_turn_usage(value: object) -> ProviderUsage:
    if isinstance(value, ProviderToolTurn):
        return _tuple_usage((value.content, value.input_tokens, value.output_tokens))
    return _openai_usage(value)


@dataclass
class _ProviderReceiptScope:
    receipts: InvocationReceiptLedger
    budget: Ledger
    task: str
    tier: str
    rate_id: str
    price_table_version: str
    program_id: str
    turn_id: str
    prompt_sha256: str
    schema_sha256: str
    tool_sha256: str
    reservation_bound_usd: float
    active_reservation: Reservation | None
    lineages: dict[str, tuple[int, str | None]] = field(default_factory=dict)

    def _ensure_reservation(self) -> Reservation:
        if self.active_reservation is None:
            self.active_reservation = self.budget.reserve(
                self.task,
                self.tier,
                self.reservation_bound_usd,
            )
        return self.active_reservation

    def _deadline_at(
        self,
        deadline: float | None,
        monotonic: Callable[[], float],
        started: datetime,
    ) -> str | None:
        if deadline is None:
            return None
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None
        latest = datetime.max.replace(tzinfo=UTC)
        bounded_remaining = min(remaining, (latest - started).total_seconds())
        return _receipt_timestamp(started + timedelta(seconds=bounded_remaining))

    def _settlement(
        self,
        *,
        call_id: str,
        outcome: str,
        usage: ProviderUsage,
        response_sha256: str | None,
        error_type: str | None,
        cancellation: CancellationFacts,
        settled_at: str,
    ) -> InvocationSettlement:
        return InvocationSettlement(
            call_id=call_id,
            settled_at=settled_at,
            outcome=outcome,
            usage=usage,
            response_sha256=response_sha256,
            provider_billing=ProviderBillingFacts.unavailable(
                "provider_did_not_report"
            ),
            price_table_version=self.price_table_version,
            rate_id=self.rate_id,
            cancellation=cancellation,
            error_type=error_type,
        )

    def invoke(
        self,
        *,
        provider_id: str,
        model_id: str,
        request_sha256: str,
        invoke: Callable[[], _T],
        usage_from_result: Callable[[object], ProviderUsage],
        cancel: Any = None,
        deadline: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> _T:
        reservation = self._ensure_reservation()
        call_id = reservation.reservation_id
        attempt, retry_parent_call_id = self.lineages.get(
            request_sha256,
            (0, None),
        )
        started = datetime.now(UTC)
        started_at = _receipt_timestamp(started)
        deadline_at = self._deadline_at(deadline, monotonic, started)
        rate = self.receipts.price_registry.rate(self.price_table_version, self.rate_id)
        subsystem = _receipt_identifier(
            f"{provider_id}/{model_id}",
            prefix="provider",
        )
        self.receipts.start(
            InvocationStart(
                program_id=self.program_id,
                turn_id=self.turn_id,
                phase=_receipt_identifier(self.task, prefix="phase"),
                subsystem=subsystem,
                attempt=attempt,
                call_id=call_id,
                idempotency_key=call_id,
                retry_parent_call_id=retry_parent_call_id,
                provider_id=rate.provider_id,
                model_id=rate.model_id,
                prompt_sha256=request_sha256,
                schema_sha256=self.schema_sha256,
                tool_sha256=self.tool_sha256,
                deadline_at=deadline_at,
                cancellation_supported=cancel is not None,
                started_at=started_at,
            )
        )
        try:
            result = invoke()
        except BaseException as exc:
            settled = datetime.now(UTC)
            settled_at = _receipt_timestamp(settled)
            if _is_cancelled(cancel):
                outcome = "cancelled"
                usage = ProviderUsage.incomplete("cancelled_before_usage")
                cancellation = CancellationFacts(
                    requested_at=settled_at,
                    acknowledged_at=settled_at,
                )
                error_type = None
            elif deadline is not None and monotonic() >= deadline:
                outcome = "deadline_exceeded"
                usage = ProviderUsage.incomplete("deadline_before_usage")
                cancellation = CancellationFacts()
                error_type = None
                if deadline_at is not None:
                    deadline_value = datetime.fromisoformat(
                        deadline_at[:-1] + "+00:00"
                    )
                    if settled < deadline_value:
                        settled_at = _receipt_timestamp(deadline_value)
            else:
                outcome = "failed"
                usage = ProviderUsage.incomplete("provider_error_before_usage")
                cancellation = CancellationFacts()
                error_type = _receipt_identifier(
                    type(exc).__name__,
                    prefix="error",
                )
            self.receipts.settle(
                self._settlement(
                    call_id=call_id,
                    outcome=outcome,
                    usage=usage,
                    response_sha256=None,
                    error_type=error_type,
                    cancellation=cancellation,
                    settled_at=settled_at,
                )
            )
            self.budget.consume(reservation)
            self.active_reservation = None
            self.lineages[request_sha256] = (attempt + 1, call_id)
            raise
        usage = usage_from_result(result)
        self.receipts.settle(
            self._settlement(
                call_id=call_id,
                outcome="succeeded",
                usage=usage,
                response_sha256=_response_sha256(result),
                error_type=None,
                cancellation=CancellationFacts(),
                settled_at=_receipt_timestamp(),
            )
        )
        self.lineages[request_sha256] = (attempt + 1, call_id)
        return result

    def consume_active(self) -> None:
        if self.active_reservation is None:
            return
        self.budget.consume(self.active_reservation)
        self.active_reservation = None

    def settle_active(
        self,
        *,
        task: str,
        tier: str,
        in_tok: int,
        out_tok: int,
        model_id: str | None = None,
        cache_read_tokens: int | None = None,
    ) -> float:
        # This is the path that charges the DURABLE ledger; the caller's own
        # `_token_cost` result only feeds the audit record. Both must price the call
        # the same way, so the model has to reach here too -- otherwise the receipt
        # reports one number and the budget is debited another.
        if self.active_reservation is None:
            raise RuntimeError("provider call has no active budget reservation")
        reservation = self.active_reservation
        cost = self.budget.settle(
            reservation,
            task=task,
            tier=tier,
            in_tok=in_tok,
            out_tok=out_tok,
            model_id=model_id,
            cache_read_tokens=cache_read_tokens,
        )
        self.active_reservation = None
        return cost

    def settle_external_active(
        self,
        *,
        task: str,
        request_bytes: int,
        response_bytes: int,
    ) -> None:
        if self.active_reservation is None:
            raise RuntimeError("provider call has no active budget reservation")
        reservation = self.active_reservation
        self.budget.settle_external(
            reservation,
            task=task,
            request_bytes=request_bytes,
            response_bytes=response_bytes,
        )
        self.active_reservation = None


_ACTIVE_RECEIPT_SCOPE: contextvars.ContextVar[_ProviderReceiptScope | None] = (
    contextvars.ContextVar("model_router_active_receipt_scope", default=None)
)


@contextmanager
def _activate_receipt_scope(scope: _ProviderReceiptScope) -> Iterator[None]:
    token = _ACTIVE_RECEIPT_SCOPE.set(scope)
    try:
        yield
    finally:
        _ACTIVE_RECEIPT_SCOPE.reset(token)


def record_provider_attempt(
    *,
    provider_id: str,
    model_id: str,
    request: dict[str, Any],
    invoke: Callable[[], _T],
    cancel: Any = None,
    deadline: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> _T:
    """Record one exact transport attempt when called inside a Router boundary."""

    scope = _ACTIVE_RECEIPT_SCOPE.get()
    if scope is None:
        return invoke()
    return scope.invoke(
        provider_id=provider_id,
        model_id=model_id,
        request_sha256=_request_body_sha256(request),
        invoke=invoke,
        usage_from_result=_openai_usage,
        cancel=cancel,
        deadline=deadline,
        monotonic=monotonic,
    )


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ToolTurnError("tool-turn payload must be strict JSON") from exc


def _strict_text(value: Any, field: str, *, limit: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ToolTurnError(f"tool-turn {field} must be bounded non-empty text")
    return value


def _validate_tool_request(
    messages: Any, tools: Any, allowed_tool_ids: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate the transport-neutral request before a provider can see it."""

    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        raise ToolTurnError("tool-turn messages must be a bounded non-empty list")
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            raise ToolTurnError("tool-turn message has an invalid schema")
        if message["role"] not in {"system", "user", "assistant", "tool"}:
            raise ToolTurnError("tool-turn message role is invalid")
        if not isinstance(message.get("content", ""), str):
            raise ToolTurnError("tool-turn message content must be text")
    if not isinstance(tools, list) or len(tools) > 64:
        raise ToolTurnError("tool-turn descriptors must be a bounded list")
    seen: set[str] = set()
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) != {"id", "description", "parameters"}:
            raise ToolTurnError("tool-turn descriptor has an invalid schema")
        tool_id = _strict_text(tool.get("id"), "descriptor ID")
        _strict_text(tool.get("description"), "descriptor description", limit=2_000)
        if not isinstance(tool.get("parameters"), dict):
            raise ToolTurnError("tool-turn descriptor parameters must be an object")
        if tool_id in seen:
            raise ToolTurnError("tool-turn descriptors contain duplicate IDs")
        seen.add(tool_id)
    if seen != allowed_tool_ids:
        raise ToolTurnError("tool-turn descriptors do not match allowed tool IDs")
    return messages, tools


def _assemble_fragments(fragments: Any) -> list[dict[str, Any]]:
    """Assemble provider streaming fragments into ordinary tool-call mappings.

    Fragments are intentionally a small transport-neutral contract.  A first
    fragment supplies ``index``, ``call_id`` and ``tool_id``; subsequent fragments
    use the same index and append ``arguments_fragment``.  This keeps streamed
    JSON out of the runtime until it is complete and parseable.
    """

    if not isinstance(fragments, list) or len(fragments) > 64:
        raise ToolTurnError("tool-turn fragments must be a bounded list")
    partial: dict[int, dict[str, Any]] = {}
    for fragment in fragments:
        if not isinstance(fragment, dict) or set(fragment) - {
            "index", "call_id", "tool_id", "arguments_fragment", "idempotency_key"
        }:
            raise ToolTurnError("tool-turn fragment has an invalid schema")
        index = fragment.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index >= 64:
            raise ToolTurnError("tool-turn fragment index is invalid")
        item = partial.setdefault(index, {"arguments": ""})
        for key in ("call_id", "tool_id", "idempotency_key"):
            if key in fragment:
                value = _strict_text(fragment[key], key)
                previous = item.get(key)
                if previous is not None and previous != value:
                    raise ToolTurnError(f"tool-turn fragment changed {key}")
                item[key] = value
        chunk = fragment.get("arguments_fragment", "")
        if not isinstance(chunk, str) or len(item["arguments"]) + len(chunk) > 65_536:
            raise ToolTurnError("tool-turn arguments fragment is invalid or too large")
        item["arguments"] += chunk
    return [partial[index] for index in sorted(partial)]


def _normalise_tool_turn(value: ProviderToolTurn | dict[str, Any]) -> ProviderToolTurn:
    if isinstance(value, ProviderToolTurn):
        return _normalise_tool_turn(
            {
                "content": value.content,
                "tool_calls": [
                    {
                        "call_id": call.call_id,
                        "tool_id": call.tool_id,
                        "arguments": call.arguments,
                        "idempotency_key": call.idempotency_key,
                    }
                    for call in value.tool_calls
                ],
                "usage": {
                    "input_tokens": value.input_tokens,
                    "output_tokens": value.output_tokens,
                },
            }
        )
    if not isinstance(value, dict) or set(value) - {
        "content", "tool_calls", "fragments", "usage"
    }:
        raise ToolTurnError("provider returned an invalid tool-turn envelope")
    content = value.get("content", "")
    if not isinstance(content, str) or len(content) > 65_536:
        raise ToolTurnError("provider returned invalid tool-turn content")
    raw_calls = value.get("tool_calls", [])
    fragments = value.get("fragments")
    if fragments is not None:
        if raw_calls:
            raise ToolTurnError("provider cannot mix complete calls and fragments")
        raw_calls = _assemble_fragments(fragments)
    if not isinstance(raw_calls, list) or len(raw_calls) > 64:
        raise ToolTurnError("provider returned invalid tool calls")
    calls: list[ProviderToolCall] = []
    for raw in raw_calls:
        if not isinstance(raw, dict) or set(raw) - {
            "call_id", "tool_id", "arguments", "idempotency_key"
        }:
            raise ToolTurnError("provider tool call has an invalid schema")
        call_id = _strict_text(raw.get("call_id"), "call_id")
        tool_id = _strict_text(raw.get("tool_id"), "tool_id")
        key = raw.get("idempotency_key", call_id)
        idempotency_key = _strict_text(key, "idempotency_key")
        encoded_arguments = raw.get("arguments")
        if isinstance(encoded_arguments, str):
            if len(encoded_arguments) > 65_536:
                raise ToolTurnError("provider tool arguments are too large")
            try:
                arguments = json.loads(encoded_arguments)
            except json.JSONDecodeError as exc:
                raise ToolTurnError("provider tool arguments are malformed JSON") from exc
        else:
            arguments = encoded_arguments
        if not isinstance(arguments, dict):
            raise ToolTurnError("provider tool arguments must be a JSON object")
        _canonical_json(arguments)
        calls.append(ProviderToolCall(call_id, tool_id, arguments, idempotency_key))
    usage = value.get("usage")
    if not isinstance(usage, dict) or set(usage) - {"input_tokens", "output_tokens"}:
        raise ToolTurnError("provider tool-turn usage is invalid")
    return ProviderToolTurn(
        content=content,
        tool_calls=tuple(calls),
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
    )


def _validate_tool_turn_inputs(
    messages: Any,
    tools: Any,
    allowed_tool_ids: set[str],
) -> str:
    if not isinstance(messages, list) or not 1 <= len(messages) <= 128:
        raise ToolTurnError("tool-turn messages must be a bounded non-empty list")
    known_calls: set[str] = set()
    answered_calls: set[str] = set()
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("role"), str):
            raise ToolTurnError("tool-turn message has an invalid schema")
        role = message["role"]
        if role in {"system", "user"}:
            if set(message) != {"role", "content"}:
                raise ToolTurnError("system/user tool-turn message has an invalid schema")
            _strict_text(message.get("content"), "message content", limit=65_536)
        elif role == "assistant":
            if set(message) - {"role", "content", "tool_calls"}:
                raise ToolTurnError("assistant tool-turn message has an invalid schema")
            content = message.get("content", "")
            if not isinstance(content, str) or len(content) > 65_536:
                raise ToolTurnError("assistant tool-turn content is invalid")
            raw_calls = message.get("tool_calls", [])
            if not isinstance(raw_calls, list) or len(raw_calls) > 64:
                raise ToolTurnError("assistant tool calls must be a bounded list")
            for raw in raw_calls:
                if not isinstance(raw, dict) or set(raw) != {
                    "call_id",
                    "tool_id",
                    "arguments",
                }:
                    raise ToolTurnError("assistant tool call has an invalid schema")
                call_id = _strict_text(raw["call_id"], "call_id")
                tool_id = _strict_text(raw["tool_id"], "tool_id")
                if call_id in known_calls:
                    raise ToolTurnError("assistant repeated a tool call ID")
                if tool_id not in allowed_tool_ids:
                    raise ToolTurnError("assistant history references an unavailable tool")
                if not isinstance(raw["arguments"], dict):
                    raise ToolTurnError("assistant tool arguments must be an object")
                _canonical_json(raw["arguments"])
                known_calls.add(call_id)
        elif role == "tool":
            if set(message) != {"role", "tool_call_id", "content"}:
                raise ToolTurnError("tool result message has an invalid schema")
            call_id = _strict_text(message["tool_call_id"], "tool_call_id")
            if call_id not in known_calls or call_id in answered_calls:
                raise ToolTurnError("tool result is not bound to one prior call ID")
            _strict_text(message["content"], "tool result", limit=65_536)
            answered_calls.add(call_id)
        else:
            raise ToolTurnError("tool-turn message role is unsupported")
    if not isinstance(tools, list) or len(tools) > 64:
        raise ToolTurnError("tool descriptors must be a bounded list")
    descriptor_ids: list[str] = []
    for tool in tools:
        if not isinstance(tool, dict) or set(tool) != {"id", "description", "parameters"}:
            raise ToolTurnError("tool descriptor projection has an invalid schema")
        descriptor_ids.append(_strict_text(tool["id"], "descriptor id", limit=128))
        description = tool["description"]
        if not isinstance(description, str) or not description or len(description) > 2_000:
            raise ToolTurnError("tool descriptor description is invalid")
        parameters = tool["parameters"]
        if not isinstance(parameters, dict) or parameters.get("type") != "object":
            raise ToolTurnError("tool descriptor parameters must be an object schema")
        _canonical_json(parameters)
    if len(descriptor_ids) != len(set(descriptor_ids)):
        raise ToolTurnError("tool descriptor IDs must be unique")
    if set(descriptor_ids) != allowed_tool_ids:
        raise ToolTurnError("allowed tool IDs must exactly match exposed descriptors")
    return _canonical_json({"messages": messages, "tools": tools})


class Router:
    bounded_call_version = 1

    def __init__(
        self,
        ledger: Ledger | None = None,
        models: dict[str, Model] | None = None,
        audit: CallLog | None = None,
        receipts: InvocationReceiptLedger | None = None,
    ) -> None:
        self.ledger = ledger or Ledger()
        self.models = dict(models or {})
        # Which tiers the CALLER supplied, as opposed to which this router later
        # built for itself. An injected tier model is an explicit instruction about
        # which client runs, so the authoring-model override must not quietly
        # replace it; `build_text_model` documents this injection seam and
        # `production.py` uses it. The distinction is only knowable here, before
        # `self.models` starts accumulating models this router built.
        self._injected_model_keys = frozenset(models or ())
        if receipts is not None:
            self.receipts = receipts
        else:
            configured_receipts = os.environ.get(
                "LATTICE_MODEL_INVOCATION_RECEIPTS_PATH"
            )
            receipt_path = (
                Path(configured_receipts).expanduser()
                if configured_receipts
                else self.ledger.path.with_name("invocation-receipts-v1.jsonl")
            )
            self.receipts = InvocationReceiptLedger(receipt_path)
        self.program_id = _receipt_identifier(
            os.environ.get("LATTICE_PROGRAM_ID", "model-router"),
            prefix="program",
        )
        if audit is not None:
            self.audit = audit
        elif os.environ.get("LATTICE_MODEL_AUDIT_PATH"):
            self.audit = CallLog(default_audit_path())
        else:
            self.audit = CallLog(self.ledger.path.with_name("model-calls-v1.jsonl"))

    def _receipt_price_table_version(self, rate_id: str) -> str:
        registry = self.receipts.price_registry
        try:
            registry.rate(_RECEIPT_VERSION, rate_id)
        except PriceRegistryError:
            for table in registry.tables:
                if any(rate.rate_id == rate_id for rate in table.rates):
                    return table.version
            raise
        return _RECEIPT_VERSION

    def _new_receipt_scope(
        self,
        *,
        reservation: Reservation,
        task: str,
        tier: str,
        prompt_sha256: str,
        rate_id: str | None = None,
        schema_sha256: str = _RECEIPT_EMPTY_SHA256,
        tool_sha256: str = _RECEIPT_EMPTY_SHA256,
    ) -> _ProviderReceiptScope:
        bound_rate_id = rate_id or tier
        return _ProviderReceiptScope(
            receipts=self.receipts,
            budget=self.ledger,
            task=task,
            tier=tier,
            rate_id=bound_rate_id,
            price_table_version=self._receipt_price_table_version(bound_rate_id),
            program_id=self.program_id,
            turn_id=reservation.reservation_id,
            prompt_sha256=prompt_sha256,
            schema_sha256=schema_sha256,
            tool_sha256=tool_sha256,
            reservation_bound_usd=reservation.reserved_usd,
            active_reservation=reservation,
        )

    @staticmethod
    def _invoke_model_provider(
        scope: _ProviderReceiptScope,
        model: Model,
        invoke: Callable[[], _T],
        *,
        usage_from_result: Callable[[object], ProviderUsage],
        cancel: Any = None,
        deadline: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> _T:
        if getattr(model, "provider_attempt_receipts_version", None) == 1:
            with _activate_receipt_scope(scope):
                return invoke()
        return scope.invoke(
            provider_id=getattr(model, "provider_id", type(model).__name__),
            model_id=getattr(model, "model_id", type(model).__name__),
            request_sha256=scope.prompt_sha256,
            invoke=invoke,
            usage_from_result=usage_from_result,
            cancel=cancel,
            deadline=deadline,
            monotonic=monotonic,
        )

    def model_for(self, task: str, attempt: int = 0) -> tuple[str, Model]:
        chain = ROUTES[task]
        tier = chain[min(attempt, len(chain) - 1)]
        if task in AUTHORING_ROLE_TASKS:
            model = self.models.get("authoring")
            if model is None:
                model = self._build_authoring_model()
                self.models["authoring"] = model
            return tier, model
        # Cached apart from the plain tier. The override changes which model this
        # tier's client runs, so sharing the tier's cache entry would hand the
        # authoring model to every other task at that tier -- or hand this one
        # whichever model happened to be built first.
        #
        # Unless the caller injected that tier, in which case it wins: it named the
        # client to use and this is not the place to overrule it.
        overrides = task in AUTHORING_MODEL_TASKS and tier not in self._injected_model_keys
        cache_key = f"{tier}:authoring-model" if overrides else tier
        model = self.models.get(cache_key)
        if model is None:
            model = self._build_text_model(
                tier,
                model_id_override=(
                    authoring_model_id_for_text_tier() if overrides else None
                ),
            )
            self.models[cache_key] = model
        return tier, model

    def _build_authoring_model(self) -> Model:
        return build_authoring_model()

    def _build_text_model(
        self, tier: str, *, model_id_override: str | None = None
    ) -> Model:
        return build_text_model(tier, model_id_override=model_id_override)

    def vision_model(self) -> tuple[str, Model]:
        """Select the dedicated image model without a text-tier fallback."""

        tier = "vision"
        model = self.models.get(tier)
        if model is None:
            # Vision has no text-tier fallback by design: a text model silently
            # standing in for an image model would report `not_attempted` as if
            # the image had been inspected. Build it through the same provider
            # seam, but never degrade to MockModel here.
            provider = resolved_text_provider()
            model = build_vision_model()
            self.models[tier] = model
            _LOGGER.info(
                "model-router tier vision -> LIVE %s %s",
                provider,
                getattr(model, "model_id", "?"),
            )
        return tier, model

    def call_with_usage(
        self,
        task: str,
        prompt: str,
        attempt: int = 0,
        max_tokens: int = 2048,
        *,
        response_schema: Mapping[str, Any] | None = None,
    ) -> tuple[str, int, int]:
        """Enforce secret, budget, and audit boundaries around one model call.

        ``response_schema`` constrains generation to that schema when the
        selected model advertises the capability, and is ignored otherwise. It
        travels through the same reservation, audit, and receipt path as an
        unconstrained call -- schema-constrained generation must not become a
        way around the budget boundary.
        """

        return self._call_with_usage(
            task,
            prompt,
            response_schema=response_schema,
            attempt=attempt,
            max_tokens=max_tokens,
            bounded=None,
        )

    def call_with_usage_bounded(
        self,
        task: str,
        prompt: str,
        attempt: int = 0,
        max_tokens: int = 2048,
        *,
        cancel: Any,
        deadline: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> tuple[str, int, int]:
        """Govern one model call inside an absolute bounded stop domain."""

        assert_clean(prompt)
        deadline = _validate_deadline(deadline)
        if not callable(monotonic):
            raise TypeError("monotonic must be callable")
        if _is_cancelled(cancel):
            raise TimeoutError("model call was canceled before reservation")
        if monotonic() >= deadline:
            raise TimeoutError("model deadline elapsed before reservation")
        return self._call_with_usage(
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
            bounded=(cancel, deadline, monotonic),
        )

    def call_multimodal_with_usage_bounded(
        self,
        task: str,
        prompt: str,
        images: list[tuple[str, str, bytes]],
        max_tokens: int = 2048,
        *,
        cancel: Any,
        deadline: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> tuple[str, int, int]:
        """Govern one bounded vision call under the durable model budget."""

        assert_clean(prompt)
        deadline = _validate_deadline(deadline)
        if not callable(monotonic):
            raise TypeError("monotonic must be callable")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        validated_images = _validate_multimodal_images(images)
        input_upper_bound = _multimodal_input_upper_bound(prompt, validated_images)
        if _is_cancelled(cancel):
            raise TimeoutError("multimodal model call was canceled before reservation")
        if monotonic() >= deadline:
            raise TimeoutError("multimodal model deadline elapsed before reservation")

        tier, model = self.vision_model()
        complete = getattr(model, "complete_multimodal_bounded", None)
        if (
            getattr(model, "bounded_multimodal_completion_version", None) != 1
            or not callable(complete)
        ):
            raise TypeError(
                "selected vision model does not support bounded multimodal completion v1"
            )
        model_id = _model_label(model)
        reservation = self.ledger.reserve(
            task,
            tier,
            _token_cost(tier, input_upper_bound, max_tokens, model_id=model_id),
        )
        multimodal_binding = _canonical_json(
            {
                "prompt": prompt,
                "images": [
                    {
                        "label": label,
                        "media_type": media_type,
                        "sha256": sha256_digest(payload),
                    }
                    for label, media_type, payload in validated_images
                ],
            }
        )
        receipt_scope = self._new_receipt_scope(
            reservation=reservation,
            task=task,
            tier=tier,
            rate_id=published_model_rate_id(model_id),
            prompt_sha256=sha256_digest(multimodal_binding),
        )
        try:
            self.audit.record_event(
                event="started",
                call_id=reservation.reservation_id,
                task=task,
                tier=tier,
                model_id=model_id,
                prompt=prompt,
                reserved_usd=reservation.reserved_usd,
            )
        except Exception:
            self.ledger.cancel(reservation)
            raise

        try:
            if _is_cancelled(cancel):
                raise TimeoutError("multimodal model call was canceled before invocation")
            if monotonic() >= deadline:
                raise TimeoutError("multimodal model deadline elapsed before invocation")
            result = self._invoke_model_provider(
                receipt_scope,
                model,
                lambda: complete(
                    prompt,
                    validated_images,
                    max_tokens,
                    cancel=cancel,
                    deadline=deadline,
                ),
                usage_from_result=_tuple_usage,
                cancel=cancel,
                deadline=deadline,
                monotonic=monotonic,
            )
            try:
                text, in_tok, out_tok, cache_read_tok = normalize_completion(result)
            except ValueError as exc:
                raise InvalidModelUsage(
                    "vision model returned invalid or missing usage"
                ) from exc
            if _is_cancelled(cancel):
                raise TimeoutError("multimodal model call was canceled during invocation")
            if monotonic() >= deadline:
                raise TimeoutError(
                    "multimodal model call exceeded its absolute deadline"
                )
            if (
                not isinstance(text, str)
                or isinstance(in_tok, bool)
                or not isinstance(in_tok, int)
                or isinstance(out_tok, bool)
                or not isinstance(out_tok, int)
                or not 0 <= in_tok <= input_upper_bound
                or not 0 <= out_tok <= max_tokens
            ):
                raise InvalidModelUsage(
                    "vision model returned invalid or out-of-bounds usage"
                )
        except Exception as exc:
            audit_error: Exception | None = None
            try:
                self.audit.record_event(
                    event="failed",
                    call_id=reservation.reservation_id,
                    task=task,
                    tier=tier,
                    model_id=model_id,
                    prompt=prompt,
                    reserved_usd=reservation.reserved_usd,
                    error_type=type(exc).__name__,
                )
            except Exception as failure:
                audit_error = failure
            receipt_scope.consume_active()
            if audit_error is not None:
                raise audit_error from exc
            raise

        cost = _token_cost(
            tier,
            in_tok,
            out_tok,
            model_id=model_id,
            cache_read_tokens=cache_read_tok,
        )
        self.audit.record_event(
            event="succeeded",
            call_id=reservation.reservation_id,
            task=task,
            tier=tier,
            model_id=model_id,
            prompt=prompt,
            output=text,
            reserved_usd=reservation.reserved_usd,
            in_tok=in_tok,
            out_tok=out_tok,
            usd=cost,
        )
        receipt_scope.settle_active(
            task=task,
            tier=tier,
            in_tok=in_tok,
            out_tok=out_tok,
            model_id=model_id,
            cache_read_tokens=cache_read_tok,
        )
        return text, in_tok, out_tok

    def _call_with_usage(
        self,
        task: str,
        prompt: str,
        *,
        response_schema: Mapping[str, Any] | None = None,
        attempt: int,
        max_tokens: int,
        bounded: tuple[Any, float, Callable[[], float]] | None,
    ) -> tuple[str, int, int]:
        """Shared budget/audit transaction for bounded and legacy calls."""

        assert_clean(prompt)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        tier, model = self.model_for(task, attempt)
        structured_invoke: Callable[[], tuple[str, int, int]] | None = None
        if response_schema is not None:
            candidate = getattr(model, "complete_structured", None)
            if getattr(model, "structured_output_version", None) == 1 and callable(candidate):
                schema = response_schema

                def structured_invoke() -> tuple[str, int, int]:
                    return candidate(prompt, schema, max_tokens)

        complete_bounded: Callable[..., tuple[str, int, int]] | None = None
        if bounded is not None:
            complete_bounded = getattr(model, "complete_bounded", None)
            if (
                getattr(model, "bounded_completion_version", None) != 1
                or not callable(complete_bounded)
            ):
                raise TypeError("selected model does not support bounded completion v1")
        model_id = _model_label(model)
        input_upper_bound = max(1, len(prompt.encode("utf-8")))
        reservation = self.ledger.reserve(
            task, tier, _reservation_cost(tier, prompt, max_tokens, model_id=model_id)
        )
        receipt_scope = self._new_receipt_scope(
            reservation=reservation,
            task=task,
            tier=tier,
            rate_id=published_model_rate_id(model_id),
            prompt_sha256=sha256_digest(prompt),
        )
        try:
            self.audit.record_event(
                event="started",
                call_id=reservation.reservation_id,
                task=task,
                tier=tier,
                model_id=model_id,
                prompt=prompt,
                reserved_usd=reservation.reserved_usd,
            )
        except Exception:
            self.ledger.cancel(reservation)
            raise

        try:
            if bounded is None:
                invoke = structured_invoke or (lambda: model.complete(prompt, max_tokens))
                result = self._invoke_model_provider(
                    receipt_scope,
                    model,
                    invoke,
                    usage_from_result=_tuple_usage,
                )
                try:
                    text, in_tok, out_tok, cache_read_tok = normalize_completion(result)
                except ValueError as exc:
                    raise InvalidModelUsage(
                        "model returned invalid or missing usage"
                    ) from exc
            else:
                cancel, deadline, monotonic = bounded
                if _is_cancelled(cancel):
                    raise TimeoutError("model call was canceled before invocation")
                if monotonic() >= deadline:
                    raise TimeoutError("model deadline elapsed before invocation")
                assert complete_bounded is not None
                result = self._invoke_model_provider(
                    receipt_scope,
                    model,
                    lambda: complete_bounded(
                        prompt,
                        max_tokens,
                        cancel=cancel,
                        deadline=deadline,
                    ),
                    usage_from_result=_tuple_usage,
                    cancel=cancel,
                    deadline=deadline,
                    monotonic=monotonic,
                )
                try:
                    text, in_tok, out_tok, cache_read_tok = normalize_completion(result)
                except ValueError as exc:
                    raise InvalidModelUsage(
                        "model returned invalid or missing usage"
                    ) from exc
                if _is_cancelled(cancel):
                    raise TimeoutError("model call was canceled during invocation")
                if monotonic() >= deadline:
                    raise TimeoutError("model call exceeded its absolute deadline")
            if (
                not isinstance(text, str)
                or isinstance(in_tok, bool)
                or not isinstance(in_tok, int)
                or isinstance(out_tok, bool)
                or not isinstance(out_tok, int)
                or not 0 <= in_tok <= input_upper_bound
                or not 0 <= out_tok <= max_tokens
            ):
                raise InvalidModelUsage("model returned invalid or out-of-bounds usage")
        except Exception as exc:
            audit_error: Exception | None = None
            try:
                self.audit.record_event(
                    event="failed",
                    call_id=reservation.reservation_id,
                    task=task,
                    tier=tier,
                    model_id=model_id,
                    prompt=prompt,
                    reserved_usd=reservation.reserved_usd,
                    error_type=type(exc).__name__,
                )
            except Exception as failure:
                audit_error = failure
            receipt_scope.consume_active()
            if audit_error is not None:
                raise audit_error from exc
            raise

        cost = _token_cost(
            tier,
            in_tok,
            out_tok,
            model_id=model_id,
            cache_read_tokens=cache_read_tok,
        )
        self.audit.record_event(
            event="succeeded",
            call_id=reservation.reservation_id,
            task=task,
            tier=tier,
            model_id=model_id,
            prompt=prompt,
            output=text,
            reserved_usd=reservation.reserved_usd,
            in_tok=in_tok,
            out_tok=out_tok,
            usd=cost,
        )
        receipt_scope.settle_active(
            task=task,
            tier=tier,
            in_tok=in_tok,
            out_tok=out_tok,
            model_id=model_id,
            cache_read_tokens=cache_read_tok,
        )
        return text, in_tok, out_tok

    def call(
        self,
        task: str,
        prompt: str,
        attempt: int = 0,
        max_tokens: int = 2048,
        *,
        response_schema: Mapping[str, Any] | None = None,
    ) -> str:
        text, _in_tok, _out_tok = self.call_with_usage(
            task,
            prompt,
            attempt=attempt,
            max_tokens=max_tokens,
            response_schema=response_schema,
        )
        return text

    def call_external_provider(
        self,
        task: str,
        *,
        provider_id: str,
        operation: str,
        request_payload: dict[str, Any],
        invoke: Callable[[], dict[str, Any]],
        max_response_bytes: int = 2_000_000,
    ) -> dict[str, Any]:
        """Govern one non-model provider call with budget reservation and audit.

        Search/reader pricing is not inferred. A minimal durable reservation
        prevents bypassing the budget admission lock, while successful calls
        settle at zero reported USD and account for exact request/response bytes.
        """

        task = _strict_text(task, "task", limit=160)
        provider_id = _strict_text(provider_id, "provider_id", limit=160)
        operation = _strict_text(operation, "operation", limit=160)
        if not isinstance(request_payload, dict):
            raise TypeError("external provider request must be an object")
        if not callable(invoke):
            raise TypeError("external provider invoke must be callable")
        if (
            isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or not 1 <= max_response_bytes <= 2_000_000
        ):
            raise ValueError("max_response_bytes is outside the external provider bound")
        request = _canonical_json(request_payload)
        request_bytes = len(request.encode("utf-8"))
        if request_bytes > 65_536:
            raise ValueError("external provider request exceeded the byte bound")
        assert_clean(request)
        reservation = self.ledger.reserve(task, "external", 0.0)
        receipt_scope = self._new_receipt_scope(
            reservation=reservation,
            task=task,
            tier="external",
            prompt_sha256=sha256_digest(request),
            tool_sha256=sha256_digest(operation),
        )
        try:
            self.audit.record_external_event(
                event="started",
                call_id=reservation.reservation_id,
                task=task,
                provider_id=provider_id,
                operation=operation,
                request=request,
                request_bytes=request_bytes,
                reserved_usd=reservation.reserved_usd,
            )
        except Exception:
            self.ledger.cancel(reservation)
            raise
        try:
            response_value = receipt_scope.invoke(
                provider_id=provider_id,
                model_id=operation,
                request_sha256=sha256_digest(request),
                invoke=invoke,
                usage_from_result=lambda _value: ProviderUsage.incomplete(
                    "provider_omitted"
                ),
            )
            if not isinstance(response_value, dict):
                raise TypeError("external provider returned a non-object response")
            response = _canonical_json(response_value)
            response_bytes = len(response.encode("utf-8"))
            if response_bytes > max_response_bytes:
                raise ValueError("external provider response exceeded the byte bound")
        except Exception as exc:
            audit_error: Exception | None = None
            try:
                self.audit.record_external_event(
                    event="failed",
                    call_id=reservation.reservation_id,
                    task=task,
                    provider_id=provider_id,
                    operation=operation,
                    request=request,
                    request_bytes=request_bytes,
                    reserved_usd=reservation.reserved_usd,
                    error_type=type(exc).__name__,
                )
            except Exception as failure:
                audit_error = failure
            receipt_scope.consume_active()
            if audit_error is not None:
                raise audit_error from exc
            raise
        self.audit.record_external_event(
            event="succeeded",
            call_id=reservation.reservation_id,
            task=task,
            provider_id=provider_id,
            operation=operation,
            request=request,
            response=response,
            request_bytes=request_bytes,
            response_bytes=response_bytes,
            reserved_usd=reservation.reserved_usd,
        )
        receipt_scope.settle_external_active(
            task=task,
            request_bytes=request_bytes,
            response_bytes=response_bytes,
        )
        return response_value

    def call_tool_turn(
        self,
        task: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        allowed_tool_ids: set[str],
        attempt: int = 0,
        max_tokens: int = 2048,
        max_tool_calls: int = 8,
    ) -> ProviderToolTurn:
        """Make one budgeted, audited structured tool-provider call.

        The Router is deliberately the sole caller of a ``ToolTurnModel``.
        Callers pass only strict-JSON messages and already-filtered descriptors;
        this method validates provider output before it can reach a tool runtime.
        """

        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        if (
            isinstance(max_tool_calls, bool)
            or not isinstance(max_tool_calls, int)
            or not 0 <= max_tool_calls <= 64
        ):
            raise ValueError("max_tool_calls must be an integer between 0 and 64")
        if not isinstance(allowed_tool_ids, set) or not all(
            isinstance(item, str) and item for item in allowed_tool_ids
        ):
            raise ValueError("allowed_tool_ids must be a set of non-empty strings")
        messages, tools = _validate_tool_request(messages, tools, allowed_tool_ids)
        prompt = _validate_tool_turn_inputs(messages, tools, allowed_tool_ids)
        assert_clean(prompt)
        tier, model = self.model_for(task, attempt)
        complete_turn = getattr(model, "complete_turn", None)
        if not callable(complete_turn):
            raise ToolTurnError("selected model does not support governed tool turns")
        model_id = _model_label(model)
        input_upper_bound = max(1, len(prompt.encode("utf-8")))
        reservation = self.ledger.reserve(
            task, tier, _reservation_cost(tier, prompt, max_tokens, model_id=model_id)
        )
        receipt_scope = self._new_receipt_scope(
            reservation=reservation,
            task=task,
            tier=tier,
            rate_id=published_model_rate_id(model_id),
            prompt_sha256=sha256_digest(prompt),
            schema_sha256=sha256_digest(_canonical_json(tools)),
            tool_sha256=sha256_digest(_canonical_json(sorted(allowed_tool_ids))),
        )
        try:
            self.audit.record_event(
                event="started",
                call_id=reservation.reservation_id,
                task=task,
                tier=tier,
                model_id=model_id,
                prompt=prompt,
                reserved_usd=reservation.reserved_usd,
            )
        except Exception:
            self.ledger.cancel(reservation)
            raise

        try:
            raw_turn = self._invoke_model_provider(
                receipt_scope,
                model,
                lambda: complete_turn(messages, tools, max_tokens),
                usage_from_result=_tool_turn_usage,
            )
            turn = _normalise_tool_turn(raw_turn)
            if (
                isinstance(turn.input_tokens, bool)
                or not isinstance(turn.input_tokens, int)
                or isinstance(turn.output_tokens, bool)
                or not isinstance(turn.output_tokens, int)
                or not 0 <= turn.input_tokens <= input_upper_bound
                or not 0 <= turn.output_tokens <= max_tokens
            ):
                raise InvalidModelUsage("provider returned invalid or out-of-bounds usage")
            if len(turn.tool_calls) > max_tool_calls:
                raise ToolTurnError("provider exceeded tool calls per turn")
            call_ids = [call.call_id for call in turn.tool_calls]
            if len(call_ids) != len(set(call_ids)):
                raise ToolTurnError("provider returned duplicate tool call IDs")
            unknown = {call.tool_id for call in turn.tool_calls} - allowed_tool_ids
            if unknown:
                raise ToolTurnError("provider requested an unknown or unavailable tool")
        except Exception as exc:
            audit_error: Exception | None = None
            try:
                self.audit.record_event(
                    event="failed",
                    call_id=reservation.reservation_id,
                    task=task,
                    tier=tier,
                    model_id=model_id,
                    prompt=prompt,
                    reserved_usd=reservation.reserved_usd,
                    error_type=type(exc).__name__,
                )
            except Exception as failure:
                audit_error = failure
            receipt_scope.consume_active()
            if audit_error is not None:
                raise audit_error from exc
            raise

        output = _canonical_json(
            {
                "content": turn.content,
                "tool_calls": [
                    {
                        "call_id": call.call_id,
                        "tool_id": call.tool_id,
                        "arguments": call.arguments,
                        "idempotency_key": call.idempotency_key,
                    }
                    for call in turn.tool_calls
                ],
            }
        )
        cost = _token_cost(tier, turn.input_tokens, turn.output_tokens, model_id=model_id)
        self.audit.record_event(
            event="succeeded",
            call_id=reservation.reservation_id,
            task=task,
            tier=tier,
            model_id=model_id,
            prompt=prompt,
            output=output,
            reserved_usd=reservation.reserved_usd,
            in_tok=turn.input_tokens,
            out_tok=turn.output_tokens,
            usd=cost,
        )
        receipt_scope.settle_active(
            task=task,
            tier=tier,
            in_tok=turn.input_tokens,
            out_tok=turn.output_tokens,
            model_id=model_id,
        )
        return turn


class RoutedModel:
    """CompletionModel adapter that sends every call through a Router."""

    def __init__(self, router: Router, *, task: str, model_id: str) -> None:
        self.router = router
        self.task = task
        self.model_id = model_id

    def complete(self, prompt: str, max_tokens: int = 2048) -> tuple[str, int, int]:
        return self.complete_at_attempt(prompt, max_tokens=max_tokens, attempt=0)

    def complete_at_attempt(
        self, prompt: str, *, max_tokens: int = 2048, attempt: int
    ) -> tuple[str, int, int]:
        return self.router.call_with_usage(
            self.task, prompt, attempt=attempt, max_tokens=max_tokens
        )
