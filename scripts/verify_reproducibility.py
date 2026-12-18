#!/usr/bin/env python
"""Prove or localize byte-level reproducibility for cold ``make_part.py`` runs.

Every invocation starts independent ``make_part.py`` processes in separate output
roots.  The command deliberately passes the full 2,700-second overall timeout to
each process. Failed generated-CAD runs are retained for localization but are
``not_attempted`` reproducibility evidence.

Examples:
    .venv/bin/python scripts/verify_reproducibility.py \
      "a 60 x 40 x 8 mm mounting plate with four corner holes"
    .venv/bin/python scripts/verify_reproducibility.py --runs 3 --out repro-proof \
      "a piston with an 86 mm bore and overall 86 x 86 x 70 mm"

The report retains raw stdout and stderr for every execution.  It compares raw
artifact bytes; it never strips STEP metadata or otherwise normalizes artifacts.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_TIMEOUT_SECONDS = 2_700
_ARTIFACT_NAMES = (
    "step",
    "canonical_stl",
    "executed_source",
    "construction_record",
)
_FAILURE_ATTEMPT = re.compile(r"^\s*attempt\s+(\d+)/(\d+)\s+failed\b", re.MULTILINE)
_FINAL_FAILURE = re.compile(r"^\s*FAILED after\s+(\d+)\s+attempts\s+\([^\n]*\):\n?(.*)\Z", re.DOTALL)
_SOURCE_WATCH_PATHS = (
    "make_part.py",
    "packages/agent-orchestrator/agent_orchestrator/generated_cad.py",
)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


_EMPTY_SHA256 = _sha256(b"")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_bytes(path: Path, content: bytes) -> None:
    path.write_bytes(content)


def _source_snapshot(repo_root: Path) -> dict[str, dict[str, Any]]:
    """Bind each execution to the CLI and generated-CAD implementation it used."""

    snapshot: dict[str, dict[str, Any]] = {}
    for relative_path in _SOURCE_WATCH_PATHS:
        path = repo_root / relative_path
        try:
            content = path.read_bytes()
            mtime_ns = path.stat().st_mtime_ns
        except OSError as exc:
            snapshot[relative_path] = {"status": "unreadable", "error": str(exc)}
        else:
            snapshot[relative_path] = {
                "status": "found" if content else "empty",
                "sha256": _sha256(content),
                "size_bytes": len(content),
                "mtime_ns": mtime_ns,
            }
    return snapshot


def _source_snapshot_complete(snapshot: dict[str, dict[str, Any]]) -> bool:
    return set(snapshot) == set(_SOURCE_WATCH_PATHS) and all(
        item.get("status") == "found"
        and item.get("sha256") != _EMPTY_SHA256
        and isinstance(item.get("size_bytes"), int)
        and item["size_bytes"] > 0
        for item in snapshot.values()
    )


def _select_single(paths: Iterable[Path], *, root: Path) -> dict[str, Any]:
    """Describe one selected artifact, or explicitly preserve missing ambiguity."""

    candidates = sorted({path.resolve() for path in paths if path.is_file()})
    if not candidates:
        return {"status": "missing"}
    try:
        serialized = [str(path.relative_to(root.resolve())) for path in candidates]
    except ValueError:
        return {"status": "outside_root"}
    if len(candidates) != 1:
        return {"status": "ambiguous", "candidates": serialized}
    path = candidates[0]
    try:
        content = path.read_bytes()
    except OSError as exc:
        return {"status": "unreadable", "path": serialized[0], "error": str(exc)}
    return {
        "status": "found" if content else "empty",
        "path": serialized[0],
        "sha256": _sha256(content),
        "size_bytes": len(content),
    }


def _find_artifacts(run_root: Path) -> dict[str, dict[str, Any]]:
    """Find the four output classes without guessing between multiple files."""

    # Successful make_part.py output uses script.py and construction_record.json.
    # Failed runs retain the executor worktree, where generated_part.py and
    # construction-record.json are the corresponding source and record paths.
    script_paths = list(run_root.rglob("script.py"))
    source_paths = script_paths or list(run_root.rglob("generated_part.py"))
    record_paths = list(run_root.rglob("construction_record.json"))
    if not record_paths:
        record_paths = list(run_root.rglob("construction-record.json"))
    return {
        "step": _select_single(run_root.rglob("*.step"), root=run_root),
        "canonical_stl": _select_single(run_root.rglob("*.stl"), root=run_root),
        "executed_source": _select_single(source_paths, root=run_root),
        "construction_record": _select_single(record_paths, root=run_root),
    }


def _failure_record(
    exit_code: int | None, stdout: bytes, stderr: bytes
) -> tuple[dict[str, Any], bytes]:
    """Extract the byte-exact diagnostic, while retaining the raw logs separately.

    ``make_part.py`` prints elapsed wall-clock durations in its progress headers.
    The final error body below is the failure diagnostic that is fed back into the
    next authoring attempt.  No bytes of that body are normalized or rewritten.
    """

    stdout_text = stdout.decode("utf-8", errors="surrogateescape")
    stderr_text = stderr.decode("utf-8", errors="surrogateescape")
    attempts = [int(match.group(1)) for match in _FAILURE_ATTEMPT.finditer(stdout_text)]
    final = _FINAL_FAILURE.match(stderr_text)
    final_attempts = int(final.group(1)) if final else None
    final_message = final.group(2).encode("utf-8", errors="surrogateescape") if final else b""
    diagnostic_status = "parsed" if final_message else "empty" if final else "unparsed"
    return (
        {
            "exit_code": exit_code,
            "failed_attempt_numbers": attempts,
            "final_failed_after_attempts": final_attempts,
            "final_message_sha256": _sha256(final_message),
            "final_message_size_bytes": len(final_message),
            "final_message_parsed": final is not None,
            "final_message_status": diagnostic_status,
            "final_message_path": "failure_diagnostic.raw",
        },
        final_message,
    )


def _load_selected_artifact(run_root: Path, item: dict[str, Any]) -> bytes | None:
    if item.get("status") != "found":
        return None
    path = run_root / str(item["path"])
    try:
        return path.read_bytes()
    except OSError:
        return None


def _first_difference(left: bytes, right: bytes, *, text_hint: bool) -> dict[str, Any] | None:
    """Return the first raw-byte divergence, with a text line when applicable."""

    shared = min(len(left), len(right))
    index = next((i for i in range(shared) if left[i] != right[i]), shared)
    if index == len(left) == len(right):
        return None
    evidence: dict[str, Any] = {
        "byte_offset": index,
        "left_byte": None if index == len(left) else f"0x{left[index]:02x}",
        "right_byte": None if index == len(right) else f"0x{right[index]:02x}",
        "left_context_hex": left[max(0, index - 16) : index + 16].hex(),
        "right_context_hex": right[max(0, index - 16) : index + 16].hex(),
    }
    if text_hint:
        evidence["line"] = left[:index].count(b"\n") + 1
        evidence["column"] = index - left.rfind(b"\n", 0, index)
    return evidence


def _comparison(
    name: str,
    left: bytes | None,
    right: bytes | None,
    *,
    left_state: str = "found",
    right_state: str = "found",
    text_hint: bool = False,
    require_nonempty: bool = False,
) -> dict[str, Any]:
    """Compare bytes without treating matching absence as matching evidence."""

    result: dict[str, Any] = {
        "artifact": name,
        "left_status": left_state,
        "right_status": right_state,
    }
    if left_state != "found" or right_state != "found":
        result["identical"] = False
        result["difference"] = {
            "kind": "evidence unavailable",
            "left_status": left_state,
            "right_status": right_state,
        }
        return result
    if left is None or right is None:
        result["identical"] = False
        result["difference"] = {"kind": "artifact became unreadable during comparison"}
        return result
    result["left_sha256"] = _sha256(left)
    result["right_sha256"] = _sha256(right)
    result["left_size_bytes"] = len(left)
    result["right_size_bytes"] = len(right)
    if require_nonempty and (not left or not right):
        result["identical"] = False
        result["difference"] = {
            "kind": "empty content is not evidence",
            "left_empty": not left,
            "right_empty": not right,
        }
        return result
    result["identical"] = left == right
    if not result["identical"]:
        result["difference"] = _first_difference(left, right, text_hint=text_hint)
    return result


def _run_reproducibility_status(run: dict[str, Any]) -> tuple[str, list[str]]:
    """Reject runs that did not produce complete, non-empty artifact evidence."""

    reasons: list[str] = []
    if run.get("exit_code") != 0:
        reasons.append(f"exit_code={run.get('exit_code')!r}")
    artifacts = run.get("artifacts")
    if not isinstance(artifacts, dict):
        reasons.append("artifacts record is missing")
    else:
        for name in _ARTIFACT_NAMES:
            item = artifacts.get(name)
            if not isinstance(item, dict):
                reasons.append(f"{name}: metadata missing")
                continue
            status = item.get("status")
            if status != "found":
                reasons.append(f"{name}: status={status!r}")
                continue
            size_bytes = item.get("size_bytes")
            digest = item.get("sha256")
            if not isinstance(size_bytes, int) or size_bytes <= 0:
                reasons.append(f"{name}: artifact is empty or has invalid size")
            if digest == _EMPTY_SHA256:
                reasons.append(f"{name}: digest is SHA-256 of empty input")
            elif not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                reasons.append(f"{name}: digest is missing or malformed")
    return ("not_attempted", reasons) if reasons else ("eligible", [])


def _failure_diagnostic_state(run: dict[str, Any]) -> str:
    failure = run.get("failure")
    if not isinstance(failure, dict) or not failure.get("final_message_parsed"):
        return "unparsed"
    if (
        failure.get("final_message_status") != "parsed"
        or failure.get("final_message_size_bytes") == 0
        or failure.get("final_message_sha256") == _EMPTY_SHA256
    ):
        return "empty"
    return "found"


def _run_one(
    *,
    number: int,
    brief: str,
    repo_root: Path,
    output_root: Path,
    python: str,
    timeout: float,
    no_vision: bool,
) -> dict[str, Any]:
    run_root = output_root / f"run-{number:03d}"
    run_root.mkdir(parents=True, exist_ok=False)
    command = [
        python,
        str(repo_root / "make_part.py"),
        "--timeout",
        str(timeout),
        "--out",
        str(run_root),
    ]
    if no_vision:
        command.append("--no-vision")
    command.append(brief)
    source_before = _source_snapshot(repo_root)
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=repo_root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        exit_code: int | None = completed.returncode
        stdout = completed.stdout
        stderr = completed.stderr
        launcher_error = None
    except OSError as exc:
        exit_code = None
        stdout = b""
        stderr = f"verify_reproducibility could not start make_part.py: {type(exc).__name__}: {exc}\n".encode()
        launcher_error = f"{type(exc).__name__}: {exc}"
    _write_bytes(run_root / "stdout.raw", stdout)
    _write_bytes(run_root / "stderr.raw", stderr)
    failure, failure_message = _failure_record(exit_code, stdout, stderr)
    _write_bytes(run_root / "failure_diagnostic.raw", failure_message)
    artifacts = _find_artifacts(run_root)
    source_after = _source_snapshot(repo_root)
    run = {
        "number": number,
        "output_dir": str(run_root),
        "command": command,
        "exit_code": exit_code,
        "duration_seconds": time.monotonic() - started,
        "launcher_error": launcher_error,
        "source_before": source_before,
        "source_after": source_after,
        "source_changed_during_run": source_before != source_after,
        "raw_output": {
            "stdout_path": "stdout.raw",
            "stdout_sha256": _sha256(stdout),
            "stdout_size_bytes": len(stdout),
            "stderr_path": "stderr.raw",
            "stderr_sha256": _sha256(stderr),
            "stderr_size_bytes": len(stderr),
        },
        "failure": failure,
        "artifacts": artifacts,
    }
    status, reasons = _run_reproducibility_status(run)
    run["reproducibility_status"] = status
    run["reproducibility_status_reasons"] = reasons
    return run


def _compare_runs(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    left_root = Path(left["output_dir"])
    right_root = Path(right["output_dir"])
    artifact_comparisons: list[dict[str, Any]] = []
    for name in _ARTIFACT_NAMES:
        left_item = left["artifacts"][name]
        right_item = right["artifacts"][name]
        left_content = _load_selected_artifact(left_root, left_item)
        right_content = _load_selected_artifact(right_root, right_item)
        comparison = _comparison(
            name,
            left_content,
            right_content,
            left_state=str(left_item["status"]),
            right_state=str(right_item["status"]),
            text_hint=name in {"step", "executed_source", "construction_record"},
            require_nonempty=True,
        )
        for side, item, content in (
            ("left", left_item, left_content),
            ("right", right_item, right_content),
        ):
            metadata_matches = (
                content is not None
                and item.get("sha256") == _sha256(content)
                and item.get("size_bytes") == len(content)
            )
            comparison[f"{side}_metadata_matches_file"] = metadata_matches
            if item.get("status") == "found" and not metadata_matches:
                comparison["identical"] = False
                comparison["difference"] = {
                    "kind": "artifact metadata does not match retained file",
                    "side": side,
                }
        artifact_comparisons.append(comparison)

    def failure_outcome(run: dict[str, Any]) -> bytes:
        failure = run["failure"]
        outcome = {
            "exit_code": failure["exit_code"],
            "failed_attempt_numbers": failure["failed_attempt_numbers"],
            "final_failed_after_attempts": failure["final_failed_after_attempts"],
            "final_message_parsed": failure["final_message_parsed"],
        }
        return json.dumps(outcome, sort_keys=True, separators=(",", ":")).encode()

    failure_outcome_comparison = _comparison(
        "failure_outcome",
        failure_outcome(left),
        failure_outcome(right),
        text_hint=True,
    )
    failure_comparison = _comparison(
        "failure_diagnostic",
        (left_root / str(left["failure"]["final_message_path"])).read_bytes(),
        (right_root / str(right["failure"]["final_message_path"])).read_bytes(),
        left_state=_failure_diagnostic_state(left),
        right_state=_failure_diagnostic_state(right),
        text_hint=True,
        require_nonempty=True,
    )
    raw_log_comparisons = [
        _comparison(
            "stdout.raw",
            (left_root / "stdout.raw").read_bytes(),
            (right_root / "stdout.raw").read_bytes(),
            text_hint=True,
        ),
        _comparison(
            "stderr.raw",
            (left_root / "stderr.raw").read_bytes(),
            (right_root / "stderr.raw").read_bytes(),
            text_hint=True,
        ),
    ]
    # Raw logs and parsed failure diagnostics are retained as localization evidence.
    # They cannot turn an unsuccessful or artifact-free execution into a successful
    # reproducibility attempt.
    left_status, left_reasons = _run_reproducibility_status(left)
    right_status, right_reasons = _run_reproducibility_status(right)
    artifact_evidence_complete = all(
        item["left_status"] == "found"
        and item["right_status"] == "found"
        and item.get("left_metadata_matches_file") is True
        and item.get("right_metadata_matches_file") is True
        and item.get("left_size_bytes", 0) > 0
        and item.get("right_size_bytes", 0) > 0
        and item.get("left_sha256") != _EMPTY_SHA256
        and item.get("right_sha256") != _EMPTY_SHA256
        for item in artifact_comparisons
    )
    if (
        left_status == "not_attempted"
        or right_status == "not_attempted"
        or not artifact_evidence_complete
    ):
        status = "not_attempted"
    elif all(item["identical"] for item in artifact_comparisons):
        status = "verified_correct"
    else:
        status = "verified_wrong"
    return {
        "left_run": left["number"],
        "right_run": right["number"],
        "left_run_status": left_status,
        "right_run_status": right_status,
        "left_run_status_reasons": left_reasons,
        "right_run_status_reasons": right_reasons,
        "artifacts": artifact_comparisons,
        "failure_outcome": failure_outcome_comparison,
        "failure_diagnostic": failure_comparison,
        "raw_logs": raw_log_comparisons,
        "status": status,
        "byte_identical": status == "verified_correct",
    }


def _print_pair(pair: dict[str, Any]) -> None:
    print(f"\nPair: run-{pair['left_run']:03d} vs run-{pair['right_run']:03d}")
    print(f"  status: {pair['status']}")
    for item in [
        *pair["artifacts"],
        pair["failure_outcome"],
        pair["failure_diagnostic"],
    ]:
        label = "IDENTICAL" if item["identical"] else "DIFFERENT"
        print(f"  {item['artifact']}: {label}")
        if not item["identical"]:
            print("    " + json.dumps(item.get("difference", {}), sort_keys=True))
    for item in pair["raw_logs"]:
        label = "identical" if item["identical"] else "different"
        print(f"  raw evidence {item['artifact']}: {label}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief", help="the exact brief to replay in each cold process")
    parser.add_argument("--runs", type=int, default=3, help="cold runs to compare (default: 3)")
    parser.add_argument(
        "--out",
        type=Path,
        help="new root directory for retained run evidence (default: reproducibility-UTC timestamp)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=_TIMEOUT_SECONDS,
        help="whole-run make_part.py timeout in seconds (default: 2700)",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Python executable used for each independent make_part.py process",
    )
    parser.add_argument(
        "--no-vision",
        action="store_true",
        help="pass --no-vision through to make_part.py",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.runs < 2:
        raise SystemExit("--runs must be at least 2 to compare cold executions")
    if args.timeout <= 0:
        raise SystemExit("--timeout must be greater than zero")
    repo_root = Path(__file__).resolve().parent.parent
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output_root = (args.out or (Path.cwd() / f"reproducibility-{stamp}")).expanduser().resolve()
    if output_root.exists():
        raise SystemExit(f"refusing to overwrite existing evidence directory: {output_root}")
    output_root.mkdir(parents=True)

    print(
        f"Running {args.runs} cold make_part.py executions with --timeout {args.timeout:g}s."
    )
    print(f"Evidence root: {output_root}")
    runs = [
        _run_one(
            number=number,
            brief=args.brief,
            repo_root=repo_root,
            output_root=output_root,
            python=args.python,
            timeout=args.timeout,
            no_vision=args.no_vision,
        )
        for number in range(1, args.runs + 1)
    ]
    pairs = [_compare_runs(left, right) for left, right in itertools.combinations(runs, 2)]
    for pair in pairs:
        _print_pair(pair)

    source_changed_during_run = any(run["source_changed_during_run"] for run in runs)
    source_before_values = [run["source_before"] for run in runs]
    source_stable_across_runs = (
        not source_changed_during_run
        and all(_source_snapshot_complete(run["source_before"]) for run in runs)
        and all(_source_snapshot_complete(run["source_after"]) for run in runs)
        and all(snapshot == source_before_values[0] for snapshot in source_before_values[1:])
    )
    if any(run["reproducibility_status"] == "not_attempted" for run in runs):
        verdict = "not_attempted"
    elif not source_stable_across_runs:
        verdict = "not_attempted"
    elif all(pair["status"] == "verified_correct" for pair in pairs):
        verdict = "verified_correct"
    else:
        verdict = "verified_wrong"
    report = {
        "schema_version": 2,
        "started_and_completed_in_this_invocation": True,
        "brief": args.brief,
        "runs_requested": args.runs,
        "make_part_timeout_seconds": args.timeout,
        "python": args.python,
        "make_part_path": str(repo_root / "make_part.py"),
        "vision": not args.no_vision,
        "source_watch_paths": list(_SOURCE_WATCH_PATHS),
        "source_stable_across_runs": source_stable_across_runs,
        "completed_at": _utc_now(),
        "runs": runs,
        "pairwise_comparisons": pairs,
        "verdict": verdict,
        "verdict_basis": (
            "verified_correct requires exit code 0, non-empty STEP, canonical STL, "
            "executed source, and construction record artifacts in every run, matching "
            "raw artifact bytes in every pair, and stable readable verifier source. "
            "Missing, ambiguous, unreadable, or empty artifacts (including the SHA-256 "
            "of empty input) and non-zero exits can never establish identity. Failure "
            "diagnostics are comparable only when parsed and non-empty; diagnostics and "
            "raw logs are retained only for localization."
        ),
    }
    report_path = output_root / "report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"\nVERDICT: {report['verdict']}")
    print(f"Raw evidence report: {report_path}")
    return 0 if verdict == "verified_correct" else 1


if __name__ == "__main__":
    raise SystemExit(main())
