from __future__ import annotations

import json
from pathlib import Path

import pytest

from model_router.governance import DurableBudget, LedgerStateError, Reservation
from model_router.router import BudgetExceeded


def _ledger(tmp_path: Path, cap_usd: float = 1.0) -> DurableBudget:
    return DurableBudget(tmp_path / "budget-v1.json", cap_usd)


def _dead_pid() -> int:
    # PID 2^22 - 1 is above every platform's default pid_max and is never live.
    return 4_194_303


def test_reservation_records_its_owning_process(tmp_path: Path) -> None:
    budget = _ledger(tmp_path)
    budget.reserve("layout_proposal", "mid", 0.10)

    state = json.loads((tmp_path / "budget-v1.json").read_text())
    entry = next(iter(state["reservations"].values()))
    assert isinstance(entry["owner_pid"], int) and entry["owner_pid"] > 0


def test_orphaned_reservation_is_reclaimed_instead_of_blocking_forever(
    tmp_path: Path,
) -> None:
    budget = _ledger(tmp_path)
    path = tmp_path / "budget-v1.json"

    # A run that was killed: reserved almost the whole cap, never settled.
    state = json.loads(path.read_text())
    state["reservations"]["orphan"] = {
        "reserved_nanos": 950_000_000,
        "task": "cad_generation",
        "tier": "strong",
        "owner_pid": _dead_pid(),
    }
    path.write_text(json.dumps(state))

    # Without reclamation this raises BudgetExceeded and nothing can ever run.
    reservation = budget.reserve("layout_proposal", "mid", 0.10)

    assert reservation.reserved_usd == pytest.approx(0.10)
    remaining = json.loads(path.read_text())["reservations"]
    assert "orphan" not in remaining


def test_live_process_reservation_is_never_reclaimed(tmp_path: Path) -> None:
    budget = _ledger(tmp_path)
    path = tmp_path / "budget-v1.json"

    live = budget.reserve("cad_generation", "strong", 0.90)
    # Releasing a live process's reservation would let the cap be exceeded.
    with pytest.raises(BudgetExceeded):
        budget.reserve("layout_proposal", "mid", 0.50)

    assert live.reservation_id in json.loads(path.read_text())["reservations"]


def test_legacy_reservation_without_owner_still_validates(tmp_path: Path) -> None:
    budget = _ledger(tmp_path)
    path = tmp_path / "budget-v1.json"

    state = json.loads(path.read_text())
    state["reservations"]["legacy"] = {
        "reserved_nanos": 1_000,
        "task": "layout_proposal",
        "tier": "mid",
    }
    path.write_text(json.dumps(state))

    # Ledgers written before ownership existed must keep loading, and an
    # unattributable reservation is kept rather than guessed at.
    snapshot = budget.snapshot()
    assert snapshot["pending_reservations"] == 1


def test_reservation_with_invalid_owner_is_rejected(tmp_path: Path) -> None:
    budget = _ledger(tmp_path)
    path = tmp_path / "budget-v1.json"

    state = json.loads(path.read_text())
    state["reservations"]["bad"] = {
        "reserved_nanos": 1_000,
        "task": "layout_proposal",
        "tier": "mid",
        "owner_pid": 0,
    }
    path.write_text(json.dumps(state))

    with pytest.raises(LedgerStateError):
        budget.snapshot()


def test_cancel_still_releases_a_live_reservation(tmp_path: Path) -> None:
    budget = _ledger(tmp_path)
    reservation = budget.reserve("layout_proposal", "mid", 0.50)

    budget.cancel(
        Reservation(
            reservation.reservation_id,
            reservation.task,
            reservation.tier,
            reservation.reserved_nanos,
        )
    )

    assert budget.snapshot()["pending_reservations"] == 0
