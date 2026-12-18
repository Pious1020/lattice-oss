#!/usr/bin/env python3
"""Verify collision-free insertion paths and captured interfaces from STEP files."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cad_runner.assemblability import AssemblabilityError, verify_assemblability_step_files


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="assemblability JSON contract")
    parser.add_argument("--out", type=Path, help="optional JSON report path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        payload = json.loads(args.config.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise AssemblabilityError("config root must be an object")
        step_paths = payload.get("step_paths")
        plan = payload.get("plan")
        if not isinstance(step_paths, dict) or not isinstance(plan, dict):
            raise AssemblabilityError("config requires step_paths and plan objects")
        report = verify_assemblability_step_files(step_paths, plan)
    except (AssemblabilityError, json.JSONDecodeError, OSError) as exc:
        print(
            json.dumps(
                {
                    "contract_version": "lattice.assemblability/1",
                    "verdict": "not_verifiable",
                    "ok": False,
                    "reason": f"{type(exc).__name__}: {exc}",
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2

    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        if args.out.exists():
            raise SystemExit(f"refusing to overwrite existing report: {args.out}")
        args.out.write_text(encoded, encoding="utf-8")
    sys.stdout.write(encoded)
    return 0 if report["verdict"] in {"verified_correct", "verified_wrong"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
