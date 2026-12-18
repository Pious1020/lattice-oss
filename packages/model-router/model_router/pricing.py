"""Versioned, auditable governance price tables.

Provider billing facts are not derived here.  These tables produce local
governance estimates only, using decimal arithmetic and an explicit rounding
policy.  Historical tables are immutable and selected by version.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Any


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
_CURRENCY = re.compile(r"[A-Z]{3}\Z")
_MAX_MONEY_DECIMAL_PLACES = 18
_MAX_MONEY_DIGITS = 32
_MAX_MONEY_INTEGER_DIGITS = 32
_MAX_RATE_INTEGER_DIGITS = 12
_MAX_PRICE_TOKEN_COUNT = 10**15


class PriceRegistryError(ValueError):
    """A price table or requested price binding is invalid."""


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise PriceRegistryError(f"{field} must be a bounded canonical identifier")
    return value


def _currency(value: Any) -> str:
    if not isinstance(value, str) or _CURRENCY.fullmatch(value) is None:
        raise PriceRegistryError("currency must be a three-letter uppercase code")
    return value


def _decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float):
        raise PriceRegistryError(f"{field} must use exact decimal input")
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise PriceRegistryError(f"{field} is not a valid decimal") from exc
    if not result.is_finite() or result < 0:
        raise PriceRegistryError(f"{field} must be finite and non-negative")
    if len(result.as_tuple().digits) > _MAX_MONEY_DIGITS:
        raise PriceRegistryError(f"{field} has too many digits")
    if result.as_tuple().exponent < -_MAX_MONEY_DECIMAL_PLACES:
        raise PriceRegistryError(f"{field} has too many decimal places")
    if result and result.adjusted() + 1 > _MAX_MONEY_INTEGER_DIGITS:
        raise PriceRegistryError(f"{field} has too many integer digits")
    return result


def decimal_text(value: Decimal) -> str:
    """Return a canonical non-exponent decimal representation."""

    value = _decimal(value, "decimal value")
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _rate_decimal(value: Any, field: str) -> Decimal:
    result = _decimal(value, field)
    if result and result.adjusted() + 1 > _MAX_RATE_INTEGER_DIGITS:
        raise PriceRegistryError(f"{field} has too many integer digits")
    return result


@dataclass(frozen=True)
class Money:
    """An exact non-negative amount in one ISO-style currency code."""

    currency: str
    amount: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "currency", _currency(self.currency))
        object.__setattr__(self, "amount", _decimal(self.amount, "money amount"))

    def to_dict(self) -> dict[str, str]:
        return {"currency": self.currency, "amount": decimal_text(self.amount)}


@dataclass(frozen=True)
class TokenPrice:
    """One provider/model token price within a versioned table."""

    rate_id: str
    provider_id: str
    model_id: str
    input_per_million: Decimal
    output_per_million: Decimal
    cache_read_per_million: Decimal | None = None
    cache_write_per_million: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "rate_id", _identifier(self.rate_id, "rate_id"))
        object.__setattr__(self, "provider_id", _identifier(self.provider_id, "provider_id"))
        object.__setattr__(self, "model_id", _identifier(self.model_id, "model_id"))
        for field in ("input_per_million", "output_per_million"):
            object.__setattr__(self, field, _rate_decimal(getattr(self, field), field))
        for field in ("cache_read_per_million", "cache_write_per_million"):
            value = getattr(self, field)
            if value is not None:
                object.__setattr__(self, field, _rate_decimal(value, field))


@dataclass(frozen=True)
class PriceTable:
    """Immutable governance-estimate prices with an explicit effective date."""

    version: str
    effective_date: str
    currency: str
    rates: tuple[TokenPrice, ...]
    rounding_decimal_places: int = 12

    def __post_init__(self) -> None:
        object.__setattr__(self, "version", _identifier(self.version, "price version"))
        try:
            parsed_date = date.fromisoformat(self.effective_date)
        except (TypeError, ValueError) as exc:
            raise PriceRegistryError("effective_date must be YYYY-MM-DD") from exc
        if parsed_date.isoformat() != self.effective_date:
            raise PriceRegistryError("effective_date must be canonical YYYY-MM-DD")
        object.__setattr__(self, "currency", _currency(self.currency))
        if not isinstance(self.rates, tuple) or not self.rates:
            raise PriceRegistryError("a price table must contain at least one rate")
        if any(not isinstance(rate, TokenPrice) for rate in self.rates):
            raise PriceRegistryError("price table rates must be TokenPrice records")
        rate_ids = [rate.rate_id for rate in self.rates]
        if len(set(rate_ids)) != len(rate_ids):
            raise PriceRegistryError("price table rate IDs must be unique")
        places = self.rounding_decimal_places
        if isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= 18:
            raise PriceRegistryError("rounding_decimal_places must be between 0 and 18")


class PriceRegistry:
    """Immutable collection of historical price tables keyed by exact version."""

    def __init__(self, tables: tuple[PriceTable, ...]) -> None:
        if not isinstance(tables, tuple) or not tables:
            raise PriceRegistryError("price registry must contain at least one table")
        if any(not isinstance(table, PriceTable) for table in tables):
            raise PriceRegistryError("price registry entries must be PriceTable records")
        versions = [table.version for table in tables]
        if len(set(versions)) != len(versions):
            raise PriceRegistryError("price table versions must be unique")
        self._tables = tables
        self._by_version = {table.version: table for table in tables}
        self._rates = {
            (table.version, rate.rate_id): rate for table in tables for rate in table.rates
        }

    @property
    def tables(self) -> tuple[PriceTable, ...]:
        return self._tables

    def table(self, version: str) -> PriceTable:
        try:
            return self._by_version[version]
        except KeyError as exc:
            raise PriceRegistryError("price table version is not registered") from exc

    def rate(
        self,
        version: str,
        rate_id: str,
        *,
        provider_id: str | None = None,
        model_id: str | None = None,
    ) -> TokenPrice:
        self.table(version)
        try:
            rate = self._rates[(version, rate_id)]
        except KeyError as exc:
            raise PriceRegistryError("price rate is not registered in the table") from exc
        if provider_id is not None and rate.provider_id != provider_id:
            raise PriceRegistryError("price rate provider does not match the invocation")
        if model_id is not None and rate.model_id != model_id:
            raise PriceRegistryError("price rate model does not match the invocation")
        return rate

    def estimate(
        self,
        *,
        version: str,
        rate_id: str,
        provider_id: str,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int | None = None,
        cache_write_tokens: int | None = None,
    ) -> Money:
        """Calculate a rounded governance estimate from reported token facts."""

        table = self.table(version)
        rate = self.rate(version, rate_id, provider_id=provider_id, model_id=model_id)
        token_values = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read_tokens,
            "cache_write_tokens": cache_write_tokens,
        }
        for field, value in token_values.items():
            required = field in {"input_tokens", "output_tokens"}
            if (required and value is None) or (
                value is not None
                and (
                    isinstance(value, bool)
                    or not isinstance(value, int)
                    or value < 0
                    or value > _MAX_PRICE_TOKEN_COUNT
                )
            ):
                raise PriceRegistryError(f"{field} must be a bounded non-negative integer")
        if cache_read_tokens is not None and cache_read_tokens > input_tokens:
            raise PriceRegistryError("cache_read_tokens must not exceed input_tokens")
        # Cache substitution is opt-in by immutable table version. Historical
        # tables may already carry cache fields for provider facts, but their
        # accounting arithmetic must remain byte-identical.
        cache_priced = version.startswith("published-models-cache-")
        components = (
            (
                input_tokens - (cache_read_tokens or 0) if cache_priced else input_tokens,
                rate.input_per_million,
                "input",
            ),
            (output_tokens, rate.output_per_million, "output"),
            (cache_read_tokens, rate.cache_read_per_million, "cache-read"),
            (cache_write_tokens, rate.cache_write_per_million, "cache-write"),
        )
        with localcontext() as context:
            context.prec = 64
            amount = Decimal(0)
            for tokens, unit_price, label in components:
                if tokens is None or tokens == 0:
                    continue
                if unit_price is None:
                    raise PriceRegistryError(f"{label} tokens have no registered price")
                amount += Decimal(tokens) * unit_price / Decimal(1_000_000)
            quantum = Decimal(1).scaleb(-table.rounding_decimal_places)
            return Money(table.currency, amount.quantize(quantum, rounding=ROUND_HALF_UP))

    def unrounded_estimate(
        self,
        *,
        version: str,
        rate_id: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int | None = None,
    ) -> Decimal:
        """Compatibility calculation for the legacy router's float tuple API."""

        for value, field in (
            (input_tokens, "input_tokens"),
            (output_tokens, "output_tokens"),
            (cache_read_tokens, "cache_read_tokens"),
        ):
            if value is None:
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
                or value > _MAX_PRICE_TOKEN_COUNT
            ):
                raise PriceRegistryError(f"{field} must be a bounded non-negative integer")
        if cache_read_tokens is not None and cache_read_tokens > input_tokens:
            raise PriceRegistryError("cache_read_tokens must not exceed input_tokens")

        rate = self.rate(version, rate_id)
        amount = (
            Decimal(input_tokens) * rate.input_per_million
            + Decimal(output_tokens) * rate.output_per_million
        ) / Decimal(1_000_000)
        if cache_read_tokens and version.startswith("published-models-cache-"):
            if rate.cache_read_per_million is None:
                raise PriceRegistryError("cache-read tokens have no registered price")
            amount += (
                Decimal(cache_read_tokens)
                * (rate.cache_read_per_million - rate.input_per_million)
                / Decimal(1_000_000)
            )
        elif cache_read_tokens:
            # Historical tables counted cache-read facts as an additional
            # component. Preserve that arithmetic for their immutable records.
            if rate.cache_read_per_million is None:
                raise PriceRegistryError("cache-read tokens have no registered price")
            amount += Decimal(cache_read_tokens) * rate.cache_read_per_million / Decimal(1_000_000)
        return amount



