#!/usr/bin/env python
"""Find and report EVERY model-budget ledger this installation can reach.

Five distinct ledgers have blocked work in this project, in three unrelated roots:

  ~/.lattice/tool-runtime/governance/model-budget.json
  ~/Library/Application Support/Lattice/model-governance/budget-v1.json   <- the
      path `Router()` defaults to, and the one missed twice
  <repo>/runs/deep-research-v1/worker/governance/model-budget.json
  <run-dir>/ledger.json                    (per-run, created by the CLIs)
  <run-dir>/.work-*/ledger.json            (per-part, created by make_assembly)

Each has its own cap and its own accumulated spend, and any one of them at its cap
stops work with a message that names a number but not a FILE. Raising "the budget"
has silently meant raising one of five, three times now:

  LOOP_STATE 150  a budget leak
  LOOP_STATE 163  "a THIRD ledger -- the one production actually uses"
  2026-07-30      a FIFTH, at $49.22 of $50, after two others were raised to $200

`committed` is spent PLUS live reservations, so a ledger can refuse work while its
spend looks small: a structured call reserves against its max_tokens, which is
~$0.53 at 32k tokens and Gemini rates, against ~$0.06 of real spend for a whole
part. A ledger can therefore be exhausted by reservations alone.

Read-only by default. `--raise-to USD` sets every ledger's cap and clears spend,
which is destructive to spend history and so must be asked for explicitly.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def candidate_paths(extra_roots: list[Path]) -> list[Path]:
    paths: list[Path] = []
    try:
        from model_router.governance import default_ledger_path

        paths.append(Path(default_ledger_path()))
    except Exception:  # noqa: BLE001 - the doctor must run even when imports fail
        pass
    home = Path.home()
    paths.extend(
        [
            home / ".lattice/tool-runtime/governance/model-budget.json",
            home
            / "Library/Application Support/Lattice/model-governance/budget-v1.json",
        ]
    )
    for name in ("LATTICE_MODEL_LEDGER_PATH",):
        configured = os.environ.get(name)
        if configured:
            paths.append(Path(configured).expanduser())
    for root in extra_roots:
        paths.extend(root.rglob("model-budget.json"))
        paths.extend(root.rglob("ledger.json"))
        paths.extend(root.rglob("budget-v1.json"))
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in paths:
        resolved = path.expanduser()
        if resolved in seen:
            continue
        seen.add(resolved)
        unique.append(resolved)
    return unique


def describe(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    try:
        state = json.loads(path.read_text())
    except Exception:  # noqa: BLE001
        return {"path": str(path), "error": "unreadable"}
    reservations = state.get("reservations") or {}
    reserved = sum(
        int(item.get("reserved_nanos", 0))
        for item in reservations.values()
        if isinstance(item, dict)
    )
    spent = int(state.get("spent_nanos", 0))
    cap = int(state.get("cap_nanos", 0))
    committed = spent + reserved
    return {
        "path": str(path),
        "cap_usd": cap / 1e9,
        "spent_usd": spent / 1e9,
        "reservations": len(reservations),
        "reserved_usd": reserved / 1e9,
        "committed_usd": committed / 1e9,
        # This is what actually stops work, and it is not the spend figure.
        "headroom_usd": (cap - committed) / 1e9,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        help="extra directory to search recursively (repeatable)",
    )
    parser.add_argument(
        "--raise-to",
        type=float,
        default=None,
        help="set every ledger's cap to this many USD and clear spend (destructive)",
    )
    args = parser.parse_args()

    roots = [Path(r).expanduser() for r in args.root]
    found = [d for d in (describe(p) for p in candidate_paths(roots)) if d]
    if not found:
        print("no model-budget ledgers found")
        return 0

    print(f"{len(found)} ledger(s):\n")
    blocked = 0
    for entry in found:
        if entry.get("error"):
            print(f"  [unreadable] {entry['path']}")
            continue
        headroom = float(entry["headroom_usd"])
        flag = "  <-- BLOCKS WORK" if headroom < 1.0 else ""
        blocked += headroom < 1.0
        print(f"  {entry['path']}")
        print(
            f"      cap ${entry['cap_usd']:.2f}  spent ${entry['spent_usd']:.4f}  "
            f"reservations {entry['reservations']} (${entry['reserved_usd']:.4f})"
        )
        print(
            f"      committed ${entry['committed_usd']:.4f}  "
            f"headroom ${headroom:.4f}{flag}"
        )

    if args.raise_to is not None:
        if args.raise_to <= 0:
            print("\n--raise-to must be positive")
            return 2
        print(f"\nraising every cap to ${args.raise_to:.2f} and clearing spend")
        for entry in found:
            if entry.get("error"):
                continue
            path = Path(str(entry["path"]))
            state = json.loads(path.read_text())
            state["cap_nanos"] = int(args.raise_to * 10**9)
            state["spent_nanos"] = 0
            state["reservations"] = {}
            path.write_text(json.dumps(state, sort_keys=True))
            print(f"  raised {path}")
        return 0

    if blocked:
        print(
            f"\n{blocked} ledger(s) have under $1 of headroom and will refuse work. "
            "Headroom is cap minus (spent + live reservations), so a ledger can "
            "block while its spend looks small."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
