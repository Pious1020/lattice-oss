#!/usr/bin/env python3
"""Report remaining spend in the router's durable model-budget ledger.

The router creates and updates the authoritative ledger at
``default_ledger_path()``. ``model_router.governance.DurableBudget`` persists
``spent_nanos`` in that file and rejects a cap mismatch for an existing file;
this is cumulative state across runs, not a per-run allowance. The measured
ledger at the default path contains ``cap_nanos=254080000000`` and accumulated
``spent_nanos=156326470760`` across many runs. The independent owner grant is
$100, with the measured cap establishing a baseline of ``154080000000`` nanos.
The repo-local ledgers are separate custom ``Ledger(path=...)`` scopes: a
measured planning ledger at ``71655000`` nanos matched its own local receipts,
while its call IDs appeared in neither authoritative receipt file. Therefore
both scopes are measured and ``remaining = grant - (durable_spent +
local_spent - baseline)``.

A separate marker beside the durable ledger persists the greatest observed
spend in each scope. A decrease means the durable ledger was reset or a local
ledger was deleted, so the answer is UNKNOWN until an operator explicitly uses
``--reset-high-water``. The marker is not the budget ledger and is never used to
calculate remaining. Its cap check guards continuity after first observation;
the independent expected-cap check rejects a changed cap even when the marker
is absent. A reset that happened before the first observation is unobservable;
that first read establishes the baseline. A run using a new
``LATTICE_MODEL_LEDGER_PATH`` gets a new durable budget scope and must establish
its own high-water observation.

Exit 0 under budget, 1 when spent meets or exceeds the cap, and 2 when the
ledger, local ledgers, marker, or path is unavailable or indicates a reset.
Unknown spend must never read as available budget.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from model_router.governance import default_ledger_path

_LOCAL_LEDGER_NAMES = (
    ".planning-ledger.json",
    ".allocation-ledger.json",
    ".placement-ledger.json",
    "ledger.json",
)
_OWNER_GRANT_NANOS = 100_000_000_000
_EXPECTED_CAP_NANOS = 254_080_000_000
_BASELINE_SPENT_NANOS = _EXPECTED_CAP_NANOS - _OWNER_GRANT_NANOS
_NANOS_PER_USD = 1_000_000_000


def high_water_path(ledger_path: Path) -> Path:
    """Return persistent state beside the configured durable ledger."""

    return ledger_path.with_name(ledger_path.name + ".tracker-state.json")


def read_durable_ledger(path: Path) -> tuple[int, int]:
    """Read and validate the durable ledger's cap and cumulative spend."""

    if path.is_symlink():
        raise ValueError("durable ledger must not be a symlink")
    if not path.is_file():
        raise OSError("durable ledger is not a regular file")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("durable ledger must be a JSON object")

    values: list[int] = []
    for name in ("cap_nanos", "spent_nanos"):
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"durable ledger has invalid {name}")
        values.append(value)
    return values[0], values[1]


def read_local_spend(root: Path) -> tuple[int, int]:
    """Sum the separate repo-local ledger scope without touching durable state."""

    total = 0
    files = 0
    for name in _LOCAL_LEDGER_NAMES:
        for path in root.rglob(name):
            if ".venv" in path.parts:
                continue
            if path.is_symlink():
                raise ValueError(f"repo-local ledger must not be a symlink: {path}")
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"repo-local ledger must be a JSON object: {path}")
            value = data.get("spent_nanos")
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"repo-local ledger has invalid spent_nanos: {path}")
            total += value
            files += 1
    return total, files


def read_high_water(path: Path) -> tuple[int, int, int]:
    """Read cap, durable high-water spend, and local high-water spend."""

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("tracker state must be a JSON object")
    cap_nanos = data.get("cap_nanos")
    durable_spent_nanos = data.get("durable_spent_nanos", data.get("spent_nanos"))
    local_spent_nanos = data.get("local_spent_nanos", 0)
    for name, value in (
        ("cap_nanos", cap_nanos),
        ("durable_spent_nanos", durable_spent_nanos),
        ("local_spent_nanos", local_spent_nanos),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"tracker state has invalid {name}")
    return cap_nanos, durable_spent_nanos, local_spent_nanos


