"""Durable invocation receipts and truthful usage reconciliation.

This module is intentionally not wired into provider clients or planners yet.
Callers supply already-safe identifiers, content hashes, timestamps, and
provider-reported facts.  The JSONL ledger is append-only; an atomically
published high-water sidecar detects clean suffix rollback.  Neither file
stores a prompt, response, credential, or free-form exception text.

Each settlement and reconciliation record carries a cumulative checkpoint whose
encoded size does not depend on how many calls the ledger has seen: outstanding
call IDs are summarised as a count plus a digest, and the IDs themselves stay
recoverable by replaying the records that already hold them.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

from .pricing import (
    DEFAULT_PRICE_REGISTRY,
    Money,
    PriceRegistry,
    PriceRegistryError,
    decimal_text,
)


# Version 2 replaced the two unbounded call-ID lists inside each record's
# ``cumulative`` checkpoint with a count and a digest. Version 1 records are
# still read exactly as they were written -- see ``_legacy_totals_dict`` -- so an
# existing ledger keeps verifying and a v1 chain simply continues with v2
# records appended to it. The compatibility runs one way only: a reader built
# before v2 rejects a v2 record as an unsupported version rather than
# misreading it.
RECEIPT_SCHEMA_VERSION = 2
_LEGACY_LIST_SCHEMA_VERSION = 1
_SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2})
_GENESIS_HASH = "0" * 64
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}\Z")
_OUTCOMES = frozenset({"succeeded", "failed", "cancelled", "deadline_exceeded"})
_USAGE_INCOMPLETE_REASONS = frozenset(
    {
        "provider_omitted",
        "provider_error_before_usage",
        "cancelled_before_usage",
        "deadline_before_usage",
        "indeterminate",
    }
)
_BILLING_UNAVAILABLE_REASONS = frozenset(
    {
        "provider_did_not_report",
        "not_yet_reconciled",
        "not_applicable",
        "indeterminate",
    }
)
_MAX_TOKEN_COUNT = 10**15
_MAX_ATTEMPT = 10_000
_DEFAULT_MAX_RECORDS = 200_000
_DEFAULT_MAX_RECORD_BYTES = 32 * 1024
_DEFAULT_MAX_FILE_BYTES = 64 * 1024 * 1024


class InvocationLedgerError(RuntimeError):
    """Base error for durable invocation receipt operations."""


class LedgerConfigurationError(InvocationLedgerError):
    """The configured ledger location or bound is unsafe."""


class LedgerCorruptionError(InvocationLedgerError):
    """Existing receipt bytes cannot be trusted."""


class ReceiptConflictError(InvocationLedgerError):
    """A replay conflicts with already-durable invocation facts."""


class LedgerCapacityError(InvocationLedgerError):
    """A configured record or byte bound would be exceeded."""


def sha256_digest(value: str | bytes) -> str:
    """Hash content before it crosses the receipt boundary."""

    payload = value.encode("utf-8") if isinstance(value, str) else value
    if not isinstance(payload, bytes):
        raise TypeError("receipt content must be text or bytes")
    return hashlib.sha256(payload).hexdigest()


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"{field} must be a bounded canonical identifier")
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _canonical_timestamp(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.endswith("Z") or len(value) > 40:
        raise ValueError(f"{field} must be a bounded UTC RFC3339 timestamp")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(f"{field} must be a bounded UTC RFC3339 timestamp") from exc
    if parsed.utcoffset() != UTC.utcoffset(parsed):
        raise ValueError(f"{field} must use UTC")
    canonical = parsed.astimezone(UTC).isoformat(
        timespec="microseconds" if parsed.microsecond else "seconds"
    )
    return canonical.replace("+00:00", "Z")


def _timestamp_value(value: str) -> datetime:
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _optional_timestamp(value: Any, field: str) -> str | None:
    return None if value is None else _canonical_timestamp(value, field)


def _token_count(value: Any, field: str, *, optional: bool = False) -> int | None:
    if value is None and optional:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
        or value > _MAX_TOKEN_COUNT
    ):
        raise ValueError(f"{field} must be a bounded non-negative integer")
    return value


@dataclass(frozen=True)
class InvocationStart:
    """Canonical identity and execution envelope for one provider attempt."""

    program_id: str
    turn_id: str
    phase: str
    subsystem: str
    attempt: int
    call_id: str
    idempotency_key: str
    retry_parent_call_id: str | None
    provider_id: str
    model_id: str
    prompt_sha256: str
    schema_sha256: str
    tool_sha256: str
    deadline_at: str | None
    cancellation_supported: bool
    started_at: str

    def __post_init__(self) -> None:
        for field in (
            "program_id",
            "turn_id",
            "phase",
            "subsystem",
            "call_id",
            "idempotency_key",
            "provider_id",
            "model_id",
        ):
            object.__setattr__(self, field, _identifier(getattr(self, field), field))
        attempt = self.attempt
        if (
            isinstance(attempt, bool)
            or not isinstance(attempt, int)
            or not 0 <= attempt <= _MAX_ATTEMPT
        ):
            raise ValueError("attempt must be a bounded non-negative integer")
        parent = self.retry_parent_call_id
        if parent is not None:
            parent = _identifier(parent, "retry_parent_call_id")
            object.__setattr__(self, "retry_parent_call_id", parent)
        if attempt == 0 and parent is not None:
            raise ValueError("initial attempt must not have a retry parent")
        if attempt > 0 and parent is None:
            raise ValueError("retry attempt must identify its parent call")
        if parent == self.call_id:
            raise ValueError("a call cannot retry itself")
        for field in ("prompt_sha256", "schema_sha256", "tool_sha256"):
            object.__setattr__(self, field, _digest(getattr(self, field), field))
        started_at = _canonical_timestamp(self.started_at, "started_at")
        deadline_at = _optional_timestamp(self.deadline_at, "deadline_at")
        object.__setattr__(self, "started_at", started_at)
        object.__setattr__(self, "deadline_at", deadline_at)
        if deadline_at is not None and _timestamp_value(deadline_at) <= _timestamp_value(
            started_at
        ):
            raise ValueError("deadline_at must be after started_at")
        if not isinstance(self.cancellation_supported, bool):
            raise ValueError("cancellation_supported must be a Boolean")


@dataclass(frozen=True)
class ProviderUsage:
    """Provider-reported tokens, or an explicit absence of token facts."""

    status: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    incomplete_reason: str | None = None

    def __post_init__(self) -> None:
        if self.status == "reported":
            object.__setattr__(
                self, "input_tokens", _token_count(self.input_tokens, "input_tokens")
            )
            object.__setattr__(
                self, "output_tokens", _token_count(self.output_tokens, "output_tokens")
            )
            for field in ("cache_read_tokens", "cache_write_tokens"):
                object.__setattr__(
                    self,
                    field,
                    _token_count(getattr(self, field), field, optional=True),
                )
            if self.incomplete_reason is not None:
                raise ValueError("reported usage cannot have an incomplete reason")
            return
        if self.status != "incomplete":
            raise ValueError("usage status must be reported or incomplete")
        if any(
            value is not None
            for value in (
                self.input_tokens,
                self.output_tokens,
                self.cache_read_tokens,
                self.cache_write_tokens,
            )
        ):
            raise ValueError("incomplete usage must not invent token values")
        if self.incomplete_reason not in _USAGE_INCOMPLETE_REASONS:
            raise ValueError("incomplete usage must have a bounded reason code")

    @classmethod
    def reported(
        cls,
        *,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int | None = None,
        cache_write_tokens: int | None = None,
    ) -> ProviderUsage:
        return cls(
            "reported",
            input_tokens,
            output_tokens,
            cache_read_tokens,
            cache_write_tokens,
        )

    @classmethod
    def incomplete(cls, reason: str) -> ProviderUsage:
        return cls("incomplete", incomplete_reason=reason)


@dataclass(frozen=True)
class ProviderBillingFacts:
    """Provider-originated billing, separate from local governance estimates."""

    status: str
    amount: Money | None = None
    reference_sha256: str | None = None
    unavailable_reason: str | None = None

    def __post_init__(self) -> None:
        if self.status == "reported":
            if not isinstance(self.amount, Money):
                raise ValueError("reported provider billing must include exact money")
            if self.unavailable_reason is not None:
                raise ValueError("reported provider billing cannot be unavailable")
            if self.reference_sha256 is not None:
                object.__setattr__(
                    self,
                    "reference_sha256",
                    _digest(self.reference_sha256, "reference_sha256"),
                )
            return
        if self.status != "unavailable":
            raise ValueError("provider billing status must be reported or unavailable")
        if self.amount is not None or self.reference_sha256 is not None:
            raise ValueError("unavailable provider billing must not contain billing facts")
        if self.unavailable_reason not in _BILLING_UNAVAILABLE_REASONS:
            raise ValueError("unavailable provider billing must have a bounded reason code")

    @classmethod
    def reported(
        cls, amount: Money, *, reference_sha256: str | None = None
    ) -> ProviderBillingFacts:
        return cls("reported", amount=amount, reference_sha256=reference_sha256)

    @classmethod
    def unavailable(cls, reason: str) -> ProviderBillingFacts:
        return cls("unavailable", unavailable_reason=reason)


@dataclass(frozen=True)
class CancellationFacts:
    """Cancellation timestamps retained without a token or callback identity."""

    requested_at: str | None = None
    acknowledged_at: str | None = None

    def __post_init__(self) -> None:
        requested = _optional_timestamp(self.requested_at, "cancellation requested_at")
        acknowledged = _optional_timestamp(self.acknowledged_at, "cancellation acknowledged_at")
        object.__setattr__(self, "requested_at", requested)
        object.__setattr__(self, "acknowledged_at", acknowledged)
        if acknowledged is not None and requested is None:
            raise ValueError("cancellation acknowledgement requires a request")
        if acknowledged is not None and _timestamp_value(acknowledged) < _timestamp_value(
            requested
        ):
            raise ValueError("cancellation acknowledgement precedes the request")


@dataclass(frozen=True)
class InvocationSettlement:
    """Terminal outcome and authoritative/provider accounting facts for a call."""

    call_id: str
    settled_at: str
    outcome: str
    usage: ProviderUsage
    response_sha256: str | None
    provider_billing: ProviderBillingFacts
    price_table_version: str
    rate_id: str
    cancellation: CancellationFacts = CancellationFacts()
    error_type: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "call_id", _identifier(self.call_id, "call_id"))
        object.__setattr__(self, "settled_at", _canonical_timestamp(self.settled_at, "settled_at"))
        if self.outcome not in _OUTCOMES:
            raise ValueError("outcome is unsupported")
        if not isinstance(self.usage, ProviderUsage):
            raise ValueError("usage must be ProviderUsage")
        if self.response_sha256 is not None:
            object.__setattr__(
                self,
                "response_sha256",
                _digest(self.response_sha256, "response_sha256"),
            )
        if self.outcome == "succeeded" and self.response_sha256 is None:
            raise ValueError("succeeded invocation must bind its provider response")
        if not isinstance(self.provider_billing, ProviderBillingFacts):
            raise ValueError("provider_billing must be ProviderBillingFacts")
        object.__setattr__(
            self,
            "price_table_version",
            _identifier(self.price_table_version, "price_table_version"),
        )
        object.__setattr__(self, "rate_id", _identifier(self.rate_id, "rate_id"))
        if not isinstance(self.cancellation, CancellationFacts):
            raise ValueError("cancellation must be CancellationFacts")
        if self.outcome == "failed":
            object.__setattr__(self, "error_type", _identifier(self.error_type, "error_type"))
        elif self.error_type is not None:
            raise ValueError("only failed calls may retain an error type")
        if self.outcome == "cancelled" and self.cancellation.requested_at is None:
            raise ValueError("cancelled outcome requires a cancellation request")


@dataclass(frozen=True)
class UsageTotals:
    """Exact effective totals reconstructed from one or more settled calls."""

    settled_calls: int
    unsettled_call_ids: tuple[str, ...]
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    incomplete_usage_call_ids: tuple[str, ...]
    provider_billing: tuple[Money, ...]
    governance_estimates: tuple[Money, ...]
    outcomes: tuple[tuple[str, int], ...]

    @classmethod
    def empty(cls) -> UsageTotals:
        return cls(0, (), 0, 0, 0, 0, (), (), (), ())

    def to_public_dict(self) -> dict[str, Any]:
        """Return a secret-free summary suitable for UI/API projection."""

        attention_call_ids = (
            *self.unsettled_call_ids,
            *self.incomplete_usage_call_ids,
        )
        return {
            "settled_calls": self.settled_calls,
            "unsettled_call_ids": list(self.unsettled_call_ids),
            "tokens": {
                "input": self.input_tokens,
                "output": self.output_tokens,
                "cache_read": self.cache_read_tokens,
                "cache_write": self.cache_write_tokens,
            },
            "usage_incomplete": bool(attention_call_ids),
            "usage_attention_call_ids": list(attention_call_ids),
            "incomplete_usage_call_ids": list(self.incomplete_usage_call_ids),
            "provider_billing_by_currency": {
                money.currency: decimal_text(money.amount) for money in self.provider_billing
            },
            "governance_estimate_by_currency": {
                money.currency: decimal_text(money.amount) for money in self.governance_estimates
            },
            "outcomes": dict(self.outcomes),
        }


@dataclass(frozen=True)
class EventReceipt:
    """Append result; ``appended`` is false for a verified replay."""

    event: str
    call_id: str
    sequence: int
    record_hash: str
    appended: bool
    cumulative: UsageTotals | None = None


@dataclass(frozen=True)
class TerminalReconciliation:
    """Comparison of durable effective totals with a terminal expectation."""

    ok: bool
    computed: UsageTotals
    expected: UsageTotals
    discrepancies: tuple[str, ...]
    record_count: int
    terminal_record_hash: str


@dataclass
class _ReplayState:
    records: list[dict[str, Any]]
    starts: dict[str, dict[str, Any]]
    idempotency: dict[str, str]
    settlements: dict[str, dict[str, Any]]
    reconciliations: dict[str, list[dict[str, Any]]]
    last_hash: str
    last_cumulative: UsageTotals | None
    current_totals: UsageTotals

    @classmethod
    def empty(cls) -> _ReplayState:
        return cls([], {}, {}, {}, {}, _GENESIS_HASH, None, UsageTotals.empty())


def _start_dict(start: InvocationStart) -> dict[str, Any]:
    return {
        "program_id": start.program_id,
        "turn_id": start.turn_id,
        "phase": start.phase,
        "subsystem": start.subsystem,
        "attempt": start.attempt,
        "call_id": start.call_id,
        "idempotency_key": start.idempotency_key,
        "retry_parent_call_id": start.retry_parent_call_id,
        "provider_id": start.provider_id,
        "model_id": start.model_id,
        "prompt_sha256": start.prompt_sha256,
        "schema_sha256": start.schema_sha256,
        "tool_sha256": start.tool_sha256,
        "deadline_at": start.deadline_at,
        "cancellation_supported": start.cancellation_supported,
        "started_at": start.started_at,
    }


def _usage_dict(usage: ProviderUsage) -> dict[str, Any]:
    return {
        "status": usage.status,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "incomplete_reason": usage.incomplete_reason,
    }


def _billing_dict(billing: ProviderBillingFacts) -> dict[str, Any]:
    return {
        "status": billing.status,
        "amount": billing.amount.to_dict() if billing.amount is not None else None,
        "reference_sha256": billing.reference_sha256,
        "unavailable_reason": billing.unavailable_reason,
    }


def _cancellation_dict(cancellation: CancellationFacts) -> dict[str, Any]:
    return {
        "requested_at": cancellation.requested_at,
        "acknowledged_at": cancellation.acknowledged_at,
    }


def _money_from_dict(value: Any) -> Money:
    if not isinstance(value, dict) or set(value) != {"currency", "amount"}:
        raise LedgerCorruptionError("receipt money has an invalid schema")
    try:
        money = Money(value["currency"], value["amount"])
    except (TypeError, ValueError) as exc:
        raise LedgerCorruptionError("receipt money is invalid") from exc
    if money.to_dict() != value:
        raise LedgerCorruptionError("receipt money is not canonical")
    return money


def _usage_from_dict(value: Any) -> ProviderUsage:
    if not isinstance(value, dict) or set(value) != {
        "status",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "incomplete_reason",
    }:
        raise LedgerCorruptionError("receipt usage has an invalid schema")
    try:
        usage = ProviderUsage(**value)
    except (TypeError, ValueError) as exc:
        raise LedgerCorruptionError("receipt usage is invalid") from exc
    if _usage_dict(usage) != value:
        raise LedgerCorruptionError("receipt usage is not canonical")
    return usage


def _billing_from_dict(value: Any) -> ProviderBillingFacts:
    if not isinstance(value, dict) or set(value) != {
        "status",
        "amount",
        "reference_sha256",
        "unavailable_reason",
    }:
        raise LedgerCorruptionError("provider billing has an invalid schema")
    amount = None if value["amount"] is None else _money_from_dict(value["amount"])
    try:
        billing = ProviderBillingFacts(
            status=value["status"],
            amount=amount,
            reference_sha256=value["reference_sha256"],
            unavailable_reason=value["unavailable_reason"],
        )
    except (TypeError, ValueError) as exc:
        raise LedgerCorruptionError("provider billing is invalid") from exc
    if _billing_dict(billing) != value:
        raise LedgerCorruptionError("provider billing is not canonical")
    return billing


def _cancellation_from_dict(value: Any) -> CancellationFacts:
    if not isinstance(value, dict) or set(value) != {"requested_at", "acknowledged_at"}:
        raise LedgerCorruptionError("cancellation facts have an invalid schema")
    try:
        cancellation = CancellationFacts(**value)
    except (TypeError, ValueError) as exc:
        raise LedgerCorruptionError("cancellation facts are invalid") from exc
    if _cancellation_dict(cancellation) != value:
        raise LedgerCorruptionError("cancellation facts are not canonical")
    return cancellation


def _governance_estimate(
    registry: PriceRegistry,
    *,
    start: InvocationStart,
    usage: ProviderUsage,
    price_table_version: str,
    rate_id: str,
) -> dict[str, Any]:
    try:
        table = registry.table(price_table_version)
        registry.rate(
            price_table_version,
            rate_id,
            provider_id=start.provider_id,
            model_id=start.model_id,
        )
        amount = None
        status = "incomplete_usage"
        if usage.status == "reported":
            amount = registry.estimate(
                version=price_table_version,
                rate_id=rate_id,
                provider_id=start.provider_id,
                model_id=start.model_id,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
            )
            status = "estimated"
    except PriceRegistryError as exc:
        raise ReceiptConflictError("invocation price binding is invalid") from exc
    return {
        "status": status,
        "price_table_version": table.version,
        "price_effective_date": table.effective_date,
        "rate_id": rate_id,
        "currency": table.currency,
        "amount": decimal_text(amount.amount) if amount is not None else None,
    }


def _settlement_dict(
    registry: PriceRegistry,
    *,
    start: InvocationStart,
    settlement: InvocationSettlement,
) -> dict[str, Any]:
    return {
        "call_id": settlement.call_id,
        "settled_at": settlement.settled_at,
        "outcome": settlement.outcome,
        "usage": _usage_dict(settlement.usage),
        "response_sha256": settlement.response_sha256,
        "provider_billing": _billing_dict(settlement.provider_billing),
        "governance_estimate": _governance_estimate(
            registry,
            start=start,
            usage=settlement.usage,
            price_table_version=settlement.price_table_version,
            rate_id=settlement.rate_id,
        ),
        "cancellation": _cancellation_dict(settlement.cancellation),
        "error_type": settlement.error_type,
    }


def _validate_governance_estimate(
    registry: PriceRegistry,
    *,
    value: Any,
    start: InvocationStart,
    usage: ProviderUsage,
) -> None:
    if not isinstance(value, dict) or set(value) != {
        "status",
        "price_table_version",
        "price_effective_date",
        "rate_id",
        "currency",
        "amount",
    }:
        raise LedgerCorruptionError("governance estimate has an invalid schema")
    try:
        expected = _governance_estimate(
            registry,
            start=start,
            usage=usage,
            price_table_version=value["price_table_version"],
            rate_id=value["rate_id"],
        )
    except ReceiptConflictError as exc:
        raise LedgerCorruptionError("governance estimate price binding is invalid") from exc
    if value != expected:
        raise LedgerCorruptionError("governance estimate does not match its price table")


def _validate_timing(
    start: InvocationStart,
    *,
    settled_at: str,
    outcome: str,
    cancellation: CancellationFacts,
) -> None:
    started = _timestamp_value(start.started_at)
    settled = _timestamp_value(settled_at)
    if settled < started:
        raise ReceiptConflictError("settlement precedes invocation start")
    for value in (cancellation.requested_at, cancellation.acknowledged_at):
        if value is not None and not started <= _timestamp_value(value) <= settled:
            raise ReceiptConflictError("cancellation timestamp is outside the call")
    if cancellation.acknowledged_at is not None and not start.cancellation_supported:
        raise ReceiptConflictError("unsupported cancellation cannot be acknowledged")
    if outcome == "deadline_exceeded":
        if start.deadline_at is None:
            raise ReceiptConflictError("deadline outcome requires a durable deadline")
        if settled < _timestamp_value(start.deadline_at):
            raise ReceiptConflictError("deadline outcome precedes the deadline")


def _call_id_digest(call_ids: tuple[str, ...]) -> str:
    """Bind an ordered call-ID list to one fixed-width digest.

    The digest is what keeps the bounded checkpoint tamper-evident: a reader who
    replays the ledger rebuilds the same ordered list and can prove agreement, or
    prove disagreement, without the record carrying the list itself.
    """

    payload = json.dumps(list(call_ids), separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _totals_dict(totals: UsageTotals) -> dict[str, Any]:
    """Render the durable cumulative checkpoint at a size independent of history.

    Schema v1 embedded ``unsettled_call_ids`` and ``incomplete_usage_call_ids``
    in EVERY settlement and reconciliation record. Both lists are legitimately
    long-lived -- an unsettled call stays listed until it settles, and a call
    whose provider never reported usage stays listed until a reconciliation
    supplies it -- so each record grew by ~13 bytes per outstanding call. A
    shared session ledger reached 33,054 bytes in one record against the
    32,768-byte bound and every further append failed with LedgerCapacityError,
    which is a ledger that stops recording because it recorded too much.

    The counts and digests below are bounded. Nothing is lost: every call ID is
    still durable in its own start/settlement record, ``summary()`` still
    enumerates both lists by replay, and the digest still proves whether that
    replay agrees with what the writer committed. A reader who disagrees learns
    it here; a reader who wants the names reads the records.
    """

    return {
        "settled_calls": totals.settled_calls,
        "unsettled_calls": len(totals.unsettled_call_ids),
        "unsettled_call_ids_sha256": _call_id_digest(totals.unsettled_call_ids),
        "input_tokens": totals.input_tokens,
        "output_tokens": totals.output_tokens,
        "cache_read_tokens": totals.cache_read_tokens,
        "cache_write_tokens": totals.cache_write_tokens,
        "incomplete_usage_calls": len(totals.incomplete_usage_call_ids),
        "incomplete_usage_call_ids_sha256": _call_id_digest(totals.incomplete_usage_call_ids),
        "provider_billing": {
            money.currency: decimal_text(money.amount) for money in totals.provider_billing
        },
        "governance_estimates": {
            money.currency: decimal_text(money.amount) for money in totals.governance_estimates
        },
        "outcomes": dict(totals.outcomes),
    }


def _legacy_totals_dict(totals: UsageTotals) -> dict[str, Any]:
    """Render the schema v1 checkpoint, byte for byte as v1 writers produced it.

    Retained so an existing ledger still verifies against its own records. It is
    never written; ``_totals_dict`` is.
    """

    return {
        "settled_calls": totals.settled_calls,
        "unsettled_call_ids": list(totals.unsettled_call_ids),
        "input_tokens": totals.input_tokens,
        "output_tokens": totals.output_tokens,
        "cache_read_tokens": totals.cache_read_tokens,
        "cache_write_tokens": totals.cache_write_tokens,
        "incomplete_usage_call_ids": list(totals.incomplete_usage_call_ids),
        "provider_billing": {
            money.currency: decimal_text(money.amount) for money in totals.provider_billing
        },
        "governance_estimates": {
            money.currency: decimal_text(money.amount) for money in totals.governance_estimates
        },
        "outcomes": dict(totals.outcomes),
    }


def _verify_cumulative(
    value: Any,
    computed: UsageTotals,
    *,
    schema_version: int,
    event_label: str,
) -> None:
    """Prove a durable checkpoint agrees with the totals replay just rebuilt.

    Comparison is against the canonical rendering of the replayed totals, so a
    record that is malformed, non-canonical, or merely wrong all fail here --
    the checkpoint is never trusted on its own terms.
    """

    expected = (
        _legacy_totals_dict(computed)
        if schema_version == _LEGACY_LIST_SCHEMA_VERSION
        else _totals_dict(computed)
    )
    if not isinstance(value, dict) or set(value) != set(expected):
        raise LedgerCorruptionError("cumulative totals have an invalid schema")
    if value != expected:
        raise LedgerCorruptionError(f"{event_label} cumulative totals do not reconcile")


def _is_genesis_head(head: dict[str, Any]) -> bool:
    """Report the pre-first-record checkpoint under any supported schema version.

    The sidecar of an existing ledger still declares the version it was written
    with; only ``seq`` and ``record_hash`` carry the rollback evidence.
    """

    return head["seq"] == 0 and head["record_hash"] == _GENESIS_HASH


def _money_map(values: tuple[Money, ...]) -> dict[str, Decimal]:
    return {money.currency: money.amount for money in values}


def _money_tuple(values: dict[str, Decimal]) -> tuple[Money, ...]:
    return tuple(Money(currency, amount) for currency, amount in sorted(values.items()))


def _adjust_provider_billing(
    totals: dict[str, Decimal], value: dict[str, Any], direction: int
) -> None:
    billing = _billing_from_dict(value)
    if billing.status != "reported":
        return
    currency = billing.amount.currency
    adjusted = totals.get(currency, Decimal(0)) + direction * billing.amount.amount
    if adjusted or direction > 0:
        totals[currency] = adjusted
    else:
        totals.pop(currency, None)


def _adjust_governance_estimate(
    totals: dict[str, Decimal], value: dict[str, Any], direction: int
) -> None:
    if value["status"] != "estimated":
        return
    currency = value["currency"]
    adjusted = totals.get(currency, Decimal(0)) + direction * Decimal(value["amount"])
    if adjusted or direction > 0:
        totals[currency] = adjusted
    else:
        totals.pop(currency, None)


def _totals_after_start(totals: UsageTotals, call_id: str) -> UsageTotals:
    return UsageTotals(
        settled_calls=totals.settled_calls,
        unsettled_call_ids=(*totals.unsettled_call_ids, call_id),
        input_tokens=totals.input_tokens,
        output_tokens=totals.output_tokens,
        cache_read_tokens=totals.cache_read_tokens,
        cache_write_tokens=totals.cache_write_tokens,
        incomplete_usage_call_ids=totals.incomplete_usage_call_ids,
        provider_billing=totals.provider_billing,
        governance_estimates=totals.governance_estimates,
        outcomes=totals.outcomes,
    )


def _totals_after_settlement(
    totals: UsageTotals,
    *,
    call_id: str,
    settlement: dict[str, Any],
) -> UsageTotals:
    usage = _usage_from_dict(settlement["usage"])
    input_tokens = totals.input_tokens
    output_tokens = totals.output_tokens
    cache_read_tokens = totals.cache_read_tokens
    cache_write_tokens = totals.cache_write_tokens
    incomplete = list(totals.incomplete_usage_call_ids)
    if usage.status == "incomplete":
        incomplete.append(call_id)
    else:
        input_tokens += usage.input_tokens
        output_tokens += usage.output_tokens
        cache_read_tokens += usage.cache_read_tokens or 0
        cache_write_tokens += usage.cache_write_tokens or 0
    provider_billing = _money_map(totals.provider_billing)
    governance = _money_map(totals.governance_estimates)
    _adjust_provider_billing(provider_billing, settlement["provider_billing"], 1)
    _adjust_governance_estimate(governance, settlement["governance_estimate"], 1)
    outcomes = dict(totals.outcomes)
    outcome = settlement["outcome"]
    outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return UsageTotals(
        settled_calls=totals.settled_calls + 1,
        unsettled_call_ids=tuple(
            existing for existing in totals.unsettled_call_ids if existing != call_id
        ),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        incomplete_usage_call_ids=tuple(incomplete),
        provider_billing=_money_tuple(provider_billing),
        governance_estimates=_money_tuple(governance),
        outcomes=tuple(sorted(outcomes.items())),
    )


def _totals_after_reconciliation(
    totals: UsageTotals,
    *,
    call_id: str,
    previous: dict[str, Any],
    replacement: dict[str, Any],
) -> UsageTotals:
    input_tokens = totals.input_tokens
    output_tokens = totals.output_tokens
    cache_read_tokens = totals.cache_read_tokens
    cache_write_tokens = totals.cache_write_tokens
    incomplete = list(totals.incomplete_usage_call_ids)
    if previous["usage"] != replacement["usage"]:
        old_usage = _usage_from_dict(previous["usage"])
        new_usage = _usage_from_dict(replacement["usage"])
        if old_usage.status == "incomplete":
            incomplete.remove(call_id)
        else:
            input_tokens -= old_usage.input_tokens
            output_tokens -= old_usage.output_tokens
            cache_read_tokens -= old_usage.cache_read_tokens or 0
            cache_write_tokens -= old_usage.cache_write_tokens or 0
        if new_usage.status == "incomplete":
            incomplete.append(call_id)
        else:
            input_tokens += new_usage.input_tokens
            output_tokens += new_usage.output_tokens
            cache_read_tokens += new_usage.cache_read_tokens or 0
            cache_write_tokens += new_usage.cache_write_tokens or 0
    provider_billing = _money_map(totals.provider_billing)
    if previous["provider_billing"] != replacement["provider_billing"]:
        _adjust_provider_billing(provider_billing, previous["provider_billing"], -1)
        _adjust_provider_billing(provider_billing, replacement["provider_billing"], 1)
    governance = _money_map(totals.governance_estimates)
    if previous["governance_estimate"] != replacement["governance_estimate"]:
        _adjust_governance_estimate(governance, previous["governance_estimate"], -1)
        _adjust_governance_estimate(governance, replacement["governance_estimate"], 1)
    return UsageTotals(
        settled_calls=totals.settled_calls,
        unsettled_call_ids=totals.unsettled_call_ids,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        incomplete_usage_call_ids=tuple(incomplete),
        provider_billing=_money_tuple(provider_billing),
        governance_estimates=_money_tuple(governance),
        outcomes=totals.outcomes,
    )


def _effective_facts(state: _ReplayState, call_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    settlement = state.settlements[call_id]["settlement"]
    reconciliations = state.reconciliations.get(call_id, [])
    facts = reconciliations[-1]["reconciliation"] if reconciliations else settlement
    return settlement, facts


def _compute_totals(
    state: _ReplayState,
    *,
    program_id: str | None = None,
    turn_id: str | None = None,
    phase: str | None = None,
    subsystem: str | None = None,
) -> UsageTotals:
    if all(value is None for value in (program_id, turn_id, phase, subsystem)):
        return state.current_totals
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    incomplete: list[str] = []
    provider_billing: dict[str, Decimal] = {}
    governance: dict[str, Decimal] = {}
    outcomes: dict[str, int] = {}
    selected_starts: list[tuple[int, str]] = []
    selected: list[tuple[int, str]] = []
    for call_id, record in state.starts.items():
        start = record["invocation"]
        if program_id is not None and start["program_id"] != program_id:
            continue
        if turn_id is not None and start["turn_id"] != turn_id:
            continue
        if phase is not None and start["phase"] != phase:
            continue
        if subsystem is not None and start["subsystem"] != subsystem:
            continue
        selected_starts.append((record["seq"], call_id))
        settlement = state.settlements.get(call_id)
        if settlement is not None:
            selected.append((settlement["seq"], call_id))
    unsettled = tuple(
        call_id
        for _sequence, call_id in sorted(selected_starts)
        if call_id not in state.settlements
    )
    for _sequence, call_id in sorted(selected):
        settlement, facts = _effective_facts(state, call_id)
        usage = _usage_from_dict(facts["usage"])
        if usage.status == "incomplete":
            incomplete.append(call_id)
        else:
            input_tokens += usage.input_tokens
            output_tokens += usage.output_tokens
            cache_read_tokens += usage.cache_read_tokens or 0
            cache_write_tokens += usage.cache_write_tokens or 0
        billing = _billing_from_dict(facts["provider_billing"])
        if billing.status == "reported":
            currency = billing.amount.currency
            provider_billing[currency] = (
                provider_billing.get(currency, Decimal(0)) + billing.amount.amount
            )
        estimate = facts["governance_estimate"]
        if estimate["status"] == "estimated":
            currency = estimate["currency"]
            governance[currency] = governance.get(currency, Decimal(0)) + Decimal(
                estimate["amount"]
            )
        outcome = settlement["outcome"]
        outcomes[outcome] = outcomes.get(outcome, 0) + 1
    return UsageTotals(
        settled_calls=len(selected),
        unsettled_call_ids=unsettled,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        incomplete_usage_call_ids=tuple(incomplete),
        provider_billing=tuple(
            Money(currency, amount) for currency, amount in sorted(provider_billing.items())
        ),
        governance_estimates=tuple(
            Money(currency, amount) for currency, amount in sorted(governance.items())
        ),
        outcomes=tuple(sorted(outcomes.items())),
    )


def _canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _record_hash(value: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _semantic_replay_equal(
    existing: dict[str, Any], requested: dict[str, Any], *, ignored: set[str]
) -> bool:
    return {key: value for key, value in existing.items() if key not in ignored} == {
        key: value for key, value in requested.items() if key not in ignored
    }


def _provider_transition_error(
    current_usage: ProviderUsage,
    next_usage: ProviderUsage,
    current_billing: ProviderBillingFacts,
    next_billing: ProviderBillingFacts,
) -> str | None:
    if current_usage.status == "reported" and next_usage != current_usage:
        return "reported provider usage cannot be rewritten"
    if (
        current_usage.status == "incomplete"
        and next_usage.status == "incomplete"
        and next_usage != current_usage
    ):
        return "incomplete provider usage cannot change reason"
    if current_billing.status == "reported" and next_billing != current_billing:
        return "reported provider billing cannot be rewritten"
    if (
        current_billing.status == "unavailable"
        and next_billing.status == "unavailable"
        and next_billing != current_billing
    ):
        return "unavailable provider billing cannot change reason"
    if next_usage == current_usage and next_billing == current_billing:
        return "provider reconciliation does not add facts"
    return None


class InvocationReceiptLedger:
    """Process-safe append-only hash chain of invocation facts."""

    def __init__(
        self,
        path: str | Path,
        *,
        price_registry: PriceRegistry = DEFAULT_PRICE_REGISTRY,
        max_records: int = _DEFAULT_MAX_RECORDS,
        max_record_bytes: int = _DEFAULT_MAX_RECORD_BYTES,
        max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES,
    ) -> None:
        self.path = Path(path).expanduser()
        if not self.path.is_absolute():
            raise LedgerConfigurationError("invocation receipt path must be absolute")
        if not isinstance(price_registry, PriceRegistry):
            raise LedgerConfigurationError("price_registry must be a PriceRegistry")
        self.price_registry = price_registry
        for value, field, minimum in (
            (max_records, "max_records", 1),
            (max_record_bytes, "max_record_bytes", 512),
            (max_file_bytes, "max_file_bytes", 512),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
                raise LedgerConfigurationError(f"{field} is invalid")
        if max_record_bytes > max_file_bytes:
            raise LedgerConfigurationError("record byte bound exceeds file byte bound")
        self.max_records = max_records
        self.max_record_bytes = max_record_bytes
        self.max_file_bytes = max_file_bytes
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.head_path = self.path.with_name(self.path.name + ".head")

    def _prepare_parent(self) -> None:
        try:
            parent_existed = self.path.parent.exists()
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.path.parent.is_symlink() or not self.path.parent.is_dir():
                raise LedgerConfigurationError("invocation receipt parent must be a real directory")
            if not parent_existed:
                os.chmod(self.path.parent, 0o700)
        except LedgerConfigurationError:
            raise
        except OSError as exc:
            raise LedgerConfigurationError("invocation receipt directory is unavailable") from exc

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._prepare_parent()
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(self.lock_path, flags, 0o600)
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise LedgerConfigurationError("invocation receipt lock must be a regular file")
        except LedgerConfigurationError:
            raise
        except OSError as exc:
            raise LedgerConfigurationError("invocation receipt lock is unavailable") from exc
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        except OSError as exc:
            raise InvocationLedgerError("invocation receipt lock failed") from exc
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def _read_unlocked(self) -> _ReplayState:
        if not self.path.exists():
            head = self._read_head_unlocked()
            if head is not None and not _is_genesis_head(head):
                raise LedgerCorruptionError("invocation receipt head exists without its ledger")
            return _ReplayState.empty()
        try:
            if self.path.is_symlink():
                raise LedgerCorruptionError("invocation receipt ledger must not be a symlink")
            file_stat = self.path.stat()
            if not stat.S_ISREG(file_stat.st_mode):
                raise LedgerCorruptionError("invocation receipt ledger must be a regular file")
            if file_stat.st_size > self.max_file_bytes:
                raise LedgerCapacityError("invocation receipt ledger exceeds its byte bound")
            raw = self.path.read_bytes()
        except (LedgerCorruptionError, LedgerCapacityError):
            raise
        except OSError as exc:
            raise LedgerCorruptionError("invocation receipt ledger is unreadable") from exc
        if raw and not raw.endswith(b"\n"):
            raise LedgerCorruptionError("invocation receipt ledger has a partial record")
        lines = raw.splitlines()
        if len(lines) > self.max_records:
            raise LedgerCapacityError("invocation receipt ledger exceeds its record bound")
        state = _ReplayState.empty()
        for expected_sequence, line in enumerate(lines, start=1):
            if len(line) + 1 > self.max_record_bytes:
                raise LedgerCapacityError("invocation receipt record exceeds its byte bound")
            try:
                decoded = line.decode("utf-8")
                record = json.loads(decoded)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise LedgerCorruptionError(
                    "invocation receipt ledger contains invalid JSON"
                ) from exc
            if not isinstance(record, dict):
                raise LedgerCorruptionError("invocation receipt record must be an object")
            if _canonical_json(record) != line:
                raise LedgerCorruptionError("invocation receipt record is not canonical")
            record_hash = record.get("record_hash")
            if not isinstance(record_hash, str) or _SHA256.fullmatch(record_hash) is None:
                raise LedgerCorruptionError("invocation receipt record hash is invalid")
            hash_input = dict(record)
            hash_input.pop("record_hash")
            if _record_hash(hash_input) != record_hash:
                raise LedgerCorruptionError("invocation receipt record hash does not match")
            # Every record declares its own version. A ledger written before the
            # cumulative checkpoint was bounded keeps replaying under its own
            # rules rather than being rewritten, which would break the chain.
            if record.get("schema_version") not in _SUPPORTED_SCHEMA_VERSIONS:
                raise LedgerCorruptionError("invocation receipt schema version is unsupported")
            if record.get("seq") != expected_sequence:
                raise LedgerCorruptionError("invocation receipt sequence is corrupt")
            if record.get("previous_hash") != state.last_hash:
                raise LedgerCorruptionError("invocation receipt hash chain is corrupt")
            self._apply_record(state, record)
            state.records.append(record)
            state.last_hash = record_hash
        self._reconcile_head_unlocked(state)
        return state

    def _read_head_unlocked(self) -> dict[str, Any] | None:
        if not self.head_path.exists():
            return None
        try:
            if self.head_path.is_symlink():
                raise LedgerCorruptionError("invocation receipt head must not be a symlink")
            head_stat = self.head_path.stat()
            if not stat.S_ISREG(head_stat.st_mode) or head_stat.st_size > 512:
                raise LedgerCorruptionError("invocation receipt head is invalid")
            raw = self.head_path.read_bytes()
        except LedgerCorruptionError:
            raise
        except OSError as exc:
            raise LedgerCorruptionError("invocation receipt head is missing or unreadable") from exc
        if not raw.endswith(b"\n"):
            raise LedgerCorruptionError("invocation receipt head is partial")
        try:
            head = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise LedgerCorruptionError("invocation receipt head is invalid JSON") from exc
        if (
            not isinstance(head, dict)
            or set(head) != {"schema_version", "seq", "record_hash"}
            or _canonical_json(head) + b"\n" != raw
            or head["schema_version"] not in _SUPPORTED_SCHEMA_VERSIONS
            or isinstance(head["seq"], bool)
            or not isinstance(head["seq"], int)
            or head["seq"] < 0
            or not isinstance(head["record_hash"], str)
            or _SHA256.fullmatch(head["record_hash"]) is None
        ):
            raise LedgerCorruptionError("invocation receipt head is invalid")
        return head

    def _reconcile_head_unlocked(self, state: _ReplayState) -> None:
        head = self._read_head_unlocked()
        if not state.records:
            if head is None or _is_genesis_head(head):
                return
            raise LedgerCorruptionError("invocation receipt head does not match the durable ledger")
        if head is None or head["seq"] > len(state.records):
            raise LedgerCorruptionError("invocation receipt head does not match the durable ledger")
        checkpoint_hash = (
            _GENESIS_HASH if head["seq"] == 0 else state.records[head["seq"] - 1]["record_hash"]
        )
        if head["record_hash"] != checkpoint_hash:
            raise LedgerCorruptionError("invocation receipt head does not match the durable ledger")
        if head["seq"] < len(state.records):
            self._write_head_unlocked(len(state.records), state.last_hash)

    def _write_head_unlocked(self, sequence: int, record_hash: str) -> None:
        head = {
            "schema_version": RECEIPT_SCHEMA_VERSION,
            "seq": sequence,
            "record_hash": record_hash,
        }
        payload = _canonical_json(head) + b"\n"
        temporary = self.head_path.with_name(
            f".{self.head_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        )
        descriptor = -1
        try:
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short invocation receipt head write")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, self.head_path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError as exc:
            raise InvocationLedgerError("invocation receipt head is not durably writable") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def _apply_record(self, state: _ReplayState, record: dict[str, Any]) -> None:
        event = record.get("event")
        common = {"schema_version", "event", "seq", "previous_hash", "record_hash"}
        if event == "invocation_started":
            if set(record) != common | {"invocation"}:
                raise LedgerCorruptionError("start receipt has an invalid schema")
            self._apply_start(state, record)
            return
        if event == "invocation_settled":
            if set(record) != common | {"settlement", "cumulative"}:
                raise LedgerCorruptionError("settlement receipt has an invalid schema")
            self._apply_settlement(state, record)
            return
        if event == "invocation_provider_reconciled":
            if set(record) != common | {"reconciliation", "cumulative"}:
                raise LedgerCorruptionError("provider reconciliation has an invalid schema")
            self._apply_provider_reconciliation(state, record)
            return
        raise LedgerCorruptionError("invocation receipt event is unsupported")

    def _apply_start(self, state: _ReplayState, record: dict[str, Any]) -> None:
        raw = record["invocation"]
        if not isinstance(raw, dict):
            raise LedgerCorruptionError("invocation start is invalid")
        try:
            start = InvocationStart(**raw)
        except (TypeError, ValueError) as exc:
            raise LedgerCorruptionError("invocation start is invalid") from exc
        if _start_dict(start) != raw:
            raise LedgerCorruptionError("invocation start is not canonical")
        if start.call_id in state.starts:
            raise LedgerCorruptionError("invocation call ID is duplicated")
        if start.idempotency_key in state.idempotency:
            raise LedgerCorruptionError("invocation idempotency key is duplicated")
        if start.retry_parent_call_id is not None:
            parent_record = state.starts.get(start.retry_parent_call_id)
            parent_settlement = state.settlements.get(start.retry_parent_call_id)
            if parent_record is None or parent_settlement is None:
                raise LedgerCorruptionError("retry parent is not durably settled")
            parent = parent_record["invocation"]
            if any(
                parent[field] != raw[field]
                for field in ("program_id", "turn_id", "phase", "subsystem")
            ):
                raise LedgerCorruptionError("retry lineage crosses invocation scope")
            if any(
                parent[field] != raw[field]
                for field in ("prompt_sha256", "schema_sha256", "tool_sha256")
            ):
                raise LedgerCorruptionError("retry lineage changed request bindings")
            if parent["attempt"] >= start.attempt:
                raise LedgerCorruptionError("retry attempts are not monotonic")
            if parent_settlement["settlement"]["outcome"] == "succeeded":
                raise LedgerCorruptionError("a succeeded invocation cannot be retried")
            if _timestamp_value(start.started_at) < _timestamp_value(
                parent_settlement["settlement"]["settled_at"]
            ):
                raise LedgerCorruptionError("retry begins before its parent settled")
        state.starts[start.call_id] = record
        state.idempotency[start.idempotency_key] = start.call_id
        state.current_totals = _totals_after_start(state.current_totals, start.call_id)

    def _apply_settlement(self, state: _ReplayState, record: dict[str, Any]) -> None:
        value = record["settlement"]
        if not isinstance(value, dict) or set(value) != {
            "call_id",
            "settled_at",
            "outcome",
            "usage",
            "response_sha256",
            "provider_billing",
            "governance_estimate",
            "cancellation",
            "error_type",
        }:
            raise LedgerCorruptionError("invocation settlement is invalid")
        try:
            usage = _usage_from_dict(value["usage"])
            billing = _billing_from_dict(value["provider_billing"])
            cancellation = _cancellation_from_dict(value["cancellation"])
            estimate = value["governance_estimate"]
            settlement = InvocationSettlement(
                call_id=value["call_id"],
                settled_at=value["settled_at"],
                outcome=value["outcome"],
                usage=usage,
                response_sha256=value["response_sha256"],
                provider_billing=billing,
                price_table_version=estimate["price_table_version"],
                rate_id=estimate["rate_id"],
                cancellation=cancellation,
                error_type=value["error_type"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LedgerCorruptionError("invocation settlement is invalid") from exc
        start_record = state.starts.get(settlement.call_id)
        if start_record is None:
            raise LedgerCorruptionError("invocation settlement has no start")
        if settlement.call_id in state.settlements:
            raise LedgerCorruptionError("invocation settlement is duplicated")
        start = InvocationStart(**start_record["invocation"])
        try:
            _validate_timing(
                start,
                settled_at=settlement.settled_at,
                outcome=settlement.outcome,
                cancellation=settlement.cancellation,
            )
        except ReceiptConflictError as exc:
            raise LedgerCorruptionError("invocation settlement timing is invalid") from exc
        _validate_governance_estimate(
            self.price_registry,
            value=value["governance_estimate"],
            start=start,
            usage=usage,
        )
        expected = _settlement_dict(self.price_registry, start=start, settlement=settlement)
        if expected != value:
            raise LedgerCorruptionError("invocation settlement is not canonical")
        state.settlements[settlement.call_id] = record
        computed = _totals_after_settlement(
            state.current_totals,
            call_id=settlement.call_id,
            settlement=value,
        )
        _verify_cumulative(
            record["cumulative"],
            computed,
            schema_version=record["schema_version"],
            event_label="settlement",
        )
        state.current_totals = computed
        state.last_cumulative = computed

    def _apply_provider_reconciliation(self, state: _ReplayState, record: dict[str, Any]) -> None:
        value = record["reconciliation"]
        if not isinstance(value, dict) or set(value) != {
            "call_id",
            "reconciled_at",
            "usage",
            "provider_billing",
            "governance_estimate",
            "previous_facts_record_hash",
        }:
            raise LedgerCorruptionError("provider reconciliation is invalid")
        try:
            call_id = _identifier(value["call_id"], "call_id")
            reconciled_at = _canonical_timestamp(value["reconciled_at"], "reconciled_at")
            usage = _usage_from_dict(value["usage"])
            billing = _billing_from_dict(value["provider_billing"])
        except (TypeError, ValueError) as exc:
            raise LedgerCorruptionError("provider reconciliation is invalid") from exc
        settlement_record = state.settlements.get(call_id)
        start_record = state.starts.get(call_id)
        if settlement_record is None or start_record is None:
            raise LedgerCorruptionError("provider reconciliation has no settlement")
        history = state.reconciliations.get(call_id, [])
        previous_record = history[-1] if history else settlement_record
        previous = previous_record["reconciliation"] if history else settlement_record["settlement"]
        if value["previous_facts_record_hash"] != previous_record["record_hash"]:
            raise LedgerCorruptionError("provider reconciliation is not bound to prior facts")
        previous_at = previous["reconciled_at"] if history else previous["settled_at"]
        if _timestamp_value(reconciled_at) < _timestamp_value(previous_at):
            raise LedgerCorruptionError("provider reconciliation precedes prior facts")
        current_usage = _usage_from_dict(previous["usage"])
        current_billing = _billing_from_dict(previous["provider_billing"])
        transition_error = _provider_transition_error(
            current_usage, usage, current_billing, billing
        )
        if transition_error is not None:
            raise LedgerCorruptionError(
                f"provider reconciliation transition is invalid: {transition_error}"
            )
        original = settlement_record["settlement"]
        start = InvocationStart(**start_record["invocation"])
        _validate_governance_estimate(
            self.price_registry,
            value=value["governance_estimate"],
            start=start,
            usage=usage,
        )
        if (
            value["governance_estimate"]["price_table_version"]
            != original["governance_estimate"]["price_table_version"]
            or value["governance_estimate"]["rate_id"] != original["governance_estimate"]["rate_id"]
        ):
            raise LedgerCorruptionError("usage reconciliation changed its price binding")
        canonical = {
            "call_id": call_id,
            "reconciled_at": reconciled_at,
            "usage": _usage_dict(usage),
            "provider_billing": _billing_dict(billing),
            "governance_estimate": value["governance_estimate"],
            "previous_facts_record_hash": previous_record["record_hash"],
        }
        if canonical != value:
            raise LedgerCorruptionError("provider reconciliation is not canonical")
        state.reconciliations.setdefault(call_id, []).append(record)
        computed = _totals_after_reconciliation(
            state.current_totals,
            call_id=call_id,
            previous=previous,
            replacement=value,
        )
        _verify_cumulative(
            record["cumulative"],
            computed,
            schema_version=record["schema_version"],
            event_label="reconciled",
        )
        state.current_totals = computed
        state.last_cumulative = computed

    def _append_record_unlocked(
        self, state: _ReplayState, *, event: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if len(state.records) >= self.max_records:
            raise LedgerCapacityError("invocation receipt record bound would be exceeded")
        record = {
            "schema_version": RECEIPT_SCHEMA_VERSION,
            "event": event,
            "seq": len(state.records) + 1,
            "previous_hash": state.last_hash,
            **payload,
        }
        record["record_hash"] = _record_hash(record)
        encoded = _canonical_json(record) + b"\n"
        if len(encoded) > self.max_record_bytes:
            # Name the event and the sizes. "byte bound would be exceeded" alone tells
            # a reader neither WHICH record overflowed nor by how much, so the only way
            # to find out was to instrument the ledger by hand -- which is what this
            # message exists to prevent.
            largest = max(
                (
                    (len(_canonical_json(value)), key)
                    for key, value in record.items()
                ),
                default=(0, "<none>"),
            )
            raise LedgerCapacityError(
                f"invocation receipt record byte bound would be exceeded: event "
                f"{event!r} encodes to {len(encoded)} bytes against a "
                f"{self.max_record_bytes}-byte bound; largest field is "
                f"{largest[1]!r} at {largest[0]} bytes"
            )
        current_size = self.path.stat().st_size if self.path.exists() else 0
        if current_size + len(encoded) > self.max_file_bytes:
            raise LedgerCapacityError("invocation receipt file byte bound would be exceeded")
        if not state.records and not self.head_path.exists():
            self._write_head_unlocked(0, _GENESIS_HASH)
        existed = self.path.exists()
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = -1
        try:
            descriptor = os.open(self.path, flags, 0o600)
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise LedgerCorruptionError("invocation receipt ledger must be a regular file")
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short invocation receipt write")
                view = view[written:]
            os.fsync(descriptor)
            if not existed:
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            self._write_head_unlocked(record["seq"], record["record_hash"])
        except LedgerCorruptionError:
            raise
        except OSError as exc:
            raise InvocationLedgerError(
                "invocation receipt ledger is not durably writable"
            ) from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        return record

    def start(self, invocation: InvocationStart) -> EventReceipt:
        """Durably begin a call, deduplicating a semantically identical replay."""

        if not isinstance(invocation, InvocationStart):
            raise TypeError("invocation must be InvocationStart")
        requested = _start_dict(invocation)
        with self._locked():
            state = self._read_unlocked()
            by_call = state.starts.get(invocation.call_id)
            if (
                by_call is not None
                and by_call["invocation"]["idempotency_key"] != invocation.idempotency_key
            ):
                raise ReceiptConflictError("call ID already belongs to another invocation")
            existing_call_id = state.idempotency.get(invocation.idempotency_key)
            if existing_call_id is not None:
                existing = state.starts[existing_call_id]
                if not _semantic_replay_equal(
                    existing["invocation"],
                    requested,
                    ignored={"call_id", "started_at"},
                ):
                    raise ReceiptConflictError(
                        "idempotency key already belongs to different invocation facts"
                    )
                return EventReceipt(
                    event="invocation_started",
                    call_id=existing_call_id,
                    sequence=existing["seq"],
                    record_hash=existing["record_hash"],
                    appended=False,
                )
            if invocation.retry_parent_call_id is not None:
                parent_start = state.starts.get(invocation.retry_parent_call_id)
                parent_settlement = state.settlements.get(invocation.retry_parent_call_id)
                if parent_start is None or parent_settlement is None:
                    raise ReceiptConflictError("retry parent is not durably settled")
                if any(
                    parent_start["invocation"][field] != requested[field]
                    for field in ("program_id", "turn_id", "phase", "subsystem")
                ):
                    raise ReceiptConflictError("retry lineage crosses invocation scope")
                if any(
                    parent_start["invocation"][field] != requested[field]
                    for field in ("prompt_sha256", "schema_sha256", "tool_sha256")
                ):
                    raise ReceiptConflictError("retry lineage changed request bindings")
                if (
                    parent_start["invocation"]["attempt"] >= invocation.attempt
                    or parent_settlement["settlement"]["outcome"] == "succeeded"
                ):
                    raise ReceiptConflictError("retry lineage is invalid")
                if _timestamp_value(invocation.started_at) < _timestamp_value(
                    parent_settlement["settlement"]["settled_at"]
                ):
                    raise ReceiptConflictError("retry begins before its parent settled")
            record = self._append_record_unlocked(
                state, event="invocation_started", payload={"invocation": requested}
            )
        return EventReceipt(
            event="invocation_started",
            call_id=invocation.call_id,
            sequence=record["seq"],
            record_hash=record["record_hash"],
            appended=True,
        )

    def settle(self, settlement: InvocationSettlement) -> EventReceipt:
        """Append one terminal settlement, or verify and deduplicate its replay."""

        if not isinstance(settlement, InvocationSettlement):
            raise TypeError("settlement must be InvocationSettlement")
        with self._locked():
            state = self._read_unlocked()
            start_record = state.starts.get(settlement.call_id)
            if start_record is None:
                raise ReceiptConflictError("invocation must be started before settlement")
            start = InvocationStart(**start_record["invocation"])
            requested = _settlement_dict(self.price_registry, start=start, settlement=settlement)
            existing = state.settlements.get(settlement.call_id)
            if existing is not None:
                if not _semantic_replay_equal(
                    existing["settlement"], requested, ignored={"settled_at"}
                ):
                    raise ReceiptConflictError("settlement conflicts with already-durable facts")
                return EventReceipt(
                    event="invocation_settled",
                    call_id=settlement.call_id,
                    sequence=existing["seq"],
                    record_hash=existing["record_hash"],
                    appended=False,
                    cumulative=_compute_totals(state),
                )
            _validate_timing(
                start,
                settled_at=settlement.settled_at,
                outcome=settlement.outcome,
                cancellation=settlement.cancellation,
            )
            cumulative = _totals_after_settlement(
                state.current_totals,
                call_id=settlement.call_id,
                settlement=requested,
            )
            record = self._append_record_unlocked(
                state,
                event="invocation_settled",
                payload={
                    "settlement": requested,
                    "cumulative": _totals_dict(cumulative),
                },
            )
        return EventReceipt(
            event="invocation_settled",
            call_id=settlement.call_id,
            sequence=record["seq"],
            record_hash=record["record_hash"],
            appended=True,
            cumulative=cumulative,
        )

    def reconcile_usage(
        self,
        *,
        call_id: str,
        reconciled_at: str,
        usage: ProviderUsage,
        provider_billing: ProviderBillingFacts | None = None,
    ) -> EventReceipt:
        """Append provider usage while optionally reconciling billing too."""

        if not isinstance(usage, ProviderUsage) or usage.status != "reported":
            raise ValueError("reconciled usage must be provider-reported")
        return self.reconcile_provider_facts(
            call_id=call_id,
            reconciled_at=reconciled_at,
            usage=usage,
            provider_billing=provider_billing,
        )

    def reconcile_billing(
        self,
        *,
        call_id: str,
        reconciled_at: str,
        provider_billing: ProviderBillingFacts,
    ) -> EventReceipt:
        """Append provider billing after usage or an invoice settles later."""

        if (
            not isinstance(provider_billing, ProviderBillingFacts)
            or provider_billing.status != "reported"
        ):
            raise ValueError("reconciled billing must be provider-reported")
        return self.reconcile_provider_facts(
            call_id=call_id,
            reconciled_at=reconciled_at,
            provider_billing=provider_billing,
        )

    def reconcile_provider_facts(
        self,
        *,
        call_id: str,
        reconciled_at: str,
        usage: ProviderUsage | None = None,
        provider_billing: ProviderBillingFacts | None = None,
    ) -> EventReceipt:
        """Append one monotonic provider-fact improvement or verify its replay."""

        call_id = _identifier(call_id, "call_id")
        reconciled_at = _canonical_timestamp(reconciled_at, "reconciled_at")
        if usage is not None and not isinstance(usage, ProviderUsage):
            raise ValueError("usage must be ProviderUsage or None")
        if provider_billing is not None and not isinstance(provider_billing, ProviderBillingFacts):
            raise ValueError("provider_billing must be ProviderBillingFacts or None")
        if usage is None and provider_billing is None:
            raise ValueError("provider reconciliation must add usage or billing")
        with self._locked():
            state = self._read_unlocked()
            settlement_record = state.settlements.get(call_id)
            start_record = state.starts.get(call_id)
            if settlement_record is None or start_record is None:
                raise ReceiptConflictError("provider reconciliation requires a settlement")
            original = settlement_record["settlement"]
            history = state.reconciliations.get(call_id, [])
            previous_record = history[-1] if history else settlement_record
            previous = previous_record["reconciliation"] if history else original
            current_usage = _usage_from_dict(previous["usage"])
            current_billing = _billing_from_dict(previous["provider_billing"])
            effective_usage = usage or current_usage
            effective_billing = provider_billing or current_billing
            start = InvocationStart(**start_record["invocation"])
            binding = original["governance_estimate"]
            candidate_usage = _usage_dict(effective_usage)
            candidate_billing = _billing_dict(effective_billing)
            candidate_estimate = _governance_estimate(
                self.price_registry,
                start=start,
                usage=effective_usage,
                price_table_version=binding["price_table_version"],
                rate_id=binding["rate_id"],
            )
            for historical_record in reversed(history):
                historical = historical_record["reconciliation"]
                if (
                    historical["usage"] == candidate_usage
                    and historical["provider_billing"] == candidate_billing
                    and historical["governance_estimate"] == candidate_estimate
                ):
                    return EventReceipt(
                        event="invocation_provider_reconciled",
                        call_id=call_id,
                        sequence=historical_record["seq"],
                        record_hash=historical_record["record_hash"],
                        appended=False,
                        cumulative=state.current_totals,
                    )
            transition_error = _provider_transition_error(
                current_usage,
                effective_usage,
                current_billing,
                effective_billing,
            )
            if transition_error is not None:
                raise ReceiptConflictError(transition_error)
            requested = {
                "call_id": call_id,
                "reconciled_at": reconciled_at,
                "usage": candidate_usage,
                "provider_billing": candidate_billing,
                "governance_estimate": candidate_estimate,
                "previous_facts_record_hash": previous_record["record_hash"],
            }
            previous_at = previous["reconciled_at"] if history else previous["settled_at"]
            if _timestamp_value(reconciled_at) < _timestamp_value(previous_at):
                raise ReceiptConflictError("provider reconciliation precedes prior facts")
            cumulative = _totals_after_reconciliation(
                state.current_totals,
                call_id=call_id,
                previous=previous,
                replacement=requested,
            )
            record = self._append_record_unlocked(
                state,
                event="invocation_provider_reconciled",
                payload={
                    "reconciliation": requested,
                    "cumulative": _totals_dict(cumulative),
                },
            )
        return EventReceipt(
            event="invocation_provider_reconciled",
            call_id=call_id,
            sequence=record["seq"],
            record_hash=record["record_hash"],
            appended=True,
            cumulative=cumulative,
        )

    def summary(
        self,
        *,
        program_id: str | None = None,
        turn_id: str | None = None,
        phase: str | None = None,
        subsystem: str | None = None,
    ) -> UsageTotals:
        """Reconstruct exact effective totals, optionally scoped to canonical IDs."""

        filters = {
            "program_id": program_id,
            "turn_id": turn_id,
            "phase": phase,
            "subsystem": subsystem,
        }
        for field, value in filters.items():
            if value is not None:
                filters[field] = _identifier(value, field)
        with self._locked():
            state = self._read_unlocked()
            return _compute_totals(state, **filters)

    def public_summary(self, **filters: str | None) -> dict[str, Any]:
        """Project only bounded IDs, totals, outcomes, and incomplete-call warnings."""

        allowed = {"program_id", "turn_id", "phase", "subsystem"}
        if set(filters) - allowed:
            raise TypeError("unsupported summary filter")
        return self.summary(**filters).to_public_dict()

    def retry_lineage(self, call_id: str) -> tuple[str, ...]:
        """Return the exact root-to-attempt call lineage."""

        call_id = _identifier(call_id, "call_id")
        with self._locked():
            state = self._read_unlocked()
            if call_id not in state.starts:
                raise KeyError("invocation call ID is not present")
            lineage: list[str] = []
            current: str | None = call_id
            while current is not None:
                lineage.append(current)
                current = state.starts[current]["invocation"]["retry_parent_call_id"]
            return tuple(reversed(lineage))

    def reconcile_terminal(self, expected: UsageTotals | None = None) -> TerminalReconciliation:
        """Rebuild terminal totals and expose every exact expectation mismatch."""

        if expected is not None and not isinstance(expected, UsageTotals):
            raise TypeError("expected must be UsageTotals or None")
        with self._locked():
            state = self._read_unlocked()
            computed = _compute_totals(state)
            durable_expected = (
                expected if expected is not None else state.last_cumulative or UsageTotals.empty()
            )
            discrepancies = _compare_totals(durable_expected, computed)
            if computed.unsettled_call_ids and not any(
                item.startswith("unsettled_call_ids:") for item in discrepancies
            ):
                discrepancies = (
                    *discrepancies,
                    "unsettled_call_ids: terminal reconciliation requires every "
                    f"started call to settle, found {computed.unsettled_call_ids!r}",
                )
            return TerminalReconciliation(
                ok=not discrepancies,
                computed=computed,
                expected=durable_expected,
                discrepancies=discrepancies,
                record_count=len(state.records),
                terminal_record_hash=state.last_hash,
            )


def _compare_totals(expected: UsageTotals, computed: UsageTotals) -> tuple[str, ...]:
    discrepancies: list[str] = []
    scalar_fields = (
        "settled_calls",
        "unsettled_call_ids",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "incomplete_usage_call_ids",
        "provider_billing",
        "governance_estimates",
        "outcomes",
    )
    for field in scalar_fields:
        expected_value = getattr(expected, field)
        computed_value = getattr(computed, field)
        if expected_value != computed_value:
            discrepancies.append(
                f"{field}: expected {expected_value!r}, computed {computed_value!r}"
            )
    return tuple(discrepancies)
