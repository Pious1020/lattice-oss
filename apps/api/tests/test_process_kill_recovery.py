"""Process-loss proof for fenced, checkpoint-exact API recovery."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from api.jobs import JobStore
from design_state import Artifact, Attempt, DesignRun, StateStore


_CHILD_PROGRAM = r"""
import json
import os
import sys
from pathlib import Path

import pytest

from agent_orchestrator import DesignRunController
from api import main
from api.jobs import JobStore
from api.workers import WorkerRuntime
from design_state import DesignRun, StateStore

from apps.api.tests.test_checkpoint_recovery import (
    _install_tiny_controller_harness,
    _tiny_resume_entities,
)


mode = sys.argv[1]
index_path = Path(sys.argv[2])
run_dir = Path(sys.argv[3])
ledger_path = Path(sys.argv[4])
run_id = sys.argv[5]
event_fd = int(sys.argv[6]) if mode == "first" else None
gate_fd = int(sys.argv[7]) if mode == "first" else None

patches = pytest.MonkeyPatch()
part_calls = _install_tiny_controller_harness(patches)
base_part_loop = DesignRunController._part_loop


def audited_part_loop(self, spec):
    descriptor = os.open(
        ledger_path,
        os.O_APPEND | os.O_CREAT | os.O_WRONLY,
        0o600,
    )
    try:
        os.write(descriptor, f"{spec.id}\n".encode())
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    return base_part_loop(self, spec)


patches.setattr(DesignRunController, "_part_loop", audited_part_loop)
store = JobStore(index_path)
main.STORE = store


def execute_initial():
    projected = main._checkpoint_projection(run_id, run_dir)

    def checkpoint_committed(checkpoint):
        projected(checkpoint)
        if checkpoint.completed_part_specs != ["spec-api-resume-a"]:
            return

        # The notification is emitted only after the controller callback can
        # independently re-verify the atomically published generation.
        state = StateStore(run_dir / "state")
        entities = state.verify_generation(checkpoint.generation)
        embedded = [
            entity
            for entity in entities
            if isinstance(entity, DesignRun) and entity.id == f"run-{run_id}"
        ]
        assert len(embedded) == 1
        assert embedded[0].checkpoint is not None
        assert embedded[0].checkpoint.generation == checkpoint.generation
        manifest = state.generation_manifest(checkpoint.generation)
        assert manifest is not None and manifest["complete"] is True
        message = {
            "generation": checkpoint.generation,
            "parent": manifest["parent"],
            "completed": checkpoint.completed_part_specs,
        }
        os.write(event_fd, (json.dumps(message, sort_keys=True) + "\n").encode())
        os.close(event_fd)

        # The parent keeps the other end open until it delivers SIGKILL. This
        # is an event wait, not a timing delay, and leaves the worker lease live.
        os.read(gate_fd, 1)
        raise AssertionError("process-loss gate unexpectedly opened")

    controller = DesignRunController(
        run_id=f"run-{run_id}",
        project_id="prj-process-kill-recovery",
        entities=_tiny_resume_entities(),
        out_dir=run_dir,
        checkpoint_callback=checkpoint_committed,
    )
    controller.execute()


if mode == "first":
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "electronics_enclosure",
            "intake_kind": "brief",
            "status": "running",
            "run_dir": str(run_dir),
        },
    )
    with main._api_process_lock():
        runtime = WorkerRuntime(
            store,
            owner="api-process-one",
            allow_synchronous_for_tests=True,
        )
        runtime.launch(
            run_id,
            main._run_with_lease,
            execute_initial,
            (),
            synchronous=True,
        )
    raise AssertionError("first process escaped its process-loss gate")

if mode != "recover":
    raise ValueError(f"unknown child mode: {mode}")

with main._api_process_lock():
    runtime = WorkerRuntime(
        store,
        owner="api-process-two",
        allow_synchronous_for_tests=True,
    )
    claims = runtime.claim_recoverable()
    assert len(claims) == 1
    claim = claims[0]
    assert claim.run_id == run_id
    runtime.launch_claimed(
        claim,
        main._run_with_lease,
        main._recover_job,
        (run_id,),
        synchronous=True,
    )
    runtime.shutdown()

