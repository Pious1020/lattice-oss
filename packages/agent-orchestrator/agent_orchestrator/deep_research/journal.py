"""Process-safe, hash-chained event journal for deep-research runs."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from .contracts import (
    PROTOCOL_VERSION,
    ContractError,
    ResearchEvent,
    canonical_json,
    sha256_json,
)


_RUN_ID = re.compile(r"^research-[0-9a-f]{24}$")
_TERMINAL_EVENT = "run_terminal"
_MAX_RUNS_CEILING = 10_000
_MAX_RUN_BYTES_CEILING = 64 * 1024 * 1024
_MAX_TOTAL_BYTES_CEILING = 4 * 1024 * 1024 * 1024


class ResearchJournalError(RuntimeError):
    """The durable event chain is unavailable, corrupt, or stale."""


class JournalCASMismatch(ResearchJournalError):
    """A writer used a stale run epoch or event cursor."""


class ResearchJournalCapacityError(ResearchJournalError):
    """The configured durable run or byte ceiling is exhausted."""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ResearchJournal:
    """One append-only JSONL chain per run with epoch/cursor compare-and-swap.

    A single lock file serializes writers across threads and processes.  A
    complete malformed record is corruption; only an incomplete final line may
    be repaired while holding the write lock.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        clock: Callable[[], str] = utc_now,
        max_runs: int = 256,
        max_run_bytes: int = 16 * 1024 * 1024,
        max_total_bytes: int = 4 * 1024 * 1024 * 1024,
    ) -> None:
        self.root = Path(root)
        if not self.root.is_absolute():
            raise ValueError("research journal root must be absolute")
        for name, value, ceiling in (
            ("max_runs", max_runs, _MAX_RUNS_CEILING),
            ("max_run_bytes", max_run_bytes, _MAX_RUN_BYTES_CEILING),
            ("max_total_bytes", max_total_bytes, _MAX_TOTAL_BYTES_CEILING),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 1 <= value <= ceiling
            ):
                raise ValueError(f"research journal {name} is outside its bound")
        if max_runs * max_run_bytes > max_total_bytes:
            raise ValueError(
                "research journal total bytes do not reserve every admitted run"
            )
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ResearchJournalError("research journal root must be a real directory")
        self.clock = clock
        self.max_runs = max_runs
        self.max_run_bytes = max_run_bytes
        self.max_total_bytes = max_total_bytes
        self._catalog_thread_lock = threading.RLock()
        self._storage_usage()

    @staticmethod
    def validate_run_id(run_id: str) -> str:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ResearchJournalError("research run ID is invalid")
        return run_id

    def _path(self, run_id: str) -> Path:
        return self.root / f"{self.validate_run_id(run_id)}.jsonl"

    def _lock_path(self, run_id: str) -> Path:
        return self.root / f"{self.validate_run_id(run_id)}.lock"

    @contextmanager
    def _catalog_locked(self) -> Iterator[None]:
        lock_path = self.root / ".catalog.lock"
        descriptor = -1
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            with self._catalog_thread_lock:
                descriptor = os.open(lock_path, flags, 0o600)
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ResearchJournalError(
                        "research journal catalog lock is unsafe"
                    )
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                yield
        except OSError as exc:
            raise ResearchJournalError(
                "research journal catalog lock is unavailable"
            ) from exc
        finally:
            if descriptor >= 0:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)

    @contextmanager
    def _locked(self, run_id: str) -> Iterator[None]:
        lock_path = self._lock_path(run_id)
        descriptor = -1
        try:
            descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        except OSError as exc:
            raise ResearchJournalError("research journal lock is unavailable") from exc
        finally:
            if descriptor >= 0:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(descriptor)

    def create(self, run_id: str, data: Mapping[str, Any]) -> ResearchEvent:
        path = self._path(run_id)
        with self._catalog_locked():
            if path.exists():
                raise ResearchJournalError("research run already exists")
            event = self._build_event(
                run_id=run_id,
                epoch=0,
                sequence=1,
                kind="run_created",
                data=data,
                previous_hash="0" * 64,
            )
            payload = canonical_json(event.to_dict()).encode("utf-8") + b"\n"
            run_count, total_bytes = self._storage_usage()
            if run_count >= self.max_runs:
                raise ResearchJournalCapacityError(
                    "research journal run capacity is exhausted"
                )
            if len(payload) > self.max_run_bytes:
                raise ResearchJournalCapacityError(
                    "research journal run byte capacity is exhausted"
                )
            if total_bytes + len(payload) > self.max_total_bytes:
                raise ResearchJournalCapacityError(
                    "research journal total byte capacity is exhausted"
                )
            with self._locked(run_id):
                if path.exists():
                    raise ResearchJournalError("research run already exists")
                self._append_bytes(path, payload)
            return event

    def append(
        self,
        run_id: str,
        kind: str,
        data: Mapping[str, Any],
        *,
        expected_epoch: int,
        expected_sequence: int | None = None,
        next_epoch: int | None = None,
    ) -> ResearchEvent:
        path = self._path(run_id)
        with self._locked(run_id):
            events = self._read_unlocked(path, repair_torn_tail=True)
            if not events:
                raise ResearchJournalError("research run does not exist")
            current = events[-1]
            if current.kind == _TERMINAL_EVENT:
                raise JournalCASMismatch("research run is already terminal")
            if current.epoch != expected_epoch:
                raise JournalCASMismatch("research run epoch changed")
            if expected_sequence is not None and current.sequence != expected_sequence:
                raise JournalCASMismatch("research event cursor changed")
            resolved_epoch = expected_epoch if next_epoch is None else next_epoch
            if resolved_epoch not in {expected_epoch, expected_epoch + 1}:
                raise ResearchJournalError("research epoch transition is invalid")
            if resolved_epoch == expected_epoch + 1 and kind != "run_resumed":
                raise ResearchJournalError("only resume may increment a research epoch")
            event = self._build_event(
                run_id=run_id,
                epoch=resolved_epoch,
                sequence=current.sequence + 1,
                kind=kind,
                data=data,
                previous_hash=current.event_hash,
            )
            payload = canonical_json(event.to_dict()).encode("utf-8") + b"\n"
            try:
                run_bytes = path.stat().st_size
            except OSError as exc:
                raise ResearchJournalError(
                    "research journal size is unavailable"
                ) from exc
            if run_bytes + len(payload) > self.max_run_bytes:
                raise ResearchJournalCapacityError(
                    "research journal run byte capacity is exhausted"
                )
            self._append_bytes(path, payload)
            return event

    def replay(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
    ) -> tuple[ResearchEvent, ...]:
        if (
            isinstance(after_sequence, bool)
            or not isinstance(after_sequence, int)
            or after_sequence < 0
        ):
            raise ResearchJournalError("research replay cursor is invalid")
        path = self._path(run_id)
        with self._locked(run_id):
            events = self._read_unlocked(path, repair_torn_tail=False)
        if not events:
            raise ResearchJournalError("research run does not exist")
        return tuple(event for event in events if event.sequence > after_sequence)

    def exists(self, run_id: str) -> bool:
        return self._path(run_id).is_file()

    def list_run_ids(self) -> tuple[str, ...]:
        result: list[str] = []
        for path in sorted(self.root.glob("research-*.jsonl")):
            if path.is_symlink() or not path.is_file():
                raise ResearchJournalError("research journal contains an unsafe entry")
            run_id = path.stem
            self.validate_run_id(run_id)
            result.append(run_id)
        return tuple(result)

    def _storage_usage(self) -> tuple[int, int]:
        run_count = 0
        total_bytes = 0
        try:
            entries = tuple(self.root.iterdir())
        except OSError as exc:
            raise ResearchJournalError("research journal catalog is unreadable") from exc
        for path in entries:
            if not path.name.endswith(".jsonl"):
                continue
            try:
                info = path.lstat()
            except OSError as exc:
                raise ResearchJournalError(
                    "research journal entry is unreadable"
                ) from exc
            if not stat.S_ISREG(info.st_mode) or path.is_symlink():
                raise ResearchJournalError("research journal contains an unsafe entry")
            self.validate_run_id(path.stem)
            run_count += 1
            total_bytes += info.st_size
            if (
                run_count > self.max_runs
                or info.st_size > self.max_run_bytes
                or total_bytes > self.max_total_bytes
            ):
                raise ResearchJournalCapacityError(
                    "research journal existing storage exceeds its configured bound"
                )
        return run_count, total_bytes

    def _build_event(
        self,
        *,
        run_id: str,
        epoch: int,
        sequence: int,
        kind: str,
        data: Mapping[str, Any],
        previous_hash: str,
    ) -> ResearchEvent:
        if not isinstance(kind, str) or not kind or len(kind) > 128:
            raise ResearchJournalError("research event kind is invalid")
        body = dict(data)
        data_sha256 = sha256_json(body)
        material = {
            "schema_version": PROTOCOL_VERSION,
            "event_id": f"revt-{sequence:08d}",
            "sequence": sequence,
            "run_id": run_id,
            "epoch": epoch,
            "kind": kind,
            "recorded_at": self.clock(),
            "data": body,
            "data_sha256": data_sha256,
            "previous_hash": previous_hash,
        }
        event_hash = hashlib.sha256(canonical_json(material).encode("utf-8")).hexdigest()
        try:
            return ResearchEvent(**material, event_hash=event_hash)
        except ContractError as exc:
            raise ResearchJournalError("research event violates its contract") from exc

    def _read_unlocked(self, path: Path, *, repair_torn_tail: bool) -> list[ResearchEvent]:
        if not path.exists():
            return []
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or path.is_symlink():
                raise ResearchJournalError("research journal must be a regular file")
            raw = path.read_bytes()
        except OSError as exc:
            raise ResearchJournalError("research journal is unreadable") from exc
        lines = raw.splitlines(keepends=True)
        events: list[ResearchEvent] = []
        valid = bytearray()
        previous = "0" * 64
        epoch = 0
        for index, line in enumerate(lines):
            final = index == len(lines) - 1
            if not line.endswith(b"\n"):
                if repair_torn_tail and final:
                    self._replace(path, bytes(valid))
                    break
                raise ResearchJournalError("research journal has a torn final record")
            try:
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise TypeError("event is not an object")
                event = ResearchEvent(**value)
            except (UnicodeError, json.JSONDecodeError, TypeError, ContractError) as exc:
                raise ResearchJournalError("research journal contains an invalid event") from exc
            expected_sequence = len(events) + 1
            if (
                event.sequence != expected_sequence
                or event.event_id != f"revt-{expected_sequence:08d}"
                or event.previous_hash != previous
                or event.run_id != path.stem
            ):
                raise ResearchJournalError("research journal event chain is discontinuous")
            if event.data_sha256 != sha256_json(event.data):
                raise ResearchJournalError("research event data hash mismatch")
            material = event.to_dict()
            recorded_hash = material.pop("event_hash")
            expected_hash = hashlib.sha256(canonical_json(material).encode("utf-8")).hexdigest()
            if recorded_hash != expected_hash:
                raise ResearchJournalError("research event hash mismatch")
            if event.epoch not in {epoch, epoch + 1}:
                raise ResearchJournalError("research event epoch is discontinuous")
            if event.epoch == epoch + 1 and event.kind != "run_resumed":
                raise ResearchJournalError("research event epoch changed outside resume")
            epoch = event.epoch
            if events and events[-1].kind == _TERMINAL_EVENT:
                raise ResearchJournalError("research journal extends a terminal event")
            events.append(event)
            previous = recorded_hash
            valid.extend(line)
        if events and events[0].kind != "run_created":
            raise ResearchJournalError("research journal does not begin with run_created")
        return events

    def _append_bytes(self, path: Path, payload: bytes) -> None:
        descriptor = -1
        try:
            descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short research journal write")
                view = view[written:]
            os.fsync(descriptor)
            self._fsync_dir(path.parent)
        except OSError as exc:
            raise ResearchJournalError("research journal is not durably writable") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    def _replace(self, path: Path, data: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{os.getpid()}.repair.tmp")
        descriptor = -1
        try:
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            view = memoryview(data)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short journal repair write")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, path)
            self._fsync_dir(path.parent)
        except OSError as exc:
            raise ResearchJournalError("research torn-tail repair failed") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        descriptor = -1
        try:
            descriptor = os.open(path, os.O_RDONLY)
            os.fsync(descriptor)
        except OSError:
            return
        finally:
            if descriptor >= 0:
                os.close(descriptor)


__all__ = [
    "JournalCASMismatch",
    "ResearchJournal",
    "ResearchJournalCapacityError",
    "ResearchJournalError",
    "utc_now",
]
