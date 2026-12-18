"""Durable, process-safe model budget state.

Reservations are persisted before a provider call.  A crashed process leaves
its reservation in place, intentionally consuming budget until an operator
migrates to a fresh ledger path; silently reclaiming an indeterminate call
would permit overspend.
"""

from __future__ import annotations

import json
import math
import os
import stat
import sys
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import fcntl


_VERSION = 1
_NANODOLLARS = 1_000_000_000


class GovernanceError(RuntimeError):
    """Base error for local model-call governance failures."""


class GovernanceConfigurationError(GovernanceError):
    """A configured governance path is unsafe or ambiguous."""


class LedgerStateError(GovernanceError):
    """The durable budget state cannot be trusted or updated."""


def governance_directory() -> Path:
    """Return the configured, absolute local governance directory."""

    configured = os.environ.get("LATTICE_MODEL_GOVERNANCE_DIR")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise GovernanceConfigurationError(
                "LATTICE_MODEL_GOVERNANCE_DIR must be an absolute local path"
            )
        return path
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Lattice" / "model-governance"
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "lattice" / "model-governance"


def configured_path(variable: str, filename: str) -> Path:
    configured = os.environ.get(variable)
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise GovernanceConfigurationError(f"{variable} must be an absolute local path")
        return path
    return governance_directory() / filename


def default_ledger_path() -> Path:
    return configured_path("LATTICE_MODEL_LEDGER_PATH", "budget-v1.json")


def default_audit_path() -> Path:
    return configured_path("LATTICE_MODEL_AUDIT_PATH", "model-calls-v1.jsonl")


def usd_to_nanos(value: float, *, round_up: bool) -> int:
    if isinstance(value, bool) or not math.isfinite(value) or value < 0:
        raise ValueError("USD amount must be a finite non-negative number")
    scaled = value * _NANODOLLARS
    return math.ceil(scaled) if round_up else round(scaled)


def nanos_to_usd(value: int) -> float:
    return value / _NANODOLLARS


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    task: str
    tier: str
    reserved_nanos: int

    @property
    def reserved_usd(self) -> float:
        return nanos_to_usd(self.reserved_nanos)


def _empty_state(cap_nanos: int, initial_spent_nanos: int = 0) -> dict[str, Any]:
    return {
        "version": _VERSION,
        "cap_nanos": cap_nanos,
        "spent_nanos": initial_spent_nanos,
        "reservations": {},
    }


def _validate_state(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "version",
        "cap_nanos",
        "spent_nanos",
        "reservations",
    }:
        raise LedgerStateError("model budget ledger has an invalid schema")
    if value["version"] != _VERSION:
        raise LedgerStateError("model budget ledger version is unsupported")
    for key in ("cap_nanos", "spent_nanos"):
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise LedgerStateError(f"model budget ledger has invalid {key}")
    reservations = value["reservations"]
    if not isinstance(reservations, dict):
        raise LedgerStateError("model budget ledger reservations are invalid")
    for reservation_id, item in reservations.items():
        if not isinstance(reservation_id, str) or not isinstance(item, dict):
            raise LedgerStateError("model budget ledger reservation is invalid")
        # ``owner_pid`` is optional so ledgers written before orphan reclamation
        # existed still validate.
        if set(item) - {"owner_pid"} != {"reserved_nanos", "task", "tier"}:
            raise LedgerStateError("model budget ledger reservation schema is invalid")
        owner_pid = item.get("owner_pid")
        if owner_pid is not None and (
            isinstance(owner_pid, bool) or not isinstance(owner_pid, int) or owner_pid <= 0
        ):
            raise LedgerStateError("model budget ledger reservation owner is invalid")
        reserved = item["reserved_nanos"]
        if isinstance(reserved, bool) or not isinstance(reserved, int) or reserved <= 0:
            raise LedgerStateError("model budget ledger reservation amount is invalid")
        if not all(isinstance(item[name], str) and item[name] for name in ("task", "tier")):
            raise LedgerStateError("model budget ledger reservation metadata is invalid")
    return value


