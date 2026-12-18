"""Crash-aware, hash-chained progress events for assistant turns."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from threading import Lock
from typing import Any

from design_state.engineering import utc_now


class EventJournalError(ValueError):
    """The progress journal is corrupt or a cursor is invalid."""


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EventJournalError("event payload must be strict JSON") from exc


class EventJournal:
    """Append and verify replayable events without trusting mutable offsets."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def _path(self, turn_id: str) -> Path:
        if not turn_id.startswith("turn-") or any(char in turn_id for char in "/\\\0"):
            raise EventJournalError("turn ID is invalid")
        return self.root / f"{turn_id}.jsonl"

    def append(
        self,
        turn_id: str,
        generation: str,
        kind: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(kind, str) or not kind.strip():
            raise EventJournalError("event kind must be non-empty text")
        if not isinstance(generation, str) or not generation:
            raise EventJournalError("event generation must be non-empty text")
        body = dict(payload or {})
        _canonical(body)
        path = self._path(turn_id)
        with self._lock:
            events = self._read(path, repair_torn_tail=True)
            sequence = len(events) + 1
            previous = events[-1]["event_hash"] if events else "0" * 64
            event = {
                "event_id": f"evt-{sequence:06d}",
                "sequence": sequence,
                "turn_id": turn_id,
                "generation": generation,
                "kind": kind,
                "payload": body,
                "recorded_at": utc_now(),
                "previous_hash": previous,
            }
            event["event_hash"] = hashlib.sha256(
                _canonical(event).encode("utf-8")
            ).hexdigest()
            with path.open("a", encoding="utf-8") as file:
                file.write(_canonical(event) + "\n")
                file.flush()
                os.fsync(file.fileno())
            self._fsync_dir(path.parent)
            return event

    def replay(
        self, turn_id: str, *, after_event_id: str | int | None = None
    ) -> tuple[dict[str, Any], ...]:
        events = self._read(self._path(turn_id), repair_torn_tail=False)
        cursor = self._cursor(after_event_id)
        return tuple(event for event in events if event["sequence"] > cursor)

    @staticmethod
    def _cursor(value: str | int | None) -> int:
        if value is None:
            return 0
        if isinstance(value, bool):
            raise EventJournalError("event cursor is invalid")
        if isinstance(value, int):
            if value < 0:
                raise EventJournalError("event cursor is invalid")
            return value
        if isinstance(value, str) and value.startswith("evt-") and value[4:].isdigit():
            return int(value[4:])
        raise EventJournalError("event cursor is invalid")

    def _read(
        self, path: Path, *, repair_torn_tail: bool
    ) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        data = path.read_bytes()
        lines = data.splitlines(keepends=True)
        parsed: list[dict[str, Any]] = []
        valid_bytes = bytearray()
        previous = "0" * 64
        for index, raw in enumerate(lines):
            is_final = index == len(lines) - 1
            try:
                if not raw.endswith(b"\n"):
                    raise json.JSONDecodeError("torn line", "", 0)
                event = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                if repair_torn_tail and is_final and not raw.endswith(b"\n"):
                    self._replace(path, bytes(valid_bytes))
                    break
                raise EventJournalError("progress event journal is corrupt") from exc
            if not isinstance(event, dict):
                raise EventJournalError("progress event journal contains a non-object")
            expected_fields = {
                "event_id",
                "sequence",
                "turn_id",
                "generation",
                "kind",
                "payload",
                "recorded_at",
                "previous_hash",
                "event_hash",
            }
            if set(event) != expected_fields:
                raise EventJournalError("progress event has an invalid schema")
            expected_sequence = len(parsed) + 1
            if (
                event["sequence"] != expected_sequence
                or event["event_id"] != f"evt-{expected_sequence:06d}"
                or event["previous_hash"] != previous
            ):
                raise EventJournalError("progress event chain is discontinuous")
            material = dict(event)
            recorded_hash = material.pop("event_hash")
            expected_hash = hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest()
            if recorded_hash != expected_hash:
                raise EventJournalError("progress event hash mismatch")
            _canonical(event["payload"])
            parsed.append(event)
            previous = recorded_hash
            valid_bytes.extend(raw)
        return parsed

    def _replace(self, path: Path, data: bytes) -> None:
        temporary = path.with_name(f".{path.name}.repair.tmp")
        try:
            with temporary.open("wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
            self._fsync_dir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        try:
            descriptor = os.open(path, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


__all__ = ["EventJournal", "EventJournalError"]
