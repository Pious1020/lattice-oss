"""Concurrency-safe append-only model-call audit log.

Only model identifiers, token/cost metadata, exception *types*, and SHA-256
content digests are persisted.  Prompt/output bodies and credentials never are.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class CallLogError(RuntimeError):
    """The audit log cannot be trusted or durably extended."""


def content_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


RUN_ID_ENV_VAR = "LATTICE_RUN_ID"
_RUN_ID_MAX_LENGTH = 64


def _resolved_run_id(run_id: str | None) -> str | None:
    """The run this process belongs to, or None when no run declared one.

    WHY THIS EXISTS
    Receipts carried no run identity, so a call could not be attributed to the
    run that made it. Measured 2026-08-01 on the 8,876-row durable log: one
    `prompt_sha256` appears 26 times, and there is no way to tell whether that is
    one run resampling or twenty-six runs re-asking, because the only ordering
    signal is `seq` and benches interleave at `--concurrency 3`. A seq-gap
    heuristic was tried and is not sound evidence for exactly that reason.

    WHY NOT A TIMESTAMP
    The audit log is deliberately time-free and that is enforced:
    `test_calllog_replay_contract` asserts `ts`, `timestamp` and `time` are all
    absent, and requires the file to be byte-identical across clock changes. A
    run id is an INPUT, not a reading of the clock, so it preserves both
    properties -- the same inputs still produce the same bytes. When a run needs
    a wall-clock time, it is recovered by joining this id to the run marker that
    already records one, rather than by storing the same fact twice.

    WHY THE ENVIRONMENT
    A bench spawns one subprocess per request, so a value generated per process
    would label every part a different run and answer nothing. The id has to
    cross the process boundary, and the environment is the channel that already
    does. Absent or blank means absent: an unlabelled call is recorded as
    unlabelled rather than guessed at, and the field is omitted entirely so the
    historical record keeps its exact shape.
    """

    candidate = run_id if run_id is not None else os.environ.get(RUN_ID_ENV_VAR)
    if candidate is None:
        return None
    candidate = candidate.strip()
    if not candidate:
        return None
    if len(candidate) > _RUN_ID_MAX_LENGTH:
        raise ValueError("model call audit run id is too long")
    if not all(character.isalnum() or character in "-_." for character in candidate):
        raise ValueError("model call audit run id has unsupported characters")
    return candidate


class CallLog:
    """Locked JSONL log with monotonic sequence numbers across processes."""

    def __init__(self, path: str | Path, *, run_id: str | None = None) -> None:
        self.path = Path(path).expanduser()
        if not self.path.is_absolute():
            raise ValueError("model call audit path must be absolute")
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.run_id = _resolved_run_id(run_id)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise CallLogError("model call audit directory or lock is unavailable") from exc
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        except OSError as exc:
            raise CallLogError("model call audit lock failed") from exc
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def _entries_unlocked(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        if self.path.is_symlink() or not self.path.is_file():
            raise CallLogError("model call audit must be a regular non-symlink file")
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise CallLogError("model call audit is unreadable") from exc
        if raw and not raw.endswith(b"\n"):
            raise CallLogError("model call audit has a partial final record")
        entries: list[dict[str, Any]] = []
        for expected_seq, line in enumerate(raw.splitlines(), start=1):
            try:
                entry = json.loads(line)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise CallLogError("model call audit contains invalid JSON") from exc
            if not isinstance(entry, dict) or entry.get("seq") != expected_seq:
                raise CallLogError("model call audit sequence is corrupt")
            entries.append(entry)
        return entries

    def _append(self, entry: dict[str, Any]) -> None:
        # The one write site every record type funnels through, so run identity is
        # attached once rather than restated in each `record_*` method. A second
        # copy of the same fact is the bug class this project keeps rediscovering.
        with self._locked():
            entries = self._entries_unlocked()
            record = {"seq": len(entries) + 1, **entry}
            if self.run_id is not None:
                record["run_id"] = self.run_id
            payload = (
                json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
                + "\n"
            ).encode("utf-8")
            descriptor = -1
            try:
                descriptor = os.open(
                    self.path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600
                )
                view = memoryview(payload)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError("short model call audit write")
                    view = view[written:]
                os.fsync(descriptor)
            except OSError as exc:
                raise CallLogError("model call audit is not durably writable") from exc
            finally:
                if descriptor >= 0:
                    os.close(descriptor)

    def record(
        self,
        task: str,
        tier: str,
        model_id: str,
        prompt: str,
        output: str,
        in_tok: int,
        out_tok: int,
        usd: float,
    ) -> None:
        """Append the legacy one-record successful-call schema."""

        self._append(
            {
                "task": task,
                "tier": tier,
                "model_id": model_id,
                "prompt_sha256": content_sha256(prompt),
                "output_sha256": content_sha256(output),
                "in_tok": in_tok,
                "out_tok": out_tok,
                "usd": usd,
            }
        )

    def record_event(
        self,
        *,
        event: str,
        call_id: str,
        task: str,
        tier: str,
        model_id: str,
        prompt: str,
        reserved_usd: float,
        output: str | None = None,
        in_tok: int = 0,
        out_tok: int = 0,
        usd: float = 0.0,
        error_type: str | None = None,
    ) -> None:
        """Append a started/succeeded/failed governance event."""

        if event not in {"started", "succeeded", "failed"}:
            raise ValueError("unsupported model call audit event")
        entry: dict[str, Any] = {
            "event": event,
            "call_id": call_id,
            "task": task,
            "tier": tier,
            "model_id": model_id,
            "prompt_sha256": content_sha256(prompt),
            "reserved_usd": reserved_usd,
            "in_tok": in_tok,
            "out_tok": out_tok,
            "usd": usd,
        }
        if output is not None:
            entry["output_sha256"] = content_sha256(output)
        if error_type is not None:
            entry["error_type"] = error_type
        self._append(entry)

    def record_external_event(
        self,
        *,
        event: str,
        call_id: str,
        task: str,
        provider_id: str,
        operation: str,
        request: str,
        reserved_usd: float,
        response: str | None = None,
        request_bytes: int = 0,
        response_bytes: int = 0,
        error_type: str | None = None,
    ) -> None:
        """Append a hash-only audit event for a non-model provider operation."""

        if event not in {"started", "succeeded", "failed"}:
            raise ValueError("unsupported external provider audit event")
        entry: dict[str, Any] = {
            "event": event,
            "call_id": call_id,
            "task": task,
            "tier": "external",
            "provider_id": provider_id,
            "operation": operation,
            "request_sha256": content_sha256(request),
            "request_bytes": request_bytes,
            "response_bytes": response_bytes,
            "reserved_usd": reserved_usd,
            "usd": 0.0,
            "usage_unit": "bytes",
        }
        if response is not None:
            entry["response_sha256"] = content_sha256(response)
        if error_type is not None:
            entry["error_type"] = error_type
        self._append(entry)

    def record_cache_hit(
        self,
        *,
        cache_key: str,
        request_sha256: str,
        original_call_id: str,
    ) -> None:
        """Append a deterministic-replay cache-hit event.

        A cache hit replays a previously published transaction verbatim:
        no provider is called and no budget primitive is touched, so this
        event carries no tokens, no cost, and no ``"succeeded"`` semantics.
        It exists purely for audit continuity, tying the replayed request
        back to ``original_call_id``, the call that actually produced the
        cached artifact.  This is an additive widening of the audit
        vocabulary: ``record_event`` and ``record_external_event`` still
        only accept ``{"started", "succeeded", "failed"}`` for their own
        events.
        """

        for field_name, value in (
            ("cache_key", cache_key),
            ("request_sha256", request_sha256),
        ):
            if (
                not isinstance(value, str)
                or len(value) != 64
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(f"model call audit cache-hit {field_name} is invalid")
        if (
            not isinstance(original_call_id, str)
            or not original_call_id
            or len(original_call_id) > 256
            or "\x00" in original_call_id
        ):
            raise ValueError("model call audit cache-hit original_call_id is invalid")
        self._append(
            {
                "event": "cache_hit",
                "cache_key": cache_key,
                "request_sha256": request_sha256,
                "original_call_id": original_call_id,
            }
        )

    def succeeded_call_id(
        self,
        *,
        task: str,
        prompt: str,
        output: str,
    ) -> str | None:
        """Return the durable call ID for one exact successful invocation."""

        prompt_digest = content_sha256(prompt)
        output_digest = content_sha256(output)
        with self._locked():
            entries = self._entries_unlocked()
        for entry in reversed(entries):
            if (
                entry.get("event") == "succeeded"
                and entry.get("task") == task
                and entry.get("prompt_sha256") == prompt_digest
                and entry.get("output_sha256") == output_digest
            ):
                call_id = entry.get("call_id")
                return call_id if isinstance(call_id, str) and call_id else None
        return None

    def totals(self) -> dict[str, Any]:
        """Aggregate legacy records and successful governance events."""

        with self._locked():
            entries = self._entries_unlocked()
        calls = 0
        total_in = 0
        total_out = 0
        total_usd = 0.0
        by_tier: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if "event" in entry and entry["event"] != "succeeded":
                continue
            calls += 1
            total_in += entry.get("in_tok", 0)
            total_out += entry.get("out_tok", 0)
            total_usd += entry.get("usd", 0.0)
            tier = entry.get("tier", "unknown")
            tier_totals = by_tier.setdefault(
                tier, {"calls": 0, "in_tok": 0, "out_tok": 0, "usd": 0.0}
            )
            tier_totals["calls"] += 1
            tier_totals["in_tok"] += entry.get("in_tok", 0)
            tier_totals["out_tok"] += entry.get("out_tok", 0)
            tier_totals["usd"] += entry.get("usd", 0.0)
        return {
            "calls": calls,
            "in_tok": total_in,
            "out_tok": total_out,
            "usd": round(total_usd, 8),
            "by_tier": by_tier,
        }
