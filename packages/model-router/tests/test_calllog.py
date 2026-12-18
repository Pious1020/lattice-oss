"""Tests for model_router.calllog — round-trip and totals aggregation."""

from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from model_router.calllog import RUN_ID_ENV_VAR, CallLog


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def log(tmp_path):
    return CallLog(tmp_path / "calls.jsonl")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_record_creates_file(log, tmp_path) -> None:
    log.record("cad_generation", "mid", "claude-sonnet-5", "p", "o", 100, 50, 0.001)
    assert log.path.exists()


def test_record_appends_jsonl(log) -> None:
    log.record("bom_cleanup", "cheap", "haiku", "prompt1", "output1", 10, 5, 0.0001)
    log.record("design_review", "strong", "fable", "prompt2", "output2", 20, 10, 0.002)
    lines = log.path.read_text().strip().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    second = json.loads(lines[1])
    assert first["task"] == "bom_cleanup"
    assert second["task"] == "design_review"


def test_seq_monotonically_increases(log) -> None:
    for i in range(5):
        log.record(f"task_{i}", "cheap", "m", "p", "o", 1, 1, 0.0)
    lines = log.path.read_text().strip().splitlines()
    seqs = [json.loads(line_text)["seq"] for line_text in lines]
    assert seqs == list(range(1, 6))


def test_no_wall_clock_in_record(log) -> None:
    """No 'ts' / timestamp key should appear (spec says monotonic counter only)."""
    log.record("bom_cleanup", "cheap", "m", "p", "o", 1, 1, 0.0)
    entry = json.loads(log.path.read_text().strip())
    assert "ts" not in entry
    assert "timestamp" not in entry


def test_prompt_and_output_are_hashed(log) -> None:
    prompt = "design a gear"
    output = "here is the cad"
    log.record("cad_generation", "mid", "claude-sonnet-5", prompt, output, 100, 80, 0.005)
    entry = json.loads(log.path.read_text().strip())
    assert entry["prompt_sha256"] == _sha256(prompt)
    assert entry["output_sha256"] == _sha256(output)
    assert "prompt" not in entry
    assert "output" not in entry


def test_all_fields_present(log) -> None:
    log.record("layout_proposal", "mid", "model-x", "p", "o", 123, 456, 0.012)
    entry = json.loads(log.path.read_text().strip())
    required_keys = {
        "seq", "task", "tier", "model_id",
        "prompt_sha256", "output_sha256",
        "in_tok", "out_tok", "usd",
    }
    assert required_keys.issubset(entry.keys())


def test_totals_empty_log(tmp_path) -> None:
    log = CallLog(tmp_path / "empty.jsonl")
    t = log.totals()
    assert t["calls"] == 0
    assert t["in_tok"] == 0
    assert t["out_tok"] == 0
    assert t["usd"] == 0.0
    assert t["by_tier"] == {}


def test_totals_single_record(log) -> None:
    log.record("bom_cleanup", "cheap", "m", "p", "o", 50, 25, 0.001)
    t = log.totals()
    assert t["calls"] == 1
    assert t["in_tok"] == 50
    assert t["out_tok"] == 25
    assert abs(t["usd"] - 0.001) < 1e-9


def test_totals_multi_record(log) -> None:
    log.record("bom_cleanup", "cheap", "m", "p", "o", 10, 5, 0.001)
    log.record("cad_generation", "mid", "m2", "p2", "o2", 20, 10, 0.002)
    log.record("design_review", "strong", "m3", "p3", "o3", 30, 15, 0.004)
    t = log.totals()
    assert t["calls"] == 3
    assert t["in_tok"] == 60
    assert t["out_tok"] == 30
    assert abs(t["usd"] - 0.007) < 1e-9


def test_totals_by_tier_aggregation(log) -> None:
    log.record("bom_cleanup", "cheap", "m", "p", "o", 10, 5, 0.001)
    log.record("bom_cleanup", "cheap", "m", "p", "o", 10, 5, 0.001)
    log.record("cad_generation", "mid", "m2", "p2", "o2", 20, 10, 0.002)
    t = log.totals()
    assert t["by_tier"]["cheap"]["calls"] == 2
    assert t["by_tier"]["cheap"]["in_tok"] == 20
    assert t["by_tier"]["mid"]["calls"] == 1


def test_parent_dir_created(tmp_path) -> None:
    nested = tmp_path / "a" / "b" / "c" / "log.jsonl"
    log = CallLog(nested)
    log.record("bom_cleanup", "cheap", "m", "p", "o", 1, 1, 0.0)
    assert nested.exists()