class PriceTupleView(Mapping[str, tuple[float, float]]):
    """Read-only compatibility view backed by one immutable price-table version."""

    def __init__(self, registry: PriceRegistry, version: str) -> None:
        self._registry = registry
        self._table = registry.table(version)

    def __getitem__(self, rate_id: str) -> tuple[float, float]:
        rate = self._registry.rate(self._table.version, rate_id)
        return float(rate.input_per_million), float(rate.output_per_million)

    def __iter__(self) -> Iterator[str]:
        return (rate.rate_id for rate in self._table.rates)

    def __len__(self) -> int:
        return len(self._table.rates)


LEGACY_ROUTER_PRICE_VERSION = "legacy-router-2026-07-23"

# THE PUBLISHED RATES OF THE MODELS WE ACTUALLY CALL.
#
# WHY THIS EXISTS
# The legacy table above prices by TIER, not by model: everything routed to `mid` was
# billed at $3/$15 per Mtok no matter which model ran. Measured 2026-07-31 against the
# durable ledger, that charged 6,272 Gemini 3.6 Flash calls at $254.13 when their
# published rate makes them $127.06 -- exactly 2.00x. `glm-5.2` ran at `mid` too and was
# billed at ~3.6x its real rate.
#
# The overcharge is not a reporting cosmetic. `committed = spent + live reservations` is
# checked against the cap, so phantom money throttles real work: 64 parts in the retained
# runs were refused `BudgetExceeded` having produced nothing and cost nothing.
#
# ONE COPY OF EACH NUMBER
# These rates previously lived only in `agent_orchestrator.cad_verification`, which the
# router never consulted. Two independently maintained copies of a fact that must agree
# is the bug class this repo keeps rediscovering, so the numbers live HERE -- the
# governance-authoritative place that owns the ledger -- and that module now derives from
# this table rather than restating it.
PUBLISHED_MODEL_PRICE_VERSION = "published-models-2026-07-31"
# Cache-read rates are versioned separately so existing receipts remain immutable.
PUBLISHED_MODEL_CACHE_PRICE_VERSION = "published-models-cache-2026-07-31"

