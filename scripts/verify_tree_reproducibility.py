#!/usr/bin/env python
"""AC-09: does the same prompt produce a byte-identical evidence tree, three times?

The existing `verify_reproducibility.py` compares ONE artifact of each class and calls
multiple files ambiguous. That is not this criterion. AC-09 asks whether the whole
evidence bundle is reproducible: the same set of relative paths, and identical raw
bytes for every one of them.

WHAT THIS DELIBERATELY DOES NOT DO
It does not normalise geometry, canonicalise JSON, or skip files that "obviously"
vary. A determinism check that quietly excludes the parts that are not deterministic
measures nothing. Every excluded path must be named on the command line, appears in
the report, and turns the verdict advisory -- because an exclusion is a claim about
what does not matter, and that claim belongs to a reader, not to this script.

THE TWO STRUCTURAL EXCEPTIONS, STATED PLAINLY
1. `make_part.py` names its output directory with a wall-clock timestamp. That name is
   chosen by the CLI, not produced by the pipeline, so comparison is rooted at each
   run's part directory and the NAME is reported rather than compared. If the name
   itself mattered, no run could match another and the check would be vacuous.
2. The workspace id is derived from (request, generation), and `generation` defaults
   to a timestamp -- a deliberate run-separator so re-runs do not collide. That is
   correct for ordinary use and fatal for a determinism comparison, so this script
   PINS it via `--generation`. Pinning is not normalising: it fixes an input, it does
   not forgive a difference in an output.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPORT_VERSION = "lattice.tree-reproducibility/1"

# Files that ARE the part, as opposed to the record of it. Reported separately
# because "the tree differs" hides the difference between a pipeline that builds a
# different part each time and one that builds the identical part and writes a
# different note about it. Both are failures of AC-09 as written; only the first
# means the engine is not reproducible.
ARTIFACT_SUFFIXES = (".step", ".stl")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _part_root(run_root: Path) -> Path | None:
    """The single artifact directory a run produced, or None if that is ambiguous."""

    candidates = sorted(p.parent for p in run_root.rglob("part_ir.json"))
    if len(candidates) != 1:
        return None
    return candidates[0]


def _tree(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): _sha256(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _run_once(brief: str, out_root: Path, *, timeout_s: int) -> dict[str, Any]:
    out_root.mkdir(parents=True, exist_ok=True)
    started = subprocess.run(
        [
            sys.executable,
            "make_part.py",
            brief,
            "--out",
            str(out_root),
            # Pin the run-separator so two runs can produce the same workspace id.
            # Every other difference remains a real difference.
            "--generation",
            "reproducibility",
        ],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        env={**os.environ, "PYTHONHASHSEED": "0"},
        check=False,
    )
    part_root = _part_root(out_root)
    return {
        "returncode": started.returncode,
        "part_directory": None if part_root is None else part_root.name,
        "tree": {} if part_root is None else _tree(part_root),
        "stderr_tail": started.stderr[-2_000:],
    }


def compare(runs: list[dict[str, Any]], *, excluded: frozenset[str]) -> dict[str, Any]:
    """Compare every run against the first, on paths and on bytes."""

    produced = [run for run in runs if run["tree"]]
    if len(produced) < 2:
        return {
            "verdict": "not_verifiable",
            "reason": (
                f"only {len(produced)} of {len(runs)} runs produced an unambiguous "
                "artifact directory; determinism cannot be decided either way"
            ),
        }
    def _filtered(tree: dict[str, str]) -> dict[str, str]:
        return {k: v for k, v in tree.items() if k not in excluded}

    reference = _filtered(produced[0]["tree"])
    path_mismatches: list[dict[str, Any]] = []
    byte_mismatches: list[dict[str, Any]] = []
    for index, run in enumerate(produced[1:], start=1):
        tree = _filtered(run["tree"])
        if set(tree) != set(reference):
            path_mismatches.append(
                {
                    "run": index,
                    "missing": sorted(set(reference) - set(tree)),
                    "unexpected": sorted(set(tree) - set(reference)),
                }
            )
        for path in sorted(set(tree) & set(reference)):
            if tree[path] != reference[path]:
                byte_mismatches.append(
                    {
                        "run": index,
                        "path": path,
                        "reference_sha256": reference[path],
                        "actual_sha256": tree[path],
                    }
                )
    identical = not path_mismatches and not byte_mismatches
    artifact_paths = sorted(
        path for path in reference if path.lower().endswith(ARTIFACT_SUFFIXES)
    )
    artifact_mismatches = [
        item for item in byte_mismatches if item["path"] in set(artifact_paths)
    ]
    return {
        "verdict": "verified_correct" if identical else "verified_wrong",
        # An exclusion is a claim that something does not matter. That claim belongs
        # to a reader, so it is surfaced and it downgrades the result to advisory.
        "advisory_only": bool(excluded),
        "excluded_paths": sorted(excluded),
        "runs_compared": len(produced),
        "files_compared": len(reference),
        "path_mismatches": path_mismatches,
        "byte_mismatches": byte_mismatches,
        # The distinction that makes a red verdict actionable.
        "artifact_files": artifact_paths,
        "artifact_bytes_identical": not artifact_mismatches and not path_mismatches,
        "record_only_drift": bool(byte_mismatches) and not artifact_mismatches,
        # Reported, never compared: the CLI stamps this with wall-clock time.
        "part_directory_names": [run["part_directory"] for run in produced],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief", help="the exact prompt bytes to reproduce")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--root", required=True, help="empty directory for the run roots")
    parser.add_argument("--timeout-s", type=int, default=1800)
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="relative path to exclude; each one makes the verdict advisory",
    )
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    if args.runs < 2:
        print("determinism needs at least two runs to compare", file=sys.stderr)
        return 2
    root = Path(args.root).expanduser()
    runs: list[dict[str, Any]] = []
    for index in range(args.runs):
        run_root = root / f"run-{index}"
        if run_root.exists() and any(run_root.iterdir()):
            print(f"{run_root} is not empty; a cold run needs an empty root", file=sys.stderr)
            return 2
        print(f"run {index + 1}/{args.runs} ...", flush=True)
        run = _run_once(args.brief, run_root, timeout_s=args.timeout_s)
        state = "produced" if run["tree"] else "no artifact"
        print(f"  exit={run['returncode']} {state} ({len(run['tree'])} files)")
        runs.append(run)

    report = {
        "schema_version": REPORT_VERSION,
        "brief_sha256": hashlib.sha256(args.brief.encode()).hexdigest(),
        "requested_runs": args.runs,
        **compare(runs, excluded=frozenset(args.exclude)),
    }
    print()
    print(f"verdict: {report['verdict']}")
    if report.get("reason"):
        print(f"  {report['reason']}")
    for mismatch in report.get("path_mismatches", []):
        print(f"  run {mismatch['run']}: path set differs")
        for path in mismatch["missing"]:
            print(f"    only in run 0: {path}")
        for path in mismatch["unexpected"]:
            print(f"    only in run {mismatch['run']}: {path}")
    for mismatch in report.get("byte_mismatches", []):
        print(f"  run {mismatch['run']}: {mismatch['path']} differs")
        print(f"    run 0 {mismatch['reference_sha256'][:16]}  vs  {mismatch['actual_sha256'][:16]}")
    if report.get("artifact_files"):
        state = "IDENTICAL" if report["artifact_bytes_identical"] else "DIFFER"
        print(f"  artifact bytes ({', '.join(report['artifact_files'])}): {state}")
    if report.get("record_only_drift"):
        print(
            "  the PART reproduces byte-for-byte; only the RECORD of it drifts. "
            "AC-09 still fails as written, but the pipeline is deterministic."
        )
    if report.get("files_compared") is not None:
        print(f"  {report['files_compared']} files compared across {report['runs_compared']} runs")
    if report.get("advisory_only"):
        print(f"  ADVISORY ONLY: {len(report['excluded_paths'])} path(s) excluded")
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2))
        print(f"written to {args.out}")
    return 0 if report["verdict"] == "verified_correct" else 1


if __name__ == "__main__":
    raise SystemExit(main())