def test_concurrent_instances_append_complete_monotonic_records(tmp_path) -> None:
    path = tmp_path / "shared.jsonl"
    logs = (CallLog(path), CallLog(path))

    def record(index: int) -> None:
        logs[index % 2].record(
            f"task-{index}", "cheap", "model", f"prompt-{index}", "output", 1, 1, 0.0
        )

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(record, range(40)))

    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [entry["seq"] for entry in entries] == list(range(1, 41))
    assert {entry["task"] for entry in entries} == {f"task-{index}" for index in range(40)}


# ---------------------------------------------------------------------------
# Run identity
#
# Receipts carried no run identity, so a call could not be attributed to the run
# that made it. Measured 2026-08-01 on the 8,876-row durable log: one
# `prompt_sha256` appears 26 times with no way to tell one run resampling from
# twenty-six runs re-asking, because `seq` is the only ordering signal and
# benches interleave at `--concurrency 3`.
#
# A timestamp would have answered it and is forbidden: `test_calllog_replay_contract`
# requires this file to be byte-identical across clock changes. A run id is an
# input rather than a reading of the clock, so it answers the question without
# breaking that. These tests pin both halves.
# ---------------------------------------------------------------------------


def test_absent_run_id_leaves_the_historical_record_shape_untouched(
    tmp_path, monkeypatch
) -> None:
    """A call from no declared run is recorded as such, not guessed at."""

    monkeypatch.delenv(RUN_ID_ENV_VAR, raising=False)
    log = CallLog(tmp_path / "calls.jsonl")
    log.record("planning", "mid", "m", "p", "o", 1, 2, 0.5)

    record = json.loads(log.path.read_text(encoding="utf-8"))
    assert "run_id" not in record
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


def test_run_id_reaches_every_record_type_from_the_environment(
    tmp_path, monkeypatch
) -> None:
    """A bench spawns a subprocess per request, so the id has to cross that boundary.

    Both record shapes are asserted because they are written by different methods
    through one `_append`; a run id attached per method would be a second copy of
    one fact, and the copies would drift.
    """

    monkeypatch.setenv(RUN_ID_ENV_VAR, "a5648a45b25147ce")
    log = CallLog(tmp_path / "calls.jsonl")
    log.record("planning", "mid", "m", "p", "o", 1, 2, 0.5)
    log.record_event(
        event="succeeded",
        call_id="call-1",
        task="cad_generation",
        tier="mid",
        model_id="m",
        prompt="p",
        reserved_usd=1.0,
        output="o",
        usd=0.5,
    )

    records = [
        json.loads(line)
        for line in log.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [record["run_id"] for record in records] == [
        "a5648a45b25147ce",
        "a5648a45b25147ce",
    ]


def test_explicit_run_id_overrides_the_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(RUN_ID_ENV_VAR, "from-environment")
    log = CallLog(tmp_path / "calls.jsonl", run_id="explicit")
    log.record("planning", "mid", "m", "p", "o", 1, 2, 0.5)

    assert json.loads(log.path.read_text(encoding="utf-8"))["run_id"] == "explicit"


def test_a_blank_run_id_is_absence_rather_than_a_label(tmp_path, monkeypatch) -> None:
    """An empty variable is a run that never identified itself, not a run named "".

    Recording it would put a label on the audit that no run answers to, which is
    worse than no label because a join against it silently succeeds.
    """

    monkeypatch.setenv(RUN_ID_ENV_VAR, "   ")
    log = CallLog(tmp_path / "calls.jsonl")
    log.record("planning", "mid", "m", "p", "o", 1, 2, 0.5)

    assert "run_id" not in json.loads(log.path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "candidate",
    ["x" * 65, "has space", "semi;colon", "new\nline", "quote\"mark"],
)
def test_an_unusable_run_id_is_refused_rather_than_written(
    tmp_path, monkeypatch, candidate: str
) -> None:
    """Proven to FAIL on bad input, not merely to pass on good.

    The log is newline-delimited JSON read back with a strict sequence check, so a
    value carrying a newline would corrupt the file the audit is supposed to
    protect. Refusing at construction keeps that unreachable.
    """

    monkeypatch.delenv(RUN_ID_ENV_VAR, raising=False)
    with pytest.raises(ValueError):
        CallLog(tmp_path / "calls.jsonl", run_id=candidate)


def test_a_labelled_run_is_still_byte_identical_across_a_clock_change(
    tmp_path, monkeypatch
) -> None:
    """The determinism contract survives run identity.

    This is the property a timestamp would have destroyed, which is why the run id
    is an input and the wall-clock time is recovered by joining to the run marker
    that already records one.
    """

    monkeypatch.setenv(RUN_ID_ENV_VAR, "run-x")
    path = tmp_path / "calls.jsonl"

    CallLog(path).record("planning", "mid", "m", "p", "o", 1, 2, 0.5)
    first = path.read_bytes()

    path.unlink()
    monkeypatch.setattr(time, "time", lambda: 999_999.0)
    CallLog(path).record("planning", "mid", "m", "p", "o", 1, 2, 0.5)

    assert path.read_bytes() == first
