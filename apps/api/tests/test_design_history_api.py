"""HTTP contract tests for project-local Git design history."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import history as history_api  # noqa: E402
from api import iterate as iterate_api  # noqa: E402
from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import (  # noqa: E402
    Artifact,
    DesignHistoryRepository,
    DesignRun,
    GitCommandError,
    GitUnavailableError,
    HistoryIntegrityError,
    InputArtifact,
    PartSpec,
    Project,
    RefConflictError,
    StateStore,
)


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client, store


def _entities(*, mount_x: float = 10.0, mount_y: float = 10.0):
    return [
        Project(
            id="prj-api-history",
            title="API history fixture",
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


def _finished(
    store: JobStore,
    root: Path,
    run_id: str,
    entities,
    **record,
) -> str:
    run_root = root / f"api-{run_id}"
    state = StateStore(run_root / "state")
    terminal_generation = state.next_version_id()
    terminal_entities = list(entities)
    if not any(isinstance(entity, DesignRun) for entity in terminal_entities):
        project = next(
            entity for entity in terminal_entities if isinstance(entity, Project)
        )
        terminal_entities.append(
            DesignRun(
                id=f"run-{run_id}",
                project=project.id,
                result="success",
                final_version=terminal_generation,
            )
        )
    state.save_many(terminal_entities)
    version = state.commit(
        f"Synthetic terminal {run_id}",
        [entity.id for entity in terminal_entities],
        author={"kind": "test", "name": "history API"},
    )
    assert version.id == terminal_generation
    store.put(
        run_id,
        {
            "id": run_id,
            "example": "electronics_enclosure",
            "status": "finished",
            "passed": True,
            "state": "PACKAGED",
            "run_dir": str(run_root),
            "generation": version.id,
            "intake_kind": "brief",
            "inject_break": False,
            **record,
        },
    )
    return version.id


def _input_artifact(content: bytes, *, path: str = "inputs/drawing.csv") -> InputArtifact:
    return InputArtifact(
        id="inp-history-drawing",
        kind="board_outline",
        path=path,
        sha256=hashlib.sha256(content).hexdigest(),
        provenance={"source": "history API test"},
    )


def _write_input(root: Path, run_id: str, content: bytes) -> Path:
    path = root / f"api-{run_id}" / "inputs" / "drawing.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _commit_attributed_snapshot(
    repository: DesignHistoryRepository,
    *,
    base_oid: str,
    branch: str,
    source_run_id: str,
    generation: str,
    entities,
    metadata: dict | None = None,
    source_state_hash: str | None = None,
):
    snapshot_entities = tuple(entities)
    if source_state_hash is None:
        digest = hashlib.sha256()
        for entity in sorted(snapshot_entities, key=lambda item: item.id):
            if entity.id.startswith(("ver-", "dirty-", "vr-", "run-")):
                continue
            payload = json.dumps(
                entity.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
            digest.update(f"{entity.id}.json".encode("utf-8"))
            digest.update(b"\0")
            digest.update(payload)
            digest.update(b"\0")
        source_state_hash = "sha256:" + digest.hexdigest()
    repository.create_branch(branch, from_oid=base_oid)
    return repository.commit(
        branch=branch,
        expected_tip=base_oid,
        entities=snapshot_entities,
        message=f"Fetched history fixture for {source_run_id}",
        source_generation=generation,
        source_state_hash=source_state_hash,
        actor={"kind": "test", "name": "fetched history API"},
        metadata=({"source_run_id": source_run_id} if metadata is None else metadata),
    )


def test_history_routes_import_diverge_compare_and_preview_three_way_merge(api, tmp_path):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())

    base_response = client.get("/runs/base/history")
    assert base_response.status_code == 200, base_response.text
    base = base_response.json()
    assert base["project"] == "prj-api-history"
    assert base["generation"] == base_generation
    assert base["active_branch"] == "main"
    assert base["object_format"] in {"sha1", "sha256"}
    assert len(base["active_commit"]) == base["oid_length"]
    base_oid = base["active_commit"]

    _finished(
        store,
        tmp_path,
        "left",
        _entities(mount_x=12.0),
        parent="base",
        parent_generation=base_generation,
        history_branch="main",
        history_expected_tip=base_oid,
    )
    left_history = client.get("/runs/left/history")
    assert left_history.status_code == 200, left_history.text
    left_oid = left_history.json()["active_commit"]
    assert left_oid != base_oid

    _finished(
        store,
        tmp_path,
        "right",
        _entities(mount_y=14.0),
        parent="base",
        parent_generation=base_generation,
        history_branch="mounting/right",
        history_expected_tip=base_oid,
        history_create_branch=True,
    )
    right_history = client.get("/runs/right/history")
    assert right_history.status_code == 200, right_history.text
    right_oid = right_history.json()["active_commit"]
    assert right_oid not in {base_oid, left_oid}

    branches = {branch["name"]: branch["tip"] for branch in right_history.json()["branches"]}
    assert branches == {"main": left_oid, "mounting/right": right_oid}

    comparison = client.get(
        "/runs/right/history/compare",
        params={"base": "main", "head": "mounting/right"},
    )
    assert comparison.status_code == 200, comparison.text
    comparison_body = comparison.json()
    assert comparison_body["run_id"] == "right"
    assert comparison_body["project"] == "prj-api-history"
    assert comparison_body["base_selector"] == {"kind": "branch", "value": "main"}
    assert comparison_body["authored_state_changed"] is True
    assert comparison_body["base_oid"] == left_oid
    assert comparison_body["head_oid"] == right_oid
    assert {
        field["path"]
        for change in comparison_body["authored"]["changed"]
        for field in change["fields"]
    } == {"parameters.mount_x_mm", "parameters.mount_y_mm"}

    preview = client.post(
        "/runs/right/history/merge-preview",
        json={"ours": "main", "theirs": "mounting/right"},
    )
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["run_id"] == "right"
    assert preview_body["ours_selector"] == {"kind": "branch", "value": "main"}
    assert preview_body["clean"] is True
    assert preview_body["conflicts"] == []
    assert preview_body["requires_regeneration"] is True
    assert "spec-shell" in preview_body["merged_entity_ids"]

    commit = client.get(f"/runs/right/history/commits/{right_oid}")
    assert commit.status_code == 200, commit.text
    commit_body = commit.json()
    assert commit_body["run_id"] == "right"
    assert commit_body["parents"] == [base_oid]
    assert commit_body["source_run_id"] == "right"
    assert commit_body["source_generation"] == "ver-0000"
    assert commit_body["authored_entity_ids"] == ["prj-api-history", "spec-shell"]
    assert [entity["id"] for entity in commit_body["authored_entities"]] == [
        "prj-api-history",
        "spec-shell",
    ]
    assert commit_body["derived_entity_ids"] == ["run-right", "ver-0000"]

    log = client.get(
        "/runs/right/history/log",
        params={"branch": "mounting/right", "limit": 25},
    )
    assert log.status_code == 200, log.text
    assert log.json()["run_id"] == "right"
    assert log.json()["project"] == "prj-api-history"
    assert log.json()["commits"][0]["source_run_id"] == "right"

    comparison_by_commit = client.get(
        "/runs/right/history/compare",
        params={
            "base": left_oid,
            "base_kind": "commit",
            "head": right_oid,
            "head_kind": "commit",
        },
    )
    assert comparison_by_commit.status_code == 200, comparison_by_commit.text
    assert comparison_by_commit.json()["base_oid"] == left_oid
    assert comparison_by_commit.json()["head_oid"] == right_oid
    assert comparison_by_commit.json()["head_selector"] == {
        "kind": "commit",
        "value": right_oid,
    }

    preview_by_commit = client.post(
        "/runs/right/history/merge-preview",
        json={
            "ours": left_oid,
            "ours_kind": "commit",
            "theirs": right_oid,
            "theirs_kind": "commit",
        },
    )
    assert preview_by_commit.status_code == 200, preview_by_commit.text
    assert preview_by_commit.json()["ours_commit"] == left_oid
    assert preview_by_commit.json()["theirs_commit"] == right_oid

    created = client.post(
        "/runs/right/history/branches",
        json={"name": "review/right", "from_commit": right_oid},
    )
    assert created.status_code == 201, created.text
    assert created.json() == {
        "run_id": "right",
        "project": "prj-api-history",
        "object_format": right_history.json()["object_format"],
        "name": "review/right",
        "tip": right_oid,
    }
    duplicate = client.post(
        "/runs/right/history/branches",
        json={"name": "review/right", "from_commit": right_oid},
    )
    assert duplicate.status_code == 201
    assert duplicate.json() == created.json()

    public_run = client.get("/runs/right").json()
    assert public_run["history_status"] == "recorded"
    assert public_run["history_commit"] == right_oid
    assert public_run["history_branch"] == "mounting/right"


def test_history_merge_conflict_preserves_bounded_semantic_path(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    base_oid = client.get("/runs/base/history").json()["active_commit"]
    repository = history_api._repository(store, "prj-api-history")
    repository.create_branch("conflict/right", from_oid=base_oid)
    repository.commit(
        branch="main",
        expected_tip=base_oid,
        entities=_entities(mount_y=12.0),
        message="Conflicting left edit",
        source_generation="ver-left",
        source_state_hash=hashlib.sha256(b"left state").hexdigest(),
        actor={"kind": "test", "name": "history API"},
        metadata={"source_run_id": "left"},
    )
    repository.commit(
        branch="conflict/right",
        expected_tip=base_oid,
        entities=_entities(mount_y=14.0),
        message="Conflicting right edit",
        source_generation="ver-right",
        source_state_hash=hashlib.sha256(b"right state").hexdigest(),
        actor={"kind": "test", "name": "history API"},
        metadata={"source_run_id": "right"},
    )

    preview = client.post(
        "/runs/base/history/merge-preview",
        json={"ours": "main", "theirs": "conflict/right"},
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["clean"] is False
    assert [conflict["path"] for conflict in body["conflicts"]] == [
        "parameters.mount_y_mm"
    ]
    assert body["conflicts"][0]["entity_id"] == "spec-shell"


def test_history_route_rejects_revision_syntax_and_unknown_branches(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    history = client.get("/runs/base/history").json()

    hostile = client.get("/runs/base/history/commits/HEAD~1")
    assert hostile.status_code == 400
    unknown = client.get(
        "/runs/base/history/compare", params={"base": "main", "head": "missing"}
    )
    assert unknown.status_code == 404
    invalid_branch = client.post(
        "/runs/base/history/branches",
        json={"name": "../../escape", "from_commit": history["active_commit"]},
    )
    assert invalid_branch.status_code == 400
    invalid_selector = client.get(
        "/runs/base/history/compare",
        params={
            "base": "main",
            "head": "main",
            "base_kind": "revision",
        },
    )
    assert invalid_selector.status_code == 422
    extra_body = client.post(
        "/runs/base/history/merge-preview",
        json={"ours": "main", "theirs": "other", "unexpected": True},
    )
    assert extra_body.status_code == 422


@pytest.mark.parametrize(
    "unsafe_key",
    ["/var/lib/private-key.pem", "../../etc/passwd", "hidden\u0085control"],
)
def test_history_compare_redacts_unsafe_dynamic_semantic_paths(
    api, tmp_path, unsafe_key
):
    client, store = api
    base_entities = _entities()
    base_spec = next(entity for entity in base_entities if isinstance(entity, PartSpec))
    base_spec.parameters[unsafe_key] = 1.0
    _finished(store, tmp_path, "base", base_entities)
    base = client.get("/runs/base/history")
    assert base.status_code == 200, base.text
    base_oid = base.json()["active_commit"]
    repository = history_api._repository(store, "prj-api-history")
    repository.create_branch("review/unsafe", from_oid=base_oid)
    changed_entities = _entities()
    changed_spec = next(
        entity for entity in changed_entities if isinstance(entity, PartSpec)
    )
    changed_spec.parameters[unsafe_key] = 2.0
    repository.commit(
        branch="review/unsafe",
        expected_tip=base_oid,
        entities=changed_entities,
        message="Adversarial semantic path fixture",
        source_generation="ver-unsafe-path",
        source_state_hash=hashlib.sha256(unsafe_key.encode()).hexdigest(),
        actor={"kind": "test", "name": "history API"},
    )

    comparison = client.get(
        "/runs/base/history/compare",
        params={"base": "main", "head": "review/unsafe"},
    )
    assert comparison.status_code == 200, comparison.text
    paths = [
        field["path"]
        for change in comparison.json()["authored"]["changed"]
        for field in change["fields"]
    ]
    assert paths == ["redacted"]


def test_history_merge_projection_redacts_unsafe_conflict_paths():
    projected = history_api._safe_history_merge_preview(
        main,
        {
            "conflicts": [
                {
                    "entity_id": "spec-shell",
                    "path": "parameters./private/secret.pem",
                    "reason": "both_modified",
                    "base": 1.0,
                    "ours": 2.0,
                    "theirs": 3.0,
                }
            ]
        },
    )
    assert projected["conflicts"][0]["path"] == "redacted"


@pytest.mark.parametrize(
    "unsafe_path",
    ["inputs/drawing\n.csv", "inputs/drawing\x00.csv", "inputs/drawing\u0085.csv"],
)
def test_history_commit_projection_rejects_control_bearing_input_paths(unsafe_path):
    with pytest.raises(HistoryIntegrityError):
        history_api._safe_history_commit_detail(
            main,
            {"input_artifact_pointers": [{"path": unsafe_path}]},
        )


def test_history_commit_detail_separates_embedded_state_from_external_bytes(
    api, tmp_path
):
    client, store = api
    content = b"x_mm,y_mm\n0,0\n10,10\n"
    input_artifact = _input_artifact(content)
    artifact = Artifact(
        id="art-history-step",
        run="run-base",
        kind="step",
        path="artifacts/history.step",
        sha256=hashlib.sha256(b"step bytes").hexdigest(),
        size_bytes=len(b"step bytes"),
        producer="attempt-history",
        source_generation="ver-0000",
    )
    _finished(store, tmp_path, "base", [*_entities(), input_artifact, artifact])
    history = client.get("/runs/base/history")
    assert history.status_code == 200, history.text

    detail = client.get(
        f"/runs/base/history/commits/{history.json()['active_commit']}"
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["source_run_id"] == "base"
    assert body["derived_entity_ids"] == [
        "art-history-step",
        "run-base",
        "ver-0000",
    ]
    assert body["artifact_pointers"][0]["availability"] == {
        "bytes_in_history": False,
        "local_backing_state": "retained_unverified",
    }
    assert body["input_artifact_pointers"][0]["availability"] == {
        "bytes_in_history": False,
        "local_backing_state": "retained_unverified",
    }
    assert body["input_artifact_pointers"][0]["path"] == "inputs/drawing.csv"
    assert body["byte_availability"] == {
        "artifact_bytes_in_history": False,
        "input_bytes_in_history": False,
        "local_backing_state": "retained_unverified",
    }


@pytest.mark.parametrize(
    ("failure", "status_code", "error_code"),
    [
        (
            GitCommandError("rev-list", 128, "private backend diagnostics"),
            409,
            "history_integrity_error",
        ),
        (GitUnavailableError("Git executable disappeared"), 503, "git_unavailable"),
    ],
)
def test_history_log_bounds_internal_git_failures(
    api, tmp_path, monkeypatch, failure, status_code, error_code
):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    assert client.get("/runs/base/history").status_code == 200

    def fail_log(*args, **kwargs):
        raise failure

    monkeypatch.setattr(DesignHistoryRepository, "log", fail_log)
    response = client.get("/runs/base/history/log")
    assert response.status_code == status_code, response.text
    assert response.json()["detail"]["code"] == error_code
    assert "private backend diagnostics" not in response.text
    assert "executable disappeared" not in response.text


@pytest.mark.parametrize("import_order", [("left", "right"), ("right", "left")])
def test_lazy_sibling_imports_fork_from_their_recorded_parent(
    api, tmp_path, import_order
):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()
    base_oid = base["active_commit"]

    _finished(
        store,
        tmp_path,
        "left",
        _entities(mount_x=12.0),
        parent="base",
        parent_generation=base_generation,
    )
    _finished(
        store,
        tmp_path,
        "right",
        _entities(mount_y=14.0),
        parent="base",
        parent_generation=base_generation,
    )

    first_id, second_id = import_order
    first = client.get(f"/runs/{first_id}/history")
    second = client.get(f"/runs/{second_id}/history")
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    first_oid = first.json()["active_commit"]
    second_oid = second.json()["active_commit"]

    first_commit = client.get(f"/runs/{first_id}/history/commits/{first_oid}")
    second_commit = client.get(f"/runs/{second_id}/history/commits/{second_oid}")
    assert first_commit.json()["parents"] == [base_oid]
    assert second_commit.json()["parents"] == [base_oid]
    assert first.json()["active_branch"] == "main"
    assert second.json()["active_branch"] == f"iteration/{second_id}"


def test_optimistic_siblings_diverge_after_concurrent_parent_tip_capture(
    api, tmp_path
):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()
    base_oid = base["active_commit"]

    for run_id, entities in (
        ("left", _entities(mount_x=12.0)),
        ("right", _entities(mount_y=14.0)),
    ):
        _finished(
            store,
            tmp_path,
            run_id,
            entities,
            parent="base",
            parent_generation=base_generation,
            history_branch="main",
            history_expected_tip=base_oid,
            history_allow_divergence_fallback=True,
        )

    left = client.get("/runs/left/history")
    right = client.get("/runs/right/history")
    assert left.status_code == 200, left.text
    assert right.status_code == 200, right.text
    assert left.json()["active_branch"] == "main"
    assert right.json()["active_branch"] == "iteration/right"
    for run_id, response in (("left", left), ("right", right)):
        commit = client.get(
            f"/runs/{run_id}/history/commits/{response.json()['active_commit']}"
        )
        assert commit.status_code == 200, commit.text
        assert commit.json()["parents"] == [base_oid]


def test_explicit_stale_iteration_branch_fails_before_admission(api, tmp_path):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()
    _finished(
        store,
        tmp_path,
        "mover",
        _entities(mount_x=12.0),
        parent="base",
        parent_generation=base_generation,
        history_branch="main",
        history_expected_tip=base["active_commit"],
    )
    moved = client.get("/runs/mover/history")
    assert moved.status_code == 200, moved.text
    before = {record["id"] for record in store.list()}

    response = client.post(
        "/runs/base/iterate",
        json={"history_branch": "main", "edits": []},
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "history_branch_moved",
        "branch": "main",
        "expected_tip": base["active_commit"],
        "actual_tip": moved.json()["active_commit"],
    }
    assert {record["id"] for record in store.list()} == before


def test_child_history_rejects_parent_commit_for_another_generation(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history")
    assert base.status_code == 200, base.text
    _finished(
        store,
        tmp_path,
        "child",
        _entities(mount_x=12.0),
        parent="base",
        parent_generation="ver-not-the-recorded-parent",
    )

    response = client.get("/runs/child/history")
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "parent_history_unavailable"
    repository = history_api._repository(store, "prj-api-history")
    assert repository.tip("main") == base.json()["active_commit"]
    assert repository.tip("iteration/child") is None


def test_lazy_history_rejects_foreign_canonical_run_identity(api, tmp_path):
    client, store = api
    foreign_run = DesignRun(
        id="run-foreign",
        project="prj-api-history",
        result="success",
        final_version="ver-0000",
    )
    _finished(store, tmp_path, "victim", [*_entities(), foreign_run])

    response = client.get("/runs/victim/history")
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {"code": "integrity_error"}
    persisted = store.get("victim")
    assert persisted is not None
    assert persisted["history_status"] == "unavailable"
    assert persisted["history_error_code"] == "integrity_error"


def test_iterate_maps_lazy_git_failure_without_admitting_child(
    api, tmp_path, monkeypatch
):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    before = {record["id"] for record in store.list()}

    def fail_history(*args, **kwargs):
        raise GitUnavailableError("private executable diagnostics")

    monkeypatch.setattr(history_api, "ensure_finished_history", fail_history)
    response = client.post("/runs/base/iterate", json={"edits": []})
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "git_unavailable"
    assert "private executable diagnostics" not in response.text
    assert {record["id"] for record in store.list()} == before


def test_lazy_child_import_stops_when_parent_history_is_unavailable(
    api, tmp_path, monkeypatch
):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())
    _finished(
        store,
        tmp_path,
        "child",
        _entities(mount_x=12.0),
        parent="base",
        parent_generation=base_generation,
    )
    projected_runs = []
    original_projection = history_api.terminal_history_projection

    def fail_parent_projection(*, run_id, **kwargs):
        projected_runs.append(run_id)
        if run_id == "base":
            return {
                "history_status": "unavailable",
                "history_requires_regeneration": False,
                "history_error_code": "storage_unavailable",
            }
        return original_projection(run_id=run_id, **kwargs)

    monkeypatch.setattr(history_api, "terminal_history_projection", fail_parent_projection)
    response = client.get("/runs/child/history")
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "parent_history_unavailable"
    assert projected_runs == ["base"]
    assert store.get("child")["history_status"] == "unavailable"
    assert "history_commit" not in store.get("child")


def test_history_retry_adopts_tip_published_before_projection_crash(
    api, tmp_path, monkeypatch
):
    client, store = api
    _finished(store, tmp_path, "crash", _entities())
    original_commit = DesignHistoryRepository.commit
    injected = False

    def crash_after_cas(repository, **kwargs):
        nonlocal injected
        commit = original_commit(repository, **kwargs)
        if not injected:
            injected = True
            raise OSError("simulated crash after Git CAS")
        return commit

    monkeypatch.setattr(DesignHistoryRepository, "commit", crash_after_cas)
    first = client.get("/runs/crash/history")
    assert first.status_code == 503, first.text
    assert store.get("crash")["history_status"] == "unavailable"

    repository = history_api._repository(store, "prj-api-history")
    published_tip = repository.tip("main")
    assert published_tip is not None
    monkeypatch.setattr(DesignHistoryRepository, "commit", original_commit)

    retried = client.get("/runs/crash/history")
    assert retried.status_code == 200, retried.text
    assert retried.json()["active_commit"] == published_tip
    assert [commit.oid for commit in repository.log("main")] == [published_tip]
    assert store.get("crash")["history_status"] == "recorded"


def test_history_adopts_matching_tip_after_post_cas_conflict(
    api, tmp_path, monkeypatch
):
    client, store = api
    _finished(store, tmp_path, "raced", _entities())
    original_commit = DesignHistoryRepository.commit

    def conflict_after_publish(repository, **kwargs):
        published = original_commit(repository, **kwargs)
        raise RefConflictError(
            branch=kwargs["branch"],
            expected_oid=kwargs["expected_tip"],
            actual_oid=published.oid,
            attempted_oid="0" * repository.oid_length,
        )

    monkeypatch.setattr(DesignHistoryRepository, "commit", conflict_after_publish)
    response = client.get("/runs/raced/history")
    assert response.status_code == 200, response.text
    persisted = store.get("raced")
    assert persisted is not None
    assert persisted["history_status"] == "recorded"
    assert persisted["history_commit"] == response.json()["active_commit"]


def test_delayed_lazy_failure_cannot_downgrade_recorded_same_run(
    api, tmp_path, monkeypatch
):
    client, store = api
    _finished(store, tmp_path, "raced", _entities())
    original_projection = history_api.terminal_history_projection

    def publish_then_report_stale_conflict(**kwargs):
        recorded = original_projection(**kwargs)
        assert recorded["history_status"] == "recorded"
        store.admin_update(
            "raced",
            reason="simulate another lazy importer publishing its projection",
            **recorded,
        )
        return {
            "history_status": "conflict",
            "history_requires_regeneration": False,
            "history_error_code": "ref_conflict",
        }

    monkeypatch.setattr(
        history_api,
        "terminal_history_projection",
        publish_then_report_stale_conflict,
    )
    response = client.get("/runs/raced/history")
    assert response.status_code == 200, response.text
    persisted = store.get("raced")
    assert persisted is not None
    assert persisted["history_status"] == "recorded"
    assert persisted["history_commit"] == response.json()["active_commit"]


def test_history_context_uses_verified_projection_without_overwriting_active_worker(
    api, tmp_path, monkeypatch
):
    client, store = api
    generation = _finished(store, tmp_path, "active", _entities())
    persisted_get = store.get

    def active_worker_projection(run_id):
        record = persisted_get(run_id)
        if record is not None and run_id == "active":
            record["worker_active"] = True
            record["worker_owner"] = "still-finalizing"
        return record

    monkeypatch.setattr(store, "get", active_worker_projection)
    response = client.get("/runs/active/history")
    assert response.status_code == 200, response.text
    assert response.json()["generation"] == generation
    assert response.json()["active_commit"]

    created = client.post(
        "/runs/active/history/branches",
        json={"name": "review/active"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["tip"] == response.json()["active_commit"]
    persisted = persisted_get("active")
    assert persisted["status"] == "finished"
    assert "history_commit" not in persisted


def test_live_child_history_does_not_infer_missing_parent_from_ambient_tip(
    api, tmp_path
):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()
    child_generation = _finished(
        store,
        tmp_path,
        "child",
        _entities(mount_x=12.0),
        parent="missing-parent",
        parent_generation="ver-0000",
    )
    child_record = store.get("child")
    child_state = StateStore(Path(child_record["run_dir"]) / "state")
    child_entities = child_state.verify_generation(child_generation)

    projection = history_api.terminal_history_projection(
        store=store,
        run_id="child",
        run_dir=Path(child_record["run_dir"]),
        generation=child_generation,
        entities=child_entities,
    )
    assert projection == {
        "history_status": "unavailable",
        "history_requires_regeneration": False,
        "history_error_code": "parent_history_unavailable",
    }
    repository = history_api._repository(store, "prj-api-history")
    assert repository.tip("main") == base["active_commit"]
    assert store.get("child")["status"] == "finished"


def test_parentless_run_in_existing_project_records_an_independent_root(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()
    standalone_generation = _finished(
        store,
        tmp_path,
        "standalone",
        _entities(mount_y=14.0),
    )

    standalone = client.get("/runs/standalone/history")
    assert standalone.status_code == 200, standalone.text
    body = standalone.json()
    assert body["generation"] == standalone_generation
    assert body["active_branch"] == "run/standalone"
    commit = client.get(
        f"/runs/standalone/history/commits/{body['active_commit']}"
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["parents"] == []
    repository = history_api._repository(store, "prj-api-history")
    assert repository.tip("main") == base["active_commit"]
    assert store.get("standalone")["status"] == "finished"
    assert store.get("standalone")["history_status"] == "recorded"


def test_restore_older_commit_through_later_run_uses_recorded_source(
    api, tmp_path, monkeypatch
):
    client, store = api
    base_generation = _finished(
        store,
        tmp_path,
        "base",
        _entities(),
        tier="mockup",
        assumptions=["source-run policy"],
    )
    base = client.get("/runs/base/history").json()
    _finished(
        store,
        tmp_path,
        "child",
        _entities(mount_x=12.0),
        parent="base",
        parent_generation=base_generation,
    )
    child = client.get("/runs/child/history")
    assert child.status_code == 200, child.text

    executed: dict[str, object] = {}

    def finish_without_regeneration(
        run_id, project_id, commit_oid, branch, backing_run_id
    ):
        executed.update(
            {
                "run_id": run_id,
                "project_id": project_id,
                "commit_oid": commit_oid,
                "branch": branch,
                "backing_run_id": backing_run_id,
            }
        )
        main._update_job(run_id, status="finished")

    monkeypatch.setattr(
        history_api,
        "_execute_history_restore",
        finish_without_regeneration,
    )

    response = client.post(
        "/runs/child/history/restore",
        json={
            "commit": base["active_commit"],
            "branch": "restore/older-base",
        },
    )
    assert response.status_code == 202, response.text
    assert response.json()["context_run"] == "child"
    assert response.json()["source_run"] == "base"
    assert response.json()["source_commit"] == base["active_commit"]
    restored = store.get(response.json()["run_id"])
    assert restored is not None
    assert restored["parent"] == "base"
    assert restored["parent_generation"] == base_generation
    assert restored["history_source_run"] == "base"
    assert restored["history_context_run"] == "child"
    assert restored["tier"] == "mockup"
    assert restored["assumptions"] == ["source-run policy"]
    assert executed["commit_oid"] == base["active_commit"]
    assert executed["backing_run_id"] is None
    repository = history_api._repository(store, base["project"])
    assert repository.tip("restore/older-base") is None


def test_restore_accepts_self_contained_fetched_commit_with_embedded_source(
    api, tmp_path, monkeypatch
):
    client, store = api
    _finished(store, tmp_path, "context", _entities())
    context = client.get("/runs/context/history").json()
    repository = history_api._repository(store, context["project"])
    source_run_id = "remote-source"
    source_generation = "ver-remote"
    fetched = _commit_attributed_snapshot(
        repository,
        base_oid=context["active_commit"],
        branch="remote/fetched",
        source_run_id=source_run_id,
        generation=source_generation,
        entities=[
            *_entities(mount_x=13.0),
            DesignRun(
                id=f"run-{source_run_id}",
                project=context["project"],
                result="success",
                final_version=source_generation,
            ),
        ],
    )
    assert store.get(source_run_id) is None

    executed: dict[str, object] = {}

    def finish_without_regeneration(
        run_id, project_id, commit_oid, branch, backing_run_id
    ):
        executed["source"] = (project_id, commit_oid, branch, backing_run_id)
        main._update_job(run_id, status="finished")

    monkeypatch.setattr(
        history_api,
        "_execute_history_restore",
        finish_without_regeneration,
    )
    response = client.post(
        "/runs/context/history/restore",
        json={"commit": fetched.oid, "branch": "restore/fetched"},
    )
    assert response.status_code == 202, response.text
    assert response.json()["context_run"] == "context"
    assert response.json()["source_run"] == source_run_id
    restored = store.get(response.json()["run_id"])
    assert restored is not None
    assert restored["parent"] == source_run_id
    assert restored["history_context_run"] == "context"
    assert restored["parent_generation"] == source_generation
    assert restored["example"] == "electronics_enclosure"
    assert restored["tier"] == "mockup"
    assert restored["assumptions"] == []
    assert executed["source"] == (
        context["project"],
        fetched.oid,
        "restore/fetched",
        None,
    )


def test_fetched_restore_lineage_records_without_local_source_job(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "context", _entities())
    context = client.get("/runs/context/history").json()
    repository = history_api._repository(store, context["project"])
    source_run_id = "remote-parent"
    source_generation = "ver-remote"
    fetched = _commit_attributed_snapshot(
        repository,
        base_oid=context["active_commit"],
        branch="remote/parent",
        source_run_id=source_run_id,
        generation=source_generation,
        entities=[
            *_entities(mount_y=13.0),
            DesignRun(
                id=f"run-{source_run_id}",
                project=context["project"],
                result="success",
                final_version=source_generation,
            ),
        ],
    )
    _finished(
        store,
        tmp_path,
        "restored",
        _entities(mount_y=13.0),
        parent=source_run_id,
        parent_generation=source_generation,
        history_project=context["project"],
        history_object_format=context["object_format"],
        history_branch="restore/fetched-parent",
        history_expected_tip=fetched.oid,
        history_create_branch=True,
        history_operation="restore",
        history_restore_from=fetched.oid,
        history_source_run=source_run_id,
        history_context_run="context",
    )

    restored = client.get("/runs/restored/history")
    assert restored.status_code == 200, restored.text
    restored_commit = repository.checkout_oid(restored.json()["active_commit"])
    assert restored_commit.parents == (fetched.oid,)
    assert restored_commit.manifest["operation"] == "restore"
    assert store.get(source_run_id) is None


def test_restore_rejects_missing_or_forged_embedded_source_provenance(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "context", _entities())
    context = client.get("/runs/context/history").json()
    repository = history_api._repository(store, context["project"])
    missing = _commit_attributed_snapshot(
        repository,
        base_oid=context["active_commit"],
        branch="remote/missing-source",
        source_run_id="unattributed",
        generation="ver-missing",
        entities=[
            *_entities(mount_x=13.0),
            DesignRun(
                id="run-unattributed",
                project=context["project"],
                result="success",
                final_version="ver-missing",
            ),
        ],
        metadata={},
    )
    forged = _commit_attributed_snapshot(
        repository,
        base_oid=context["active_commit"],
        branch="remote/forged-source",
        source_run_id="forged",
        generation="ver-forged",
        entities=[
            *_entities(mount_y=13.0),
            DesignRun(
                id="run-forged",
                project=context["project"],
                result="success",
                final_version="ver-forged",
            ),
        ],
        metadata={"source_run_id": "context"},
    )
    forged_state = _commit_attributed_snapshot(
        repository,
        base_oid=context["active_commit"],
        branch="remote/forged-source-state",
        source_run_id="state-forged",
        generation="ver-state-forged",
        entities=[
            *_entities(mount_x=14.0),
            DesignRun(
                id="run-state-forged",
                project=context["project"],
                result="success",
                final_version="ver-state-forged",
            ),
        ],
        source_state_hash="0" * 64,
    )
    before = {record["id"] for record in store.list()}

    for commit_oid, branch in (
        (missing.oid, "restore/missing-source"),
        (forged.oid, "restore/forged-source"),
        (forged_state.oid, "restore/forged-source-state"),
    ):
        response = client.post(
            "/runs/context/history/restore",
            json={"commit": commit_oid, "branch": branch},
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == {
            "code": "restore_source_mismatch",
            "message": "selected history commit has no usable source provenance",
        }
        assert repository.tip(branch) is None
    assert {record["id"] for record in store.list()} == before


def test_restore_rejects_local_source_projection_from_another_project(api, tmp_path):
    client, store = api
    _finished(store, tmp_path, "source", _entities())
    source = client.get("/runs/source/history").json()
    _finished(store, tmp_path, "context", _entities(mount_y=11.0))
    context = client.get("/runs/context/history")
    assert context.status_code == 200, context.text
    store.admin_update(
        "source",
        reason="simulate a forged cross-project source projection",
        history_project="prj-other",
    )

    response = client.post(
        "/runs/context/history/restore",
        json={
            "commit": source["active_commit"],
            "branch": "restore/project-mismatch",
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "restore_source_mismatch"
    repository = history_api._repository(store, source["project"])
    assert repository.tip("restore/project-mismatch") is None


def test_restore_rejects_fetched_input_commit_without_exact_local_backing(
    api, tmp_path
):
    client, store = api
    _finished(store, tmp_path, "context", _entities())
    context = client.get("/runs/context/history").json()
    repository = history_api._repository(store, context["project"])
    source_run_id = "remote-input-source"
    source_generation = "ver-remote-input"
    content = b"x_mm,y_mm\n0,0\n10,10\n"
    fetched = _commit_attributed_snapshot(
        repository,
        base_oid=context["active_commit"],
        branch="remote/input-source",
        source_run_id=source_run_id,
        generation=source_generation,
        entities=[
            *_entities(),
            _input_artifact(content),
            DesignRun(
                id=f"run-{source_run_id}",
                project=context["project"],
                result="success",
                final_version=source_generation,
            ),
        ],
    )

    response = client.post(
        "/runs/context/history/restore",
        json={
            "commit": fetched.oid,
            "branch": "restore/missing-input-backing",
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "restore_backing_run_unavailable"
    assert len(store.list()) == 1
    assert repository.tip("restore/missing-input-backing") is None


def test_restore_rejects_nonrecorded_commit_even_with_matching_run_metadata(
    api, tmp_path
):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()
    base_record = store.get("base")
    assert base_record is not None
    state = StateStore(Path(base_record["run_dir"]) / "state")
    entities = state.verify_generation(base_generation)
    generation_manifest = state.generation_manifest(base_generation)
    assert generation_manifest is not None
    repository = history_api._repository(store, base["project"])
    repository.create_branch("review/base-replay", from_oid=base["active_commit"])
    duplicate = repository.commit(
        branch="review/base-replay",
        expected_tip=base["active_commit"],
        entities=entities,
        message="Synthetic nonrecorded commit for the same run",
        source_generation=base_generation,
        source_state_hash=generation_manifest["state_hash"],
        actor={"kind": "test", "name": "history API"},
        metadata={"source_run_id": "base"},
        operation="commit",
    )
    assert duplicate.oid != base["active_commit"]
    before = {record["id"] for record in store.list()}

    response = client.post(
        "/runs/base/history/restore",
        json={
            "commit": duplicate.oid,
            "branch": "restore/nonrecorded",
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "restore_source_mismatch"
    assert {record["id"] for record in store.list()} == before
    assert repository.tip("restore/nonrecorded") is None


def test_completed_restore_idempotency_replays_before_branch_conflict(
    api, tmp_path, monkeypatch
):
    client, store = api
    _finished(store, tmp_path, "base", _entities())
    source = client.get("/runs/base/history").json()

    def finish_without_regeneration(
        run_id, project_id, commit_oid, branch, _backing_run_id
    ):
        repository = history_api._repository(store, project_id)
        repository.create_branch(branch, from_oid=commit_oid)
        main._update_job(run_id, status="finished")

    monkeypatch.setattr(
        history_api,
        "_execute_history_restore",
        finish_without_regeneration,
    )
    body = {"commit": source["active_commit"], "branch": "restore/idempotent"}
    headers = {"Idempotency-Key": "restore-request-0001"}
    first = client.post(
        "/runs/base/history/restore",
        json=body,
        headers=headers,
    )
    assert first.status_code == 202, first.text
    assert first.json()["context_run"] == "base"
    assert store.get(first.json()["run_id"])["history_context_run"] == "base"
    assert store.get(first.json()["run_id"])["status"] == "finished"
    repository = history_api._repository(store, source["project"])
    assert repository.tip("restore/idempotent") == source["active_commit"]

    store.admin_update(
        first.json()["run_id"],
        reason="simulate a durable restore created before context_run existed",
        history_context_run=None,
    )
    replay = client.post(
        "/runs/base/history/restore",
        json=body,
        headers=headers,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json() == first.json()
    assert replay.json()["context_run"] == "base"
    assert len(store.list()) == 2

    mismatch = client.post(
        "/runs/base/history/restore",
        json={**body, "branch": "restore/other"},
        headers=headers,
    )
    assert mismatch.status_code == 409, mismatch.text
    assert mismatch.json()["error"]["code"] == "idempotency_conflict"
    assert len(store.list()) == 2


def test_legacy_restore_without_context_run_reconciles_terminal_lineage(api, tmp_path):
    client, store = api
    base_generation = _finished(store, tmp_path, "base", _entities())
    base = client.get("/runs/base/history").json()

    restored_generation = _finished(
        store,
        tmp_path,
        "legacy-restored",
        _entities(),
        parent="base",
        parent_generation=base_generation,
        history_project=base["project"],
        history_object_format=base["object_format"],
        history_branch="restore/legacy-context",
        history_expected_tip=base["active_commit"],
        history_create_branch=True,
        history_operation="restore",
        history_restore_from=base["active_commit"],
        history_source_run="base",
    )

    response = client.get("/runs/legacy-restored/history")
    assert response.status_code == 200, response.text
    assert response.json()["generation"] == restored_generation
    repository = history_api._repository(store, base["project"])
    restored = repository.checkout_oid(response.json()["active_commit"])
    assert restored.parents == (base["active_commit"],)
    assert restored.manifest["operation"] == "restore"


@pytest.mark.parametrize(
    "path",
    [
        "/runs/missing/history/branches",
        "/runs/missing/history/merge-preview",
        "/runs/missing/history/restore",
    ],
)
def test_history_post_bodies_are_bounded_before_state_mutation(api, tmp_path, path):
    client, store = api
    response = client.post(
        path,
        content=b"x" * (main._MAX_HISTORY_REQUEST_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "request_too_large"
    assert store.list() == []
    assert not (tmp_path / "jobs" / "design-history").exists()


def test_restore_rejects_tampered_retained_input_before_admission(api, tmp_path):
    client, store = api
    content = b"x_mm,y_mm\n0,0\n10,10\n"
    artifact = _input_artifact(content)
    _finished(store, tmp_path, "base", [*_entities(), artifact])
    input_path = _write_input(tmp_path, "base", content)
    source = client.get("/runs/base/history").json()

    input_path.write_bytes(b"tampered after history was recorded")
    response = client.post(
        "/runs/base/history/restore",
        json={"commit": source["active_commit"], "branch": "restore/tampered"},
    )
    assert response.status_code == 409, response.text
    assert store.list()[0]["id"] == "base"
    assert len(store.list()) == 1
    repository = history_api._repository(store, "prj-api-history")
    assert repository.tip("restore/tampered") is None


def test_restore_materialization_failure_does_not_publish_branch(
    api, tmp_path, monkeypatch
):
    client, store = api
    content = b"x_mm,y_mm\n0,0\n10,10\n"
    artifact = _input_artifact(content)
    _finished(store, tmp_path, "base", [*_entities(), artifact])
    _write_input(tmp_path, "base", content)
    source = client.get("/runs/base/history").json()

    def fail_materialization(*args, **kwargs):
        raise OSError("simulated materialization failure")

    monkeypatch.setattr(iterate_api, "_materialize_inputs", fail_materialization)
    response = client.post(
        "/runs/base/history/restore",
        json={"commit": source["active_commit"], "branch": "restore/materialize-fails"},
    )
    assert response.status_code == 202, response.text
    restored = client.get(f"/runs/{response.json()['run_id']}").json()
    assert restored["status"] == "error"
    repository = history_api._repository(store, "prj-api-history")
    assert repository.tip("restore/materialize-fails") is None


def test_restore_controller_failure_does_not_publish_branch(api, tmp_path, monkeypatch):
    import assembly_composer

    client, store = api
    _finished(store, tmp_path, "base", _entities())
    source = client.get("/runs/base/history").json()

    class FailingController:
        def __init__(self, **kwargs):
            self.run = SimpleNamespace(trigger={})

        def execute(self):
            raise RuntimeError("simulated controller failure")

    monkeypatch.setattr(assembly_composer, "TieredDesignRunController", FailingController)
    response = client.post(
        "/runs/base/history/restore",
        json={"commit": source["active_commit"], "branch": "restore/controller-fails"},
    )
    assert response.status_code == 202, response.text
    restored = client.get(f"/runs/{response.json()['run_id']}").json()
    assert restored["status"] == "error"
    repository = history_api._repository(store, "prj-api-history")
    assert repository.tip("restore/controller-fails") is None
