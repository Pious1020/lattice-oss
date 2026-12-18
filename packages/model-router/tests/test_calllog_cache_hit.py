from __future__ import annotations

import json
from pathlib import Path

import pytest

from model_router.calllog import CallLog


def test_cache_hit_is_distinct_from_succeeded_call_and_does_not_change_totals(
    tmp_path: Path,
) -> None:
    path = tmp_path / "calls.jsonl"
    log = CallLog(path)
    log.record_event(
        event="succeeded",
        call_id="call-original",
        task="cad_authoring",
        tier="mid",
        model_id="fixture-model",
        prompt="fixture prompt",
        output="fixture output",
        reserved_usd=0.01,
        in_tok=12,
        out_tok=4,
        usd=0.001,
    )
    totals_before = log.totals()

    log.record_cache_hit(
        cache_key="a" * 64,
        request_sha256="b" * 64,
        original_call_id="call-original",
    )

    entries = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert entries[-1] == {
        "seq": 2,
        "event": "cache_hit",
        "cache_key": "a" * 64,
        "request_sha256": "b" * 64,
        "original_call_id": "call-original",
    }
    assert log.totals() == totals_before
    assert log.succeeded_call_id(
        task="cad_authoring",
        prompt="fixture prompt",
        output="fixture output",
    ) == "call-original"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cache_key", "not-a-digest"),
        ("request_sha256", "A" * 64),
        ("original_call_id", ""),
    ],
)
def test_cache_hit_rejects_invalid_identity_fields(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    kwargs = {
        "cache_key": "a" * 64,
        "request_sha256": "b" * 64,
        "original_call_id": "call-original",
    }
    kwargs[field] = value

    with pytest.raises(ValueError, match=field):
        CallLog(tmp_path / "calls.jsonl").record_cache_hit(**kwargs)
