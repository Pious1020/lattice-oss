from __future__ import annotations

import json
import time
from pathlib import Path
from threading import Event

import pytest

from model_router.calllog import CallLog
from model_router.clients.gemini_client import GeminiModel
from model_router.clients.zai_client import ZAIHTTPError, ZAIModel
from model_router.router import Ledger, Router


def _router(tmp_path: Path, model: ZAIModel) -> Router:
    return Router(
        ledger=Ledger(path=tmp_path / "budget.json"),
        models={"mid": model},
        audit=CallLog(tmp_path / "audit.jsonl"),
    )


def test_retry_and_cancellation_reconcile_each_provider_attempt_once(
    tmp_path: Path,
) -> None:
    transport_calls = 0

    def retry_transport(_request):
        nonlocal transport_calls
        transport_calls += 1
        if transport_calls == 1:
            raise ZAIHTTPError(500)
        return {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    model = ZAIModel(
        api_key="test",
        transport=retry_transport,
        max_retries=1,
        backoff_s=(0,),
        jitter_fn=lambda _limit: 0,
        sleep_fn=lambda _delay: None,
    )
    router = _router(tmp_path, model)

    assert router.call_with_usage("cad_generation", "x", max_tokens=8) == (
        "ok",
        1,
        1,
    )
    assert transport_calls == 2

    cancel = Event()

    def cancelling_transport(_request, **_kwargs):
        cancel.set()
        raise TimeoutError("cancelled in flight")

    router.models["mid"] = ZAIModel(
        api_key="test",
        bounded_transport=cancelling_transport,
        max_retries=0,
    )
    with pytest.raises(TimeoutError, match="cancelled in flight"):
        router.call_with_usage_bounded(
            "cad_generation",
            "y",
            max_tokens=8,
            cancel=cancel,
            deadline=time.monotonic() + 60,
        )

    records = [
        json.loads(line)
        for line in router.receipts.path.read_text(encoding="utf-8").splitlines()
    ]
    starts = [record for record in records if record["event"] == "invocation_started"]
    settlements = [
        record for record in records if record["event"] == "invocation_settled"
    ]
    assert len(starts) == len(settlements) == 3
    assert len(records) == 6
    assert len({record["invocation"]["call_id"] for record in starts}) == 3
    assert len({record["settlement"]["call_id"] for record in settlements}) == 3

    retry_call_id = starts[1]["invocation"]["call_id"]
    assert router.receipts.retry_lineage(retry_call_id) == (
        starts[0]["invocation"]["call_id"],
        retry_call_id,
    )
    by_outcome = {
        record["settlement"]["outcome"]: record["settlement"]
        for record in settlements
    }
    assert set(by_outcome) == {"failed", "succeeded", "cancelled"}
    assert by_outcome["failed"]["usage"]["incomplete_reason"] == (
        "provider_error_before_usage"
    )
    assert by_outcome["cancelled"]["usage"]["incomplete_reason"] == (
        "cancelled_before_usage"
    )
    assert by_outcome["succeeded"]["usage"] == {
        "status": "reported",
        "input_tokens": 1,
        "output_tokens": 1,
        "cache_read_tokens": None,
        "cache_write_tokens": None,
        "incomplete_reason": None,
    }

    first_terminal = router.receipts.reconcile_terminal()
    second_terminal = router.receipts.reconcile_terminal(first_terminal.computed)
    assert first_terminal.ok and second_terminal.ok
    assert first_terminal.record_count == second_terminal.record_count == 6
    assert router.receipts.path.read_text(encoding="utf-8").count("\n") == 6
    assert first_terminal.computed.settled_calls == 3
    assert first_terminal.computed.unsettled_call_ids == ()
    assert dict(first_terminal.computed.outcomes) == {
        "cancelled": 1,
        "failed": 1,
        "succeeded": 1,
    }

    budget = router.ledger._budget.snapshot()
    assert budget["pending_reservations"] == 0
    assert budget["reserved_usd"] == 0.0
    assert budget["spent_usd"] > router.ledger.calls[0]["usd"]


def test_gemini_cache_usage_reaches_receipt_and_governance_estimate(tmp_path: Path):
    response = {
        "candidates": [
            {"finishReason": "STOP", "content": {"parts": [{"text": "ok"}]}}
        ],
        "usageMetadata": {
            "promptTokenCount": 1,
            "candidatesTokenCount": 1,
            "cachedContentTokenCount": 1,
        },
    }
    model = GeminiModel(
        api_key="test",
        model_id="gemini-3.6-flash",
        transport=lambda _request: response,
        sleep_fn=lambda _seconds: None,
    )
    router = Router(
        ledger=Ledger(path=tmp_path / "budget.json"),
        models={"mid": model},
        audit=CallLog(tmp_path / "audit.jsonl"),
    )

    assert router.call_with_usage("planning", "x", max_tokens=8) == ("ok", 1, 1)
    settlements = [
        json.loads(line)["settlement"]
        for line in router.receipts.path.read_text(encoding="utf-8").splitlines()
        if '"event":"invocation_settled"' in line
    ]
    assert len(settlements) == 1
    settlement = settlements[0]
    assert settlement["usage"]["cache_read_tokens"] == 1
    assert settlement["governance_estimate"]["price_table_version"] == (
        "published-models-cache-2026-07-31"
    )
    assert settlement["governance_estimate"]["amount"] == "0.00000765"
