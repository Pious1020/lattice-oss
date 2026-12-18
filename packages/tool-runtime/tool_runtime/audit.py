"""Durable append-only hash-chain audit for governed tool execution."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .contracts import ContractError, canonical_json


class ToolAuditError(RuntimeError):
    """The local tool audit cannot be verified or durably extended."""


class ToolAudit:
    """A locked JSONL ledger whose every record commits to its predecessor."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        if not self.path.is_absolute():
            raise ValueError("tool audit path must be absolute")
        self.lock_path = self.path.with_name(f"{self.path.name}.lock")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.path.parent.is_symlink() or not self.path.parent.is_dir():
                raise ToolAuditError("tool audit parent must be a real directory")
            descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise ToolAuditError("tool audit lock is unavailable") from exc
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    @staticmethod
    def _entry_hash(record: dict[str, Any]) -> str:
        payload = dict(record)
        payload.pop("entry_hash", None)
        return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()

    def _read_unlocked(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        if self.path.is_symlink() or not self.path.is_file():
            raise ToolAuditError("tool audit must be a regular non-symlink file")
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise ToolAuditError("tool audit is unreadable") from exc
        if raw and not raw.endswith(b"\n"):
            raise ToolAuditError("tool audit has a partial final record")
        entries: list[dict[str, Any]] = []
        previous = "0" * 64
        for sequence, line in enumerate(raw.splitlines(), start=1):
            try:
                record = json.loads(line)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise ToolAuditError("tool audit contains invalid JSON") from exc
            if (
                not isinstance(record, dict)
                or record.get("sequence") != sequence
                or record.get("prev_hash") != previous
                or not isinstance(record.get("entry_hash"), str)
                or record["entry_hash"] != self._entry_hash(record)
            ):
                raise ToolAuditError("tool audit hash chain is corrupt")
            previous = record["entry_hash"]
            entries.append(record)
        return entries

    def append(self, event: str, metadata: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(event, str) or not event or len(event) > 64:
            raise ValueError("tool audit event must be bounded text")
        if not isinstance(metadata, dict):
            raise ValueError("tool audit metadata must be an object")
        try:
            canonical_json(metadata)
        except ContractError as exc:
            raise ToolAuditError("tool audit metadata must be strict JSON") from exc
        with self._locked():
            entries = self._read_unlocked()
            record = {
                "sequence": len(entries) + 1,
                "event": event,
                "prev_hash": entries[-1]["entry_hash"] if entries else "0" * 64,
                **metadata,
            }
            record["entry_hash"] = self._entry_hash(record)
            payload = (canonical_json(record) + "\n").encode("utf-8")
            descriptor = -1
            try:
                descriptor = os.open(self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
                view = memoryview(payload)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short audit write")
                    view = view[written:]
                os.fsync(descriptor)
            except OSError as exc:
                raise ToolAuditError("tool audit is not durably writable") from exc
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
            return record

    def entries(self) -> tuple[dict[str, Any], ...]:
        with self._locked():
            return tuple(self._read_unlocked())