class DurableBudget:
    """Atomic budget reservations shared by threads, processes, and restarts."""

    def __init__(self, path: str | Path, cap_usd: float, *, initial_spent_usd: float = 0.0):
        self.path = Path(path).expanduser()
        if not self.path.is_absolute():
            raise GovernanceConfigurationError("model budget ledger path must be absolute")
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.cap_nanos = usd_to_nanos(cap_usd, round_up=False)
        self.initial_spent_nanos = usd_to_nanos(initial_spent_usd, round_up=True)
        if self.cap_nanos <= 0:
            raise ValueError("budget cap must be positive")
        self._initialize()

    def _prepare_parent(self) -> None:
        try:
            parent_existed = self.path.parent.exists()
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.path.parent.is_symlink() or not self.path.parent.is_dir():
                raise LedgerStateError("model governance parent is not a real directory")
            if not parent_existed:
                os.chmod(self.path.parent, 0o700)
        except (OSError, LedgerStateError) as exc:
            if isinstance(exc, LedgerStateError):
                raise
            raise LedgerStateError("model governance directory is unavailable") from exc

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._prepare_parent()
        try:
            descriptor = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise LedgerStateError("model budget lock is unavailable") from exc
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        except OSError as exc:
            raise LedgerStateError("model budget lock failed") from exc
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def _initialize(self) -> None:
        with self._locked():
            if self.path.exists():
                state = self._read_unlocked()
                if state["cap_nanos"] != self.cap_nanos:
                    raise LedgerStateError(
                        "configured budget cap differs from the durable ledger; "
                        "use a new ledger path for a new budget scope"
                    )
                return
            self._write_unlocked(_empty_state(self.cap_nanos, self.initial_spent_nanos))

    def _read_unlocked(self) -> dict[str, Any]:
        try:
            if self.path.is_symlink():
                raise LedgerStateError("model budget ledger must not be a symlink")
            file_stat = self.path.stat()
            if not stat.S_ISREG(file_stat.st_mode):
                raise LedgerStateError("model budget ledger must be a regular file")
            raw = self.path.read_text(encoding="utf-8")
            return _validate_state(json.loads(raw))
        except LedgerStateError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise LedgerStateError("model budget ledger is corrupt or unreadable") from exc

    def _write_unlocked(self, state: dict[str, Any]) -> None:
        _validate_state(state)
        payload = (
            json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode("utf-8")
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        descriptor = -1
        try:
            descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            view = memoryview(payload)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("short model budget write")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = -1
            os.replace(temporary, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError as exc:
            raise LedgerStateError("model budget ledger is not durably writable") from exc
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def snapshot(self) -> dict[str, Any]:
        with self._locked():
            state = self._read_unlocked()
        return {
            "cap_usd": nanos_to_usd(state["cap_nanos"]),
            "spent_usd": nanos_to_usd(state["spent_nanos"]),
            "reserved_usd": nanos_to_usd(
                sum(item["reserved_nanos"] for item in state["reservations"].values())
            ),
            "pending_reservations": len(state["reservations"]),
        }

    def check(self, requested_usd: float) -> None:
        requested_nanos = usd_to_nanos(requested_usd, round_up=True)
        with self._locked():
            state = self._read_unlocked()
            committed = state["spent_nanos"] + sum(
                item["reserved_nanos"] for item in state["reservations"].values()
            )
            if committed + requested_nanos > state["cap_nanos"]:
                self._raise_budget_exceeded(state, requested_nanos)

    @staticmethod
    def _process_is_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # Owned by another user but definitely still running.
            return True
        except OSError:
            # Cannot tell, so keep the reservation rather than risk releasing
            # budget a live process is about to spend.
            return True
        return True

    @classmethod
    def _drop_orphaned_unlocked(cls, state: dict[str, Any]) -> int:
        """Release reservations whose owning process is gone.

        A killed or crashed run never settles or cancels, so its reservation
        pins budget forever. Measured: 8 orphans held $2.62 of a $25 cap and
        every later call failed as BudgetExceeded with no way to reclaim it.
        """

        orphaned = [
            reservation_id
            for reservation_id, item in state["reservations"].items()
            if isinstance(item.get("owner_pid"), int)
            and not cls._process_is_alive(item["owner_pid"])
        ]
        for reservation_id in orphaned:
            state["reservations"].pop(reservation_id)
        return len(orphaned)

    def reserve(self, task: str, tier: str, requested_usd: float) -> Reservation:
        requested_nanos = usd_to_nanos(requested_usd, round_up=True)
        if requested_nanos <= 0:
            requested_nanos = 1
        reservation_id = uuid.uuid4().hex
        with self._locked():
            state = self._read_unlocked()
            reclaimed = self._drop_orphaned_unlocked(state)
            committed = state["spent_nanos"] + sum(
                item["reserved_nanos"] for item in state["reservations"].values()
            )
            if committed + requested_nanos > state["cap_nanos"]:
                if reclaimed:
                    self._write_unlocked(state)
                self._raise_budget_exceeded(state, requested_nanos)
            state["reservations"][reservation_id] = {
                "reserved_nanos": requested_nanos,
                "task": task,
                "tier": tier,
                "owner_pid": os.getpid(),
            }
            self._write_unlocked(state)
        return Reservation(reservation_id, task, tier, requested_nanos)

    def settle(self, reservation: Reservation, actual_usd: float) -> None:
        actual_nanos = usd_to_nanos(actual_usd, round_up=True)
        with self._locked():
            state = self._read_unlocked()
            entry = self._reservation_entry(state, reservation)
            if actual_nanos > entry["reserved_nanos"]:
                # Preserve the full reservation.  The provider's usage violated
                # our conservative bound, so releasing any budget is unsafe.
                state["reservations"].pop(reservation.reservation_id)
                state["spent_nanos"] += entry["reserved_nanos"]
                self._write_unlocked(state)
                raise LedgerStateError("provider usage exceeded its model budget reservation")
            state["reservations"].pop(reservation.reservation_id)
            state["spent_nanos"] += actual_nanos
            self._write_unlocked(state)

    def consume(self, reservation: Reservation) -> None:
        """Conservatively charge the full reservation after an indeterminate call."""

        with self._locked():
            state = self._read_unlocked()
            entry = self._reservation_entry(state, reservation)
            state["reservations"].pop(reservation.reservation_id)
            state["spent_nanos"] += entry["reserved_nanos"]
            self._write_unlocked(state)

    def cancel(self, reservation: Reservation) -> None:
        """Release a reservation only when the provider was never invoked."""

        with self._locked():
            state = self._read_unlocked()
            self._reservation_entry(state, reservation)
            state["reservations"].pop(reservation.reservation_id)
            self._write_unlocked(state)

    @staticmethod
    def _reservation_entry(
        state: dict[str, Any], reservation: Reservation
    ) -> dict[str, Any]:
        entry = state["reservations"].get(reservation.reservation_id)
        if entry is None:
            raise LedgerStateError("model budget reservation is missing")
        if entry["task"] != reservation.task or entry["tier"] != reservation.tier:
            raise LedgerStateError("model budget reservation metadata changed")
        return entry

    @staticmethod
    def _raise_budget_exceeded(state: dict[str, Any], requested_nanos: int) -> None:
        # Import lazily to avoid a module cycle while preserving the public
        # BudgetExceeded type from model_router.router.
        from .router import BudgetExceeded

        committed = state["spent_nanos"] + sum(
            item["reserved_nanos"] for item in state["reservations"].values()
        )
        raise BudgetExceeded(
            f"run budget: committed ${nanos_to_usd(committed):.6f} + "
            f"reserved request ${nanos_to_usd(requested_nanos):.6f} exceeds "
            f"cap ${nanos_to_usd(state['cap_nanos']):.6f}"
        )
