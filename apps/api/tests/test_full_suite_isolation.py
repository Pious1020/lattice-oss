"""Regression coverage for repository-wide API test isolation."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import pytest

from api import main
from api.jobs import JobStore, example_execution_contract_digest


REPO_ROOT = Path(__file__).resolve().parents[3]


def test_api_runtime_is_process_owned_and_outside_repository() -> None:
    runtime_root = Path(os.environ["LATTICE_TEST_RUNTIME_ROOT"]).resolve()
    runs_dir = Path(os.environ["LATTICE_RUNS_DIR"]).resolve()
    runs_index = Path(os.environ["LATTICE_RUNS_INDEX"]).resolve()

    assert main.STORE.path.resolve() == runs_index
    assert runs_index.parent == runs_dir
    assert runs_index.is_relative_to(runtime_root)
    assert main.EXAMPLES_DIR.resolve().is_relative_to(runtime_root)
    assert not runs_index.is_relative_to(REPO_ROOT)
    assert not main.EXAMPLES_DIR.resolve().is_relative_to(REPO_ROOT)
    assert (main.EXAMPLES_DIR / "camera_mount" / "state_builder.py").is_file()


def test_fresh_test_bootstraps_do_not_share_fixed_api_ids() -> None:
    script = """
import json
from api import main