DEFAULT_PRICE_REGISTRY = PriceRegistry(
    (
        PriceTable(
            version=LEGACY_ROUTER_PRICE_VERSION,
            effective_date="2026-07-23",
            currency="USD",
            rates=(
                TokenPrice("cheap", "legacy-router", "cheap", Decimal("1"), Decimal("5")),
                TokenPrice("mid", "legacy-router", "mid", Decimal("3"), Decimal("15")),
                TokenPrice("strong", "legacy-router", "strong", Decimal("15"), Decimal("75")),
                TokenPrice("vision", "legacy-router", "vision", Decimal("1.2"), Decimal("4.1")),
                TokenPrice("external", "legacy-router", "external", Decimal("0"), Decimal("0")),
            ),
        ),
        # Historical tables are immutable and selected by version, so this is a NEW
        # version rather than an edit to the one every retained receipt is bound to.
        # Re-pricing the past would make old receipts disagree with their own table.
        PriceTable(
            version=PUBLISHED_MODEL_PRICE_VERSION,
            effective_date="2026-07-31",
            currency="USD",
            rates=(
                # ai.google.dev/gemini-api/docs/pricing, standard paid tier. Gemini
                # output INCLUDES thinking tokens, which is why the client sums
                # candidates + thoughts rather than reporting visible output alone.
                TokenPrice(
                    "gemini-3.6-flash", "gemini", "gemini-3.6-flash",
                    Decimal("1.5"), Decimal("7.5"),
                ),
                TokenPrice(
                    "gemini-3.5-flash-lite", "gemini", "gemini-3.5-flash-lite",
                    Decimal("0.30"), Decimal("2.50"),
                ),
                TokenPrice("glm-5.2", "zai", "glm-5.2", Decimal("1.2"), Decimal("4.1")),
                TokenPrice(
                    "gpt-oss-120b", "cerebras", "gpt-oss-120b",
                    Decimal("0.35"), Decimal("0.75"),
                ),
            ),
        ),
        # Google documents implicit context-cache reads at 10% of normal input
        # pricing on supported Gemini 2.5+ models. The configured model IDs are
        # inferred from that generation rule, not directly verified. Provider
        # telemetry decides whether a given invocation actually received a cache hit.
        PriceTable(
            version=PUBLISHED_MODEL_CACHE_PRICE_VERSION,
            effective_date="2026-07-31",
            currency="USD",
            rates=(
                TokenPrice(
                    "gemini-3.6-flash", "gemini", "gemini-3.6-flash",
                    Decimal("1.5"), Decimal("7.5"), Decimal("0.15"),
                ),
                TokenPrice(
                    "gemini-3.5-flash-lite", "gemini", "gemini-3.5-flash-lite",
                    Decimal("0.30"), Decimal("2.50"), Decimal("0.03"),
                ),
                TokenPrice("glm-5.2", "zai", "glm-5.2", Decimal("1.2"), Decimal("4.1")),
                TokenPrice(
                    "gpt-oss-120b", "cerebras", "gpt-oss-120b",
                    Decimal("0.35"), Decimal("0.75"),
                ),
                TokenPrice("cheap", "legacy-router", "cheap", Decimal("1"), Decimal("5")),
                TokenPrice("mid", "legacy-router", "mid", Decimal("3"), Decimal("15")),
                TokenPrice("strong", "legacy-router", "strong", Decimal("15"), Decimal("75")),
                TokenPrice("vision", "legacy-router", "vision", Decimal("1.2"), Decimal("4.1")),
                TokenPrice("external", "legacy-router", "external", Decimal("0"), Decimal("0")),
            ),
        ),
    )
)

# Maps a concrete provider model id onto a rate above. First match wins, so a longer
# prefix must precede any prefix of itself: a `gemini-3.5-flash-lite` id must never
# resolve to the 3.6 rate, which is five times higher on input.
_MODEL_RATE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite"),
    ("gemini-3.6", "gemini-3.6-flash"),
    ("gpt-oss", "gpt-oss-120b"),
    ("zai-glm", "gpt-oss-120b"),
    ("glm", "glm-5.2"),
)


def published_model_rate_id(model_id: Any) -> str | None:
    """The published rate for a model, or None when no rate is registered for it.

    None means "no published rate", NOT "free" and not "assume a default". Every
    caller must fall back to the conservative tier price, because a model billed at
    a rate we invented lands in the durable ledger and can never afterwards be told
    apart from real spend.
    """

    if not isinstance(model_id, str):
        return None
    for prefix, rate_id in _MODEL_RATE_PREFIXES:
        if model_id.startswith(prefix):
            return rate_id
    return None
