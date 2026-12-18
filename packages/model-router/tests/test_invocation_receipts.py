"""Focused durability and accounting tests for invocation receipt schema v1."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

import model_router.invocation_receipts as receipt_module
from model_router.calllog import CallLog
from model_router.invocation_receipts import (
    CancellationFacts,
    InvocationReceiptLedger,
    InvocationSettlement,
    InvocationStart,
    LedgerCapacityError,
    LedgerCorruptionError,
    InvocationLedgerError,
    ProviderBillingFacts,
    ProviderUsage,
    ReceiptConflictError,
    sha256_digest,
)
from model_router.pricing import (
    Money,
    PriceRegistry,
    PriceRegistryError,
    PriceTable,
    TokenPrice,
)
from model_router.router import PRICES


PRICE_VERSION = "governance-2026-07-26"
RATE_ID = "zai-glm-5"
PROMPT_HASH = sha256_digest("private prompt that must never be stored")
SCHEMA_HASH = sha256_digest('{"type":"object"}')
TOOL_HASH = sha256_digest("bounded-tool-schema")


def _registry(
    *,
    currency: str = "USD",
    input_price: str = "0.5",
    output_price: str = "2",
    rounding_decimal_places: int = 6,
) -> PriceRegistry:
    return PriceRegistry(
        (
            PriceTable(
                version=PRICE_VERSION,
                effective_date="2026-07-26",
                currency=currency,
                rounding_decimal_places=rounding_decimal_places,
                rates=(
                    TokenPrice(
                        rate_id=RATE_ID,
                        provider_id="zai",
                        model_id="glm-5",
                        input_per_million=Decimal(input_price),
                        output_per_million=Decimal(output_price),
                        cache_read_per_million=Decimal("0.1"),
                        cache_write_per_million=Decimal("0.25"),
                    ),
                ),
            ),
        )
    )


def _start(
    call_id: str,
    idempotency_key: str,
    *,
    program_id: str = "program-1",
    turn_id: str = "turn-1",
    phase: str = "planning",
    subsystem: str = "requirements",
    attempt: int = 0,
    retry_parent_call_id: str | None = None,
    second: int = 0,
    deadline_at: str = "2026-07-26T12:10:00Z",
    cancellation_supported: bool = True,
) -> InvocationStart:
    return InvocationStart(
        program_id=program_id,
        turn_id=turn_id,
        phase=phase,
        subsystem=subsystem,
        attempt=attempt,
        call_id=call_id,
        idempotency_key=idempotency_key,
        retry_parent_call_id=retry_parent_call_id,
        provider_id="zai",
        model_id="glm-5",
        prompt_sha256=PROMPT_HASH,
        schema_sha256=SCHEMA_HASH,
        tool_sha256=TOOL_HASH,
        deadline_at=deadline_at,
        cancellation_supported=cancellation_supported,
        started_at=f"2026-07-26T12:00:{second:02d}Z",
    )


def _settlement(
    call_id: str,
    *,
    second: int = 5,
    outcome: str = "succeeded",
    usage: ProviderUsage | None = None,
    provider_billing: ProviderBillingFacts | None = None,
    cancellation: CancellationFacts = CancellationFacts(),
    error_type: str | None = None,
) -> InvocationSettlement:
    return InvocationSettlement(
        call_id=call_id,
        settled_at=f"2026-07-26T12:00:{second:02d}Z",
        outcome=outcome,
        usage=usage or ProviderUsage.reported(input_tokens=3, output_tokens=4),
        response_sha256=sha256_digest(f"provider response for {call_id}"),
        provider_billing=provider_billing
        or ProviderBillingFacts.unavailable("provider_did_not_report"),
        price_table_version=PRICE_VERSION,
        rate_id=RATE_ID,
        cancellation=cancellation,
        error_type=error_type,
    )


def _canonical_record_hash(record: dict[str, object]) -> str:
    payload = dict(record)
    payload.pop("record_hash")
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _unique_writer(path: str, index: int) -> None:
    ledger = InvocationReceiptLedger(Path(path), price_registry=_registry())
    call_id = f"call-{index}"
    ledger.start(
        _start(
            call_id,
            f"idempotency-{index}",
            subsystem=f"subsystem-{index}",
        )
    )
    ledger.settle(
        _settlement(
            call_id,
            usage=ProviderUsage.reported(input_tokens=1, output_tokens=2),
        )
    )


def _duplicate_writer(path: str, index: int) -> str:
    ledger = InvocationReceiptLedger(Path(path), price_registry=_registry())
    started = ledger.start(_start(f"candidate-{index}", "shared-idempotency"))
    ledger.settle(
        _settlement(
            started.call_id,
            usage=ProviderUsage.reported(input_tokens=7, output_tokens=11),
        )
    )
    return started.call_id


def test_restart_and_idempotent_replay_do_not_double_count(tmp_path: Path) -> None:
    path = tmp_path / "receipts-v1.jsonl"
    first = InvocationReceiptLedger(path, price_registry=_registry())
    started = first.start(_start("call-original", "idempotency-1"))
    settled = first.settle(_settlement("call-original"))
    assert started.appended is True
    assert settled.appended is True

    reopened = InvocationReceiptLedger(path, price_registry=_registry())
    replayed_start = reopened.start(_start("call-regenerated", "idempotency-1", second=1))
    replayed_settlement = reopened.settle(
        replace(_settlement("call-original"), settled_at="2026-07-26T12:00:06Z")
    )

    assert replayed_start.call_id == "call-original"
    assert replayed_start.appended is False
    assert replayed_settlement.appended is False
    assert reopened.summary().settled_calls == 1
    assert reopened.summary().input_tokens == 3
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_restart_exposes_unsettled_call_as_terminal_discrepancy(tmp_path: Path) -> None:
    path = tmp_path / "unsettled.jsonl"
    InvocationReceiptLedger(path, price_registry=_registry()).start(
        _start("call-unsettled", "key-unsettled")
    )

    reopened = InvocationReceiptLedger(path, price_registry=_registry())
    assert reopened.summary().unsettled_call_ids == ("call-unsettled",)
    public = reopened.public_summary()
    assert public["usage_incomplete"] is True
    assert public["usage_attention_call_ids"] == ["call-unsettled"]
    assert public["unsettled_call_ids"] == ["call-unsettled"]
    report = reopened.reconcile_terminal(reopened.summary())
    assert report.ok is False
    assert len(report.discrepancies) == 1
    assert report.discrepancies[0].startswith("unsettled_call_ids:")

    reopened.settle(
        _settlement(
            "call-unsettled",
            usage=ProviderUsage.incomplete("indeterminate"),
            outcome="failed",
            error_type="ProcessRestarted",
        )
    )
    assert reopened.reconcile_terminal().ok is True
    assert reopened.summary().unsettled_call_ids == ()
    assert reopened.summary().incomplete_usage_call_ids == ("call-unsettled",)


def test_idempotency_replay_rejects_changed_request_facts(tmp_path: Path) -> None:
    ledger = InvocationReceiptLedger(tmp_path / "receipts.jsonl", price_registry=_registry())
    ledger.start(_start("call-1", "same-key"))

    with pytest.raises(ReceiptConflictError, match="different invocation facts"):
        ledger.start(
            replace(
                _start("call-2", "same-key"),
                prompt_sha256=sha256_digest("a different prompt"),
            )
        )


def test_retry_lineage_is_scoped_monotonic_and_durable(tmp_path: Path) -> None:
    path = tmp_path / "retries.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-root", "key-root"))
    ledger.settle(
        _settlement(
            "call-root",
            outcome="failed",
            usage=ProviderUsage.incomplete("provider_error_before_usage"),
            error_type="ProviderTimeout",
        )
    )
    with pytest.raises(ReceiptConflictError, match="before its parent settled"):
        ledger.start(
            _start(
                "call-early-retry",
                "key-early-retry",
                attempt=1,
                retry_parent_call_id="call-root",
                second=4,
            )
        )
    with pytest.raises(ReceiptConflictError, match="changed request bindings"):
        ledger.start(
            replace(
                _start(
                    "call-changed-retry",
                    "key-changed-retry",
                    attempt=1,
                    retry_parent_call_id="call-root",
                    second=6,
                ),
                tool_sha256=sha256_digest("different tool binding"),
            )
        )
    ledger.start(
        _start(
            "call-retry",
            "key-retry",
            attempt=1,
            retry_parent_call_id="call-root",
            second=6,
        )
    )
    ledger.settle(_settlement("call-retry", second=8))

    reopened = InvocationReceiptLedger(path, price_registry=_registry())
    assert reopened.retry_lineage("call-retry") == ("call-root", "call-retry")
    assert reopened.summary().incomplete_usage_call_ids == ("call-root",)

    with pytest.raises(ReceiptConflictError, match="retry lineage is invalid"):
        reopened.start(
            _start(
                "call-invalid-retry",
                "key-invalid-retry",
                attempt=2,
                retry_parent_call_id="call-retry",
                second=9,
            )
        )


def test_missing_usage_is_exact_then_provider_reconciliation_counts_once(
    tmp_path: Path,
) -> None:
    path = tmp_path / "missing-usage.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-missing", "key-missing"))
    ledger.settle(
        _settlement(
            "call-missing",
            usage=ProviderUsage.incomplete("provider_omitted"),
            provider_billing=ProviderBillingFacts.unavailable("not_yet_reconciled"),
        )
    )

    before = ledger.public_summary()
    assert before["usage_incomplete"] is True
    assert before["incomplete_usage_call_ids"] == ["call-missing"]
    assert before["tokens"] == {
        "input": 0,
        "output": 0,
        "cache_read": 0,
        "cache_write": 0,
    }

    billing = ProviderBillingFacts.reported(
        Money("EUR", Decimal("0.000004")),
        reference_sha256=sha256_digest("safe billing reference"),
    )
    reconciled = ledger.reconcile_usage(
        call_id="call-missing",
        reconciled_at="2026-07-26T12:01:00Z",
        usage=ProviderUsage.reported(
            input_tokens=5,
            output_tokens=7,
            cache_read_tokens=2,
            cache_write_tokens=1,
        ),
        provider_billing=billing,
    )
    replay = InvocationReceiptLedger(path, price_registry=_registry()).reconcile_usage(
        call_id="call-missing",
        reconciled_at="2026-07-26T12:02:00Z",
        usage=ProviderUsage.reported(
            input_tokens=5,
            output_tokens=7,
            cache_read_tokens=2,
            cache_write_tokens=1,
        ),
        provider_billing=billing,
    )

    assert reconciled.appended is True
    assert replay.appended is False
    after = ledger.public_summary()
    assert after["usage_incomplete"] is False
    assert after["incomplete_usage_call_ids"] == []
    assert after["tokens"] == {
        "input": 5,
        "output": 7,
        "cache_read": 2,
        "cache_write": 1,
    }
    assert after["provider_billing_by_currency"] == {"EUR": "0.000004"}
    assert after["governance_estimate_by_currency"] == {"USD": "0.000017"}


def test_late_billing_reconciles_after_complete_or_later_usage_without_double_count(
    tmp_path: Path,
) -> None:
    path = tmp_path / "late-billing.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-complete", "key-complete", subsystem="complete"))
    ledger.settle(
        _settlement(
            "call-complete",
            usage=ProviderUsage.reported(input_tokens=2, output_tokens=3),
            provider_billing=ProviderBillingFacts.unavailable("not_yet_reconciled"),
        )
    )
    complete_billing = ProviderBillingFacts.reported(Money("USD", Decimal("0.01")))
    first_billing = ledger.reconcile_billing(
        call_id="call-complete",
        reconciled_at="2026-07-26T12:01:00Z",
        provider_billing=complete_billing,
    )

    ledger.start(_start("call-staged", "key-staged", subsystem="staged", second=10))
    ledger.settle(
        _settlement(
            "call-staged",
            second=20,
            usage=ProviderUsage.incomplete("provider_omitted"),
            provider_billing=ProviderBillingFacts.unavailable("not_yet_reconciled"),
        )
    )
    staged_unavailable = ProviderBillingFacts.unavailable("not_yet_reconciled")
    usage_reconciliation = ledger.reconcile_usage(
        call_id="call-staged",
        reconciled_at="2026-07-26T12:01:10Z",
        usage=ProviderUsage.reported(input_tokens=5, output_tokens=7),
        provider_billing=staged_unavailable,
    )
    staged_billing = ProviderBillingFacts.reported(Money("USD", Decimal("0.02")))
    second_billing = ledger.reconcile_billing(
        call_id="call-staged",
        reconciled_at="2026-07-26T12:01:20Z",
        provider_billing=staged_billing,
    )
    replay = InvocationReceiptLedger(path, price_registry=_registry()).reconcile_billing(
        call_id="call-staged",
        reconciled_at="2026-07-26T12:02:00Z",
        provider_billing=staged_billing,
    )
    earlier_replay = InvocationReceiptLedger(path, price_registry=_registry()).reconcile_usage(
        call_id="call-staged",
        reconciled_at="2026-07-26T12:02:10Z",
        usage=ProviderUsage.reported(input_tokens=5, output_tokens=7),
        provider_billing=staged_unavailable,
    )

    assert first_billing.appended is True
    assert second_billing.appended is True
    assert replay.appended is False
    assert earlier_replay.appended is False
    assert earlier_replay.sequence == usage_reconciliation.sequence
    totals = ledger.summary()
    assert totals.input_tokens == 7
    assert totals.output_tokens == 10
    assert totals.incomplete_usage_call_ids == ()
    assert totals.provider_billing == (Money("USD", Decimal("0.03")),)
    assert ledger.summary(program_id="program-1") == totals


def test_price_registry_rounding_currency_and_effective_binding_are_explicit(
    tmp_path: Path,
) -> None:
    registry = _registry(currency="CAD", input_price="0.5", output_price="0")
    estimate = registry.estimate(
        version=PRICE_VERSION,
        rate_id=RATE_ID,
        provider_id="zai",
        model_id="glm-5",
        input_tokens=1,
        output_tokens=0,
    )
    assert estimate == Money("CAD", Decimal("0.000001"))

    ledger = InvocationReceiptLedger(tmp_path / "money.jsonl", price_registry=registry)
    ledger.start(_start("call-money", "key-money"))
    ledger.settle(
        _settlement(
            "call-money",
            usage=ProviderUsage.reported(input_tokens=1, output_tokens=0),
            provider_billing=ProviderBillingFacts.reported(Money("EUR", Decimal("0.01"))),
        )
    )
    settlement_record = json.loads(
        (tmp_path / "money.jsonl").read_text(encoding="utf-8").splitlines()[1]
    )
    governance = settlement_record["settlement"]["governance_estimate"]

    assert governance == {
        "status": "estimated",
        "price_table_version": PRICE_VERSION,
        "price_effective_date": "2026-07-26",
        "rate_id": RATE_ID,
        "currency": "CAD",
        "amount": "0.000001",
    }
    assert ledger.public_summary()["provider_billing_by_currency"] == {"EUR": "0.01"}
    assert ledger.public_summary()["governance_estimate_by_currency"] == {"CAD": "0.000001"}
    with pytest.raises(PriceRegistryError, match="does not match"):
        registry.estimate(
            version=PRICE_VERSION,
            rate_id=RATE_ID,
            provider_id="another-provider",
            model_id="glm-5",
            input_tokens=1,
            output_tokens=0,
        )
    with pytest.raises(PriceRegistryError, match="integer digits"):
        Money("USD", Decimal("1e100000"))


def test_cancellation_failure_and_deadline_preserve_last_known_totals(
    tmp_path: Path,
) -> None:
    ledger = InvocationReceiptLedger(tmp_path / "outcomes.jsonl", price_registry=_registry())
    ledger.start(_start("call-known", "key-known", subsystem="known"))
    ledger.settle(
        _settlement(
            "call-known",
            usage=ProviderUsage.reported(input_tokens=13, output_tokens=17),
        )
    )

    ledger.start(_start("call-cancel", "key-cancel", subsystem="cancel", second=10))
    ledger.settle(
        _settlement(
            "call-cancel",
            second=20,
            outcome="cancelled",
            usage=ProviderUsage.incomplete("cancelled_before_usage"),
            cancellation=CancellationFacts(
                requested_at="2026-07-26T12:00:15Z",
                acknowledged_at="2026-07-26T12:00:18Z",
            ),
        )
    )
    ledger.start(_start("call-failure", "key-failure", subsystem="failure", second=21))
    ledger.settle(
        _settlement(
            "call-failure",
            second=30,
            outcome="failed",
            usage=ProviderUsage.incomplete("provider_error_before_usage"),
            error_type="ProviderUnavailable",
        )
    )
    ledger.start(
        _start(
            "call-deadline",
            "key-deadline",
            subsystem="deadline",
            second=31,
            deadline_at="2026-07-26T12:00:35Z",
        )
    )
    ledger.settle(
        _settlement(
            "call-deadline",
            second=40,
            outcome="deadline_exceeded",
            usage=ProviderUsage.incomplete("deadline_before_usage"),
        )
    )

    totals = ledger.summary()
    assert totals.input_tokens == 13
    assert totals.output_tokens == 17
    assert totals.incomplete_usage_call_ids == (
        "call-cancel",
        "call-failure",
        "call-deadline",
    )
    assert dict(totals.outcomes) == {
        "cancelled": 1,
        "deadline_exceeded": 1,
        "failed": 1,
        "succeeded": 1,
    }


def test_settlement_binds_provider_response_digest(tmp_path: Path) -> None:
    path = tmp_path / "response-binding.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-response", "key-response"))
    settlement = _settlement("call-response")
    ledger.settle(settlement)

    durable = json.loads(path.read_text(encoding="utf-8").splitlines()[1])
    assert durable["settlement"]["response_sha256"] == settlement.response_sha256
    assert "provider response" not in path.read_text(encoding="utf-8")
    with pytest.raises(ReceiptConflictError, match="already-durable facts"):
        ledger.settle(
            replace(
                settlement,
                response_sha256=sha256_digest("a different provider response"),
            )
        )
    with pytest.raises(ValueError, match="bind its provider response"):
        replace(settlement, response_sha256=None)


def test_hash_tamper_partial_write_and_semantic_total_corruption_fail_closed(
    tmp_path: Path,
) -> None:
    registry = _registry()
    chain_path = tmp_path / "chain.jsonl"
    ledger = InvocationReceiptLedger(chain_path, price_registry=registry)
    ledger.start(_start("call-chain", "key-chain"))
    ledger.settle(_settlement("call-chain"))
    lines = [json.loads(line) for line in chain_path.read_text(encoding="utf-8").splitlines()]
    lines[0]["invocation"]["provider_id"] = "tampered-provider"
    lines[0]["record_hash"] = _canonical_record_hash(lines[0])
    chain_path.write_text(
        "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerCorruptionError, match="hash chain"):
        InvocationReceiptLedger(chain_path, price_registry=registry).summary()

    semantic_path = tmp_path / "semantic.jsonl"
    semantic = InvocationReceiptLedger(semantic_path, price_registry=registry)
    semantic.start(_start("call-semantic", "key-semantic"))
    semantic.settle(_settlement("call-semantic"))
    semantic_lines = [
        json.loads(line) for line in semantic_path.read_text(encoding="utf-8").splitlines()
    ]
    semantic_lines[-1]["cumulative"]["input_tokens"] += 1
    semantic_lines[-1]["record_hash"] = _canonical_record_hash(semantic_lines[-1])
    semantic_path.write_text(
        "\n".join(
            json.dumps(line, sort_keys=True, separators=(",", ":")) for line in semantic_lines
        )
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerCorruptionError, match="do not reconcile"):
        InvocationReceiptLedger(semantic_path, price_registry=registry).summary()

    partial_path = tmp_path / "partial.jsonl"
    partial = InvocationReceiptLedger(partial_path, price_registry=registry)
    partial.start(_start("call-partial", "key-partial"))
    with partial_path.open("ab") as stream:
        stream.write(b'{"partial":')
    with pytest.raises(LedgerCorruptionError, match="partial record"):
        partial.summary()


def test_external_high_water_detects_clean_suffix_truncation(tmp_path: Path) -> None:
    path = tmp_path / "suffix-truncation.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-first", "key-first", subsystem="first"))
    ledger.settle(_settlement("call-first"))
    ledger.start(_start("call-second", "key-second", subsystem="second", second=10))
    ledger.settle(_settlement("call-second", second=20))
    assert ledger.head_path.exists()

    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:-2]) + "\n", encoding="utf-8")

    with pytest.raises(LedgerCorruptionError, match="head does not match"):
        InvocationReceiptLedger(path, price_registry=_registry()).reconcile_terminal()


def test_matching_prefix_high_water_recovers_fsynced_append_after_head_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "head-crash-window.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-head-recovery", "key-head-recovery"))
    original_write_head = ledger._write_head_unlocked

    def fail_second_checkpoint(sequence: int, record_hash: str) -> None:
        if sequence == 2:
            raise InvocationLedgerError("injected head publication failure")
        original_write_head(sequence, record_hash)

    monkeypatch.setattr(ledger, "_write_head_unlocked", fail_second_checkpoint)
    with pytest.raises(InvocationLedgerError, match="injected"):
        ledger.settle(_settlement("call-head-recovery"))

    recovered = InvocationReceiptLedger(path, price_registry=_registry())
    assert recovered.summary().settled_calls == 1
    head = json.loads(recovered.head_path.read_text(encoding="utf-8"))
    assert head["seq"] == 2
    assert recovered.settle(_settlement("call-head-recovery")).appended is False


def test_record_count_and_record_bytes_are_bounded(tmp_path: Path) -> None:
    count_path = tmp_path / "count-bound.jsonl"
    ledger = InvocationReceiptLedger(count_path, price_registry=_registry(), max_records=2)
    ledger.start(_start("call-bounded", "key-bounded"))
    ledger.settle(_settlement("call-bounded"))
    with pytest.raises(LedgerCapacityError, match="record bound"):
        ledger.start(
            _start(
                "call-overflow",
                "key-overflow",
                subsystem="another-subsystem",
            )
        )
    assert ledger.summary().settled_calls == 1

    bytes_path = tmp_path / "byte-bound.jsonl"
    byte_bounded = InvocationReceiptLedger(
        bytes_path,
        price_registry=_registry(),
        max_record_bytes=512,
        max_file_bytes=4096,
    )
    with pytest.raises(LedgerCapacityError, match="record byte bound"):
        byte_bounded.start(_start("call-too-large", "key-too-large"))
    assert not bytes_path.exists()

    probe_path = tmp_path / "file-bound-probe.jsonl"
    probe = InvocationReceiptLedger(probe_path, price_registry=_registry())
    probe.start(_start("call-file-bound", "key-file-bound"))
    probe.settle(_settlement("call-file-bound"))
    record_sizes = [len(line) + 1 for line in probe_path.read_bytes().splitlines()]
    file_limit = max(record_sizes) + 1

    file_path = tmp_path / "file-bound.jsonl"
    file_bounded = InvocationReceiptLedger(
        file_path,
        price_registry=_registry(),
        max_record_bytes=file_limit,
        max_file_bytes=file_limit,
    )
    file_bounded.start(_start("call-file-bound", "key-file-bound"))
    with pytest.raises(LedgerCapacityError, match="file byte bound"):
        file_bounded.settle(_settlement("call-file-bound"))


def test_replay_and_global_summary_use_incremental_cumulative_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "linear-replay.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    for index in range(40):
        call_id = f"call-linear-{index}"
        ledger.start(
            _start(
                call_id,
                f"key-linear-{index}",
                subsystem=f"subsystem-{index}",
            )
        )
        ledger.settle(_settlement(call_id))

    calls = 0
    original = receipt_module._compute_totals

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(receipt_module, "_compute_totals", counted)
    reopened = InvocationReceiptLedger(path, price_registry=_registry())
    assert reopened.summary().settled_calls == 40
    assert calls == 1


def test_process_safe_unique_and_duplicate_writers_settle_once(tmp_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    unique_path = tmp_path / "concurrent-unique.jsonl"
    with ProcessPoolExecutor(max_workers=4, mp_context=context) as executor:
        list(executor.map(_unique_writer, [str(unique_path)] * 8, range(8)))
    unique = InvocationReceiptLedger(unique_path, price_registry=_registry()).summary()
    assert unique.settled_calls == 8
    assert unique.input_tokens == 8
    assert unique.output_tokens == 16

    duplicate_path = tmp_path / "concurrent-duplicate.jsonl"
    with ProcessPoolExecutor(max_workers=4, mp_context=context) as executor:
        call_ids = list(executor.map(_duplicate_writer, [str(duplicate_path)] * 8, range(8)))
    duplicate = InvocationReceiptLedger(duplicate_path, price_registry=_registry()).summary()
    assert len(set(call_ids)) == 1
    assert duplicate.settled_calls == 1
    assert duplicate.input_tokens == 7
    assert duplicate.output_tokens == 11
    assert len(duplicate_path.read_text(encoding="utf-8").splitlines()) == 2


def test_terminal_reconciliation_reports_exact_discrepancies(tmp_path: Path) -> None:
    ledger = InvocationReceiptLedger(tmp_path / "terminal.jsonl", price_registry=_registry())
    ledger.start(_start("call-terminal", "key-terminal"))
    ledger.settle(_settlement("call-terminal"))
    computed = ledger.summary()

    matching = ledger.reconcile_terminal(computed)
    assert matching.ok is True
    assert matching.discrepancies == ()
    assert matching.record_count == 2

    mismatched = ledger.reconcile_terminal(replace(computed, input_tokens=999))
    assert mismatched.ok is False
    assert len(mismatched.discrepancies) == 1
    assert mismatched.discrepancies[0].startswith("input_tokens:")


def test_program_turn_phase_subsystem_filters_and_public_summary_are_secret_free(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scoped.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(
        _start(
            "call-program-a",
            "private-idempotency-key",
            program_id="program-a",
            turn_id="turn-a",
            phase="planning",
            subsystem="architecture",
        )
    )
    ledger.settle(_settlement("call-program-a"))
    ledger.start(
        _start(
            "call-program-b",
            "key-program-b",
            program_id="program-b",
            turn_id="turn-b",
            phase="verification",
            subsystem="analysis",
            second=10,
        )
    )
    ledger.settle(
        _settlement(
            "call-program-b",
            second=20,
            usage=ProviderUsage.reported(input_tokens=100, output_tokens=200),
        )
    )

    scoped = ledger.summary(
        program_id="program-a",
        turn_id="turn-a",
        phase="planning",
        subsystem="architecture",
    )
    assert scoped.settled_calls == 1
    assert scoped.input_tokens == 3
    public = json.dumps(ledger.public_summary(program_id="program-a"), sort_keys=True)
    assert "private prompt" not in path.read_text(encoding="utf-8")
    assert "private-idempotency-key" not in public
    assert PROMPT_HASH not in public


def test_calllog_v1_and_legacy_price_tuple_api_remain_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "model-calls-v1.jsonl"
    log = CallLog(path)
    result = log.record(
        "planning", "vision", "glm-5v-turbo", "prompt", "response", 10, 5, 0.0000325
    )
    record = json.loads(path.read_text(encoding="utf-8"))

    assert result is None
    assert set(record) == {
        "seq",
        "task",
        "tier",
        "model_id",
        "prompt_sha256",
        "output_sha256",
        "in_tok",
        "out_tok",
        "usd",
    }
    assert log.totals() == {
        "calls": 1,
        "in_tok": 10,
        "out_tok": 5,
        "usd": 0.0000325,
        "by_tier": {
            "vision": {
                "calls": 1,
                "in_tok": 10,
                "out_tok": 5,
                "usd": 0.0000325,
            }
        },
    }
    assert PRICES["vision"] == (1.2, 4.1)
    assert not isinstance(PRICES, dict)


def _incomplete_settlement(call_id: str) -> InvocationSettlement:
    """A settled call whose provider never reported usage.

    This is the shape that accumulates: the call is terminal, so it leaves
    `unsettled_call_ids`, but its usage stays unknown until a reconciliation
    supplies it, so it stays in `incomplete_usage_call_ids` indefinitely.
    """

    return _settlement(
        call_id,
        outcome="failed",
        usage=ProviderUsage.incomplete("provider_omitted"),
        error_type="ProviderOmittedUsage",
    )


def _cumulative_blocks(path: Path) -> list[dict[str, object]]:
    return [
        json.loads(line)["cumulative"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if "cumulative" in json.loads(line)
    ]


def test_cumulative_checkpoint_does_not_grow_with_accumulated_call_ids(
    tmp_path: Path,
) -> None:
    # The defect: every settlement and reconciliation record embedded the full
    # unsettled and incomplete-usage call-ID lists, so each record grew by ~13
    # bytes per outstanding call. A shared session ledger reached 33,054 bytes
    # against the 32,768-byte bound and could not be appended to at all -- an
    # audit ledger that stops recording because it recorded too much. The bound
    # is deliberately small here so the growth, if it returned, would fail this
    # test instead of failing a run months from now.
    path = tmp_path / "bounded-cumulative.jsonl"
    ledger = InvocationReceiptLedger(
        path, price_registry=_registry(), max_record_bytes=2_048
    )
    for index in range(60):
        call_id = f"call-incomplete-{index:03d}"
        ledger.start(_start(call_id, f"key-incomplete-{index:03d}"))
        ledger.settle(_incomplete_settlement(call_id))

    blocks = _cumulative_blocks(path)
    sizes = [len(json.dumps(block, sort_keys=True, separators=(",", ":"))) for block in blocks]
    assert len(blocks) == 60
    # The only remaining variation is the decimal width of the counts, so the
    # 60th checkpoint is within a few bytes of the 1st. Under the old shape the
    # same span grew by ~13 bytes per call.
    assert max(sizes) - min(sizes) <= 8
    assert not any(key.endswith("call_ids") for key in blocks[-1])

    totals = ledger.summary()
    assert totals.settled_calls == 60
    # Bounded on disk, still fully enumerable in memory: the IDs live in their
    # own start and settlement records and are recovered by replay.
    assert len(totals.incomplete_usage_call_ids) == 60
    assert totals.incomplete_usage_call_ids[0] == "call-incomplete-000"
    assert totals.unsettled_call_ids == ()
    assert blocks[-1]["incomplete_usage_calls"] == 60
    assert blocks[-1]["unsettled_calls"] == 0


def test_schema_v1_checkpoints_grew_until_the_record_bound_stopped_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The reproduction, kept executable against the retained v1 renderer so the
    # fix is measured against the defect rather than asserted about it. Same
    # calls, same bound, same code path as the test above -- only the checkpoint
    # shape differs, and that alone is what ended the ledger.
    path = tmp_path / "v1-growth.jsonl"
    monkeypatch.setattr(receipt_module, "RECEIPT_SCHEMA_VERSION", 1)
    monkeypatch.setattr(receipt_module, "_totals_dict", receipt_module._legacy_totals_dict)
    ledger = InvocationReceiptLedger(
        path, price_registry=_registry(), max_record_bytes=2_048
    )
    settled = 0
    with pytest.raises(LedgerCapacityError, match="record byte bound"):
        for index in range(60):
            call_id = f"call-incomplete-{index:03d}"
            ledger.start(_start(call_id, f"key-incomplete-{index:03d}"))
            ledger.settle(_incomplete_settlement(call_id))
            settled += 1

    sizes = [
        len(json.dumps(block, sort_keys=True, separators=(",", ":")))
        for block in _cumulative_blocks(path)
    ]
    assert settled < 60
    assert sizes[-1] - sizes[0] >= 13 * (settled - 1)


def test_unsettled_calls_stay_bounded_when_they_never_settle(tmp_path: Path) -> None:
    # The other accumulator: a call that starts and never settles -- a crash, a
    # kill, an append that failed -- stays outstanding forever. It must be
    # counted and digested, never enumerated inside every later record.
    path = tmp_path / "unsettled-cumulative.jsonl"
    ledger = InvocationReceiptLedger(
        path, price_registry=_registry(), max_record_bytes=2_048
    )
    for index in range(40):
        ledger.start(_start(f"call-orphan-{index:03d}", f"key-orphan-{index:03d}"))
    ledger.start(_start("call-settles", "key-settles"))
    ledger.settle(_settlement("call-settles"))

    block = _cumulative_blocks(path)[-1]
    assert block["unsettled_calls"] == 40
    assert len(block["unsettled_call_ids_sha256"]) == 64
    assert len(ledger.summary().unsettled_call_ids) == 40
    report = ledger.reconcile_terminal()
    assert report.ok is False
    assert any(item.startswith("unsettled_call_ids:") for item in report.discrepancies)


def test_checkpoint_digest_detects_a_replay_that_disagrees(tmp_path: Path) -> None:
    # The digest is what replaces the list. If it could be edited to whatever
    # the replay computes, bounding the record would have cost the ledger its
    # tamper evidence -- so a checkpoint that disagrees with the replay must
    # still fail, exactly as a wrong embedded list did.
    path = tmp_path / "digest-tamper.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-digest", "key-digest"))
    ledger.settle(_incomplete_settlement("call-digest"))

    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    lines[-1]["cumulative"]["incomplete_usage_call_ids_sha256"] = "0" * 64
    lines[-1]["record_hash"] = _canonical_record_hash(lines[-1])
    path.write_text(
        "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines)
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerCorruptionError, match="do not reconcile"):
        InvocationReceiptLedger(path, price_registry=_registry()).summary()


def test_checkpoint_count_that_disagrees_with_the_replay_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "count-tamper.jsonl"
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-count", "key-count"))
    ledger.settle(_incomplete_settlement("call-count"))

    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    lines[-1]["cumulative"]["incomplete_usage_calls"] = 0
    lines[-1]["record_hash"] = _canonical_record_hash(lines[-1])
    path.write_text(
        "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines)
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerCorruptionError, match="do not reconcile"):
        InvocationReceiptLedger(path, price_registry=_registry()).summary()


def _write_schema_v1_ledger(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Produce a ledger exactly as a pre-bounding writer produced it."""

    monkeypatch.setattr(receipt_module, "RECEIPT_SCHEMA_VERSION", 1)
    monkeypatch.setattr(receipt_module, "_totals_dict", receipt_module._legacy_totals_dict)
    ledger = InvocationReceiptLedger(path, price_registry=_registry())
    ledger.start(_start("call-legacy", "key-legacy"))
    ledger.settle(_incomplete_settlement("call-legacy"))
    monkeypatch.undo()