final = store.get(run_id)
print(
    json.dumps(
        {
            "claim_owner": claim.owner,
            "claim_epoch": claim.epoch,
            "part_calls": part_calls,
            "final": final,
        },
        sort_keys=True,
    ),
    flush=True,
)
"""


def _tree_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for item in sorted(candidate for candidate in path.rglob("*") if candidate.is_file()):
        digest.update(item.relative_to(path).as_posix().encode())
        digest.update(b"\0")
        digest.update(item.read_bytes())
    return digest.hexdigest()


def _artifact_snapshot(
    entities: list[object], attempt: Attempt, run_dir: Path
) -> dict[str, tuple[str, str, str]]:
    artifacts = [
        entity
        for entity in entities
        if isinstance(entity, Artifact) and entity.producer == attempt.id
    ]
    assert artifacts
    return {
        artifact.id: (
            artifact.path,
            artifact.sha256,
            hashlib.sha256((run_dir / artifact.path).read_bytes()).hexdigest(),
        )
        for artifact in artifacts
    }


def _read_child_event(descriptor: int, process: subprocess.Popen[str]) -> dict:
    with os.fdopen(descriptor, "rb") as pipe:
        line = pipe.readline()
    if not line:
        stdout, stderr = process.communicate(timeout=10)
        pytest.fail(
            "first API process exited before its durable checkpoint event\n"
            f"returncode={process.returncode}\nstdout={stdout}\nstderr={stderr}"
        )
    return json.loads(line)


@pytest.mark.skipif(
    os.name != "posix" or not hasattr(signal, "SIGKILL"),
    reason="real abrupt process-loss recovery requires POSIX SIGKILL",
)
def test_sigkill_resumes_exact_checkpoint_under_one_replacement_owner(tmp_path):
    run_id = "process-kill-recovery"
    index_path = tmp_path / "jobs" / "index.json"
    run_dir = tmp_path / "run"
    ledger_path = tmp_path / "part-starts.log"

    event_read, event_write = os.pipe()
    gate_read, gate_write = os.pipe()
    first = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _CHILD_PROGRAM,
            "first",
            str(index_path),
            str(run_dir),
            str(ledger_path),
            run_id,
            str(event_write),
            str(gate_read),
        ],
        cwd=Path(__file__).resolve().parents[3],
        pass_fds=(event_write, gate_read),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(event_write)
    os.close(gate_read)
    try:
        event = _read_child_event(event_read, first)
        assert first.poll() is None
        assert event["completed"] == ["spec-api-resume-a"]
        checkpoint_generation = event["generation"]
        parent_generation = event["parent"]
        assert parent_generation is not None

        interrupted_store = JobStore(index_path)
        interrupted = interrupted_store.get(run_id)
        assert interrupted is not None
        assert interrupted["status"] == "running"
        assert interrupted["worker_active"] is True
        assert interrupted["worker_owner"] == "api-process-one"
        assert interrupted["worker_epoch"] == 1
        assert interrupted["checkpoint_generation"] == checkpoint_generation

        state = StateStore(run_dir / "state")
        checkpoint_entities = state.verify_generation(checkpoint_generation)
        checkpoint_manifest = state.generation_manifest(checkpoint_generation)
        assert checkpoint_manifest is not None
        assert checkpoint_manifest["parent"] == parent_generation
        checkpoint_digest = _tree_digest(
            run_dir / "state" / "generations" / checkpoint_generation
        )
        parent_digest = _tree_digest(
            run_dir / "state" / "generations" / parent_generation
        )
        first_attempts = [
            entity
            for entity in checkpoint_entities
            if isinstance(entity, Attempt)
            and entity.part_spec == "spec-api-resume-a"
        ]
        assert len(first_attempts) == 1
        first_attempt = first_attempts[0]
        first_artifacts = _artifact_snapshot(
            checkpoint_entities, first_attempt, run_dir
        )
        assert ledger_path.read_text(encoding="utf-8").splitlines() == [
            "spec-api-resume-a"
        ]

        os.kill(first.pid, signal.SIGKILL)
        assert first.wait(timeout=30) == -signal.SIGKILL
    finally:
        os.close(gate_write)
        if first.poll() is None:
            first.kill()
            first.wait(timeout=30)

    killed_projection = JobStore(index_path).get(run_id)
    assert killed_projection is not None
    assert killed_projection["worker_active"] is True
    assert killed_projection["worker_owner"] == "api-process-one"

    replacement = subprocess.run(
        [
            sys.executable,
            "-c",
            _CHILD_PROGRAM,
            "recover",
            str(index_path),
            str(run_dir),
            str(ledger_path),
            run_id,
        ],
        cwd=Path(__file__).resolve().parents[3],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert replacement.returncode == 0, replacement.stderr
    recovery = json.loads(replacement.stdout.strip().splitlines()[-1])
    assert recovery["claim_owner"] == "api-process-two"
    assert recovery["claim_epoch"] == 2
    assert recovery["part_calls"] == ["spec-api-resume-b"]

    final = JobStore(index_path).get(run_id)
    assert final is not None
    assert recovery["final"] == final
    assert final["status"] == "finished", final.get("error")
    assert final["passed"] is True
    assert final["worker_owner"] == "api-process-two"
    assert final["worker_epoch"] == 2
    assert final["worker_active"] is False
    assert final["resumed_from_generation"] == checkpoint_generation
    assert ledger_path.read_text(encoding="utf-8").splitlines() == [
        "spec-api-resume-a",
        "spec-api-resume-b",
    ]

    final_state = StateStore(run_dir / "state")
    final_entities = final_state.verify_generation(final["generation"])
    final_run = next(
        entity
        for entity in final_entities
        if isinstance(entity, DesignRun) and entity.id == f"run-{run_id}"
    )
    assert final_run.resumed_from_generation == checkpoint_generation
    attempts = [entity for entity in final_entities if isinstance(entity, Attempt)]
    assert [attempt.part_spec for attempt in attempts].count("spec-api-resume-a") == 1
    assert [attempt.part_spec for attempt in attempts].count("spec-api-resume-b") == 1
    final_first_attempt = next(
        attempt for attempt in attempts if attempt.part_spec == "spec-api-resume-a"
    )
    assert final_first_attempt.id == first_attempt.id
    assert _artifact_snapshot(final_entities, final_first_attempt, run_dir) == first_artifacts
    artifact_ids = [
        entity.id for entity in final_entities if isinstance(entity, Artifact)
    ]
    assert len(artifact_ids) == len(set(artifact_ids))
    assert sum(
        isinstance(entity, Artifact) and entity.kind == "package_zip"
        for entity in final_entities
    ) == 1

    # Recovery branches from the exact checkpoint and never rewrites that
    # generation or its immutable parent.
    assert _tree_digest(
        run_dir / "state" / "generations" / checkpoint_generation
    ) == checkpoint_digest
    assert _tree_digest(
        run_dir / "state" / "generations" / parent_generation
    ) == parent_digest
    ancestry = set()
    cursor = final["generation"]
    while cursor is not None:
        ancestry.add(cursor)
        manifest = final_state.generation_manifest(cursor)
        assert manifest is not None
        cursor = manifest["parent"]
    assert checkpoint_generation in ancestry
    assert parent_generation in ancestry