def write_high_water(
    path: Path,
    cap_nanos: int,
    durable_spent_nanos: int,
    local_spent_nanos: int,
) -> None:
    """Persist high-water observations without touching either spend ledger."""

    json_data = {
        "cap_nanos": cap_nanos,
        "spent_nanos": durable_spent_nanos + local_spent_nanos,
        "durable_spent_nanos": durable_spent_nanos,
        "local_spent_nanos": local_spent_nanos,
    }
    path.write_text(json.dumps(json_data, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reset-high-water",
        action="store_true",
        help="explicitly discard prior durable and local high-water observations",
    )
    args = parser.parse_args()

    try:
        path = Path(default_ledger_path())
    except Exception as error:  # noqa: BLE001 - unavailable path means unknown spend
        print(f"WHY: could not resolve durable model budget ledger path: {error}", file=sys.stderr)
        return 2

    try:
        cap_nanos, durable_spent_nanos = read_durable_ledger(path)
    except Exception as error:  # noqa: BLE001 - unreadable ledger means unknown spend
        print(f"WHY: durable model budget ledger unreadable at {path}: {error}", file=sys.stderr)
        return 2

    if cap_nanos != _EXPECTED_CAP_NANOS:
        print(
            f"WHY: durable ledger cap_nanos={cap_nanos} differs from expected "
            f"owner-grant cap_nanos={_EXPECTED_CAP_NANOS}; refusing remaining balance.",
            file=sys.stderr,
        )
        return 2
    if durable_spent_nanos < _BASELINE_SPENT_NANOS:
        print(
            f"WHY: durable ledger spent_nanos={durable_spent_nanos} is below the "
            f"expected grant baseline {_BASELINE_SPENT_NANOS}; refusing remaining balance.",
            file=sys.stderr,
        )
        return 2

    root = Path(__file__).resolve().parents[1]
    try:
        local_spent_nanos, local_files = read_local_spend(root)
    except Exception as error:  # noqa: BLE001 - unreadable local spend means unknown
        print(f"WHY: repo-local model ledger unreadable: {error}", file=sys.stderr)
        return 2

    marker = high_water_path(path)
    previous: tuple[int, int, int] | None = None
    if marker.exists():
        try:
            previous = read_high_water(marker)
        except Exception as error:  # noqa: BLE001 - unreadable marker means unknown spend
            if not args.reset_high_water:
                print(f"WHY: tracker high-water marker unreadable at {marker}: {error}", file=sys.stderr)
                return 2
            print(f"WARNING: replacing unreadable tracker high-water marker at {marker}: {error}")

    if args.reset_high_water:
        if previous is None:
            print(f"WARNING: resetting tracker high-water marker at {marker}; no prior observation")
        else:
            old_cap, old_durable, old_local = previous
            print(
                f"WARNING: resetting tracker high-water marker at {marker}; "
                f"discarding cap_nanos={old_cap} durable_spent_nanos={old_durable} "
                f"local_spent_nanos={old_local}"
            )
        try:
            write_high_water(marker, cap_nanos, durable_spent_nanos, local_spent_nanos)
        except OSError as error:
            print(f"WHY: could not persist tracker high-water marker at {marker}: {error}", file=sys.stderr)
            return 2
    elif previous is None:
        try:
            write_high_water(marker, cap_nanos, durable_spent_nanos, local_spent_nanos)
        except OSError as error:
            print(f"WHY: could not persist tracker high-water marker at {marker}: {error}", file=sys.stderr)
            return 2
    else:
        previous_cap, previous_durable, previous_local = previous
        if previous_cap != cap_nanos:
            print(
                f"WHY: durable ledger cap changed from {previous_cap} to {cap_nanos}; "
                "use --reset-high-water only for a deliberate new budget scope.",
                file=sys.stderr,
            )
            return 2
        if durable_spent_nanos < previous_durable:
            print(
                f"WHY: durable ledger spent_nanos reset from high-water {previous_durable} "
                f"to {durable_spent_nanos}; use --reset-high-water only for a deliberate reset.",
                file=sys.stderr,
            )
            return 2
        if local_spent_nanos < previous_local:
            print(
                f"WHY: repo-local ledger spend decreased from high-water {previous_local} "
                f"to {local_spent_nanos} across {local_files} files; "
                "use --reset-high-water only for a deliberate deletion.",
                file=sys.stderr,
            )
            return 2
        if durable_spent_nanos > previous_durable or local_spent_nanos > previous_local:
            try:
                write_high_water(marker, cap_nanos, durable_spent_nanos, local_spent_nanos)
            except OSError as error:
                print(f"WHY: could not persist tracker high-water marker at {marker}: {error}", file=sys.stderr)
                return 2

    total_spent_nanos = durable_spent_nanos + local_spent_nanos
    cap = cap_nanos / _NANOS_PER_USD
    durable_spent = durable_spent_nanos / _NANOS_PER_USD
    local_spent = local_spent_nanos / _NANOS_PER_USD
    baseline = _BASELINE_SPENT_NANOS / _NANOS_PER_USD
    grant = _OWNER_GRANT_NANOS / _NANOS_PER_USD
    # Round before comparison. Equal float operands can otherwise produce a
    # tiny negative value and let a fully spent budget pass.
    used = round((total_spent_nanos - _BASELINE_SPENT_NANOS) / _NANOS_PER_USD, 6)
    remaining = round((cap_nanos - total_spent_nanos) / _NANOS_PER_USD, 6)
    print(
        f"ledger={path} cap=${cap:.6f} durable_spent=${durable_spent:.6f} "
        f"local_spent=${local_spent:.6f} baseline=${baseline:.6f} "
        f"used=${used:.6f} grant=${grant:.6f} remaining=${remaining:.6f}"
    )
    if remaining <= 0:
        print("WHY: model budget exhausted; stop making model calls.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
