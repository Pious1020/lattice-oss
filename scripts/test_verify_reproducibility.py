from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


_SPEC = importlib.util.spec_from_file_location(
    "verify_reproducibility", Path(__file__).with_name("verify_reproducibility.py")
)
assert _SPEC is not None and _SPEC.loader is not None
verify_reproducibility = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify_reproducibility)


def _run_record(
    root: Path,
    number: int,
    *,
    exit_code: int = 0,
    artifact_content: bytes | None = b"artifact",
    force_found_empty: bool = False,
) -> dict[str, Any]:
    run_root = root / f"run-{number:03d}"
    run_root.mkdir()
    (run_root / "stdout.raw").write_bytes(b"")
    (run_root / "stderr.raw").write_bytes(b"")
    (run_root / "failure_diagnostic.raw").write_bytes(b"")

    artifacts: dict[str, dict[str, Any]] = {}
    for name in verify_reproducibility._ARTIFACT_NAMES:
        path = run_root / f"{name}.raw"
        if artifact_content is None:
            artifacts[name] = {"status": "missing"}
            continue
        path.write_bytes(artifact_content)
        artifacts[name] = {
            "status": "found" if artifact_content or force_found_empty else "empty",
            "path": path.name,
            "sha256": verify_reproducibility._sha256(artifact_content),
            "size_bytes": len(artifact_content),
        }

    return {
        "number": number,
        "output_dir": str(run_root),
        "exit_code": exit_code,
        "failure": {
            "exit_code": exit_code,
            "failed_attempt_numbers": [],
            "final_failed_after_attempts": None,
            "final_message_parsed": False,
            "final_message_status": "unparsed",
            "final_message_sha256": verify_reproducibility._EMPTY_SHA256,
            "final_message_size_bytes": 0,
            "final_message_path": "failure_diagnostic.raw",
        },
        "artifacts": artifacts,
    }


def test_matching_missing_artifacts_are_not_identical(tmp_path: Path) -> None:
    left = _run_record(tmp_path, 1, exit_code=1, artifact_content=None)
    right = _run_record(tmp_path, 2, exit_code=1, artifact_content=None)

    comparison = verify_reproducibility._compare_runs(left, right)

    assert comparison["status"] == "not_attempted"
    assert comparison["byte_identical"] is False
    assert all(item["identical"] is False for item in comparison["artifacts"])
    assert comparison["failure_diagnostic"]["identical"] is False
    assert comparison["failure_diagnostic"]["left_status"] == "unparsed"


def test_nonzero_exit_cannot_pass_with_matching_real_artifacts(tmp_path: Path) -> None:
    left = _run_record(tmp_path, 1, exit_code=1)
    right = _run_record(tmp_path, 2, exit_code=1)

    comparison = verify_reproducibility._compare_runs(left, right)

    assert all(item["identical"] is True for item in comparison["artifacts"])
    assert comparison["status"] == "not_attempted"
    assert comparison["left_run_status_reasons"] == ["exit_code=1"]


def test_empty_input_digest_is_not_artifact_evidence(tmp_path: Path) -> None:
    run = _run_record(tmp_path, 1, artifact_content=b"", force_found_empty=True)

    status, reasons = verify_reproducibility._run_reproducibility_status(run)

    assert status == "not_attempted"
    assert len(reasons) == len(verify_reproducibility._ARTIFACT_NAMES) * 2
    assert all(
        any(reason == f"{name}: digest is SHA-256 of empty input" for reason in reasons)
        for name in verify_reproducibility._ARTIFACT_NAMES
    )


def test_successful_matching_nonempty_artifacts_are_verified(tmp_path: Path) -> None:
    left = _run_record(tmp_path, 1)
    right = _run_record(tmp_path, 2)

    comparison = verify_reproducibility._compare_runs(left, right)

    assert comparison["status"] == "verified_correct"
    assert comparison["byte_identical"] is True


def test_successful_artifact_difference_is_verified_wrong(tmp_path: Path) -> None:
    left = _run_record(tmp_path, 1, artifact_content=b"left")
    right = _run_record(tmp_path, 2, artifact_content=b"right")

    comparison = verify_reproducibility._compare_runs(left, right)

    assert comparison["status"] == "verified_wrong"
    assert comparison["byte_identical"] is False


def test_retained_artifact_must_match_its_recorded_digest(tmp_path: Path) -> None:
    left = _run_record(tmp_path, 1)
    right = _run_record(tmp_path, 2)
    left_step = Path(left["output_dir"]) / left["artifacts"]["step"]["path"]
    left_step.write_bytes(b"mutated after capture")

    comparison = verify_reproducibility._compare_runs(left, right)

    assert comparison["status"] == "not_attempted"
    assert comparison["artifacts"][0]["left_metadata_matches_file"] is False


def test_empty_source_snapshot_is_not_vacuously_complete() -> None:
    assert verify_reproducibility._source_snapshot_complete({}) is False


def test_parsed_but_empty_failure_diagnostic_is_not_valid_evidence() -> None:
    failure, message = verify_reproducibility._failure_record(
        1,
        b"",
        b"FAILED after 3 attempts (0.1s):\n",
    )

    assert message == b""
    assert failure["final_message_parsed"] is True
    assert failure["final_message_status"] == "empty"
    assert failure["final_message_sha256"] == verify_reproducibility._EMPTY_SHA256
