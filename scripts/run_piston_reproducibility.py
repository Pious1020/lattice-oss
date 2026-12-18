#!/usr/bin/env python
"""Run the fixed reproducibility verifier on three cold piston builds."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import itertools
import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, TextIO

BRIEF = (
    "a piston for an internal combustion engine: 86 mm bore, 3 ring grooves, "
    "a 22 mm wrist pin bore through the skirt, domed crown, machined from forged "
    "aluminium, overall 86 x 86 x 70 mm"
)
RUNS = 3
TIMEOUT_SECONDS = 2_700.0
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class _Tee:
    def __init__(self, primary: TextIO, retained: list[str]) -> None:
        self._primary = primary
        self._retained = retained

    def write(self, text: str) -> int:
        self._retained.append(text)
        return self._primary.write(text)

    def flush(self) -> None:
        self._primary.flush()


RunOne = Callable[..., dict[str, Any]]


def _load_verifier(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location("lattice_fixed_reproducibility_verifier", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"could not load verifier: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _audit_scoped_run_one(original: RunOne) -> RunOne:
    def run_one(**kwargs: Any) -> dict[str, Any]:
        number = int(kwargs["number"])
        output_root = Path(kwargs["output_root"])
        audit_path = output_root / f"run-{number:03d}" / "model-calls-v1.jsonl"
        prior = os.environ.get("LATTICE_MODEL_AUDIT_PATH")
        os.environ["LATTICE_MODEL_AUDIT_PATH"] = str(audit_path)
        try:
            return original(**kwargs)
        finally:
            if prior is None:
                os.environ.pop("LATTICE_MODEL_AUDIT_PATH", None)
            else:
                os.environ["LATTICE_MODEL_AUDIT_PATH"] = prior

    return run_one


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"non-object audit entry in {path}")
        entries.append(value)
    return entries


def _single_part_manifest(run_root: Path) -> tuple[Path | None, dict[str, Any] | None]:
    paths = sorted(path for path in run_root.rglob("part_ir.json") if path.is_file())
    if len(paths) != 1:
        return None, None
    value = json.loads(paths[0].read_text(encoding="utf-8"))
    return (paths[0], value) if isinstance(value, dict) else (paths[0], None)


def _raw_step_digest(manifest: dict[str, Any] | None) -> str | None:
    if manifest is None:
        return None
    measured = manifest.get("measured_facts")
    if not isinstance(measured, dict):
        return None
    reproducibility = measured.get("reproducibility")
    if not isinstance(reproducibility, dict):
        return None
    digest = reproducibility.get("step_raw_export_integrity_sha256")
    return digest if isinstance(digest, str) and _SHA256.fullmatch(digest) else None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _raw_step_exports(
    run_root: Path,
    output_root: Path,
    manifest: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    manifest_digest = _raw_step_digest(manifest)
    if manifest_digest is not None:
        return [
            {
                "path": None,
                "sha256": manifest_digest,
                "source": "published part manifest raw-export binding",
            }
        ]
    paths = sorted(
        path
        for path in run_root.glob(
            ".work-*/gen/runs/generated-*/*/artifacts/part.step"
        )
        if path.is_file()
    )
    return [
        {
            "path": str(path.relative_to(output_root)),
            "sha256": _sha256_file(path),
            "size_bytes": path.stat().st_size,
            "source": "retained failed-candidate raw STEP",
        }
        for path in paths
    ]


def _freshness_report(output_root: Path, report: dict[str, Any]) -> dict[str, Any]:
    runs: list[dict[str, Any]] = []
    call_id_sets: list[set[str]] = []
    raw_step_digest_sets: list[set[str]] = []
    for run in report.get("runs", []):
        number = int(run["number"])
        run_root = output_root / f"run-{number:03d}"
        audit_path = run_root / "model-calls-v1.jsonl"
        audit = _read_jsonl(audit_path)
        call_ids = [
            entry["call_id"]
            for entry in audit
            if entry.get("event") == "succeeded"
            and entry.get("task") == "cad_authoring"
            and isinstance(entry.get("call_id"), str)
        ]
        cache_hits = [entry for entry in audit if entry.get("event") == "cache_hit"]
        manifest_path, manifest = _single_part_manifest(run_root)
        raw_step_exports = _raw_step_exports(run_root, output_root, manifest)
        raw_step_sha256s = [item["sha256"] for item in raw_step_exports]
        artifacts = run.get("artifacts") if isinstance(run.get("artifacts"), dict) else {}
        published_step = artifacts.get("step") if isinstance(artifacts, dict) else None
        call_id_sets.append(set(call_ids))
        raw_step_digest_sets.append(set(raw_step_sha256s))
        runs.append(
            {
                "number": number,
                "audit_path": str(audit_path.relative_to(output_root)),
                "cad_authoring_call_ids": call_ids,
                "cad_authoring_call_count": len(call_ids),
                "cache_hit_event_count": len(cache_hits),
                "part_manifest_path": (
                    str(manifest_path.relative_to(output_root))
                    if manifest_path is not None
                    else None
                ),
                "raw_step_exports": raw_step_exports,
                "raw_step_export_count": len(raw_step_exports),
                "authoring_call_to_raw_step": (
                    [
                        {"call_id": call_id, "raw_step_sha256": digest}
                        for call_id, digest in zip(
                            call_ids, raw_step_sha256s, strict=True
                        )
                    ]
                    if len(call_ids) == len(raw_step_sha256s)
                    else None
                ),
                "published_step_sha256": (
                    published_step.get("sha256")
                    if isinstance(published_step, dict)
                    else None
                ),
            }
        )

    call_ids_disjoint = all(
        left.isdisjoint(right)
        for left, right in itertools.combinations(call_id_sets, 2)
    )
    raw_steps_disjoint = all(
        left.isdisjoint(right)
        for left, right in itertools.combinations(raw_step_digest_sets, 2)
    )
    complete_call_ids = len(call_id_sets) == RUNS and all(call_id_sets)
    complete_raw_steps = len(raw_step_digest_sets) == RUNS and all(raw_step_digest_sets)
    raw_steps_unique_within_runs = complete_raw_steps and all(
        len(run["raw_step_exports"]) == len(digests)
        for run, digests in zip(runs, raw_step_digest_sets, strict=True)
    )
    no_cache_hits = len(runs) == RUNS and all(
        item["cache_hit_event_count"] == 0 for item in runs
    )
    return {
        "schema_version": 1,
        "brief": report.get("brief"),
        "runs_requested": report.get("runs_requested"),
        "verifier_verdict": report.get("verdict"),
        "runs": runs,
        "freshness": {
            "all_runs_have_cad_authoring_call_ids": complete_call_ids,
            "cad_authoring_call_ids_disjoint_across_runs": complete_call_ids
            and call_ids_disjoint,
            "all_runs_have_raw_step_export_sha256": bool(complete_raw_steps),
            "raw_step_export_sha256_unique_within_runs": bool(
                raw_steps_unique_within_runs
            ),
            "raw_step_export_sha256_disjoint_across_runs": bool(
                complete_raw_steps and raw_steps_disjoint
            ),
            "no_replay_cache_hit_events": no_cache_hits,
            "proved": bool(
                complete_call_ids
                and call_ids_disjoint
                and complete_raw_steps
                and raw_steps_unique_within_runs
                and raw_steps_disjoint
                and no_cache_hits
            ),
        },
    }


def _write_freshness(output_root: Path) -> dict[str, Any] | None:
    report_path = output_root / "report.json"
    if not report_path.is_file():
        return None
    report = json.loads(report_path.read_text(encoding="utf-8"))
    freshness = _freshness_report(output_root, report)
    freshness_path = output_root / "freshness.json"
    freshness_path.write_text(
        json.dumps(freshness, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Freshness proof: {freshness_path}")
    print(f"FRESHNESS_PROVED: {freshness['freshness']['proved']}")
    return freshness


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        help="new retained evidence root (default: piston-reproducibility-UTC timestamp)",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="regenerate freshness.json for an existing --out verifier report",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    repo_root = Path(__file__).resolve().parent.parent
    python = repo_root / ".venv" / "bin" / "python"
    verifier_path = repo_root / "scripts" / "verify_reproducibility.py"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_root = (args.out or Path.cwd() / f"piston-reproducibility-{stamp}").resolve()
    if args.report_only:
        if args.out is None:
            raise SystemExit("--report-only requires --out")
        freshness = _write_freshness(output_root)
        if freshness is None:
            raise SystemExit(f"verifier report does not exist: {output_root / 'report.json'}")
        return 0

    verifier = _load_verifier(verifier_path)
    original_run_one = verifier._run_one
    verifier._run_one = _audit_scoped_run_one(original_run_one)
    verifier_args = [
        "--runs",
        str(RUNS),
        "--out",
        str(output_root),
        "--timeout",
        str(TIMEOUT_SECONDS),
        "--python",
        str(python),
        BRIEF,
    ]
    retained_stdout: list[str] = []
    retained_stderr: list[str] = []
    with redirect_stdout(_Tee(sys.stdout, retained_stdout)), redirect_stderr(
        _Tee(sys.stderr, retained_stderr)
    ):
        verifier_exit = int(verifier.main(verifier_args))

    if output_root.is_dir():
        (output_root / "verifier-console.stdout").write_text(
            "".join(retained_stdout), encoding="utf-8"
        )
        (output_root / "verifier-console.stderr").write_text(
            "".join(retained_stderr), encoding="utf-8"
        )
        _write_freshness(output_root)
    return verifier_exit


if __name__ == "__main__":
    raise SystemExit(main())
