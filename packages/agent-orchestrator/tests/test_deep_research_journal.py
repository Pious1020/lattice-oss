from __future__ import annotations

from pathlib import Path

import pytest

from agent_orchestrator.deep_research.journal import (
    JournalCASMismatch,
    ResearchJournal,
    ResearchJournalCapacityError,
    ResearchJournalError,
)


RUN_ID = "research-000000000000000000000001"


def test_journal_hash_chain_cas_epoch_and_terminal_fencing(tmp_path: Path) -> None:
    journal = ResearchJournal(tmp_path.resolve(), clock=lambda: "2026-01-01T00:00:00Z")
    created = journal.create(RUN_ID, {"value": 1})
    changed = journal.append(
        RUN_ID,
        "status_changed",
        {"status": "planning"},
        expected_epoch=0,
        expected_sequence=created.sequence,
    )
    with pytest.raises(JournalCASMismatch):
        journal.append(
            RUN_ID,
            "stale",
            {},
            expected_epoch=0,
            expected_sequence=created.sequence,
        )
    resumed = journal.append(
        RUN_ID,
        "run_resumed",
        {"from_epoch": 0},
        expected_epoch=0,
        expected_sequence=changed.sequence,
        next_epoch=1,
    )
    terminal = journal.append(
        RUN_ID,
        "run_terminal",
        {"status": "failed"},
        expected_epoch=1,
        expected_sequence=resumed.sequence,
    )
    assert terminal.previous_hash == resumed.event_hash
    with pytest.raises(JournalCASMismatch):
        journal.append(RUN_ID, "late", {}, expected_epoch=1)
    assert journal.replay(RUN_ID) == (created, changed, resumed, terminal)


def test_journal_repairs_only_a_torn_final_record(tmp_path: Path) -> None:
    journal = ResearchJournal(tmp_path.resolve(), clock=lambda: "2026-01-01T00:00:00Z")
    journal.create(RUN_ID, {"value": 1})
    path = tmp_path / f"{RUN_ID}.jsonl"
    with path.open("ab") as stream:
        stream.write(b'{"torn":')
    with pytest.raises(ResearchJournalError, match="torn final"):
        journal.replay(RUN_ID)
    event = journal.append(RUN_ID, "recovered", {}, expected_epoch=0)
    assert event.sequence == 2

    lines = path.read_bytes().splitlines(keepends=True)
    lines[0] = b"{}\n"
    path.write_bytes(b"".join(lines))
    with pytest.raises(ResearchJournalError, match="invalid event"):
        journal.replay(RUN_ID)


def test_journal_enforces_run_and_byte_capacity_before_writing(tmp_path: Path) -> None:
    run_limited = ResearchJournal(
        (tmp_path / "runs").resolve(),
        max_runs=1,
        max_run_bytes=4_096,
        max_total_bytes=4_096,
    )
    run_limited.create(RUN_ID, {"value": 1})
    other = "research-000000000000000000000002"
    with pytest.raises(ResearchJournalCapacityError, match="run capacity"):
        run_limited.create(other, {"value": 2})
    assert not (run_limited.root / f"{other}.jsonl").exists()
    assert not (run_limited.root / f"{other}.lock").exists()

    byte_limited = ResearchJournal(
        (tmp_path / "bytes").resolve(),
        max_runs=2,
        max_run_bytes=1_024,
        max_total_bytes=2_048,
    )
    created = byte_limited.create(RUN_ID, {"value": 1})
    with pytest.raises(ResearchJournalCapacityError, match="run byte capacity"):
        byte_limited.append(
            RUN_ID,
            "oversized",
            {"value": "x" * 1_024},
            expected_epoch=0,
            expected_sequence=created.sequence,
        )
    assert byte_limited.replay(RUN_ID) == (created,)