def test_existing_v1_ledger_still_verifies_and_accepts_v2_appends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An audit chain cannot be rewritten to adopt a new record shape, so v1
    # records must keep verifying against the rules they were written under and
    # the chain must simply continue with bounded records appended to it.
    path = tmp_path / "legacy.jsonl"
    _write_schema_v1_ledger(path, monkeypatch)
    written = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["schema_version"] for record in written] == [1, 1]
    assert written[-1]["cumulative"]["incomplete_usage_call_ids"] == ["call-legacy"]

    reopened = InvocationReceiptLedger(path, price_registry=_registry())
    assert reopened.summary().incomplete_usage_call_ids == ("call-legacy",)
    reopened.start(_start("call-current", "key-current", subsystem="later"))
    reopened.settle(_incomplete_settlement("call-current"))

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["schema_version"] for record in records] == [1, 1, 2, 2]
    assert records[-1]["cumulative"]["incomplete_usage_calls"] == 2
    assert "incomplete_usage_call_ids" not in records[-1]["cumulative"]
    # Reading re-verifies every previous_hash/record_hash link across both
    # versions; a broken chain raises rather than returning totals.
    verified = InvocationReceiptLedger(path, price_registry=_registry())
    assert verified.summary().incomplete_usage_call_ids == ("call-legacy", "call-current")
    assert verified.reconcile_terminal().ok is True
    assert records[2]["previous_hash"] == records[1]["record_hash"]


def test_v1_checkpoint_that_disagrees_with_the_replay_is_still_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy-tamper.jsonl"
    _write_schema_v1_ledger(path, monkeypatch)
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    lines[-1]["cumulative"]["incomplete_usage_call_ids"] = ["call-legacy", "call-invented"]
    lines[-1]["record_hash"] = _canonical_record_hash(lines[-1])
    path.write_text(
        "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines)
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(LedgerCorruptionError, match="do not reconcile"):
        InvocationReceiptLedger(path, price_registry=_registry()).summary()