run_id = "fakerunning01"
main.STORE.put(
    run_id,
    {"id": run_id, "example": "camera_mount", "status": "running"},
)
print(json.dumps({
    "index": str(main.STORE.path.resolve()),
    "examples": str(main.EXAMPLES_DIR.resolve()),
    "record": main.STORE.get(run_id),
}, sort_keys=True))
"""
    outputs: list[dict[str, object]] = []
    for _ in range(2):
        env = os.environ.copy()
        env.pop("LATTICE_TEST_RUNTIME_ROOT", None)
        env.pop("LATTICE_RUNS_DIR", None)
        env.pop("LATTICE_RUNS_INDEX", None)
        result = subprocess.run(
            [sys.executable, "-c", f"import conftest\n{script}"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        payloads = [
            json.loads(line)
            for line in result.stdout.splitlines()
            if line.startswith('{"examples":')
        ]
        assert len(payloads) == 1, result.stdout + result.stderr
        outputs.append(payloads[0])

    assert outputs[0]["record"] == outputs[1]["record"]
    assert outputs[0]["index"] != outputs[1]["index"]
    assert outputs[0]["examples"] != outputs[1]["examples"]


def _repository_output_snapshot() -> tuple[str, int, str | None, int | None]:
    """Fingerprint run-root entries and the owner index without reading CAD."""

    digest = hashlib.sha256()
    count = 0
    examples_root = REPO_ROOT / "examples"
    for runs_root in sorted(examples_root.glob("*/runs")):
        # Every example execution creates exactly one direct ``api-<run_id>``
        # child.  Direct-entry identity is therefore enough to catch a child
        # falling back into the repository without traversing old CAD output.
        for path in sorted(runs_root.iterdir()):
            info = path.lstat()
            relative = path.relative_to(examples_root).as_posix()
            kind = "link" if path.is_symlink() else ("dir" if path.is_dir() else "file")
            digest.update(
                "\0".join(
                    (
                        relative,
                        kind,
                        str(info.st_size),
                        str(info.st_mtime_ns),
                    )
                ).encode("utf-8")
            )
            count += 1

    owner_index = REPO_ROOT / "runs" / "index.json"
    if not owner_index.is_file():
        return digest.hexdigest(), count, None, None
    owner_bytes = owner_index.read_bytes()
    decoded = json.loads(owner_bytes)
    return (
        digest.hexdigest(),
        count,
        hashlib.sha256(owner_bytes).hexdigest(),
        len(decoded),
    )


def test_spawned_example_worker_uses_admitted_paths_not_child_globals(
    monkeypatch,
) -> None:
    """A real spawned worker must remain inside the process-owned pytest tree."""

    before = _repository_output_snapshot()
    runtime_root = Path(os.environ["LATTICE_TEST_RUNTIME_ROOT"]).resolve()
    monkeypatch.setattr(main, "_ALLOW_SYNCHRONOUS_TEST_EXECUTION", False)
    monkeypatch.delenv("LATTICE_API_SYNC", raising=False)
    assert main._synchronous_test_execution_enabled() is False

    with TestClient(main.app) as client:
        response = client.post("/runs", json={"example": "adapter_plate"})
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        deadline = time.monotonic() + 180
        status: dict[str, object] = {}
        while time.monotonic() < deadline:
            status = client.get(f"/runs/{run_id}/status").json()
            if status.get("status") in {"finished", "error", "canceled"}:
                break
            time.sleep(0.05)
        assert status.get("status") == "finished", status

        record = main.STORE.get(run_id)
        assert record is not None
        run_root = Path(record["run_dir"]).resolve()
        source_dir = Path(record["example_source_dir"]).resolve()
        assert record["worker_epoch"] >= 1
        assert record["example_contract_required"] is True
        assert record["example_run_root"] == record["run_dir"]
        assert run_root.is_relative_to(runtime_root)
        assert source_dir.is_relative_to(runtime_root)
        assert run_root == Path(os.environ["LATTICE_RUNS_DIR"]) / f"api-{run_id}"
        assert (run_root / "state").is_dir()
        assert any(run_root.rglob("package.zip"))
        for output in run_root.rglob("*"):
            assert output.resolve().is_relative_to(runtime_root)

    assert _repository_output_snapshot() == before


def test_example_execution_contract_rejects_symlink_and_escape_paths(
    tmp_path,
    monkeypatch,
) -> None:
    source_root = (tmp_path / "sources").resolve()
    source_dir = source_root / "fixture"
    source_dir.mkdir(parents=True)
    state_builder = source_dir / "state_builder.py"
    state_builder.write_text("def build_state(): return [], []\n")
    monkeypatch.setattr(main, "EXAMPLES_DIR", source_root)
    monkeypatch.setattr(main, "STORE", JobStore(tmp_path / "store" / "index.json"))
    run_id = "contract-test"
    contract = main._resolve_example_execution_contract(run_id, "fixture", False)

    validated_builder, validated_run_root = (
        main._validate_example_execution_contract(
            run_id=run_id,
            example="fixture",
            inject_break=False,
            contract=contract,
            require_source=True,
        )
    )
    assert validated_builder == state_builder
    assert validated_run_root == Path(contract["example_run_root"])

    escaped = {
        **contract,
        "example_run_root": str(tmp_path / "outside" / f"api-{run_id}"),
        "run_dir": str(tmp_path / "outside" / f"api-{run_id}"),
    }
    escaped["example_contract_digest"] = example_execution_contract_digest(
        {
            "id": run_id,
            "example": "fixture",
            "inject_break": False,
            "intake_kind": "example",
            **escaped,
        }
    )
    with pytest.raises(ValueError, match="escaped"):
        main._validate_example_execution_contract(
            run_id=run_id,
            example="fixture",
            inject_break=False,
            contract=escaped,
            require_source=True,
        )

    outside_runs = tmp_path / "outside-runs"
    outside_runs.mkdir()
    (source_dir / "runs").symlink_to(outside_runs, target_is_directory=True)
    _, after_swap = main._validate_example_execution_contract(
        run_id=run_id,
        example="fixture",
        inject_break=False,
        contract=contract,
        require_source=True,
    )
    assert after_swap.parent == main.STORE.path.parent.resolve()
    assert not after_swap.is_relative_to(outside_runs)

    tampered = {**contract, "example_source_sha256": "0" * 64}
    with pytest.raises(ValueError, match="digest"):
        main._validate_example_execution_contract(
            run_id=run_id,
            example="fixture",
            inject_break=False,
            contract=tampered,
            require_source=True,
        )


def test_example_admission_rejects_oversized_source_before_submission(
    tmp_path,
    monkeypatch,
) -> None:
    source_root = (tmp_path / "examples").resolve()
    source_dir = source_root / "oversized"
    source_dir.mkdir(parents=True)
    (source_dir / "state_builder.py").write_bytes(
        b"x" * (main._MAX_EXAMPLE_STATE_BUILDER_BYTES + 1)
    )
    monkeypatch.setattr(main, "EXAMPLES_DIR", source_root)

    with pytest.raises(ValueError, match="bounded source size"):
        main._resolve_example_execution_contract(
            "oversized-source",
            "oversized",
            False,
        )
