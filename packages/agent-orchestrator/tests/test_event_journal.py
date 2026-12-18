from __future__ import annotations

import json

import pytest

from agent_orchestrator.event_journal import EventJournal, EventJournalError


def test_event_journal_replays_from_stable_cursor_and_verifies_hash_chain(tmp_path):
    journal = EventJournal(tmp_path)
    first = journal.append("turn-journal", "gen-journal", "started", {"step": 1})
    second = journal.append("turn-journal", "gen-journal", "progress", {"step": 2})

    assert [item["event_id"] for item in journal.replay("turn-journal")] == [
        first["event_id"],
        second["event_id"],
    ]
    assert journal.replay("turn-journal", after_event_id=first["event_id"]) == (second,)

    path = tmp_path / "turn-journal.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records[0]["payload"]["step"] = 99
    path.write_text("\n".join(json.dumps(item) for item in records) + "\n")
    with pytest.raises(EventJournalError, match="hash mismatch"):
        journal.replay("turn-journal")


def test_append_repairs_only_a_torn_final_record(tmp_path):
    journal = EventJournal(tmp_path)
    journal.append("turn-torn", "gen-torn", "started", {})
    path = tmp_path / "turn-torn.jsonl"
    with path.open("ab") as file:
        file.write(b'{"event_id":"partial"')

    second = journal.append("turn-torn", "gen-torn", "recovered", {})

    assert second["event_id"] == "evt-000002"
    assert [item["kind"] for item in journal.replay("turn-torn")] == [
        "started",
        "recovered",
    ]


def test_complete_invalid_record_is_corruption_not_crash_tail(tmp_path):
    journal = EventJournal(tmp_path)
    journal.append("turn-corrupt", "gen-corrupt", "started", {})
    path = tmp_path / "turn-corrupt.jsonl"
    with path.open("ab") as file:
        file.write(b"not-json\n")

    with pytest.raises(EventJournalError, match="corrupt"):
        journal.append("turn-corrupt", "gen-corrupt", "next", {})
