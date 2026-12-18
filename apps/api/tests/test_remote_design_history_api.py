"""HTTP contracts for explicit remote design-history synchronization."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import history as history_api  # noqa: E402
from api import history_remote as remote_api  # noqa: E402
from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import (  # noqa: E402
    DesignHistoryRepository,
    DesignRun,
    GitCommandError,
    PartSpec,
    Project,
    RemoteHistoryError,
    RemoteHistoryManager,
    RemoteOperationStore,
    RemoteSyncResult,
    StateStore,
)


PROJECT_ID = "prj-api-remote-history"
TERMINAL_STATES = {"succeeded", "failed", "cancelled"}


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    operations = remote_api._RemoteOperationService()
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(remote_api, "_OPERATIONS", operations)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    try:
        with TestClient(main.app) as client:
            yield client, store
    finally:
        current = remote_api._OPERATIONS
        operations._executor.shutdown(wait=True, cancel_futures=True)
        if current is not operations:
            current._executor.shutdown(wait=True, cancel_futures=True)


def _entities(*, mount_x: float = 10.0, mount_y: float = 10.0) -> list[Any]:
    return [
        Project(
            id=PROJECT_ID,
            title="Remote history API fixture",
            created_at="2026-07-17T00:00:00Z",
            job_class="electronics_enclosure",
            components=["cmp-shell"],
        ),
        PartSpec(
            id="spec-shell",
            component="cmp-shell",
            description="Stable mounting plate",
            must_satisfy_interfaces=[],
            template="plate",
            parameters={"mount_x_mm": mount_x, "mount_y_mm": mount_y},
        ),
    ]


def _finished(store: JobStore, root: Path, run_id: str = "base") -> str:
    run_root = root / f"api-{run_id}"
    state = StateStore(run_root / "state")
    generation = state.next_version_id()
    entities = _entities()
    entities.append(
        DesignRun(
            id=f"run-{run_id}",
            project=PROJECT_ID,
            result="success",
            final_version=generation,
        )
    )
    state.save_many(entities)
    version = state.commit(
        f"Synthetic terminal {run_id}",
        [entity.id for entity in entities],
        author={"kind": "test", "name": "remote history API"},
    )
    assert version.id == generation
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "electronics_enclosure",
            "status": "finished",
            "passed": True,
            "state": "PACKAGED",
            "run_dir": str(run_root),
            "generation": generation,
            "intake_kind": "brief",
            "inject_break": False,
        },
    )
    return generation


def _record_history(client: TestClient, store: JobStore, root: Path) -> tuple[Any, Any]:
    _finished(store, root)
    response = client.get("/runs/base/history")
    assert response.status_code == 200, response.text
    repository = history_api._repository(store, PROJECT_ID)
    return response.json(), repository


def _new_remote(
    root: Path,
    local: DesignHistoryRepository,
    name: str,
) -> DesignHistoryRepository:
    remote = DesignHistoryRepository.initialize(
        root / name,
        project_id=PROJECT_ID,
        prefer_sha256=local.object_format == "sha256",
    )
    assert remote.object_format == local.object_format
    return remote


def _commit(
    repository: DesignHistoryRepository,
    *,
    branch: str = "main",
    expected_tip: str | None,
    generation: str,
    mount_x: float = 10.0,
    mount_y: float = 10.0,
):
    return repository.commit(
        branch=branch,
        expected_tip=expected_tip,
        entities=_entities(mount_x=mount_x, mount_y=mount_y),
        message=f"Remote API history {generation}",
        source_generation=generation,
        source_state_hash=hashlib.sha256(generation.encode()).hexdigest(),
        actor={"kind": "test", "name": "remote history API"},
    )


def _configure(
    client: TestClient,
    remote: DesignHistoryRepository,
    *,
    name: str = "origin",
) -> dict[str, Any]:
    response = client.post(
        "/runs/base/history/remotes/configure",
        json={"name": name, "url": remote.git_dir.as_uri()},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _await_operation(
    client: TestClient,
    location: str,
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        response = client.get(location)
        assert response.status_code == 200, response.text
        last = response.json()
        if last["state"] in TERMINAL_STATES:
            return last
        time.sleep(0.02)
    pytest.fail(f"remote operation did not terminate: {last}")


def _start_operation(
    client: TestClient,
    path: str,
    body: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    request_body = dict(body)
    request_body.setdefault("idempotency_key", f"test-{uuid.uuid4()}")
    remote = path.split("/remotes/", 1)[1].split("/", 1)[0]
    remotes = client.get("/runs/base/history/remotes")
    assert remotes.status_code == 200, remotes.text
    configured = next(
        item for item in remotes.json()["remotes"] if item["name"] == remote
    )
    request_body.setdefault("expected_remote_revision", configured["revision"])
    action = path.rsplit("/", 1)[1]
    if action in {"publish", "push"} and "expected_local_tip" not in request_body:
        branch = request_body["branch"]
        status = client.get(
            f"/runs/base/history/remotes/{remote}/status",
            params={"branch": branch},
        )
        assert status.status_code == 200, status.text
        request_body["expected_local_tip"] = status.json()["local_tip"]
    response = client.post(path, json=request_body)
    assert response.status_code == 202, response.text
    operation = response.json()
    assert str(uuid.UUID(operation["id"])) == operation["id"]
    location = response.headers["location"]
    assert location == f"/runs/base/history/remote-operations/{operation['id']}"
    persisted = client.get(location)
    assert persisted.status_code == 200, persisted.text
    assert persisted.json()["id"] == operation["id"]
    return location, _await_operation(client, location)


def _assert_no_private_text(value: Any, *forbidden: str) -> None:
    projected = json.dumps(value, sort_keys=True)
    for token in forbidden:
        assert token not in projected


def test_remote_configuration_is_closed_revisioned_and_path_free(api, tmp_path: Path):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    first_remote = _new_remote(tmp_path, local, "private-first/repository-root")
    second_remote = _new_remote(tmp_path, local, "private-second/repository-root")
    config_path = local.root / "REMOTES.json"

    closed = client.post(
        "/runs/base/history/remotes/configure",
        json={
            "name": "origin",
            "url": first_remote.git_dir.as_uri(),
            "unexpected": True,
        },
    )
    assert closed.status_code == 422, closed.text
    assert not config_path.exists()

    too_long = client.post(
        "/runs/base/history/remotes/configure",
        json={"name": "o" * 33, "url": first_remote.git_dir.as_uri()},
    )
    assert too_long.status_code == 422, too_long.text
    assert not config_path.exists()

    configured = _configure(client, first_remote)
    remote_projection = {
        "name": "origin",
        "transport": "file",
        "display_url": "local Lattice history · repository.git",
        "authentication": "none",
        "capability": "available",
        "revision": 1,
        "last_attempt": None,
        "last_success": None,
    }
    assert configured == {
        "run_id": "base",
        "project": PROJECT_ID,
        "object_format": local.object_format,
        **remote_projection,
    }
    _assert_no_private_text(
        configured,
        str(tmp_path),
        first_remote.git_dir.as_uri(),
        "private-first",
    )

    listed = client.get("/runs/base/history/remotes")
    assert listed.status_code == 200, listed.text
    assert listed.json() == {
        "run_id": "base",
        "project": PROJECT_ID,
        "object_format": local.object_format,
        "remotes": [remote_projection],
    }
    _assert_no_private_text(listed.json(), str(tmp_path), "file://", "private-first")

    stale_update = client.post(
        "/runs/base/history/remotes/configure",
        json={"name": "origin", "url": second_remote.git_dir.as_uri()},
    )
    assert stale_update.status_code == 409, stale_update.text
    assert stale_update.json()["detail"] == {
        "code": "operation_conflict",
        "message": "remote configuration revision does not match",
        "details": {"remote": "origin", "actual_revision": 1},
    }

    updated = client.post(
        "/runs/base/history/remotes/configure",
        json={
            "name": "origin",
            "url": second_remote.git_dir.as_uri(),
            "expected_revision": 1,
        },
    )
    assert updated.status_code == 201, updated.text
    assert updated.json()["revision"] == 2
    _assert_no_private_text(updated.json(), str(tmp_path), "private-second")

    closed_remove = client.post(
        "/runs/base/history/remotes/origin/remove",
        json={"expected_revision": 2, "unexpected": True},
    )
    assert closed_remove.status_code == 422, closed_remove.text
    stale_remove = client.post(
        "/runs/base/history/remotes/origin/remove",
        json={"expected_revision": 1},
    )
    assert stale_remove.status_code == 409, stale_remove.text
    assert stale_remove.json()["detail"]["code"] == "operation_conflict"

    removed = client.post(
        "/runs/base/history/remotes/origin/remove",
        json={"expected_revision": 2},
    )
    assert removed.status_code == 200, removed.text
    assert removed.json() == {
        "run_id": "base",
        "project": PROJECT_ID,
        "object_format": local.object_format,
        "removed": True,
        "remote": "origin",
    }
    assert client.get("/runs/base/history/remotes").json()["remotes"] == []


@pytest.mark.parametrize(
    "path",
    [
        "/runs/missing/history/remotes/configure",
        "/runs/missing/history/remotes/origin/remove",
        "/runs/missing/history/remotes/origin/fetch",
        "/runs/missing/history/remotes/origin/publish",
        "/runs/missing/history/remotes/origin/push",
        "/runs/missing/history/remotes/origin/pull",
        "/runs/missing/history/remotes/origin/create-local",
        "/runs/missing/history/remotes/origin/merge-preview",
        "/runs/missing/history/remote-operations/00000000-0000-0000-0000-000000000000/cancel",
    ],
)
def test_remote_post_bodies_over_one_mib_are_rejected_before_mutation(
    api,
    tmp_path: Path,
    path: str,
):
    client, store = api
    response = client.post(
        path,
        content=b"x" * (main._MAX_HISTORY_REQUEST_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert response.json() == {
        "error": {
            "code": "request_too_large",
            "message": "request body exceeds the byte limit",
        }
    }
    assert store.list() == []
    assert not (tmp_path / "jobs" / "design-history").exists()


def test_publish_fetch_push_pull_return_durable_terminal_operations(api, tmp_path: Path):
    client, store = api
    history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "hub")
    _configure(client, remote)
    base_tip = history["active_commit"]
    operations_path = local.root / "REMOTE_OPERATIONS.json"

    publish_location, publish = _start_operation(
        client,
        "/runs/base/history/remotes/origin/publish",
        {"branch": "main"},
    )
    assert operations_path.is_file()
    assert publish["state"] == "succeeded"
    assert publish["result"]["action"] == "publish"
    assert publish["result"]["operation_id"] == publish["id"]
    assert publish["result"]["remote_branch_updated"] is True
    assert remote.tip("main") == base_tip

    local_second = _commit(
        local,
        expected_tip=base_tip,
        generation="ver-local-second",
        mount_x=12.0,
    )
    _push_location, pushed = _start_operation(
        client,
        "/runs/base/history/remotes/origin/push",
        {"branch": "main", "expected_remote_tip": base_tip},
    )
    assert pushed["state"] == "succeeded"
    assert pushed["result"]["action"] == "push"
    assert pushed["result"]["remote_branch_updated"] is True
    assert remote.tip("main") == local_second.oid

    remote_second = _commit(
        remote,
        expected_tip=local_second.oid,
        generation="ver-remote-second",
        mount_x=12.0,
        mount_y=14.0,
    )
    _fetch_location, fetched = _start_operation(
        client,
        "/runs/base/history/remotes/origin/fetch",
        {"branch": "main", "prune": False},
    )
    assert fetched["state"] == "succeeded"
    assert fetched["result"]["action"] == "fetch"
    assert fetched["result"]["updated_tracking_refs"] == ["main"]
    assert local.tip("main") == local_second.oid
    assert local.tracking_tip("origin", "main") == remote_second.oid

    pull_location, pulled = _start_operation(
        client,
        "/runs/base/history/remotes/origin/pull",
        {"branch": "main", "expected_local_tip": local_second.oid},
    )
    assert pulled["state"] == "succeeded"
    assert pulled["result"]["action"] == "pull"
    assert pulled["result"]["local_branch_updated"] is True
    assert local.tip("main") == remote_second.oid

    latest = client.get(pull_location)
    assert latest.status_code == 200
    assert latest.json() == pulled
    listed = client.get("/runs/base/history/remote-operations", params={"limit": 4})
    assert listed.status_code == 200, listed.text
    listed_operations = listed.json()["operations"]
    assert [item["id"] for item in listed_operations] == [
        pulled["id"],
        fetched["id"],
        pushed["id"],
        publish["id"],
    ]
    _assert_no_private_text(
        listed_operations,
        str(tmp_path),
        remote.git_dir.as_uri(),
        "file://",
    )
    assert client.get(publish_location).json() == publish


def test_status_and_create_local_require_an_exact_tracking_tip(api, tmp_path: Path):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "create-local-hub")
    remote_tip = _commit(
        remote,
        branch="concept/a",
        expected_tip=None,
        generation="ver-concept-a",
    )
    _configure(client, remote)
    _location, fetched = _start_operation(
        client,
        "/runs/base/history/remotes/origin/fetch",
        {"branch": "concept/a", "prune": False},
    )
    assert fetched["state"] == "succeeded"

    status = client.get(
        "/runs/base/history/remotes/origin/status",
        params={"branch": "concept/a"},
    )
    assert status.status_code == 200, status.text
    assert status.json() == {
        "run_id": "base",
        "project": PROJECT_ID,
        "object_format": local.object_format,
        "remote": "origin",
        "branch": "concept/a",
        "local_tip": None,
        "remote_tip": remote_tip.oid,
        "state": "remote_only",
        "ahead": 0,
        "behind": 1,
    }
    branches = client.get("/runs/base/history/remotes/origin/branches")
    assert branches.status_code == 200, branches.text
    assert branches.json() == {
        "run_id": "base",
        "project": PROJECT_ID,
        "object_format": local.object_format,
        "remote": "origin",
        "branches": [
            {
                "remote": "origin",
                "branch": "concept/a",
                "local_tip": None,
                "remote_tip": remote_tip.oid,
                "state": "remote_only",
                "ahead": 0,
                "behind": 1,
            },
            {
                "remote": "origin",
                "branch": "main",
                "local_tip": local.tip("main"),
                "remote_tip": None,
                "state": "unpublished",
                "ahead": 1,
                "behind": 0,
            },
        ],
    }

    stale = client.post(
        "/runs/base/history/remotes/origin/create-local",
        json={
            "remote_branch": "concept/a",
            "local_branch": "concept/a",
            "expected_remote_tip": "0" * local.oid_length,
        },
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "stale_lease"
    assert local.tip("concept/a") is None

    created = client.post(
        "/runs/base/history/remotes/origin/create-local",
        json={
            "remote_branch": "concept/a",
            "local_branch": "concept/a",
            "expected_remote_tip": remote_tip.oid,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json() == {
        "run_id": "base",
        "project": PROJECT_ID,
        "object_format": local.object_format,
        "name": "concept/a",
        "tip": remote_tip.oid,
        "remote": "origin",
        "remote_branch": "concept/a",
    }
    assert local.tip("concept/a") == remote_tip.oid
    assert client.get(
        "/runs/base/history/remotes/origin/status",
        params={"branch": "concept/a"},
    ).json()["state"] == "up_to_date"


def test_compare_and_merge_preview_are_read_only_on_divergence(api, tmp_path: Path):
    client, store = api
    history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "diverged-hub")
    _configure(client, remote)
    base_tip = history["active_commit"]
    _location, published = _start_operation(
        client,
        "/runs/base/history/remotes/origin/publish",
        {"branch": "main"},
    )
    assert published["state"] == "succeeded"

    local_tip = _commit(
        local,
        expected_tip=base_tip,
        generation="ver-local-diverged",
        mount_x=12.0,
    )
    remote_tip = _commit(
        remote,
        expected_tip=base_tip,
        generation="ver-remote-diverged",
        mount_y=14.0,
    )
    _location, fetched = _start_operation(
        client,
        "/runs/base/history/remotes/origin/fetch",
        {"branch": "main", "prune": False},
    )
    assert fetched["state"] == "succeeded"

    status = client.get(
        "/runs/base/history/remotes/origin/status", params={"branch": "main"}
    )
    assert status.status_code == 200, status.text
    assert (status.json()["state"], status.json()["ahead"], status.json()["behind"]) == (
        "diverged",
        1,
        1,
    )
    tips_before = (local.tip("main"), local.tracking_tip("origin", "main"))

    comparison = client.get(
        "/runs/base/history/remotes/origin/compare",
        params={"local_branch": "main", "remote_branch": "main"},
    )
    assert comparison.status_code == 200, comparison.text
    assert comparison.json()["base_oid"] == local_tip.oid
    assert comparison.json()["head_oid"] == remote_tip.oid
    assert comparison.json()["merge_bases"] == [base_tip]
    assert comparison.json()["authored_state_changed"] is True
    assert {
        field["path"]
        for change in comparison.json()["authored"]["changed"]
        for field in change["fields"]
    } == {"parameters.mount_x_mm", "parameters.mount_y_mm"}

    preview = client.post(
        "/runs/base/history/remotes/origin/merge-preview",
        json={"local_branch": "main", "remote_branch": "main"},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["base_commit"] == base_tip
    assert preview.json()["ours_commit"] == local_tip.oid
    assert preview.json()["theirs_commit"] == remote_tip.oid
    assert preview.json()["clean"] is True
    assert preview.json()["conflicts"] == []
    assert "spec-shell" in preview.json()["merged_entity_ids"]
    assert preview.json()["requires_regeneration"] is True
    assert (local.tip("main"), local.tracking_tip("origin", "main")) == tips_before


def test_remote_compare_projection_redacts_unsafe_semantic_paths():
    projected = remote_api._safe_history_comparison(
        main,
        {
            "authored": {
                "added": [],
                "removed": [],
                "changed": [
                    {
                        "id": "spec-shell",
                        "fields": [
                            {
                                "path": "parameters.../../etc/passwd",
                                "old": 1.0,
                                "new": 2.0,
                            }
                        ],
                    }
                ],
            },
            "derived": {"added": [], "removed": [], "changed": []},
        },
    )
    assert projected["authored"]["changed"][0]["fields"][0]["path"] == "redacted"


@pytest.mark.parametrize(
    ("url", "error_code"),
    [
        (
            "https://example.com/private/team/repository.git",
            "authentication_required",
        ),
        (
            "ssh://example.com:2222/private/team/repository.git",
            "capability_unavailable",
        ),
    ],
)
def test_network_capability_failures_are_terminal_structured_and_redacted(
    api,
    tmp_path: Path,
    url: str,
    error_code: str,
):
    client, store = api
    _record_history(client, store, tmp_path)
    configured = client.post(
        "/runs/base/history/remotes/configure",
        json={"name": "origin", "url": url},
    )
    assert configured.status_code == 201, configured.text
    _assert_no_private_text(configured.json(), url, "/private/", "private/team")

    _location, terminal = _start_operation(
        client,
        "/runs/base/history/remotes/origin/fetch",
        {"branch": "main", "prune": False},
    )
    assert terminal["state"] == "failed"
    assert terminal["result"] is None
    assert terminal["error"]["code"] == error_code
    _assert_no_private_text(terminal, url, "/private/", "private/team")


def test_git_stderr_and_secrets_never_cross_operation_resources(
    api,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "stderr-hub")
    _configure(client, remote)
    secret = "api-token-super-secret"
    raw_url = f"https://user:{secret}@example.invalid/private/repository.git"
    raw_stderr = f"fatal: authentication failed for {raw_url} at {tmp_path}"

    def fail_with_git_diagnostics(*args: Any, **kwargs: Any) -> Any:
        raise GitCommandError("fetch", 128, raw_stderr)

    monkeypatch.setattr(RemoteHistoryManager, "fetch", fail_with_git_diagnostics)
    location, terminal = _start_operation(
        client,
        "/runs/base/history/remotes/origin/fetch",
        {"branch": "main", "prune": False},
    )
    assert terminal["state"] == "failed"
    assert terminal["error"] == {
        "code": "verification_failed",
        "message": "remote history verification failed",
    }
    resources = {
        "terminal": terminal,
        "get": client.get(location).json(),
        "list": client.get("/runs/base/history/remote-operations").json(),
    }
    _assert_no_private_text(resources, secret, raw_url, raw_stderr, str(tmp_path))


def test_operation_cancel_is_durable_and_idempotent(
    api,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "cancel-hub")
    _configure(client, remote)
    started = threading.Event()

    def wait_for_cancel(
        self: RemoteHistoryManager,
        *,
        cancel_event: threading.Event | None,
        **kwargs: Any,
    ) -> Any:
        del self, kwargs
        started.set()
        if cancel_event is not None and cancel_event.wait(3.0):
            raise RemoteHistoryError("cancelled", "remote operation was cancelled")
        raise RemoteHistoryError("timeout", "remote operation exceeded its deadline")

    monkeypatch.setattr(RemoteHistoryManager, "fetch", wait_for_cancel)
    response = client.post(
        "/runs/base/history/remotes/origin/fetch",
        json={
            "idempotency_key": "cancel-operation",
            "branch": "main",
            "prune": False,
            "expected_remote_revision": 1,
        },
    )
    assert response.status_code == 202, response.text
    location = response.headers["location"]
    assert started.wait(1.0)

    closed_cancel = client.post(f"{location}/cancel", json={"unexpected": True})
    assert closed_cancel.status_code == 422, closed_cancel.text
    cancelled = client.post(f"{location}/cancel", json={})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["id"] == response.json()["id"]
    assert cancelled.json()["cancel_requested"] is True
    terminal = _await_operation(client, location)
    assert terminal["state"] == "cancelled"
    assert terminal["error"]["code"] == "cancelled"

    repeated = client.post(f"{location}/cancel", json={})
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == terminal
    listed = client.get("/runs/base/history/remote-operations")
    assert listed.status_code == 200
    assert listed.json()["operations"][0] == terminal


def test_start_operation_idempotency_replays_without_duplicate_mutation(
    api,
    tmp_path: Path,
):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "idempotent-hub")
    _configure(client, remote)
    path = "/runs/base/history/remotes/origin/fetch"
    body = {
        "idempotency_key": "bridge-request-0001",
        "branch": "main",
        "prune": False,
        "expected_remote_revision": 1,
    }

    first = client.post(path, json=body)
    assert first.status_code == 202, first.text
    assert first.headers["idempotent-replay"] == "false"
    assert "idempotency_key" not in first.json()

    replay = client.post(path, json=body)
    assert replay.status_code == 202, replay.text
    assert replay.headers["idempotent-replay"] == "true"
    assert replay.headers["location"] == first.headers["location"]
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["request"] == first.json()["request"]

    mismatch = client.post(path, json={**body, "prune": True})
    assert mismatch.status_code == 409, mismatch.text
    assert mismatch.json()["detail"]["code"] == "idempotency_conflict"
    operations = client.get(
        "/runs/base/history/remote-operations"
    ).json()["operations"]
    assert [item["id"] for item in operations] == [first.json()["id"]]
    assert all("idempotency_key" not in item for item in operations)


def test_invalid_operation_values_fail_before_a_durable_operation_is_created(
    api,
    tmp_path: Path,
):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "invalid-operation-hub")
    _configure(client, remote)

    invalid = client.post(
        "/runs/base/history/remotes/origin/fetch",
        json={
            "idempotency_key": "invalid-operation",
            "branch": "../main",
            "prune": False,
            "expected_remote_revision": 1,
        },
    )

    assert invalid.status_code == 400, invalid.text
    assert invalid.json()["detail"] == {
        "code": "invalid_configuration",
        "message": "remote operation request is invalid",
    }
    assert not (local.root / "REMOTE_OPERATIONS.json").exists()


def test_remote_operation_queue_has_a_hard_global_inflight_bound(
    api,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "bounded-queue-hub")
    _configure(client, remote)
    started = threading.Event()

    def wait_for_cancel(
        self: RemoteHistoryManager,
        *,
        cancel_event: threading.Event | None,
        **kwargs: Any,
    ) -> Any:
        del self, kwargs
        started.set()
        if cancel_event is not None and cancel_event.wait(3.0):
            raise RemoteHistoryError("cancelled", "remote operation was cancelled")
        raise RemoteHistoryError("timeout", "remote operation exceeded its deadline")

    monkeypatch.setattr(remote_api, "MAX_INFLIGHT_REMOTE_OPERATIONS", 1)
    monkeypatch.setattr(RemoteHistoryManager, "fetch", wait_for_cancel)
    first = client.post(
        "/runs/base/history/remotes/origin/fetch",
        json={
            "idempotency_key": "bounded-operation-first",
            "branch": "main",
            "prune": False,
            "expected_remote_revision": 1,
        },
    )
    assert first.status_code == 202, first.text
    assert started.wait(1.0)

    replay = client.post(
        "/runs/base/history/remotes/origin/fetch",
        json={
            "idempotency_key": "bounded-operation-first",
            "branch": "main",
            "prune": False,
            "expected_remote_revision": 1,
        },
    )
    assert replay.status_code == 202, replay.text
    assert replay.headers["idempotent-replay"] == "true"
    assert replay.json()["id"] == first.json()["id"]

    refused = client.post(
        "/runs/base/history/remotes/origin/fetch",
        json={
            "idempotency_key": "bounded-operation-second",
            "branch": "main",
            "prune": False,
            "expected_remote_revision": 1,
        },
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "operation_conflict"
    operations = client.get("/runs/base/history/remote-operations").json()["operations"]
    assert [item["id"] for item in operations] == [first.json()["id"]]

    cancelled = client.post(f"{first.headers['location']}/cancel", json={})
    assert cancelled.status_code == 200, cancelled.text
    terminal = _await_operation(client, first.headers["location"])
    assert terminal["state"] == "cancelled"


def test_api_lifespan_cancels_and_drains_remote_operations_before_unlock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    store = JobStore(tmp_path / "jobs" / "index.json")
    operations = remote_api._RemoteOperationService()
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(remote_api, "_OPERATIONS", operations)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    started = threading.Event()

    def wait_for_shutdown_cancel(
        self: RemoteHistoryManager,
        *,
        cancel_event: threading.Event | None,
        **kwargs: Any,
    ) -> Any:
        del self, kwargs
        started.set()
        if cancel_event is not None and cancel_event.wait(5.0):
            raise RemoteHistoryError("cancelled", "remote operation was cancelled")
        raise RemoteHistoryError("timeout", "remote operation exceeded its deadline")

    monkeypatch.setattr(RemoteHistoryManager, "fetch", wait_for_shutdown_cancel)
    with TestClient(main.app) as client:
        _history, local = _record_history(client, store, tmp_path)
        remote = _new_remote(tmp_path, local, "lifespan-shutdown-hub")
        _configure(client, remote)
        response = client.post(
            "/runs/base/history/remotes/origin/fetch",
            json={
                "idempotency_key": "lifespan-shutdown-fetch",
                "branch": "main",
                "prune": False,
                "expected_remote_revision": 1,
            },
        )
        assert response.status_code == 202, response.text
        operation_id = response.json()["id"]
        assert started.wait(1.0)

    terminal = RemoteOperationStore(local).get(operation_id)
    assert terminal is not None
    assert terminal["state"] == "cancelled"
    assert terminal["cancel_requested"] is True
    assert terminal["error"]["code"] == "cancelled"
    assert operations._cancel == {}


def test_api_shutdown_preserves_success_reconciled_after_late_push_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    store = JobStore(tmp_path / "jobs" / "index.json")
    operations = remote_api._RemoteOperationService()
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setattr(remote_api, "_OPERATIONS", operations)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    started = threading.Event()

    def succeed_after_cancel(
        self: RemoteHistoryManager,
        *,
        remote: str,
        operation_id: str,
        cancel_event: threading.Event | None,
        **kwargs: Any,
    ) -> RemoteSyncResult:
        del self, kwargs
        started.set()
        assert cancel_event is not None
        assert cancel_event.wait(5.0)
        return RemoteSyncResult(
            operation_id=operation_id,
            action="publish",
            remote=remote,
            branches=(),
            updated_tracking_refs=(),
            pruned_tracking_refs=(),
            remote_branch_updated=True,
            atomic_transport=True,
            reconciled_after_interrupt=True,
        )

    monkeypatch.setattr(RemoteHistoryManager, "publish", succeed_after_cancel)
    with TestClient(main.app) as client:
        history, local = _record_history(client, store, tmp_path)
        remote = _new_remote(tmp_path, local, "lifespan-push-hub")
        _configure(client, remote)
        response = client.post(
            "/runs/base/history/remotes/origin/publish",
            json={
                "idempotency_key": "lifespan-shutdown-publish",
                "branch": "main",
                "expected_local_tip": history["active_commit"],
                "expected_remote_revision": 1,
            },
        )
        assert response.status_code == 202, response.text
        operation_id = response.json()["id"]
        assert started.wait(1.0)

    terminal = RemoteOperationStore(local).get(operation_id)
    assert terminal is not None
    assert terminal["state"] == "succeeded"
    assert terminal["cancel_requested"] is True
    assert terminal["error"] is None
    assert terminal["result"]["reconciled_after_interrupt"] is True
    assert operations._cancel == {}


def test_restart_recovers_queued_and_running_operations_as_interrupted(
    api,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    client, store = api
    _history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "restart-hub")
    _configure(client, remote)
    first_service = remote_api._OPERATIONS
    operation_store = first_service.store(local)
    queued = operation_store.create(
        run_id="base",
        action="fetch",
        remote="origin",
        branch="main",
        expected_remote_revision=1,
    )
    running = operation_store.create(
        run_id="base",
        action="fetch",
        remote="origin",
        branch="main",
        expected_remote_revision=1,
    )
    operation_store.mark_running(running["id"])
    first_service._executor.shutdown(wait=True, cancel_futures=True)

    restarted_service = remote_api._RemoteOperationService()
    monkeypatch.setattr(remote_api, "_OPERATIONS", restarted_service)
    listed = client.get("/runs/base/history/remote-operations")
    assert listed.status_code == 200, listed.text
    recovered = {item["id"]: item for item in listed.json()["operations"]}
    assert set(recovered) == {queued["id"], running["id"]}
    for operation in recovered.values():
        assert operation["state"] == "failed"
        assert operation["result"] is None
        assert operation["error"] == {
            "code": "interrupted",
            "message": "remote operation was interrupted before a terminal result",
        }


def test_same_remote_concurrent_pushes_have_one_cas_winner(api, tmp_path: Path):
    client, store = api
    history, local = _record_history(client, store, tmp_path)
    remote = _new_remote(tmp_path, local, "concurrent-hub")
    _configure(client, remote)
    base_tip = history["active_commit"]
    _location, published = _start_operation(
        client,
        "/runs/base/history/remotes/origin/publish",
        {"branch": "main"},
    )
    assert published["state"] == "succeeded"
    winner_tip = _commit(
        local,
        expected_tip=base_tip,
        generation="ver-concurrent-winner",
        mount_x=13.0,
    )

    starts = [
        client.post(
            "/runs/base/history/remotes/origin/push",
                json={
                    "idempotency_key": f"concurrent-push-{_index}",
                    "branch": "main",
                "expected_local_tip": winner_tip.oid,
                "expected_remote_tip": base_tip,
                "expected_remote_revision": 1,
            },
        )
        for _index in range(2)
    ]
    assert [response.status_code for response in starts] == [202, 202]
    terminals = [
        _await_operation(client, response.headers["location"]) for response in starts
    ]
    assert sorted(item["state"] for item in terminals) == ["failed", "succeeded"]
    failed = next(item for item in terminals if item["state"] == "failed")
    succeeded = next(item for item in terminals if item["state"] == "succeeded")
    assert failed["error"]["code"] == "stale_lease"
    assert succeeded["result"]["action"] == "push"
    assert remote.tip("main") == winner_tip.oid
    assert local.tracking_tip("origin", "main") == winner_tip.oid
