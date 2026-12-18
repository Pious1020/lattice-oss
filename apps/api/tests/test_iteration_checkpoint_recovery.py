"""Front-door recovery contracts for exact-parent child iterations.

The controller checkpoint tests cover an original brief run.  Iteration adds a
second durable boundary: the child must retain enough exact-parent metadata to
resume its own controller and then publish iteration provenance without ever
changing the selected parent generation.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import time

import pytest
from fastapi.testclient import TestClient

from agent_orchestrator import DesignRunController
from api import iterate as iterate_module
from api import main
from api.jobs import JobStore, WorkerLease
from design_state import (
    Artifact,
    ArtifactEvidenceRef,
    DesignRun,
    DirtyNode,
    StateStore,
    UserIteration,
    ValidationResult,
)

from apps.api.tests.test_checkpoint_recovery import (
    _install_tiny_controller_harness,
)
from apps.api.tests.test_cp07_product_contract import PARAMS


SAFE_EDIT = {
    "entity": "ifc-base-usb-c-port",
    "field": "spec.cutout.width_mm",
    "new": 11.0,
}
SECOND_SAFE_EDIT = {
    "entity": SAFE_EDIT["entity"],
    "field": SAFE_EDIT["field"],
    "new": 11.2,
}

_PROCESS_LOSS_MARKER_ENV = "LATTICE_TEST_ITERATION_PROCESS_LOSS_MARKER"
_PROCESS_LOSS_MODE_ENV = "LATTICE_TEST_ITERATION_PROCESS_LOSS_MODE"


def _publish_process_loss_marker(
    *,
    mode: str,
    part_calls: list[str],
) -> None:
    """Publish child progress durably before the managed process is stopped."""

    marker = Path(os.environ[_PROCESS_LOSS_MARKER_ENV])
    marker.parent.mkdir(parents=True, exist_ok=True)
    temporary = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
    payload = {
        "mode": mode,
        "pid": os.getpid(),
        "part_calls": list(part_calls),
    }
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(payload, file, sort_keys=True)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, marker)
    directory_fd = os.open(marker.parent, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _hold_spawned_iteration_at_durable_boundary(
    run_id: str,
    parent_id: str,
    parent_generation: str,
    edits: list[dict],
) -> None:
    """Spawn-safe target held until its owning runtime fences and terminates it."""

    mode = os.environ[_PROCESS_LOSS_MODE_ENV]
    patcher = pytest.MonkeyPatch()
    part_calls = _install_tiny_controller_harness(patcher)

    if mode == "checkpoint":
        original_publish = DesignRunController._publish_checkpoint
        paused = False

        def publish_then_hold(self, *args, **kwargs):
            nonlocal paused
            checkpoint = original_publish(self, *args, **kwargs)
            if (
                not paused
                and checkpoint.phase == "part_validated"
                and len(checkpoint.completed_part_specs) == 1
            ):
                paused = True
                _publish_process_loss_marker(mode=mode, part_calls=part_calls)
                while True:
                    time.sleep(60)
            return checkpoint

        patcher.setattr(
            DesignRunController,
            "_publish_checkpoint",
            publish_then_hold,
        )
    elif mode == "provenance":
        original_commit = StateStore.commit
        paused = False

        def commit_then_hold(self, message, changed, author=None):
            nonlocal paused
            if not paused and message == "iteration provenance complete":
                paused = True
                _publish_process_loss_marker(mode=mode, part_calls=part_calls)
                while True:
                    time.sleep(60)
            return original_commit(self, message, changed, author)

        patcher.setattr(StateStore, "commit", commit_then_hold)
    else:  # pragma: no cover - parent validates the mode before spawning
        raise ValueError("unsupported process-loss mode")

    iterate_module._execute_iterate(
        run_id,
        parent_id,
        parent_generation,
        edits,
    )


@pytest.fixture
def iteration_runtime(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    part_calls = _install_tiny_controller_harness(monkeypatch)
    return store, part_calls


def _create_parent(client: TestClient) -> tuple[str, dict]:
    response = client.post(
        "/runs",
        json={
            "brief": {
                "text": "iteration checkpoint recovery enclosure",
                "params": copy.deepcopy(PARAMS),
                "input_artifacts": [],
            }
        },
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    run = client.get(f"/runs/{run_id}").json()
    assert run["status"] == "finished", run.get("error")
    assert run["passed"] is True
    assert {"run_dir", "worker_active", "worker_epoch", "worker_owner"}.isdisjoint(
        run
    )
    return run_id, run


def _create_successful_child(
    client: TestClient,
    *,
    parent_id: str,
    parent_generation: str,
    edit: dict,
) -> tuple[str, dict]:
    response = client.post(
        f"/runs/{parent_id}/iterate",
        json={"parent_generation": parent_generation, "edits": [edit]},
    )
    assert response.status_code == 202, response.text
    child_id = response.json()["run_id"]
    child = client.get(f"/runs/{child_id}").json()
    assert child["status"] == "finished", child.get("error")
    assert child["passed"] is True
    assert {"run_dir", "worker_active", "worker_epoch", "worker_owner"}.isdisjoint(
        child
    )
    return child_id, child


def _run_root(store: JobStore, run_id: str) -> Path:
    persisted = store.get(run_id)
    assert persisted is not None
    return Path(persisted["run_dir"])


def _generation_digest(
    store: JobStore,
    run_id: str,
    generation: str,
) -> str:
    generation_dir = (
        _run_root(store, run_id) / "state" / "generations" / generation
    )
    digest = hashlib.sha256()
    for path in sorted(item for item in generation_dir.rglob("*") if item.is_file()):
        digest.update(path.relative_to(generation_dir).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _only_child(store: JobStore, parent_id: str) -> dict:
    children = [item for item in store.list() if item.get("parent") == parent_id]
    assert len(children) == 1
    return children[0]


def _assert_final_child_contract(
    store: JobStore,
    child_id: str,
    child: dict,
    *,
    parent_id: str,
    parent_generation: str,
) -> None:
    assert child["status"] == "finished", child.get("error")
    assert child["passed"] is True
    assert child["parent"] == parent_id
    assert child["parent_generation"] == parent_generation
    assert child["intake_kind"] == "iteration"
    assert child["generation"]

    state = StateStore(_run_root(store, child_id) / "state")
    entities = state.verify_generation(child["generation"])
    iterations = [entity for entity in entities if isinstance(entity, UserIteration)]
    assert len(iterations) == 1
    iteration = iterations[0]
    assert iteration.parent_run == parent_id
    assert iteration.parent_generation == parent_generation
    assert iteration.triggered_run == f"run-{child_id}"
    assert iteration.resulting_version == child["generation"]

    dirty = [entity for entity in entities if isinstance(entity, DirtyNode)]
    assert dirty
    assert all(entity.status == "resolved" for entity in dirty)
    assert all(entity.state_version == child["generation"] for entity in dirty)

    artifacts = [entity for entity in entities if isinstance(entity, Artifact)]
    assert artifacts
    assert all(entity.run == f"run-{child_id}" for entity in artifacts)
    results = [entity for entity in entities if isinstance(entity, ValidationResult)]
    evidence = [
        ref
        for result in results
        for ref in result.evidence
        if isinstance(ref, ArtifactEvidenceRef)
    ]
    assert evidence
    assert all(ref.run == f"run-{child_id}" for ref in evidence)

    runs = [
        entity
        for entity in entities
        if isinstance(entity, DesignRun) and entity.id == f"run-{child_id}"
    ]
    assert len(runs) == 1
    assert runs[0].result == "success"


def _start_child_and_capture_process_loss(
    client: TestClient,
    monkeypatch,
    *,
    parent_id: str,
    parent_generation: str,
    mode: str = "checkpoint",
) -> tuple[str, list[str]]:
    """Stop a real spawned worker only after its durable recovery boundary.

    The spawn-safe target holds inside the child after publishing a checkpoint
    or terminal controller generation. The production runtime then fences the
    child's lease before terminating its process group. This models the
    recoverable state left by API process loss without relying on a thread-local
    monkeypatch that cannot cross ``multiprocessing`` spawn.
    """

    assert mode in {"checkpoint", "provenance"}
    store = main.STORE
    marker = store.path.parent / f"iteration-process-loss-{parent_id}-{mode}.json"
    marker.unlink(missing_ok=True)

    original_execute = iterate_module._execute_iterate
    monkeypatch.setattr(
        iterate_module,
        "_execute_iterate",
        _hold_spawned_iteration_at_durable_boundary,
    )
    monkeypatch.setenv(_PROCESS_LOSS_MARKER_ENV, str(marker))
    monkeypatch.setenv(_PROCESS_LOSS_MODE_ENV, mode)
    monkeypatch.setenv("LATTICE_API_SYNC", "0")
    response = client.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent_generation,
            "edits": [SAFE_EDIT],
        },
    )
    assert response.status_code == 202, response.text
    child_id = response.json()["run_id"]

    deadline = time.monotonic() + 15
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists(), "spawned iteration did not reach its durable crash boundary"
    child_progress = json.loads(marker.read_text(encoding="utf-8"))
    assert child_progress["mode"] == mode
    assert isinstance(child_progress["pid"], int)

    active = store.get(child_id)
    assert active is not None
    assert active["status"] == "running"
    assert active["worker_active"] is True
    stale_lease = WorkerLease(
        run_id=child_id,
        owner=active["worker_owner"],
        epoch=active["worker_epoch"],
    )
    runtime = main._WORKER_RUNTIME
    assert runtime is not None
    runtime.shutdown(deadline_s=2, cooperative_grace_s=0)

    fenced = store.get(child_id)
    assert fenced is not None
    assert fenced["status"] == "recovering"
    assert fenced["worker_active"] is False
    assert fenced["worker_epoch"] > stale_lease.epoch
    assert not store.update_owned(
        stale_lease,
        status="finished",
        generation="stale-publication",
    )

    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    monkeypatch.setattr(iterate_module, "_execute_iterate", original_execute)
    monkeypatch.delenv(_PROCESS_LOSS_MARKER_ENV)
    monkeypatch.delenv(_PROCESS_LOSS_MODE_ENV)
    return child_id, child_progress["part_calls"]


def test_iteration_resumes_exact_child_checkpoint_without_rerunning_first_part(
    iteration_runtime, monkeypatch
):
    store, part_calls = iteration_runtime

    with TestClient(main.app) as client:
        parent_id, parent = _create_parent(client)
        parent_digest = _generation_digest(
            store,
            parent_id,
            parent["generation"],
        )
        calls_before_child = len(part_calls)

        child_id, spawned_part_calls = _start_child_and_capture_process_loss(
            client,
            monkeypatch,
            parent_id=parent_id,
            parent_generation=parent["generation"],
        )

        interrupted = _only_child(store, parent_id)
        assert interrupted["id"] == child_id
        assert interrupted["status"] == "recovering"
        assert interrupted["previous_status"] == "running"
        assert interrupted["worker_active"] is False
        assert interrupted["intake_kind"] == "iteration"
        assert interrupted["run_dir"]
        assert interrupted["parent_generation"] == parent["generation"]
        assert interrupted["edits"] == [SAFE_EDIT]
        assert interrupted["checkpoint_phase"] == "part_validated"
        assert len(interrupted["completed_part_specs"]) == 1
        checkpoint_generation = interrupted["checkpoint_generation"]

        checkpoint_state = StateStore(Path(interrupted["run_dir"]) / "state")
        checkpoint_entities = checkpoint_state.verify_generation(checkpoint_generation)
        checkpoint_run = next(
            entity
            for entity in checkpoint_entities
            if isinstance(entity, DesignRun) and entity.id == f"run-{child_id}"
        )
        assert checkpoint_run.checkpoint is not None
        assert checkpoint_run.checkpoint.generation == checkpoint_generation

    restarted = JobStore(store.path)
    monkeypatch.setattr(main, "STORE", restarted)
    with TestClient(main.app) as client:
        child = client.get(f"/runs/{child_id}").json()

    assert child["resumed_from_generation"] == checkpoint_generation
    child_part_calls = [*spawned_part_calls, *part_calls[calls_before_child:]]
    assert len(child_part_calls) == 2
    assert len(set(child_part_calls)) == 2
    _assert_final_child_contract(
        restarted,
        child_id,
        child,
        parent_id=parent_id,
        parent_generation=parent["generation"],
    )
    assert (
        _generation_digest(restarted, parent_id, parent["generation"])
        == parent_digest
    )


def test_iteration_reconciles_terminal_controller_commit_then_finishes_provenance(
    iteration_runtime, monkeypatch
):
    store, _part_calls = iteration_runtime

    with TestClient(main.app) as client:
        parent_id, parent = _create_parent(client)
        parent_digest = _generation_digest(
            store,
            parent_id,
            parent["generation"],
        )
        child_id, _spawned_part_calls = _start_child_and_capture_process_loss(
            client,
            monkeypatch,
            parent_id=parent_id,
            parent_generation=parent["generation"],
            mode="provenance",
        )

        pending = _only_child(store, parent_id)
        assert pending["id"] == child_id
        assert pending["status"] == "recovering"
        assert pending["previous_status"] == "running"
        assert pending["worker_active"] is False
        assert pending["intake_kind"] == "iteration"
        child_state = StateStore(Path(pending["run_dir"]) / "state")
        terminal_generations = []
        for generation in child_state.generations():
            entities = child_state.verify_generation(generation)
            if any(
                isinstance(entity, DesignRun)
                and entity.id == f"run-{child_id}"
                and entity.result in {"success", "failed"}
                and entity.final_version == generation
                for entity in entities
            ):
                terminal_generations.append(generation)
        assert terminal_generations
        controller_generation = terminal_generations[-1]

    restarted = JobStore(store.path)
    monkeypatch.setattr(main, "STORE", restarted)
    with TestClient(main.app) as client:
        child = client.get(f"/runs/{child_id}").json()

    assert child["generation"] != controller_generation
    _assert_final_child_contract(
        restarted,
        child_id,
        child,
        parent_id=parent_id,
        parent_generation=parent["generation"],
    )
    assert (
        _generation_digest(restarted, parent_id, parent["generation"])
        == parent_digest
    )


def test_iteration_recovery_rejects_foreign_parent_metadata(
    iteration_runtime, monkeypatch
):
    store, part_calls = iteration_runtime

    with TestClient(main.app) as client:
        parent_id, parent = _create_parent(client)
        parent_digest = _generation_digest(
            store,
            parent_id,
            parent["generation"],
        )
        child_id, _spawned_part_calls = _start_child_and_capture_process_loss(
            client,
            monkeypatch,
            parent_id=parent_id,
            parent_generation=parent["generation"],
        )
        pending = _only_child(store, parent_id)
        assert pending["id"] == child_id
        calls_before_restart = list(part_calls)
        store.admin_update(
            child_id,
            reason="test corrupts inactive recovery projection",
            parent="foreign-parent",
        )

    restarted = JobStore(store.path)
    monkeypatch.setattr(main, "STORE", restarted)
    with TestClient(main.app) as client:
        child = client.get(f"/runs/{child_id}").json()

    assert child["status"] == "error"
    assert "parent" in child["error"].lower()
    assert part_calls == calls_before_restart
    assert (
        _generation_digest(restarted, parent_id, parent["generation"])
        == parent_digest
    )


def test_iteration_recovery_rejects_job_index_intake_kind_confusion(
    iteration_runtime, monkeypatch
):
    store, part_calls = iteration_runtime

    with TestClient(main.app) as client:
        parent_id, parent = _create_parent(client)
        parent_digest = _generation_digest(
            store,
            parent_id,
            parent["generation"],
        )
        child_id, _spawned_part_calls = _start_child_and_capture_process_loss(
            client,
            monkeypatch,
            parent_id=parent_id,
            parent_generation=parent["generation"],
        )
        pending = _only_child(store, parent_id)
        assert pending["id"] == child_id
        calls_before_restart = list(part_calls)

        # JobStore is an operational projection, not design authority.  A
        # mutable kind label cannot erase the canonical child-owned
        # UserIteration embedded in the exact checkpoint generation.
        store.admin_update(
            child_id,
            reason="test corrupts inactive recovery projection",
            intake_kind="brief",
        )

    restarted = JobStore(store.path)
    monkeypatch.setattr(main, "STORE", restarted)
    with TestClient(main.app) as client:
        child = client.get(f"/runs/{child_id}").json()

    assert child["status"] == "error"
    assert "iteration" in child["error"].lower()
    assert part_calls == calls_before_restart
    assert (
        _generation_digest(restarted, parent_id, parent["generation"])
        == parent_digest
    )


def test_repeated_iteration_preserves_historical_dirty_lineage(
    iteration_runtime,
):
    store, _part_calls = iteration_runtime

    with TestClient(main.app) as client:
        parent_id, parent = _create_parent(client)
        parent_digest = _generation_digest(
            store,
            parent_id,
            parent["generation"],
        )
        child_id, child = _create_successful_child(
            client,
            parent_id=parent_id,
            parent_generation=parent["generation"],
            edit=SAFE_EDIT,
        )
        child_digest = _generation_digest(
            store,
            child_id,
            child["generation"],
        )
        child_state = StateStore(_run_root(store, child_id) / "state")
        child_entities = child_state.verify_generation(child["generation"])
        child_iterations = [
            entity for entity in child_entities if isinstance(entity, UserIteration)
        ]
        assert len(child_iterations) == 1
        historical_iteration = child_iterations[0]
        historical_iteration_snapshot = historical_iteration.model_dump(mode="json")
        historical_dirty = {
            entity.id: entity.model_dump(mode="json")
            for entity in child_entities
            if isinstance(entity, DirtyNode)
        }
        assert historical_dirty

        grandchild_id, grandchild = _create_successful_child(
            client,
            parent_id=child_id,
            parent_generation=child["generation"],
            edit=SECOND_SAFE_EDIT,
        )

    assert grandchild["parent"] == child_id
    assert grandchild["parent_generation"] == child["generation"]
    grandchild_state = StateStore(_run_root(store, grandchild_id) / "state")
    entities = grandchild_state.verify_generation(grandchild["generation"])
    iterations = [entity for entity in entities if isinstance(entity, UserIteration)]
    assert len(iterations) == 2
    current = next(
        entity
        for entity in iterations
        if entity.triggered_run == f"run-{grandchild_id}"
    )
    inherited = next(entity for entity in iterations if entity.id == historical_iteration.id)
    assert inherited.model_dump(mode="json") == historical_iteration_snapshot

    assert current.parent_run == child_id
    assert current.parent_generation == child["generation"]
    assert current.resulting_version == grandchild["generation"]
    assert current.dirty_nodes
    assert len(current.dirty_nodes) == len(set(current.dirty_nodes))
    assert all(
        node_id.startswith(f"dirty-run-{grandchild_id}-")
        for node_id in current.dirty_nodes
    )
    assert not set(current.dirty_nodes).intersection(historical_dirty)

    dirty_by_id = {
        entity.id: entity for entity in entities if isinstance(entity, DirtyNode)
    }
    assert set(current.dirty_nodes).issubset(dirty_by_id)
    assert all(
        dirty_by_id[node_id].status == "resolved"
        and dirty_by_id[node_id].state_version == grandchild["generation"]
        for node_id in current.dirty_nodes
    )
    assert {
        node_id: dirty_by_id[node_id].model_dump(mode="json")
        for node_id in historical_dirty
    } == historical_dirty

    artifacts = [entity for entity in entities if isinstance(entity, Artifact)]
    assert artifacts
    assert all(entity.run == f"run-{grandchild_id}" for entity in artifacts)
    assert (
        _generation_digest(store, child_id, child["generation"])
        == child_digest
    )
    assert (
        _generation_digest(store, parent_id, parent["generation"])
        == parent_digest
    )

    persisted = store.get(grandchild_id)
    assert persisted is not None
    assert persisted["generation"] == grandchild["generation"]
